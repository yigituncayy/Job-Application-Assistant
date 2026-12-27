"""Deterministic compensation answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

import re

from app.country_pay import COUNTRY_ANNUAL_SALARY as _LOW_SALARY_ANNUAL
from app.country_pay import annual_for as _annual_for_role
from app.country_pay import convert as _convert_currency
from app.country_pay import monthly_from_annual as _monthly_from_annual
from app.country_pay import published_band as _published_band
from app.country_pay import currency_in_question as _currency_in_question
from app.country_pay import round_for_period as _round_for_period
from .option_matching import (
    no_option,
    yes_option,
    _fact,
    _match_any,
    _role_country_hint,
    _salary_option_ceiling,
    _salary_period_amount,
    _salary_range_option,
)
from .semantic_base import (
    normalize_text,
)
from .policy_support import UNHANDLED

#: Names a currency picker paints when it hides the code.
_CURRENCY_NAMES = {
    "EUR": "Euro", "USD": "US Dollar", "GBP": "British Pound", "CHF": "Swiss Franc",
    "CAD": "Canadian Dollar", "AUD": "Australian Dollar", "SEK": "Swedish Krona",
    "NOK": "Norwegian Krone", "DKK": "Danish Krone", "PLN": "Polish Zloty",
    "CZK": "Czech Koruna", "HUF": "Hungarian Forint", "RON": "Romanian Leu",
    "BGN": "Bulgarian Lev", "TRY": "Turkish Lira", "AED": "UAE Dirham",
}

_CONTRACTOR_RX = re.compile(
    r"(?<!\w)(b2b|contractor|contract rate|freelanc\w*|self employed|zzp|"
    r"freiberuf\w*|autonomo|serbest calisan|day rate)"
)


_BARE_PAY_ROW = re.compile(
    r"^\s*(?:below|above|under|over|less than|more than|up to|ponizej|poniżej|powyzej|powyżej|do|od|unter|uber|über|bis|ab|moins de|plus de|menos de|mas de|más de)?"
    r"[\s\d.,'’\-–—kK]*"
    r"(?:pln|zl|zł|eur|€|usd|\$|gbp|£|chf|czk|huf|ron|sek|nok|dkk)?"
    r"\s*(?:/\s*h|/\s*godz\.?|brutto|netto|gross|net)?\s*$",
    re.I,
)


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    # A LAST SALARY IS NOT ZERO. "What is your most recent salary?" is a record
    # the profile may lack: neither the expectation nor 0 is true (2026-12-27).
    if intent == "CURRENT_SALARY" and re.search(
        r"\b(?:last|latest|recent|previous|prior)\b", normalize_text(question)
    ):
        paid = _fact(facts, applicant, "last_salary_annual")
        if paid and not options:
            return {"status": "planned", "intent": intent, "action": "fill_text", "value": str(paid),
                    "confidence": 0.99, "grounding_keys": ["last_salary_annual"],
                    "short_reason": "recorded last salary"}
        # A writing box takes an honest refusal; no figure is made up for it
        # (Holland & Knight's whole form stopped there, 2026-12-27).
        shape = str(kind or "").casefold()
        if required and not options and shape in {"textarea", "text"}:
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": ("I would prefer not to disclose my previous salary, and I am happy to discuss the pay range for this role."
                              if shape == "textarea" else "Prefer not to disclose"),
                    "confidence": 0.99, "grounding_keys": [],
                    "short_reason": "the last salary is not on record; declined"}
        if required:
            return {"status": "manual_required", "intent": intent, "action": "manual_required", "value": "",
                    "confidence": 1.0, "grounding_keys": [],
                    "short_reason": "the last salary is not on record"}
        return {"status": "planned", "intent": intent, "action": "skip_optional", "value": "",
                "confidence": 0.99, "grounding_keys": [], "short_reason": "the last salary is not on record"}

    # NO CURRENT JOB, NO CURRENT SALARY. Sony's "What is your current
    # salary?" got 2900 from an old remembered answer; the profile holds no
    # is_current work record, so the true figure is 0.
    if intent == "CURRENT_SALARY" and _fact(facts, applicant, "currently_employed") is False:
        if options:
            neutral = _match_any(options, (
                "0", "None", "Not currently employed", "Not employed", "Unemployed",
                "N/A", "Not applicable",
            ))
            if not neutral:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": neutral, "confidence": 0.995,
                    "grounding_keys": ["currently_employed"],
                    "short_reason": "no current employment record"}
        # A paragraph box asks for a breakdown: the bare 0 was refused there and
        # the model sent the EXPECTED salary as the current package (2026-12-26).
        if str(kind or "").casefold() == "textarea":
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "I am not currently employed, so I have no current salary or allowances.",
                    "confidence": 0.995, "grounding_keys": ["currently_employed"],
                    "short_reason": "no current employment record"}
        return {"status": "planned", "intent": intent, "action": "fill_number",
                "value": "0", "confidence": 0.995,
                "grounding_keys": ["currently_employed"],
                "short_reason": "no current employment record"}

    if intent == "CURRENT_BENEFITS" and _fact(facts, applicant, "currently_employed") is False:
        if options:
            row = _match_any(options, ("None", "Not applicable", "N/A", "Not currently employed", "No"))
            return {"status": "planned", "intent": intent, "action": "select_option", "value": row,
                    "confidence": 0.98, "grounding_keys": ["currently_employed"],
                    "short_reason": "no current employment record"} if row else None
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "None - I am not currently employed.", "confidence": 0.98,
                "grounding_keys": ["currently_employed"],
                "short_reason": "no current employment record"}

    if intent == "SALARY_EXPECTATION" and options and yes_option(options) and no_option(options) and re.search(
        r"\b(band|range|bracket|posted|advertised|published|spanne)\b", normalize_text(question)
    ) and re.search(r"\b(meet|match|fit|within|okay|ok|acceptable|align|comfortable|agree)\w*", normalize_text(question)):
        # "Does the advertised salary band meet your expectations?" (Wise,
        # Tallinn) went to a model that answered No. The applicant applies
        # at the posted terms.
        return {"status": "planned", "intent": intent, "action": "select_option",
                "value": yes_option(options), "confidence": 0.97,
                "grounding_keys": ["salary_policy"],
                "short_reason": "the applicant accepts the posted salary band"}
    # FIMBank: "The annual compensation for this role is between 40,000 -
    # 50,000 EUR. Is this aligned with your salary expectation?" is a Yes, not
    # an amount; 29,000 went into the box twice (2026-10-28).
    # "What is your desired salary?" under a paragraph that names the band asks
    # for the amount (ADP: "Invalid salary value", 2026-12-25).
    if intent == "SALARY_EXPECTATION" and not options and not re.match(
        r"what (?:is|are|would be) your (?:\w+ ){0,3}(?:salary|pay|compensation)\b", normalize_text(question)
    ) and re.search(
        # "The starting salary for this role is 45,000 EUR. Is this aligned
        # ...?" got "39,000 EUR gross per year" (FIMBank, 2026-12-19).
        r"\b(band|range|bracket|posted|advertised|published|between|(?:starting |base |offered )?(?:salary|compensation|pay)\b[^?]{0,40}\bis)\b",
        normalize_text(question)
    ) and re.search(
        r"\b(?:is|does|would|will|are) (?:this|that|it|you)\b[^?]{0,40}\b(meet|match|fit|within|okay|ok|acceptable|align|comfortable|agree)\w*",
        normalize_text(question),
    ):
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes, this range is aligned with my salary expectations.", "confidence": 0.97,
                "grounding_keys": ["salary_policy"],
                "short_reason": "the applicant accepts the posted salary band"}
    # Arla: "Are you open to a discussion regarding your salary expectations?"
    # asks willingness, not an amount; the amount went in (2026-10-29).
    if intent == "SALARY_EXPECTATION" and re.search(
        r"\b(?:are|would|will) you\b[^?]{0,30}\b(open|willing|flexible|ready)\b[^?]{0,30}\b(discuss|discussion|negotiat|talk)",
        normalize_text(question),
    ):
        if options and yes_option(options):
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": yes_option(options), "confidence": 0.97,
                    "grounding_keys": ["salary_policy"],
                    "short_reason": "the applicant is open to discussing salary"}
        if not options:
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "Yes, I am open to discussing my salary expectations.", "confidence": 0.97,
                    "grounding_keys": ["salary_policy"],
                    "short_reason": "the applicant is open to discussing salary"}
    if intent == "SALARY_EXPECTATION":
        # Salary country belongs to the advertised role, never to applicant
        # address/citizenship text that may be present in a broad form context.
        country = str((job or {}).get("pay_country") or "") or _role_country_hint(job, "")
        # Canada and the United States price the ROLE, not the country:
        # the shared table reads the advert title and the metro, so this
        # engine quotes exactly what Easy Apply would quote.
        annual, currency = _annual_for_role(
            country,
            role=str((job or {}).get("title") or ""),
            location=str((job or {}).get("location") or ""),
        )

        # The pay table is denominated in each country's own currency, which is
        # right for a bare numeric field and wrong the moment the question names
        # a currency of its own. Observed on the Easy Apply side: a Poland role
        # asked for a monthly figure "(in EUR)" and received 7500 -- the PLN
        # number, about four times the intended ask. This path had the same
        # defect, patched only for USD by swapping in a different policy figure
        # rather than converting.
        #
        # An unconvertible currency returns None so the question falls through
        # to the model or to the user. One extra prompt is cheap; misstating the
        # applicant's terms to a real employer is not.
        # A bare "$" is settled by the role's own currency: on a Toronto form
        # it means CAD, and converting the CAD figure to USD would understate
        # the ask by a third.
        wanted = _currency_in_question(question, local_currency=currency)
        # Rows priced in a currency are the question's currency too: ALTEN's
        # "UoP" bands said PLN only in the rows; the EUR figure was compared
        # unconverted and picked "below 6 000 PLN".
        if not wanted and options:
            wanted = _currency_in_question(" ".join(str(o) for o in options), local_currency=currency)
        if wanted and wanted != currency:
            converted = _convert_currency(annual, currency, wanted)
            if converted is None:
                return None
            annual, currency = _round_for_period(converted, wanted, "annual"), wanted

        # A CONTRACTOR RATE IS NOT A SALARY. B2B / freelance pay carries the
        # social costs an employer would otherwise pay, so the same person asks
        # more: eRecruiter's "B2B (stawka godzinowa netto)" got the employee
        # hourly (117000/2080 = 56 zl/h), the lowest row on the list.
        if _CONTRACTOR_RX.search(normalize_text(question)):
            annual = int(annual * 1.25)
        amount, period = _salary_period_amount(annual, currency, question)
        # THE FORM'S OWN PERIOD PICKER OUTRANKS THE MARKET HABIT. TAKKT and
        # KUKA (Budapest, 2026-11-12) asked a bare "desired salary" beside
        # "Is this hourly or annually?": the monthly 910000 HUF went out
        # marked Annual. No month on offer = the amount is yearly.
        offered = str((job or {}).get("pay_periods_offered") or "")
        if period == "monthly" and offered and "monthly" not in offered and "annual" in offered and not re.search(
            r"\b(?:month\w*|monat\w*|mois|mes|mensual\w*|mensile|miesi\w*|maand\w*|aylik|havi)\b", normalize_text(question)
        ):
            amount, period = int(annual), "annual"
        # THE ROWS SAY THE PERIOD WHEN THE QUESTION DOES NOT. "UoP brutto"
        # offered 6 000 - 25 000 PLN bands, monthly figures, and the annual
        # 117000 picked "above 25 000". A list whose largest row is under a
        # quarter of the annual ask is priced per month.
        # Rows that SAY "/hr" are hourly rows, not small monthly ones: a
        # "$25-$30/hr" list was read as monthly and the monthly figure picked
        # the top row by accident.
        rows_text = " ".join(str(o) for o in (options or [])).casefold()
        if options and period == "annual" and re.search(
            r"(?:/\s*(?:hr|h|hour|std|godz)\b|\bper hour\b|\bhourly\b|\ban hour\b|\bstundenlohn\b|de l'heure|\bpar heure\b|\bpro stunde\b)", rows_text
        ):
            from app.country_pay import hourly_from_annual as _hourly_from_annual
            amount, period = _hourly_from_annual(annual, currency), "hourly"
        elif options and period == "annual":
            ceiling = _salary_option_ceiling(options)
            if ceiling and annual > 4 * ceiling:
                amount, period = _monthly_from_annual(annual, currency), "monthly"
        # A range the advert publishes outranks the table: the answer is its
        # floor, the lowest figure the employer already pays (Easy Apply too).
        # The "advert" may be the ATS page itself, and that page prints this
        # question's own rows: ALTEN's "6 000- 8 000 PLN" row read as the
        # posted band, its floor 6 000 picked "below 6 000 PLN".
        advert = str((job or {}).get("advert") or (job or {}).get("description") or "")
        for option in options or []:
            if str(option).strip():
                advert = advert.replace(str(option).strip(), " ")
        # ...and the NEXT question's rows too ("60-80 PLN/h" became a monthly
        # band of 10 400): a line that is nothing but an amount, a currency
        # and below/above is a form row. A posted band says what it is.
        advert = "\n".join(
            line for line in advert.splitlines()
            if not (_BARE_PAY_ROW.match(line) and re.search(r"\d", line))
        )
        band = _published_band(advert, currency, period)
        if band:
            # The band's floor, but never below the work-permit figure while
            # the band reaches it (user, 2026-11-16): a sponsor cannot hire
            # under the permit minimum.
            amount = max(band[0], min(amount, band[1]))
        # AN AUSTRALIAN PACKAGE INCLUDES SUPER. The table and a "+ super" band
        # are base salary; a question asking the package / "including super"
        # / total remuneration gets the 12 % superannuation on top.
        if country == "australia" and re.search(
            r"\b(?:incl\w*|plus|with)\s+(?:super|superannuation)\b|\bpackage\b|\btotal remuneration\b|\btrp\b",
            normalize_text(question),
        ) and not re.search(r"\b(?:excl\w*|excluding|before|plus)\s+(?:super|superannuation)\b|\bbase\b", normalize_text(question)):
            amount = int(round(amount * 1.12 / (500 if period == "annual" else 1))) * (500 if period == "annual" else 1)
        if options:
            choice = _salary_range_option(options, amount)
            if choice:
                return {
                    "status":"planned", "intent":intent, "action":"select_option",
                    "value":choice, "confidence":0.985,
                    "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
                    "salary_country":country or "europe_default",
                    "currency":currency, "period":period,
                    "short_reason":"country-local low salary band policy",
                }
            # AN OPTION THAT OPENS AN AMOUNT BOX is the way to the figure. The
            # Ninth Seat: "Enter an amount" / "I'm flexible"; the model chose
            # flexible and no amount was given (2026-12-21).
            amount_row = next((str(o) for o in options if re.search(
                r"(?i)\b(?:enter|specify|state|type|give|provide)\b.{0,20}\b(?:an? )?(?:amount|figure|number|salary|value)\b"
                r"|^\s*(?:other|specific|custom) (?:amount|figure|value)\s*$|\bi have a (?:specific )?(?:amount|figure|number)\b",
                str(o))), None)
            if amount_row:
                return {
                    "status":"planned", "intent":intent, "action":"select_option",
                    "value":amount_row, "confidence":0.98,
                    "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
                    "salary_country":country or "europe_default",
                    "short_reason":"the amount box carries the country figure",
                }
            return None
        q = normalize_text(question)
        currency_requested = any(token in q for token in (
            "currency", "currency code", "and currency", "including currency",
        ))
        # A PARAGRAPH BOX GETS A SENTENCE'S WORTH OF FIGURE. Pacera's
        # "What are your compensation expectations?" received a bare
        # "430000": no currency, no period, read as a typo in Sweden.
        formatted = f"{amount} {currency}"
        # Only when it asks WHICH: EPAM's "Expected Monthly Compensation
        # (Gross)" already says gross and refused "3050 EUR gross per month"
        # as not a number (2026-12-11).
        if re.search(r"\b(?:gross|brutto)\s*(?:or|/|oder)?\s*(?:net|netto)\b|\b(?:net|netto)\s*(?:or|/|oder)?\s*(?:gross|brutto)\b", q):
            # "(please specify gross or net)": the answer says which.
            currency_requested = True
            per = {"annual": "per year", "monthly": "per month", "hourly": "per hour"}.get(period, "")
            formatted = f"{amount} {currency} gross {per}".strip()
        # "(please specify if the salary level is on a monthly or hourly
        # basis)" got a bare "46000 DKK" (Terma, 2026-12-12).
        elif re.search(r"\b(?:specify|indicate|state|mention)\b[^?]{0,60}\b(?:hourly|monthly|yearly|annual\w*|annum|hour|month|year)\s+or\s+"
                       r"(?:per\s+|an?\s+)?(?:hourly|monthly|yearly|annual\w*|annum|hour|month|year)\b", q):
            currency_requested = True
            per = {"annual": "per year", "monthly": "per month", "hourly": "per hour"}.get(period, "")
            formatted = f"{amount} {currency} {per}".strip()
        if str(kind or "").casefold() == "textarea":
            currency_requested = True
            per = {"annual": "per year", "monthly": "per month", "hourly": "per hour"}.get(period, "")
            formatted = f"{amount:,} {currency} gross {per}".strip() if per else f"{amount:,} {currency}"
            if period == "annual":
                formatted += f" (about {_monthly_from_annual(amount, currency):,} {currency} per month)"
        # "(FIGURE ONLY)" MEANS THE FIGURE. q.beyond's "Desired salary (fix)
        # p.a. EUR (figure only)" refused "23500 EUR gross per year" three
        # times and the job looped (2026-11-20).
        if re.search(r"\bnumeric(?:al)? (?:amount|value|figure|answer|format)\b|\b(?:figures?|numbers?|digits?|numeric|zahl\w*|ziffern?|chiffres?)\s+only\b|\bonly\s+(?:figures?|numbers?|digits?)\b"
                     r"|\bnur (?:zahlen|ziffern)\b|\bwithout (?:currency|text)\b", q):
            currency_requested = False
            formatted = str(amount)
        # A VARIABLE/BONUS COMPONENT IS NOT THE SALARY AGAIN: the same 23500
        # went into "Desired salary (variable) per year". The applicant asks no bonus.
        # "...salary INCL. holiday allowances, 13th month AND variable pay" is
        # the whole package, not the variable part: ASML (Workday, Ireland,
        # 2026-11-28) got "0" as its minimum expected salary.
        if re.search(r"\b(?:variable|bonus|commission|provision)\b", q) and not re.search(r"\b(?:fix|fixed|base|basic|total)\b", q) \
                and not re.search(r"\b(?:incl\w*|including|inclusive|plus|with)\b[^?]{0,100}\b(?:variable|bonus|commission|provision)\b", q):
            amount, formatted, currency_requested = 0, "0", False
        return {
            "status":"planned", "intent":intent, "action":"fill_number",
            "value":str(amount), "formatted_value":formatted,
            "currency_requested":currency_requested,
            "confidence":0.985,
            "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
            "salary_country":country or "europe_default",
            "currency":currency, "period":period,
            "short_reason":"country-local low salary policy",
        }

    if intent == "SALARY_CURRENCY":
        country = str((job or {}).get("pay_country") or "") or _role_country_hint(job, "")
        _annual, currency = _LOW_SALARY_ANNUAL.get(country, (28_000, "EUR"))
        if options:
            choice = _match_any(options, (currency,))
            if not choice and currency == "EUR":
                choice = _match_any(options, ("Euro", "EUR - Euro"))
            if not choice:
                # The row's own code, however it is glued to the name
                # (Manatal "EUREuro", "TRYTurkish Lira").
                import re as _re
                choice = next((
                    str(option) for option in options
                    if currency in _re.findall(r"(?<![A-Za-z])[A-Z]{3}(?![a-z])", str(option or ""))
                ), None)
            if not choice and currency in _CURRENCY_NAMES:
                # A painted list that shows only names ("US Dollar").
                choice = _match_any(options, (_CURRENCY_NAMES[currency],))
            if not choice and len(options) >= 10:
                # A long list shows its first rows only (Hibob: 14 dollar
                # currencies, no EUR); the writer searches it for the code --
                # or for the NAME when its rows carry no codes (Lenovo's
                # select2 "Afghani, Algerian Dinar..." found nothing for RON).
                import re as _re
                # Most rows, not one: "CFA Franc BCEAO" is a name.
                coded = sum(bool(_re.search(r"(?<![A-Za-z])[A-Z]{3}(?![a-z])", str(o or ""))) for o in options) * 2 >= len(options)
                choice = currency if coded or currency not in _CURRENCY_NAMES else _CURRENCY_NAMES[currency]
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.995,
                "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
                "short_reason":"role-country salary currency policy",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":currency, "confidence":0.99,
            "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
            "short_reason":"role-country salary currency policy",
        }

    if intent == "SALARY_FREQUENCY":
        if options:
            choice = _match_any(options, (
                "Annual", "Annually", "Yearly", "Per year", "Per annum",
                "Jährlich", "Jaehrlich", "Jaarlijks",
            ))
            if not choice:
                # No yearly row (Xebia: hourly / monthly): the amount box
                # reads the same words and answered per month.
                choice = _match_any(options, ("Monthly", "Per month", "Monatlich", "Miesięcznie", "Miesiecznie", "Mensual", "Mensuel"))
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.995,
                "grounding_keys":["low_salary_policy.annual"],
                "short_reason":"salary matrix is stored as annual gross",
            }
        qn = normalize_text(question)
        monthly_only = re.search(r"\b(?:monthly|per month)\b", qn) and not re.search(r"\b(?:annual\w*|yearly|per year)\b", qn)
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":"Monthly" if monthly_only else "Annual", "confidence":0.99,
            "grounding_keys":["low_salary_policy.annual"],
            "short_reason":"salary period the amount was given in",
        }
    if intent == "SALARY_GROSS_NET":
        # The table's figures are gross.
        if options:
            choice = _match_any(options, ("Gross", "Brutto", "Brut", "Bruto", "Lordo"))
            if not choice:
                return None
            return {"status":"planned", "intent":intent, "action":"select_option", "value":choice,
                    "confidence":0.99, "grounding_keys":["low_salary_policy.gross"], "short_reason":"salary table is gross"}
        return {"status":"planned", "intent":intent, "action":"fill_text", "value":"Gross",
                "confidence":0.99, "grounding_keys":["low_salary_policy.gross"], "short_reason":"salary table is gross"}
    return UNHANDLED
