LinkedIn Apply Assistant v3.7 — LOCATION AUTOCOMPLETE + GUI

LOCATION (CITY) FIX
===================
Screenshot showed Workable/LinkedIn returning:
  Please enter a valid answer

and terminal had an old learned answer such as:
  DB cevabı: skip [GLOBAL]

Root causes:
1) "Location (city)" can be rendered as a plain text input although the backend
   requires selecting an autocomplete suggestion.
2) The generic AnswerEngine/DB could reuse an old invalid answer before the
   special Contact-location routine was reached.

v3.7 fixes both:
- Location(city) bypasses AnswerEngine/DB and uses canonical Istanbul, Türkiye.
- It works whether the field was detected as text OR combobox.
- Types Istanbul, waits for suggestions and prefers:
    Istanbul ... Türkiye / Turkey
- Standard option portals, typeahead/autocomplete options and keyboard
  ArrowDown+Enter fallback are supported.
- Retries alternate spellings.
- The existing red "Please enter a valid answer" must clear before verification.
- The successful canonical answer is saved over the application answer path.

This change is ONLY to app/question_form.py.
No Easy pagination/CV/submit/state-machine logic is changed.

GUI
===
Added:
  gui.py
  run_gui.bat

The GUI is intentionally a control dashboard, not a rewrite of the bots.

It has three cards:
- Easy Apply
- LinkedIn External
- Shortlist Center

Features:
- Start/Stop each branch
- Easy + External parallel
- All 3 parallel
- live PID/running status
- open data folder

Each bot still starts in its OWN CMD console because manual application
questions/approval prompts need stdin. Therefore the GUI cannot break their
terminal workflows.

Close the GUI and running child bots keep running.

INSTALL
=======
Overwrite this ZIP into:
  C:\linkedin_apply_assistant_v31\

Then:
  self_test.bat

Launch GUI:
  run_gui.bat

Or keep using:
  start.bat

IMPORTANT
=========
easy_core_manifest.json is updated ONLY for the intentional question_form.py
location fix. Other Easy Apply baseline hashes stay unchanged.
