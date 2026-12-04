#!/usr/bin/env python3
"""Retrieval quality gate: score the production s3vectors path offline against the golden set.

    python3 scripts/evaluate_retrieval.py                       # replay recorded embeddings, compare to baseline
    python3 scripts/evaluate_retrieval.py --update-baseline     # rewrite eval/retrieval-baseline.json
    python3 scripts/evaluate_retrieval.py --record-embeddings   # local only: call Titan, rewrite the recording
    python3 scripts/evaluate_retrieval.py --use-bedrock         # local only: live embeddings and reranker

The index payload is published by publish_vector_archive.publish, the deployed publisher, into
in-memory S3 and vector fakes, and every case enters through find_relevant_sermons with the s3vectors backend.
Exit codes: 0 no regression, 1 measured regression, 2 incomplete or not comparable.
"""

import argparse
import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import time
import traceback
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
QUERY_SRC = ROOT / "lambda" / "query"
DEFAULT_GOLDEN = ROOT / "eval" / "retrieval-golden.json"
DEFAULT_INDEX = ROOT / "eval" / "fixture" / "archive.json.gz"
DEFAULT_EMBEDDINGS = ROOT / "eval" / "query-embeddings.json"
DEFAULT_BASELINE = ROOT / "eval" / "retrieval-baseline.json"
REPORT_DIR = ROOT / "eval" / "reports"
BUCKET = "eval-bucket"
INDEX_ARN = "eval-index"

os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("BEDROCK_MODEL_PLANNER", "amazon.nova-lite-v1:0")
os.environ.setdefault("BEDROCK_MODEL_RERANKER", "amazon.nova-lite-v1:0")
os.environ.setdefault("BEDROCK_MODEL_ANSWER", "amazon.nova-lite-v1:0")
os.environ.setdefault("TRANSCRIPT_BUCKET", "test-bucket")
os.environ.setdefault("GUARDRAIL_ID", "test-guardrail")
os.environ.setdefault("GUARDRAIL_VERSION", "1")
os.environ.setdefault("DYNAMODB_TABLE", "test-query-log")
os.environ.setdefault("CACHE_TABLE", "test-cache")
os.environ.setdefault("PASTOR_CONTACT", "test@example.com")
os.environ.setdefault("ENVIRONMENT", "test")

sys.path.insert(0, str(QUERY_SRC))
from archive_store import ArchiveStore  # noqa: E402


class IncompleteRun(Exception):
    """An input is missing or invalid, so the run cannot be scored (exit 2)."""


class MemoryS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}


class CosineVectors:
    """In-memory S3 Vectors: exact cosine distance over stored vectors, honouring filter.snapshot and topK."""

    def __init__(self):
        self.items = {}

    def get_index(self, **kwargs):
        return {"index": {"dimension": 256, "distanceMetric": "cosine"}}

    def put_vectors(self, vectors, **kwargs):
        for vector in vectors:
            data = vector["data"]["float32"]
            self.items[vector["key"]] = (vector, data, math.sqrt(math.sumprod(data, data)))

    def get_vectors(self, keys, **kwargs):
        return {"vectors": [self.items[key][0] for key in keys if key in self.items]}

    def query_vectors(self, queryVector, topK, filter, **kwargs):
        query = queryVector["float32"]
        query_norm = math.sqrt(math.sumprod(query, query))
        hits = [{**vector, "distance": 1 - math.sumprod(query, data) / (query_norm * norm)}
                for vector, data, norm in self.items.values()
                if vector["metadata"]["snapshot"] == filter["snapshot"]]
        # The key breaks distance ties so repeated runs rank identically.
        hits.sort(key=lambda hit: (hit["distance"], hit["key"]))
        return {"vectors": hits[:topK]}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path, what):
    """Return (payload, SHA-256 of the decompressed bytes); gzip is detected by its magic bytes."""
    path = Path(path)
    if not path.is_file():
        raise IncompleteRun(f"missing {what}: {path}")
    raw = path.read_bytes()
    try:
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return json.loads(raw), sha256(raw)
    except (ValueError, OSError, EOFError, zlib.error) as error:
        raise IncompleteRun(f"invalid {what} {path}: {error}") from error


def valid_vector(vector):
    return (isinstance(vector, list) and len(vector) == 256
            and all(type(x) in (int, float) and math.isfinite(x) for x in vector))


def load_embeddings(path):
    data, digest = read_json(path, "embeddings file")
    if not isinstance(data, dict) or not isinstance(data.get("embeddings"), dict):
        raise IncompleteRun(f"embeddings file {path} has no embeddings object")
    vectors = {}
    for key, item in data["embeddings"].items():
        vector = item.get("vector") if isinstance(item, dict) else None
        if not valid_vector(vector):
            raise IncompleteRun(f"recorded embedding {key[:12]} in {path} is not 256 finite floats")
        vectors[key] = vector
    return vectors, digest


def load_golden(path):
    golden, digest = read_json(path, "golden file")
    if not isinstance(golden, list) or not golden:
        raise IncompleteRun(f"golden set {path} is empty or not a JSON list")
    ids = [case_id(case) for case in golden]
    if len(set(ids)) != len(ids):
        raise IncompleteRun(f"golden set {path} has duplicate case ids")
    return golden, digest


def case_id(case):
    return str(case.get("id") or case.get("question")) if isinstance(case, dict) else repr(case)


def load_query_service():
    spec = importlib.util.spec_from_file_location("pulpit_query_service_eval", QUERY_SRC / "query_service.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare_service(payload, mode, embeddings):
    """Publish the payload into in-memory fakes and point a fresh query_service at them."""
    if mode == "replay":
        # Replay must never reach AWS; live modes need the caller's own credentials, e.g. from ~/.aws.
        os.environ["AWS_ACCESS_KEY_ID"] = os.environ["AWS_SECRET_ACCESS_KEY"] = "test"
    service = load_query_service()
    s3, vectors = MemoryS3(), CosineVectors()
    try:
        # The deployed publisher chooses the alias map, so the gate indexes words exactly as production does.
        import publish_vector_archive as publisher
        s3.objects["transcripts/index.json"] = json.dumps(payload).encode()
        with patch.object(publisher.boto3, "client", lambda name, **_: {"s3": s3, "s3vectors": vectors}[name]), \
                contextlib.redirect_stdout(io.StringIO()):
            manifest = publisher.publish(BUCKET, "us-east-1", INDEX_ARN)
        del s3.objects["transcripts/index.json"]
    except Exception as error:
        raise IncompleteRun(f"index payload cannot be published: {error}") from error
    service.RETRIEVAL_BACKEND = "s3vectors"
    service.archive_store = ArchiveStore(s3, vectors, BUCKET)
    service._archive_manifest = manifest
    service.get_sermon_index = lambda: manifest["sermons"]
    if mode != "bedrock":
        service.rerank_evidence_chunks = lambda _question, _analysis, hits: hits

    live_embed = service.embed_text
    recorded = {}

    def embed(text):
        key = sha256(text.encode())
        if mode == "replay":
            if key not in embeddings:
                # Never fall back to lexical-only: a missing key means query expansion changed.
                raise IncompleteRun(f"missing recorded embedding {key[:12]} for {text!r}; re-record embeddings")
            return embeddings[key]
        if key in recorded:
            return recorded[key]["vector"]
        if mode == "record":
            time.sleep(1)  # The Titan quota is per account, so recording must leave room for the live app.
        vector = live_embed(text)
        if not valid_vector(vector):
            raise IncompleteRun(f"live embedding failed for {text!r}")
        recorded[key] = {"text": text, "vector": vector}
        return vector

    service.embed_text = embed
    return service, recorded


def sample_analysis(sample):
    return {
        "type": sample.get("type", "detailed"),
        "subqueries": sample.get("subqueries") or [sample["question"]],
        "scripture_refs": sample.get("scripture_refs", []),
        "language": sample.get("language", "mixed"),
    }


def retrieve(service, case):
    return service.find_relevant_sermons(case["question"], service.DEFAULT_RETRIEVAL_CONFIG, sample_analysis(case))


def result_text(result):
    chunks = " ".join(chunk.get("text", "") for chunk in result.get("matched_chunks", []))
    return " ".join([
        result.get("sermon_id", ""),
        result.get("title", ""),
        result.get("date", ""),
        " ".join(result.get("topics", [])),
        " ".join(result.get("key_themes", [])),
        " ".join(result.get("scripture_references", [])),
        result.get("description", ""),
        chunks,
    ]).lower()


def score_case(case, results):
    """Score one case from sermon IDs and booleans only; no transcript text leaves this function."""
    ids = [result.get("sermon_id", "") for result in results]
    row = {"id": case_id(case), "result_ids": ids}
    expected = case.get("expected_sermon_ids") or []
    terms = [str(term).lower() for term in case.get("expected_terms") or []]
    if terms:
        combined = "\n".join(result_text(result) for result in results)
        row["term_hit"] = any(term in combined for term in terms)
    if case.get("expect_empty"):
        row["abstained"] = row["passed"] = not ids
    elif expected:
        top5 = ids[:5]
        row["recall_at_5"] = sum(sermon_id in top5 for sermon_id in expected) / len(expected)
        row["first_rank"] = next((rank for rank, sid in enumerate(ids, 1) if sid in expected), None)
        row["passed"] = row["recall_at_5"] == 1
    elif terms:
        row["passed"] = row["term_hit"]
    else:
        raise ValueError("case has no expected_sermon_ids, expected_terms, or expect_empty")
    return row


def failure_reason(row):
    if "abstained" in row:
        return f"negative returned {len(row['result_ids'])} results"
    if "recall_at_5" in row:
        return f"expected IDs not all in top 5 (first rank {row['first_rank'] or 'none'})"
    return "no expected term in the results"


def aggregates(rows):
    def mean(values):
        return round(sum(values) / len(values), 6) if values else None

    scored = [row for row in rows if "error" not in row]
    id_rows = [row for row in scored if "recall_at_5" in row]
    return {
        "cases": len(rows),
        "passed": sum(1 for row in scored if row["passed"]),
        "errored": len(rows) - len(scored),
        "mean_recall_at_5": mean([row["recall_at_5"] for row in id_rows]),
        "mrr": mean([1 / row["first_rank"] if row["first_rank"] else 0.0 for row in id_rows]),
        "term_hit_rate": mean([float(row["term_hit"]) for row in scored if "term_hit" in row]),
        "abstention_rate": mean([float(row["abstained"]) for row in scored if "abstained" in row]),
    }


def git_sha():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:
        return None


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
    path.write_bytes(raw)
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index", default=str(DEFAULT_INDEX), help="Export-shaped payload, plain or gzipped")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    parser.add_argument("--embeddings", default=str(DEFAULT_EMBEDDINGS))
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--update-baseline", action="store_true", help="Rewrite the baseline from this run")
    parser.add_argument("--record-embeddings", action="store_true", help="Call Titan and rewrite the recording (AWS)")
    parser.add_argument("--use-bedrock", action="store_true", help="Live embeddings and reranker (AWS)")
    args = parser.parse_args(argv)
    mode = "bedrock" if args.use_bedrock else "record" if args.record_embeddings else "replay"

    problems = []
    golden = payload = None
    embeddings, embeddings_sha = {}, None
    try:
        golden, golden_sha = load_golden(args.golden)
    except IncompleteRun as error:
        problems.append(str(error))
    try:
        payload, index_sha = read_json(args.index, "index")
    except IncompleteRun as error:
        problems.append(f"{error} (build it with scripts/build_eval_fixture.py or pass --index)")
    if mode == "replay":
        try:
            embeddings, embeddings_sha = load_embeddings(args.embeddings)
        except IncompleteRun as error:
            problems.append(f"{error} (record it with --record-embeddings)")
    if not problems:
        try:
            service, recorded = prepare_service(payload, mode, embeddings)
        except IncompleteRun as error:
            problems.append(str(error))
    if problems:
        for problem in problems:
            print(f"INCOMPLETE: {problem}")
        return 2

    rows = []
    for case in golden:
        try:
            rows.append(score_case(case, retrieve(service, case)))
        except Exception as error:
            rows.append({"id": case_id(case), "passed": False, "error": f"{type(error).__name__}: {error}"})
    errors = [row for row in rows if "error" in row]

    if mode == "record" and not errors:
        raw = write_json(args.embeddings, {"model": "amazon.titan-embed-text-v2:0", "dimensions": 256,
                                           "embeddings": recorded})
        embeddings_sha = sha256(raw)
        print(f"Recorded {len(recorded)} query embeddings to {args.embeddings}")
    inputs = {
        "golden_sha256": golden_sha,
        "index_sha256": index_sha,
        # Live embeddings and the live reranker are never comparable with a replayed baseline.
        "embeddings_sha256": None if mode == "bedrock" else embeddings_sha,
    }

    baseline = None
    if Path(args.baseline).is_file():
        try:
            baseline, _ = read_json(args.baseline, "baseline")
        except IncompleteRun as error:
            print(f"INCOMPLETE: {error}")
            return 2
    # A missing or mismatched baseline cannot show a regression or an improvement, only exit 2.
    comparable = baseline is not None and baseline.get("inputs") == inputs
    base_cases = (baseline or {}).get("cases", {}) if comparable or args.update_baseline else {}
    for row in rows:
        known = base_cases.get(row["id"], {}).get("status") == "known_failing"
        row["status"] = ("error" if "error" in row else "improved" if known and row["passed"]
                         else "known_failing" if known else "pass" if row["passed"] else "fail")
    totals = aggregates(rows)

    print(f"Backend: s3vectors | mode: {mode} | cases: {len(rows)}")
    for row in rows:
        rank = row.get("first_rank") or "-"
        recall = f"{row['recall_at_5']:.2f}" if "recall_at_5" in row else "-"
        top = ", ".join(row.get("result_ids", [])[:5]) or "no results"
        print(f"{row['status'].upper():14} {row['id']} | rank={rank} | recall@5={recall} | top={top}")
        if row["status"] == "known_failing":
            print(f"{'':14} known failing: {base_cases[row['id']].get('reason', '')}")
        if row["status"] == "error":
            print(f"{'':14} {row['error']}")
    print("")
    for key, value in totals.items():
        print(f"{key}: {value}")

    messages = []
    if args.update_baseline:
        if errors:
            messages.append(f"refusing to write a baseline: {len(errors)} case(s) errored")
            code = 2
        else:
            cases = {}
            for row in rows:
                entry = {"status": "pass" if row["passed"] else "known_failing", "first_rank": row.get("first_rank")}
                if not row["passed"]:
                    # Keep a reviewed reason across regenerations; otherwise describe the failure.
                    entry["reason"] = (base_cases.get(row["id"], {}).get("reason")
                                       if base_cases.get(row["id"], {}).get("status") == "known_failing"
                                       else None) or failure_reason(row)
                cases[row["id"]] = entry
            write_json(args.baseline, {
                "backend": "s3vectors", "mode": mode, "inputs": inputs, "aggregates": totals, "cases": cases,
                "retrieval_version": service.RETRIEVAL_VERSION,
                "synonym_config_version": service.PACKAGED_SYNONYM_CONFIG.get("version"),
            })
            messages.append(f"baseline written to {args.baseline}")
            code = 0
    else:
        code = 0
        if baseline is None:
            messages.append(f"missing baseline: {args.baseline} (create it with --update-baseline)")
            code = 2
        elif not comparable:
            changed = sorted(k for k in inputs if (baseline.get("inputs") or {}).get(k) != inputs[k])
            messages.append(f"baseline does not match the inputs ({', '.join(changed)}); not comparable")
            code = 2
        for row in errors:
            messages.append(f"case {row['id']} errored: {row['error']}")
            code = 2
        for row in rows:
            if row["status"] == "improved":
                messages.append(f"case {row['id']} improved, update the baseline")
            if row["status"] == "fail" and comparable:
                base_rank = base_cases.get(row["id"], {}).get("first_rank") or "-"
                messages.append(f"REGRESSION {row['id']}: baseline rank {base_rank}, "
                                f"current rank {row.get('first_rank') or '-'}")
        if comparable:
            for metric in ("mean_recall_at_5", "mrr"):
                before, now = baseline.get("aggregates", {}).get(metric), totals[metric]
                if before is not None and (now is None or now < before):
                    messages.append(f"REGRESSION {metric}: baseline {before}, current {now}")
        if code == 0 and any(message.startswith("REGRESSION") for message in messages):
            code = 1

    now = datetime.now(timezone.utc)
    report = {
        "run_id": f"{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}",
        "timestamp": now.isoformat(),
        "git_sha": git_sha(),
        "backend": "s3vectors",
        "mode": mode,
        "reranker": "bedrock" if mode == "bedrock" else "identity",
        "retrieval_version": service.RETRIEVAL_VERSION,
        "synonym_config_version": service.PACKAGED_SYNONYM_CONFIG.get("version"),
        "inputs": inputs,
        "aggregates": totals,
        "cases": rows,
        "messages": messages,
        "exit_code": code,
    }
    report_path = Path(REPORT_DIR) / f"retrieval-{report['run_id']}.json"
    write_json(report_path, report)
    print("")
    for message in messages:
        print(message)
    print(f"Report: {report_path}")
    print(f"Exit code: {code}")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Python exits 1 on a traceback, which would read as a measured regression.
        traceback.print_exc()
        sys.exit(2)
