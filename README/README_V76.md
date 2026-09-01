# External V76 — AI Page Map, Delta Context and Compound Fallback

V76 is a delta-only update for V75. Extract it over the existing V75 project.
It does not contain or replace runtime databases, API keys, or the user's
`external_config.json`.

## Root fixes

- Repaired the proactive full-form audit gate: `max_audit_calls_per_job = 0`
  now correctly means unlimited instead of preventing every audit call.
- The first unresolved AI field receives one compact whole-form snapshot. The
  accepted model response stores a semantics-only field/dependency manifest.
- Later fields receive only the current live field, nearby dependencies,
  selected parent values, relevant facts and validation evidence. Future-field
  answers/actions are never cached or executed.
- A mounted conditional field, changed dependency or changed option set changes
  the structural signature and forces a fresh whole-form analysis.
- Applicant/job DTOs are semantically compacted as valid JSON. Long strings are
  bounded structurally; JSON is never cut in the middle.
- Non-blocking audit controls ship a short option preview; blocking/invalid
  controls retain a larger exact option window. Identical live forms are reused
  across preflight/validation purposes instead of being sent again.
- Static instructions/shared evidence are placed before current-field data to
  maximize GPT-OSS automatic prompt-cache reuse.
- Added text-only `groq/compound` after Qwen and GPT-OSS. Existing Groq configs
  receive this route in memory at startup; no user config file is overwritten.
- Rate-limit cooldowns are model/quota-bucket scoped. A Qwen 429 no longer
  prevents GPT-OSS or Compound from making their own bounded fallback call.
- Groq reset headers such as `2m59.56s` are parsed correctly. Token and request
  reset buckets are distinguished and long daily resets are respected.
- Compound never receives screenshots and is instructed to use only supplied
  page/profile/job data, with no external tools.

## Preserved safety and execution contract

- Global observation + sequential execution remains mandatory:
  one unresolved field → one action → live DOM verification → re-observation.
- No whole-form batch answer execution was enabled.
- Visible deterministic facts may still avoid an unnecessary model call.
- Sensitive facts remain fail-closed; shortlist remains disabled.
- V75 verified feedback, rejection quarantine and manual-correction learning are
  unchanged.

## Diagnostic logs

- `[AI-CONTEXT] mode=full|delta structure=... chars=... saved=...`
- `[AI-CONTEXT] manifest stored ...`
- `[AI-AUDIT-CONTEXT] fields=... chars=...`
- Provider 429 messages now include safe remaining/reset metadata when Groq
  supplies it.

## Validation

- 60 V66/V72/V73/V74/V75/V76 targeted behavior tests passed.
- 218/220 broad unittest cases passed. The two failures are unchanged legacy
  assertions that expect the bundled example AI config to be disabled, while
  V75 already ships that example enabled; they are unrelated to V76.
- All Python sources and embedded tests compile successfully.
