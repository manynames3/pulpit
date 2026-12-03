# Case Study: Measuring and Fixing Retrieval in a Korean-English RAG System

Pulpit answers questions over 383 Korean sermon transcripts (8,751 chunks) with hybrid retrieval: Titan v2 embeddings in
S3 Vectors plus a sharded BM25-style index. This page covers one round of measurement, diagnosis and repair, including
the parts that did not work. The change is on the `retrieval-improvements` branch and is **not deployed**.

## How it is measured

| Set | Cases | Labels | Used for |
|---|---|---|---|
| Golden (`eval/retrieval-golden.json`) | 20 | 14 confirmed by the owner, 6 carried over from the earlier golden set | Regression gate; also used to design the fixes |
| Held-out dev (`eval/retrieval-heldout.json`) | 48 | Rules only, no human or model judgement | Tuning |
| Held-out test (same file) | 44 | Same rules | Reporting only (see the limits below for how often) |

- Retrieval runs offline on the production `s3vectors` path: the real publisher, in-memory S3, exact cosine search,
  recorded query embeddings, identity reranker. Replay makes no AWS call. A missing embedding is an error, never a silent fallback.
- Held-out scripture labels require a chapter that one sermon's metadata and title name and no other sermon names, in
  metadata, title or (in its Korean form) transcript. Negatives are topics whose listed synonyms never occur in the export.
- Dev/test is split by a hash of the passage or topic, so the Korean and English forms never straddle the split.
- Intervals are 95% bootstraps over passages and topics (dev 18 clusters, test 15), so they are wide.

## Results (full archive, 2026-12-03)

**With real planner output.** In production Nova Lite writes the subqueries. Its output was recorded once (questions only
were sent, caches bypassed) and replayed against the original and the final code.

| Live planner, hybrid | Before | After |
|---|---|---|
| Golden passed | 13/20 | 16/20 |
| Golden recall@5 / MRR | 0.65 / 0.50 | 0.85 / 0.70 |
| Golden abstention (4 cases) | 0.25 | 0.50 |
| Held-out dev abstention | 0.125 [0.000, 0.292] | 0.667 [0.375, 0.875] |
| Held-out test abstention | 0.292 [0.125, 0.458] | 0.750 [0.500, 0.958] |
| Held-out test passage recall@5 | 0.850 [0.700, 0.964] | 1.000 (not independent, see below) |

No golden case that passed before fails after.

**One planner prompt revision.** The prompt now asks for one English and one Korean subquery first, each keeping the
question's key nouns. The acceptance rule was fixed before the run (golden passes rise, no case lost, dev no worse) and the
prompt was revised once. It was scored on golden and dev only, not test:

| Live planner, final retrieval code | Old prompt | Revised prompt |
|---|---|---|
| Golden passed | 16/20 | 17/20 |
| Golden recall@5 / MRR | 0.85 / 0.70 | 0.90 / 0.725 |
| Golden abstention (4 cases) | 0.50 | 0.50 |
| Dev passage recall@5 (not independent) | 1.000 | 1.000 |
| Dev abstention | 0.667 [0.375, 0.875] | 0.750 [0.417, 0.958] |

The gain is one golden case (`en-compare-census`), from one recording, and the intervals overlap. `en-unanswered-prayer`
still fails.

**With hand-written subqueries.** Golden went from 15/20 to 19/20 (recall@5 0.90 to 1.00, MRR 0.75 to 0.85). So the
hand-written subqueries flattered the system by three cases, and **the planner was the next bottleneck**. With the old prompt, for "prayers that God
does not answer" its Korean subquery was mistranslated, and for the census comparison its Korean subquery dropped the word census.

**Ablation before the scripture resolver** (hand-written subqueries; recall@5 / MRR / abstention):

| | Original | Matcher and abstention |
|---|---|---|
| Dev, hybrid | 0.792 / 0.626 / 0.167 | 0.833 / 0.635 / 0.833 |
| Dev, lexical only | 0.833 / 0.505 / 0.167 | 0.875 / 0.619 / 0.833 |
| Dev, semantic only | 0.292 / 0.175 / 0.000 | 0.292 / 0.175 / 0.000 |
| Test, hybrid | 0.750 / 0.633 / 0.333 | 0.750 / 0.642 / 0.833 |
| Test, lexical only | 0.700 / 0.464 / 0.333 | 0.850 / 0.742 / 0.833 |
| Test, semantic only | 0.350 / 0.189 / 0.000 | 0.350 / 0.189 / 0.000 |

Lexical-only beat hybrid on passage lookup, which led to the resolver. With the resolver every arm, even semantic-only,
scores 1.000 recall@5 on passages, so that ablation no longer tells the arms apart.

**Exact search in the gate versus live S3 Vectors.** 167 recorded query vectors (golden and dev, revised planner) were sent to
the live index, read-only, for snapshot `206130b90bef7f978a28652b` (`scripts/compare_vector_search.py`).

| Live top 100 against exact search | Result |
|---|---|
| Exact top-5 chunks found | 100% for every query |
| Exact top-100 chunks found | mean 97.9%, minimum 95% |
| Largest distance difference on shared chunks | 0.021 |

So the offline search is a close stand-in for the live index. The distance difference could flip a chunk right at the 0.60 cutoff.

## What was wrong

1. **A loose Korean matcher.** A document word inside a query word counted as a match, so `계` (Revelation) matched
   `외계인` (alien) and `종이` (paper) matched `종이접기` (origami).
2. **Question phrasing treated as content.** `적이`, from "has he ever...", matched at least 200 chunks (the candidate cap).
3. **Bible passages searched as loose words.** 갈라디아서, 6장 and 9절 each matched hundreds of chunks, and metadata such as
   `신 3:23-28` uses abbreviations the matcher could not read.
4. **No way to say "not in the archive".** Semantic scores cannot decide it: unrelated topics reached 0.561 while
   questions with a real answer went as low as 0.363.

## What changed

- A shorter document word matches only when the rest of the query word is a derivational ending (고고학적 → 고고학).
- A compound also matches a chunk holding both halves as separate words. The first strict version dropped the golden
  case `en-compare-census`, because one transcript writes 인구조사 as 인구 조사. That regression is why this rule exists.
- Retrieval returns nothing when no searched term occurs and no chunk scores at least 0.60, but only if a Korean term was
  searched. Otherwise an English question without a Korean subquery would be refused by mistake. A check on golden and dev with
  the planner's subqueries removed found 1 of 40 answerable questions empty before and after (an ad hoc script, not committed).
- `lambda/query/scripture.py` parses Korean and English references, abbreviations and ranges, and sermons whose title or
  metadata names the passage in the question are ranked first.

## What these numbers do not show

- **Held-out passage recall is no longer independent evidence.** Its labels come from the same metadata the resolver reads,
  so 1.000 shows the plumbing works, not relevance. Only two owner-confirmed golden cases test it independently.
- **The test split was run more than once.** The ablation table was the planned single run; the resolver and live-planner
  numbers are later looks. The resolver was prompted by golden and dev misses, and also by lexical-only beating hybrid on test,
  so test results did influence what was built next. No threshold was set from them.
- **The abstention gain is partly circular.** The held-out negatives are topics whose words do not occur, and the rule tests
  for that. It does not cover absent topics whose words do occur: `neg-en-climate-change` and the four chess questions
  still get sermons. With live planner output `neg-ko-alien` and some English dev questions (four with the old prompt, two with the revised one) do too.
- **Golden numbers are in-sample.** The fixes were designed while looking at golden and dev cases.
- **The test split was not fully blind.** The embedding recording scored dev and test together on the original code; the
  combined totals and a few case lines were seen before tuning.
- **The 0.60 escape is untested by positives.** No labelled case with no term match has a correct answer, so genuine
  paraphrase questions that share no vocabulary with the transcripts may be refused.
- Four topical labels await owner review and are excluded, so no claim is made about topical relevance.
- The live reranker and the answer model are outside this measurement. Live S3 Vectors was compared at the search step only, not end to end.

## Reproduce

The export is private, so a fresh clone cannot rerun the numbers. With it:

```bash
python3 scripts/retrieval_ablation.py --index /path/to/transcripts/index.json --split dev
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json --golden eval/planner-v21-golden.json --embeddings eval/planner-v21-golden-embeddings.json
```

`scripts/record_planner_cases.py` re-records planner output (needs AWS). Recording embeddings calls Titan and is paced at one request per second. The first, unpaced attempts drew 757 throttled
requests from the account quota, which is why the pacing exists.
