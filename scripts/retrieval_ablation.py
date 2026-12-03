#!/usr/bin/env python3
"""Compare hybrid, lexical-only and semantic-only retrieval offline on one split of a case file.

    python3 scripts/retrieval_ablation.py --index EXPORT --cases eval/retrieval-heldout.json --split dev

Replays recorded query embeddings, so no AWS call is made and the reranker is the identity.
Intervals are 95% percentile bootstraps that resample whole passages or topics, because the Korean and
English questions about one passage are not independent. Output has aggregates only.
"""

import argparse
import collections
import contextlib
import io
import random
import re
import sys

import evaluate_retrieval as gate

DRAWS = 2000


def ablate(service, arm):
    store = service.archive_store
    if arm == "lexical":
        store.semantic_candidates = lambda *args, **kwargs: []
    if arm == "semantic":
        store.lexical_candidates = lambda *args, **kwargs: []
        service.chunk_lexical_match_score = lambda *args, **kwargs: 0.0
        # Keyword questions keep only lexical hits; without a lexical arm that filter would drop everything.
        service.is_literal_keyword_query = lambda question: False
        service.MIN_SEMANTIC_ONLY_SCORE = 0.0


def cluster(case):
    topic = re.sub(r"^negative-(ko-)?(keyword|question)-", "", case["id"])
    return tuple(case.get("expected_sermon_ids") or [topic])


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def interval(rows, key, seed=0):
    """(mean, low, high) of rows' key, resampling clusters with replacement."""
    groups = collections.defaultdict(list)
    for row in rows:
        if key in row:
            groups[row["cluster"]].append(row[key])
    if not groups:
        return None
    groups = list(groups.values())
    rng = random.Random(seed)
    draws = sorted(mean(v for group in rng.choices(groups, k=len(groups)) for v in group) for _ in range(DRAWS))
    return mean(v for group in groups for v in group), draws[int(DRAWS * 0.025)], draws[int(DRAWS * 0.975) - 1]


def run(payload, embeddings, cases, arm):
    service, _ = gate.prepare_service(payload, "replay", embeddings)
    ablate(service, arm)
    rows = []
    for case in cases:
        with contextlib.redirect_stdout(io.StringIO()):
            scored = gate.score_case(case, gate.retrieve(service, case))
        row = {"id": scored["id"], "cluster": cluster(case)}
        if "recall_at_5" in scored:
            row["recall_at_1"] = float(scored["first_rank"] == 1)
            row["recall_at_5"] = scored["recall_at_5"]
            row["mrr"] = 1 / scored["first_rank"] if scored["first_rank"] else 0.0
        if "abstained" in scored:
            row["abstention"] = float(scored["abstained"])
        rows.append(row)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index", required=True)
    parser.add_argument("--cases", default=str(gate.ROOT / "eval" / "retrieval-heldout.json"))
    parser.add_argument("--embeddings", default=str(gate.ROOT / "eval" / "heldout-embeddings.json"))
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--arms", nargs="+", default=["hybrid", "lexical", "semantic"])
    parser.add_argument("--rows", action="store_true", help="Also print failing case ids (dev only)")
    args = parser.parse_args(argv)
    if args.rows and args.split == "test":
        parser.error("--rows would show test cases; tune on dev only")
    payload, index_sha = gate.read_json(args.index, "index")
    embeddings, _ = gate.load_embeddings(args.embeddings)
    cases = [case for case in gate.load_golden(args.cases)[0] if case["split"] == args.split]
    print(f"split: {args.split} | cases: {len(cases)} | clusters: {len({cluster(c) for c in cases})} | "
          f"index {index_sha[:12]}")
    for arm in args.arms:
        rows = run(payload, embeddings, cases, arm)
        cells = []
        for key in ("recall_at_1", "recall_at_5", "mrr", "abstention"):
            value = interval(rows, key)
            cells.append(f"{key} {value[0]:.3f} [{value[1]:.3f}, {value[2]:.3f}]" if value else f"{key} -")
        print(f"{arm:9} " + " | ".join(cells))
        if args.rows:
            print("  missed@5:", " ".join(r["id"] for r in rows if r.get("recall_at_5") == 0) or "none")
            print("  answered negatives:", " ".join(r["id"] for r in rows if r.get("abstention") == 0) or "none")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except gate.IncompleteRun as error:
        print(f"INCOMPLETE: {error}")
        sys.exit(2)
