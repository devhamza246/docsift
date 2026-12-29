# Docsift eval report: live.json

mode: **live**; documents: 43; models: haiku `claude-haiku-5-5`, sonnet `claude-sonnet-5-6`; review threshold: 0.8; run at: 2026-12-29T23:14:55+00:00; manifest sha256: `8f849681af82`

## Headline: scalar-field accuracy

Synthetic and real results are reported separately and are not blended into one number. Every schema field except line items counts; failed and unsupported documents score every field wrong.

|  | Synthetic | Real |
|---|---|---|
| Documents | 43 | n/a |
| Scalar fields | 403 | n/a |
| **Accuracy** | 99.5% (401/403) | n/a |
| Line-item F1 (mean over documents with line-item truth) | 100.0% | n/a |

## Other details

The open list for everything that has no field of its own. Not part of the accuracy above.

|  | Synthetic | Real |
|---|---|---|
| Entries kept | 274 | n/a |
| Entries with a number that is not in the text | 0 | n/a |
| Entries that repeat a field | 0 | n/a |
| Documents that say something is missing | 3 | n/a |
| Labelled details found | 13/13 | n/a |

## Accuracy by document type

| Type | Synthetic | Real |
|---|---|---|
| agreement | 99.1% (111/112), 14 docs | n/a |
| invoice | 100.0% (165/165), 15 docs | n/a |
| receipt | 99.2% (125/126), 14 docs | n/a |

## Accuracy by field

| Field | Synthetic | Real |
|---|---|---|
| agreement.auto_renew | 100.0% (14/14) | n/a |
| agreement.effective_date | 100.0% (14/14) | n/a |
| agreement.governing_law | 100.0% (14/14) | n/a |
| agreement.parties | 100.0% (14/14) | n/a |
| agreement.payment_terms | 92.9% (13/14) | n/a |
| agreement.term | 100.0% (14/14) | n/a |
| agreement.termination_notice | 100.0% (14/14) | n/a |
| agreement.total_fees | 100.0% (14/14) | n/a |
| invoice.currency | 100.0% (15/15) | n/a |
| invoice.customer | 100.0% (15/15) | n/a |
| invoice.discount | 100.0% (15/15) | n/a |
| invoice.due_date | 100.0% (15/15) | n/a |
| invoice.fees | 100.0% (15/15) | n/a |
| invoice.invoice_number | 100.0% (15/15) | n/a |
| invoice.issue_date | 100.0% (15/15) | n/a |
| invoice.subtotal | 100.0% (15/15) | n/a |
| invoice.tax | 100.0% (15/15) | n/a |
| invoice.total | 100.0% (15/15) | n/a |
| invoice.vendor | 100.0% (15/15) | n/a |
| receipt.currency | 100.0% (14/14) | n/a |
| receipt.date | 92.9% (13/14) | n/a |
| receipt.discount | 100.0% (14/14) | n/a |
| receipt.fees | 100.0% (14/14) | n/a |
| receipt.merchant | 100.0% (14/14) | n/a |
| receipt.payment_method | 100.0% (14/14) | n/a |
| receipt.subtotal | 100.0% (14/14) | n/a |
| receipt.tax | 100.0% (14/14) | n/a |
| receipt.total | 100.0% (14/14) | n/a |

## Auto-accepted precision and coverage

Accepted = saved by the product without review (review flag off, value non-null). Precision = correct accepted / accepted. Coverage = accepted / fields where truth or prediction is non-null (null/null fields are correct for accuracy but excluded here).

|  | Synthetic | Real |
|---|---|---|
| **Auto-accepted precision** | 100.0% (330/330) | n/a |
| **Coverage** | 96.8% (330/341) | n/a |

## Review-adjusted accuracy (NOT raw accuracy)

Counts every field sent to human review as correct, because a reviewer fixes it. This is the accuracy of the product plus a diligent human, not of the model output; it is never lower than the headline number.

|  | Synthetic | Real |
|---|---|---|
| Review-adjusted accuracy | 100.0% (403/403) | n/a |

## Classification, escalation and status

| Metric | Synthetic | Real |
|---|---|---|
| Classification accuracy | 100.0% (43/43) | n/a |
| Escalation rate (documents with an extraction) | 2.3% (1/43) | n/a |
| Escalation rate (text path only; scans go straight to Sonnet) | 3.1% (1/32) | n/a |
| Status: needs_review | 6 | n/a |
| Status: saved | 37 | n/a |

## Cost and latency by path

Cost is computed from recorded token counts at the pricing table in the repo (replay mode spends nothing). Percentiles are nearest-rank. Latency is the sum of LLM call latencies per document. Failed and unsupported documents are excluded from these figures (their count is shown) so they cannot pull cost down.

| Source | Path | Docs (failed/unsupported excluded) | Cost mean | Cost p50 | Cost p95 | Latency p50 | Latency p95 |
|---|---|---|---|---|---|---|---|
| Synthetic | text | 32 (0 excluded) | $0.0023 | $0.0014 | $0.0019 | 6336 ms | 9033 ms |
| Synthetic | vision | 11 (0 excluded) | $0.0235 | $0.0213 | $0.0322 | 9781 ms | 12871 ms |
| Synthetic | all | 43 (0 excluded) | $0.0077 | $0.0015 | $0.0305 | 7323 ms | 12436 ms |
| Real | text | 0 | n/a | n/a | n/a | n/a | n/a |
| Real | vision | 0 | n/a | n/a | n/a | n/a | n/a |
| Real | all | 0 | n/a | n/a | n/a | n/a | n/a |

## Worst documents (top 10 by incorrect fields)

- **agr-001** (agreement, saved, 1/8 wrong)
  - `payment_terms`: expected `due within 15 days of invoice date`, got `Net 15`
- **rcpt-012** (receipt, needs_review, 1/9 wrong)
  - `date`: expected `2026-03-11`, got `2026-11-03`

