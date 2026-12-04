#!/usr/bin/env python3
"""Build eval/fixture/archive.json.gz: every expected sermon plus the hardest distractors.

    python3 scripts/build_eval_fixture.py --export /path/to/transcripts/index.json

Distractors are the sermons ranking in the top 10 on the full export for each golden query,
ranked by the same offline s3vectors path and recorded embeddings the gate uses. Exit 2 when
an input is missing or the expected sermons alone break the cap.
"""

import argparse
import gzip
import json
import sys
from pathlib import Path

import evaluate_retrieval as gate

# The same fields build_snapshot discards, so the fixture ranks exactly as the export would.
DROP_SERMON_FIELDS = {"embedding", "transcript", "search_text"}
DROP_CHUNK_FIELDS = {"search_text", "english_tokens", "korean_tokens"}


def slim(sermon):
    kept = {key: value for key, value in sermon.items() if key not in DROP_SERMON_FIELDS}
    kept["chunks"] = [{key: value for key, value in chunk.items() if key not in DROP_CHUNK_FIELDS}
                      for chunk in sermon["chunks"]]
    return kept


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--export", required=True, help="Full transcripts/index.json export, plain or gzipped")
    parser.add_argument("--golden", default=str(gate.DEFAULT_GOLDEN))
    parser.add_argument("--embeddings", default=str(gate.DEFAULT_EMBEDDINGS))
    parser.add_argument("--out", default=str(gate.DEFAULT_INDEX))
    parser.add_argument("--max-sermons", type=int, default=60)
    parser.add_argument("--max-mb", type=float, default=10.0)
    args = parser.parse_args(argv)
    max_bytes = int(args.max_mb * 1024 * 1024)

    try:
        payload, _ = gate.read_json(args.export, "export")
        golden, _ = gate.load_golden(args.golden)
        embeddings, _ = gate.load_embeddings(args.embeddings)
        service, _ = gate.prepare_service(payload, "replay", embeddings)
        by_id = {sermon["sermon_id"]: sermon for sermon in payload["sermons"]}
        expected = list(dict.fromkeys(sid for case in golden for sid in case.get("expected_sermon_ids") or []))
        missing = [sid for sid in expected if sid not in by_id]
        if missing:
            raise gate.IncompleteRun(f"expected sermons not in the export: {', '.join(missing)}")
        if len(expected) > args.max_sermons:
            raise gate.IncompleteRun(f"{len(expected)} expected sermons exceed the {args.max_sermons}-sermon cap")
        # The answer path keeps 5 sermons; hard distractors are the top 10 on the full archive.
        service.TOP_K = 10
        best_rank = {}
        for case in golden:
            for rank, result in enumerate(gate.retrieve(service, case), 1):
                sid = result["sermon_id"]
                if sid not in expected:
                    best_rank[sid] = min(best_rank.get(sid, rank), rank)
    except gate.IncompleteRun as error:
        print(f"INCOMPLETE: {error}")
        return 2

    distractors = sorted(best_rank, key=lambda sid: (best_rank[sid], sid))
    kept = distractors[:args.max_sermons - len(expected)]
    while True:
        chosen = set(expected) | set(kept)
        fixture = {"generated_at": payload.get("generated_at", ""),
                   "sermons": [slim(s) for s in payload["sermons"] if s["sermon_id"] in chosen]}
        raw = json.dumps(fixture, ensure_ascii=False, sort_keys=True).encode()
        body = gzip.compress(raw, mtime=0)
        if len(body) <= max_bytes or not kept:
            break
        kept.pop()  # lowest-ranked distractor goes first
    if len(body) > max_bytes:
        print(f"INCOMPLETE: expected sermons alone are {len(body)} bytes, over the {max_bytes}-byte cap")
        return 2

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_bytes(body)
    print(f"Wrote {args.out} ({len(body)} bytes)")
    print(f"Fixture payload sha256: {gate.sha256(raw)}")
    print(f"Sermons: {len(fixture['sermons'])} ({len(expected)} expected, {len(kept)} distractors)")
    print(f"Chunks: {sum(len(s['chunks']) for s in fixture['sermons'])}")
    print(f"Distractors dropped by the cap: {len(distractors) - len(kept)}")
    print(f"Source export generated_at: {payload.get('generated_at', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
