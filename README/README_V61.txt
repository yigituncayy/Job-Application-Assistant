EXTERNAL V61 — FREE-TEXT DOM ROOT FIX
=====================================
Base: V60 (package is cumulative for V57-V61 changed runtime files)

Observed live failure on Recruitee:
- contact rescue works;
- AI-BATCH reports 8/9 answers;
- the visible long behavioral textarea remains blank;
- no field-scoped [AI-FIELD] call is emitted for that question.

Root cause:
The generic semantic extractor/batch path is not an authoritative source for
ATS long-form editors. Recruitee/React can render the prompt and textarea as
separate nodes. A field may reach batch AI but later be classified as already
handled/optional by the ordered semantic path, so the missing batch answer never
gets the field-scoped fallback.

V61 fix:
1. Before AI-BATCH, scan the LIVE application DOM for visible blank textarea,
   contenteditable and non-input role=textbox controls.
2. Recover their question text independently of label-for / aria wiring using:
   explicit labels, aria-labelledby, ancestor text with controls removed, and a
   bounded geometry fallback above the editor.
3. Route each recovered question DIRECTLY through the existing field AI resolver.
   Therefore CV/work_experience/career_knowledge/job context remain the source of
   truth; no second AI system was introduced.
4. Fill the exact live editor and verify it before normal form extraction starts.
5. Never overwrite existing answers/placeholders; max 2 attempts per question.

Expected live log for the Recruitee case:
  [FREE-TEXT-RESCUE] detected=1
  [FREE-TEXT-RESCUE] AI -> Tell us about a time you had to troubleshoot ...
  [AI-FIELD] ...
  [FREE-TEXT-RESCUE] filled: Tell us about a time ... -> <generated answer>
  [FREE-TEXT-PREPASS] repaired=1; form yeniden okunuyor

If [FREE-TEXT-RESCUE] detected=0 appears/no rescue line appears while a blank
textarea is visibly present, capture the terminal log + page screenshot; that
would mean the site uses a different editor node and can be added to this single
prepass instead of adding another ATS-specific workaround.
