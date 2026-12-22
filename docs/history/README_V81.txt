EXTERNAL APPLY V81 - SUBMIT + SECURITY HOLD
============================================

BASE
----
This is a delta-only update. Apply it over V80.

CHANGES
-------
- Final Submit permission is based on a clean live required-field DOM gate.
  A Groq/Gemini/Cloudflare/local provider outage no longer strands a form that
  has already been filled and verified.
- Common final action labels are recognized consistently, including Submit my
  application, Confirm and submit, Complete, Done and Finalize application.
- Input type=submit controls without visible text are recognized as final
  submission controls when they belong to the active form.
- Apply-style final controls are post-submit verified after substantive form
  fields have been processed.
- CAPTCHA, reCAPTCHA, hCaptcha, Turnstile, Arkose/FunCaptcha, GeeTest,
  FriendlyCaptcha and slider/puzzle challenge signals interrupt the workflow
  immediately, including challenges rendered as overlays after Submit.
- Security checkpoints hold the current live tab. The program does not reload,
  re-run the adapter, advance on a timer or automatically skip the job.
- Complete the challenge in the browser and press ENTER. Type :skip only when
  you deliberately want to skip the current job.
- Passive legal text such as "protected by reCAPTCHA" remains ignored unless
  an active challenge is visible.

FILES
-----
app/external/local_engine/dom_utils.py
app/external/local_engine/ats/base.py
app/external/local_engine/ats/generic.py
app/external/local_engine/manual_security.py
app/external/local_fallback.py
tests/test_v81_submit_security_hold.py

VALIDATION
----------
- Changed Python modules compile successfully.
- V81 targeted regression tests: 9 passed.
- Focused V75/V79/V80/V81 suite: 34 passed.
- Full offline suite: 855 passed.
- The remaining 5 failures and 8 import errors are unchanged V80 baseline
  test/environment incompatibilities (old AI defaults/batch expectations,
  removed HotSkip/Playwright test stubs and the pre-existing V66 expectation).

SECURITY
--------
No API keys, account IDs, profile data, CV files, databases, debug captures or
runtime configuration files are included in this package.
