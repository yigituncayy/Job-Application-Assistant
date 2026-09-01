EXTERNAL V69 — FORM CONTINUITY / EMPLOYMENT TRUTH / AUTOCOMPLETE / RUNNER CRASH FIX

Base: V68. This is a DELTA update only.

Production changes:
- app/external/local_fallback.py
  * current employment is derived from work_experience.is_current
  * former NORTHWIND data remains historical evidence but is never exposed as current employer/title
  * adds city + bounded history locations for no-token semantic decisions
- app/external/local_engine/ai/form_agent_v2.py
  * COMMUTABLE_DISTANCE deterministic policy (e.g. Istanbul -> Dublin = No)
  * REGIONAL_RESIDENTIAL_EXPERIENCE deterministic policy from documented locations
  * CURRENT_JOB_TITLE separated from honorific/title
  * CURRENT_COMPANY/CURRENT_JOB_TITLE use current-employment truth; if explicitly no current role, truthful neutral text is used
- app/external/local_engine/form_engine.py
  * stale current-company/current-title browser/autofill values are cleared before ordered processing
  * current title can no longer become Mr/Doctor via honorific routing
  * city/location text autocomplete commits a real visible suggestion before verification
  * optional opaque state/city surrogate controls no longer block the ordered cursor
  * bounded progressive same-page scrolling reveals lazy/lower fields while preserving strict top-to-bottom order
  * custom resume-button probe bounded further
- app/external/local_engine/ats/generic.py
  * skips expensive proactive resume-button crawler when a real native resume field is already extracted
- app/external/runner.py
  * fixes ExternalRunner._merge_stats bound-method TypeError

Validation performed on the delta worktree:
- py_compile PASS for all five modified production modules
- 49 targeted V66/V67/V68/V69 regression tests PASS
