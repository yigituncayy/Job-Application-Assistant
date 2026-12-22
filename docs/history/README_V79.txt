EXTERNAL V79 - Education / Stepper / Navigation / Rate Guard (delta over V78)

Apply this archive over a complete V78 project tree.

Highlights
- Degree, School and Discipline are resolved from the canonical education profile before AI.
- Micro1 start-delay and weekly-hours +/- widgets are treated as numeric steppers, not choices.
- Existing arbitrary counter/salary defaults are corrected to profile policy values.
- Micro1 role/background and Google Sheets/Slides/Docs questions use grounded local templates.
- Explicit USD hourly salary fields use the low applicant policy in the requested unit.
- Live virtual-dropdown options survive React rerenders and remain in manifest/delta context.
- Dropdown clicks require committed framework state; typed display text alone is not acceptance.
- Gemini one-item/enveloped JSON responses are normalized instead of triggering another cascade.
- A failed full-form provider cascade is not immediately repeated by the legacy field resolver.
- Next/Submit discovery covers more multi-step labels and scrolls the chosen action into view.
- Later multi-question steps with a visible Next/Submit action are recognized
  structurally, avoiding a redundant Page Supervisor API call on every page.

No profile, API key, configuration, database, generated debug data or user document is included.
