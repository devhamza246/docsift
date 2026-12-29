# Docsift evals

The headline numbers for Docsift (field-level accuracy, cost per document) come from this harness. It runs the
real pipeline (`process_document`) over a labelled dataset and compares the stored fields with the truth.

## Commands (from the repo root)

| Command | What it does |
|---|---|
| `make eval-replay` (alias `make eval`) | Replays recorded model responses from `evals/recordings/`. Free, offline, byte-deterministic. Writes `evals/results/replay.json`. |
| `make eval-live` | **Spends real money.** Calls the Anthropic API, refreshes `evals/recordings/`, writes `evals/results/live.json`. Needs `ANTHROPIC_API_KEY`; refuses to start without it (exit 2). Prints a rough estimate first and aborts when cumulative cost exceeds `--max-usd` (default 3.00). |
| `make eval-report` | Prints markdown tables for every file in `evals/results/` and writes `evals/results/report.md`. |
| `python -m evals.generator` | Regenerates the synthetic dataset (see `evals/generator`). |

Direct use: `cd backend && PYTHONPATH=.. .venv/bin/python -m evals.run --mode replay --types invoice --limit 5 --out /tmp/x.json`
(`--ids a,b` selects documents by id; `--limit N` must be >= 1 and is applied after the filters, spread round-robin across types in manifest order).
`python -m evals.report [results.json ...] [--md PATH]` accepts results from either mode, including aborted runs.

The runner uses its own database, `docsift_eval` (created, migrated and truncated at start), and never the app
database. It overrides the daily spend cap for its own process only, uploads each PDF under `evals/<random>/` in
object storage and deletes that prefix afterwards. Recordings are keyed by model, stage, prompt and content, so
replay only works while prompts, models and documents are unchanged; otherwise the document is reported as failed
with `no recording for key ...` (counted, listed, never a crash). Re-run `make eval-live` after changing prompts; `--resume` reuses
every recording that still matches and pays only for the missing calls.

## Dataset and truth format

`evals/dataset/manifest.json` lists `{id, type, source, scanned, template, file, truth}` per document.
Each truth file is JSON whose keys are the schema field names (`backend/app/schemas`): amounts are decimal
strings (`"2314.10"`), dates ISO (`"2026-02-06"`), `parties` a list of strings, `quantity` an int or a decimal
string, `line_items` a list of `{description, quantity, unit_price, amount}`. A field absent from the truth (or
`null`) means the document does not state it.

## Metrics

Scalar fields are every schema field except `line_items`. Comparison is exact and deterministic; **no LLM grades anything.**

- Strings: casefold, collapse whitespace, strip punctuation at the edges. Amounts: equal within 0.005. Dates: ISO equality.
  Currency: casefold equality. (Edge punctuation is stripped, so `Acme Inc.` equals `Acme Inc`. One leading article (`the`, `a`, `an`) is also dropped on both sides, so `the State of Delaware` equals `State of Delaware`; articles inside a name are untouched. This is a symmetric equivalence definition, not a tolerance.) `list_str`: equal as sets of normalised strings. Both null: correct. One null: wrong.
- **Accuracy** = correct scalar fields / all scalar fields. Failed and unsupported documents score every field wrong
  (never skipped), and are counted in the status table.
- **Line-item F1** (reported as the mean over documents with line-item truth): a predicted row matches an expected row (greedy, one-to-one) when the descriptions are at least 85
  similar (rapidfuzz ratio on normalised text) and the amounts match; precision, recall and F1 over rows. Both empty: 1.0.
- **Accepted** field: the stored field has `review == False` and a non-null value, i.e. the product saved it without a human.
  **Auto-accepted precision** = correct accepted / accepted. **Coverage** = accepted / fields whose truth or prediction is
  non-null (null/null fields count as correct for accuracy but are excluded here).
- **Review-adjusted accuracy** counts fields sent to review as correct, because a reviewer fixes them. It is reported
  separately, labelled, and is never the headline.
- Classification accuracy, escalation rate, status counts, cost (mean/p50/p95) and latency (p50/p95, nearest-rank) by path
  (`text` or `vision`), and the 10 worst documents with expected vs actual values for every wrong field.

## Subset and partial runs

- A run narrowed by `--limit`, `--types` or `--ids` writes `evals/results/<mode>.partial.json` unless `--out` is given,
  so it never overwrites the full-run file. The results file records the selection and the dataset size.
- The report prints a **SUBSET** banner (selection, `N of M documents`) whenever a selection is set or fewer documents ran than
  the dataset holds. A **FAILED DOCUMENTS** banner appears when any document failed, was unsupported or had no recording;
  those documents are in every accuracy figure as wrong, and are excluded from cost/latency figures (their count is shown).
- A run that is aborted (`--max-usd`, Ctrl-C, an exception) still writes its results file, marked `aborted` with the unrun ids.
- `--max-usd` is a hard limit for one run (a reply may never be longer than what is left can pay for); pass the rest
  of the money when you run again. It counts only new calls when `--resume` reuses recordings; `--first a,b` runs the named documents before the others.
- Classification, escalation, status, cost and latency are split into Synthetic and Real columns like accuracy.
  A result document without a valid `source` is flagged in an **UNKNOWN SOURCE** banner and counted in neither column.

## Real documents

Put real documents in `evals/dataset/real/` (git-ignored, never committed): `<id>.pdf`, `<id>.json` (truth, same format)
and `manifest.json` in the same format as the synthetic one (the runner sets `source: "real"`; `scanned` is optional).
The runner and report pick them up automatically; the report's "Real" column reads `n/a` until they exist.

How to add them (10-15 documents, at least 5 per type you want a per-type figure for):

1. `mkdir evals/dataset/real && cp evals/real_template/manifest.json evals/dataset/real/`, then add one manifest entry
   and one truth JSON per PDF (see `evals/real_template/` for the format; ids must be unique, type is `invoice`, `receipt` or `agreement`).
2. Anonymise first: replace or black out personal names, addresses, account and card numbers. Keep layout, amounts and dates realistic.
   Label truth by hand from the document itself, never from model output. Leave a field out when the document does not state it.
3. `make eval-real-check` validates the folder (no model calls).
4. `make eval-real` runs only the real documents live (needs `ANTHROPIC_API_KEY`, spends money, writes `results/live.partial.json`).
   Real documents have no recordings, so they cannot be replayed until a live run has recorded them; recordings are in `evals/recordings/`
   and contain document text, so do not commit them for private documents.
5. `make eval-report` shows the Real column next to the Synthetic one.

## Corrections export

`python -m app.cli export-corrections` (see the README for the demo-stack command) writes JSON lines, not manifest
entries plus truth files: `{document_id, type, original_name, truth, unverified, corrected_fields}`. Only `truth`
holds values a human corrected; `unverified` is model output nobody checked, so it must not be used as truth. A
line must be hand-verified (every field checked against the document) before it is copied into `evals/dataset/real/`
as a truth file; on the public demo the corrections come from anonymous visitors.

## Committed results

- `recordings/`: model responses of the final live run (run 2). Replayable with `make eval-replay`.
- `results/live.json`: run 2 (scalar-field accuracy 99.7%). Report: `docs/eval-report.md`.
- `results/live-run1.json`: run 1, historical (88.5%, before the schema/prompt changes). Its recordings were not kept, so it is not replayable. Report: `docs/eval-report-run1.md`.
- `recordings/models.json`: the models that made the recordings, written by a full live run. A replay uses these models, not the configured ones, and says so when they differ: it then checks the pipeline code, not the configured model.
- `results/baseline.json`: the CI gate baseline, a replay of run 2's recordings through the current pipeline. It differs from run 2 since 2026-12-27, when an ambiguous date alone stopped triggering a second pass (99.4%, 1 escalation).
- `results/replay.json` and `results/*.partial.json` are git-ignored; CI regenerates them.

All of this is synthetic data. Real documents must be added under `evals/dataset/real/` and measured before any real-world accuracy is claimed.

## Honesty rules

1. Synthetic and real results are separate columns everywhere. They are never blended into one number, and the
   synthetic numbers are not evidence of real-world accuracy.
2. No LLM grading: truth is generated or hand-labelled, comparison is code.
3. Failed, unsupported and unrecorded documents score as wrong, not as missing.
4. Review-adjusted accuracy is always labelled as such and never presented as the model's accuracy.
5. Replay results are only as fresh as the recordings; the results file records the manifest hash, models and threshold.
