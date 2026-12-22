EXTERNAL V66 — AI FORM AGENT V2 / STABILITY FOUNDATION (DELTA)

Apply on top of V65. This archive contains ONLY files changed/new in V66.
It is deliberately NOT a cumulative V57-V65 bundle.

WHY V66 IS LARGER THAN A NORMAL HOTFIX
---------------------------------------
During the stability audit, V64/V65 were found to have silently restored an
older FormEngine body over several V63 strict-sequential safeguards. V66 first
reconciles those branches (V63 semantic/sequential protections + V64 active
page/manual behavior + V65 performance work), then adds Form Agent v2.

The goal is no longer "ask AI for a string". The new contract is:

  OBSERVE THE WHOLE FORM
          |
  identify intent/dependencies/live options
          |
  decide ONE action for the FIRST unresolved field
          |
  execute + verify in the browser
          |
  RE-OBSERVE the DOM
          |
  continue to the next field

This keeps global reasoning without returning to dangerous whole-form batch
fills that could cross-wire salary/name/country/honeypot fields.

CORE V66 CHANGES
----------------
1. Full-form observation, strict one-field execution
   - AI receives up to 64 fields in real DOM order, current values, validation
     errors, option sets, intent hints and conditional dependency hints.
   - Only the current first-unresolved field may be acted on.
   - DOM is re-read after every successful action.
   - AI-BATCH execution remains disabled.

2. Real custom-dropdown option discovery
   - React/MUI/WIZ-style comboboxes are opened only for observation.
   - Visible option text is read before planning; no option is clicked during
     observation.
   - text inputs exposing role=combobox / aria-haspopup / aria-controls are
     structurally promoted to combobox controls.
   - Native select options are read without opening the control.

3. Country-not-listed state machine
   - Residence/citizenship country is matched against REAL options.
   - If Türkiye/Turkey is absent and Other/Not listed is visible, select Other.
   - Browser re-observes; the new conditional "If Other..." field is filled
     with Türkiye on the next turn.
   - Opaque custom country widgets also keep a bounded final Other fallback.

4. Intent Engine v2
   Canonical intents now separate answer domains, including:
   - RESIDENCE_COUNTRY / RESIDENCE_COUNTRY_DETAIL
   - CITIZENSHIP_COUNTRY / NATIONALITY
   - WORK_AUTHORIZATION
   - VISA_SPONSORSHIP
   - APPLICATION_PRIVACY_CONSENT
   - FUTURE_OPPORTUNITIES_CONSENT
   - MARKETING_CONSENT
   - FORMER_EMPLOYEE
   - START_AVAILABILITY / NOTICE_PERIOD
   - DRIVER_LICENSE / WORK_MODE
   - EXPERIENCE_YEARS / LANGUAGE_PROFICIENCY
   - CURRENT_COMPANY / REFERRAL_SOURCE
   - LOCATION / PHONE_COUNTRY_CODE
   - VOLUNTARY_DEMOGRAPHICS / SENSITIVE_MANUAL

5. Semantic + structural firewalls
   - A country value can never answer WORK_AUTHORIZATION/VISA_SPONSORSHIP.
   - A select/radio plan must use a compatible control action.
   - When real options are known, AI must cite an exact visible option.
   - Invented/non-visible options are rejected before browser execution.
   - Sensitive personal facts (health/disability/criminal history/etc.) are
     never inferred. Required -> manual; optional demographics -> skip.
   - Existing V63 profile/contact cross-wire and honeypot guards are restored.

6. Provider-independent deterministic policy layer
   High-confidence application facts continue to work even when FAST/HEAVY is
   rate-limited or unavailable:
   - Türkiye residence / Other fallback
   - Türkiye local work authorization
   - foreign-role work authorization
   - employer visa sponsorship outside Türkiye
   - NO foreign sponsorship requirement for Türkiye roles
   - privacy/data-processing consent for the application
   - talent-pool/future-opportunity retention
   - marketing/newsletter opt-out
   - relocation/travel/work-mode preferences when known
   - driver license, notice period, location, phone dial country
   - LinkedIn referral-source option when visible

   Explicit foreign job.location overrides incidental mentions of Istanbul or
   Türkiye in company/job-description boilerplate.

7. Conditional dependency graph
   - "If Other", "If Yes" and "If No" fields carry dependency metadata.
   - The closest preceding decision control and its current value are sent to
     the planner.
   - Children are handled only after the parent action has changed the DOM.

8. Structured validation repair loop
   Old behavior could ask the string-only AI to repeat the same invalid answer.
   V66 on field rejection now:
     re-extract -> read validation -> rediscover live options -> full-form plan
     -> one corrected action -> verify.
   Only if structured repair cannot solve it does the old free-text resolver
   remain as a final fallback.

9. AI action protocol
   Model output is a structured plan, not a raw answer:
     status
     intent
     action
     value
     confidence
     grounding_keys
     short_reason

   Actions are bounded to:
     select_option / fill_text / fill_number / fill_date
     check / uncheck / skip_optional / manual_required

10. Provider routing
    Structured planner tries FAST -> HEAVY -> configured LOCAL BACKUP.
    Low-confidence, invalid-shape, invented-option and semantic-conflict plans
    are rejected and escalated instead of being executed.

11. Strict-sequential regression restoration
    V66 explicitly preserves/restores:
    - V63 honeypot blank-by-design guard
    - V63 semantic profile firewall
    - V63 optional title/honorific no-guess behavior
    - V63 Oracle split-phone country selector support
    - V63 true top-to-bottom one-field queue
    - V64 Active AI + sticky manual re-analysis
    - V65 bounded form-entry/resume discovery performance work


12. Post-build stability audit additions
    - Structured planner now receives previously rejected values and will not
      replay a validation-rejected answer from cache. Any rejection invalidates
      the structured plan cache before the next replan.
    - Native select/radio controls are no longer "repaired" by typing arbitrary
      text when options are unavailable. They must expose/select a real option or
      escalate. This closes the repeated Turkey/Türkiye-in-legal-dropdown loop.
    - Conditional If Other / If Yes / If No children are executed as state, not
      merely prompt context. Inactive children are skipped; a broken required
      child with an unresolved parent fails closed for re-analysis.
    - Residence vs citizenship Other-followups are separate intents.
    - Required voluntary demographics prefer an explicit non-disclosure option;
      otherwise they remain manual rather than inferring identity.
    - Preferred-location and current-location intents are separated.
    - Remote/outside-US legal options and broader European yes/no localizations
      are recognized deterministically.
    - Former-employee intent no longer triggers on generic prose containing
      "worked for".
    - AI semantic context omits optional demographic gender data; demographic
      questions are handled by non-disclosure/manual policy rather than inference.

EXPECTED WIZ FLOW
-----------------
  Please select country where you currently reside
      -> options inspected
      -> Türkiye absent
      -> Other selected
      -> DOM re-observed

  If "Other", specify your country
      -> Türkiye
      -> DOM re-observed

  Are you legally authorized to work in the role country?
      -> WORK_AUTHORIZATION
      -> No / exact compatible visible legal option
      -> NEVER "Türkiye"

  Retain data for future opportunities?
      -> Yes

  Marketing/newsletter consent?
      -> No

NEW / IMPORTANT LOG MARKERS
---------------------------
  [ORDERED] strict field-by-field mode; AI batch disabled
  [FORM-AGENT] global observation + sequential execution; batch answers disabled
  [FORM-AGENT] structural promotion: text -> combobox (...)
  [FORM-AGENT] live options discovered: ...
  [FORM-AGENT] policy intent=... action=... value=...
  [FORM-AGENT] role=fast/heavy ...
  [FORM-AGENT-REPAIR] ...
  [SEMANTIC-GUARD] rejected cross-field answer ...

V66 DELTA FILES
---------------
  app/external/local_engine/ai/form_agent_v2.py   NEW
  app/external/local_engine/ai/runtime.py
  app/external/local_engine/form_engine.py
  app/external/local_fallback.py
  tests/test_v59_root_hotfix.py
  tests/test_v61_free_text_dom_rescue.py
  tests/test_v62_systemic_stability.py
  tests/test_v66_form_agent_v2.py
  README_V66.txt

VALIDATION PERFORMED
--------------------
- All four changed production Python files compile successfully.
- 84 sequential/form regression tests pass across V57-V66 after reconciling
  three superseded prepass-order assertions with the V63/V66 strict-order model.
- 57 additional root-cause / V54 / LinkedIn-rename tests pass, including
  92 subtests.
- Total executed in this build audit: 141 pytest tests + 92 subtests, all pass.
- Full historical suite cannot be executed from the delta archives alone because
  the original project-only helper modules (for example local_engine/utils.py)
  are not present in these ZIP deltas; those modules remain in the real project.
- V66 tests now cover WIZ Other->Türkiye, legal work authorization, Germany-specific
  sponsorship, Türkiye-role sponsorship, privacy vs marketing, required demographic
  non-disclosure, conditional dependency execution, rejected-answer cache busting,
  native-select action safety, current/preferred location separation and branch
  regression preservation.
