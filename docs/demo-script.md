# Demo script (2-minute Loom)

Everything here is a plan for recording. No accuracy, cost or latency figure appears in this file: none has been
measured against the live API yet. Read any number off the screen on the day, and show the accuracy table only after
`make eval-report` has produced it.

The thought to land: "this system fills database rows from documents, shows the quote behind every field, and sends
anything it is unsure about to a person instead of guessing."

## Sample files (all in `evals/dataset/`, synthetic)

| Role | File | Why |
|---|---|---|
| Clean invoice (text PDF) | `inv-001.pdf` | Haiku text path; fields should land without review. |
| Scanned receipt | `rcpt-005.pdf` | Scan: Sonnet vision path, stricter confidence, most likely to show a review item. |
| Agreement | `agr-001.pdf` | Third document type: parties, dates, term. |

The expected values are in the matching `.json` files (`inv-001.json` and so on). If a take does not produce a
review item on the scan, try `inv-003.pdf` or `rcpt-009.pdf` (also scans). Which fields end up in review depends on the
model on the day; do not promise one on camera.

## Time-coded script

| Time | Show | Say |
|---|---|---|
| 0:00-0:10 | The UI, Upload tab, privacy notice visible. | "Docsift turns a pile of PDFs into database rows, and tells you which rows it does not trust." |
| 0:10-0:35 | Upload `inv-001.pdf`. Open History and wait for `saved`. Open the document: fields, confidence and the quote for each. | "A clean invoice. Every field has a confidence and the exact quote it came from. This one cleared the threshold, so it was saved without a person touching it." |
| 0:35-1:05 | Upload `rcpt-005.pdf` (scan). When it finishes, open the Review queue tab. | "A scanned receipt. Scans go straight to the stronger vision model and are held to a stricter bar, so more of them need a look. This field is below the threshold, and it is shown next to the page." |
| 1:05-1:25 | Correct one field in the review queue, click Save. Show it leave the queue. | "I fix the value and save. The correction is stored, not thrown away." |
| 1:25-1:40 | Terminal: `docker compose -p docsift-demo exec worker python -m app.cli export-corrections --out /tmp/corrections.jsonl`, then show the first record of the file. | "Corrected documents export as candidate labels: what I fixed is marked as truth, everything else as unverified until someone checks it." |
| 1:40-1:55 | Upload `agr-001.pdf` and show its fields briefly, or skip if time is short. PLACEHOLDER (only once measured): show the table from `make eval-report` (`evals/results/report.md`). | "Accuracy is measured on a generated test set where the right answer is known, never graded by another model. Synthetic and real documents are reported separately." Say numbers aloud only if they are on screen from a real run. |
| 1:55-2:00 | The README Results section, then the repo. | "The README says what is measured, what is not, and the command that reproduces it." |

If the accuracy table does not exist yet, cut that step and say instead: "Accuracy has not been measured against the
live API yet; the command to do it is in the README."

## Recording checklist

- [ ] `.env` has the key set; the demo spend cap (`DAILY_SPEND_CAP_USD`, default 2) is enough for several takes.
- [ ] Stack running (`./deploy.sh`, or the local run in the README) and `curl -s http://127.0.0.1:8790/status` shows `ok`.
- [ ] Start clean: `docker compose -p docsift-demo exec worker python -m app.cli reset-demo` so the queue and history are empty.
- [ ] Browser: 1440x900, one clean window, bookmarks and other tabs hidden, notifications off.

## Keep off camera

- `.env`, `deploy.env`, any terminal that prints environment variables, the provider console and the API key.
- Real documents or anything with personal data; use only the synthetic files above.
- Cost or latency numbers you have not read off the screen in that take.
