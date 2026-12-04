#!/usr/bin/env python3
"""Measure how closely live S3 Vectors search agrees with the exact cosine search the offline gate uses.

    python3 scripts/compare_vector_search.py --index EXPORT --manifest MANIFEST --embeddings FILE [FILE ...]

Local only and read-only: it sends recorded query vectors, never text, and prints aggregates.
EXPORT must be the payload the manifest's snapshot was published from.
"""

import argparse
import sys
import time

import boto3

import evaluate_retrieval as gate


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--embeddings", nargs="+", required=True)
    args = parser.parse_args()
    manifest, _ = gate.read_json(args.manifest, "manifest")
    payload, _ = gate.read_json(args.index, "index")
    exact = gate.CosineVectors()
    exact.put_vectors([{"key": f"{manifest['snapshot']}:{chunk['chunk_id']}", "data": {"float32": chunk["embedding"]},
                        "metadata": {"snapshot": manifest["snapshot"]}}
                       for sermon in payload["sermons"] for chunk in sermon["chunks"]])
    queries = {}
    for path in args.embeddings:
        queries.update(gate.load_embeddings(path)[0])
    live = boto3.client("s3vectors", region_name=manifest["index_arn"].split(":")[3])
    overlap, top5, gap, short = [], [], 0.0, 0
    for vector in queries.values():
        request = {"queryVector": {"float32": vector}, "topK": 100, "filter": {"snapshot": manifest["snapshot"]}}
        wanted = exact.query_vectors(**request)["vectors"]
        found = live.query_vectors(indexArn=manifest["index_arn"], returnDistance=True, **request)["vectors"]
        distances = {hit["key"]: hit["distance"] for hit in wanted}
        keys = {hit["key"] for hit in found}
        short += len(found) < len(wanted)
        overlap.append(len(keys & set(distances)) / len(wanted))
        top5.append(len(keys & {hit["key"] for hit in wanted[:5]}) / 5)
        gap = max([gap] + [abs(hit["distance"] - distances[hit["key"]]) for hit in found if hit["key"] in distances])
        time.sleep(0.2)
    print(f"snapshot {manifest['snapshot']} | chunks {len(exact.items)} | queries {len(queries)}")
    print(f"exact top-100 found by live top-100: mean {sum(overlap) / len(overlap):.4f}, min {min(overlap):.2f}")
    print(f"exact top-5 found by live top-100: mean {sum(top5) / len(top5):.4f}, min {min(top5):.2f}")
    print(f"largest distance difference on shared keys: {gap:.6f} | queries with fewer live results: {short}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
