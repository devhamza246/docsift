# Keep every detail: plan

Spec: `docs/superpowers/specs/2026-12-30-keep-every-detail-design.md`. Each task: failing test, code, test passes.

- [ ] Schema: `discount`, `fees`, kind `amount_sum`, `other_details` in every tool schema, prompt rule
      (`schemas/types.py`, `schemas/registry.py`, `pipeline/prompts.py`; `test_schemas.py`)
- [ ] Checks: `amount_sum` evidence, total and line checks (`confidence.py`, `validators.py`, `api/review.py`, `evals/metrics.py`)
- [ ] `parse_details(raw, pages, source_text) -> list[dict]` (`pipeline/details.py`; `test_details.py`), stored by `run.py`
- [ ] Export with, archive without (`cli.py`; `test_cli.py`)
- [ ] Page: `views.details_html(fields) -> str`, shown by `app.py`
- [ ] Evals: two documents with adjustments and details, details recall, `--resume`
- [ ] Paid run once, new baseline, README
