> Note: this is the first live run (run 1), made before the agreement schema/prompt changes, the Haiku-to-Sonnet escalation on invalid output and the scorer's leading-article rule. Its recordings were not retained, so it cannot be replayed. The latest run is in [eval-report.md](eval-report.md).

# Docsift eval report: live-run1.json

mode: **live**; documents: 40; models: haiku `claude-haiku-5-5`, sonnet `claude-sonnet-5-5`; review threshold: 0.8; run at: 2026-11-18T18:09:19+00:00; manifest sha256: `7b040e93f52c`

> **FAILED DOCUMENTS**: 1 of 40 documents failed or were unsupported; figures below include them as wrong.

## Headline: scalar-field accuracy

Synthetic and real results are reported separately and are not blended into one number. Every schema field except line items counts; failed and unsupported documents score every field wrong.

|  | Synthetic | Real |
|---|---|---|
| Documents | 40 | n/a |
| Scalar fields | 321 | n/a |
| **Accuracy** | 88.5% (284/321) | n/a |
| Line-item F1 (mean over documents with line-item truth) | 100.0% | n/a |

## Accuracy by document type

| Type | Synthetic | Real |
|---|---|---|
| agreement | 64.4% (67/104), 13 docs | n/a |
| invoice | 100.0% (126/126), 14 docs | n/a |
| receipt | 100.0% (91/91), 13 docs | n/a |

## Accuracy by field

| Field | Synthetic | Real |
|---|---|---|
| agreement.auto_renew | 92.3% (12/13) | n/a |
| agreement.effective_date | 84.6% (11/13) | n/a |
| agreement.governing_law | 15.4% (2/13) | n/a |
| agreement.parties | 92.3% (12/13) | n/a |
| agreement.payment_terms | 92.3% (12/13) | n/a |
| agreement.term | 15.4% (2/13) | n/a |
| agreement.termination_notice | 30.8% (4/13) | n/a |
| agreement.total_fees | 92.3% (12/13) | n/a |
| invoice.currency | 100.0% (14/14) | n/a |
| invoice.customer | 100.0% (14/14) | n/a |
| invoice.due_date | 100.0% (14/14) | n/a |
| invoice.invoice_number | 100.0% (14/14) | n/a |
| invoice.issue_date | 100.0% (14/14) | n/a |
| invoice.subtotal | 100.0% (14/14) | n/a |
| invoice.tax | 100.0% (14/14) | n/a |
| invoice.total | 100.0% (14/14) | n/a |
| invoice.vendor | 100.0% (14/14) | n/a |
| receipt.currency | 100.0% (13/13) | n/a |
| receipt.date | 100.0% (13/13) | n/a |
| receipt.merchant | 100.0% (13/13) | n/a |
| receipt.payment_method | 100.0% (13/13) | n/a |
| receipt.subtotal | 100.0% (13/13) | n/a |
| receipt.tax | 100.0% (13/13) | n/a |
| receipt.total | 100.0% (13/13) | n/a |

## Auto-accepted precision and coverage

Accepted = saved by the product without review (review flag off, value non-null). Precision = correct accepted / accepted. Coverage = accepted / fields where truth or prediction is non-null (null/null fields are correct for accuracy but excluded here).

|  | Synthetic | Real |
|---|---|---|
| **Auto-accepted precision** | 90.4% (254/281) | n/a |
| **Coverage** | 89.8% (281/313) | n/a |

## Review-adjusted accuracy (NOT raw accuracy)

Counts every field sent to human review as correct, because a reviewer fixes it. This is the accuracy of the product plus a diligent human, not of the model output; it is never lower than the headline number.

|  | Synthetic | Real |
|---|---|---|
| Review-adjusted accuracy | 89.1% (286/321) | n/a |

## Classification, escalation and status

| Metric | Synthetic | Real |
|---|---|---|
| Classification accuracy | 97.5% (39/40) | n/a |
| Escalation rate (documents with an extraction) | 12.8% (5/39) | n/a |
| Escalation rate (text path only; scans go straight to Sonnet) | 17.2% (5/29) | n/a |
| Status: failed | 1 | n/a |
| Status: needs_review | 11 | n/a |
| Status: saved | 28 | n/a |

## Cost and latency by path

Cost is computed from recorded token counts at the pricing table in the repo (replay mode spends nothing). Percentiles are nearest-rank. Latency is the sum of LLM call latencies per document. Failed and unsupported documents are excluded from these figures (their count is shown) so they cannot pull cost down.

| Source | Path | Docs (failed/unsupported excluded) | Cost mean | Cost p50 | Cost p95 | Latency p50 | Latency p95 |
|---|---|---|---|---|---|---|---|
| Synthetic | text | 29 (1 excluded) | $0.0044 | $0.0013 | $0.0227 | 6503 ms | 14918 ms |
| Synthetic | vision | 10 (0 excluded) | $0.0186 | $0.0172 | $0.0274 | 6940 ms | 10367 ms |
| Synthetic | all | 39 (1 excluded) | $0.0081 | $0.0014 | $0.0252 | 6662 ms | 14918 ms |
| Real | text | 0 | n/a | n/a | n/a | n/a | n/a |
| Real | vision | 0 | n/a | n/a | n/a | n/a | n/a |
| Real | all | 0 | n/a | n/a | n/a | n/a | n/a |

## Worst documents (top 10 by incorrect fields)

- **agr-009** (agreement, failed, 8/8 wrong)
  - `parties`: expected `["Copperfen Engineering AG", "Mistral Ridge Hotels"]`, got `null`
  - `effective_date`: expected `2025-07-21`, got `null`
  - `term`: expected `5 years`, got `null`
  - `auto_renew`: expected `true`, got `null`
  - `payment_terms`: expected `Net 60`, got `null`
  - `termination_notice`: expected `null`, got `null`
  - `governing_law`: expected `the Canton of Zurich, Switzerland`, got `null`
  - `total_fees`: expected `135264.48`, got `null`
- **agr-004** (agreement, needs_review, 3/8 wrong)
  - `effective_date`: expected `2025-01-04`, got `2025-04-01`
  - `term`: expected `2 years`, got `2 years from the Effective Date`
  - `governing_law`: expected `the Federal Republic of Germany`, got `Federal Republic of Germany`
- **agr-005** (agreement, saved, 3/8 wrong)
  - `term`: expected `24 months`, got `24 months from the Effective Date`
  - `termination_notice`: expected `90 days`, got `not less than 90 days prior written notice`
  - `governing_law`: expected `the Canton of Zurich, Switzerland`, got `Canton of Zurich, Switzerland`
- **agr-006** (agreement, saved, 3/8 wrong)
  - `term`: expected `2 years`, got `2 years from the Effective Date`
  - `termination_notice`: expected `14 days`, got `not less than 14 days prior written notice`
  - `governing_law`: expected `the State of Delaware`, got `State of Delaware`
- **agr-008** (agreement, saved, 3/8 wrong)
  - `term`: expected `18 months`, got `18 months from the start date`
  - `termination_notice`: expected `90 days`, got `90 days prior written notice`
  - `governing_law`: expected `the State of Delaware`, got `State of Delaware`
- **agr-011** (agreement, saved, 3/8 wrong)
  - `term`: expected `36 months`, got `36 months from the Effective Date`
  - `termination_notice`: expected `90 days`, got `not less than 90 days prior written notice`
  - `governing_law`: expected `the Canton of Zurich, Switzerland`, got `Canton of Zurich, Switzerland`
- **agr-013** (agreement, needs_review, 3/8 wrong)
  - `term`: expected `36 months`, got `36 months from the start date`
  - `termination_notice`: expected `60 days`, got `60 days prior written notice`
  - `governing_law`: expected `the Republic of Ireland`, got `Republic of Ireland`
- **agr-001** (agreement, saved, 2/8 wrong)
  - `termination_notice`: expected `60 days`, got `Not less than 60 days prior written notice by either party`
  - `governing_law`: expected `the State of New York`, got `State of New York`
- **agr-002** (agreement, saved, 2/8 wrong)
  - `term`: expected `36 months`, got `36 months from the Effective Date`
  - `termination_notice`: expected `30 days`, got `not less than 30 days prior written notice`
- **agr-003** (agreement, saved, 2/8 wrong)
  - `termination_notice`: expected `30 days`, got `30 days prior written notice`
  - `governing_law`: expected `the Republic of Ireland`, got `Republic of Ireland`

