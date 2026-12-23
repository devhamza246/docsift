# Audit fixes: isolation, spend accounting, per-visitor documents

**Why.** The 2026-12-23 audit found that one small PDF could occupy the only worker, that some paid model calls were not
counted, and that strangers could open and edit each other's documents. Hamza asked for the findings to be fixed.

**Constraints.** No database migration, no new dependency, no paid eval run, no change to when data is deleted.
The replay gate must stay green on the existing recordings.

**Parsing is isolated.** Every PyMuPDF call on an upload (API page count, worker text and rendering, UI preview) runs in
a child process with a time limit, a memory limit and no secrets in its environment. The document task also has a Celery time
limit. Sweep, purge and reset run in their own `maintenance` container, so a busy worker cannot stop them.

**Spend.** Document text is capped before any model call. Billed replies that end in an error record their real usage.
The long-prompt price tier is priced. One address gets a daily number of new documents.

**Per-visitor documents.** Approaches considered:

1. An owner column on `documents`: explicit, but needs a migration.
2. **Chosen:** random UUIDs as capabilities. The UI session keeps the ids it uploaded plus a random visitor token. The API lists
   review items only for ids it is given, and mixes the token into the duplicate-detection hash, so identical files from two
   visitors are two documents.
3. Login: out of scope for a public demo.

Trade-off: a page refresh starts a new session, so its documents can no longer be opened (results were already lost on refresh).
They are deleted on the existing schedule.
