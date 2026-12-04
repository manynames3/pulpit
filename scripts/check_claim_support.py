#!/usr/bin/env python3
"""Second pass over a judged end-to-end run: does the excerpt around each quoted claim support what the ANSWER says?

The evidence judge in evaluate_end_to_end.py checks that a quote exists, not that it carries every detail of the claim,
and it paraphrases claims (an answer's wrong marriage became "married into Judah's royal house"). This pass shows the
answer itself, the quote and the excerpt around it, and asks whether a reader would believe something false. Calls
Bedrock; the output, like the answers file it reads, holds transcript text and stays in the gitignored eval/reports/.
"""

import argparse
import json
import re
import time
from pathlib import Path

import boto3
from botocore.config import Config

REPORT_DIR = Path(__file__).resolve().parents[1] / "eval" / "reports"
PUNCT = r"[\s.,!?·…\"'“”‘’]"
PROMPT = """An answer about sermons is being checked claim by claim. Below are the ANSWER, one CLAIM taken from it, and a
QUOTE from the sermon excerpts that a first checker said supports the claim, shown inside its surrounding EXCERPT.
The excerpts are Korean speech-to-text with recognition errors.

Find the words in the ANSWER that make this claim and compare them with the EXCERPT. A translation or paraphrase is fine.
Verdict "material" if a reader would come away believing something false about what the sermon says: a name, person,
relationship, number or event the excerpt does not state (including one built from a garbled word), or an argument or
conclusion attributed to the sermon that it does not make. Verdict "minor" for wording, framing or a small elaboration that
does not change what the sermon says. Verdict "supported" otherwise.

Return ONLY JSON: {"answer_text": "<the answer's words for this claim>", "verdict": "supported" | "minor" | "material",
"missing": "<what the excerpt does not state, or empty>"}

ANSWER:
%s

CLAIM: %s
QUOTE: %s

EXCERPT:
%s"""


def window(context, quote, size=900):
    """The context around the quote, matched ignoring spacing and punctuation as the judge's quote check does."""
    # shortcut: support elsewhere in the context is not shown (one false flag in the first run); widen if that recurs.
    keep = [i for i, ch in enumerate(context) if not re.match(PUNCT, ch)]
    at = "".join(context[i] for i in keep).find(re.sub(PUNCT, "", quote))
    if at < 0:
        return context[:2 * size]
    start = keep[at]
    return context[max(0, start - size):start + size]


def verdict(client, model, item, claim):
    text = PROMPT % (item["answer"], claim["claim"], claim["evidence"], window(item["context"], claim["evidence"]))
    for attempt in range(1, 7):
        try:
            reply = client.converse(modelId=model, messages=[{"role": "user", "content": [{"text": text}]}],
                                    inferenceConfig={"maxTokens": 800, "temperature": 0.0})
            break
        except client.exceptions.ThrottlingException:
            if attempt == 6:
                raise
            time.sleep(30 * attempt)  # the account's per-minute quota recovers slowly after a burst
    raw = reply["output"]["message"]["content"][0]["text"]
    try:
        return json.JSONDecoder().raw_decode(raw[raw.find("{"):])[0]
    except ValueError:  # unescaped quotes inside a string; the verdict field is still readable
        found = re.search(r'"verdict"\s*:\s*"(supported|minor|material)"', raw)
        return {"verdict": found.group(1) if found else "error", "missing": raw[:200]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", nargs="+", help="end-to-end-*-answers.json files from runs with --judge-model")
    parser.add_argument("--model", default="us.anthropic.claude-sonnet-4-6")
    args = parser.parse_args(argv)
    assert window("가 나다, 라마 바", "다라마", 2) == " 나다," and window("abc", "zz", 1) == "ab"

    client = boto3.client("bedrock-runtime", config=Config(retries={"max_attempts": 10, "mode": "adaptive"}))
    results, counts = {}, {}
    for path in args.answers:
        for case_id, item in json.loads(Path(path).read_text()).items():
            if not isinstance(item, dict) or "context" not in item:
                continue
            for index, claim in enumerate(item["claims"]):
                if claim.get("status") != "quoted":
                    continue
                result = verdict(client, args.model, item, claim)
                results[f"{case_id}:{index}"] = result
                counts[result.get("verdict")] = counts.get(result.get("verdict"), 0) + 1
                print(f"{case_id}:{index} {result.get('verdict')}", flush=True)
    out = REPORT_DIR / f"{Path(args.answers[-1]).stem}-support.json"
    out.write_text(json.dumps({"model": args.model, "counts": counts, "claims": results}, ensure_ascii=False, indent=1))
    print(json.dumps(counts), "->", out)


if __name__ == "__main__":
    main()
