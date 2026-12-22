EXTERNAL V84 - VERIFIED SUCCESS DISMISS / STICKY CAPTCHA / SHADOW FORM OBSERVATION
=================================================================================

BASE
----
This is a delta-only package. Apply it on top of V83.

ROOT FIXES
----------
1. Verified successful application -> LinkedIn card dismissal
   - Runs only after the external ATS success detector returns LOCAL_SUBMITTED.
   - Resolves the exact LinkedIn card by job id.
   - Clicks only a card-scoped Dismiss/Not interested/close control.
   - Verifies that the card disappeared, changed to the hidden state, or exposes Undo.
   - A click without post-click DOM proof is not recorded as success.

2. CAPTCHA/security ownership
   - Detects drag-element challenges and challenge text inside child frames.
   - A late Page-Supervisor security_manual result can no longer degrade to
     action_not_found/navigation recovery.
   - A live challenge discovered at any ManualCheckpoint is promoted before
     retries can rescan, refresh, close, or advance the ATS page.
   - The same browser tab waits until the challenge is visibly cleared or the
     user explicitly types :skip. The program does not solve CAPTCHA.

3. Shadow DOM form analysis and execution
   - Playwright shadow-piercing locators expose previously invisible controls
     to the normal ordered field queue and compact AI form manifest.
   - Canonical name/email/phone values can repair blank or wrong widget defaults.
   - Resume inputs and lazy "Select the attachment" controls are supported.
   - Explicit required Terms/Privacy consent can be checked deterministically.
   - Every field still follows one-field execution and live DOM verification.

UNCHANGED SAFETY/ARCHITECTURE
-----------------------------
- Easy Apply remains isolated and untouched.
- Unknown is not treated as External; positive external CTA evidence remains required.
- Submit remains gated by live DOM validation and independently verified success.
- AI strength remains enabled; this patch improves its visible form manifest.
- Shortlist remains disabled.
- No API keys, config, profile, CV, database, or debug files are included.

FILES IN THIS DELTA
-------------------
- app/external/linkedin_scanner.py
- app/external/local_fallback.py
- app/external/local_engine/ats/generic.py
- app/external/local_engine/dom_utils.py
- app/external/local_engine/form_engine.py
- tests/test_v84_success_dismiss_captcha_shadow.py
- README_V84.txt

VALIDATION
----------
- Python parse/compile: passed for all changed production and test files.
- Focused V75-V84 regression chain: 85 passed, 0 failed, 0 errors.
- Full offline suite: 877 passed.
- Remaining baseline results: 5 old expectation failures and 8 old Playwright-less
  import errors, identical in category to V83 and unrelated to V84.
