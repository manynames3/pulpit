# Pulpit

Serverless bilingual sermon RAG built with AWS Bedrock, S3 Vectors, Lambda, Cognito, DynamoDB, Terraform, GitHub Actions, and Cloudflare Pages.

[![Pulpit CI](https://github.com/manynames3/pulpit/actions/workflows/ci.yml/badge.svg)](https://github.com/manynames3/pulpit/actions/workflows/ci.yml)

Pulpit is a production-style retrieval application for a Korean-English sermon archive. It ingests YouTube captions, combines Amazon S3 Vectors semantic search with sharded S3 keyword retrieval, and serves authenticated, cited answers. The low-idle-cost AWS backend includes Terraform-managed infrastructure, versioned archive snapshots, audit logging, index-aware caching, and CI validation.

**Positioning:** A cloud/platform engineering work sample focused on practical serverless architecture, operational ownership, and cost-aware RAG.

**Live demo:** [https://pulpit.pages.dev](https://pulpit.pages.dev)

Verified reachable on 2026-10-07. The app is church-specific and requires Cognito sign-in for archive access.

## Problem

Uploading sermon transcripts into a general chat product creates one-off answers, but not a durable archive. The church needed a searchable, shared, auditable way to answer questions like "Has Pastor preached on this topic, passage, or question?" without running expensive always-on search infrastructure.

## Solution

Pulpit splits the system into three planes:

- A static frontend on Cloudflare Pages.
- An AWS serverless query path using API Gateway, Cognito, Lambda, DynamoDB, S3 Vectors, S3, Bedrock models, and Bedrock Guardrails.
- A local ingestion runner that handles YouTube caption collection, enriches sermon records, generates embeddings, and publishes validated vector/lexical snapshots with an active catalog manifest.

Retrieval uses Amazon S3 Vectors for semantic candidates and sharded S3 keyword postings for Korean-English lexical matching. Lambda loads selected source chunks rather than every embedding. A small catalog manifest is independent of vector search; versioned snapshots, bilingual expansion, reranking, citations, and index-aware caching preserve the application workflow. See [migration and operating details](docs/s3-vectors-migration.md).

## Operational Value

- Low idle cost: static frontend, pay-per-use AWS services, and S3 Vectors without provisioned search compute. Storage, requests, and model calls still incur charges.
- Real access control: Cognito protects query and catalog endpoints.
- Auditability: query and response records are written to DynamoDB with TTL.
- Recovery discipline: Terraform-managed resources, S3 versioning, cache TTLs, and dev teardown support.
- Practical ingestion: local runner avoids YouTube transcript blocking from cloud IP ranges without adding proxy infrastructure.

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | Static HTML/CSS/JavaScript, Cloudflare Pages |
| API | API Gateway REST API, Lambda Python 3.12 |
| Auth | Amazon Cognito user pools and groups |
| Retrieval | Amazon S3 Vectors, sharded lexical index in S3, Titan embeddings, Lambda reranking |
| LLM | Bedrock Claude Haiku 4.5 answers, Nova Lite planning/reranking, Bedrock Guardrails |
| Data | S3, DynamoDB cache, DynamoDB query log |
| Infrastructure | Terraform modules, Terraform-managed CloudFormation stack for S3 Vectors, GitHub Actions |
| Ingestion | Python local runner, YouTube Data API, `yt-dlp`, `youtube-transcript-api` |
| Validation | Offline Python regression tests, frontend failure/recovery checks, Terraform fmt/validate, Checkov (soft-fail) |

## Engineering Highlights

- **Bounded hybrid retrieval.** S3 Vectors retrieves semantic candidates; sharded keyword postings preserve Korean terms without loading every embedding into Lambda.
- **Snapshot publication and rollback.** Imports validate every vector key before publishing the active manifest. Source chunks and keyword postings are versioned together; the original index remains available for recovery.
- **Index-aware answer cache.** Cached answers include retrieval version, config version, synonym version, language, and the current S3 index marker so new archive data invalidates stale answers automatically.
- **Explicit failure recovery.** Catalog failures show errors rather than a zero-record archive. Gateway timeout recovery polls the answer cache without restarting model calls; transient answer-model failures return sources with a warning and a short cache TTL.
- **Bilingual retrieval quality work.** Query expansion, Korean token normalization, BM25-style chunk scoring, semantic similarity, diversity controls, and source snippets improve Korean-English search behavior.
- **Auth and audit boundaries.** Cognito protects APIs, admin ingest triggers check Cognito groups, and query records are logged to DynamoDB.
- **Operationally honest ingestion.** The reliable ingestion path is local because YouTube blocks the caption-scraping path from AWS IP ranges; the cloud ingestion Lambda remains documented as a legacy/secondary path.
- **Deployment discipline.** Terraform defines AWS resources, CI validates infrastructure, and deploys are explicit rather than auto-applied.

## Architecture

Detailed architecture and operating notes:

- [Architecture overview](docs/architecture.md)
- [S3 Vectors migration, validation, and rollback](docs/s3-vectors-migration.md)
- [Reviewer guide](docs/reviewer-guide.md)
- [Deployment](docs/deployment.md)
- [Runbook](docs/runbook.md)
- [Security](docs/security.md)
- [Observability](docs/observability.md)
- [Cost model](docs/cost-model.md)
- [Testing](docs/testing.md)
- [Teardown](docs/teardown.md)
- [Tradeoffs](docs/tradeoffs.md)
- [Architecture decision records](docs/adrs/README.md)
- [Case study: measuring and fixing retrieval](docs/rag-evaluation-case-study.md)
- [Retrieval quality iterations](docs/retrieval-quality-iterations.md)

## Evidence Matrix

| Area | Evidence |
|---|---|
| IaC | Terraform root config and modules in `modules/`; `terraform fmt`, `terraform validate`, dev/prod tfvars, explicit plan workflow |
| CI/CD | GitHub Actions builds Lambda packages, runs Python checks, validates Terraform, runs Checkov, and plans dev infrastructure for trusted events |
| Security | Cognito authorizer, Cognito groups, scoped Lambda IAM policies, SSM SecureString for YouTube API key, S3 public access blocks, Bedrock Guardrails, CloudTrail |
| Reliability | Manifest-last snapshot publication, retained rollback data, cache-only timeout recovery, source-only fallback, SQS ingest DLQ, S3 versioning |
| Observability | CloudWatch Lambda/API logs by default, DynamoDB query audit log, retrieval eval table, CloudTrail log bucket, documented gaps for alarms/dashboards |
| Cost | Static frontend, pay-per-use S3 Vectors without provisioned search compute, bounded candidate loading, answer/planner/reranker caches, local batched ingestion |
| Operations | Runbook, deployment guide, teardown guide, troubleshooting notes, validation commands |
| Testing | Korean/English retrieval regressions, snapshot/publication/cache tests, frontend error/polling tests, Terraform validation, and a local retrieval quality gate: 20 owner-reviewed cases on the production `s3vectors` path, 20 of 20 passing on a private 60-sermon fixture and 19 of 20 on the full archive, or 17 of 20 there with recorded live planner output (2026-12-03, undeployed branch). It is not a CI gate. See [limits](#retrieval-gate-limits) and [coverage and gaps](docs/testing.md) |
| Documentation | Architecture doc, reviewer guide, ADRs, security/observability/cost/testing/deployment/teardown/tradeoff docs |

## Screenshots

These are AWS console screenshots already present in the repo, included as evidence of deployed resource shape. They are not synthetic test results.

![S3 transcript files](docs/screenshots/aws-s3-transcripts-2026.png)

![DynamoDB cache table](docs/screenshots/aws-dynamodb-cache-table.png)

![DynamoDB query log](docs/screenshots/aws-dynamodb-query-log.png)

![CloudTrail S3 bucket](docs/screenshots/aws-s3-cloudtrail-logs.png)

## Local Quickstart

Prerequisites:

- Python 3.12
- Node.js for frontend validation
- Terraform 1.5+
- AWS CLI credentials for deployment or real ingestion
- `yt-dlp` and `ffmpeg` for local caption ingestion

Validate the repo without AWS credentials:

```bash
python3 -m pip install -r lambda/query/requirements.txt
python3 scripts/test_korean_search.py
python3 scripts/test_vector_archive.py
python3 scripts/test_retrieval_gate.py
python3 scripts/test_citation_check.py
python3 -m py_compile lambda/query/query_service.py lambda/query/citation_check.py scripts/rebuild_index.py scripts/evaluate_retrieval.py scripts/build_eval_fixture.py scripts/test_korean_search.py scripts/test_retrieval_gate.py scripts/test_citation_check.py
node scripts/test_frontend.js
terraform init -backend=false
terraform fmt -check -recursive
terraform validate
git diff --check
```

Build Lambda packages:

```bash
./scripts/build-lambda.sh
```

Run the static frontend locally:

```bash
python3 -m http.server 8767 --directory frontend-alternative
```

Then open `http://127.0.0.1:8767/`. Authenticated query calls still require the configured AWS backend.

## Running Ingestion

The reliable ingestion path is local, not cloud-hosted.

Why:

- YouTube blocks transcript scraping from AWS IP ranges.
- A local machine on a residential or church-office connection works reliably enough to backfill in small batches.
- A better option would be the official YouTube captions API, but that requires OAuth 2.0 credentials and explicit consent from the channel owner. An API key alone is not enough to access caption download methods for account-owned data.

Current runner files:

- `scripts/ingest-local.py`
- `scripts/rebuild_index.py`
- `scripts/evaluate_retrieval.py`
- `scripts/run-ingest-batch.sh`
- `scripts/install_ingest_cron.sh`
- `scripts/pulpit-ingest.env.example`

Example setup:

```bash
brew install yt-dlp ffmpeg
mkdir -p ~/.config
cp scripts/pulpit-ingest.env.example ~/.config/pulpit-ingest.env
# edit ~/.config/pulpit-ingest.env

./scripts/run-ingest-batch.sh backlog
./scripts/install_ingest_cron.sh backlog "*/30 * * * *"
```

The ingestion script fetches YouTube uploads, filters non-sermon content, downloads transcripts, extracts metadata, generates Titan embeddings, uploads sermon JSON, and rebuilds the legacy export. When the active vector manifest exists (or `PULPIT_VECTOR_INDEX_ARN` is set), it also publishes a validated S3 Vectors snapshot. Direct rebuilds need the [snapshot publisher](docs/s3-vectors-migration.md) afterward.

## Test and Validation Commands

Common local checks:

```bash
python3 scripts/test_korean_search.py
python3 scripts/test_vector_archive.py
python3 scripts/test_retrieval_gate.py
python3 scripts/test_citation_check.py
python3 scripts/test_query_safety.py
python3 -m py_compile lambda/query/query_service.py lambda/query/citation_check.py scripts/rebuild_index.py scripts/evaluate_retrieval.py scripts/build_eval_fixture.py scripts/test_korean_search.py scripts/test_retrieval_gate.py scripts/test_citation_check.py
node scripts/test_frontend.js
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
./scripts/build-lambda.sh
git diff --check
```

Retrieval quality gate (offline, production `s3vectors` path). It is a local command: the
fixture holds transcript text and is not committed, so a fresh clone exits 2 until one is built.
See [docs/testing.md](docs/testing.md#retrieval-quality-gate):

```bash
python3 scripts/evaluate_retrieval.py
python3 scripts/evaluate_retrieval.py --index /path/to/transcripts/index.json
```

### Retrieval Gate Limits

- 24 cases is a regression set, not a relevance benchmark.
- The fixture is a subset of the archive, so recall on it is easier than in production. One case fails on the full archive and passes on the fixture.
- The offline vector search is exact; S3 Vectors in production is approximate (on 167 recorded queries it returned every exact top-5 chunk and 97.9% of the exact top 100).
- Labels are metadata-derived and owner-reviewed, not independently annotated.
- The reranker and planner are not exercised by the gate; `scripts/evaluate_end_to_end.py` measures the live reranker, answer model and citation check locally ([case study](docs/rag-evaluation-case-study.md#end-to-end-live-reranker-and-answer-model)).
- **What a citation proves.** The [citation checker](lambda/query/citation_check.py) compares bracketed sermon references with the sermons retrieved for that answer. It skips Bible references such as `[1 Kings 14]`, so a chapter number cannot be mistaken for a missing sermon. The check reports mismatches without blocking the response. Whether a passage supports a claim is a separate question.
- Claim support is measured offline by an LLM judge (Opus 4.6) that must quote the excerpt span behind each claim, checked in code (a random 40 of the claims it passed: 35 fully supported, 5 partly, none unrelated); hand checks found about 3 unsupported claims in 451, one a speech-to-text error turned into a wrong fact, which a second support-check pass now flags (6 material flags in 804 claims, 3 real) ([case study](docs/rag-evaluation-case-study.md#end-to-end-live-reranker-and-answer-model)). It is not run in CI.
- This is an independent portfolio project on one church's archive.

Results, known failures and break-it runs: [Iteration 16](docs/retrieval-quality-iterations.md#iteration-16-retrieval-quality-gate).

## Deployment Overview

Frontend:

- Cloudflare Pages serves `frontend-alternative/`.
- `wrangler.toml` points to the deployed static directory.

AWS backend:

- Terraform provisions S3, S3 Vectors (through CloudFormation), API Gateway, Cognito, Lambda, DynamoDB, CloudTrail, Bedrock Guardrails, SQS, SSM Parameter Store, and optional GuardDuty.
- CI plans the dev environment but does not auto-apply.
- First-time vector deployment requires provisioning and backfilling before switching the query runtime; follow the [two-phase migration procedure](docs/s3-vectors-migration.md#provision-and-publish).

Typical backend flow:

```bash
terraform init
terraform plan -var-file=environments/dev/terraform.tfvars
terraform apply -var-file=environments/dev/terraform.tfvars
```

See [docs/deployment.md](docs/deployment.md) and [DEPLOY.md](DEPLOY.md).

## Security Model Summary

### How to read the safety checks

The [query safety tests](scripts/test_query_safety.py) exercise the handling of sensitive requests. Recent cases cover Korean crisis language, English contractions with curly apostrophes and false matches on unrelated phrases. Run them alongside the citation tests when changing prompts or request handling.

- Cognito user pools authenticate browser users.
- API Gateway enforces Cognito authorization on query, catalog, and admin ingest routes.
- Admin ingest trigger checks Cognito groups before queuing SQS work.
- Lambda IAM policies are scoped to required S3, DynamoDB, SQS, SSM, Bedrock, and log actions where possible.
- The query role can query/read only its S3 Vectors index; vector writes use separate ingestion/publisher credentials.
- YouTube API key for AWS-managed ingestion is stored as an SSM SecureString placeholder and updated after deploy.
- S3 buckets block public access; transcript bucket uses default encryption and versioning.
- Bedrock Guardrails add API-level content controls.
- CloudTrail records AWS API activity to S3.

See [docs/security.md](docs/security.md).

## Observability Model Summary

- Lambda and API Gateway emit logs to CloudWatch.
- Query logs use a numeric `expiresAt` field for DynamoDB TTL. Older rows with string timestamps need a one-time conversion. Run `python3 scripts/fix_query_log_ttl.py TABLE_NAME` with the intended table name to count affected rows without changing them. Review the count and AWS environment before using `--apply`. See the [migration script](scripts/fix_query_log_ttl.py).
- Retrieval evaluation samples can be stored in DynamoDB.
- CloudTrail writes AWS account activity to S3.
- There are no custom CloudWatch alarms or dashboards in this repo yet; that gap is documented in [docs/observability.md](docs/observability.md).

## Cost Controls Summary

- API Gateway throttles traffic across the stage. The query handler caps questions at 1,000 characters. Query and admin handlers return HTTP 400 for malformed request bodies.
- The weekly ingest schedule is disabled. Use the [local ingestion workflow](#running-ingestion) when adding sermons.
- Static frontend avoids a web server.
- Lambda, API Gateway, DynamoDB on-demand, S3, and Bedrock are pay-per-use.
- S3 Vectors and sharded S3 postings avoid provisioned search-cluster compute cost.
- Answer, planner, and reranker caches reduce repeat Bedrock calls.
- Local ingestion throttles and batch limits reduce YouTube blocking risk and uncontrolled model usage.
- GuardDuty is optional and disabled in dev.

See [docs/cost-model.md](docs/cost-model.md).

## Teardown and Cleanup Summary

- Dev buckets use `force_destroy = true`; prod buckets do not.
- Prod DynamoDB deletion protection is enabled for selected tables.
- Terraform destroy should be used only after preserving needed transcripts, logs, and audit records.
- The vector index and bucket have CloudFormation retention policies and survive Terraform destroy. Delete them explicitly after retention review; old snapshots also require manual cleanup.
- Local secrets live outside git in `.env` or `~/.config/pulpit-ingest.env`.

See [docs/teardown.md](docs/teardown.md).

## Project Structure

```text
pulpit/
├── frontend/                    # Original terminal-style prototype UI
├── frontend-alternative/        # Current deployed static frontend
├── lambda/
│   ├── admin-trigger/           # Cognito-protected SQS ingestion trigger
│   ├── ingest/                  # Legacy/secondary AWS ingestion path
│   └── query/                   # Query API, catalog endpoint, retrieval logic
├── modules/
│   ├── ingestion/               # S3, SQS, EventBridge, ingest Lambda, SSM
│   ├── query/                   # API, auth, cache, guardrails, Lambda, S3 Vectors stack
│   └── security/                # CloudTrail and optional GuardDuty
├── environments/
│   ├── dev/
│   └── prod/
├── scripts/
│   ├── ingest-local.py
│   ├── rebuild_index.py
│   ├── publish_vector_archive.py
│   ├── test_vector_archive.py
│   ├── test_frontend.js
│   ├── evaluate_retrieval.py
│   ├── build_eval_fixture.py
│   ├── test_retrieval_gate.py
│   ├── test_citation_check.py
│   ├── run-ingest-batch.sh
│   ├── install_ingest_cron.sh
│   └── build-lambda.sh
├── docs/
│   ├── architecture.md
│   ├── s3-vectors-migration.md
│   ├── reviewer-guide.md
│   ├── runbook.md
│   ├── security.md
│   ├── observability.md
│   ├── cost-model.md
│   ├── deployment.md
│   ├── teardown.md
│   ├── tradeoffs.md
│   ├── testing.md
│   ├── adrs/
│   └── screenshots/
├── .github/workflows/ci.yml
├── DEPLOY.md
├── main.tf
├── variables.tf
├── outputs.tf
└── wrangler.toml
```

## Known Limitations

- YouTube transcript retrieval is the hardest constraint; cloud IP blocking is the reason the primary ingestion runner is local.
- Official YouTube caption download would require channel-owner OAuth 2.0 consent.
- Transcript quality depends on available YouTube captions.
- The live app is church-specific and requires Cognito access for archive queries.
- CORS is currently broad in Terraform (`Access-Control-Allow-Origin: *`) and should be tightened for a production custom domain.
- Custom CloudWatch alarms, dashboards, WAF, and automated restore drills are not yet implemented.
- Catalog metadata still loads in full; common-term lexical postings grow with the archive. Snapshot cleanup is manual, and concurrent publishers are not supported.
- Cache polling is timeout recovery, not a durable background job queue. Deployed smoke checks do not establish a relevance benchmark or complete real-user browser coverage.
- The repo carries both active and legacy paths; `main.tf` uses the low-cost local-ingest architecture, while some AWS ingestion resources remain for reference and admin-triggered queueing.

## What I Would Improve Next

- Move ingestion to the official YouTube captions API if channel-owner OAuth is approved.
- Add CloudWatch alarms for Lambda errors, API 5xx, DLQ depth, and high Bedrock spend.
- Restrict CORS to the final Cloudflare Pages/custom domain.
- Add an explicit restore drill for S3 index rollback and DynamoDB audit export.
- Add a small browser smoke test for the deployed frontend and API auth path.
- Add catalog pagination, segmented lexical postings, and retention-aware snapshot cleanup as archive growth warrants.
- Revisit OpenSearch if measured latency, richer full-text search, or filtering requirements outgrow the sharded lexical index.

## License

MIT
