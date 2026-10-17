## Architecture

This codebase has three parallel engines that are deliberately isolated:

- `app/` — LinkedIn Easy Apply path (`linkedin.py`, `answer_engine.py`, `database.py`, `question_form.py`)
- `app/external/local_engine/` — external ATS path (`form_engine.py`, `answer_engine.py`, `ats/`, `ai/`)
- `app/mailbox/` — Gmail triage (`imap_client.py`, `rules.py`, `ai_review.py`, `triage.py`); it applies to nothing, it reads the replies the other two produce

They duplicate several names on purpose — `AnswerEngine`, `Database`, `SkipCurrentJob`, `JobContext`, `normalize_text`, `find_option` — and each keeps its own SQLite store (`linkedin_apply.db`, `external_local_memory.db`, `external_apply.db`). The shared code is `app/browser.py` (`launch_browser`), `app/country_pay.py` (the per-country pay table, read by both `app/answer_engine.py` and `app/external/local_engine/ai/form_agent_v2.py`, which binds it to its own `_LOW_SALARY_ANNUAL` / `_EUROPE_COUNTRY_ALIASES` names), plus `app/database.py` reaching into `app/external/sqlite_recovery.py`.

When editing one engine, confirm which one you are in. Do not "unify" a duplicated name without checking both call paths.

### Known divergence

There are three `normalize_text()` implementations that produce different output, notably on Turkish characters:

| Location | Normalization | `"Hayır"` becomes |
|---|---|---|
| `app/external/local_engine/utils.py:138` | NFKD + `ı→i`/`İ→I` + ASCII-only filter | `hayir` |
| `app/answer_engine.py:178` | NFKC + `\w` with `re.UNICODE` | `hayır` |
| `app/external/local_engine/ai/form_agent_v2.py:16` | NFKD + `ı→i` only, strips all punctuation | `hayir` |

These never collide today because the engines use separate databases, but a fix applied to one will not reach the others. The `ı→i` mapping in `utils.py` exists because its absence once broke exact option matching.

## How this project is tested

**The real page in the browser is the test.** The operator opens the page that
failed — a live ATS form, in the browser pane — and the work happens there:
read the actual DOM, run the shipped selector/JS against it, watch what the
site's own validation says. Inventing a stubbed page and asserting against the
invention costs time and tokens and proves nothing about the site that broke.

Everything on this page was learned that way, and none of it could have been
guessed:

* Workday renders one date as TWO spinbuttons, `aria-label="Month"` and
  `"Year"`, whose owning date is only in the id
  (`workExperience-51--startDate-dateSectionMonth-input`).
* A Workday prompt (Degree, Field of Study, Skills, Languages, the phone
  country code) advertises nothing at all: no `role`, no `aria-haspopup`, no
  `aria-controls`, no `aria-autocomplete`. Its entire signature is
  `placeholder="Search"` inside a `multiselectInputContainer`.
* A committed prompt selection is NOT the input's value. It is a chip:
  `[data-automation-id="selectedItem"]` inside `selectedItemList`, and the
  container announces "1 item selected, <value>".
* An empty prompt says "No Items." -- a wording no vocabulary had.
* The real Austrian work-permit list is
  `EU citizen - no need to for work permit / RWR card / RWR + / EU Blue card /
  Student work permit / Non EU without work permit / Job seeker Visa`, not the
  three-row list a reasonable person would assume.
* Workday's Yes/No radios carry `value="true"` / `"false"` with the words
  "Yes"/"No" only in their `<label for>`, and the group is named
  `candidateIsPreviousWorker` -- a machine id that shares no word with the
  question it asks.

Write a regression test AFTER the real page has shown what is true, pinning
the strings the page actually uses. Do not write one to explore.

### The working agreement

The operator opens the failing site in the assistant's browser, one tab at a
time. From there the loop is fixed:

1. **Work the real page.** Try to complete the application on it -- read the
   DOM, run the shipped code against it, click through. Whatever stops it is
   the bug.
2. **Fix the cause, not the symptom.** The site in front of you is one witness,
   not the requirement. A fix that special-cases this tenant and breaks the
   next one is worse than the failure it removed, so change the rule that was
   wrong and keep every other path working.
3. **Verify the whole thing.** Suite plus the live checks, end to end, because
   a fix aimed at one control routinely moves another: the identity guard added
   for Workday's replaced First Name input went on to refuse Workday's radio
   group three times and stopped a run. That was caught on the live page, not
   by the change that introduced it.
4. **Then run the application from the top.** Not the step that failed -- the
   whole form, first page to the final submit. Getting there without a manual
   stop is what "done" means; anything less is a guess about the rest.

Writing a stubbed page and asserting against the invention is not step 1. It
costs a day and proves nothing about the site that broke.

### The log is not the page

A run's own output says what the engine BELIEVED. Twice in one evening that
disagreed with the browser, and the browser was right both times:

* the log printed `✓ CV / Resume: Candidate_CV.pdf` and then blocked Submit
  over "CV / Resume". A screenshot of the live page settled it in one look --
  photo, covering letter and CV all attached, both consents ticked, SEND
  APPLICATION waiting.
* the log said `ordered field fill: filled=1` and `FORM-COVERAGE clean`, which
  reads like a finished form. The page was a route chooser that had not asked
  a single question yet.

So before deciding what is wrong, LOOK: `page.screenshot(full_page=True)` and
read it, or read the live control values. The log narrows down where to look;
it is not evidence about what the employer's page contains.

### Driving a live form by hand

Three mechanics matter when working a real page, all measured on Workday:

* Assigning `.value` and dispatching `input` does NOT reach a React-controlled
  form. The values appear in the DOM and the site's own validation still
  reports the field as empty. Real keystrokes work, and so does Playwright's
  `fill()`, which the engine already uses.
* A prompt option commits on a full pointer sequence
  (`pointerdown → mousedown → pointerup → mouseup → click`) or a trusted
  click. A bare `element.click()` does nothing, and neither does
  ArrowDown+Enter.
* **React does not flush in the click's tick.** The Ashby Yes button worked on
  the first try and the check that ran immediately after it read
  `aria-pressed="false"` -- the state arrived a frame later. Every verification
  of a click on a React form must await a timeout plus a `requestAnimationFrame`
  before it believes what the DOM says, or a working click is reported as a
  failure and something more forceful gets tried on top of it.

## Observability (`app/obs/`)

Shared infrastructure, on the same footing as `app/browser.py` and `app/country_pay.py`: both engines import it, and it holds no engine-specific logic. Import it relatively (`from ... import obs`), never as `from app import obs`, outside the root entry points.

Each of the five entry points calls `obs.setup("<engine>")` as the first statement in `main()`, which installs UTF-8 streams, opens `data/logs/<engine>/<run_id>.jsonl`, tees stdout/stderr into it, and registers an `atexit` + `excepthook` so a killed run still writes its summary.

The `obs` API, the `tools/logs.py` commands and the full catalogue of emitted
events -- Easy Apply lifecycle and external ATS -- live in
[`docs/observability.md`](docs/observability.md). Read it when instrumenting or
querying a run; the rules that must not be re-broken stayed here.

### Why it exists

`print()` was the only diagnostic channel (652 calls, 216 of them containing Turkish characters) and Windows hands Python a **cp1252** stream whenever stdout is redirected. `python easy_main.py > run.log` therefore died on the first `ı`. No run had ever been captured to a file. Alongside that, 232 `except ...: pass` handlers discarded the evidence of the failures that the `_rescue_*` passes were written to paper over.

### Where a run's wall clock actually goes

`tools/logs.py slow` only ranks what someone remembered to wrap in
`obs.timed`, so it is a map of the instrumented code, not of the run. The two
worst costs found so far were both invisible to it, and both were found by
diffing consecutive record timestamps instead:

* **A provider that is down.** A 429 has always started a shared cooldown, so
  a repeat costs 0.0s. A 5xx or a timeout started nothing, so every field paid
  the whole request again — gemini answered 503 after 18.5s and then after
  another 6.5s in the same run; another run spent 40.5s on one such call.
  `BudgetConfig.provider_outage_cooldown_seconds` (60s) closes that, and
  `ai.provider_outage_cooldown` records each time it fires. Short on purpose:
  5xx is usually transient and the provider deserves another try in the same
  application.
* **Round trips spent being told "no".** `dom.extract_fields.browser` measured
  30 ms while the wall clock after it averaged 1.5 s over 189 extractions.
  The gap was `_extract_shadow_fields`, asking Playwright three questions
  about *every* control on the page to discover that none of them were inside
  a shadow root. It is one `evaluate_all` now, and
  `dom.extract_fields.shadow` / `dom.extract_fields.repair` make the other
  half of an extraction visible.
* **A retry that costs as much as the failure.** The retry budget was counted
  in attempts, which made the slowest failure the most expensive one: gemini
  stalled ~20s before answering 503, its single permitted retry stalled another
  20s, and one field spent 40.5s of a 75s cascade that still had six routes to
  ask. `BudgetConfig.retry_time_budget_seconds` (8s) counts the budget in
  seconds instead -- a 5xx that comes back fast still earns its retry, which is
  what retries are for, and a slow one does not.
* **A dead tab at startup.** `_find_search_page` asks each candidate tab
  "are you the focused one?", a question a live page answers in milliseconds.
  Asked with no bound it inherited Playwright's 30s default -- the run sets its
  own timeout later, on the page this function returns -- so one tab the
  operator had left dying cost 21s before the scanner looked at a single
  advert. The probe is bounded at 1.5s.

The lesson generalises: a per-element `locator.nth(i)` loop is a round trip
per element per call, `extract_fields` is called from 37 places, and none of
it shows up in `slow` unless it is timed. Prefer one `evaluate_all`.

## Salary currency

`app/country_pay.py` is denominated in each country's own currency, which is
right for a bare numeric field and wrong the moment the question names one of
its own. A Poland role asking for a monthly figure "(in EUR)" was answered
7500 -- the PLN policy number, roughly four times the intended ask.

Both engines now call `currency_in_question()` and `convert()` from that
module: `AnswerEngine._country_salary` (Easy Apply) and the
`SALARY_EXPECTATION` branch of `form_agent_v2.policy_action` (external), which
previously had its own USD-only special case. When the named currency cannot
be converted, both **decline to answer** and let the question fall through to
the model or the user. One extra prompt is cheap; misstating the applicant's
terms to a real employer is not.

`EUR_RATES` is policy-grade, not live FX -- it exists to keep a converted
figure in the right order of magnitude. `_EXTRA_CODES` carries currencies with
no rate on purpose, so a question naming one is still *recognised* and
declined rather than answered with a European number.

## Applying to the United States and Canada

`app/country_pay.py` was Europe-only, so a New York role resolved to no country
at all and was quoted `DEFAULT_ANNUAL_SALARY` -- 28000, which an American
employer reads as dollars. Both countries are in the table now, on the same
doctrine as every other entry: deliberately low for their own market, well
above its full-time wage floor. Everything below follows from those two rows,
because both engines and the Shortlist prefill read that one table.

**The aliases carry cities and states**, because an ATS commonly writes
"Austin, TX" or "Toronto, ON" with no country. Four omissions are deliberate:
two-letter state codes (IN, OR, ME and HI are ordinary words), `georgia` (a
country in this same table -- "Atlanta, Georgia, United States" still resolves,
because the longest matching alias wins), `san jose` (San Jose, Costa Rica),
and `london`, which stays with the United Kingdom so London, Ontario ties on
alias length and a tie across two countries declines rather than guesses.

**Hourly pay is answered, daily is still asked.** North American adverts quote
hourly routinely, and both engines used to decline an hourly question outright
-- which on those markets means stopping the run for a number the policy
already fixes. `hourly_from_annual()` is the annual figure over
`FULL_TIME_HOURS_PER_YEAR` (2080), so the hourly and annual answers given to
the same employer cannot disagree. A DAY rate is a contracting construct with
its own market, not a 2080th of a salary, so it keeps falling through to the
applicant.

**A bare "$" is settled by the role's country.** `currency_in_question()` takes
`local_currency`, and both salary callers pass the country's own currency: on a
Toronto form "$" is CAD, and reading it as USD would understate the ask by a
third. `usd`, `us$`, `cad` and `c$` are explicit and are never overridden.

### Two questions that share a vocabulary and have opposite answers

"Are you authorized to work here" is answered **No**. "Do you require a work
permit" is answered **Yes**. Both used to run through the work-authorization
rule, which says No outside Türkiye -- so a need-question told the employer the
applicant needs no sponsorship at all. That answer went to a live Spanish
application and was stored as VERIFIED in `external_local_memory.db`; the row
has been deleted. `_asks_whether_a_permit_is_needed()` (external) and
`AnswerEngine._asks_whether_a_permit_is_needed()` (Easy Apply) now split them
by verb: require/need + permit/visa/sponsorship is a sponsorship question. The
noun list deliberately excludes "support", or an IT Support role would match it
in any sentence.

The same wordings were added to both engines' classifiers, because an American
form rarely says "authorized to work": it asks whether you are *entitled* to
work, or whether you are a *citizen or permanent resident*. And a legal-status
question is no longer filed as a *skill* answer -- `ad` is an Active Directory
alias matched as a bare substring, so every question containing the word
"Canada" was being remembered under a skill key, losing the per-country scope a
legal answer must have.

### EEO, veteran status and the Section 503 disability form

They are on nearly every American application, and their non-disclosure option
is almost never worded "Prefer not to say": Greenhouse writes "I don't wish to
answer", the federal disability form writes "I do not want to answer", Workday
writes "I do not wish to self-identify". None of those matched, so a REQUIRED
demographic had no answer and stopped the run on a question that exists
precisely so it can be declined. Both engines now take the offered decline
option; a required demographic with no such option is still handed to a human,
and an optional one is still skipped.

### Dates

`_format_birth_date_for_field()` reads the format hint from the LABEL as well
as the placeholder, because an American form usually writes it in the label --
"Date of Birth (MM/DD/YYYY)" -- and leaves the input bare. With no hint at all
the role's country decides, month-first for those two countries only. A native
date input still gets ISO.

### Country tables, plural

There are now three, and they are separate on purpose:

| Table | Used for | Matching |
|---|---|---|
| `app/country_pay.py` `COUNTRY_ALIASES` | pay policy, both engines | whole-word, longest alias wins, ties decline |
| `app/external/local_engine/profile.py` `COUNTRY_ALIASES` | the SCOPE a learned answer is filed under | bare substring, so `us` would match Belarus |
| `app/resume_selector.py` `NO_PHOTO_ALIASES` | reporting only; the CV rule is the advert's language | whole-word |

A missing country in the second one is not merely a lookup miss: every
unrecognised location shares the single bucket `unknown`, and a
work-authorization answer learned for one country would be replayed for
another.

### What was deliberately not changed

`local_fallback._build_runtime` states a one-CV policy -- "every country / ATS
receives the same normal resume, the old International/no-photo branching is
intentionally disabled" -- and `app/resume_selector.py` selects on the advert's
language, not its country. A photo-free CV is the North American norm, but
reversing a documented decision is the applicant's call, not a side effect of
adding two countries. Only the Shortlist autopilot's own
`no_photo_resume_countries` list, whose mechanism is live and config-driven,
was extended.

`app/external/salary_policy.py` remains the Türkiye-vs-flat-Europe prefill
policy it was built to be. Only the two North American countries defer to the
shared table there, because "Europe default" cannot express a New York figure
and a USD question used to return None -- which the autopilot's risk check
turns into a skipped application.

## Which document goes in an upload slot

An upload control is classified into a *slot* -- `resume`, `cover`, `photo`,
`attachment`, `blocked`, `generic` -- and `FormEngine._file_answer` maps that
slot to a file. Two rules keep the wrong document out of a real application.

**A control with no accessible name is described by the step it is on.**
`_page_document_slot()` reads only the URL tail and the main heading, and the
heading must *ask* for a document (`_DOCUMENT_REQUEST_WORDS`) rather than merely
contain its name -- an ATS renders the job title as its `h1`, so "Senior Photo
Editor" must decide nothing. Body text is excluded on purpose: a multi-step
application keeps the finished steps drawn in its progress bar. That is the
whole bug -- join.com's `/apply/coverLetter` shows "CV / Resume" from the
stepper, `_repair_extracted_label` named the bare dropzone after it, and the
applicant's CV was submitted as their cover letter, twice, to two employers.

**Only a non-CV step overrides.** The CV is already the fallback for an
ambiguous control, so a CV step needs no help and must never pull another
document into its place. An `aria-label` / `<label for>` / `aria-labelledby` on
the control still wins over the step -- but nothing wider, or the same
surrounding text would defeat the fix.

The override happens inside `_file_slot`, not at the point of upload, so the
upload receipt, the operation key and the file actually sent cannot disagree
about what a control is. `_file_slot_from_label` is the old label-only pass.
The three proactive CV uploaders (`try_resume_upload_via_button`,
`_rescue_resume_upload_widgets`, `_rescue_shadow_resume_upload`) each accept an
unlabelled input as the CV slot, so each returns early on a foreign step.

When a slot ends up with no file to give it, nothing is uploaded. `python
tools/logs.py` records an override as `file.slot_overridden`.

### The shape the control will take

A slot decides WHICH document goes in; `accept` decides what shape it may
arrive in. join.com's cover-letter dropzone declares `accept=".pdf"` and the
applicant's letters ship as `.docx`, so the upload was refused, the operation
was deferred as an optional field the engine could not satisfy, and two
applications went to two employers with no cover letter at all. The refusal was
recorded and nothing else happened.

`accept` is now extracted with the control (`DetectedField.accept`) and
`_file_answer` finishes by asking `_document_in_accepted_format` for the same
document in a shape this control takes. When only PDF is on offer,
`pdf_writer.text_to_pdf` renders the letter's own text to one -- no new
dependency, one of the standard fourteen fonts, and a `/Differences` encoding
so the applicant's name keeps its Turkish letters instead of being folded to
`Yigit`. The rendering is cached in `data/converted_uploads/` under the
source's mtime, so a letter is rendered once and reused.

Two limits are deliberate. Only PDF is synthesised, because it is the one
format every ATS takes and the only one this renderer produces faithfully; if
the control accepts neither the document nor PDF, nothing is uploaded and
`file.format_unsupported` says so. And the decision happens while the ANSWER is
being chosen, not at the point of upload, for the same reason the slot override
does: the receipt, the operation key and the file actually sent must all name
the same file, or the verification pass hunts the page for a filename it never
sent.

`python tools/logs.py` records a conversion as `file.rendered_as_pdf`.

## When the form agent goes quiet

`RecoveryCoordinator.resolve_field_action` asks up to eight routes about one
field. A live run reached an optional German free-text box, spent `fast`,
`heavy` and `gemini` on it, printed nothing but their three `[AI-PAYLOAD]`
lines, and had to be killed by hand. Four separate defects produced that one
symptom, and each is guarded now.

**`status` is not always there.** Only gpt-oss and Gemini enforce the strict
schema; every other route answers in plain JSON mode, as does gpt-oss itself
after a `json_validate_failed` relaxed retry. Those responses routinely omit
`status`, and `if status != "planned": continue` discarded them *without a log
line*. The status is now read from `action`, which is what the executor needs,
and any response with neither is logged as `unusable response`.

**A textarea needs room for a paragraph.** The 400-token ceiling was measured
against "a real single-field answer measures ~180 characters", which is true of
a select and false of "tell us about yourself": the model runs out mid-string,
gpt-oss answers HTTP 400 against its own schema and a JSON-mode route returns a
truncated object. `textarea`/`contenteditable` fields get 1100.

**The cascade has a wall clock.** urllib's timeout is per socket read, not a
deadline for the call, so a slow route is unbounded and eight of them in
sequence is a run that looks dead with the form still on screen.
`_FORM_AGENT_CASCADE_BUDGET_SECONDS` stops the field instead. Every attempt now
logs its role *before* the HTTP call and its elapsed time after, so a route
that never returns is named rather than leaving a silent gap.

**A plan below its confidence gate beats a manual stop.** It already passed the
intent lock, action compatibility, the exact visible-option match and the
semantic firewall, and the live DOM verifies whatever is typed. The best such
plan is kept and returned as `ai:<role>:below_gate` once every route is spent.

Compaction is also honest now. A textarea ships the whole CV and the whole job
description as professional evidence (`form_context._evidence_context`), and
bounding each branch turned 9,191 chars into 8,559 while the log still claimed
`oversized -> compacted`. `compact_form_payload_for_provider` sheds until it is
under `_FORM_PAYLOAD_COMPACT_TARGET_CHARS`, in order of how much an omission
can change *this* field's answer: job description first, the applicant's own
history next, exact facts last. The current control's option strings are never
trimmed -- a select value has to match one of them exactly.

## Gmail triage (`app/mailbox/`)

The third engine. `easy_main.py` and `external_main.py` send applications out;
`mail_main.py` reads what comes back and answers one question: *which of these
costs me something if I do not open it today.* Its own store
(`data/mail_triage.db`), its own logs (`data/logs/mail/`), no browser, no
answer engine, no contact with either apply database.

### Why IMAP and not the Gmail API

The Gmail API needs `google-api-python-client` plus `google-auth` in a project
whose entire dependency list is Playwright, and a Google Cloud project with an
OAuth consent screen. While that screen is in *Testing* status Google expires
the refresh token every seven days, so a tool meant to be run each morning
would break weekly, each time needing a browser consent round-trip. `imaplib`
is already installed and an app password does not expire. Setup is
`tools/setup_gmail.ps1`, which writes `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD`
to the user environment exactly as `setup_gemini_key.ps1` does for its key.

**The mailbox is never modified.** Folders are selected `readonly=True` and
every fetch uses `BODY.PEEK[]`, so triaging a mail does not set `\Seen` on it.
That is not politeness: the report's whole job is to say what is unread, and a
fetch that marked mail read would consume the signal it measures.

### Rules first, model second

`rules.analyze()` is free, offline and deterministic, and it decides every
mail. `ai_review` is then asked only about the residue. Three things are
settled without a model and must stay that way:

| Case | Why it never reaches the model |
|---|---|
| a parsed `text/calendar` part | a `DTSTART` is a fact; urgency must not depend on a provider being reachable |
| `List-Unsubscribe` + a no-reply sender + alert wording | already decided noise, and this mailbox is mostly this |
| a decisive rejection phrase | the only possible action is "none", and there are a great many of them |

Everything else in `[_REVIEW_FLOOR, 100]` gets a call. There is deliberately
no upper cut-off: the first version stopped at 94 and so withheld the model
from exactly the mail the user most needs summarised — an interview request
scoring 100 printed a raw German snippet while a mail scoring 60 got a clean
Turkish sentence. `merge()` bounds what a response may do (`_MAX_LIFT` on the
score, confidence ≥ 0.6 to recategorise, dates over a year out discarded), so
a high score buys a *better explanation*, never a reordering.

Calendar invites therefore build their own one-line summary in `rules.analyze`
from the VEVENT, because the mail that leads the report cannot be the one
entry showing a raw snippet.

### Scores are a priority order, not a confidence

100 is "you are about to miss something". The bands that matter:

- **100** — a meeting inside 24h, or one already past that was never opened
- **95–97** — an invite within three days; a deadline inside three days
- **85–94** — an interview request, an offer, an assessment
- **≤ 25** — rejections, capped by `_REJECTION_CEILING` whatever else they say

That last cap is a fix, not a preference: a rejection scored 76 on the first
pass and sat above open applications in the report. The vote weight stays high
so a decisive rejection phrase still beats a stray "please confirm"; only the
score is capped.

### The missed meeting

The feature the tool exists for. A calendar mail is re-checked on every later
run via `flags()` — a FLAGS-only fetch, no bodies — and once its time is past
while the mail is still unread it is reported as `KACIRILMIS`, with
`mail.meeting_missed` at WARNING in the log. It is not new mail, so nothing
else would ever surface it again.

`app/mailbox/timezones.py` exists for the same reason: `zoneinfo` is stdlib
but the IANA database is not on Windows, so `ZoneInfo("Europe/Amsterdam")`
raises here. It tries `zoneinfo` first and falls back to the EU and US DST
*rules* (not a date table, which would expire). An invite at 14:00 Amsterdam
read as 14:00 Istanbul is an hour late.

### What the first real mailbox changed

713 mails in a fortnight, and every defect below survived a green test suite
because a fixture cannot be surprising. Each is now pinned by a test named
after the mail that produced it.

**Silence reads as a hang.** The first run fetched 400 bodies and made AI
calls without printing a line, and was reported as stuck. It was working.
Fetch and triage now interleave in chunks of 20 and each chunk prints what it
found, so the terminal moves. `MailTriage` takes a `progress` callable rather
than printing directly, so the engine stays testable.

**A keyword must be a whole word.** `_hit` used `in`. The German "termin"
lives inside the English "determine", so an OpenRouter welcome mail was filed
as an interview request; bare "visa" matched a LinkedIn bulletin sponsored by
the card company and scored it 80. Every table is now one compiled
alternation with `` anchors, and "visa" was replaced by the phrases that
actually name a request ("visa sponsorship", "work visa").

**`response("UIDVALIDITY")` never returns "OK".** imaplib returns
`(code, [data])` -- the code that was asked for. Testing for `"OK"` left
`uid_validity` at 0 on every run. Stable enough to look right, and it would
have started skipping new mail the day Gmail reset the folder.

**List-Unsubscribe is two questions, not one.** *Is this link credible as an
appointment?* tolerates the header, because an ATS sends real invitations
through the same bulk plumbing as everything else. *Did a person write to
me?* does not tolerate it at all -- that was the vote marketing kept winning,
with `temu@` and `welcome@openrouter.ai` scoring 67 as RECRUITER. Kariyer.net's
webinar advert, a Zoom link plus a date, scored 96 and sat one line below a
real confirmed interview.

**Boilerplate contains invitation words.** "We have received your application
and will schedule a call if there is a fit" put two ATS auto-replies at 92 as
interview requests. A real invitation carries a link or a calendar part.

**A rejection can carry an instruction.** "We regret to inform you... please
confirm your details are up to date" scored 86 as ISLEM GEREKIYOR, because
ACTION's vote weight beat REJECTION's. The vocabulary is now split: decisive
phrases outrank ACTION, while suggestive ones (`REJECTION_HINTS` -- "other
candidates", "maalesef") lose to it, since "we are also speaking with other
candidates this week" is not a refusal.

**A ceiling is only a ceiling if nothing is added after it.** The caps ran
before the unread bonus, so a newsletter capped at 25 came out at 31. Caps
are collected into one `ceiling` and applied last.

**Content-Type lies.** jobhound.mt shipped an HTML document inside
`text/plain` and micro1.ai opened with a bare `<div style=...>`, so the report
printed markup where a sentence belongs. `_looks_like_markup` reads the bytes:
starting with a tag is the signal, with a density check as a second route.

**One thread should appear once.** micro1.ai sent two subjects eight times
between them, and eight of the top twenty entries were those two messages.
`collapse_duplicates` folds by sender plus subject with reply prefixes,
punctuation and digits stripped, and prints "+N ayni konuda daha".

### When the provider runs out

Groq answered the second call of the first run with `rate_limit_exceeded`.
Two rules came out of it. The reviewer switches to the `fast` route once --
Groq meters each model separately, so an exhausted heavy model says nothing
about the other -- and after `_RATE_LIMIT_GIVE_UP` refusals it stops asking
and the report says so plainly rather than leaving the summaries to dry up
unexplained.

More important: a mail that deserved a summary and did not get one is stored
with `ai_pending=1`, and `known_uids` excludes those. A later run re-reads it.
Without that, the first rate-limited run would file hundreds of mails as
"already seen" and they would never be summarised at all. The flag is only set
when the model was genuinely expected to answer, so a machine with no API key
does not re-download its inbox forever.

### The window

`python -m app.mailbox.gui`, `run_mail_gui.bat`, or *Gelen Kutusu Triyaji* on
the dashboard. It follows `app/tech_gui.py`: the same dark palette, a worker
thread with a queue the main thread polls, because Tk is not thread-safe.

It exists for the one thing the console report cannot do. The report answers
"what should I look at" and then stops -- it cannot say *why* a mail ranked
where it did, and it cannot take you to the mail. So the table is the ranking,
the panel underneath is the evidence down to the individual rules that fired,
and *Gmail'de ac* opens the real message by `rfc822msgid:`, the only
identifier that survives a mailbox being re-indexed.

It opens on the database with no network at all and goes to Gmail only when
asked. `MailDatabase.recent()` is what it reads.

The window immediately earned itself: seeing the ranking as a list surfaced
three misrankings in the first minute that neither the console report nor 100
tests had shown.

* Microsoft's Turkish terms-of-service update scored **100 as TEKLIF**. The
  offer vocabulary carried the bare word for "contract" in four languages, and
  "Hizmet Sozlesmeniz" is ordinary commerce -- as are German "Angebot" and
  Dutch "aanbod", which head every marketing mail ever sent. An offer of
  employment names the employment.
* Five micro1.ai "your application is incomplete" nags scored **100**, above a
  real confirmed interview. An invite phrase (86) plus "as soon as possible"
  (+10) plus a human sender (+6) simply added past the top of the scale.
* A bootcamp advertisement promising "Mulakat Garantisi" scored 82 as an
  interview request.

The first two produced `_NO_CLOCK_CEILING`. The 95-100 band is documented as
"you are about to miss something", and missing something requires a knowing
*when*: a mail with no `meeting_at`, no `deadline` and no missed meeting is
capped at 94 however its signals stack. Wanting attention is not the same as
having a clock.

### Why the fallback sits below the threshold

`vote("RECRUITER", 40, "human_sender")` is the "nothing matched" branch, and
40 is not a mistake. At 55 it sat exactly on the report's threshold, so every
sender the vocabulary did not recognise became something to look at: on the
real mailbox it produced **104 of the 121 entries above the line** -- Yapi
Kredi and Is Bankasi campaigns, trendyolgo, groq.co, careerjet, all bulk
senders that simply never set `List-Unsubscribe`.

Ignorance is not evidence. A mail with one real positive signal -- a question,
an invitation, a deadline, an action -- still clears 55 on its own. One with
none stays below, where `should_review` still sends it to the model, which may
lift it by up to `_MAX_LIFT`. A real recruiter writing in words this
vocabulary does not know is rescued by the model rather than by a guess in the
rules.

That single change took the mailbox from 121 above the threshold to 59, and
RECRUITER from 71 to 9.

### The 2026-10 rewrite: an order, not a vote

Read against 4236 real mails (60 days, `tools/mail_corpus.py`), the voting
engine had filed 1904 as OTHER and 464 as REVIEW, and the same "Thanks for
applying" receipt landed in six categories depending on which stray word its
footer carried. Three findings drove the rewrite:

* **LinkedIn says what each mail is.** Every link carries the template
  name (`urn:li:page:email_jobs_application_rejected_01`). 603 rejections
  had no rejection wording in their text part at all and were OTHER.
  `sources.linkedin_category` reads the template; no words are involved.
* **A line break is not a sentence break.** Plain-text mail is wrapped at
  ~76 columns; "mit anderen\nBewerbern fortzusetzen" was two sentences and
  neither was a rejection. `evidence.sentences` joins wrapped lines.
* **Receipts are made of hypotheticals.** "If your profile matches we will
  invite you", "to make sure you don't miss our invitation", "if you have
  questions, please reply". `rules._actual` drops conditional and
  do-not-reply sentences before any invitation, test or request is looked
  for; a person writing from their own server keeps them ("if you are
  still interested, please send me an email" is the request).

`rules._decide` asks questions in a fixed order and the first true answer
wins: offer, rejection, invitation, test, nag, regret, request, person,
status, receipt, listing, newsletter, unknown. Categories now say what the
applicant does with the mail: RECEIVED / STATUS / INCOMPLETE / REJECTION are
the application's state, ACCOUNT is the machine's (codes, passwords, consent),
JOB_ALERT and NEWSLETTER are the boards. The model only sees REVIEW and the
mails that ask something (`ai_review.SETTLED`), and may never demote one of
those to a settled category. The window shows the categories as shelves and
`applications.build` folds every employer into one row with its latest stage,
so 1900 receipts are 400 lines of "who has my application".

Result on the same mailbox: REVIEW 464 -> 43, the attention band 121 -> 54
rows over 60 days, and on the live 14-day run 7 mails worth opening out of
1095.

### Running it

```
python -m app.mailbox.gui           pencere (run_mail_gui.bat)
python mail_main.py                 son 14 gunun yeni postalari
python mail_main.py --all           elenenler dahil
python mail_main.py --no-ai         sadece kural motoru, cevrimdisi
python mail_main.py --watch         surekli izle, acil olanda pencere uyarisi
python mail_main.py --check         yapilandirma ve baglanti testi
```

A second run costs one IMAP search: `known_uids(folder, uid_validity)` is
consulted before any body is downloaded, and UIDVALIDITY is part of the key so
a folder reset invalidates the old UIDs rather than silently skipping mail.

## The buttons that move an application forward

`app/external/local_engine/action_words.py` holds one vocabulary, read by
`ats/base.py`'s action patterns, by `join.py`, and by the two injected DOM
scans in `ats/generic.py` and `form_engine.py` -- which take it as an argument
rather than carrying their own copy. Four lists existed before, each drifted
from the others, and a finished ASF application sat on screen in Lisbon asking
for a human because its button read "Seguinte" and no list knew the European
Portuguese Next.

Four vocabularies, not one: `NEXT_WORDS` advances, `SUBMIT_WORDS` sends,
`BACK_WORDS` must never be clicked looking for a way forward, and
`WEAK_FINAL_WORDS` ("Done", "Complete", "Apply") may be clicked LAST but never
prove that a page has a real final button -- reading a modal's "Done" as a
submit sends an unfinished application. `next_regexes()` renders the tuple the
adapters take; `*_alternation()` renders the string the injected scans take.
The node harness is handed the same words Python injects, so a word that stops
reaching the browser fails a test rather than an application.

## Workday

Workday is the strictest form this bot fills and the one that exposed the most
assumptions. All of the below is from one run against Flex's IT Systems
Administrator posting.

**A repeatable section is empty until its "Add" is pressed.** My Experience
renders Work Experience, Education, Languages and Skills as four headings each
with a single bare `Add`. Work Experience was the only one whose expander
walked up from the button to its own heading; Education wanted a button named
"Add education" and Languages wanted an existing language control to anchor
on. `FormEngine._mark_section_add_button()` is that walk, generalised:
`_REPEATABLE_SECTION_WORDS` gives each section the headings it answers to and
the words that prove a button belongs to a different one, so the nearest
heading wins and an ancestor wide enough to hold two sections owns neither.
`tests/js/test_section_add.js` drives it against a stubbed My Experience page.

**"Job Title" is not an honorific.** It contains the word "title", so
`_semantic_profile_kind` answered it "Mr" from the profile's salutation and a
live work-history row was submitted that way. Any title qualified by a job
word is released now, and a card under a Work Experience heading also owns its
Company, Location, City and Description -- PROFILE-FIRST runs before every
planner, so a field it claims never reaches the row logic that has the real
answer.

**"Have you previously worked at <company>?"** matched none of the four
wordings the classifier knew and went to a model, which answered Yes.
`FORMER_EMPLOYEE` is answered from the applicant's own record now: a company
absent from the work history is a No, and a company that IS there is not
answered automatically in either direction. The worker-id and company-email
boxes Workday opens underneath are `FORMER_EMPLOYEE_DETAIL` -- skipped when
optional, "N/A" when required -- and `refers_to_prior_employment()` is public
because the profile firewall has to consult it too, or the personal email is
already in the box by the time any planner runs.

**A multiselect commits what you pick, not what you type.** "Type to Add
Skills" matched no intent, so the suggestion-commit path never ran: the engine
typed "Microsoft 365", picked nothing, and the widget still read "0 items
selected" -- Workday's own words, which is why that string is nowhere in this
codebase. `_text_autocomplete_expected` now also accepts a control that
ADVERTISES a popup (`aria-autocomplete`, `aria-haspopup`, `role=combobox`, a
multiselect container) whatever its label says, and `_dropdown_choice_committed`
accepts the chip beside the input as the receipt.

**Dates.** A Workday education card asks "From (YYYY)" and an employment card
asks "From (MM/YYYY)"; both belonged to no section, because the matcher knew
only "From MM/YYYY". `_row_date_role()` strips the format hint and reads the
role, and `_format_history_date_for_field()` reshapes the stored value -- the
CV rows are written "April 2025" and "01/01/2020", neither of which passes
those validators.

### Two pages of it are written out by hand

`workday_my_info.py` and `workday_my_experience.py` answer My Information and
My Experience control by control, by the id Workday itself puts on each one.
That is deliberate and it is NOT a template for other sites: on those two
pages a label is not evidence. Immediately after Apply Manually the
`label[for]` relations are not drawn, and the shared extractor named
`phoneNumber--phoneType`, `phoneNumber--countryPhoneCode` and
`phoneNumber--phoneNumber` all "Phone Number" -- so every receipt landed on
one question and the applicant's phone number was submitted as
"Türkiye (+90)" until the site refused it.

**Every other step belongs to the generic engine.** Application Questions is
a different set of questions at every company, so it is answered the way this
bot answers anything: policy for the legal questions that have documented
answers, the model for the employer's own. `WorkdayAdapter` recognises only
those two pages -- by a signature that must survive an EMPTY section, since
Work Experience has no `workExperience-*` control until its "Add" is pressed
-- and returns for everything else. It waits up to 4s for the step to render
before deciding, because Workday paints in pieces and a hook that fires too
early hands My Information to the shared pass.

What each page taught, and what must not be re-broken:

| Control | What it really is |
|---|---|
| a date | TWO spinbuttons painted at zero size; focus them, then type |
| Field of Study | not a filter and not Enter-committable; scroll the virtualised list and click the row |
| the Language list | 86 rows; "Turkish" sits past the fortieth |
| "Add Another" | three share one automation id; the section is the nearest heading above |
| Overall Result (GPA) | absent from the record, so it is CLEARED, never invented |
| Phone Extension, preferred name | cleared AND claimed -- silence is not a decision |

**A question that is not on the page cannot be missing.** "Have you previously
worked for <company>?" is conditional. Requiring it unconditionally withheld
Next on a complete page, and the generic loop then went hunting for a forward
control and opened the header's language menu.

**The whole header is furniture and is sealed.** `backToJobPosting`, the
language selector, Sign In, the nav items: pointer-events plus a
capture-phase listener, re-applied by a MutationObserver because React
replaces the header on every step. Four consecutive runs filled the form
correctly and then left for the job posting.

**The page after a Next is still ours, and the step before is not.** Returning
after pressing Next gave the shared pass one round on My Experience, where it
wrote the applicant's SURNAME into "School or University" and invented a GPA.
And `data-eaa-field` restarts at e0 on every page, so a field held from the
previous step still RESOLVES here -- to whatever is now first. That is how My
Information's "Country" came to be answered against Application Questions'
opening Yes/No dropdown.

**Workday says "Congratulations! We've Received Your Application!"** on a URL
carrying a `Job_Application_ID`. No earlier wording matched it, so a submitted
application read as an unfinished one. The optional "Create Account" form
under it is never filled.

## SuccessFactors, measured on a live TELUS application

`career17.sapsf.com` is where SuccessFactors serves applicants, and the string
"successfactors" appears nowhere in it. Five places matched only the long
form, so the tab gate answered `no-positive-application-evidence` and refused
the page before any adapter saw it. The regional domains are `sapsf.eu` and
`sapsf.cn`.

**Its consent is a link, not a checkbox.** `<a id="dataPrivacyId"
role="button" onclick="validateAndOpenDpcsDialog(true)">` opens a dialog whose
content is `div.dpcs2DialogContent`, inside `div.fd-dialog__content` -- which
carries NO `role="dialog"` and no `aria-modal`. Its buttons are Accept /
Decline / Print. Four things about it cost a run each:

* **The page's own form wrapper is `class="modal"`** and mentions privacy,
  because the consent link is inside it. Anything that asks "is a modal-ish
  container visible whose text is legal?" is satisfied by the FORM.
* **A 14,918-character privacy statement mentions marketing** -- twice, that
  it may "send you custom job alerts". A marketing veto over the whole body
  rejects the legal dialog it exists to accept.
* **The receipt is a sentence, not a field.** Accepting writes "Data privacy
  statement has been accepted." beside the link. The hidden `fbclc_dpcsId`
  holds the statement id (241) before AND after, so it proves nothing.
* **It will not open until the form is valid.** The site's own source says so:
  `if(!validateCountry()) { checkforMandatory("fbclc_country", ...) }`.
  Clicking it early reveals "TELUS Data Privacy Statement is required" and
  opens nothing -- which is "fill the form first", not a broken opener.

**A picklist is not a select.** "Province / State" is
`<input role="combobox" aria-owns="103:_listSelect" placeholder="No Selection"
class="rcmpaginatedselectinput">` with a companion `102:_selectButton`.
Clicking either fires `juic.fire("102:","_click")` and BUILDS
`ul#103:_listSelect` (`role="listbox"`, `li role="option"`); the list does not
exist until then, so nothing can read its options first. `_discover_live_options`
does handle it -- measured returning `['No Selection', 'Turkey']`.

**And that list is the evidence.** Province / State on this tenant offers only
"No Selection" and "Turkey": the label says province, the list says country.
The engine held the applicant's state ("Istanbul"), could not place it, and
typed it in anyway -- the box read `undefinedIstanbul` on a real employer's
form. An address is a ladder (district, city, state, country) and a location
list that cannot express one rung is usually asking for another; answering
from the OPTIONS rather than from the profile value is the open work here.

## Answers that would be untrue

Some wrong answers cost an application. These cost the applicant's word, so
they are guarded separately and none of them may be reached by similarity.

**A bare Yes/No never matches a sentence that merely contains it.** An
Austrian form offered "EU citizen - no need to for work permit / Work permit
for Austria available / Work permit required", the policy answered "No", and
`find_option` scored that "No" at 0.72 against the first row -- the word
sitting inside "no need". The application went out claiming EU citizenship.
`find_option` now accepts, for a bare boolean, only an option that IS boolean
(`Yes/No`, `Ja/Nein`, `Evet/Hayır`) or one that OPENS with it ("No, I do not
have a disability"). Nothing else: a list of statuses is a different question,
and the caller has to answer it with its own vocabulary.

**A status list is answered by naming the status.** WORK_AUTHORIZATION carries
the permit-required wordings alongside the sponsorship ones, and
`_claims_free_movement()` vetoes any row asserting EU/EEA/Swiss citizenship,
permanent residence or "no permit needed" -- however it was matched, and
whatever else fails as a result. Declining sends the question to the model or
the applicant; picking the only row on offer would lie.

**Legal statements are never inherited.** Workday keeps an application draft
server-side, so "Have you previously worked at Flex?" came back from a later
run already selected Yes -- answered by a model before the policy existed --
and `answered=true` meant nothing re-examined it. `_should_correct_prefilled`
now covers WORK_AUTHORIZATION, VISA_SPONSORSHIP, FORMER_EMPLOYEE,
FORMER_EMPLOYEE_DETAIL and CURRENT_TARGET_EMPLOYEE: a prefilled value that
contradicts the policy is corrected, not trusted.

**A language level is placed on the scale, never above it.** "Level of English:
Native / Professional fluency / Advance / Basic Knowledge" is not a yes/no
question, so the yes/no matcher found nothing, five providers were spent and
the field stayed empty. `_language_level_option()` maps the documented level
onto whatever rungs the form offers and searches DOWNWARDS from it -- claiming
"Native" for a C1 speaker is a false statement, so an unplaceable level
declines instead.

## A value is only trusted from the control it belongs to

`data-eaa-field` is stamped on the node extraction saw. A framework rerender
throws that node away, and the marker can end up somewhere else: on a live
Workday form the First Name input was replaced, the live-value probe read the
preferred-name control instead, and the engine logged "already written
correctly" for a box the form then rejected as empty -- twice, for Given Name
and Family Name.

The probe reports the identity of whatever it read (aria-label, `label[for]`,
placeholder, name, automation id). `_live_state_is_this_field()` compares it
with the field being verified: same profile semantic, or a shared distinctive
word, or no identity at all, all pass. A positive contradiction does not, and
the value is discarded rather than believed.

The other half of the same problem: a control that vanishes is not a control
that is gone. `_relocate_field()` re-extracts and matches by fingerprint, then
operation identity, then label+kind -- the same ladder the ordered cursor
already used. onlyfy rebuilds its notice-period radio group on every click,
and the retry used to report "the field vanished from the DOM" and stop the
run on a question the next pass answered on its first try.

## Decoy actions

Workday's apply screen has three doors and one of them opens without an
account:

| Autofill with Resume | uploads the CV, then asks to sign in |
| Use My Last Application | requires an existing account |
| Apply Manually | the form |

The generic matcher took whichever came first, landed on the second, hit the
sign-in wall, and the page supervisor then answered "Back to Job Posting" --
which returns to the posting, where Apply is clicked again. One run went round
that loop three times in ninety seconds without filling a field.

`DECOY_ACTION_WORDS` in `action_words.py` is the shared veto: the adapters'
exclude tuple, the injected scan's `badRx` and `find_supervisor_target_fast`
all read it. `WorkdayAdapter.before_step()` -- a hook the generic loop calls
before deciding what a step is -- takes Apply Manually whenever the three-door
screen is showing.

## What a control's shape rules out

Two firewall rules that no label can override:

* A **checkbox** never receives a text fact. "I have a preferred name" was
  filled with "Yigit", which ticked it and opened a preferred-name section
  nobody had asked for.
* A **"Phone Number"** whose options are Mobile / Telephone / VoIP is a device
  type, not a number. The engine tried to select 5301234566 among them and
  stopped the run for manual intervention on a field whose answer is one word.

## A checkbox the page never means you to click

Ashby asks "Are you willing to work from the required location?" with two
`<button aria-pressed data-option="yes|no">` and a `display:none` checkbox
holding the value. The engine clicked the checkbox, Playwright answered
`Element is not visible`, and the run stopped -- `force=True` cannot help,
because an element with no box has no point to click.

`_toggle_surrogate_checkbox` looks for what the page shows INSTEAD, in the
order a person would find it: the control's own `<label for>`, then a boolean
button in the same wrapper, then -- only when there is nothing visible at all
-- the native `checked` setter with bubbled events.

The middle step is fenced twice. Only an exact boolean word matches, so a
"Save" button beside a consent box is never pressed on the applicant's behalf.
And if the wrapper HAS boolean buttons and the right one did not take, the
attempt fails instead of falling through to the setter: forcing the hidden
input there would record an answer the form never received.

## What a control is, and what it already holds

Four failures from one evening of live pages, all of the same family: the
engine read the QUESTION and not the CONTROL, or read a placeholder as an
answer.

**The widget says what a control is.** Ashby asks "When can you start a new
role" through a react-datepicker whose input is a plain `type=text`. No date
word appears anywhere in the question, so the field was classified text,
received the profile's own "Immediately", and the picker discarded it. Its own
class and its wrapper (`react-datepicker-wrapper`,
`ashby-application-form-input-date`) say date, and typing an ISO date into it
works -- measured live, `2026-09-10` was accepted and re-rendered as the
site's own `09/10/2026` with `checkValidity()` true. `looksLikeDateWidget` in
`extract_fields.js` reads the placeholder and the class chain;
`START_AVAILABILITY` then answers a date control with a date (today plus the
documented notice period, zero for someone immediately available) and a text
box with the words.

**A control answers in ITS OWN format, and that is not a failure.** Two
verifiers rejected values they had just written successfully:

* the date above, re-rendered `09/03/2026` against an expected `2026-09-03`.
  `_same_calendar_date()` compares days, not strings, and accepts BOTH
  readings of an ambiguous `09/03/2026` -- this is confirming a value we wrote,
  not deciding one. An unstated component is a wildcard, so `09/2026` still
  confirms a day in September 2026.
* the Location typeahead, asked for "Istanbul" and committed
  "Istanbul, Türkiye". A committed choice whose first COMMA-separated segment
  is the requested value is the same answer. Comma only: a dash separates the
  clauses of a sentence-like option ("EU citizen - no need to for work
  permit"), and loosening that is how an application claims a status the
  applicant does not hold.

**A placeholder option is not a value.** SuccessFactors' residence select
reports its selected option's text, and that text was "- Bitte auswählen -".
The `placeholderRx` vocabulary had `auswahlen` but the test ran on raw text,
so the accented word did not match and a required country the engine had
never touched looked filled. The test folds diacritics now, in
`extract_fields.js` and in the account inventory both.

**An address only lives in a typed field.** SuccessFactors names its marketing
checkbox `fbclc_emailEnabled`, whose value is `on`. Collecting "email fields"
by hint alone gave three addresses -- two identical and `on` -- and the run
reported an email-confirmation mismatch on a form whose two addresses agreed.

**An open invitation is not the neighbour's question.** Ashby's last box reads
"Aditional Information / Please share anything else you want us to know" and
sits under the start-date question. At 21 characters its own label falls below
the long-label guard, so context claimed it as `START_AVAILABILITY` and the
word "Immediately" went to a real employer as the applicant's closing remark.
A box that invites anything at all has no policy answer by definition.

## A prompt nobody is going to answer

`recoverable=False` is the raising code saying that trying again cannot help,
and the manual loop ignored it. A German tenant's residence list holds 246
countries and no Türkiye; the run asked for help, waited twenty seconds,
re-read the same 246, and beeped again -- for as long as the operator was away
from the machine. Two rules end that:

* a non-recoverable checkpoint that is not a security challenge is recorded
  and released, never re-analysed. Security challenges are the case where a
  human really does clear it in the browser, and they were already separate.
* an unattended re-analysis is bounded by whether anything CHANGED.
  `_manual_state_signature()` signs the checkpoint plus every live control's
  key, value and validation error; a person typing in the browser moves it, a
  page nobody is touching does not. `manual_idle_rounds_before_skip` (3)
  identical rounds end the job with `job.manual_loop_abandoned`. An explicit
  ENTER always resets the count, because then someone is there.

The same run also proved the honest outcome is cheap: SuccessFactors now ends
in two seconds with one line -- "Kayıt formu profil değerini sunmuyor:
Land/Region des Wohnorts = Türkiye" -- instead of an unbounded loop.

## One word, four questions

"Title" means Mr/Mrs on one form, an academic degree on the next, a job on a
third, and a free-text box beside First Name on a fourth. Infoniqa asks two of
them in a row: a chooser labelled "Title" offering `DI (FH) / Dipl.-Ing. /
Eng. / Mag. (FH) / Mast. / PhD`, and the next one labelled "Master´s degree"
offering `BA / BSc / MSc / MBA` -- a degree list, not a master's question.

Both reached a real employer empty. PROFILE-FIRST runs before every planner,
claimed the first as the honorific, looked for the profile's "Mr" among those
options, did not find it, and skipped the field; the second matched no intent
at all and was left to a model that answered "MSc" for a bachelor's graduate.

**A list is evidence and a label is not.** A chooser keeps the honorific only
while its options are forms of address (`looks_like_salutation_options`);
anything else -- degrees, job titles, a vocabulary nobody here recognises --
is released to the intent planner rather than skipped. Free-text "Title" is
untouched, because with no options to read, the label beside First Name is
the best evidence there is. `looks_like_degree_options` then wins over the
SALUTATION wording, so a German "Titel" offering academic titles is answered
as one; an Austrian list mixing `Herr / Frau / Mag. / Dr. / DI` is still a
salutation, because how to address someone is the question there.

**A degree is answered from the applicant's own record and never above it.**
`degree_option()` prefers the applicant's own abbreviation when the form
offers it (`B.Sc.` -> `BSc`), else the highest offered option at or below the
level actually held (`Eng.` for a B.Sc. engineer). An option combining levels
("BSc, MSc") claims the higher one and is refused; an option the table cannot
read ("GBA (TU)") is never guessed; and a list of only higher degrees
declines, leaving an optional box empty. There is no smallest lie.

The same table answers "Highest education level" (`Bachelor`) and its
national wordings (`Lisans`), which is the same question without the word
title in it.

## Answering a page that is only a door

`applyBy.do` on Infoniqa is a chooser of ROUTES -- "Apply with online
application form / Prefill online application form with CV / Apply with
WhatsApp" -- and says so in its own words: *you can upload your personal
documents after you've filled...*. Its only controls are a CV upload and the
page's language selector, so `substantive_before` was non-empty, its bare
"Apply" was read as a final submit, and the run spent 24s verifying a
submission that had not happened while the real form, two pages of it, was
already on screen behind the wait.

A document is not an answer and neither is a locale switcher. `submit_like`
now needs at least one answer-bearing control on the page before a bare
"Apply" counts as the end of an application; an explicit Submit is untouched,
because a page that says it sends the application still does.

## Evidence of an upload is not always text

Infoniqa reads each attachment back into a text input beside its "SELECT..."
button. `innerText` never contains an input's value, so the resume-required
DOM scan -- which looked for a filename in the surrounding text -- decided
nothing was attached and blocked SEND APPLICATION over "CV / Resume" with the
photo, the covering letter and the CV all visibly in place. The scan reads
nearby input values now, and a native file input holding a file settles it
outright.

Two more from the same form, both of the "the control's own name" family:

* **`aria-label` outranks a guess about the layout.** Everything below the
  direct-label lookup infers the name from where the control sits. Infoniqa's
  two-column table put the "Email (repeated)" input far enough from its own
  cell that geometry matched the FIRST row, and the email confirmation was
  extracted as "Sex*" -- another field's question, which is the one thing a
  label must never be. A positional guess is accepted only while it does not
  contradict the node's own `aria-label`; agreement is either one containing
  the other, which keeps the visible "Email*" and its required asterisk over
  the bare "Email".
* **`class="mandatory"` is an author's required marker.** The asterisk lives
  in a separate table cell, so a control named from its `aria-label` carried
  no marker at all and eleven obliged fields read as optional. A class on the
  CONTROL is unambiguous and needs none of the group scoping the container
  marker does.

**A radio's words are the answer; `value` is transport.** Infoniqa's Sex
radios carry `value="PMPxXPADRSEXxADRSEXIDx0000000001"` and say "male" only in
their `<label for>`, exactly as Workday's carry `value="true"`/`"false"`.
Reading `value` first meant the engine could never confirm the option it had
just clicked, and a correctly answered required field ended the application.

**An optional question the planner DECIDED to leave blank is answered.**
`_deferred_operations` collects both deliberate skips and fields the engine
merely gave up on, and the coverage gate exempted only optional FILE controls
from it -- so two independent routes agreeing to leave a question alone
changed nothing and Next stayed blocked for five rounds on a complete form.
`_resolved_blank_operations` records only the deliberate ones; everything
else still blocks, because nobody decided anything about it.

## The provider cascade

Two changes, both from one field that cost five providers and thirteen
seconds: `_FORM_AGENT_ACTION_SYNONYMS` reads the words models actually use
(`skip` for `skip_optional`, `select`, `type`, `manual`), and
`_OPTIONAL_SKIP_CONSENSUS` accepts an optional-question skip once two
independent routes agree on it. V92 refuses ONE provider's skip because a
visible question is part of the application contract; four in a row is not one
provider's laziness.

### The order is a redundancy order

Five of the shipped routes read one `GROQ_API_KEY` — `fast`, `vision`,
`profile`, `heavy` and `compound`. A single 429 therefore took out positions
one and two of the cascade back to back, and the run reached an independent
account with two rounds already spent. `profile` had it worse: it is the only
role on `PROFILE_SEMANTIC` and had no fallback at all, so one rate limit sent
the entire semantic route to a human.

`cascade.py` is the fix and is the only place the order exists. **No two
CONSECUTIVE routes bill the same account**, so the route after any refusal
belongs to somebody else and answers immediately. That property lives across
two files — the accounts are in `config.py`, the order is in `cascade.py` —
which is precisely why it is a test (`test_provider_redundancy.py`) and not a
comment.

### A fallback that needs a card does not get installed

`config.INDEPENDENT_ROUTES` holds the extra accounts, and **every default in it
is free to obtain and free to call**. That is a constraint, not a preference:
an uninstalled fallback is exactly the manual stop it was supposed to prevent.
It decides the model ids as much as the endpoints, and the first draft got that
wrong in a way worth remembering.

| Route | Account | Free at its default |
|---|---|---|
| `zai` | Z.ai | GLM **Flash** is $0 in and out |
| `nvidia` | NVIDIA NIM | no card, no expiry, ~40 req/min |
| `openrouter` | OpenRouter | the `:free` pool; 50 req/day at $0 balance |
| `qwen` | Alibaba DashScope | new-account quota, **90 days** |

* **Z.ai's flagship is not its free tier.** `glm-5.3` is sold in usage bundles;
  `glm-4.7-flash` is published at zero. Defaulting to the flagship would have
  silently billed the operator for every fallback the bot took, which is a
  worse defect than a weaker answer. `ZAI_MODEL` upgrades it in one line.
* **MiniMax and Moonshot have no free API tier**, whatever their chat products
  offer — MiniMax gives signup credits and then charges, Moonshot requires a $1
  recharge before the first call. Their models are reached through OpenRouter's
  free pool instead: one key rather than two paid accounts.
* **DeepSeek's route was removed.** It was an optional paid fallback behind
  `ENABLE_DEEPSEEK`, and `--fallbacks` found the account answering HTTP 402 —
  configured, dead, and silent about it. Nothing special-cases the vendor:
  `provider.py` still knows `api.deepseek.com` wants `max_tokens`, so binding a
  route to it by hand still works.
* **Only `qwen` expires.** It sits late in the order and nothing depends on it.

Injection is on KEY PRESENCE. The old `ENABLE_DEEPSEEK` gate existed because an
unused route is a dead branch; a route whose key the operator deliberately
installed is not one. `ENABLE_<PREFIX>=0` opts out, and an explicit `routing`
entry in `external_config.json` still wins over everything.

Three details are not decoration:

* **`json_object`, never a strict schema.** Only Groq's GPT-OSS and Gemini
  enforce one; asking anyone else produces a structured-output generation
  error that discards a decision that was already correct.
* **`max_tokens`, not `max_completion_tokens`.** The newer OpenAI name is not
  in these compatibility layers, and a 400 costs the whole route.
* **Every model id is an env override.** `<PREFIX>_MODEL` and
  `<PREFIX>_BASE_URL`. Every vendor here has renamed a model with no notice,
  and a 404 that needs a Python edit is a route that stays dead for a day.

### The cascade is a queue, not a broadcast

`resolve_field_action` returns on the first accepted plan, so a field that is
answered costs exactly ONE provider. A refusal costs its position and only its
position. A route with no key is skipped with no round trip, which is what
makes an eleven-entry list cost nothing on a machine that has four. The worst
case — nobody can answer — is still bounded by
`_FORM_AGENT_CASCADE_BUDGET_SECONDS`, not by the length of the list. All four
properties are pinned in `test_form_agent_cascade.py`.

`python tools/ai_live_smoke.py --fallbacks` measures it on the real machine:
one tiny request per configured route, against the operator's own
`external_config.json`, printing the account each one billed. It runs BEFORE
the Groq guard on purpose — the layer exists for the machine whose Groq key is
exhausted. Two failure modes are invisible offline and both look exactly like
"configured": a key pasted with a trailing space, and a model id the vendor has
since renamed. It found the dead DeepSeek account on its first run.

`tools/setup_ai_keys.ps1` installs the keys the way `setup_gemini_key.ps1`
already did.

### What the two live keys taught

Both defaults I picked from documentation were wrong, and only a real request
said so. Neither failure announces itself: one is an HTTP 410, the other is an
HTTP **200** carrying nothing.

* **A catalogue is not a menu of things that work.** NVIDIA's `/v1/models`
  lists 81 ids. `openai/gpt-oss-120b` -- the obvious pick, since this project
  already validates its prompts against that model -- answers 410, retired.
  `openai/gpt-oss-20b` and `deepseek-v4-pro` both exceed a 45s read;
  `nemotron-nano-3` is 404. `nvidia/nemotron-3-super-120b-a12b` returns valid
  JSON in ~1.9s and is the default because it is the one that answered.
* **GLM thinks by default, and thinking is charged to the answer.** Three of
  five pings to `glm-4.7-flash` came back `finish_reason="length"` with
  `content=""` and the whole 320-token budget spent in `reasoning_content`.
  It also takes `thinking`, not `reasoning_effort`. `build_payload`'s
  capability firewall has a GLM branch now: `ModelConfig.reasoning_effort`
  `"none"` renders as `thinking: {"type": "disabled"}`, and the same call then
  returns `{"ok":true}` with `finish_reason="stop"`. Disabled on both efforts,
  because this route answers ONE field with a short JSON object and a silent
  empty string is worth less than a plain answer.

**A busy free tier is the weather, not a fault.** `--fallbacks` first reported
`NOT redundant` because one route was momentarily overloaded while five
accounts were answering, which is precisely the condition the layer exists to
absorb. It now separates a `transient` failure from a `DEAD` one -- the
provider layer's own `hard` flag -- and only a DEAD route, a bad key or a
retired model id, fails the check. One run caught Z.ai overloaded AND Gemini
429 at the same moment and still had five accounts up.


### Health is measured, not assumed

`tools/ai_health.py` asks every configured route the same five REAL form
questions -- using `resolve_field_action`'s own system prompt and payload shape
-- and grades three things a ping folds into one: did it answer, was it JSON
carrying the keys the executor reads, and **is the answer one this application
could submit**. Two probes are questions where a wrong answer is a false
statement to an employer (the sponsorship Yes/No, the Austrian permit list), so
they are graded against the policy above rather than against "it said
something".

`--big` inflates the evidence to production size, because a latency number
taken on a 700-token probe says nothing about the call that actually costs the
run. `--repeat` separates weather from a broken route.

The first full run (2026-09-04) rewrote the cascade order and found a
production bug:

| route | usable | p50 | note |
|---|---|---|---|
| `cloudflare` llama-3.1-8b | 10/10 | 0.8s | an 8B answering everything correctly |
| `openrouter` minimax-m3:free | 10/10 | 2.5s | 780 of 781 input tokens cached on a repeat |
| `gemini_lite` | 10/10 | 1.9s | |
| `heavy` gpt-oss-120b | 5/5 | 1.1s | the strongest, until its day's tokens ran out |
| `nvidia` nemotron-3-super | 9/10 | 3–10s | correct, latency varies widely |
| `fast` qwen3.6-27b | 6/10 | 0.6s | every miss a Groq limit, never a wrong answer |
| `gemini` | 0/5 | — | daily quota exhausted; two 45s timeouts |
| `zai` glm-4.7-flash | 8/10 | **26.9s** | correct and unusably slow |

**`zai` was removed.** With `thinking` disabled it answers correctly -- the
route was never wrong, it was late: a p50 of 26.9 seconds, individual fields at
37s, two probes timing out outright, against a whole-field budget of 75. A
route that slow is not a fallback, it is a stall with a correct answer at the
end of it. Being free earns a place in the list; being reachable IN TIME is the
rest of the price.

**`cloudflare` was promoted from ninth to fourth.** That is higher than an 8B
model's reputation would put it and exactly where its measurements do: 10/10
correct at a sub-second p50, on the one account here that has never been the
one to run out. It stays behind the three strong routes, because five easy
probes are not evidence that an 8B matches a 120B on a hard field. What they
are evidence of is that when Groq and Google are both exhausted -- the case
this whole layer exists for -- the fastest correct answer available should not
be the ninth thing tried. It keeps the strict confidence gate: promoted on
measured correctness, not yet trusted on its own self-assessment.

**Gemini's timeout is bounded at 20s/25s.** Nothing measured has ever answered
a field later than 12.1s, while its failures were two full 45s waits at
position two. A 429 already returns in 0.3s and costs nothing; the bound is for
the case where the endpoint simply stops answering. `gemini_lite` inherits it,
which it was not doing -- one of the three timeouts was hardcoded, so the lite
route held a field for 45s after the strong one had been cut to 20s.

### A budget belongs next to the endpoint

`runtime.py` sent `1000 if gemini else 700` from one call site and
`1100 if textarea else 800 if gemini else 400` from the other, and both ignored
what each route's config said. Those constants were written when Groq and
Gemini were the only routes there were. Measured consequence at production
payload size: `nvidia/nemotron-3-super` writes ~600 tokens of
`reasoning_content`, so at 700 the free-text answer came back `out=700`,
`finish=length` and a truncated object -- an HTTP 200 the parser can only
report as invalid, on the most expensive field type to reach. With its
configured 1100 the same probe spends 906 tokens and returns a usable answer.

`completion_budget(model, baseline)` makes those constants FLOORS, never caps.

### What Groq's rate limit actually is

The belief this codebase carried -- that Groq charges the REQUESTED
`max_tokens` against an 8000 tokens-per-minute limit, so a generous ceiling
costs throughput unused -- is wrong on both halves, and a tight ceiling was
costing answers for nothing. Measured against the live account:

* **It bills actual usage.** One call asking for `max_tokens: 6000` and
  emitting 202 cost **214 tokens** of budget.
* **The binding limit is per-model TOKENS PER DAY, not TPM.** The 429 names it:
  `on tokens per day (TPD): Limit 200000, Used 199936, Requested 1064`. The
  `x-ratelimit-remaining-tokens: 8000` header refers to the minute bucket,
  which refills in under a second and is almost never what refuses a request.
* **`Requested` is admission control, not a charge.** It is
  input + `max_tokens`, and it must still fit in what remains of the DAY. So a
  ceiling is worth keeping modest at the margin -- and not worth truncating an
  answer for, which is what 400 was doing: a live probe measured gpt-oss
  emitting 391 completion tokens on an ordinary select, nine short of the cap.

Groq requests must carry a `User-Agent`. Without one the same key answers HTTP
**403**, which reads exactly like a bad key; `DEFAULT_USER_AGENT` is why the
engine never sees it and a hand-rolled `urllib` probe does.

Two Groq models means two 200k/day buckets. At the sizes measured below that is
roughly 300 option-type fields per model per day, and about 100 free-text ones.

### The payload is already the cheap part

`field_evidence` selects evidence per intent rather than shipping everything,
and it earns its place:

| field | raw payload | after selection |
|---|---|---|
| work authorization, big CV | 7,860 ch | **430 ch** (~107 tokens) |
| free text, big CV | 7,823 ch | 6,065 ch (~1,516 tokens) |

A legal-status question does not need the CV and does not get it. A motivation
question does. So the remaining cost is intrinsic: a free-text field is roughly
fourteen times the tokens of a select, which is the real reason
`PROFESSIONAL_TEXT_CASCADE_ROLES` exists and leads with different routes.

The one thing left to protect is the cache prefix. The payload puts the stable
evidence first *deliberately* -- host, ats, job, applicant, known_facts, then
the question -- and it works: OpenRouter reported 780 of 781 input tokens
cached on a repeat. Any edit that moves the question earlier silently multiplies
the cost of every field after the first.

### The prompts live in one module now

`ai/form_contract.py` holds the three production system prompts, and
`tools/ai_health.py` imports the same field prompt production sends -- a health
check against a copy measures the copy. They are ~40-51% shorter than the
inline versions they replaced, which was checked rather than assumed: 60 live
A/B calls across five routes on the six question types the deleted sentences
named (notice period, availability, work style, why-this-company, behavioural,
strengths) produced **no refusal under either prompt**, and the short one was
marginally better -- `nvidia` returned two empty answers under the long prompt
and real ones under the short, because a reasoning model charges its thinking
to the same budget as its answer.

`compact_json` preserves insertion order on purpose: the cache prefix rule
above depends on it.

### What a rate limit looks like when the layer is working

A `--big` run caught Groq rate-limited on BOTH its models and Google 429 at the
same moment. `openrouter`, `gemini_lite` and `cloudflare` answered every probe.
That is the whole feature in one screen: two accounts down, three others
carrying the form.


## An open modal owns the page

reteinformaticalavoro.it answers "Candidati Subito" with a Bootstrap `.modal`
holding one control: a transparent `<input type=file>` laid over "Carica il tuo
Cv". The site parses the CV, then swaps to a second modal holding the form.
Every layer of the engine read "the page" as the whole document:

- the census counted nothing in the dialog (`visible()` rejects an opacity-0
  file input), so the step was not a form;
- the supervisor was shown the advert's actions, with the dialog as a
  160-character footnote, and answered landing / click_apply;
- the entry scan chose "Candidati Subito" BEHIND the backdrop. Playwright waited
  8 s for a click the overlay intercepted, and the forced retry clicked the
  point -- the backdrop, which dismisses a Bootstrap modal. The next step
  opened it again. Loop, until the operator stopped it;
- the upload control was labelled "Remote working: Parziale", a tag on the
  advert that sits beside the dialog on screen.

**One owner.** `__EAA.surface()` (`js/deep_dom.js`) returns the open modal or
null, by hit-testing a 7x5 grid over the viewport. A point is covered when the
first element up from the hit that spans the viewport lives in a fixed layer.
Two shapes are modal: a covering wrapper that holds the dialog and says it is
one (role, aria-modal, `<dialog>`, a modal-ish class on it or on the path from
the hit) -- Bootstrap, MUI Dialog, react-modal, SweetAlert, Magnific,
Fancybox -- and an empty covering layer, a backdrop, with a content-bearing
panel above it -- jQuery UI, Radix, Headless UI. `dialog:modal` is taken at its
word. An app shell pinned to the viewport covers every point but says nothing
dialog-like, so it is not a surface.

**Not surfaces, on purpose**, each returning null, which is exactly the old
reading: a consent layer (its markup or its opening words say
cookie/consent/gdpr and it asks nothing an application asks; the cookie
handler owns it), a layer with nothing on it (spinner, click-catcher), and a
picker -- MUI's Select menu is a Popover with an invisible full-viewport
backdrop, and the form behind it is the one being filled.

**`inert(el)`** = outside the surface and not on top at its centre. A dropdown
the dialog opened is usually portaled to `<body>`, outside the dialog but above
it, and stays live because the hit test reaches it.

**Who asks:** census and starter scan (`probe/`), `find_clickable`, the
form-submit fallback, the supervisor's target binding, the AI observer (actions,
and the dialog's text first under `[modal; ...]`), `extract_fields.js` (roots,
controls, labels and context never leave the dialog), frame choice
(`live_scopes`, `_select_scope`) and the shadow triage. `safe_click` refuses a
control behind the dialog in one evaluate instead of waiting 8 s and forcing
the backdrop.

**An upload dialog is the first step.** `PageState.form_is_ready` accepts a
dialog with a file control once an entry was pressed (or after step 1): one
control is under the two-control floor meant for landing pages. The census
counts a rendered transparent file input, inside a dialog only.

**Spent uploader inputs.** Uploadifive hides the original input and lays a
clone over its button; every pick leaves the used clone behind, hidden. A
hidden file input with a rendered nameless clone (or a rendered input of the
same name) beside it is not extracted: a file set on it reaches no listener.

Measured on the live tab after the change: upload dialog -> `fields=1 files=1
dialog=Network Engineer form_ready=True`, no starter behind it, a click on
"Candidati Subito" refused; form dialog -> 15 fields, every one from the
dialog; no modal -> the old reading, unchanged.


## Thirty seconds on one Next

Oracle Candidate Experience, e-mail step, one "Next". Measured in a live run:

- The button reads "NEXT Next": a visible caption and a screen-reader copy,
  and `innerText` returns both. Every whole-label matcher is anchored, so it
  was not a Next; being `type=submit` inside a form, it became the FINAL
  Submit. The form had not been marked started (the first extraction ran
  before Oracle hydrated the step), so the transition refused it as
  `submit_before_application_form` and the whole application restarted.
  `action_words.unecho` / `__EAA.unecho` collapse a label that says itself
  twice; `_action_label` and the fast post-form scan use them.
- The capture taken before every Next used `page.screenshot`, which waits for
  web fonts. Oracle's icon font was still loading: 6 s, then the viewport
  fallback, 6 s more. `dom_utils.capture_png` asks DevTools for what is
  painted and does not wait; the pause screenshots use it too.
- By then the applicant had pressed Next by hand. The engine's locator
  pointed at a button that no longer existed, and `safe_click` waited 8 s,
  checked the force target for 1.5 s and force-clicked nothing for another
  8 s. A vanished target is now reported at once, and the submit phase
  re-reads the page when its button is gone before the click.


## The pause key

`RegisterHotKey` fails when another process already owns the combination --
including an earlier run of this bot that is still alive. One run printed
"global pause hotkey unavailable" at startup and every later "press Ctrl+Alt+P
to continue" was then untrue. `ManualPauseController` tries four combinations
and announces the one it got; if all four are taken, a keystroke in the
console window resumes instead, and the pause message says so.

The console route is read at checkpoints, and a checkpoint can be seconds
away while a browser call runs. Reading one key per checkpoint replayed a pile
of keystrokes as pause, resume, pause -- four toggles in five seconds on the
Oracle run, each resume throwing the page classification away -- and a
Ctrl+Alt+P pressed with the console focused toggled twice: once through the
hook, once through its copy in the console a second later, far outside the
0.45 s debounce. The buffer is drained in one read (one burst, one intent),
and what waits there right after a hotkey is that press's echo and is
discarded.

The key is now plain P (the hook), with Ctrl+Alt+P kept as the
RegisterHotKey backup. RegisterHotKey must never own plain P: it is exclusive
and would swallow the letter in every window. A plain letter is also typed:
during a pause the operator writes into fields, and "Python" would resume the
run under their hands. So P toggles only as a lone tap -- no other key in the
0.6 s before, none in the 0.45 s after (a sequence number, confirmed on a
timer), no Ctrl/Alt/Shift/Win. Every P, tap or not, marks the console echo.
Playwright types over CDP, which never reaches the OS hook.

## Gözetimsiz mod (unattended)

Menüde [3]. Operatör aramayı bir kez kurar ve ENTER'a basar; çalışma
`unattended.supervise` altında bir alt süreçte yürür (`--unattended-child`).
Hiçbir şey insan beklemez: manuel istemler atlanır, CAPTCHA `leave_open`,
`review_before_submit` kapalı. Sınırlar `external.unattended`'da.

- İlerleme sayaç değil olaydır: yeni (etiket, cevap) yazımı, yeni sayfa parmak
  izi, yükleme, gönderim. Aynı yazım `same_write_limit`'i aşarsa ya da
  `stall_seconds` boyunca yeni bir şey olmazsa LOOP; ilan bütçesi TIMEOUT.
  Karar `UnattendedAbort` (HotSkip) ile verilir; `except Exception` yutamaz.
  Ana iş parçacığı uzun bir beklemedeyse (AI rotaları tek tek zaman aşımı)
  karar watchdog'dan gelir ve ortak cancel event beklemeyi bitirir.
- Ana iş parçacığı her olayda ve her iptal yoklamasında kalp atışı verir.
  Kalp atışı durursa (asılı Playwright çağrısı) watchdog ilanın sekmelerini
  DevTools HTTP `/json/close` ile kapatır (asılı çağrı hemen hata verir; kalıcı
  ikinci CDP istemcisi yok), süreç hâlâ donuksa rapor yazılır, çıkış 75,
  süpervizör aynı arama sayfasından yeniden başlatır.
- Gönderim denenip iş yarıda kesildiyse durum LOCAL_UNCONFIRMED: tekrar
  başvurulmaz. Aynı ilan bir çalışmada iki kez denenmez.
- Ölçüldü (2026-10-14): enjekte aynı yazım 7. tekrarda, A→B salınımı
  `stall_seconds`'ta, formsuz sayfada AI zinciri 60. saniyede kesildi;
  sonsuz `evaluate` 6 sn'de kırıldı (HUNG), donmuş süreç 75 ile çıktı.
- Çıktı: `data/unattended/<tarih>/jobs.jsonl` + `report.md` (30 dk'da bir
  ve sonda), `python tools/logs.py unattended [--outcome LOOP]`.
- Aynı engel freni (iki modda): checkpoint kodu + mesaj + sayfa kimliği +
  cevap fişleri aynıyken tekrar gelirse kör yeniden denemeler atlanır
  (mod 1: doğrudan operatöre, 3. tekrarda bırakılır; mod 3: ilk tekrarda).
  Kinguin "Country" 8 tur dönüyordu; Apply'sız sayfa 27 sn'de bırakıldı.
- LinkedIn filtre kilidi: kurulumdaki filtreler (keywords, location, geoId,
  f_*, sortBy) kilitlenir, her sayfa URL'si kilitten kurulur, her kartta
  sekmenin filtreleri karşılaştırılır; sapma (f_AL eklenmesi, düşen tarih
  filtresi) `linkedin.filter_drift` ile loglanıp kilitli aramaya dönülür.
- Mod 1 de aynı kayıt/raporu yazar (`data/unattended/<tarih>_m1`); süreç
  çıkışı, ATS bekletme ve oturum durdurma yalnız mod 3'te.
- Kayıt satırı sorun giderme için: checkpoint zinciri, yazılan/tekil cevap,
  en çok tekrar eden yazım, görülen sayfa, AI çağrı/süre, filtre sapması,
  olay sayıları, run log yolu, `logs.py job <id>` komutu ve son 30 satır.
