EXTERNAL V89 - COMPOUND ATTRIBUTION AND 429 ROOT CAUSE
======================================================

BASE
----
This is a delta-only update. Apply it over V88.

ROOT CAUSE
----------
- Groq Compound is a system backed by other Groq models. Its successful cost
  and token usage may appear under the underlying GPT-OSS/Llama model rather
  than as a separate Compound cost bar.
- Rejected 429/413 requests have no generated tokens, so a zero dashboard cost
  does not prove that the route was never attempted.
- The old 429 formatter preferred rate-limit headers and discarded the safe
  provider error message that could identify the actual underlying quota.

CHANGES
-------
- Every form-agent Compound HTTP attempt emits an explicit phase=request line.
- A successful response emits phase=success with requested system, underlying
  model ids, token counts, tool count and real HTTP attempt count.
- A failed response distinguishes a real HTTP request from a local cooldown
  suppression and retains both the sanitized provider cause and quota headers.
- Compound keeps the V86 compact current-field packet. Full form/profile/job
  content is not resent at this late fallback stage.
- Provider order and AI strength are unchanged. Compound remains before
  Cloudflare; local AI remains disabled by default as established in V88.

EXPECTED LOGS
-------------
[AI-COMPOUND] phase=request model=groq/compound chars=... relaxed=False
[AI-COMPOUND] phase=success requested=groq/compound served_by=... tools=0 in=... out=... http_attempts=1

or, on a real upstream limit:

[AI-COMPOUND] phase=failure category=rate_limited http_attempts=1 from_cooldown=False retry_after=...

When from_cooldown=True and http_attempts=0, no request reached Groq.

SECURITY
--------
No API keys, configuration, databases, profile, CV or debug files are included.
