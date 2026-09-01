EXTERNAL APPLY V57 — MANUAL TAB BATCH + TURKIYE CONTEXT
=========================================================

Base: V56

WHAT CHANGED
------------
1) External start menu is now explicit:
   [1] Mevcut LinkedIn External Apply
   [2] Açık Sekmeler

2) Open Tabs mode no longer asks for a second ENTER.
   The tabs already open when External starts are snapshotted immediately.

3) Root-tab ownership:
   - Only tabs present in the start snapshot are root jobs.
   - ATS/OAuth/popups created later are children of that root job.
   - Child pages are never rediscovered as a second job.
   - Successful root + owned child pages may close automatically.
   - Failed/manual-required roots stay open for manual inspection.

4) Positive tab classification:
   - LinkedIn job tabs
   - Known ATS application pages
   - Company career/job pages with positive application evidence
   - Random/unknown pages are NOT sent to the ATS engine.

5) LinkedIn tabs in Manual Tab mode use V56's invariant:
   Unknown/native LinkedIn Apply != External.
   Only a CTA with positive external evidence is resolved/clicked.

6) Canonical URL IDs:
   Tracking parameters (utm_*, trk, etc.) are removed from synthetic job IDs,
   while identifiers such as currentJobId/jobId are preserved.

7) Türkiye context detection:
   Explicit Türkiye/Turkey or Turkish city/application evidence marks the root
   as TURKIYE and passes location=Türkiye into the existing Local ATS engine.
   A .tr domain alone is NOT treated as proof.

FILES
-----
app/external/manual_tabs.py              NEW
app/external/local_fallback.py           UPDATED
app/external/linkedin_scanner.py         UPDATED (manual-tab same-tab restore)
app/external/runner.py                   UPDATED
app/external/external_config.json        UPDATED

tests/test_v57_manual_tabs.py            NEW
tests/test_linkedin_apply_rename.py      carried regression contract

TESTS
-----
18 passed, 4 subtests passed
(includes V56 LinkedIn Apply regression + V57 pure manual-tab classifier tests)

INSTALL
-------
Overlay this ZIP on top of the existing V56 project, preserving folders.
