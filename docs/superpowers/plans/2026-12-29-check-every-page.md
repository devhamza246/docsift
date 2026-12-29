# Check Every Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Read every supported page of an uploaded file and say which pages were read or skipped.

**Architecture:** A sorting step groups pages into documents; the existing extraction code runs once per group; one
`documents` row now has several `extractions`.

**Tech Stack:** Python 3.12, SQLAlchemy, Alembic, Streamlit. No new dependencies.

**Spec:** docs/superpowers/specs/2026-12-29-check-every-page-design.md

## Global Constraints

- Prompts, tool schemas and content for one-page files must not change (recording keys).
- No paid model calls. No real documents in tests or screenshots.
- Never show or store model-written text about a page.

## Review Focus

- Terms-and-conditions page behind an invoice: stays in the invoice.
- Blank back sides in a duplex scan: skipped, never split a document.
- Two receipts with the same field in review: a correction changes only its own receipt.
- One unreadable receipt between good ones: the others are kept and the page is named.
- All pages unsupported: every page is still listed.

### Task 1: Migration and models

**Files:** `backend/app/models.py`, `backend/app/migrations/versions/0004_several_documents_per_file.py`, `backend/tests/test_models.py`

- [ ] Failing test: upgrade from 0003 with an existing invoice in review fills `extractions.type`, `review_items.extraction_id`
      and `corrections.extraction_id`; downgrade to 0003 works.
- [ ] Add columns and migration; the no-drift test passes.

### Task 2: Sorting

**Files:** `backend/app/pipeline/sorting.py`, `backend/app/pipeline/prompts.py` (`SORT_SYSTEM`), `backend/tests/test_sorting.py`

**Produces:** `PageAnswer(page: int, type: str, continues: bool)`, `Group(type: DocType, pages: list[int])`,
`parse_answer(data, expected: list[int]) -> list[PageAnswer]` (ValueError if invalid),
`group_pages(answers) -> list[Group]`, `SORT_TOOL`. Page numbers are 1-based.

- [ ] Failing tests for each grouping rule in the spec and for missing, repeated, unknown and mistyped pages.
- [ ] Implement.

### Task 3: Pipeline

**Files:** `backend/app/pipeline/run.py`, `backend/tests/test_multipage.py`

- [ ] Failing tests: the reported case; one invoice over two pages; blank page; part failure; all unsupported; all failed;
      retry and last attempt; timeout after the first document; only the scanned document goes to Sonnet.
- [ ] Split `_work` into sorting, `_read_document(...)` per group, and one final write.

### Task 4: API and export

**Files:** `backend/app/api/main.py`, `backend/app/cli.py`, `evals/run.py`, `backend/tests/test_api.py`, `backend/tests/test_cli.py`

- [ ] Failing tests: `extractions` in order with type and pages; a correction touches only its own receipt; export writes one
      line per corrected document of a file.
- [ ] Implement.

### Task 5: UI and docs

**Files:** `ui/app.py`, `ui/views.py`, `ui/style.py`, `ui/guide.py`, `ui/tests/`, `README.md`

- [ ] Failing tests: page list wording, one section per document, review grouping, one-page result unchanged.
- [ ] Implement; check 1280 px and 375 px in a browser with synthetic pages.

### Task 6: Verify

- [ ] `pytest`, `pytest ui/tests -q`, eval replay and gate, `alembic downgrade 0003` and up again.
