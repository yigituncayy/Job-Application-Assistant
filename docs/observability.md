# Observability reference

Moved out of `CLAUDE.md` so it is read when needed rather than carried in
every agent's context. The *rules* stayed there; this is the catalogue.

## Writing instrumented code

```python
with obs.bind(job_id=job.job_id, ats="workday"):
    obs.event("field.filled", field=key)

try:
    risky()
except Exception as _obs_exc:
    obs.swallowed(_obs_exc, "phone_prefix_probe")   # still swallowed, now counted
```

`obs.swallowed()` is what the 213 rewritten handlers call (`tools/instrument_swallows.py` performed the rewrite and can be re-run for new ones). Behaviour is unchanged — the exception stays swallowed — but each site is counted, sampled at most 20 times per run, and totalled in the `process.end` record.

Console lines keep their `[TAG]` prefix as a queryable `tag` field; 68 distinct tags exist in the codebase, so `tools/logs.py tags` ranks which guard actually fires.

Every string field passes through `app/obs/redact.py` before being written — the Shortlist MCP prints full OAuth authorize URLs, and the AI providers take API keys.

## Reading the data

`field.delayed_commit` means an exact-control recheck accepted a delayed
widget update without another write. It records only the field key and kind.
Use it alongside `field.attempt_failed` when investigating repeated typing.

```
python tools/logs.py runs          # son calismalar
python tools/logs.py swallows      # yutulan istisnalar, adede gore siralanmis
python tools/logs.py tags          # tetiklenen guard/rescue etiketleri
python tools/logs.py slow          # obs.timed ile olculen en pahali bloklar
python tools/logs.py job <id>      # tek ilanin tam kaydi
```

Logging must never raise. Every entry point in `app/obs/` swallows its own errors and degrades to a no-op; instrumentation that can kill the run it observes is worse than none.

## Easy Apply lifecycle events

`app/linkedin.py`, `app/question_form.py` and `app/answer_engine.py` emit a
structured trace of one application from start to finish. `obs.set_current()`
binds `job_id` at the top of each `run()` iteration and `step` at each Easy
Apply step, so every record in between correlates without threading ids
through call signatures.

| event | where | carries |
|---|---|---|
| `job.start` / `job.end` | `linkedin.run` | title, company, location, outcome, duration |
| `job.manual_intervention` | `linkedin.run` | reason (WARNING) |
| `job.failed` | `linkedin.run` | exception, traceback, debug bundle path |
| `apply.open` / `apply.skipped` | `_complete_easy_apply` | why an application never started |
| `apply.step` | `_complete_easy_apply` | stage, progress, DOM fingerprint |
| `apply.resume_selected` | `_complete_easy_apply` | file, rule, detected country |
| `apply.action` | `_click_action_and_wait` | action, stage before/after |
| `apply.submit_clicked` / `apply.submit_confirmed` | `_submit` | how success was proven, wait time |
| `apply.debug_capture` | `_save_debug` | reason, url, bundle path (WARNING) |
| `question.answered` / `question.unanswered` | `question_form.fill` | label, kind, options, answer, source |
| `question.resolve` | `question_form.fill` | duration of the answer decision |
| `answer.resolved` | `answer_engine.answer` | **source**: `fixed_global`, `saved_scoped`, `preset`, `experience`, `ask_path` |
| `answer.rejected_stored` | `answer_engine.answer` | a remembered answer that did not fit (WARNING) |
| `answer.ai_suggested` | `_ask_user` | the AI answered, the run never stopped |
| `answer.blocked_on_human` | `_ask_user` | the AI failed and the bot is waiting on a keystroke (WARNING) |

`apply.debug_capture` is instrumented inside `_save_debug` rather than at each
of its 12 call sites, so every failure snapshot is logged from one place and
the JSONL record carries the path to the matching `.png` / `.html`.

The `answer.*` split is the point of the whole trace: `answer.ai_suggested`
costs nothing, `answer.blocked_on_human` means the run sat idle. Rank them
with `python tools/logs.py questions`, and replay a single application with
`python tools/logs.py job <id>`.

## External ATS events

The external engine writes to `data/logs/external/`, entirely separate from
`data/logs/easy/`. Both carry the same `form.detected` record.

| event | where | carries |
|---|---|---|
| `job.start` | `local_fallback._run_one` | bound before the early skip checks, so a job that never starts is still attributable |
| `job.status` | `ExternalDatabase.set_status` | every terminal outcome; `_run_one` has a dozen-plus exits but all of them pass through here |
| `form.detected` | `FormEngine.fill_visible_form` | the whole visible form, once per distinct fingerprint set |
| `field.filled` | `_record_successful_operation` | the three accept paths converge here |
| `field.attempt_failed` | `_fill_field_with_recovery` | per retry: attempt number, answer, live control state (WARNING) |
| `field.unrecoverable` | `_fill_field_with_recovery` | every strategy spent; carries the option list (ERROR) |

`form.detected` is the record that says what the page actually offered: each
control's `kind` (radio / select / combobox / checkbox / file / tel / …),
whether it was required, its option list, its current value and any validation
error. Read it with `python tools/logs.py form [job_id]`. It is emitted once
per fingerprint set rather than per extraction, because `extract_fields` is
called from 37 places and several of them sit inside the per-field loop.

Console `stderr` lines are WARNING, not ERROR: Playwright's driver writes
teardown noise there. Real failures come through `obs.error()` and
`process.uncaught`.

## Watching a run live

The sink flushes every line, so a run killed with Ctrl+C mid application has
everything up to that point on disk. `python tools/logs.py watch` follows the
newest run file as it is written and rolls over when the bot starts a new run.
