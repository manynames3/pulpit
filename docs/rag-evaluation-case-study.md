# Case Study: Measuring and Fixing Retrieval in a Korean-English RAG System

Pulpit answers questions over 383 Korean sermon transcripts (8,751 chunks) with hybrid retrieval: Titan v2 embeddings in
S3 Vectors plus a sharded BM25-style index. This page covers one round of measurement, diagnosis and repair, including
the parts that did not work. The change is on the `retrieval-improvements` branch and is **not deployed**.

## How it is measured

| Set | Cases | Labels | Used for |
|---|---|---|---|
| Golden (`eval/retrieval-golden.json`) | 20 | 14 confirmed by the owner, 6 carried over from the earlier golden set | Regression gate; also used to design the fixes |
| Held-out dev (`eval/retrieval-heldout.json`) | 48 | Rules only, no human or model judgement | Tuning |
| Held-out test (same file) | 44 | Same rules | Reported once, after the code was frozen |

- Retrieval runs offline on the production `s3vectors` path: the real publisher, in-memory S3, exact cosine search,
  recorded query embeddings, identity reranker. No AWS call. A missing embedding is an error, never a silent fallback.
- Held-out scripture labels require a chapter that one sermon's metadata and title name and no other sermon names, in
  metadata, title or (in its Korean form) transcript. Negatives are topics whose listed synonyms never occur in the export.
- Dev/test is split by a hash of the passage or topic, so the Korean and English forms never straddle the split.
- Intervals are 95% bootstraps over passages and topics (dev 18 clusters, test 15), so they are wide.

## Results (full archive, 2026-12-03)

| Golden, 20 cases | Before | After |
|---|---|---|
| Passed | 15 | 18 |
| Mean recall@5 | 0.90 | 0.90 |
| MRR | 0.75 | 0.75 |
| Abstention (4 cases) | 0.25 | 0.75 |

| Held-out, recall@5 / MRR / abstention | Before | After |
|---|---|---|
| Dev, hybrid | 0.792 / 0.626 / 0.167 | 0.833 / 0.635 / 0.833 |
| Dev, lexical only | 0.833 / 0.505 / 0.167 | 0.875 / 0.619 / 0.833 |
| Dev, semantic only | 0.292 / 0.175 / 0.000 | 0.292 / 0.175 / 0.000 |
| **Test, hybrid** | 0.750 / 0.633 / 0.333 | 0.750 / 0.642 / 0.833 |
| Test, lexical only | 0.700 / 0.464 / 0.333 | 0.850 / 0.742 / 0.833 |
| Test, semantic only | 0.350 / 0.189 / 0.000 | 0.350 / 0.189 / 0.000 |

Test abstention for hybrid moved from 0.333 [0.167, 0.500] to 0.833 [0.500, 1.000]. Test recall@5 did not move
(0.750 [0.444, 0.962] both times).

## What was wrong

1. **A loose Korean matcher.** A document word inside a query word counted as a match, so `계` (Revelation) matched
   `외계인` (alien) and `종이` (paper) matched `종이접기` (origami).
2. **Question phrasing treated as content.** `적이`, from "has he ever...", matched at least 200 chunks (the candidate cap).
3. **No way to say "not in the archive".** Semantic scores cannot decide it: unrelated topics reached 0.561 while
   questions with a real answer went as low as 0.363.

## What changed

- A shorter document word matches only when the rest of the query word is a derivational ending (고고학적 → 고고학).
- A compound also matches a chunk holding both halves as separate words. The first strict version dropped the golden
  case `en-compare-census`, because one transcript writes 인구조사 as 인구 조사. That regression is why this rule exists.
- Retrieval returns nothing when no searched term occurs and no chunk scores at least 0.60, but only if a Korean term was
  searched. Otherwise an English question without a Korean subquery would be refused by mistake. A check on golden and dev with
  the planner's subqueries removed found 1 of 40 answerable questions empty before and after (an ad hoc script, not committed).

## What these numbers do not show

- **The abstention gain is partly circular.** The held-out negatives are topics whose words do not occur, and the rule tests
  for that. It does not cover absent topics whose words do occur: `neg-en-climate-change` and the four chess questions
  still get sermons.
- **Golden numbers are in-sample.** The fixes were designed while looking at golden and dev cases.
- **The test split was not fully blind.** The embedding recording scored dev and test together on the original code; the
  combined totals and a few case lines were seen before tuning. The split was not used to choose any rule.
- **The 0.60 escape is untested by positives.** No labelled case with no term match has a correct answer, so genuine
  paraphrase questions that share no vocabulary with the transcripts may be refused.
- **Lexical-only beats hybrid on test passage lookup.** These questions name a chapter, which favours exact terms. Four
  topical labels await owner review and are excluded, so no claim is made about topical relevance.
- **`ko-scripture-gal-6-9` still fails.** Its terms match hundreds of chunks on the full archive; the cause was not isolated.
- The planner, reranker and answer model are outside this measurement.

## Reproduce

The export is private, so a fresh clone cannot rerun the numbers. With it:

```bash
python3 scripts/retrieval_ablation.py --index /path/to/transcripts/index.json --split dev
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json
```

Recording embeddings calls Titan and is paced at one request per second. The first, unpaced attempts drew 757 throttled
requests from the account quota, which is why the pacing exists.
