# Testing and Validation

This repo has lightweight automated validation focused on backend retrieval behavior, snapshot publication, cache handling, frontend failure recovery, packaging, and Terraform. It does not yet have full unit-test coverage or automated real-user end-to-end browser coverage.

## Local Checks

Run from the repo root:

```bash
python3 -m pip install -r lambda/query/requirements.txt
python3 scripts/test_korean_search.py
python3 scripts/test_vector_archive.py
python3 scripts/test_retrieval_gate.py
python3 scripts/test_citation_check.py
python3 -m py_compile lambda/query/query_service.py lambda/query/citation_check.py scripts/rebuild_index.py scripts/evaluate_retrieval.py scripts/build_eval_fixture.py scripts/test_korean_search.py scripts/test_retrieval_gate.py scripts/test_citation_check.py
node scripts/test_frontend.js
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
./scripts/build-lambda.sh
git diff --check
```

## Retrieval Regression Tests

File: `scripts/test_korean_search.py`

Coverage includes:

- Korean lexical suffix handling.
- Bilingual query expansion.
- Packaged synonym config loading.
- BM25-style chunk scoring.
- Source snippet bounds.
- Answer-cache key sensitivity to S3 index markers.
- Warm index cache clearing when the index marker changes.
- Archive stats keep `key_themes` distinct from `topics`.
- Chunk diversity for broad keyword searches.

These tests run without live AWS calls by setting test environment variables and patching selected functions.

## Vector Archive and Cache Tests

File: `scripts/test_vector_archive.py`, also run in CI.

Sixteen offline tests cover Bible reference parsing, named sermon dates (Korean, ISO, M/D and English; verse ranges are not dates), Korean compound matching, abstention, snapshot isolation, metadata-only catalog reads,
Korean/English postings, source hydration and neighbors, invalid embeddings,
failed publication recovery, DynamoDB score serialization, rerank candidate
validation, cache-only polling, and transient answer-model fallback/expiry.
They do not measure live search relevance. Dated deployment observations and
their limitations are recorded in the [migration guide](s3-vectors-migration.md#deployment-validation-2026-10-07).

## Retrieval Quality Gate

Files:

- `scripts/evaluate_retrieval.py` (the gate)
- `scripts/build_eval_fixture.py` (fixture builder)
- `scripts/test_retrieval_gate.py` (tests for both, synthetic sermons, run in CI)
- `eval/retrieval-golden.json` (golden cases)
- `eval/query-embeddings.json` (56 recorded Titan query embeddings)
- `eval/retrieval-baseline.json` (baseline for the private fixture)
- `eval/fixture/archive.json.gz` (gitignored: it holds transcript text)

The gate publishes the index payload through `publish_vector_archive.publish`,
the deployed publisher, into in-memory S3 and vector fakes, so it indexes English
word forms exactly as the next published snapshot will. The live snapshot predates the
alias-direction fix, so its ID differs from the gate's until it is republished. It sets the backend to `s3vectors`, and enters each golden case
through `find_relevant_sermons`, so the hidden-sermon filter, backend dispatch,
sharded lexical search, and semantic search all run as in production. The fake
vector store answers with exact cosine distance; S3 Vectors in production is
approximate. Query embeddings are replayed from the recording (keyed by the
SHA-256 of the exact text passed to `embed_text`); the reranker is identity and
subqueries come from the golden case, so the planner and reranker are not
exercised.

Status on 2026-12-02: the recording and baseline are committed; the fixture is
private, so the real gate is a local command and a fresh clone exits 2. Results
are in [Iteration 16](retrieval-quality-iterations.md#iteration-16-retrieval-quality-gate).
The CI "Retrieval Quality Gate" step runs only when
`eval/fixture/archive.json.gz` is committed, and the fixture is not committed
while transcript text stays private; until then the gate is a local command.

Case kinds in the golden file: `expected_sermon_ids` (passes when every
expected ID is in the top 5), `expected_terms` (passes on a term hit when the
case has no IDs), and `"expect_empty": true` (passes only on an empty result).
The report gives per-case `term_hit`, `recall_at_5`, `first_rank`, and
`abstained`, plus cases passed, mean recall@5 and MRR over ID cases, term-hit
rate, and abstention rate over negatives.

Run the gate (replays recorded embeddings, compares to the baseline):

```bash
python3 scripts/evaluate_retrieval.py
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json   # same eval, full export
```

Record query embeddings (local only, needs AWS credentials and Bedrock; rewrites
`eval/query-embeddings.json`, run again whenever query expansion or the golden
set changes):

```bash
python3 scripts/evaluate_retrieval.py --record-embeddings --index /path/to/transcripts/index.json
```

Rebuild the fixture (every expected sermon plus the top-10 distractors for each
golden query on the full export, capped at 60 sermons and 10 MB, lowest-ranked
distractors dropped first; prints the payload SHA-256, counts, and the export's
`generated_at`):

```bash
python3 scripts/build_eval_fixture.py --export /path/to/transcripts/index.json
```

Update the baseline (after reviewing the run; cases failing now are stored as
`known_failing` with a reason, which may be edited and is kept on later updates):

```bash
python3 scripts/evaluate_retrieval.py --update-baseline
```

`--use-bedrock` runs with live embeddings and the live reranker for local
comparison; its report says `mode: bedrock` and it is not comparable with a
replayed baseline.

`scripts/evaluate_end_to_end.py` (local only, calls Bedrock) replays the same
retrieval with recorded embeddings and planner output, then calls the deployed
reranker and answer model with the deployed guardrail and runs the citation
check on every answer. Calls are paced at one per second. Its report
(`eval/reports/end-to-end-<time>.json`) holds IDs, ranks and citation counts;
answer text goes to the `-answers.json` file beside it, also gitignored.
With `--judge-model us.anthropic.claude-opus-4-6-v1` a second model quotes
the excerpt span behind each answer claim and the script checks every quote is
in the excerpts; claims with no span count as unsupported. The report holds
only counts; claims, quotes and the excerpts the answer saw go to the answers
file so the judge can be checked by hand. Judge calls are paced at 12 seconds (5 requests
per minute quota).
`python3 scripts/check_claim_support.py eval/reports/end-to-end-<time>-answers.json`
then asks, for each quoted claim, whether the answer's own words assert anything the
excerpt around the quote does not (material, minor, supported); output goes to a
gitignored `-support.json` beside the answers file.

Exit codes:

- `0`: no case that passes in the baseline fails, and mean recall@5 and MRR
  are not below the baseline. Known-failing cases are printed every run and
  never counted as passes; one that now passes prints "improved, update the
  baseline".
- `1`: measured regression. The failing case is named with baseline and
  current rank.
- `2`: incomplete or not comparable: missing index, baseline, embeddings file
  or recorded embedding, invalid recorded vector, empty golden set, baseline
  hashes that do not match the golden file, index payload, or embeddings file,
  a corrupt input file, any case that raised, or any unexpected crash.

Each run writes `eval/reports/retrieval-<run-id>.json` (gitignored; uploaded as
a CI artifact when the gate runs) with per-case results, aggregates, mode,
backend, git SHA, and input hashes. Reports carry sermon IDs, ranks, and
scores only, no transcript text. Two runs on the same inputs produce the same
report apart from run ID and timestamp.

## Citation Check

Files: `lambda/query/citation_check.py`, `scripts/test_citation_check.py`.

After answer generation, `answer_question` checks that every bracketed citation
in the answer names a retrieved sermon by title, date, or an ordinal such as
`[Sermon 2]` / `[설교 2]` within the number of retrieved sermons. An answer over
retrieved sources with no citation fails. No-results, crisis-redirect, and
answer-unavailable messages are skipped. The check does not confirm that claims
are supported by the sermons. Bracketed Bible references, short editorial
insertions such as `[He]`, and quotes found verbatim in a retrieved excerpt are not
counted as citations, and a shortened title (with at most that sermon's date and
ordinal) resolves to its sermon. Before the check, `repair_citations` corrects a
cited Korean title that differs from a retrieved sermon's title by exactly one
syllable (the answer model miscopies Hangul, e.g. 저녁 as 저녕); it never rewrites
toward a sermon that was not retrieved, and the check still judges the result.

It is report-only: the result is attached as `citation_check`, cached with the
answer, written to the retrieval eval log, and summarized in one log line. With
`PULPIT_CITATION_ENFORCE=1` a failing answer is replaced by a short "answer
withheld, review the sources below" message, with `answer_generation_unavailable`
and `answer_withheld_reason` set, reusing the Sources Available state and the
60-second cache. The flag is not set anywhere in Terraform.

## Terraform Validation

CI and local checks run:

- `terraform fmt -check -recursive`
- `terraform init -backend=false`
- `terraform validate`
- Checkov for Terraform security visibility

Checkov is currently soft-fail in CI, so it does not block merges.

## Lambda Packaging Validation

`./scripts/build-lambda.sh` installs Lambda dependencies into package directories and copies Python/JSON source files. Terraform zips those package directories using `archive_file`.

The build currently packages:

- `lambda/ingest`
- `lambda/query`
- `lambda/admin-trigger`

## Frontend Validation

The deployed frontend is static HTML/CSS/JavaScript. There is no frontend build pipeline. The CI check validates inline script syntax and executes the actual async handlers in a Node.js VM with mocked DOM/API responses:

```bash
node scripts/test_frontend.js
```

It checks catalog/query errors, gateway timeout recovery through cache-only
polls, and the Sources Available state, including a withheld answer. This is not a rendered browser or
Cognito login test. One-off Playwright checks used mocked APIs, not a real-user
session; see the migration guide for deployment validation scope.

Manual smoke:

```bash
python3 -m http.server 8767 --directory frontend-alternative
```

Then open `http://127.0.0.1:8767/`.

## CI Workflow

File: `.github/workflows/ci.yml`

Validate job:

- build Lambda packages
- run Python retrieval, vector archive, publication, and cache tests
- run retrieval gate, fixture builder, and citation check tests
- run the retrieval quality gate only when `eval/fixture/archive.json.gz` is committed, and upload `eval/reports/`
- run Python compile checks
- run frontend JS syntax and mocked failure/recovery checks
- run Terraform fmt/validate
- run Checkov

Plan job:

- runs after validation
- uses AWS credentials from GitHub secrets
- runs Terraform plan against dev tfvars
- comments plan output on trusted PRs

## Known Gaps

- No pytest suite or coverage report.
- Frontend tests use a mocked DOM, not a real browser or complete UI coverage.
- No Playwright/Cypress deployed smoke test.
- No mocked API integration test around API Gateway event shapes.
- No load test or latency budget.
- No automated restore/rollback drill.

## Next Testing Improvements

- Convert the retrieval regression script to pytest while keeping no-AWS defaults.
- Add API handler tests for `/query`, `/catalog`, auth claims, and error paths.
- Add a browser smoke test for login, catalog, query, and source-card rendering.
- Add a markdown/link check for docs.
- Add a Terraform plan policy gate after triaging Checkov output.
