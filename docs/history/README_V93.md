# External V93 — Authoritative Field Verification & DB Recovery

This is a delta package. Apply it on top of V92 while the application is closed.

## What changed

- Every field now follows one ordered contract: observe, classify, act once,
  verify the exact live control, then re-observe the page.
- A typed value, wrapper text, cached receipt, or click attempt is no longer
  accepted as proof that a structured control committed its value.
- Single-choice controls require exactly one committed selection. Duplicate
  chips/tags are cleared before a new choice is made.
- Phone/contact fields are rechecked against their own live control so an
  already-correct phone is not filled repeatedly or reused for another field.
- Custom dropdown clicks execute once and keep a short-lived receipt only when
  the same control still displays the same selected option.
- Submit success must be confirmed by the existing independent ATS success-page
  detector before the application is recorded or learning is promoted.
- Field answers are staged during filling. Only `SUBMISSION` or
  `MANUAL_CONFIRMED` evidence can make an answer reusable.
- Local answer-memory schema is upgraded to v4. Opaque legacy verified answers
  are preserved for audit but quarantined from automatic reuse.
- Single-observation AI repair rules are preserved but demoted to `PENDING`.
- CEFR values such as B1 now map to bounded localized proficiency options such
  as `Grundkenntnisse` without an AI request.

## Database behavior

No database is included in this ZIP. Existing databases are migrated in place
on first startup. Keep the application closed while copying the delta; retaining
a backup of the `data` directory is recommended before the first V93 run.

## Validation

- 153 Python source/test files compile successfully.
- 114 focused regression checks passed across V39, V62, V66, V75 and V89–V93.
- Supplied database copies passed SQLite integrity checks after migration.
- Supplied data result after migration: 114 legacy answers quarantined, one
  rejected answer retained, 14 one-observation repair rules demoted to pending.
- API keys, user databases, WAL/SHM files and application history are excluded.
