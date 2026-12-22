LinkedIn Apply Assistant v3.6 — SHORTLIST SEARCH FILTER FIX

Problem
=======
Entering:
  Location = Germany

was incorrectly sent through the hosted Shortlist `location/city` field.
Your endpoint then returned:
  No city match for "Germany"... set `country` for non-US cities.

The search UI also separately asked "Sadece remote?" even though Remote is
already a valid location/search intent.

Fix
===
One location box now controls geography/work-mode intelligently:

  Germany
    -> country = Germany
    -> remote filter OMITTED
    -> results may include onsite + hybrid + remote jobs in Germany

  Netherlands
    -> country = Netherlands

  Remote
    -> remote = true
    -> no country/city restriction

  Berlin, Germany
    -> country = Germany
    -> location = Berlin

  Remote Germany
    -> country = Germany
    -> remote = true

  ENTER
    -> no geographic filter

Runtime schema compatibility
============================
The adapter inspects the actual hosted Shortlist search schema.

If `country` expects:
- full country names -> Germany
- ISO alpha-2 -> DE
- enum value -> matching enum value

If the newer/public Shortlist endpoint has no country field, it falls back to
the public `location` field for compatibility.

Remote
======
The separate:
  Sadece remote? [e/H]

question is REMOVED.

Important:
Germany now means ALL work modes in Germany. The program does NOT send
remote=false, because that could unintentionally exclude remote jobs.

If you want remote jobs only:
  Nerede? -> Remote

Advanced:
  Nerede? -> Remote Germany
means remote jobs restricted to Germany when the endpoint supports both.

Other search filters
====================
Date:
  today / 3days / week / month / all
Default: month

Employment:
  fulltime / parttime / contractor / intern / all
Default: all

So pressing ENTER on Employment no longer silently forces fulltime.

After each search the terminal prints the interpreted filter, for example:
  Gerçek Shortlist filtresi:
  country=Germany | work-mode=ALL | date=month

Files changed
=============
app\external\shortlist_adapter.py
app\external\shortlist_center.py
external_config.json
self_test.bat
tests\test_shortlist_search_scope_v36.py

Easy Apply core is NOT touched.

Tests
=====
New v3.6 search-scope tests:
- Germany -> country, not city/location
- Remote -> remote only
- Berlin, Germany -> city + country
- ISO country-code schema -> DE
- public schema fallback
- Remote Germany

Merged regression suite used during development:
25 relevant v3.2-v3.6 tests -> OK

Install
=======
Copy/overwrite this ZIP into:
  C:\linkedin_apply_assistant_v31\

Then run:
  self_test.bat

Live test
=========
start.bat
-> 3 Shortlist Center
-> 1 Search

Example:
  Rol: System Administrator
  Nerede?: Germany
  Date: month
  Employment: all

Expected terminal interpretation:
  country=Germany | work-mode=ALL | date=month

It should NOT produce:
  No city match for "Germany"
