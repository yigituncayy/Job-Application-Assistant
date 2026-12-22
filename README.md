<p align="center"><img src="docs/images/banner.svg" alt="Job Application Assistant: one profile, every application form" width="100%"></p>

<p align="center">
<img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
<img alt="Playwright" src="https://img.shields.io/badge/Playwright-browser%20automation-2EAD33">
<img alt="SQLite" src="https://img.shields.io/badge/SQLite-local%20storage-003B57?logo=sqlite&logoColor=white">
<img alt="Windows" src="https://img.shields.io/badge/Windows-10%2F11-0078D4">
</p>

A desktop automation system that finds IT jobs, opens each employer's application form, and fills it in from one structured profile.

It began as a small script for LinkedIn Easy Apply. The hard part turned out to be everything after the "Apply" button. Every employer has a different form, built with a different framework, often in a different language. Most of this repository is the engine that reads, answers and verifies those forms.

**Contents:** [What it does](#what-it-does) · [How it works](#how-it-works) · [Architecture](#architecture) · [Engineering problems](#engineering-problems) · [Setup](#setup) · [Configuration](#configuration) · [Tools](#tools) · [Privacy](#privacy) · [Limits](#limits)

## What it does

| | |
|---|---|
| **Finds jobs** | Reads LinkedIn, Indeed and companies' public job boards. Filters by title, location, language and history before it opens anything. |
| **Fills in forms** | Dedicated adapters for Workday, SuccessFactors, Greenhouse, Lever, SmartRecruiters, Oracle Cloud, JOIN and Indeed Apply. A generic engine handles the other sites. |
| **Answers questions** | Copies facts from the profile. Writes free text from documented evidence, then checks it before typing. |
| **Handles documents** | Works out which upload slot wants a CV, a cover letter or something else, and converts the file if the site needs another format. |
| **Reads the replies** | Sorts Gmail messages into interviews, tests, rejections and receipts. It never changes the mailbox. |
| **Runs unattended** | Uses time budgets, loop detection and crash recovery, and writes a report on every job. |

## How it works

```mermaid
flowchart LR
    A[LinkedIn] --> F{Filters}
    B[Indeed] --> F
    C[Company job boards] --> F
    F -->|fits| O[Open the employer's site]
    F -->|does not fit| X[Record and skip]
    O --> E[Form engine]
    E --> S[Submit]
    S --> P{Proof it was sent?}
    P -->|yes| D[(Database)]
    P -->|no| U[Record as unconfirmed or refused]
    M[Gmail, read-only] --> T[Mail triage] --> R[Interviews, tests, replies]
```

Each page of a form goes through the same cycle:

```mermaid
flowchart TD
    A[Read the page<br/>shadow DOM, iframes, open modal] --> B[Extract the fields<br/>label, type, options, required]
    B --> C{What kind of question?}
    C -->|Fact on record| D[Profile and policy rules]
    C -->|Answered before| E[Answer memory]
    C -->|Everything else| F[LLM with matching evidence]
    D --> G[Truth guard]
    E --> G
    F --> G
    G -->|supported| H[Write the answer]
    G -->|not supported| M[Correct it, or leave it to a person]
    H --> I[Read it back from the same control]
    I -->|kept| J[Next field]
    I -->|lost or changed| K[Recovery] --> H
    J --> L[Find the button that moves the form forward]
```

## Architecture

The three engines are isolated on purpose. Each has its own rules and its own SQLite database, so a change in one cannot break another.

| Part | Location | Responsibility |
|---|---|---|
| Easy Apply engine | [`app/linkedin.py`](app/linkedin.py), [`app/answer_engine.py`](app/answer_engine.py) | LinkedIn's own form |
| External engine | [`app/external/`](app/external) | Job sources, queue, accounts and every other application site |
| Mail triage | [`app/mailbox/`](app/mailbox) | Reading and ranking replies |

Inside the external engine:

| Module | Responsibility |
|---|---|
| [`form_engine/`](app/external/local_engine/form_engine) | Extracts fields, chooses answers, writes them and verifies them. One module per responsibility: dropdowns, phone numbers, uploads, multi-select, repeated rows, consents, recovery. |
| [`ats/`](app/external/local_engine/ats) | Adapters for specific application systems, and the page flow from entry to submission. |
| [`probe/`](app/external/local_engine/probe) and [`js/`](app/external/local_engine/js) | Read-only page inspection: composed DOM, modal ownership, lazy regions, button position. |
| [`ai/`](app/external/local_engine/ai) | Provider cascade, prompts, evidence retrieval, legal and factual checks, budgets. |
| [`app/obs/`](app/obs) | Structured logs with redaction, shared by all engines. |

The code is roughly 150,000 lines of Python and JavaScript, comments included. Many comments record the failure that led to the rule beside them.

## Engineering problems

**Writing is not the same as saving.** Modern frameworks often accept a value and revert it a moment later. The engine reads each answer back from the control that owns it, gives the widget time to settle, and treats a lost value as a failure to repair.

**Some forms are invisible to normal selectors.** On sites built from web components, `document.querySelectorAll` can find no fields at all. The engine walks the composed tree, including shadow roots. See [`js/deep_dom.js`](app/external/local_engine/js/deep_dom.js).

**Two legal questions can look the same and need opposite answers.** "Do you have a work permit?" and "Do you need a work permit?" share almost every word. One reader interprets legal-status questions across languages, and a final guard blocks a claim the applicant cannot make, whichever part of the system produced it. See [`ai/legal_claim.py`](app/external/local_engine/ai/legal_claim.py).

**The right button is found by structure, not by its label.** "Next" can be called anything, in any language. The engine looks for the pressable control below the last field, inside the smallest container that holds the answers. Labels only veto choices such as "Back" or "Sign out". See [`probe/form_action.py`](app/external/local_engine/probe/form_action.py).

**"Thank you" does not prove an application was sent.** The same words appear on newsletter and talent-pool pages. A submission needs evidence, and an error shown after the click counts as a refusal.

**A retry limit does not stop a loop.** A form can alternate between two states forever while each attempt looks new. The engine measures progress, and cuts a cycle when the same known steps repeat without any. See [`loop_trace.py`](app/external/loop_trace.py).

**Free AI services run out.** The cascade orders many models so that consecutive attempts avoid the same account. It checks their health at startup, remembers rate limits, and keeps a time budget for each field. See [`ai/cascade.py`](app/external/local_engine/ai/cascade.py).

**An LLM should not invent a career.** Free-text answers are built from evidence records that name the employer, the facts and their limits. Later checks remove unsupported claims.

The longer explanations are in the [engineering notes](docs/engineering-notes.md), with separate pages on [form execution](docs/form_execution.md) and [observability](docs/observability.md).

## Setup

You need Windows, Python 3.10 or newer, and the Brave browser.

```powershell
git clone https://github.com/yigituncayy/Job-Application-Assistant.git
cd Job-Application-Assistant
.\install.bat
```

The installer creates a virtual environment and copies the example profile. Then:

1. Fill in `app/external/profile.json` with your own details.
2. Fill in `app/external/career_knowledge.json` with your real experience. Free-text answers are built from it.
3. Put your CV in `assets/` and set its file name in `config.json`.
4. Add at least one AI key: `powershell -File tools\setup_ai_keys.ps1`.
5. Keep `review_before_submit` set to `true` in `external_config.json`. The program then waits for your approval before each submission.

| Start | Purpose |
|---|---|
| `run_external_only.bat` | LinkedIn jobs on employers' sites |
| `run_indeed.bat` | Indeed jobs, in a separate browser |
| `run_easy_only.bat` | LinkedIn Easy Apply |
| `run_mail.bat` or `run_mail_gui.bat` | Reply triage, in the console or a window |

Run the tests with `.venv\Scripts\python -m pytest`.

## Configuration

Most behaviour is set in [`external_config.json`](external_config.json).

| Setting | Effect |
|---|---|
| `external.search_rotation` | Roles and regions to search, in order |
| `local_fallback.skip_title_words` | Titles to skip |
| `local_fallback.skip_support_roles` | Skip help desk and support roles |
| `external.linkedin_budget` | Waiting time between LinkedIn page loads |
| `local_fallback.review_before_submit` | Wait for approval before each submission |
| `external.unattended` | Time limits for each job, field and AI call |

## Tools

| Command | Use |
|---|---|
| `python tools/logs.py` | Query run logs by job, step, field or AI call |
| `python tools/live_form_health.py <url part>` | Attach the engine to a form already open in the browser |
| `python tools/live_run.py <job id>` | Run one job and stop at the first sign of a loop |
| `python tools/ai_health.py` | Test each AI route with real form questions |
| `python tools/import_check.py` | Check that every import resolves |

## Privacy

- Your profile, CVs, databases, logs, screenshots and saved account passwords stay on your computer. Git ignores all of them.
- API keys are read from environment variables, not from project files.
- Log fields pass through a redaction step before they are written.
- Answering a question with an AI service sends that service the question and the relevant parts of your profile.

## Limits

- Job sites may restrict automated use in their terms. This is a personal engineering project. Check a site's rules before using it there.
- When an application form shows a CAPTCHA, the tab is left open for a person. The Indeed scanner has its own handling, which tries to tick a verification checkbox before it waits.
- Forms change, and some still cannot be completed.
- You are responsible for every answer sent in your name. Review them.

## About this repository

The commit history is the real development history, with personal data removed before publication. Contact details, past employers and similar values are placeholders, and private files were removed from every commit. Commit messages, older [release notes](docs/history) and much of the console output are in Turkish.

AI coding tools assisted the development, as the commit trailers show.

Built by [Yigit Tuncay](https://github.com/yigituncayy).
