# Docsift

**I turn document backlogs into clean database rows, with accuracy numbers you can audit.**

Docsift takes PDF invoices, receipts and service agreements (text PDFs and scans), extracts typed fields into
Postgres, and attaches a confidence score and a supporting quote to every field. Anything it is unsure about goes to
a human review queue instead of being saved silently. Reviewer corrections are stored and can be exported as new
labelled documents for the evaluation set.

It is built for finance and ops teams, logistics, legal-tech and insurance founders who have a backlog of documents
and need rows they can trust, and who want to see how the accuracy was measured before believing a number.

**Status: accuracy and cost have not been measured against the live API yet.** See [Results](#results). The live
demo is not deployed yet (see [Deployment](#deployment)).

## What it does

| Step | What happens |
|---|---|
| Upload | PDF up to 5 MB and 5 pages through the API or the Streamlit UI. The file goes to MinIO, a job row to Postgres, a task to Celery. |
| Classify | Haiku reads page 1 (text, or an 80 dpi image if page 1 is a scan) and answers `invoice`, `receipt`, `agreement` or `other`. `other` ends as `unsupported`. |
| Read | PyMuPDF text for text pages. Scanned pages are rendered as images; a document with any scanned page goes straight to Sonnet vision. |
| Extract | One tool call per type (forced tool choice where the model supports it, automatic elsewhere) fills a Pydantic schema: each field has a value, a model confidence and a verbatim quote from the document. |
| Validate | Deterministic checks: totals against line items, date order and ambiguity, currency, required fields. |
| Score | Per-field confidence from the model score, evidence grounding, a value-in-quote check and the validators (see Design decisions). |
| Route | Fields under the review threshold (0.8 by default) open review items. A required-field problem or a blocking validator issue makes the whole document `needs_review`; otherwise it is `saved`. |
| Correct | A reviewer edits a field and clicks Save in the Review queue tab. The correction is stored. |
| Export | `python -m app.cli export-corrections` writes one JSON line per corrected document: `truth` holds only the fields a human corrected, `unverified` holds every other (model) value. A line must be hand-verified before it joins the eval set. |

Document types: invoice, receipt, service agreement. Language: English.

```mermaid
flowchart LR
  U["Upload (UI or API)"] --> API["FastAPI<br/>size, page, rate, spend, queue checks"]
  API --> S3[("MinIO<br/>original PDF")]
  API --> PG[("Postgres<br/>document job row")]
  API --> Q["Celery queue (Redis)"]
  Q --> C["Classify<br/>Haiku, page 1"]
  C -->|other| X["unsupported"]
  C --> T{"Any scanned page?"}
  T -->|no| H["PyMuPDF text +<br/>Haiku extract"]
  T -->|yes| V["Sonnet vision extract<br/>(scans only as images)"]
  H --> VAL["Validators"]
  V --> VAL
  VAL --> CF["Per-field confidence<br/>grounding + value-in-quote"]
  CF -->|"text path, unsure or<br/>blocking issue"| E["One Sonnet escalation"]
  E --> VAL
  CF --> R{"Route"}
  R -->|"all fields confident"| SAVE["saved"]
  R -->|"low confidence or<br/>blocking issue"| RQ["needs_review<br/>review queue"]
  RQ --> COR["Human correction"]
  COR --> EXP["export-corrections<br/>(JSONL: truth + unverified)"]
```

Containers in the compose stack: `api`, `worker` (Celery with embedded beat), `ui` (Streamlit), `postgres`, `redis`,
`minio`.

## Results

**Accuracy and cost have not been measured against the live API yet.** No Anthropic API key was configured when this
README was written, so every figure below is "not yet measured". Nothing here is an estimate dressed as a result.

To produce the numbers (needs `ANTHROPIC_API_KEY` in the environment; this spends real money, capped by `--max-usd`,
default 3.00):

```bash
export ANTHROPIC_API_KEY=...      # a key for this purpose, with a provider-side spend limit
make eval-live                    # 40-document synthetic set, default cap --max-usd 3.00; aborts and still writes results if exceeded
make eval-report                  # prints the tables and writes evals/results/report.md

# to set a different cap, call the runner directly (same thing the make target runs):
cd backend && PYTHONPATH=.. .venv/bin/python -m evals.run --mode live --max-usd 1.50
```

The report fills this shape (the live run writes `evals/results/live.json`). Every cell is not yet measured:

| Measure | Synthetic (40 docs) | Real documents |
|---|---|---|
| Scalar field accuracy, all types (headline) | not yet measured | not yet measured (no real set yet) |
| Accuracy per type: invoice / receipt / agreement | not yet measured | not yet measured |
| Accuracy per field | not yet measured | not yet measured |
| Line-item row F1 (mean over documents with line items) | not yet measured | not yet measured |
| Classification accuracy, escalation rate | not yet measured | not yet measured |
| Auto-accepted precision (accepted fields that are correct) | not yet measured | not yet measured |
| Coverage (fields accepted without review) | not yet measured | not yet measured |
| Review-adjusted accuracy (labelled, never the headline) | not yet measured | not yet measured |

| Cost and latency by path | Text path (Haiku, escalation when needed) | Vision path (scans, Sonnet) |
|---|---|---|
| Cost per document (mean, p50, p95) | not yet measured | not yet measured |
| Latency (p50, p95) | not yet measured | not yet measured |

**Targets, not results:** at least 95% field accuracy on the labelled set, under $0.02 and under 15 s per text
document. Scanned documents go to the more expensive model and are expected to cost more; no figure is claimed for
them. Prices used for cost tracking are in `backend/app/llm/pricing.py` (Haiku 5.5 at $0.10 in / $0.50 out and Sonnet 5.5
at $2 in / $10 out per million tokens, as retrieved from the provider's pricing page on 2026-11-18).

**What an oracle test is, and is not.** The repository includes tests in `evals/tests/test_run.py` that run the
harness with a stand-in model (`OracleClient`) that returns the ground truth. It proves the plumbing (runner, storage, metrics and
report agree with each other). It says nothing about how accurate any real model is, and it is not an accuracy figure.

`make eval-replay` (alias `make eval`) replays recorded model responses offline for free. Recordings only exist after a
live run, so until then replay reports each document as failed with "no recording" and scores it wrong.

## How accuracy is measured

- **Truth comes from the generator, not from a model.** `python -m evals.generator` renders 40 synthetic PDFs
  (14 invoices, 13 receipts, 13 agreements, 10 of them scans) from known values, so the expected answer is known by
  construction. No LLM grades anything; comparison is code.
- **Scalar fields are the headline.** Every schema field except line items is compared exactly after normalisation
  (strings casefolded, amounts within 0.005, dates as ISO, party lists as sets). A missing value where the truth has one
  is wrong; both null is correct.
- **Line items are scored separately** as row-level F1: a predicted row matches an expected row when descriptions are at
  least 85 similar and amounts match.
- **Synthetic and real are never blended.** They are separate columns everywhere. Synthetic numbers are not evidence of
  real-world accuracy. Real documents go in `evals/dataset/real/` (git-ignored) and show up automatically.
- **Failed and unsupported documents count as wrong**, not as missing.
- **Review-adjusted accuracy** (fields sent to review counted as correct, because a reviewer fixes them) is reported
  separately and labelled. It describes the product with a human in the loop, not the model.
- Full rules: [evals/README.md](evals/README.md).

## Design decisions

- **Confidence is not just the model's own score.** For each field the score is the model's confidence (clamped to 0-1),
  multiplied by 0.85 on the vision path, then capped by the lowest applicable check: 0.5 when the quote is missing
  (both paths) or cannot be found in the document text (text path only), 0.5 when the extracted value does not appear in its own quote
  (both paths), 0.6 when a validator names the field, 0.5 for an ambiguous date (on scans: whenever day and month are both 12 or less and differ and the quote does not spell out the month). Fields below 0.8 go to review.
  The thresholds and caps are constants in `backend/app/pipeline/confidence.py` and `REVIEW_THRESHOLD`.
- **Haiku first, one Sonnet escalation.** Text documents are extracted by Haiku. If the result needs review or a
  total or line-item validator fails, the document is extracted once more with Sonnet. A schema-invalid Haiku result also triggers that escalation instead of failing the document. If that escalation fails, the
  first pass is kept but never auto-saved.
- **Scans go straight to Sonnet vision.** A document with any scanned page skips Haiku extraction. The vision multiplier
  is a stricter penalty: a scan needs a model self-score of about 0.95 to clear 0.8. There is no document text to ground
  against, so the quote-in-text check does not apply; the value-in-quote check does.
- **Never silent wrong data.** A document is only `saved` if every required field passed and no blocking validator
  issue exists; fail-closed handling means an unusable threshold sends everything to review.
- **Cost controls.** Daily spend cap (default $2, UTC day, checked before upload and again before each document runs),
  a bound on queued plus processing documents (default 12), a per-IP rate limit (default 20 per minute), a 5 MB and
  5 page limit, a sweeper that fails documents stuck for 30 minutes (`STALE_AFTER_MIN`; runs every 5), and a scheduled data reset
  (every 6 hours by default, on the clock, so a worker restart does not postpone it; spend history is kept; set `CORRECTIONS_ARCHIVE_PATH` to append the corrections of deleted documents to a file first).
- **Document text is untrusted.** The prompts say the document is data, not instructions, and every model output is
  schema-validated before use. Error messages shown to users are fixed strings; validator issue messages can embed model-extracted values, and the UI renders them inertly (as plain text, never as markup).
- **Review is human sign-off.** A reviewer's correction is stored as final (confidence 1.0, the model's old quote dropped) and the validators are not re-run on it; reviewer dates must be unambiguous (`YYYY-MM-DD`).
- **Per-call accounting.** Each model call writes its token usage and cost the moment it finishes, so a paid call stays
  counted even if the document later fails.

## Failure cases and limits

- English only. Three document types; anything else is marked unsupported.
- Ambiguous numeric dates (for example 03/04/2026) are not guessed: they are capped at 0.5 and go to review, on text documents when the quote shows the ambiguous form and on scans whenever the stored day and month are both 12 or less and differ without a spelled-out month (so an ISO date printed on a scan also goes to review).
- Amount strings with a single separator and exactly three trailing digits are read as thousands (`1.234` is 1234,
  not 1.234). This is a heuristic in `parse_amount`; a genuine three-decimal amount would be misread.
- The rate limiter is in memory inside the API process, so it assumes a single API worker.
- No authentication, by design. Visitors see each other's uploads and the shared review queue. Uploads are sent to a
  third-party model API (Anthropic); upload only non-sensitive documents.
- Scans cost more and are held to a stricter confidence bar, so more of them go to review.
- Maximum 5 pages and 5 MB per document.
- The Celery worker runs at concurrency 1 and hosts the scheduler; a restart can fail or sweep in-flight documents.
- The synthetic set is generated from templates, so it is cleaner than real-world paperwork. Real accuracy will differ.
- Corrections are exported, nothing retrains on them. The scheduled reset deletes them unless `CORRECTIONS_ARCHIVE_PATH` is set.

## Run it locally

Requirements: Docker, Python with the backend virtualenv at `backend/.venv`.

```bash
cp .env.example backend/.env          # backend commands read backend/.env (the path is relative to the working directory)
                                      # set ANTHROPIC_API_KEY to process documents; without it, documents fail cleanly
make dev-db                           # Postgres, Redis and MinIO on loopback ports (project docsift-dev)
make test                             # backend tests against the dev database
```

To run the whole stack (API on 127.0.0.1:8790, UI on 127.0.0.1:8791):

```bash
cp .env.example .env                  # for deploy.sh (read by compose from the repo root); set POSTGRES_PASSWORD, S3_ACCESS_KEY, S3_SECRET_KEY, ANTHROPIC_API_KEY
./deploy.sh                           # or: make up   (compose project docsift-demo)
curl -s http://127.0.0.1:8790/health
```

Open <http://127.0.0.1:8791>, upload a file from `evals/dataset/` (for example `inv-001.pdf`), and watch it appear in
History or the Review queue. Export corrections after reviewing (inside the demo stack, where the data lives):

```bash
docker compose -p docsift-demo exec worker python -m app.cli export-corrections --out /tmp/corrections.jsonl
docker compose -p docsift-demo cp worker:/tmp/corrections.jsonl .
```

Each line separates `truth` (human-corrected fields) from `unverified` (model output nobody checked); verify a line by
hand before adding it to the eval set. Stop with `make down` (dev services) or
`make down-demo` (the demo stack).

## Deployment

Same structure as Stacklight: `deploy.sh` runs the stack as the compose project `docsift-demo`; the shared nginx
(`my_portfolio_nginx`, `~/docker/services/ingress`) terminates TLS and routes by hostname to containers on
`ingress_default`. Only the UI joins that network (alias `docsift-ui`); the unauthenticated API is never routed
through nginx. The server block is `docs/ingress/docsift.conf`. Full steps and rollback: [docs/deploy.md](docs/deploy.md).

**The live demo is not deployed yet.** Planned URL: `https://docsift.hamzacodes.dev` (planned, not live).

## Roadmap (v2)

- More document types and schema discovery.
- Email and Drive connectors.
- Multi-language support and OCR tuning.
- Fine-tuning, and an active-learning loop that uses stored corrections (today they are only exported).
- Multi-tenant auth and billing.
- A real-document evaluation set measured alongside the synthetic one.

## License

MIT, see [LICENSE](LICENSE).
