# Audit fixes plan

**Spec:** docs/superpowers/specs/2026-12-23-audit-fixes-design.md. Each task is test-first; run the full suites and the replay gate before merging.

- [x] 1. `app/pipeline/isolated.py`: `page_count`, `extract_pages`, `render_page_png` with the signatures of `text.py`, in a child process.
      Tests: same results as in-process, nested-XObject PDF times out as `UnreadableDocument`, no secrets in the child.
- [x] 2. Celery soft/hard time limit; `maintenance` queue and compose service.
- [x] 3. `MAX_TEXT_CHARS`, usage on refusal / missing tool call, long-prompt price tier, `MAX_UPLOADS_PER_DAY`.
- [ ] 4. `GET /review?document_id=...`, `X-Visitor` in the dedupe hash, UI keeps its own ids and loads one document at a time.
- [ ] 5. Photos: rotate, downscale, JPEG. Output limit and timeouts. Stamped scans and outlined text go to vision.
- [ ] 6. Tool schema in the recording key (existing recordings re-keyed, not re-recorded); `deploy.sh` builds only on request; reviewer input checks.

**Review focus:** documents uploaded before the deploy, slow but valid PDFs, long narrow receipts, a visitor with several open documents.
