#!/usr/bin/env python3
"""Measure the live reranker and answer model on recorded planner output (local only, calls Bedrock).

A "claude-" --answer-model calls the Claude API with ANTHROPIC_API_KEY, an `ant auth login` profile, or the key in
the SSM parameter named by ANTHROPIC_API_KEY_PARAM.

    python3 scripts/evaluate_end_to_end.py --index /path/to/transcripts/index.json --guardrail-id ID

Retrieval runs exactly as in the gate (deployed publisher, in-memory fakes, recorded query embeddings,
recorded planner output). Only the reranker and the answer model are live, with the deployed model IDs and
guardrail, so the retrieval half is comparable with evaluate_retrieval.py and the answers are checked with the
same report-only citation check the Lambda runs. Transcript excerpts go to Bedrock in the owner's account, as
in production. With --judge-model a stronger model quotes the excerpt span behind each answer claim, and the
script checks each quote is really in the excerpts; claims with no span count as unsupported. The report
fields are IDs, ranks, scores and counts; answer text, claims and quotes are written only to the
gitignored eval/reports/ directory. Exit codes: 0 complete, 2 incomplete (a Bedrock call failed).
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import botocore.exceptions

import evaluate_retrieval as gate
from record_planner_cases import StrictClient

DEPLOYED_ANSWER_MODEL = "claude-haiku-5-5"  # environments/dev/terraform.tfvars
JUDGE_PROMPT = """You check whether an answer is supported by the sermon excerpts it was written from. The excerpts are
speech-to-text transcripts in Korean, often with recognition errors.
List the answer's claims about what the sermons or the pastor say. Ignore headings, citations, and statements that the
excerpts do not cover a topic. For each claim, search the whole excerpt text for support and copy the shortest exact
span (5 to 40 characters, copied character for character from the excerpts, not translated) that states or clearly
implies it. A translation or paraphrase of the excerpts counts as supported. Use null only if no span supports it.
Return ONLY a JSON object:
{"claims": [{"claim": "<short English paraphrase>", "evidence": "<exact excerpt span>" or null}]}

EXCERPTS AND QUESTION:
%s

ANSWER:
%s"""


def squash(text):
    return re.sub(r"[\s.,!?·…\"'“”‘’]", "", text or "")


def judge(service, model, prompt, answer):
    """Ask a different, stronger model for each claim's supporting span; code checks every span is really there."""
    time.sleep(12)  # judge models carry small per-minute request quotas (5 for Opus 4.6 here)
    resp = service.bedrock.converse(modelId=model, messages=[{"role": "user", "content": [{"text": JUDGE_PROMPT % (prompt, answer)}]}],
                                    inferenceConfig={"maxTokens": 6000, "temperature": 0.0})
    raw = resp["output"]["message"]["content"][0]["text"]
    parsed = service.extract_json_object(raw)
    claims = parsed.get("claims") if isinstance(parsed, dict) else None
    if not isinstance(claims, list) or not all(isinstance(claim, dict) for claim in claims):
        return {"error": "judge reply was not the expected JSON"}, raw
    context = squash(prompt)
    for claim in claims:
        evidence = claim.get("evidence")
        # A quoted span that is not in the excerpts means the judge's "supported" cannot be trusted.
        claim["status"] = "unsupported" if not evidence else "quoted" if squash(evidence) in context else "quote_not_found"
    count = lambda status: sum(claim["status"] == status for claim in claims)
    return {"claims": len(claims), "unsupported": count("unsupported"), "quote_not_found": count("quote_not_found")}, claims


def run_case(service, case, judge_model=None):
    """One case through live rerank and answer; mirrors steps 3 and 4 of query_service.answer_question."""
    sermons = service.find_relevant_sermons(case["question"], service.DEFAULT_RETRIEVAL_CONFIG,
                                            gate.sample_analysis(case))
    row = gate.score_case(case, sermons)
    if not sermons:
        return row, None
    language = service.answer_language_for_question(case["question"])
    prompt = f"{service.build_sermon_context(sermons)}\n\nQuestion: {case['question']}"
    raw = service.invoke_bedrock(prompt, language)
    answer = service.repair_citations(raw, sermons)
    check = service.check_citations(answer, sermons)
    row["citation"] = {"status": check["status"], "reason": check.get("reason"), "repaired": answer != raw,
                       "citations": len(check["citations"]), "unresolved": len(check["unresolved"])}
    if judge_model:
        row["faithfulness"], claims = judge(service, judge_model, prompt, answer)
        # The context is kept (gitignored) so a person can check the judge against what the answer model saw.
        return row, {"answer": answer, "claims": claims, "context": prompt}
    return row, answer


def summarize(rows):
    answered = [row["citation"] for row in rows if "citation" in row]
    statuses = {}
    for citation in answered:
        statuses[citation["status"]] = statuses.get(citation["status"], 0) + 1
    judged = [row["faithfulness"] for row in rows if "claims" in row.get("faithfulness", {})]
    faithfulness = {"judged": len(judged), "judge_errors": sum("error" in row.get("faithfulness", {}) for row in rows),
                    "answers_fully_supported": sum(not item["unsupported"] and not item["quote_not_found"] for item in judged),
                    "claims": sum(item["claims"] for item in judged),
                    "unsupported_claims": sum(item["unsupported"] for item in judged),
                    "quotes_not_found": sum(item["quote_not_found"] for item in judged)} if judged else None
    return {**gate.aggregates(rows), "answered": len(answered), "citation_status": statuses, "faithfulness": faithfulness}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index", required=True, help="Full transcripts/index.json export")
    parser.add_argument("--cases", default=str(gate.ROOT / "eval" / "planner-v21-golden.json"))
    parser.add_argument("--embeddings", default=str(gate.ROOT / "eval" / "planner-v21-golden-embeddings.json"))
    parser.add_argument("--guardrail-id", required=True)
    parser.add_argument("--guardrail-version", default="DRAFT")
    parser.add_argument("--answer-model", default=DEPLOYED_ANSWER_MODEL)
    parser.add_argument("--judge-model", help="Bedrock model that counts unsupported claims, e.g. us.anthropic.claude-opus-4-6-v1")
    args = parser.parse_args(argv)

    os.environ.update(BEDROCK_MODEL_ANSWER=args.answer_model, GUARDRAIL_ID=args.guardrail_id,
                      GUARDRAIL_VERSION=args.guardrail_version)
    payload, _ = gate.read_json(args.index, "export")
    cases, _ = gate.load_golden(args.cases)
    embeddings, _ = gate.load_embeddings(args.embeddings)
    # "bedrock" mode keeps the live reranker; embeddings are replayed so retrieval matches the gate.
    service, _ = gate.prepare_service(payload, "bedrock", embeddings)
    service.embed_text = lambda text: embeddings[gate.sha256(text.encode())]
    service.get_intermediate_cache = lambda *args, **kwargs: None
    service.put_intermediate_cache = lambda *args, **kwargs: None
    client = service.bedrock = StrictClient(service.bedrock)  # paced, and keeps errors the reranker swallows

    rows, answers = [], {}
    for case in cases:
        try:
            row, answer = run_case(service, case, args.judge_model)
        except botocore.exceptions.ClientError:  # StrictClient kept the error, e.g. the judge's daily token quota
            pass
        except service.AnswerUnavailable as error:  # Claude API outage, throttling or refusal
            client.error = client.error or error
        if client.error:
            print(f"INCOMPLETE: Bedrock call failed for {gate.case_id(case)}: {client.error}")
            return 2
        rows.append(row)
        if answer is not None:
            answers[row["id"]] = answer
        citation = row.get("citation", {})
        print(f"{'PASS' if row['passed'] else 'FAIL':<6} {row['id']} | top={', '.join(row['result_ids'][:5]) or 'none'}"
              f" | citations={citation.get('status', '-')}")

    summary = summarize(rows)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    gate.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = gate.REPORT_DIR / f"end-to-end-{stamp}.json"
    gate.write_json(report, {"git_sha": gate.git_sha(), "answer_model": args.answer_model, "judge_model": args.judge_model,
                             "reranker_model": service.RERANKER_MODEL_ID, "summary": summary, "cases": rows})
    gate.write_json(gate.REPORT_DIR / f"end-to-end-{stamp}-answers.json", answers)
    print(json.dumps(summary, indent=1))
    print(f"Report: {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
