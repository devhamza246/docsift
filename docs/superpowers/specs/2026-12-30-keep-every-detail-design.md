# Keep every detail on a document

**Why.** Hamza, 2026-12-29: "I want it dynamic. Because otherwise the users can lose data." Docsift has a fixed list of
fields. What a document prints outside that list (a discount, a fee, a patient number, a card number) was dropped without a word.

**Goal.** Whatever is printed on an invoice, receipt or agreement appears in the result.

**Not goals.** Reading other document types. Checking the extra details. More work in the review queue.

## Approaches

1. **Fixed fields plus an open list, in the same model call (chosen).** The fixed fields keep their checks and their columns.
   Two are added, `discount` and `fees`, because the total cannot be checked without them. Everything else goes in `other_details`.
   Costs some more output tokens per document and new eval recordings.
2. A second model call for the rest. The recordings stay valid, but the page is paid for twice and the two answers can overlap.
3. Only an open list. Truly dynamic, but no field has a known name any more: no checks, no stable columns, no review.

## Design

- **`discount`, `fees`** (invoice, receipt): totals of what was taken off or added, not tax. A new kind `amount_sum`: the value may
  also be the sum of the amounts in its quote ("Discount 7999.00, Less 1.00" gives 8000).
- **Total check:** subtotal + tax + fees - discount = total. The printed subtotal may already include either, so each may also be
  left out. With no tax printed the check runs when there is a discount or a fee. Lines may add up to the subtotal before the discount.
  The special rule for Pakistan's Re 1 fee goes away: the fee is now read.
- **`other_details`** (all types): a list of `{label, value, page}`, value as printed. No confidence and no quote: the value is the
  quote, and each entry costs about 25 output tokens. At most 40 are asked for, so a long item table still fits in the 12,000 token reply.
  A bad entry is dropped and never fails the document.
- On a text PDF an entry whose numbers are not in the text gets `found: false` and the page says "check this". Scans have no text to compare.
- **Never in the review queue**, and it does not decide the document's status.
- **Storage:** inside `extractions.fields`, so no migration, and it is deleted together with the document (finished documents after 30 minutes, those waiting for review with the demo reset). `export-corrections` includes it.
  The optional archive that outlives the deletion leaves it out, because it can hold personal data. Nothing is logged.
- **Page:** an "Other details" table under the fields of each document.

## Limits

- Long legal text is shortened to its key facts. Extra columns of an item table are listed only for tables of 10 rows or fewer.
- Skipped pages (not a bill or an agreement) are still not read.

## Evals

The prompt and the tool schema change, so every extraction must be recorded again: one paid run, approved for about $0.35.
`evals.run --mode live --resume` reuses recordings that still match and pays only for the missing ones, so a stopped run is not
paid for twice. Two synthetic documents with discounts, fees and extra details join the set.

## Added after the review

- **Nothing is lost silently.** The model also answers `details_left_out`. The list is stored with `complete`, which is false when the
  model says something was left out or shortened (or does not say), when the list has reached 40 entries, when an entry was cut or
  dropped, when the reply hit its length limit, or when a text page has a
  picture on it (at least 5% of the page), whose words the model never gets. The page then says "There may be more details on the page than Docsift shows here."
- The live eval showed that the smaller model never says it left something out: 0 of 11 contracts as text, against 3 of 3 scans
  read by the larger one. So the code does not rely on its word: the list of a contract is always marked incomplete (its clauses are
  shortened on purpose), and so is any text document that prints a number of 3 or more digits that is nowhere in the reply.
  None of the 32 text documents of the evaluation set has such a number missing, so this gives no false alarms there.
- A reply cut inside the list keeps the fields above it, because the list comes last. A reply cut earlier still fails.
- Several discounts or fees are quoted as separate lines joined with ` | `, and each line is looked up on its own.
- When the lines add up to the subtotal, a printed discount or fee must be in the total. Tips and rounding up count as fees,
  rounding down as a discount; deposits already paid count as neither.
- The paid run stops at $0.35 in total, the most useful documents first.
