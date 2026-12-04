#!/usr/bin/env python3
"""Offline tests for the retrieval quality gate and the eval fixture builder."""

import contextlib
import gzip
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_eval_fixture as builder  # noqa: E402
import evaluate_end_to_end as end_to_end  # noqa: E402
import evaluate_retrieval as gate  # noqa: E402
import publish_vector_archive as publisher  # noqa: E402

# Query words and the vector dimension a fake embedder lights up for each.
KEYWORD_DIMS = {"grace": 0, "은혜": 0, "money": 1, "돈": 1}


def vec(**dims):
    vector = [0.01] * 256
    for name, weight in dims.items():
        vector[int(name[1:])] += weight
    return vector


def fake_embed(text):
    vector = [0.01] * 256
    for word, dim in KEYWORD_DIMS.items():
        if word in text.lower():
            vector[dim] += 1.0
    return vector


def sermon(sid, title, text, embedding):
    return {"sermon_id": sid, "title": title, "date": "2026-01-01", "transcript": "full text " * 50,
            "chunks": [{"chunk_id": f"{sid}:0", "chunk_index": 0, "text": text, "embedding": embedding,
                        "search_text": text}]}


def archive():
    # g1..g4 get steadily less similar to a grace query; only g1 says "grace" or 은혜.
    return {"generated_at": "2026-10-07", "sermons": [
        sermon("g1", "은혜의 복음", "하나님의 은혜 grace", vec(d0=1)),
        sermon("g2", "자비", "자비로운 사람들", vec(d0=0.9, d6=0.45)),
        sermon("g3", "용서", "용서의 길을 걷다", vec(d0=0.7, d6=0.7)),
        sermon("g4", "인내", "인내하는 마음", vec(d0=0.5, d6=0.85)),
        sermon("money", "돈", "돈을 사랑하지 말라 money", vec(d1=1)),
        sermon("prayer", "기도", "기도의 능력", vec(d2=1)),
    ]}


def golden():
    return [
        {"id": "grace-semantic", "question": "how does god give grace to sinners",
         "subqueries": ["grace", "은혜"], "expected_sermon_ids": ["g1"], "expected_terms": ["은혜"]},
        {"id": "money-keyword", "question": "money", "subqueries": ["money", "돈"],
         "expected_sermon_ids": ["money"]},
        {"id": "negative-keyword", "question": "dinosaur", "subqueries": ["dinosaur"], "expect_empty": True},
    ]


def patched_service(wrap=None, **overrides):
    """Load the real query_service, then swap in fakes for model calls and any overrides."""
    real_load = gate.load_query_service

    def load():
        service = real_load()
        service.embed_text = fake_embed
        for name, value in overrides.items():
            setattr(service, name, value)
        if wrap:
            wrap(service)
        return service
    return patch.object(gate, "load_query_service", load)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.index = self.dir / "archive.json.gz"
        self.index.write_bytes(gzip.compress(json.dumps(archive()).encode()))
        self.golden = self.dir / "golden.json"
        self.golden.write_text(json.dumps(golden()))
        self.embeddings = self.dir / "embeddings.json"
        self.baseline = self.dir / "baseline.json"
        self.reports = self.dir / "reports"
        report_dir = patch.object(gate, "REPORT_DIR", self.reports)
        report_dir.start()
        self.addCleanup(report_dir.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_gate(self, *extra, **overrides):
        argv = ["--index", str(self.index), "--golden", str(self.golden),
                "--embeddings", str(self.embeddings), "--baseline", str(self.baseline), *extra]
        out = io.StringIO()
        with patched_service(**overrides), contextlib.redirect_stdout(out):
            code = gate.main(argv)
        return code, out.getvalue()

    def record_and_baseline(self, **overrides):
        self.assertEqual(self.run_gate("--record-embeddings", "--update-baseline", **overrides)[0], 0)

    def latest_report(self):
        return json.loads(sorted(self.reports.glob("*.json"), key=lambda p: p.stat().st_mtime_ns)[-1].read_text())

    def hide(self, *sermon_ids):
        config = {**gate.load_query_service().DEFAULT_RETRIEVAL_CONFIG, "hiddenSermons": list(sermon_ids)}
        return {"DEFAULT_RETRIEVAL_CONFIG": config}

    def test_exit_0_on_production_path_with_replayed_embeddings(self):
        self.record_and_baseline()
        recording = json.loads(self.embeddings.read_text())["embeddings"]
        self.assertTrue(recording)
        self.assertTrue(all(len(item["vector"]) == 256 for item in recording.values()))
        code, out = self.run_gate()
        self.assertEqual(code, 0, out)
        report = self.latest_report()
        self.assertEqual((report["backend"], report["mode"], report["reranker"]), ("s3vectors", "replay", "identity"))
        self.assertEqual(report["aggregates"]["passed"], 3)
        self.assertEqual(report["aggregates"]["mean_recall_at_5"], 1.0)
        self.assertEqual(report["aggregates"]["abstention_rate"], 1.0)
        grace = next(row for row in report["cases"] if row["id"] == "grace-semantic")
        self.assertEqual(grace["result_ids"][:2], ["g1", "g2"])  # ranked by true similarity
        self.assertNotIn("하나님의", json.dumps(report, ensure_ascii=False))  # IDs and scores only, no text

    def test_end_to_end_scores_live_rerank_and_citations_without_text_in_report(self):
        self.record_and_baseline()

        class FakeBedrock:
            def converse(self, **kwargs):
                text = kwargs["messages"][0]["content"][0]["text"]
                if kwargs["modelId"] == "judge":
                    reply = ('{"claims": [{"claim": "God gives grace", "evidence": "SERMON 1"},'
                             ' {"claim": "grace is earned", "evidence": null},'
                             ' {"claim": "made up", "evidence": "없는 문장"}]}')
                else:
                    reply = '{"candidate_ids":[1]}' if "rerank" in text else '#### [은혜의 복음]\n- 하나님의 은혜'
                return {"output": {"message": {"content": [{"text": reply}]}}}

        def fake_bedrock(service):
            service.bedrock = FakeBedrock()
        out = io.StringIO()
        with patched_service(wrap=fake_bedrock), patch("time.sleep"), contextlib.redirect_stdout(out):
            code = end_to_end.main(["--index", str(self.index), "--cases", str(self.golden),
                                    "--embeddings", str(self.embeddings), "--guardrail-id", "g", "--judge-model", "judge"])
        self.assertEqual(code, 0, out.getvalue())
        report_path = next(path for path in self.reports.glob("end-to-end-*.json") if "answers" not in path.name)
        report = json.loads(report_path.read_text())
        self.assertEqual(report["summary"]["passed"], 3)
        self.assertEqual(report["summary"]["answered"], 2)  # the negative abstained, so no answer call
        self.assertEqual(report["summary"]["faithfulness"], {"judged": 2, "judge_errors": 0, "answers_fully_supported": 0,
                                                             "claims": 6, "unsupported_claims": 2,
                                                             "quotes_not_found": 2})
        grace = next(row for row in report["cases"] if row["id"] == "grace-semantic")
        self.assertEqual(grace["citation"]["status"], "pass")
        money = next(row for row in report["cases"] if row["id"] == "money-keyword")
        self.assertEqual(money["citation"]["status"], "fail")  # cites a sermon that was not retrieved
        self.assertNotIn("하나님의", report_path.read_text())  # answer text stays in the answers file
        self.assertNotIn("grace is earned", report_path.read_text())
        self.assertIn("하나님의", next(self.reports.glob("end-to-end-*-answers.json")).read_text())

    def test_exit_1_names_the_regressed_case_with_ranks(self):
        self.record_and_baseline()
        code, out = self.run_gate(**self.hide("g1"))
        self.assertEqual(code, 1, out)
        self.assertIn("REGRESSION grace-semantic: baseline rank 1, current rank -", out)
        self.assertIn("REGRESSION mean_recall_at_5", out)

    def test_known_failing_is_never_a_pass_and_improvement_is_reported(self):
        self.record_and_baseline(**self.hide("money"))
        baseline = json.loads(self.baseline.read_text())
        self.assertEqual(baseline["cases"]["money-keyword"]["status"], "known_failing")
        self.assertIn("first rank none", baseline["cases"]["money-keyword"]["reason"])
        code, out = self.run_gate(**self.hide("money"))
        self.assertEqual(code, 0, out)
        self.assertIn("KNOWN_FAILING  money-keyword", out)
        self.assertIn("known failing: expected IDs not all in top 5", out)
        self.assertEqual(self.latest_report()["aggregates"]["passed"], 2)
        code, out = self.run_gate()
        self.assertEqual(code, 0, out)
        self.assertIn("case money-keyword improved, update the baseline", out)

    def test_exit_2_missing_index(self):
        self.index.unlink()
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("missing index", out)

    def test_exit_2_missing_baseline(self):
        self.record_and_baseline()
        self.baseline.unlink()
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("missing baseline", out)
        code, out = self.run_gate(**self.hide("g1"))
        self.assertEqual(code, 2)
        self.assertIn("FAIL           grace-semantic", out)
        self.assertNotIn("REGRESSION", out)  # nothing to regress from

    def test_exit_2_corrupt_inputs(self):
        self.record_and_baseline()
        self.baseline.write_text("{")
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("invalid baseline", out)
        self.index.write_bytes(self.index.read_bytes()[:100])
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("invalid index", out)

    def test_unexpected_crash_exits_2_not_1(self):
        self.record_and_baseline()
        # A directory as the baseline target makes main() raise outside its own handling.
        result = subprocess.run([sys.executable, gate.__file__, "--index", str(self.index), "--golden", str(self.golden),
                                 "--embeddings", str(self.embeddings), "--baseline", str(self.dir), "--update-baseline"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("IsADirectoryError", result.stderr)

    def test_snapshot_is_built_by_the_deployed_publisher(self):
        with patch.object(publisher, "publish_snapshot", wraps=publisher.publish_snapshot) as publish:
            service, _ = gate.prepare_service(archive(), "record", {})
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(service._archive_manifest["chunk_count"], 6)
        # The index must normalise English forms with the same map the query side uses.
        self.assertEqual(publish.call_args.args[5], service.ENGLISH_LEXICAL_ALIASES)

    def test_exit_2_missing_embedding_never_falls_back_to_lexical(self):
        self.record_and_baseline()
        data = json.loads(self.embeddings.read_text())
        data["embeddings"].pop(sorted(data["embeddings"])[0])
        self.embeddings.write_text(json.dumps(data))
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("missing recorded embedding", out)
        self.embeddings.unlink()
        self.assertEqual(self.run_gate()[0], 2)

    def test_exit_2_invalid_recorded_vector(self):
        self.record_and_baseline()
        data = json.loads(self.embeddings.read_text())
        key = sorted(data["embeddings"])[0]
        for bad in ([0.1] * 255, [float("nan")] * 256):
            data["embeddings"][key]["vector"] = bad
            self.embeddings.write_text(json.dumps(data))
            code, out = self.run_gate()
            self.assertEqual(code, 2)
            self.assertIn("not 256 finite floats", out)

    def test_exit_2_hash_mismatch(self):
        self.record_and_baseline()
        changed = archive()
        changed["generated_at"] = "2026-10-08"
        self.index.write_bytes(gzip.compress(json.dumps(changed).encode()))
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("baseline does not match the inputs (index_sha256)", out)

    def test_exit_2_when_a_case_raises(self):
        self.record_and_baseline()
        def flaky(service):
            original = service.find_relevant_sermons

            def find(question, *args):
                if question == "money":
                    raise RuntimeError("boom")
                return original(question, *args)
            service.find_relevant_sermons = find
        code, out = self.run_gate(wrap=flaky)
        self.assertEqual(code, 2)
        self.assertIn("case money-keyword errored: RuntimeError: boom", out)
        self.assertEqual(self.latest_report()["aggregates"]["errored"], 1)
        self.assertEqual(self.run_gate("--update-baseline")[0], 0)

    def test_exit_2_empty_golden_set(self):
        self.golden.write_text("[]")
        code, out = self.run_gate()
        self.assertEqual(code, 2)
        self.assertIn("empty", out)

    def test_bedrock_mode_keeps_live_reranker_and_is_not_comparable_with_replay(self):
        self.record_and_baseline()
        calls = []
        code, out = self.run_gate("--use-bedrock", rerank_evidence_chunks=lambda q, a, hits: calls.append(q) or hits)
        self.assertEqual(code, 2)
        self.assertIn("embeddings_sha256", out)
        self.assertTrue(calls)
        self.assertEqual((self.latest_report()["mode"], self.latest_report()["reranker"]), ("bedrock", "bedrock"))

    def test_two_runs_produce_identical_reports(self):
        self.record_and_baseline()
        reports = []
        for _ in range(2):
            self.assertEqual(self.run_gate()[0], 0)
            report = self.latest_report()
            reports.append({k: v for k, v in report.items() if k not in {"run_id", "timestamp"}})
        self.assertEqual(reports[0], reports[1])


class CosineVectorsTests(unittest.TestCase):
    def test_ranks_by_true_similarity_and_honours_snapshot_and_top_k(self):
        vectors = gate.CosineVectors()
        vectors.put_vectors([
            {"key": "a", "data": {"float32": vec(d0=1)}, "metadata": {"snapshot": "s1"}},
            {"key": "b", "data": {"float32": vec(d0=1, d1=1)}, "metadata": {"snapshot": "s1"}},
            {"key": "c", "data": {"float32": vec(d1=1)}, "metadata": {"snapshot": "s1"}},
            {"key": "old", "data": {"float32": vec(d0=1)}, "metadata": {"snapshot": "s0"}},
        ])
        hits = vectors.query_vectors(queryVector={"float32": vec(d0=1)}, topK=2, filter={"snapshot": "s1"})["vectors"]
        self.assertEqual([hit["key"] for hit in hits], ["a", "b"])
        self.assertAlmostEqual(hits[0]["distance"], 0.0)
        self.assertLess(hits[0]["distance"], hits[1]["distance"])


class FixtureBuilderTests(unittest.TestCase):
    def test_keeps_expected_adds_top_ranked_distractors_and_respects_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            export, golden_path = tmp / "index.json", tmp / "golden.json"
            embeddings, out_path = tmp / "embeddings.json", tmp / "fixture" / "archive.json.gz"
            export.write_text(json.dumps(archive()))
            golden_path.write_text(json.dumps(golden()))
            with patched_service(), contextlib.redirect_stdout(io.StringIO()), patch.object(gate, "REPORT_DIR", tmp):
                gate.main(["--index", str(export), "--golden", str(golden_path), "--embeddings", str(embeddings),
                           "--baseline", str(tmp / "baseline.json"), "--record-embeddings"])
            argv = ["--export", str(export), "--golden", str(golden_path), "--embeddings", str(embeddings),
                    "--out", str(out_path), "--max-sermons", "4"]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(builder.main(argv), 0)
            fixture = json.loads(gzip.decompress(out_path.read_bytes()))
            self.assertEqual([s["sermon_id"] for s in fixture["sermons"]], ["g1", "g2", "g3", "money"])
            self.assertNotIn("transcript", fixture["sermons"][0])
            self.assertNotIn("search_text", fixture["sermons"][0]["chunks"][0])
            self.assertIn("embedding", fixture["sermons"][0]["chunks"][0])
            self.assertEqual(fixture["generated_at"], "2026-10-07")
            self.assertIn("Distractors dropped by the cap: 1", out.getvalue())
            self.assertIn("Fixture payload sha256: " + gate.read_json(out_path, "fixture")[1], out.getvalue())

            full_size = out_path.stat().st_size
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(builder.main(argv + ["--max-mb", str((full_size - 1) / 1024 / 1024)]), 0)
                self.assertEqual(builder.main(argv[:-2] + ["--max-sermons", "1"]), 2)
                self.assertEqual(builder.main(argv + ["--max-mb", "0.0001"]), 2)
            kept = json.loads(gzip.decompress(out_path.read_bytes()))["sermons"]
            self.assertEqual([s["sermon_id"] for s in kept], ["g1", "g2", "money"])  # lowest-ranked g3 went first
            self.assertIn("Distractors dropped by the cap: 2", out.getvalue())

if __name__ == "__main__":
    unittest.main()
