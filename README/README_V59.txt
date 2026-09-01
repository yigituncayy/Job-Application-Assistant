EXTERNAL V59 — ROOT STARTUP + CORE CONTACT HOTFIX

WHY V57 MENU DID NOT APPEAR
- Runtime reads project_root/external_config.json.
- The V57 patch changed app/external/external_config.json.
- runner.py therefore saw the root config default and silently stayed in LinkedIn mode.

V59 FIX
- runner.py ALWAYS asks [1] LinkedIn / [2] Open Tabs on every External run.
- The menu no longer depends on source_mode in any config copy.
- Open Tabs starts immediately from the tabs that are already open; no second ENTER.

WHY RECRUITEE/eRECRUITER CONTACT FIELDS STILL FAILED
- Core contact rescue ran only during the final required-field audit.
- Some ATS inputs are omitted by semantic extraction, so the form could cycle before that rescue became useful.
- Recruitee may pre-populate a phone field with only a dial code such as +353. V58 treated that as non-empty and skipped it.

V59 FIX
- Contact rescue runs at the START of fill_visible_form, before AI batch / ordered field processing.
- Blank Email / Last Name / Full Name / City / Phone are filled from the canonical profile directly from live DOM.
- A dial-code-only phone value (+353, +90, etc.) is explicitly treated as incomplete.
- Phone repair only reports success if a real subscriber number is present (>=9 digits).
- Existing final required-field rescue remains as a second safety net.

FILES
app/external/runner.py
app/external/manual_tabs.py
app/external/linkedin_scanner.py
app/external/local_fallback.py
app/external/local_engine/form_engine.py

This ZIP is cumulative for the V57/V58 work and can be overlaid directly on the current V56/V57/V58 project root.
