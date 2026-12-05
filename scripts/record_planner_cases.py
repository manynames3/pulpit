#!/usr/bin/env python3
"""Copy a case file with its hand-written subqueries replaced by live planner output (local only, calls Bedrock).

    python3 scripts/record_planner_cases.py --cases eval/retrieval-golden.json --out eval/planner-golden.json

Only questions are sent to the planner. The answer cache is bypassed, and a Bedrock error aborts the run
instead of being recorded as the planner's fallback. Score the result with evaluate_retrieval.py --golden.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import evaluate_retrieval as gate


class StrictClient:
    """Pass converse through, keeping the error that analyze_question would swallow."""

    def __init__(self, client):
        self.client, self.error = client, None

    def converse(self, **kwargs):
        time.sleep(1)  # The quota is per account, so recording must leave room for the live app.
        return self.keep_error(self.client.converse, kwargs)

    def apply_guardrail(self, **kwargs):  # Claude-API answer models are screened by the guardrail directly
        return self.keep_error(self.client.apply_guardrail, kwargs)

    def keep_error(self, method, kwargs):
        try:
            return method(**kwargs)
        except Exception as error:
            self.error = error
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    service = gate.load_query_service()
    service.get_intermediate_cache = lambda *args, **kwargs: None
    service.put_intermediate_cache = lambda *args, **kwargs: None
    client = StrictClient(service.bedrock)
    cases = []
    for case in gate.load_golden(args.cases)[0]:
        analysis = service.analyze_question(case["question"], client)
        if client.error:
            print(f"INCOMPLETE: planner call failed for {gate.case_id(case)}: {client.error}")
            return 2
        cases.append({**case, **analysis})
    Path(args.out).write_text(json.dumps(cases, ensure_ascii=False, indent=1) + "\n")
    print(f"Wrote {len(cases)} cases to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
