# External Apply Assistant V88

V88 is a delta package and must be extracted over V87.

## Changes

- Local/Ollama fallback is disabled by default. An old `LOCAL_AI_ENABLED=1`
  value alone can no longer reactivate it; both local opt-in flags are required.
- German proficiency is locked to the canonical profile value `B1`; an AI
  repair cannot promote it to B2/C1.
- `Immediately` start availability is converted to today's date only for
  availability/date controls. It is no longer confused with a past job date.
- Employment History rows have their own field-owner model. Employer,
  Address/City, From, To, Supervisor, Phone, Salary, Type of Work and Reason for
  Leaving cannot inherit the intent/value of a neighbouring Salary field.
- Employer/company/location/start/end values are filled only from the ordered
  CV work history. Unknown supervisor/phone/salary/type/leaving facts are not
  invented.
- Deterministic profile rescue no longer writes the applicant's personal phone
  or address into an employer/reference row.
- Hermes/Oracle-style wrapper controls are rebound to their real native
  `<select>` before option discovery, preventing `options=[]` country guesses.
- Country answers that are actually UI instructions (for example, “Open the
  drop-down list…”) are rejected before browser execution.

## Install

1. Close the running assistant.
2. Extract this ZIP over the V87 project directory and allow replacement.
3. Start the program from a new terminal.

`tools/disable_local_ai.ps1` also clears both persistent local-AI flags.
`tools/enable_local_ai.ps1` is retained as an explicit opt-in if local fallback
is intentionally wanted later.

No API keys, databases or debug logs are included.
