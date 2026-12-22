EXTERNAL V64 — ACTIVE PAGE AGENT + STICKY MANUAL ASSIST

Delta over V63. Only V64-changed files are included in the ZIP.

Key changes:
1) AI recovery is now a bounded active-page loop (default 3 fresh rounds).
   Validation/custom-widget failures are observed with the full live form;
   existing vision fallback remains available after text ambiguity.
2) hard_required_fields_remaining / validation_error / ai_preflight_blocked are
   direct AI-recovery triggers.
3) Submit rejection no longer causes repeated blind Submit clicks. Visible
   validation errors are re-read immediately and handed to recovery.
4) Hard DOM validation now recognizes Ashby-style
   "Missing entry for required field" messages.
5) Dutch mandatory privacy consent phrases such as "Ik ga akkoord met het
   privacy beleid" are recognized and verified.
6) Manual checkpoints are sticky: timeout NEVER skips the job. The same tab is
   re-analysed automatically. Only explicit :skip / Ctrl+C advances the batch.

Expected logs:
  [ACTIVE-AI] round 1/3 ...
  [ACTIVE-AI] outcome=...
  [MANUAL-ASSIST] timeout => SKIP DEĞİL ...

Targeted + previous delta tests: 53 passed, 4 subtests passed.
