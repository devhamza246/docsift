# Docsift: document extraction pipeline (Design)

Status: draft for approval. Size: project. Date: 2026-11-18.

## Intent and why

Docsift is a public portfolio project proving LLM reliability and ETL discipline: messy PDFs, invoices and contracts become
validated rows in Postgres, and anything the system is unsure about goes to a human-review queue instead of being saved
silently. Audience: finance/ops teams, logistics, legal-tech and insurance founders, and Upwork buyers searching
"extract data from PDFs", "invoice OCR", "automate data entry", "parse contracts".

Headline claim: "X% field-level accuracy, $Y per document, audited on a labeled test set."
One-line pitch: "I turn document backlogs into clean database rows, with accuracy numbers you can audit."
Demo hook: upload a messy invoice, watch fields land in Postgres, low-confidence ones go to review.

## Goals

- Three document types: invoice, receipt, service agreement. A Pydantic schema per type.
- Upload via API and a simple UI; processing is async (Celery).
- Per-field value, confidence and evidence; low-confidence fields go to a review queue; reviewer corrections are stored.
- A 50-document labeled test set and an accuracy report (per field, per document type, synthetic vs real).
- Per-document cost and latency tracking, published.
- Targets: >=95% field accuracy on the 50 docs; < $0.02 and < 15 s per document (see "Cost target" for the scanned-page caveat).
- Deployed on the Ubuntu server exactly like Stacklight; README with architecture diagram, accuracy table, failure cases,
  cost breakdown; 2-minute Loom.

## Non-goals (v2)

Arbitrary document types and schema discovery; email/Drive connectors; multi-language OCR tuning; fine-tuning;
multi-tenant auth and billing; an active-learning loop (corrections are stored and exportable, nothing retrains).

## Anti-goals

- A number that cannot be defended: accuracy is never reported as one blended figure, and never graded by an LLM.
- Silent wrong data: a wrong value saved with high confidence is the worst failure, worse than sending too much to review.
- A demo that can be drained: the public instance must not be able to run up an uncapped bill.

## Constraints

- Self-hosted Ubuntu server with existing containers; ports 8780 (Stacklight) and others are taken; check before deploying.
- Models: `claude-haiku-5-5` (classification, simple docs), `claude-sonnet-5-5` (escalation, vision for scans).
- No auth by design (like Stacklight); safety comes from configuration (see Public-demo guards).
- Work done part-time over about 3 weeks, alongside Stacklight.

## Approaches considered

1. **Eval layer.** (a) Docsift ships its own `evals/` runner with plain-JSON results, wrapped into Gauge later.
   (b) Build Gauge first. **Chosen: (a)**, by the user: Gauge is not defined anywhere, and (b) would delay Docsift.
2. **Test-set truth.** (a) LLM-written documents with LLM labels: rejected as circular. (b) Generator renders documents
   from ground-truth JSON, plus a few hand-labeled real documents. **Chosen: (b), mostly synthetic, by the user.**
3. **Confidence.** (a) Trust the model's self-reported number alone: rejected, models are overconfident. (b) Model score
   combined with deterministic checks: evidence-grounding and validators. **Chosen: (b)** (my call).
4. **UI.** (a) Streamlit for upload, results and review, as the spec says. (b) React like Stacklight. **Chosen: (a)**
   (the brief names Streamlit; it is faster for a review queue).

## Design

### Architecture and flow

```
Streamlit UI --> FastAPI --> MinIO (file) + Postgres (job row) --> Redis --> Celery worker
   worker: classify (Haiku) -> extract text (PyMuPDF; scanned pages -> Sonnet vision)
        -> extract fields into the type's Pydantic schema (Haiku; escalate to Sonnet if unsure)
        -> validators -> confidence scoring -> auto-save  OR  review queue
   reviewer fixes fields in the UI -> corrections stored -> exportable to the eval set
```

Extraction uses Anthropic tool/structured output so the model must return the schema. Each field returns
`{value, confidence, evidence}` where `evidence` is the quoted source snippet.

### Confidence (my call)

A field's final confidence starts from the model's self-score and is then adjusted by deterministic checks:
- **Grounding:** the evidence quote must be found in the extracted text (fuzzy match); if not, confidence is capped low.
  For vision pages the check is skipped and a flat penalty applies.
- **Validators:** totals add up (subtotal + tax = total, line items sum), dates parse and are plausible, required fields
  present, currency codes valid. A failed validator caps every field it touches.
- **Routing:** any field below `REVIEW_THRESHOLD` (default 0.8, configurable) goes to review; the document is
  `needs_review` if any required field does. If Haiku leaves a required field low or a validator fails, escalate the
  whole document once to Sonnet before routing to review.

### Data model (Postgres)

`documents` (id, type, status, s3_key, sha256, pages, is_scanned, created_at), `extractions` (document_id, model,
fields JSONB: value/confidence/evidence/status per field), `review_items` (document_id, field, original, status),
`corrections` (field, original, corrected, reviewer, at), `usage` (document_id, stage, model, input/output tokens,
cost_usd, latency_ms). Migrations via Alembic. Stage-level usage rows make the cost breakdown a query.

### Document types

- **Invoice:** vendor, customer, invoice number, issue/due dates, currency, line items (description, qty, unit price,
  amount), subtotal, tax, total.
- **Receipt:** merchant, date, currency, line items, subtotal, tax, total, payment method.
- **Service agreement (the one contract type, my call):** parties, effective date, term, auto-renew, payment terms,
  termination notice, governing law, total fees if stated.

Exact fields, required-ness and validator rules are fixed in the schema step (Opus-level design work per the brief).

### Evaluation

- **Set:** about 40 synthetic documents from a generator (ground-truth JSON rendered to PDF through varied templates,
  fonts, currencies, formats; about a quarter rasterised, skewed and blurred into image-only scans) plus about 10 real
  documents, anonymised and hand-labeled. Real documents are never committed if they carry personal data.
- **Metric:** field-level match per field type (strings normalised, amounts within 0.005, dates compared as ISO).
  Headline = scalar fields. Line items are scored separately as row-level F1 (my call; one wrong row should not zero a document).
- **Reports:** per field, per document type, synthetic vs real, plus **auto-accepted precision and coverage**: of the fields
  saved without review, what share are correct, and what share of fields were saved without review. This is the number
  that shows the review queue works.
- **Runner:** `python -m evals.run` writes JSON results; `evals.report` renders the tables for the README. Two modes: live
  (real API, costs money, manual) and replay (recorded responses, free, deterministic).
- **CI:** unit and pipeline tests with a stubbed LLM, plus the eval runner in replay mode as a regression gate. The live
  eval runs only via manual `workflow_dispatch`. Corrections export to `evals/corrections.jsonl` for adding to the set.

### Cost target

Cost and latency are measured per document and per stage and reported by path. The < $0.02 / < 15 s target is for text
PDFs through Haiku. Scanned documents go through Sonnet vision and may exceed $0.02; the report states this plainly, with
the real number, rather than hiding it. If measurement shows it matters, the fallback is to downscale pages and cap pages
per document.

### Public-demo guards (copied from Stacklight, plus upload limits)

Daily spend cap, per-IP rate limit with `TRUST_PROXY_HEADERS` behind the tunnel, max 5 MB and 5 pages, PDF/PNG/JPEG only
(checked by content, not extension), uploaded files deleted and tables reset on a schedule (spend history kept), bounded
queue length, and a notice in the UI that uploads are processed by a third-party model API.

### Deployment (same structure as Stacklight)

- Repo layout mirrors Stacklight: `backend/`, `ui/`, `evals/`, `docs/`, `Makefile`, `docker-compose.yml`,
  `docker-compose.dev.yml`, `docker-compose.override.yml` (git-ignored), `deploy.env` (git-ignored), `deploy.sh`,
  `.env.example`, `.github/workflows/ci.yml`, `docs/deploy.md`.
- `deploy.sh` runs `docker compose -p docsift-demo ... up -d --build --wait`, layering `.env`, `deploy.env`, the override.
- Services: `api`, `worker`, `ui` (Streamlit), `postgres` (pg16, no pgvector needed), `redis`, `minio`. Each with a
  `mem_limit`, a healthcheck, `restart: unless-stopped`, on a private `docsift` network.
- Host ports loopback-only: API 8790, UI 8791 (checked free). The override joins only the `ui` service to `ingress_default`
  (alias `docsift-ui`); the API is never attached to the shared network. The existing Cloudflare tunnel gets a public hostname for the UI.
  Registering the hostname is a manual step documented in `docs/deploy.md`, not done by the build.
- `make dev-db` starts a separate `docsift-dev` project (postgres, redis, minio on high loopback ports); tests never touch
  the deployed database. Node is not needed (Streamlit UI).
- Pre-flight: check existing containers, ports and memory before the first deploy, as the brief requires.

## Left to the builder

Template and generator design, exact prompts, Alembic details, Streamlit layout, fuzzy-match threshold for grounding,
reviewer UX details, and the choice of real sample documents.

## Calls I made (for you to check)

Service agreement as the contract type; confidence = model score plus grounding plus validators with 0.8 threshold;
line items scored as row-level F1; Streamlit as the only UI (two public-facing services reduced to one hostname); MinIO
and Redis as separate containers; Alembic; replay mode for CI; `docsift-demo` project name and ports 8790/8791;
`git init` and a GitHub remote as the first scaffold step, like Stacklight.
