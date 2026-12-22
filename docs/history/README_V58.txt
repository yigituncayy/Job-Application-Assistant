EXTERNAL APPLY V58 — CORE CONTACT FIELD RESCUE
==============================================

Base: V57

WHY
---
Two screenshots showed the same systemic failure on different ATS pages:
- eRecruiter: First Name/City filled, but Last Name, Email, Phone stayed blank.
- Recruitee: Full Name/CV/questions filled, but Email and Phone stayed blank.

The failure was not primarily an AI-answer problem. Some ATS pages render the
visible label / red required asterisk outside the input's semantic container.
The extractor can therefore treat a core contact input as optional/unlabeled,
skip it, and only the final DOM gate later notices the blank required control.

FIXES
-----
1) Single-control visual-required bridge
   A visible * / required marker is inherited only when the container owns one
   control, preventing neighbour-required bleed.

2) Deterministic live-DOM core contact rescue before required audit
   Blank profile-backed controls are found directly from the live DOM and filled
   from the canonical profile:
   - First Name
   - Last Name
   - Full Name
   - Email
   - Phone
   - City

3) Phone rescue invokes the existing phone-country normalizer first; if a +90
   selector cannot be verified, it falls back to a full +90 international number.

4) Polish semantic aliases added for eRecruiter-style forms:
   Imię / Imie, Nazwisko, Numer telefonu, Miasto, etc.

5) Rescue is bounded (max 3 attempts per semantic field) and never overwrites a
   non-empty user/ATS value.

FILES
-----
app/external/local_engine/form_engine.py
tests/test_v58_contact_rescue.py

TESTS
-----
23 passed, 4 subtests passed
(V56 LinkedIn regression + V57 manual tabs + V58 contact rescue contracts)

INSTALL
-------
Apply V57 first, then overlay this ZIP.
