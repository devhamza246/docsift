# Check every page of a file

**Asked by Hamza, 2026-12-29:** "A user will not know which pages docsift can read."

**The case.** A 4-page scan held a lab request form, a lab bill and two pharmacy receipts. Docsift looked only at page 1,
called the file unsupported and never read the three pages it could have read.

## Goals

- Every page of a multi-page file is checked. Supported pages are read; the user is told, page by page, what was read and
  what was skipped and why.
- One file may hold several documents (two receipts). A normal multi-page invoice or agreement is still read as one.
- One bad document in a file does not lose the others.
- Single-page files behave exactly as before, so the 40 saved eval recordings stay valid (all 40 are one page).

**Not goals:** new document types, more pages per file, splitting one page that shows two receipts, and any paid test call.

## Approaches

1. **One sorting call over all pages, several extractions per file (picked).** Haiku sees every page at once and answers, per
   page, its type and whether it continues an earlier page. One stored file, one `documents` row, one purge.
2. **Classify each page on its own.** Cannot tell page 2 of an invoice from a second invoice.
3. **Split the file into child documents, each its own row and task.** The parent's purge, duplicate check and review
   lifetime all become special cases, and the worker runs one task at a time, so nothing gets faster.

## Design

**Sorting** (`app/pipeline/sorting.py`, files with more than one page):

- A page with no text and nothing to look at is blank: skipped without a model call.
- One page left: the existing `classify` call decides. More than one: one Haiku call, stage `classify`, tool `sort_pages`,
  with the first 2,000 characters of each text page and an 80 dpi image of each scan. At Haiku's price five scans cost
  roughly a tenth of a cent.
- The answer must name each page exactly once, else the file fails like any bad model answer.
- Grouping is code, not model: a page that continues joins the latest document of its type; an `other` page that continues
  joins the document on the page just before it (terms on the back of an invoice); any other supported page starts a new
  document; everything else is skipped.

**Reading.** Each document is extracted, validated and scored on its own pages, by the existing code. A scan sends only its own
document to Sonnet, not the whole file.

**One document fails:** its pages are reported as `failed` and the rest is kept. If none can be read, the file fails with the
same messages as today. A temporary model error still retries the whole file; on the last attempt it counts as that one
document failing. A timeout keeps what was finished.

**Status of the file:** `needs_review` if any document needs it, else `saved`; `unsupported` if no page is supported.

**Data** (migration 0004, additive, existing rows filled in): `documents.page_report` (JSON list of `{page, outcome, type}`,
outcome `read | failed | skipped | blank`; null for one-page files), `extractions.type / pages / position`,
`review_items.extraction_id`, `corrections.extraction_id`. `documents.type` is null when a file holds different types. The
model's own words about a page are never stored or shown.

**API.** `GET /documents/{id}` returns `extractions` (a list, replacing `extraction`) and `page_report`. Review items carry
the type and pages of their document. The UI is the only client and is deployed together with the API.

**UI.** The result starts with a list of pages (read as what, or skipped and why), then one section per document. The review tab
groups fields per document and numbers the page previews.

**Limits that stay:** 5 MB, 5 pages, 60,000 characters, the daily spend cap, 30 files a day.

## Known gaps

- The sorting call has no recorded or live measurement: that costs money and Hamza said no paid tests.
- Going back to a commit before this one needs `alembic downgrade 0003` first (README, Rollback).
