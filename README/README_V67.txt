V67 — CONTEXT ISOLATION + PROFILE-FIRST + PHONE INPUT GUARD
Base: V66 FORM_AGENT_V2_STABLE
Install: overlay this ZIP on top of V66. This is a delta-only fix.

Root cause fixed:
- ATS field context could contain neighboring questions. Teamtailor placed Visa Sponsorship near Personal Information; classifier used label+context and misclassified First Name/Last Name/Email/Phone as VISA_SPONSORSHIP, writing Yes into identity fields.
- Global split-phone fallback could choose the subscriber input as the country-code trigger and type 90/+90/Turkey/Türkiye into the phone number box.

Changes:
1. Own-label intent dominance: explicit current-field label/type wins before surrounding context.
2. Profile-first firewall: First/Last/Full Name, Email, Phone, LinkedIn, Address, City, State, Postal Code are filled from authoritative profile before policy/AI.
3. Policy layer is forbidden from owning protected profile fields.
4. Runtime intent lock: AI cannot relabel a high-confidence current-field intent.
5. Profile semantic compatibility rejects Yes/No in names, invalid email, alpha/garbled phone values.
6. Existing corrupted Yes/name and garbled phone values are cleared on re-run.
7. Phone country selector can no longer use the subscriber input as a trigger; global keyboard typing fallback removed.
8. Generic Website no longer defaults to LinkedIn unless a real website exists in profile.

Expected Teamtailor behavior after re-run:
- First Name -> profile first name
- Last Name -> profile last name
- Email -> profile email
- Phone -> Turkish phone value, with country selector handled separately
- Visa Sponsorship -> Yes (policy)
- Salary -> salary policy/answer engine, not sponsorship context

Validation performed:
- Python compile: changed production files PASS
- Targeted V54–V67 regressions: 147 passed + 92 subtests
