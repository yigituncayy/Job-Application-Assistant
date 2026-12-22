LinkedIn Apply Assistant v3.3 — PARALLEL + SHORTLIST CENTER

WHAT CHANGED
============

1) Easy and External now use DIFFERENT Brave profiles and CDP ports.

Easy (legacy, untouched):
  profile: data/browser_profile
  port:    9231

External:
  profile: data/browser_profile_external
  port:    9331

This means they can run at the same time without fighting over tabs,
currentJobId, scrolling or temporary ATS tabs.

IMPORTANT:
The first time the External Brave profile opens, log into LinkedIn once.
That login remains in data/browser_profile_external for future runs.

2) Three independent process branches:

[1] Easy Apply
[2] LinkedIn External -> Shortlist / Local ATS
[3] Shortlist Center -> Shortlist's own search + pasted URLs

[4] Easy + External parallel
[5] All 3 parallel

3) Shortlist Center does NOT use Brave, Continue or Groq.

It talks directly:
Python -> mcp-remote -> https://shortlist.jobs/mcp

Menu:
  Search Shortlist jobs
  Paste ATS URLs
  Show Shortlist queue
  Prefill
  Review/approve
  Start applying
  Progress
  Base profile sync

4) Shortlist concurrency protection.

LinkedIn External and Shortlist Center can both search/queue while running.
But profile changes, prefill, approval and start_applying share:
  data/shortlist_mcp.lock

This prevents two processes from changing global Shortlist profile values
or starting the Shortlist bot at exactly the same time.

5) Dynamic salary/work-authorization policy before EACH Shortlist prefill.

Türkiye:
  expectedSalary = 100000 if monthly/default
  expectedSalary = 1200000 if the form explicitly says annual
  authorizedWork = true
  requireSponsorship = false

Outside Türkiye:
  expectedSalary = 45000 EUR/year by default
  expectedSalary = 3750 if the form explicitly says monthly
  authorizedWork = false
  requireSponsorship = true

If an explicit unsupported currency is detected (GBP/USD/SEK/etc.):
  the code DOES NOT invent a conversion/salary.
  Automatic prefill is STOPPED for that job and it is left for salary review.

After each prefill the Shortlist global profile is restored to:
  expectedSalary = 45000
  authorizedWork = false
  requireSponsorship = true

6) Salary safety.

If a prefill contains a salary/compensation field:
  - a warning is printed
  - approve_all is blocked for LinkedIn External
  - use single-job review before approving

7) Easy Apply core remains separate.

This patch does NOT replace:
  app/linkedin.py
  app/answer_engine.py
  app/question_form.py
  app/resume_selector.py
  app/browser.py
  app/database.py
  easy_main.py
  config.json

INSTALL
=======

Copy this ZIP over:
  C:\linkedin_apply_assistant_v31\

Overwrite only files included in the ZIP.

Then:
  install_external.bat
  self_test.bat

FIRST RUN
=========

A) Easy:
   start.bat -> 1

B) External:
   start.bat -> 2
   External Brave opens separately.
   Log into LinkedIn once in that browser profile.
   Open your desired LinkedIn Jobs filters and start.

C) Shortlist own search:
   start.bat -> 3
   Choose [8] once to sync base profile to salary=45000 / exp=3 / notice=0.
   Then [1] search.

D) Full parallel:
   start.bat -> 5

CONTINUE TEST
=============

Continue can still be used for experimentation, but it is no longer required
for production runs. Use the compact Shortlist Jobs gateway and a short prompt:

Use Shortlist jobs tools only.
Do not approve or submit anything.
Search for up to 20 English-speaking junior/associate roles matching:
System Administrator, Systems Engineer, Infrastructure Engineer,
Cloud Support Engineer, Network Administrator, Microsoft 365/Azure Admin,
Junior SOC Analyst.
Locations: Germany, Netherlands, Belgium, Austria, Ireland, Poland,
Czech Republic, Portugal, Spain, Nordics, Baltics, or Remote EU.
Avoid roles requiring fluent local language or 5+ years mandatory experience.
Return title, company, location, URL, and a short fit reason.
