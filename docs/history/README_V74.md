# External v74 — Custom Choices, Cover-Letter Firewall, Local Salary Policy

This delta fixes the Ashby failures where button-based Yes/No questions were
invisible to the field engine, a searchable source input could not execute a
`select_option` plan, and a neighbouring `No` answer leaked into Cover Letter.

## Root fixes

- Plain button/segmented choice controls are now extracted as one logical radio
  question when they have a real nearby prompt. Navigation, submit, upload,
  tab and menu buttons are excluded.
- Selection state supports native checked state, ARIA state, framework
  `data-state`/`data-selected` state, selected CSS state and a bounded visual
  contrast fallback for Ashby-style segmented buttons.
- The radio executor addresses native radios and custom button choices through
  one exact-option contract. The normal ordered re-observation still verifies
  the live result after every click.
- Deterministic structured intents may cross a plain-text boundary only for an
  explicit searchable domain (for example Referral Source -> LinkedIn). The
  text autocomplete path must then commit a real visible popup suggestion.
  Unrelated select-to-text coercion remains blocked.
- Cover/motivation textareas have a local domain owner before learned DB/AI
  answers. The configured company/role-specific cover letter is generated even
  when every AI provider is rate-limited.
- Exact Yes/No/boolean atoms are rejected for Cover Letter, and existing
  boolean corruption is cleared before the ordered fill pass.

## Low salary policy

- Replaces the old single Europe-wide `38000 EUR` value with 51 country-local
  annual-gross targets and local currencies.
- Resolves the advertised role country from bounded country/city aliases. The
  applicant address/form context is never allowed to choose the salary country.
- Converts the annual target to monthly or hourly when the prompt explicitly
  requests that period.
- A numeric input receives digits only. A text input that explicitly requests
  currency receives values such as `34000 EUR`, `90000 PLN` or `30000 GBP`.
- Salary range dropdowns select the low target's containing/nearest band.
- Unknown European/remote country fallback: `28000 EUR` annual gross.

Examples: Germany `34000 EUR`, Cyprus `23000 EUR`, Ireland `34000 EUR`, France
`30000 EUR`, Spain `25000 EUR`, Portugal `19000 EUR`, Poland `90000 PLN`,
Czechia `600000 CZK`, Sweden `330000 SEK`, United Kingdom `30000 GBP`, and
Switzerland `60000 CHF`.

The matrix is an applicant preference policy intentionally placed toward the
low end, not a claim that every role must pay that amount. Wage-floor context
was checked against Eurostat's 2026 minimum-wage statistics, the UK government
minimum-wage table, and the Swiss federal wage calculator.

## Verification

- v63 + v66 + v73 + v74 focused regression set: **51 passed**.
- Full offline suite excluding browser-only tests and two pre-existing
  collection blockers: **820 passed, 8 pre-existing baseline failures**.
- Extractor, custom-radio and corruption-cleanup JavaScript bodies compile.
- Modified Python runtime and regression files compile.

The eight baseline failures are unchanged: two legacy tests expect AI disabled,
two import paths expect the already-absent `HotSkip`, and four legacy tests
expect the deliberately removed batch-answer execution path.

## Files in this delta

- `app/external/local_engine/form_engine.py`
- `app/external/local_engine/ai/form_agent_v2.py`
- `tests/test_v74_custom_choices_cover_salary.py`
- `README_V74.md`

## Reference links

- Eurostat minimum-wage statistics:
  https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Minimum_wage_statistics
- UK minimum-wage rates: https://www.gov.uk/national-minimum-wage-rates
- Swiss federal wage calculator: https://nlr.seco.admin.ch/
