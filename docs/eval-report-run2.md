# Docsift eval report: live.json

mode: **live**; documents: 40; models: haiku `claude-haiku-5-5`, sonnet `claude-sonnet-5-5`; review threshold: 0.8; run at: 2026-11-18T18:23:05+00:00; manifest sha256: `7b040e93f52c`

## Headline: scalar-field accuracy

Synthetic and real results are reported separately and are not blended into one number. Every schema field except line items counts; failed and unsupported documents score every field wrong.

|  | Synthetic | Real |
|---|---|---|
| Documents | 40 | n/a |
| Scalar fields | 321 | n/a |
| **Accuracy** | 99.7% (320/321) | n/a |
| Line-item F1 (mean over documents with line-item truth) | 100.0% | n/a |

## Accuracy by document type

| Type | Synthetic | Real |
|---|---|---|
| agreement | 99.0% (103/104), 13 docs | n/a |
| invoice | 100.0% (126/126), 14 docs | n/a |
| receipt | 100.0% (91/91), 13 docs | n/a |

## Accuracy by field

| Field | Synthetic | Real |
|---|---|---|
| agreement.auto_renew | 100.0% (13/13) | n/a |
| agreement.effective_date | 100.0% (13/13) | n/a |
| agreement.governing_law | 100.0% (13/13) | n/a |
| agreement.parties | 100.0% (13/13) | n/a |
| agreement.payment_terms | 92.3% (12/13) | n/a |
| agreement.term | 100.0% (13/13) | n/a |
| agreement.termination_notice | 100.0% (13/13) | n/a |
| agreement.total_fees | 100.0% (13/13) | n/a |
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
| **Auto-accepted precision** | 100.0% (281/281) | n/a |
| **Coverage** | 89.8% (281/313) | n/a |

## Review-adjusted accuracy (NOT raw accuracy)

Counts every field sent to human review as correct, because a reviewer fixes it. This is the accuracy of the product plus a diligent human, not of the model output; it is never lower than the headline number.

|  | Synthetic | Real |
|---|---|---|
| Review-adjusted accuracy | 100.0% (321/321) | n/a |

## Classification, escalation and status

| Metric | Synthetic | Real |
|---|---|---|
| Classification accuracy | 100.0% (40/40) | n/a |
| Escalation rate (documents with an extraction) | 12.5% (5/40) | n/a |
| Escalation rate (text path only; scans go straight to Sonnet) | 16.7% (5/30) | n/a |
| Status: needs_review | 12 | n/a |
| Status: saved | 28 | n/a |

## Cost and latency by path

Cost is computed from recorded token counts at the pricing table in the repo (replay mode spends nothing). Percentiles are nearest-rank. Latency is the sum of LLM call latencies per document. Failed and unsupported documents are excluded from these figures (their count is shown) so they cannot pull cost down.

| Source | Path | Docs (failed/unsupported excluded) | Cost mean | Cost p50 | Cost p95 | Latency p50 | Latency p95 |
|---|---|---|---|---|---|---|---|
| Synthetic | text | 30 (0 excluded) | $0.0047 | $0.0012 | $0.0255 | 6081 ms | 16059 ms |
| Synthetic | vision | 10 (0 excluded) | $0.0187 | $0.0173 | $0.0273 | 6948 ms | 10568 ms |
| Synthetic | all | 40 (0 excluded) | $0.0082 | $0.0014 | $0.0255 | 6336 ms | 14807 ms |
| Real | text | 0 | n/a | n/a | n/a | n/a | n/a |
| Real | vision | 0 | n/a | n/a | n/a | n/a | n/a |
| Real | all | 0 | n/a | n/a | n/a | n/a | n/a |

## Worst documents (top 10 by incorrect fields)

- **agr-001** (agreement, saved, 1/8 wrong)
  - `payment_terms`: expected `due within 15 days of invoice date`, got `Net 15`

