EXTERNAL V95 - ORACLE / SIEMENS VERIFIED LONG-FORM ENGINE

Base version: V94
Package type: delta (only V95 changes)

Main changes
------------
- Oracle Recruiting Cloud / Candidate Experience has its own adapter identity.
- Oracle's long form is processed section-by-section without treating section
  instructions as required-field validation errors.
- Country/phone widget rerenders invalidate stale locators and trigger a live
  DOM rescan instead of poisoning answer memory.
- Resume and cover-letter upload slots remain semantically isolated.
- Existing work and education cards are detected before opening another row.
- Repeated work/education controls bind to the corresponding profile row by
  section ownership and live DOM order.
- "Is current position/study?" is answered from each row's is_current fact.
- Oracle compliance questions about government/political/relationship facts
  are never guessed; unknown facts stop at a manual checkpoint.
- Notification language and candidate visibility are resolved from profile
  policy without an AI request.
- Siemens now delegates Profile, Global Questions and Job-specific Questions
  to the shared required-field, coverage and submission-proof state machine.
- Continue buttons with trailing arrows are recognized.
- A sticky Apply/Apply Now starter cannot shadow the real final Submit button.

Installation
------------
Extract this ZIP over V94 and preserve the included relative paths.

Verification
------------
- All Python sources compile.
- V95 targeted tests: 8/8 passed.
- V90-V94 targeted compatibility tests: 36/36 passed.
- V80's historical local-backup source-name assertion remains unchanged from
  V94 and is unrelated to V95.
