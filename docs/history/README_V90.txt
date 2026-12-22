EXTERNAL V90 - CAPTCHA LIFECYCLE, PHONE RECEIPT, CONSENT AND SUBMIT PROOF
============================================================================

BASE
----
This is a delta-only update. Apply it over V89.

ROOT CAUSES FIXED
-----------------
- CAPTCHA iframe visibility was treated as challenge state. reCAPTCHA keeps
  the iframe mounted after the green check, so the manual hold never cleared.
- An inline CAPTCHA at the bottom of a still-empty application stopped normal
  fields before the form was ready for final submission.
- A valid CSOD-style Turkish domestic phone value (05xx...) was rejected unless
  a separate +90 selector existed, causing repeated format rewrites.
- Preselected Yes/No values were treated as authoritative answers, so an ATS
  default No bypassed the deterministic privacy/talent-pool policy.
- Same-URL thank-you pages using review/status language were not strong enough
  for the external submission verifier.

BEHAVIOUR
---------
- A live CAPTCHA solution token clears the hold even while the vendor iframe
  remains visible. An unsolved challenge stays human-only and fail-closed.
- Inline CAPTCHA is deferred only while other required application fields are
  unfinished. It becomes a hard checkpoint before/after final Submit.
- 05xx Turkish domestic phone values are accepted only when their subscriber
  digits match the canonical +90 profile value and browser validity is clean.
  Wrong explicit international prefixes remain rejected.
- Mandatory application/privacy consent = Yes.
- Talent-pool/future-opportunity retention = Yes.
- Marketing/newsletter/promotional communication = No.
- Deterministic consent policy corrects conflicting preselected ATS defaults
  before DB memory or an AI provider can own the answer.
- Thank-you + application-review/status/destination evidence now confirms a
  real submitted state even when the URL does not change and no reference id is
  shown. Pre-submit instructional copy remains insufficient.

SECURITY
--------
V90 does not solve or bypass CAPTCHA. It only distinguishes unfinished,
successfully human-completed and still-active widget states. No API keys,
configuration, databases, profile, CV or debug files are included.
