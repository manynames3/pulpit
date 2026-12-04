# Case Study: Measuring and Fixing Retrieval in a Korean-English RAG System

Pulpit answers questions over 383 Korean sermon transcripts (8,751 chunks) with hybrid retrieval: Titan v2 embeddings in
S3 Vectors plus a sharded BM25-style index. This page covers one round of measurement, diagnosis and repair, including
the parts that did not work. The change is on the `retrieval-improvements` branch and is **not deployed**.

## How it is measured

| Set | Cases | Labels | Used for |
|---|---|---|---|
| Golden (`eval/retrieval-golden.json`) | 24 | 14 confirmed by the owner, 6 carried over from the earlier golden set, 4 Round 2 paraphrase cases (labelled from titles and transcript term counts; the owner delegated confirmation) | Regression gate; the first 20 were also used to design the fixes |
| Held-out dev (`eval/retrieval-heldout.json`) | 48 | Rules only, no human or model judgement | Tuning |
| Held-out test (same file) | 44 | Same rules | Reporting only (see the limits below for how often) |

- Retrieval runs offline on the production `s3vectors` path: the real publisher, in-memory S3, exact cosine search,
  recorded query embeddings, identity reranker. Replay makes no AWS call. A missing embedding is an error, never a silent fallback.
- Held-out scripture labels require a chapter that one sermon's metadata and title name and no other sermon names, in
  metadata, title or (in its Korean form) transcript. Negatives are topics whose listed synonyms never occur in the export.
- Dev/test is split by a hash of the passage or topic, so the Korean and English forms never straddle the split.
- Intervals are 95% bootstraps over passages and topics (dev 18 clusters, test 15), so they are wide.

## Results (full archive, 2026-12-03)

These tables use the first 20 golden cases. Round 2 and the end-to-end run are in their own sections below.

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

## Round 2: four paraphrase cases written after the fixes

The four cases avoid the sermon's key term, so the semantic path has to do the work. They were added after every retrieval
fix above, so they are the only golden cases the fixes were not designed on. Same recorded subqueries on both code versions:

| Round 2 (4 cases) | Original code | Final code |
|---|---|---|
| Passed, hand-written subqueries | 3/4, MRR 0.458 | 3/4, MRR 0.583 |
| Passed, live planner | 3/4, MRR 0.550 | 3/4, MRR 0.625 |

`en-sem-shifting-blame` ("why do we say our own mistakes are someone else's fault?") fails on both: the sermon is titled
with one Korean word (탓) and neither the English paraphrase nor the planner's literal Korean translation reaches it.
None of the three paraphrases that should be answered was refused, which is weak (n=3) evidence against the worry that the
0.60 abstention cut-off refuses paraphrases. Full golden on the full archive is now 22/24 with hand-written subqueries and
20/24 with the live planner (recall@5 0.857, MRR 0.696 before the reranker change below).

## End to end: live reranker and answer model

`scripts/evaluate_end_to_end.py` replays the gate's retrieval (recorded embeddings and planner output) but calls the
deployed reranker (Nova Lite) and answer model (Claude Haiku 4.5, through the deployed guardrail), then runs the
report-only citation check on each answer. Transcript excerpts go to Bedrock in the owner's account, as in production;
the report holds IDs, ranks and counts, and answer text stays in the gitignored `eval/reports/`.

**The reranker was a no-op.** `collapse_chunk_hits_to_sermons` re-sorted sermons by retrieval score after reranking, so
the reranker's order never reached the user. Three live runs matched the identity reranker exactly on all 24 golden cases:
a Bedrock call per question with no effect. A paired run, one rerank call per case scored both ways, measured what using its
order would do:

| | Score order (current) | Reranker order | Reranker order, passage matches first (final) |
|---|---|---|---|
| Golden MRR / recall@5 / passed | 0.696 / 0.857 / 20 | 0.929 / 0.905 / 20 | 0.929 / 0.905 / 20 |
| Dev MRR (48 cases) | 1.000 | 0.979 | 1.000 |

Five golden cases moved up and none moved down. On dev one passage case dropped from rank 1 to 2 because the reranker
overrode the scripture resolver, so sermons whose metadata names the question's passage now stay first and the reranker
orders the rest. That rule was added after seeing the dev case. Without a reranker reply the ranking is unchanged, which
the gate (identity reranker) confirms: fixture 23/24 and both full-archive runs are identical before and after.

**The citation check mostly raised false alarms.** On real answers the original check failed 7, 8 and 4 of 22 golden
answers in three runs. The flagged spans in the first two runs were read by hand: none named a sermon that was not retrieved.
They were shortened titles, `-` versus `—` inside titles, bracketed Bible references (`[1 Kings 14]`), bracketed quotes
from the excerpts, editorial insertions such as `[He]`, and two answers that correctly said no sermon covers the topic.
Three narrow rules now handle the first five; a made-up title, a real title with another sermon's date, and an ordinal past
the count still fail. Results on fresh answers:

| Citation check on fresh answers | Golden (22 answered) | Dev (30 answered) |
|---|---|---|
| Pass | 20 | 26 |
| Fail: correct refusal that cites no sermon | 1 | 3 |
| Fail: other | 1 (a title with a typo) | 1 (quotes reworded from the transcript) |
| Cited a sermon that was not retrieved | 0 | 0 |

**The typo was the answer model miscopying Korean.** After deploy, live answers cited real retrieved sermons with one
syllable changed (저녁 as 저녕, 있나니 as 애나니); neither form occurs anywhere in the archive. `repair_citations` now
rewrites a cited span to the retrieved title when exactly one Hangul syllable differs, only toward a sermon that was
retrieved, and the check still judges the result. The report records whether the repair changed each answer. On a fresh
run it changed 1 golden answer and no dev answers. Golden then passed 21 of 22, the best of any run, with the remaining
failure a correct refusal. Dev stayed at 26 of 30: three correct refusals and one bracketed English translation of a Korean line.

**The answer model catches what abstention misses.** Retrieval returned sermons for 8 golden and dev questions about
topics the archive does not cover. All 8 answers say that no sermon addresses the topic (read by hand, not by a model
judge); some then mention a related use, such as a sermon that uses chess as an illustration.

**Faithfulness: an LLM judge, checked by hand.** `--judge-model` asks Claude Opus 4.6 to list each answer's claims. The
first judge prompt only named unsupported claims. Every flag it raised on one golden run and one dev run was checked against
the exact excerpts the answer model saw (saved, gitignored):

| First judge (flags only) | Golden (2 runs) | Dev |
|---|---|---|
| Answers judged / fully supported | 21 / 14, 21 / 14 | 30 / 28 |
| Claims / flagged unsupported | 278 / 8, 292 / 13 | 159 / 3 |
| Flags checked by hand: real / false / unclear | run 2: 2 / 10 / 1 | 1 / 2 / 0 |

That judge was the weak link: 3 of 16 flags were real. It missed claims the Korean speech-to-text states almost verbatim
(Babel's "make a name for ourselves", blame as "the second-oldest sin", Naaman taking soil home and building an altar). The
real ones were an outside-knowledge addition about the census, an extrapolated parable, and one factual error. In that one
the transcript garbles "Ahaziah's mother Athaliah" (Ahaziah heard as "Asia"), and the answer turned it into Athaliah
marrying Ahaziah: a transcription error became a wrong answer, which no retrieval metric would catch.

The judge now has to quote, for every claim, the exact excerpt span that supports it, and the script checks that each span is
really in the excerpts. Claims with no span count as unsupported and spans not found are counted separately. Rejudging the
same saved answers (so only the judge changed): 500 claims, 9 without a span, 2 spans not found. It cleared all 12 false flags
and every verdict is now auditable. That audit also caught a hand-label error: the census claim that the Hebrew word means
"to examine" is in the excerpts, and the first hand check had missed it. But it caught only 1 of the 3 real problems. It
restated the Athaliah claim more loosely ("married into Judah's royal house", which the excerpts support), and it matched the
extrapolated parable to a span that only names the parable. Most of its own new flags are claims about the retrieved set
("the only sermon on this chapter"), not about what a sermon says. To check the other side, 40 of the 489 claims it passed were drawn at random (fixed
seed) and read against their quotes: 35 quotes support the whole claim, 5 support only part of a compound claim (an added
detail rides along, as in "all three sermons warn..." backed by one sermon), and none is unrelated. That is the same
weakness as the Athaliah miss, so a passed claim means its core is in the excerpts, not every detail. Neither prompt
replaces reading: the counts bound the problem, and the quotes make reading fast.

**A second pass catches the error the quoting judge missed.** `scripts/check_claim_support.py` (Claude Sonnet 4.6) shows,
for each quoted claim, the answer itself, the quote and the excerpt around it, and asks whether a reader would come away
believing something false: material, minor or supported. Seeing the answer's own words is what matters; the judge had
paraphrased "Athaliah married Ahaziah" into something true. The prompt was revised once: at first it called all three
known-good controls (Babel, Naaman, blame) partial, so minor elaborations got their own verdict. Results, every material
flag read by hand:

| Support check | Claims | Supported / minor / material | Material flags that are real |
|---|---|---|---|
| Rejudged answers (the 489 the quoting judge passed) | 489 | 409 / 73 / 5 | 3: the Athaliah error, a year the excerpts do not give, "all three sermons" backed by one |
| 40 of those drawn at random (fresh seed) | 40 | 33 / 7 / 0 | none flagged |
| Held out: a later golden run it had not seen | 315 | 272 / 41 / 1 | 0: the flag misread a sermon's point |

So material flags are rare (6 in 804 claims) and half are real, which makes them cheap to read. The two false flags came
from support sitting outside the window around the judge's quote. It still rated the extrapolated parable minor, not
material, so 1 of the 3 hand-found problems remains a miss. Three replies could not be parsed and are counted as errors. One reply per first-judge golden run could not be parsed (the judge revised its
verdict mid-reply) and counts as an error, not a pass.

**A prompt guard for that error made answers worse, so it was reverted.** Rule 1 of the answer prompt was extended to say the
excerpts are speech-to-text and to forbid building a fact (who someone is, how people are related, a number or a date) from a
word that looks misrecognized. The Athaliah error had appeared in 1 of 4 old-prompt answers and did not recur in 3 more runs
with or without the rule, so no benefit could be shown. The cost could: on `scripture-ko-deuteronomy-3`, whose top sermon's
metadata reads `신 3:23-28` (abbreviated Deuteronomy), the old prompt answered with that sermon in 3 of 3 runs. With the rule,
2 of 3 answers opened with "no sermon on Deuteronomy 3 was found" and the third left it out; the model treated the abbreviation
as a misrecognized word. Golden retrieval and citation results had not moved, so only a case-level read caught it. A judged
dev run stopped at the judge model's daily token quota; the script now exits 2 for that instead of crashing.

`PULPIT_CITATION_ENFORCE` should stay unset: on these runs every remaining failure would have withheld a correct answer,
four of them correct refusals.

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
- **The 0.60 escape is barely tested by positives.** Three Round 2 paraphrases were answered and none refused, but n=3.
- Round 2 labels were not reviewed by the owner (confirmation was delegated); no claim is made about topical relevance beyond them.
- The end-to-end numbers are single runs on 72 questions with a nondeterministic answer model; the citation rules and the passage-first rule were written after reading these answers and cases. Faithfulness rests on one person's check of 16 judge flags, and the
evidence-quoting prompt was written after that check on the same answers. Claims the judges passed were checked only by a sample of 40.

## Reproduce

The export is private, so a fresh clone cannot rerun the numbers. With it:

```bash
python3 scripts/retrieval_ablation.py --index /path/to/transcripts/index.json --split dev
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json --golden eval/planner-v21-golden.json --embeddings eval/planner-v21-golden-embeddings.json
python3 scripts/evaluate_end_to_end.py --index /path/to/transcripts/index.json --guardrail-id <guardrail id> --judge-model us.anthropic.claude-opus-4-6-v1   # calls Bedrock
```

`scripts/record_planner_cases.py` re-records planner output (needs AWS). Recording embeddings calls Titan and is paced at one request per second. The first, unpaced attempts drew 757 throttled
requests from the account quota, which is why the pacing exists.
