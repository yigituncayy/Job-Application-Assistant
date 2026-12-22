V62 SYSTEMIC STABILITY FIX
Base: V61
This is a DELTA ONLY package. Extract over the existing project root.

Changed runtime files:
- app/external/local_engine/form_engine.py
- app/external/local_engine/ats/generic.py
- app/external/local_engine/ai/runtime.py

Main fixes:
- deterministic DOM preflight for LinkedIn URL / website / address-like profile facts
- native + lazy/custom Resume/CV upload rescue with persisted-evidence verification
- stale upload receipts no longer override live "Resume is required" errors
- hard DOM gate now uses the same visual-required semantics as the extractor
- plain short required-validation text is detected even without error/alert CSS classes
- required custom resume dropzones are blocked before Next/Submit when still empty
- deterministic repair runs before page-level AI transition
- FAST AI batch response containers are normalized instead of unnecessarily falling back to HEAVY

Validation performed:
- Python compile: 3 runtime files PASS
- Applicable regression suite: 86 passed, 90 subtests passed
- Headless Chromium DOM smoke: LinkedIn URL fill PASS
- Headless Chromium custom lazy Resume uploader PASS
- Headless Chromium hard-gate auto-repair PASS
