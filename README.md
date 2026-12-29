# Docsift

**I turn document backlogs into clean database rows, with accuracy numbers you can audit.**

Docsift takes PDF invoices, receipts and service agreements (text PDFs and scans), extracts typed fields into
Postgres, and attaches a confidence score and a supporting quote to every field. Anything it is unsure about goes to
a human review queue instead of being saved silently. Reviewer corrections are stored and can be exported as new
labelled documents for the evaluation set.

It is built for finance and ops teams, logistics, legal-tech and insurance founders who have a backlog of documents
and need rows they can trust, and who want to see how the accuracy was measured before believing a number.

**Status: measured on a synthetic set (99.7% scalar-field accuracy after one tuning round; 88.5% before it), not yet on
real documents.** See [Results](#results) for both runs and the caveats. The live demo is at
<https://docsift.hamzacodes.dev>. To set it up on a server, see [Deploy on a new server](#deploy-on-a-new-server).

## What it does

| Step | What happens |
|---|---|
| Upload | PDF up to 5 MB and 5 pages through the API or the Streamlit UI. The file goes to MinIO, a job row to Postgres, a task to Celery. |
| Sort the pages | One Haiku call looks at every page (the start of its text, or an 80 dpi image of a scan) and says what each page is: `invoice`, `receipt`, `agreement`, `other` or blank, and whether it continues an earlier page. A file can hold several documents. Pages that are not supported are skipped and the result says which and why; a file with no supported page ends as `unsupported`. |
| Read | PyMuPDF text for text pages. Scanned pages are rendered as images; a document with any scanned page goes straight to Sonnet vision. Each document in a file is read from its own pages, and one that cannot be read does not lose the others. |
| Extract | One tool call per type (forced tool choice where the model supports it, automatic elsewhere) fills a Pydantic schema: each field has a value, a model confidence and a verbatim quote from the document. Everything else that is printed (order numbers, contacts, notes) goes into an open list, `other_details`, as label, value and page. |
| Validate | Deterministic checks: totals against line items, discounts and fees, date order and ambiguity, currency, required fields. |
| Score | Per-field confidence from the model score, evidence grounding, a value-in-quote check and the validators (see Design decisions). |
| Route | Fields under the review threshold (0.8 by default) open review items. A required-field problem or a blocking validator issue makes the whole document `needs_review`; otherwise it is `saved`. |
| Correct | A reviewer edits a field and clicks Save in the Review queue tab. The correction is stored. |
| Export | `python -m app.cli export-corrections` writes one JSON line per corrected document (`pages` says where it is in the file): `truth` holds only the fields a human corrected, `unverified` holds every other (model) value. A line must be hand-verified before it joins the eval set. |

Document types: invoice, receipt, service agreement. Language: English.

### Guided walkthrough

The Streamlit UI opens with a short guided walkthrough for first-time visitors. It follows what you do: pick a document,
watch it process, read the result, correct a field in the review queue, then see the numbers. Three bundled synthetic
sample documents (an invoice, a scanned receipt and a service agreement) can be run in one click, so nothing has to be
uploaded. The "Guide" button at the top of the page reopens it at any time.

```mermaid
flowchart LR
  U["Upload (UI or API)"] --> API["FastAPI<br/>size, page, rate, spend, queue checks"]
  API --> S3[("MinIO<br/>original PDF")]
  API --> PG[("Postgres<br/>document job row")]
  API --> Q["Celery queue (Redis)"]
  Q --> C["Sort all pages into documents<br/>Haiku, one call"]
  C -->|no supported page| X["unsupported"]
  C -->|each document| T{"Any scanned page?"}
  T -->|no| H["PyMuPDF text +<br/>Haiku extract"]
  T -->|yes| V["Sonnet vision extract<br/>(scans only as images)"]
  H --> VAL["Validators"]
  V --> VAL
  VAL --> CF["Per-field confidence<br/>grounding + value-in-quote"]
  CF -->|"text path, unsure or<br/>blocking issue, not just<br/>an ambiguous date"| E["One Sonnet escalation"]
  E --> VAL
  CF --> R{"Route"}
  R -->|"all fields confident"| SAVE["saved"]
  R -->|"low confidence or<br/>blocking issue"| RQ["needs_review<br/>review queue"]
  RQ --> COR["Human correction"]
  COR --> EXP["export-corrections<br/>(JSONL: truth + unverified)"]
```

Containers in the compose stack: `api`, `worker` (Celery, documents), `maintenance` (Celery beat and scheduled jobs), `ui` (Streamlit), `postgres`, `redis`,
`minio`.

## Results

All figures come from real runs against the live API on the synthetic set. Runs 1 and 2 (2026-11-18) read 40 documents: 14 invoices, 13 receipts and 13 service agreements, 10 of them scans. Run 3 (2026-12-29) read those 40 and 3 new ones with discounts, fees and extra details. Truth comes from the generator and no LLM grades anything. There are no real documents yet, so the Real column is n/a everywhere. Full reports: [run 3](docs/eval-report.md), [run 2](docs/eval-report-run2.md), [run 1](docs/eval-report-run1.md).

**Run 3 is the current setup:** Haiku 5.5 for text, Sonnet 5.6 (reasoning effort `medium`) for scans and second passes, the `discount` and `fees` fields, and the "Other details" list. On the 40 older documents it gets the same 319 of 321 older fields right as a replay of run 2's answers through the code before the change.

**Read these caveats first.**

- The set is synthetic, made by our own generator. The figures measure pipeline reliability on that set. They are not a claim about arbitrary real-world documents.
- Run 2 was measured after one round of schema and prompt tuning on the same 40 documents, so it is an in-sample-ish figure. Run 1, before the tuning, is shown next to it.
- Each configuration was run once. There is no variance estimate, and model output is not deterministic.
- Real accuracy will differ. Real documents have not been measured.

| Measure (synthetic) | Run 1 (40 docs, before tuning) | Run 2 (40 docs) | Run 3 (43 docs, current) |
|---|---|---|---|
| Scalar-field accuracy (headline) | 88.5% (284/321) | 99.7% (320/321) | 99.5% (401/403) |
| Invoice | 100% (126/126) | 100% (126/126) | 100% (165/165) |
| Receipt | 100% (91/91) | 100% (91/91) | 99.2% (125/126) |
| Agreement | 64.4% (67/104) | 99.0% (103/104) | 99.1% (111/112) |
| Auto-accepted precision | 90.4% (254/281) | 100.0% (281/281) | 100.0% (330/330) |
| Coverage (fields accepted without review) | 89.8% (281/313) | 89.8% (281/313) | 96.8% (330/341) |
| Classification accuracy | 97.5% (39/40) | 100% (40/40) | 100% (43/43) |
| Documents failed | 1 | 0 | 0 |
| Status: saved / needs_review / failed | 28 / 11 / 1 | 28 / 12 / 0 | 37 / 6 / 0 |
| Run cost | $0.3155 | $0.3275 | $0.3315 |

Run 2 also has line-item F1 of 100%, escalation on 5 of 30 text documents, and review-adjusted accuracy of 100.0% (every field sent to review counted as correct; labelled, not the headline). Its one wrong field is `agr-001` `payment_terms`: expected "due within 15 days of invoice date", got "Net 15".

Run 3 has the same wrong field, and a day/month guess in `rcpt-012` that goes to review. Line-item F1 is 100%, with 1 second pass in 32 text documents. All 13 labelled extra details of the 3 new documents were found, no entry held a number that is not in the text, and none repeated a field.

**What the extra details cost.** On the same 40 documents a text document went from $0.0018 to $0.0024 on average and a scan from $0.0187 to $0.0239. The scan figure also contains the change from Sonnet 5.5 to 5.6.

Run 1 recordings were not kept, so run 1 cannot be replayed. Most of its agreement misses were wording granularity (term "2 years from the Effective Date" instead of "2 years", termination notice "90 days prior written notice" instead of "90 days", governing law without the leading "the"). One document failed because Haiku returned a flat-shaped tool output that did not match the schema.

**What changed between the runs (one iteration).**

1. The agreement field definitions were made precise in the tool schema and the prompt, with canonical short forms.
2. A schema-invalid first-pass output now escalates once to Sonnet instead of failing the document.
3. The eval scorer ignores a single leading article on both sides, so "the State of Delaware" equals "State of Delaware".

Separately, the first live smoke run found that Sonnet 5.5 rejects forced tool choice, so automatic tool choice is used for it. Scans and escalations had failed before that fix.

### Targets against results (run 3)

| Target from the brief | Result | Met? |
|---|---|---|
| At least 95% field accuracy | 99.5% on the synthetic set | Yes, on synthetic data only |
| Under $0.02 per document | Mean $0.0077 overall, $0.0023 text path, $0.0235 scans. p95 $0.0019 (text) and $0.0322 (scans) | The mean and text documents meet it; scans do not |
| Under 15 s per document | Median 7.3 s overall. p95 9.0 s on the text path, 12.9 s on scans | Yes; the one text document with a second pass took 18.8 s |

Prices used for cost tracking are in `backend/app/llm/pricing.py` (Haiku 5.5 at $0.10 in / $0.50 out and Sonnet 5.5 and 5.6 at $2 in / $10 out per million tokens). Latency is the sum of model-call latencies per document.

### Reproduce

```bash
make eval-replay    # replays run 3's recordings (Haiku 5.5, Sonnet 5.6) through the current pipeline; free, offline
make eval-report    # prints the tables

# Spends real money and refreshes the recordings. Needs ANTHROPIC_API_KEY. Cap with --max-usd (default 3.00):
make eval-live
# the same in throwaway containers, with a spend limit; reuses recordings that still match
scripts/eval-live.sh ENV_FILE IMAGE MAX_USD
cd backend && PYTHONPATH=.. .venv/bin/python -m evals.run --mode live --max-usd 1.50
```

A live run is not deterministic, so its numbers will differ somewhat from run 3.

**What an oracle test is, and is not.** The repository includes tests in `evals/tests/test_run.py` that run the
harness with a stand-in model (`OracleClient`) that returns the ground truth. It proves the plumbing (runner, storage, metrics and
report agree with each other). It says nothing about how accurate any real model is, and it is not an accuracy figure.

Replay only works while prompts, models and documents are unchanged; after changing a prompt, replay reports the affected documents as failed with "no recording" until `make eval-live` is run again.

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
  total or line-item validator fails, the document is extracted once more with Sonnet. A schema-invalid Haiku result also triggers that escalation instead of failing the document. An ambiguous date (03/04/2026) as the only problem does not: it goes to a person whatever a second model says. If that escalation fails, the
  first pass is kept but never auto-saved.
- **Scans go straight to Sonnet vision.** A document with any scanned page skips Haiku extraction. The vision multiplier
  is a stricter penalty: a scan needs a model self-score of about 0.95 to clear 0.8. There is no document text to ground
  against, so the quote-in-text check does not apply; the value-in-quote check does.
- **Never silent wrong data.** A document is only `saved` if every required field passed and no blocking validator
  issue exists; fail-closed handling means an unusable threshold sends everything to review.
- **Cost controls.** Daily spend cap (default $2, UTC day, checked before upload and again before each document runs),
  a bound on queued plus processing documents (default 12), a per-IP rate limit (default 20 per minute) and daily allowance (default 30 new documents), a 5 MB, 5 page and
  60,000 character limit, a sweeper that fails documents stuck for 30 minutes (`STALE_AFTER_MIN`; runs every 5), a purge that deletes finished documents (rows and stored file) `RETENTION_MINUTES` (default 30) after they finish, so nothing is kept for long (documents waiting for review stay until reviewed; 0 turns the purge off), and a scheduled data reset
  (every 6 hours by default, on the clock, so a worker restart does not postpone it; spend history is kept; set `CORRECTIONS_ARCHIVE_PATH` to append the corrections of deleted documents to a file first).
- **Files are parsed in isolation.** Every PDF is opened in a child process with a time limit, a memory limit and no
  credentials, so a crafted file can fail only itself.
- **Document text is untrusted.** The prompts say the document is data, not instructions, and every model output is
  schema-validated before use. Error messages shown to users are fixed strings; validator issue messages can embed model-extracted values, and the UI renders them inertly (as plain text, never as markup).
- **Review is human sign-off.** A reviewer's correction is stored as final (confidence 1.0, the model's old quote dropped) and the validators are not re-run on it; reviewer dates must be unambiguous (`YYYY-MM-DD`).
- **Per-call accounting.** Each model call writes its token usage and cost the moment it finishes, so a paid call stays
  counted even if the document later fails. Refusals and replies without a usable result are counted too.

## Failure cases and limits

- English only. Three document types; anything else is marked unsupported.
- Ambiguous numeric dates (for example 03/04/2026) are not guessed: they are capped at 0.5 and go to review, on text documents when the quote shows the ambiguous form and on scans whenever the stored day and month are both 12 or less and differ without a spelled-out month (so an ISO date printed on a scan also goes to review).
- Amount strings with a single separator and exactly three trailing digits are read as thousands (`1.234` is 1234,
  not 1.234). This is a heuristic in `parse_amount`; a genuine three-decimal amount would be misread.
- The rate limiter is in memory inside the API process, so it assumes a single API worker.
- No authentication, by design. Each browser session sees only its own documents: access is by random document id, so a page refresh starts empty
  and whoever has an id can open that document until it is deleted. Uploads are sent to a
  third-party model API (Anthropic); upload only non-sensitive documents.
- Agreements are sensitive to wording granularity. In run 1 most agreement misses were the model returning a longer phrase than the schema's short form ("2 years from the Effective Date" for "2 years"); precise field definitions fixed that on the synthetic set, but real contracts phrase these terms far more variably and will need review more often. The one remaining miss in run 2 is `payment_terms` returned as "Net 15" for "due within 15 days of invoice date".
- Sonnet 5.5 and 5.6 reject forced tool choice, so Sonnet runs with automatic tool choice. It is not guaranteed to call the tool, and a missing or invalid tool output fails closed.
- Ambiguous numeric dates (03/04/2026) go to review rather than being guessed; this lowers coverage (89.8% of fields auto-accepted in both runs).
- Latency: a text document that needs a second pass takes longer than the 15 s target (18.8 s in run 3, 1 document in 32).
- Scans cost more and are held to a stricter confidence bar, so more of them go to review.
- Maximum 5 pages, 5 MB and 60,000 characters per file.
- Sorting the pages of a file is tested with scripted model answers only. Every document of the evaluation set has one page, so no figure
  above says how often a real model groups the pages of a longer file correctly. Two receipts on one page are read as one document.
- `other_details` is copied, not checked: no confidence, no review. In a text PDF an entry with a number that is not in the text is
  marked "check this"; a scan has no text to compare with. Long legal text is shortened, extra columns of an item table are listed only
  for tables of up to 10 rows, and at most 40 entries are asked for. When something may be missing the page says so: always for agreements (clauses are shortened), and when a longer number of a text page is nowhere in the result. Missing words without a number can still go unnoticed. Pages of other document types are still skipped.
- Photos are turned upright and scaled to 2576 px on the long edge before the model sees them.
- The Celery worker runs at concurrency 1; a restart can fail or sweep in-flight documents.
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
cp .env.example .env                  # for deploy.sh; add a POSTGRES_PASSWORD line, set S3_ACCESS_KEY, S3_SECRET_KEY, ANTHROPIC_API_KEY
DOCSIFT_IMAGE_MODE=build ./deploy.sh  # or: make up   (builds here; compose project docsift-demo)
curl -s http://127.0.0.1:8790/health
```

Open <http://127.0.0.1:8791>, upload a file from `evals/dataset/` (for example `inv-001.pdf`), and watch the result appear
(or land in the Review queue). Export corrections after reviewing (inside the demo stack, where the data lives):

```bash
docker compose -p docsift-demo exec worker python -m app.cli export-corrections --out /tmp/corrections.jsonl
docker compose -p docsift-demo cp worker:/tmp/corrections.jsonl .
```

Each line separates `truth` (human-corrected fields) from `unverified` (model output nobody checked); verify a line by
hand before adding it to the eval set. Stop with `make down` (dev services) or
`make down-demo` (the demo stack).

## Deploy on a new server

This puts Docsift online at <https://docsift.hamzacodes.dev>, behind the home server's nginx and Cloudflare tunnel.
To try it on your own computer, see [Run it locally](#run-it-locally).

✅ = run on an empty Docker machine on 2026-12-29, with made-up passwords and no Anthropic key.
⚠️ = not tested on a clean machine.

### Quick steps

1. Set up the server first: steps 1 to 8 of the [homelab guide](https://github.com/devhamza246/homelab#set-up-a-new-server) (private repository). ⚠️
2. Create an Anthropic API key at [platform.claude.com](https://platform.claude.com/), under API keys. Set a monthly spend limit there. ⚠️
3. Download the code. ✅
   ```bash
   cd /mnt/Data/Github
   git clone https://github.com/devhamza246/docsift.git
   cd docsift
   ```
   Stay in this folder for all the next steps.
4. Create the settings file. This also makes the passwords. ✅
   ```bash
   [ -e .env ] || printf 'POSTGRES_PASSWORD=%s\nS3_ACCESS_KEY=%s\nS3_SECRET_KEY=%s\nANTHROPIC_API_KEY=\n' \
     "$(openssl rand -hex 24)" "$(openssl rand -hex 10)" "$(openssl rand -hex 24)" > .env
   chmod 600 .env
   ```
5. Copy the two other settings files. They need no changes. ✅
   ```bash
   cp deploy.env.example deploy.env
   cp docker-compose.override.example.yml docker-compose.override.yml
   ```
6. Open the settings file with `nano .env`. Paste your key after `ANTHROPIC_API_KEY=`. Save with Ctrl+O, Enter, Ctrl+X. ⚠️

   This is the only setting you must fill in.
7. Start Docsift. ✅
   ```bash
   ./deploy.sh
   ```
8. Check that it runs on the server. ✅
   ```bash
   docker compose -p docsift-demo ps             # 7 containers, all "healthy"
   curl -s http://127.0.0.1:8790/health; echo    # {"status":"ok"}
   ```
9. Check that it works for visitors: open <https://docsift.hamzacodes.dev> and run the sample invoice. You should see the result in under a minute. ⚠️

Something wrong? See [Problems](#problems). Everything below is for looking things up.

### Before you start

- Free memory: about 700 MB idle. The container limits add up to 3.5 GB.
- Host ports 8790 and 8791 must be free: `ss -ltn | grep -E ':(8790|8791)\b'` prints nothing.
- Docsift needs no other app and no GitHub runner.
- The site has no login, on purpose. Anyone can upload, so use an Anthropic key made only for Docsift. Never publish the
  API or set `DOCSIFT_BIND` to a public address.
- Background, limits and daily operation are in [docs/deploy.md](docs/deploy.md).

### Required settings

These are in `.env`. Quick step 4 makes all of them except the Anthropic key. It never replaces an existing `.env`, because
the database password must match the stored data. Do not copy `.env.example`: it is for local development.

| Setting | Where it comes from | What it is |
|---|---|---|
| `ANTHROPIC_API_KEY` | You: [platform.claude.com](https://platform.claude.com/), API keys | Pays for reading documents. Without it the site opens, but every document fails |
| `POSTGRES_PASSWORD` | Made in step 4 | Database password. Letters and digits only, because it becomes part of a URL |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Made in step 4 | Login of the file store (MinIO), at least 3 and 8 characters |

`docker-compose.override.yml` is also required, without edits: it connects the UI to nginx.

### Optional settings

Change these in `deploy.env`, which wins over `.env`, then run `./deploy.sh`. Skip this table on a first setup.

| Setting | Default | What it is |
|---|---|---|
| `DOCSIFT_API_PORT`, `DOCSIFT_UI_PORT` | 8790, 8791 | Ports on the server itself, for checks. Visitors do not use them |
| `DAILY_SPEND_CAP_USD` | 2 | The demo stops taking documents for the day (UTC) at this model cost |
| `RATE_LIMIT_PER_MIN` | 20 | Uploads and review saves per visitor address per minute |
| `TRUST_PROXY_HEADERS` | `false`; the file sets `true` | Reads the visitor's address from nginx. Already set for you. Must be `true` behind the shared nginx, otherwise all visitors share one limit, and `false` anywhere else |
| `DOCSIFT_BIND` | 127.0.0.1 | Address the two ports listen on. Leave it out |
| `MAX_UPLOADS_PER_DAY` | 30 | New documents per visitor address in 24 hours |
| `MAX_UPLOAD_MB`, `MAX_PAGES`, `MAX_TEXT_CHARS` | 5, 5, 60000 | Size limits per document. nginx refuses more than 6 MB |
| `MAX_PENDING_RUNS` | 12 | Documents that may wait or run at once |
| `REVIEW_THRESHOLD` | 0.8 | Fields with a lower confidence go to review |
| `HAIKU_MODEL`, `SONNET_MODEL` | `claude-haiku-5-5`, `claude-sonnet-5-6` | Models. A new one also needs its price in `backend/app/llm/pricing.py`, or documents are refused |
| `RETENTION_MINUTES` | 30 | Finished documents are deleted after this time. 0 keeps them until the reset |
| `DEMO_RESET_INTERVAL_H` | 6 | All documents are deleted this often, in hours |
| `STALE_AFTER_MIN` | 30 | A document stuck for this long is marked as failed |
| `CORRECTIONS_ARCHIVE_PATH` | empty | File that keeps reviewers' corrections when documents are deleted. Needs an extra volume ([details](docs/deploy.md#6-operate)) |
| `S3_BUCKET` | `docsift` | Bucket name. Created at the first start |
| `POSTGRES_DATA_DIR` | Docker volume | Full path of the folder for the database files, for a faster disk. Stop the app and copy the files there first, otherwise it starts with an empty database |

`DATABASE_URL`, `REDIS_URL`, `S3_ENDPOINT` and `API_URL` are fixed in `docker-compose.yml`, and `deploy.sh` sets
`DOCSIFT_IMAGE_TAG`; setting them yourself does nothing.

### Database and data ✅

Nothing to do. The first start creates the volumes `docsift-demo_pgdata` (database) and `docsift-demo_miniodata`
(uploaded files), the tables and the bucket. Every later start applies new database migrations by itself. The three
sample documents are part of the image.

Nothing has to be copied from an old server, because documents are deleted within hours anyway. The daily spend counter
starts again at zero.

### Problems

| You see | Do |
|---|---|
| `No CI image for ...` | Wait until [CI](https://github.com/devhamza246/docsift/actions) is green for this commit, or repeat `docker login ghcr.io` (homelab step 3) |
| `This checkout has local edits` | `git status` shows them. Undo them |
| The site answers `502` | The UI is down, or `docker-compose.override.yml` is missing (quick step 5) |
| The site answers `530` | The Cloudflare tunnel is down (homelab step 8) |
| The site is not found | The tunnel needs the route `docsift.hamzacodes.dev` to `http://my_portfolio_nginx:80` (homelab step 8). nginx's file for the site is already in the homelab repository |
| Every document fails | Usually the Anthropic key. Look at `docker compose -p docsift-demo logs --tail 50 worker`. A refused key or used-up credit also writes a `HOMELAB_ALERT` line there, which the home server turns into a Slack message |

More checks on the server ✅

```bash
curl -s http://127.0.0.1:8790/status; echo           # "status":"ok" and your spend cap
curl -s http://127.0.0.1:8791/_stcore/health; echo   # ok
docker network inspect ingress_default --format '{{range .Containers}}{{.Name}} {{end}}'   # contains docsift-demo-ui-1, never the api
```

`deploy.sh` downloads the images that GitHub built and scanned for this exact commit. In an emergency
`DOCSIFT_IMAGE_MODE=build ./deploy.sh` builds on the server instead, which skips the security scan.

### Deploy a new version

Merging does not deploy Docsift. After CI is green on `main` ✅

```bash
git checkout main && git pull --ff-only && ./deploy.sh
```

After changing `.env` or `deploy.env`, run `./deploy.sh` again. The database password is the exception, because Postgres
reads it only when the volume is new. Change it in `.env`, then ✅

```bash
echo "ALTER USER docsift PASSWORD '$(sed -n 's/^POSTGRES_PASSWORD=//p' .env)';" |
  docker compose -p docsift-demo exec -T postgres psql -U docsift && ./deploy.sh
```

### Rollback ✅

```bash
git log --oneline -10                 # pick the last good commit
git checkout --detach <COMMIT>
./deploy.sh
```

Go forward again with the command from "Deploy a new version". Good to know:

- Images exist for commits on `main` since `64b5417` (2026-12-20).
- Rollback changes the program only. Documents and settings stay, and database migrations are not undone: a commit older
  than the newest applied migration does not start (`Can't locate revision` in the `api` log). Going back to a commit
  before "Check every page" (2026-12-29) needs this **before** the checkout, while the newer version is still running:
  `docker compose -p docsift-demo exec api alembic -c alembic.ini downgrade 0003`. Files that hold several documents then
  show only one of them.
- To take the site offline and keep the data: `docker compose -p docsift-demo stop`. Never add `-v` to `down`: that
  deletes the volumes.

## Roadmap (v2)

- More document types and schema discovery.
- Email and Drive connectors.
- Multi-language support and OCR tuning.
- Fine-tuning, and an active-learning loop that uses stored corrections (today they are only exported).
- Multi-tenant auth and billing.
- A real-document evaluation set measured alongside the synthetic one.

## License

MIT, see [LICENSE](LICENSE).

---

More on how Docsift was designed and what it does: [Docsift project write-up on hamzacodes.dev](https://hamzacodes.dev/projects/docsift).

Built by Hamza Hameed, Python backend & AI engineer in Lahore - [hamzacodes.dev](https://hamzacodes.dev)
