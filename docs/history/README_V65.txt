V65 FORM ENTRY HANG / BOUNDED DOM FIX
Base: V64
Type: DELTA ONLY (not cumulative)

Changed production files:
- app/external/local_engine/ats/generic.py
- app/external/local_engine/form_engine.py

Root fixes:
1) Lazy Resume/CV widget discovery no longer crawls up to 300 controls via repeated Playwright inner_text/ancestor calls. Candidate discovery is one browser-side pass, shortlist max 8, explicit bounded chooser/click waits.
2) Fast application-form probe now inspects child frames as well as the top document, avoiding unnecessary AI supervisor calls for visible iframe-hosted forms.
3) Structural account-gate crawler is skipped on already-recognized application forms unless password/auth evidence exists.
4) Heavy field label geometry candidates are measured once per extractor pass instead of re-scanning the entire DOM per field.
5) Phase performance logs identify initial extraction, resume-widget probe and post-upload extraction stalls.

Expected WIZ flow after Apply:
- post-starter structural probe should see the form (including iframe forms), OR supervisor identifies application_form
- [PERF] initial field extraction ...
- proactive resume-widget probe finishes in bounded time
- [ORDERED] strict field-by-field mode ...

Tests in build workspace:
60 passed, 4 subtests passed.
