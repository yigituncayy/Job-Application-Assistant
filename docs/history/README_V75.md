# External Apply V75 — Rate Limit, Visible Choices, Closed-Loop Feedback

V75 is a delta package for the V74/V71 project tree. Copy the files in this
archive over the matching project paths. Do not delete the existing databases:
their schemas are upgraded in place on the next start.

## Root causes fixed

1. **Groq 429 amplification**
   - The observed `rate_limited by groq_*` messages are real provider HTTP 429
     responses, not a local application limit.
   - Fast and heavy roles use the same Groq origin/quota but previously retried
     independently for every field. One 429 could therefore create a request
     storm.
   - V75 shares a bounded cooldown across all provider instances for the same
     API origin. During the cooldown no HTTP request is made. `Retry-After` is
     respected when supplied; otherwise a 30-second cooldown is used (maximum
     120 seconds). Short provider-approved retries remain bounded.

2. **Visible choices were sent to AI as unknown semantics**
   - The exact GMV question `How did you find out about this vacancy?` did not
     match the narrower referral-source classifier and unnecessarily reached
     Groq. It now selects the exact visible `LinkedIn` radio option without AI.
   - Italian application labels are now recognized deterministically:
     `Indirizzo di domicilio`, `Anni totali di esperienza`, and
     `Area IT Professionale`.
   - Professional-area option selection is role-aware and conservative. For a
     Network/NOC role it can select an exact visible network/infrastructure
     taxonomy option, but it refuses ambiguous ties.
   - The existing V72/V74 composite control executor remains the owner of the
     actual click; V75 supplies it with the correct exact visible option.

3. **The feedback loop was not closed**
   - `AnswerEngine.remember_verified_answer()` was called by older code but did
     not exist; the exception was swallowed. It is now implemented.
   - The runtime knowledge and repair databases were not wired into the form
     answer engine's read path. They are now wired for each adapter.
   - A successful live DOM acceptance records positive evidence. A validation
     rejection records durable negative evidence and quarantines the matching
     saved answer, so it is not replayed.
   - Manual corrections are learned only by a before/after field diff: the
     field must previously be blank/invalid and become answered/valid.
   - AI answer metadata is cached with its value and reset per field, preventing
     one field's intent from being learned under another field.
   - Provider/model outcomes are now written to `model_usage`, including the
     distinction between a real 429 and a request suppressed by cooldown.

4. **Legacy answer contamination**
   - The supplied `external_local_memory.db` contained opaque/stale mappings
     such as `Phone Number -> Mr.`, `Email -> Yes`, and
     `Current Company -> NORTHWIND`.
   - Schema v3 adds provenance, verification, reuse, confidence, success and
     failure fields. Old v2 rows are preserved but automatically quarantined
     and cannot be reused until a new live acceptance verifies an answer.
   - Profile/contact, current-employer/title, salary, cover-letter, credentials,
     IDs, and sensitive demographic/legal values are never learned as reusable
     global answers.

## Profile facts verified (not changed by this delta)

- Address: `Kadikoy, Istanbul, Türkiye`
- Total experience: `3` years
- Currently employed: `false`
- Phone: country code `+90`, national number `5301234566`
- Referral source: `LinkedIn`

The salary policy and cover-letter owner remain the V74 implementations. The
shortlist feature remains disabled.

## Database behavior

- `external_local_memory.db`: schema v2 -> v3, old rows quarantined in place.
- `ai_repair.db`: adds the append-only `field_feedback` ledger; existing
  incidents/rules are preserved.
- Do not replace these databases with empty files from the package. No database
  file is included in this delta.

## Validation

- V75/V74/provider/contact regression set: **77 passed, 13 subtests passed**.
- V57-V75 selected regression set: **147 passed, 19 subtests passed**.
- Four legacy `test_learning_batch.py` assertions still expect whole-form AI
  batch execution. They fail identically on the untouched V74 baseline because
  strict sequential mode deliberately disabled that unsafe batch path in V66;
  they are not V75 regressions.
- The supplied real database copies were migration-tested: all 58 opaque answer
  rows were retained and quarantined; all 144 repair incidents were retained.
- No live application was submitted during these tests.

## Files in this delta

- `app/external/local_engine/ai/provider.py`
- `app/external/local_engine/ai/form_agent_v2.py`
- `app/external/local_engine/ai/memory.py`
- `app/external/local_engine/ai/runtime.py`
- `app/external/local_engine/database.py`
- `app/external/local_engine/answer_engine.py`
- `app/external/local_engine/form_engine.py`
- `app/external/local_fallback.py`
- `tests/test_v75_rate_limit_choices_feedback.py`

## Intentionally manual fact

`Appartenente a categorie protette (Legge 68/99)` is a sensitive legal/status
question and the supplied profile does not contain a truthful answer. V75 does
not guess it. Add an explicit profile fact only when the real answer is known.
