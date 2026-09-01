EXTERNAL APPLY V82 - ADAPTER CANCELLATION CONTRACT HOTFIX
========================================================

BASE
----
Delta-only hotfix. Apply over V81.

ROOT CAUSE
----------
GenericAdapter already contained several cancellation polling calls and V81
moved one of them to the start of every form step. LocalFallbackProcessor set
adapter.cancel_check, but the shared ATSAdapter class had no check_cancelled()
method to invoke that callback. Generic sites therefore failed immediately with
AttributeError before form processing.

FIX
---
- ATSAdapter now owns the optional cancellation callback contract.
- With no callback installed, check_cancelled() is a safe no-op.
- With a callback installed, it is called exactly once per poll.
- Cancellation/HotSkip exceptions propagate immediately and are not swallowed.
- The V81 Submit and CAPTCHA security-hold behavior remains unchanged.

FILES
-----
app/external/local_engine/ats/base.py
tests/test_v82_adapter_cancel_contract.py

VALIDATION
----------
- Changed Python modules compile successfully.
- Focused V75/V79/V80/V81/V82 suite: 38 passed.
- Full offline suite: 859 passed.
- The remaining 5 failures and 8 import errors are unchanged V81 baseline
  test/environment incompatibilities.

SECURITY
--------
No API keys, account IDs, profile data, CV files, databases, debug captures or
runtime configuration files are included.
