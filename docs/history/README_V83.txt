EXTERNAL APPLY V83 - COMPLETE GENERIC ADAPTER CONTRACT RESTORE
==============================================================

BASE
----
Delta-only repair. Apply over V82.

ROOT CAUSE
----------
GenericAdapter called eight helper methods that were absent from both the class
and its ATSAdapter base. V81 made the first missing call unconditional, exposing
the broken contract immediately. V82 restored only check_cancelled(), so the
next missing methods surfaced one after another.

FIX
---
- Restored the complete eight-method GenericAdapter runtime contract:
  supervisor_state, _starter_is_inside_active_form,
  click_application_starter_fast, _fast_visible_application_field_count,
  find_application_starter, find_revealed_application_choice,
  ai_preflight_state and ai_click_state.
- AI hooks remain optional. Disabled, invalid or failed providers fall back to
  deterministic live form behavior instead of raising AttributeError.
- Landing Apply discovery refuses final controls inside a populated application
  form and excludes legal/login/LinkedIn controls.
- Second-stage Apply menus cannot reselect the already-clicked starter.
- V81 Submit/CAPTCHA hold and V82 cancellation behavior remain intact.
- A static MRO contract test now fails if GenericAdapter ever calls another
  undefined self method.

FILES
-----
app/external/local_engine/ats/base.py
tests/test_v83_generic_adapter_contract.py

VALIDATION
----------
- Changed modules compile successfully.
- Focused V75/V79/V80/V81/V82/V83 suite: 47 passed.
- Full offline suite: 868 passed.
- The remaining 5 failures and 8 import errors are unchanged V82 baseline
  test/environment incompatibilities.

SECURITY
--------
No API keys, account IDs, profile data, CV files, databases, debug captures or
runtime configuration files are included.
