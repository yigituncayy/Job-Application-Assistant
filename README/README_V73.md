# External v73 — Contact Integrity Barrier

This delta fixes a systemic regression where visibly blank profile fields could
be skipped and a lower AI question could become the active cursor.

## Root fixes

- Required invalid fields are no longer silently removed from the ordered queue
  when their retry budget is exhausted. The engine stops on the unresolved field
  instead of continuing below it.
- Field labels now have an ownership rule: a broad wrapper containing multiple
  controls may not lend its first label to every descendant.
- Geometric label recovery supports both labels above a control and legacy
  two-column rows whose labels are positioned to the left.
- Contact/profile DOM rescues use the same ownership and geometry rules, closing
  the fallback path that could write a surname into Email.
- A position-bounded profile integrity barrier repairs deterministic
  Email/Phone/LinkedIn fields at or above the current ordered cursor, then
  re-observes the live DOM. It does not bulk-fill fields below an unresolved
  question.
- Sentence-style Yes/No options are recognized without unsafe short-token
  substring matching, so Eligibility/work-authorization radio rows remain
  deterministic when providers are unavailable.

## Files in this delta

- `app/external/local_engine/form_engine.py`
- `app/external/local_engine/ai/form_agent_v2.py`
- `tests/test_v73_contact_integrity_barrier.py`
- `README_V73.md`
