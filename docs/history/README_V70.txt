EXTERNAL APPLY V70 — REPEATABLE COLLECTIONS / CHOICES / ACCOUNT GATE
Base: V69
Package type: DELTA ONLY

Changed production files:
- app/external/local_engine/form_engine.py
- app/external/local_engine/account_flow.py
- app/external/local_engine/ai/form_agent_v2.py
- app/external/local_fallback.py

Main fixes:
1) Explicit applicant gender/honorific
   - Gender is an explicit profile fact: Male.
   - Salutation/title defaults to Mr when canonical profile omits it.
   - Current Job Title / Current Title remain professional-employment fields and can never receive Mr.
   - Race/ethnicity/disability/etc. remain separate; no inference is added.

2) Repeatable Language + Proficiency collections
   - Detects Language / Proficiency rows as a linked collection.
   - Fills English = Professional working proficiency (matching actual visible options).
   - Fills German = Conversational / closest supported visible proficiency option.
   - If another configured language remains, finds the LOCAL Add/+ control in the language section,
     clicks it, verifies a new Language control appeared, then continues sequentially.
   - Never clicks a page-wide arbitrary plus button.

3) Structured Work/Education Add flows
   - Broader but scoped support for required Add work experience / employment history / education rows.
   - Keeps the existing structured-history safety gate and only expands relevant history sections.

4) Choice/radio policies
   - Employee referral questions are deterministic: No unless an explicit employee referrer exists.
   - Non-compete/employment-agreement questions are NOT guessed; require explicit profile fact/manual.
   - Custom select/radio policy now observes real live options before choosing.

5) Hidden select / custom dropdown guard
   - Surrogate-backed hidden/native controls no longer create phantom Province/State blockers.

6) SuccessFactors account-gate loop fix
   - Canonical populated email/password/name fields are not repeatedly rewritten because of wrapper error bleed.
   - Semantic registration fill is bounded per control and prioritizes actually empty fields.
   - Required profile-visibility radio groups are detected separately.
   - Chooses the least-broad visibility suitable for applying:
       recruiters managing jobs applied to -> country/region -> worldwide.
   - Privacy/terms actions and required account radios are rechecked before Create Account.

Validation performed:
- Python compile: PASS for all four changed production modules.
- Modern V63-V70 regression suite: 81 PASS before final profile-default patch.
- V67/V69/V70 targeted suite after final patch: 27 PASS.
- V70 focused suite: PASS.

Install:
Extract this ZIP over the project root after V69, preserving paths/overwriting files.
