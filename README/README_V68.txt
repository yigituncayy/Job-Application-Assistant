V68 — NAVIGATION / VALIDATION / FORM-QUALIFICATION ROOT FIX

Base: V67
Install: extract this ZIP over the existing project root. This is a DELTA package only.

Root fixes:
1) Privacy/Terms links are NEVER treated as consent controls.
   - Consent clicks require a stateful checkbox/toggle that can be verified.
   - Bare Privacy Policy / Terms links are not implicit mandatory consent.
   - Child legal/privacy tabs opened by the current application page are closed.
   - If the controlled page itself lands on a standalone legal/privacy URL, NAV-GUARD returns to the last safe job/application URL.

2) Apply/navigation is fail-closed.
   - Generic fast Apply candidates exclude nav/header/footer/menu/legal/privacy/job-alert links.
   - AI supervisor target binding uses the same safe click boundary.
   - Clicking Apply no longer makes any random 1-3 controls a valid application form.
   - Form processing requires positive application evidence (identity/resume/etc.).
   - Prevents Hitachi-style job pages / mega-menu controls from being misread as Province/State application fields.

3) Post-submit validation is interrupt-driven.
   - Explicit required errors are scanned across the top page + child frames.
   - After final Submit, visible server validation interrupts confirmation waiting immediately.
   - Error-summary anchors are only used to scroll/focus the actual target; links are not clicked.
   - Ordered deterministic fill is rerun after the target is exposed.
   - Remaining blocker is handed to Active AI / sticky manual instead of blind re-submit.

4) Profile facts cannot be substituted by AI.
   - Structured PROFILE_* fields observe real options before write.
   - If a profile value is unavailable in the visible options, fail closed/manual rather than selecting an invented alternative such as Global.
   - AI validation repair is disabled for authoritative profile facts.
   - Runtime directly returns profile_guard/manual when deterministic profile grounding cannot map the live control.

Expected logs:
[NAV-GUARD] ...
[STARTER-VERIFY] click did not reveal a qualified application form ...
[VALIDATION-INTERRUPT] server rejected submit: ...
[VALIDATION-INTERRUPT] focused/scrolled targets=...
[PROFILE-FIRST] ...

Verification performed in sandbox:
- py_compile PASS for generic.py, form_engine.py, runtime.py, form_agent_v2.py
- targeted regression suite: 110 passed, 92 subtests passed
- includes V54/root causes/V64/V65/V66/V67/V68 regression coverage

Note: older test_learning_batch.py assertions expect the pre-V63 whole-form AI batch engine and are obsolete by design; V63+ intentionally disables stale batch answers in favor of strict sequential execution.
