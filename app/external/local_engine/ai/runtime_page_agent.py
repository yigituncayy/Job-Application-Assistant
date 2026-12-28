"""A page agent that works a stuck page step by step until it can hand back.

The recovery agent made ONE model call per incident and judged it at once: on
Red Bull it clicked a card's "Bearbeiten", the editor that opened was not yet
"progress", and the incident ended -- three rounds, three lone clicks, the job
left as LOOP. Most stuck pages need a short chain instead: open the incomplete
card, complete what it asks, save it, then let the engine press Submit.

Each step re-reads the live page (warnings with the card they sit under,
fields with values, buttons with their card), shows the model what every
earlier step changed, and executes one action through the same ActionExecutor
every AI action uses -- so final submit, account and security controls stay
refused. The agent never presses Submit: when nothing else blocks it answers
``done`` and the deterministic engine resumes on the changed page.
"""

from __future__ import annotations

from app import applicant

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .... import obs
from ....settings import accepts_arbitration
from ..action_words import ARBITRATION, BOT_QUESTION, next_pattern as _next_pattern
from .cascade import DIFFICULT_ROLES, PROFESSIONAL_TEXT_CASCADE_ROLES
from .executor import ActionExecutor, ExecutionRefused, ExecutorPolicy, parse_action
from .observer import ObserverLimits, PageObserver, sanitize_known_facts
from .provider import ProviderError
from .session_health import by_health, rate_limited_for_run

PAGE_AGENT_SYSTEM_PROMPT = (
    "You operate a browser to finish a job application that the automated "
    "form engine got stuck on. Each turn you receive the CURRENT page: "
    "'validation' (the page's own warnings; '[under: X]' names the card or "
    "question X it belongs to), 'fields' (with current values), 'actions' "
    "(buttons; 'in' names the card a button sits in), the applicant's known "
    "facts, and the history of your previous steps with what each changed. "
    "Return ONE next step.\n"
    "How to work:\n"
    "1. Fix what the warnings say, one at a time, starting with the first.\n"
    "2. A card reported incomplete ('missing information, click Edit') -> "
    "click the Edit button whose 'in' matches that card; in the editor that "
    "opens, fill the empty required fields from the known facts, then click "
    "the editor's Save / Speichern / Übernehmen / OK.\n"
    "3. A typed value with a suggestion list under it -> click the row that "
    "matches the value.\n"
    "4. A length limit -> fill a shorter text with the same meaning.\n"
    "5. A step whose result says 'nothing changed' must not be repeated; try "
    "a different control.\n"
    "6. Never press the application's final submit/send button. When no "
    "warning you can fix remains, return done: the engine submits.\n"
    "7. Never invent facts about the applicant. Use known_facts; when a "
    "required value is not there, pick the closest truthful option or return "
    "manual_required.\n"
    "8. Never touch CAPTCHA, login, password or account-creation controls.\n"
    "9. Never click upload / file buttons: documents are uploaded by the engine.\n"
    "11. Never follow links that leave the employer's career site: vendor "
    "logos ('powered by', SuccessFactors, Workday), social or legal links. "
    "An error page with no way to the posting is manual_required.\n"
    "10. If the page is the company's job search / list instead of the "
    "posting, type the job's title into its keyword box, run the search and "
    "open the posting whose title matches job.title; then return done.\n"
    "Output ONLY JSON: {\"action\": \"click|fill|select_option|press_key|"
    "scroll|wait|done|manual_required\", \"element_id\": \"\", \"value\": \"\", "
    "\"option_text\": \"\", \"key\": \"\", \"reason\": \"<= 15 words\"}"
)

_SCHEMA = {
    "name": "page_agent_step",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["action", "element_id", "value", "option_text", "key", "reason"],
        "properties": {
            "action": {"type": "string", "enum": [
                "click", "fill", "select_option", "press_key", "scroll",
                "wait", "done", "manual_required",
            ]},
            "element_id": {"type": "string"},
            "value": {"type": "string"},
            "option_text": {"type": "string"},
            "key": {"type": "string"},
            "reason": {"type": "string"},
        },
    },
}

#: Keys each browser action may carry into parse_action (it rejects others).
_UPLOAD_RX = re.compile(
    r"upload|hochlad|datei ausw|wähle eine datei|browse|choose file|select file|attach|"
    r"télécharg|carica|subir|caricare|bestand kiezen|dosya",
    re.I,
)

_SEND_RX = re.compile(
    r"\b(submit|send|senden|absenden|abschicken|einreichen|enviar|envoyer|soumettre|inviare|"
    r"invia|verzenden|versturen|indienen|wy\u015blij|g\u00f6nder|apply now|jetzt bewerben|"
    r"bewerbung (?:ab)?senden|candidati ora|postuler|finish application|complete application)\b",
    re.I,
)

_ACTION_FIELDS = {
    "click": ("element_id",),
    "fill": ("element_id", "value"),
    "select_option": ("element_id", "option_text", "value"),
    "press_key": ("element_id", "key"),
    "scroll": ("element_id",),
    "wait": (),
}


def _contradicts_policy(form: Any, field: Any, chosen: str) -> str:
    """Why a row the agent picked is not the engine's own policy answer, or ''.

    Lenovo: the currency answer was lost upstream, and the agent clicked
    "Australian Dollar" for a Romania job; it was sent (2026-11-14). Where the
    policy has an answer for the field, the agent may only pick that row.
    """
    try:
        from ..utils import find_option, normalize_text as _norm

        plan = form._agent_policy_plan(field)
        wanted = str((plan or {}).get("value") or "").strip()
        if not wanted or str((plan or {}).get("action") or "") not in {"select_option", "check"}:
            return ""
        row = find_option(wanted, list(field.options or [])) if field.options else wanted
        if row and _norm(str(row)) != _norm(str(chosen)) and _norm(wanted) != _norm(str(chosen)):
            return f"the policy answers this {str((plan or {}).get('intent') or '')} with {wanted[:40]!r}"
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_agent.policy_gate")
    return ""


_MONEY_ROW_RX = re.compile(
    r"\b(?:dollars?|euros?|pounds?(?: sterling)?|francs?|kron[ae]r?|zloty|koruna|forint|leu|lev|lira|dirham|rupees?|yen|yuan|pesos?|brazilian real|south african rand)\b"
    r"|(?<![A-Za-z])(?:EUR|USD|GBP|CHF|CAD|AUD|NZD|SEK|NOK|DKK|PLN|CZK|HUF|RON|BGN|TRY|AED|INR|JPY|CNY|SGD|HKD|ZAR)(?![A-Za-z])",
    re.I,
)


def _wrong_currency(form: Any, row: str) -> str:
    """The job's own currency when ``row`` names another one, or ''.

    Salute (ADP, Amsterdam): the currency list is a custom element no field
    reader sees; the agent clicked "United States Dollar ( USD )" beside the
    engine's 53,000 EUR figure and it was sent (2026-12-12).
    """
    row = str(row or "").split(" (in: ", 1)[0].strip()
    if not row or len(row) > 60 or re.search(r"\d", row) or not _MONEY_ROW_RX.search(row):
        return ""
    try:
        from .form_agent_v2 import plan_from_profile_object
        from .policy_compensation import _CURRENCY_NAMES

        plan = plan_from_profile_object(
            "SALARY_CURRENCY", options=[], profile=form.answer_engine.profile, job=form.job,
            required=True, question="Salary currency", profile_data=dict(form.profile_data or {}),
        )
        code = str((plan or {}).get("value") or "").strip().upper()
        if not code or "europe_default" in str((plan or {}).get("grounding_keys")):
            return ""  # country unknown: nothing to hold the row against
        name = _CURRENCY_NAMES.get(code, code)
        if re.search(rf"(?<![A-Za-z]){code}(?![a-z])", row) or name.lower() in row.lower() \
                or (code == "USD" and re.search(r"(?i)united states dollar", row)):
            return ""
        return f"{name} ({code})"
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_agent.currency_gate")
        return ""


_COUNTRY_ROWS = frozenset("""afghanistan|aland islands|albania|algeria|american samoa|andorra|angola|anguilla|antarctica|antigua and barbuda|argentina|armenia|aruba|australia|austria|azerbaijan|bahamas|bahrain|bangladesh|barbados|belarus|belgium|belize|benin|bermuda|bhutan|bolivia|bosnia and herzegovina|botswana|brazil|brunei|brunei darussalam|bulgaria|burkina faso|burundi|cambodia|cameroon|canada|cape verde|chad|chile|china|colombia|comoros|congo|costa rica|croatia|cuba|cyprus|czech republic|czechia|denmark|djibouti|dominica|dominican republic|ecuador|egypt|el salvador|estonia|eswatini|ethiopia|fiji|finland|france|gabon|gambia|georgia|germany|deutschland|ghana|greece|greenland|grenada|guatemala|guinea|guyana|haiti|honduras|hong kong|hungary|iceland|india|indonesia|iran|iraq|ireland|israel|italy|jamaica|japan|jordan|kazakhstan|kenya|kiribati|kosovo|kuwait|kyrgyzstan|laos|latvia|lebanon|lesotho|liberia|libya|liechtenstein|lithuania|luxembourg|macao|madagascar|malawi|malaysia|maldives|mali|malta|mauritania|mauritius|mexico|moldova|monaco|mongolia|montenegro|morocco|mozambique|myanmar|namibia|nepal|netherlands|new zealand|nicaragua|niger|nigeria|north macedonia|norway|oman|pakistan|palestine|panama|paraguay|peru|philippines|poland|portugal|puerto rico|qatar|romania|russia|russian federation|rwanda|saudi arabia|senegal|serbia|singapore|slovakia|slovenia|somalia|south africa|south korea|spain|sri lanka|sudan|suriname|sweden|switzerland|syria|taiwan|tajikistan|tanzania|thailand|togo|tunisia|turkmenistan|uganda|ukraine|united arab emirates|united kingdom|great britain|united states|united states of america|usa|uruguay|uzbekistan|venezuela|vietnam|yemen|zambia|zimbabwe""".split("|"))


def _foreign_country(row: str, asked: str) -> bool:
    """A country row that is not the applicant's, in their own country's list.

    dormakaba: the engine did not see the "Country" list; the agent opened it
    and chose "Algeria" (2026-12-20). Where the applicant wants to WORK is another matter.
    """
    from .semantic_base import normalize_text as _norm

    # "Argentina (+54)" is a phone code whatever the question is called: the
    # agent clicked it for a +90 number (MetLife, 2026-12-25).
    shown = str(row or "").split(" (in: ", 1)[0].strip()
    code = re.fullmatch(r"[^\d+]{2,60}\(?\+\s*(\d{1,4})\)?", shown) or re.fullmatch(r"\(?\+\s*(\d{1,4})\)?[^\d+]{0,60}", shown)
    if code and applicant.dial() and code.group(1) != str(applicant.dial()).lstrip("+"):
        return True
    name = _norm(shown)
    question = _norm(str(asked or ""))
    return (name in _COUNTRY_ROWS or bool(applicant.country(name))) and not applicant.own_country_key(name) and bool(re.search(r"\b(?:country|land|pays|pais|paese|ulke)\b", question)) \
        and not re.search(r"\b(?:work|job|prefer\w*|interested|apply(?:ing)?|position|vacancy|search|filter)\b", question)


def _engine_answer_stands(form: Any, detected: Any, new: str) -> str:
    """The engine's own accepted answer the agent is about to replace, or ''.

    Salute: "I am not fluent in Dutch ..." was on the page and accepted; the
    agent typed "Yes, fluent in local language" over it and it was sent
    (2026-12-12). An answer the page does not complain about is finished.
    """
    try:
        from .semantic_base import normalize_text as _norm

        given = str(getattr(form, "_completed_operations", {}).get(form._operation_key(detected)) or "")
        if not given or _norm(given) == _norm(new):
            return ""
        if str(getattr(detected, "error", "") or "").strip() or not getattr(detected, "valid", True):
            return ""
        # A LIMIT THE SITE STATED IS A COMPLAINT. Taleo lists "exceeds the
        # maximum length allowed (25)" at the top of the page, not on the box;
        # the 300-character answer "stood" and Cognizant looped (2026-12-20).
        try:
            limit = int(form._written_length_limit(detected) or 0)
        except Exception:  # noqa: BLE001
            limit = 0
        if limit and len(given) > limit >= len(str(new or "")):
            return ""
        return given if form._operation_already_accepted(detected) else ""
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_agent.engine_answer_gate")
        return ""


@dataclass(slots=True)
class PageAgentResult:
    progressed: bool = False
    outcome: str = ""
    steps: list[str] = field(default_factory=list)
    calls: int = 0


def _shape(observation: Any) -> tuple:
    fp = observation.fingerprint
    return (fp.url_path, fp.body_hash, fp.field_count, fp.unanswered_required,
            fp.error_signature, fp.state_signature)


#: What a site writes under any unanswered question; it never says which one.
_ERROR_ONLY_RX = re.compile(
    r"(?i)^\W*(?:this (?:info|information|field|question) is (?:required|mandatory)|required(?: field)?|"
    r"please (?:select|choose|enter|complete|answer)(?: an?| this)?(?: option| answer| value| field)?|"
    r"(?:yes|no|select one)|\s|[:.|*])*\W*$")


def _question_of(ref: Any) -> str:
    """The question a Yes/No control stands under, read from the page itself."""
    try:
        return str(ref.scope.locator(ref.selector).first.evaluate(r"""el => {
          const clean = s => String(s || '').replace(/\s+/g, ' ').trim();
          const bare = s => clean(s).replace(/\b(yes|no|select one|required)\b|this (info|field|question) is required|please select an option|[*:.|]/gi, ' ').replace(/\s+/g, ' ').trim();
          for (let n = el.parentElement, d = 0; n && d < 9; d += 1, n = n.parentElement) {
            const said = clean(n.innerText || n.textContent || '');
            if (said.length > 1500) return '';
            if (bare(said).length < 12) continue;
            // Two questions in one block say nothing about which one is meant.
            const yes = [...n.querySelectorAll('button,label,[role=radio],[role=button],input[type=radio]')]
              .filter(x => /^yes$/i.test(clean(x.innerText || x.value || ''))).length;
            return yes > 2 ? '' : said.slice(0, 700);
          }
          return '';
        }""", timeout=1500) or "")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_agent.question_of")
        return ""


def _describe_change(before: Any, after: Any) -> str:
    """What one step did to the page, in words the model can use."""
    b, a = before.fingerprint, after.fingerprint
    parts: list[str] = []
    if a.url_path != b.url_path:
        parts.append("page navigated")
    if a.field_count != b.field_count:
        parts.append(f"fields {b.field_count}->{a.field_count}")
    if a.unanswered_required != b.unanswered_required:
        parts.append(f"unanswered required {b.unanswered_required}->{a.unanswered_required}")
    if len(after.validation_messages) != len(before.validation_messages) or a.error_signature != b.error_signature:
        parts.append(f"warnings {len(before.validation_messages)}->{len(after.validation_messages)}")
    if not parts and (a.body_hash != b.body_hash or a.state_signature != b.state_signature):
        parts.append("page content changed")
    return ", ".join(parts) or "nothing changed"


class PageAgentMixin:
    """RecoveryCoordinator's multi-step page agent."""

    #: TOKENS ARE A NIGHT'S BUDGET, NOT A PAGE'S. Free routes ran dry by
    #: 13:30 on 2026-10-16 and every later field answer went blind. The agent
    #: is bounded three ways: calls per job, calls per run (process), and
    #: routes tried per step (a timeout chain of 20 s routes is time AND
    #: quota). A step costs ~2-3k input tokens.
    PAGE_AGENT_JOB_CALLS = 8
    PAGE_AGENT_RUN_CALLS = 400
    PAGE_AGENT_ROUTES_PER_STEP = 5

    def run_page_agent(
        self,
        page: Any,
        form: Any,
        *,
        job_id: str,
        ats: str,
        stage: str,
        trigger: str,
        failure_message: str,
        known_facts: dict[str, Any] | None = None,
        max_steps: int = 8,
        job_title: str = "",
        company: str = "",
    ) -> PageAgentResult:
        result = PageAgentResult()
        if not getattr(self, "enabled", False):
            result.outcome = "disabled"
            return result
        used = getattr(self, "_page_agent_calls_by_job", None)
        if not isinstance(used, dict):
            used = self._page_agent_calls_by_job = {}
        facts = sanitize_known_facts(dict(known_facts or {}))
        # A CAREER ROOT IS SEARCHED WITHOUT A MODEL. SuccessFactors links from
        # LinkedIn landed on careers?company=X with the posting id gone
        # (Capgemini, HAVI, DZ Bank, Technogym); the model could not type into
        # the site's keyword box, which the extractor rightly skips as site
        # furniture. The title is typed there and the matching posting opened.
        if job_title and trigger in {"application_entry_not_found", "action_not_found"}:
            if self._search_posting_by_title(page, job_title):
                result.progressed = True
                result.outcome = "searched"
                result.steps.append(f"searched '{job_title[:60]}'")
                print(f"      [PAGE-AGENT] ilan başlığıyla arandı ve açıldı: {job_title[:60]}", flush=True)
                return result
        history: list[dict[str, str]] = []
        start_shape: tuple | None = None
        quiet_steps = 0
        turned_page = ""  # the address a Next was pressed on
        previous = None
        for step in range(1, max_steps + 1):
            # THE APPLICATION ALREADY WENT: the dialog saying so is the
            # engine's to read, never a notice to click away (Deel/Syone:
            # "Close success modal" -> the site moved on to another posting).
            try:
                from ..ats.flow.action import _SUCCESS_MODAL_RX
                said = str(page.evaluate(
                    "() => { const s = window.__EAA && window.__EAA.surface ? window.__EAA.surface() : null;"
                    " return s ? String(s.innerText || '').slice(0, 2000) : ''; }"
                ) or "")
                if said and _SUCCESS_MODAL_RX.search(said):
                    print("      [PAGE-AGENT] başarı penceresi açık; başvuru gitmiş, ajan duruyor", flush=True)
                    result.outcome = "done"
                    result.progressed = True
                    break
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "page_agent.success_modal")
            if used.get(job_id, 0) >= self.PAGE_AGENT_JOB_CALLS:
                result.outcome = "budget"
                break
            if sum(used.values()) >= self.PAGE_AGENT_RUN_CALLS:
                if not getattr(self, "_page_agent_run_cap_told", False):
                    self._page_agent_run_cap_told = True
                    print(f"      [PAGE-AGENT] bu çalışmanın {self.PAGE_AGENT_RUN_CALLS} çağrılık bütçesi doldu; ajan kapandı", flush=True)
                result.outcome = "budget"
                break
            try:
                observer = PageObserver(
                    page, form=form,
                    limits=ObserverLimits(
                        max_input_chars=9_000, max_fields=24, max_actions=26,
                        max_options=8, max_events=4,
                    ),
                )
                observation = observer.observe(
                    ats=ats, stage=stage, result_code=trigger,
                    failure_message=failure_message, profile_facts=facts,
                    unresolved_only=False,
                )
            except Exception as exc:  # noqa: BLE001
                result.outcome = f"observe_failed:{type(exc).__name__}"
                break
            if start_shape is None:
                start_shape = _shape(observation)
                repeated: dict[tuple[str, str, str], int] = {}
            if previous is not None and history:
                history[-1]["result"] = _describe_change(previous, observation)
                quiet_steps = quiet_steps + 1 if history[-1]["result"] == "nothing changed" else 0
                # A NEW STEP IS THE ENGINE'S TO ANSWER. BNY (Oracle): called for one
                # box, the agent pressed NEXT and went on into the next page, where
                # it told a bank he had been barred by a regulator (2026-12-26).
                if turned_page and (
                        turned_page != str(page.url) or (
                            not observation.validation_messages
                            and previous.fingerprint.field_count != observation.fingerprint.field_count)):
                    print("      [PAGE-AGENT] yeni adıma geçildi; soruları motor cevaplar", flush=True)
                    result.outcome = "steps"
                    break
                turned_page = ""
                if quiet_steps >= 3:
                    result.outcome = "stalled"
                    break
            payload = {
                "goal": "Clear what blocks this application page so the engine can submit it.",
                "job": {"title": job_title[:120], "company": company[:80]},
                "engine_stuck_on": f"{trigger}: {failure_message}"[:300],
                "history": history[-6:],
                "page": observation.to_payload(),
            }
            decision = self._page_agent_decide(payload, job_id, used, result)
            if decision is None:
                result.outcome = result.outcome or "no_model"
                break
            name = str(decision.get("action") or "").strip().casefold()
            reason = str(decision.get("reason") or "")[:120]
            target = ""
            ref = observer.registry.get(str(decision.get("element_id") or ""))
            if ref is not None:
                context = ""
                for item in observation.actions:
                    if item.element_id == ref.element_id:
                        context = item.context
                target = f"{ref.label}" + (f" (in: {context})" if context else "")
            # A YES/NO IS ANSWERED BY ITS QUESTION, never by "This info is required".
            unnamed = False
            if name == "click" and ref is not None and re.fullmatch(r"(?i)\s*(?:yes|no)\s*", str(ref.label or "")):
                shown = target.split(" (in: ", 1)[1].rstrip(")") if " (in: " in target else ""
                if _ERROR_ONLY_RX.match(shown) or len(shown) >= 60:  # the observer cuts long questions
                    asked_here = _question_of(ref)
                    unnamed = not asked_here and bool(_ERROR_ONLY_RX.match(shown))
                    target = f"{ref.label} (in: {asked_here})" if asked_here else target
            print(f"      [PAGE-AGENT] adım {step}: {name} {target[:80]!r} — {reason}", flush=True)
            obs.event("ai.page_agent_step", step=step, action=name, target=target[:120], reason=reason)
            if name in {"done", "manual_required"}:
                result.outcome = name
                break
            # THE SAME PRESS A THIRD TIME IS A LOOP, whatever the page changes
            # around it: one radio row was clicked seven times (2026-12-25).
            pressed = (name, target, str(decision.get("value") or decision.get("option_text") or ""))
            repeated[pressed] = repeated.get(pressed, 0) + 1
            if name in {"click", "fill", "select_option"} and repeated[pressed] >= 3:
                result.outcome = "stalled"
                break
            if unnamed:
                print("      [PAGE-AGENT] reddedildi: sorusu okunamayan Yes/No")
                history.append({"step": str(step), "did": f"click {target}"[:160],
                                "result": "refused: the question of this Yes/No is not visible; the engine answers it"})
                obs.event("ai.page_agent_unnamed_choice_refused", target=target[:120], reason=reason)
                previous = None
                continue
            # FILES ARE THE ENGINE'S. A click on "Upload" opens the operating
            # system's file dialog, which nothing here can answer (Deel).
            # THE SEND IS THE ENGINE'S. Poolar's "Upload + Send" and HPA's
            # "Senden" were pressed by the agent past every submit gate; the
            # agent answers done and the engine presses it after its checks.
            # A bare "Apply" under a filled form sends it (Allianz,
            # SuccessFactors, 2026-11-14); on a posting it opens the form.
            bare_apply = bool(re.fullmatch(r"\s*(?:apply|bewerben|postuler|candidatar|aplicar)\s*", target.split(" (in:")[0], re.I)) \
                and bool(getattr(form, "_completed_operations", None))
            if name == "click" and (bare_apply or _SEND_RX.search(target.split(" (in:")[0])):
                history.append({"step": str(step), "did": f"click {target}"[:160],
                                "result": "refused: submitting is done by the engine; answer done"})
                previous = None
                continue
            # A BOT CHECK IN WORDS IS THE PERSON'S ("Are you an LLM?").
            if BOT_QUESTION.match(target.split(" (in:")[0].strip()) or (
                    ARBITRATION.search(target) and not accepts_arbitration()):
                history.append({"step": str(step), "did": f"{name} {target}"[:160],
                                "result": "refused: only the person answers this; answer manual_required"})
                previous = None
                continue
            # A DECOY LEAVES THE APPLICATION. RFA (Greenhouse): the agent pressed
            # "Autofill my application" to fill one address box and the job
            # ended on a MyGreenhouse sign-in (2026-12-21).
            if name == "click" and target:
                from ..action_words import is_decoy as _is_decoy
                if _is_decoy(target.split(" (in:")[0]):
                    history.append({"step": str(step), "did": f"click {target}"[:160],
                                    "result": "refused: this control leaves the application form; fill the field instead"})
                    previous = None
                    continue
            # ...AND SO DOES A LINK TO ANOTHER POSTING: "application form" led to
            # the employer's spontaneous application (2026-12-26).
            if name == "click" and ref is not None and getattr(ref, "selector", ""):
                away = ""
                try:
                    from ..probe.starter import leads_to_another_posting
                    away = leads_to_another_posting(
                        ref.scope.locator(ref.selector).first.get_attribute("href", timeout=800) or "")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "page_agent.href")
                if away:
                    history.append({"step": str(step), "did": f"click {target}"[:160],
                                    "result": "refused: this link opens a different posting; stay on this one"})
                    previous = None
                    continue
            # THE CAREER SITE'S JOB SEARCH IS NOT THE APPLICATION. Arup (Taleo):
            # the agent left a half-filled application through "JOB SEARCH",
            # searched for the title, and the engine then filled the search and
            # job-alert boxes (2026-12-22).
            if name in {"click", "fill"} and re.match(
                    r"(?i)\s*(?:job search|search (?:for )?jobs|find jobs|browse jobs|all jobs|view all jobs|"
                    r"search openings|jobsuche|stellensuche|stellenangebote)\b", target.split(" (in:")[0]):
                history.append({"step": str(step), "did": f"{name} {target}"[:160],
                                "result": "refused: the job search leaves this application; continue the application page or answer done"})
                obs.event("ai.page_agent_job_search_refused", target=target[:120])
                previous = None
                continue
            # An uploaded file's name downloads it: UTenn's Oracle page became
            # /downloader and the filled form was gone (2026-12-25).
            if name == "click" and (_UPLOAD_RX.search(target) or re.search(
                    r"(?i)\.(?:pdf|docx?|rtf|odt)\s*$", target.split(" (in:")[0])):
                history.append({"step": str(step), "did": f"click {target}"[:160],
                                "result": "refused: uploads are done by the engine, not by clicks"})
                previous = None
                continue
            if name not in _ACTION_FIELDS:
                history.append({"step": str(step), "did": f"invalid action {name}", "result": "refused"})
                continue
            raw: dict[str, Any] = {"action": name, "observation_id": observation.observation_id}
            for key in _ACTION_FIELDS[name]:
                value = str(decision.get(key) or "")
                if value:
                    raw[key] = value
            if name == "wait":
                raw["milliseconds"] = 1500
            did = f"{name} {target}".strip() + (f" = {raw.get('value') or raw.get('option_text')}" if raw.get("value") or raw.get("option_text") else "")
            lie = ""  # Cpl: a fill with no detected field read it unset (UnboundLocalError)
            # LEGAL STATUS IS NEVER THE AGENT'S TO SET. edara (Oracle): the agent
            # opened the Turkish citizenship card and chose "Expired" for
            # Citizenship Status to clear "Fields to fix" (2026-11-18). Any
            # click/fill/select inside a citizenship, nationality, visa, permit,
            # residency or work-authorisation question is refused outright.
            if name in {"click", "fill", "select_option"}:
                _scope_text = " ".join([
                    target,
                    str(getattr(getattr(ref, "detected", None), "label", "") or "") if ref is not None else "",
                ])
                if re.search(
                    r"(?i)\b(citizenship|nationality|staatsangeh|vatanda[sş]l[ıi]k|visa|work permit|residence permit|"
                    r"residency status|immigration|work authori[sz]ation|right to work|authori[sz]ed to work|"
                    r"eligible to work|legally (?:permitted|eligible|authori[sz]ed)|sponsorship)\b", _scope_text
                ) and not re.search(r"(?i)^\s*(?:save|ok|done|close|cancel|edit)\b", target):
                    history.append({"step": str(step), "did": f"{name} {target}"[:160],
                                    "result": "refused: legal-status questions are answered only by the engine's policy"})
                    obs.event("ai.page_agent_legal_refused", target=target[:160])
                    previous = None
                    continue
                # No profile fact fills an apartment number or a third address line:
                # "to stop skip loop" the agent invented one (2026-12-26).
                if name == "fill":
                    from .intent_history import asks_current_pay

                    if asks_current_pay(target.split(" (in:")[0]):
                        history.append({"step": str(step), "did": f"fill {target}"[:160],
                                        "result": "refused: a past or current salary is a record only the engine writes; answer manual_required if it blocks"})
                        obs.event("ai.page_agent_past_salary_refused", target=target[:80])
                        previous = None
                        continue
                    # HIS OWN POSTAL CODE OR NONE: a US-only zip box was given "a
                    # valid Dallas zip code" by the agent (2026-12-28).
                    own_zip = str(((form.profile_data or {}).get("personal") or {}).get("postal_code") or "")
                    typed = re.sub(r"\W", "", str(raw.get("value") or ""))
                    if own_zip and typed and typed != re.sub(r"\W", "", own_zip) and re.match(
                            r"(?i)\W*(?:zip|postal|post ?code|postleitzahl|plz|posta kodu|code postal)\b", target):
                        print("      [PAGE-AGENT] reddedildi (kayıttaki posta kodu değil)")
                        history.append({"step": str(step), "did": f"fill {target}"[:160],
                                        "result": "refused: only the applicant's own postal code may be written; answer manual_required if the box refuses it"})
                        obs.event("ai.page_agent_postal_refused", target=target[:80])
                        previous = None
                        continue
                    from .intent_profile import _own_profile_intent

                    if _own_profile_intent(target.split(" (in:")[0]) == "ADDRESS_EXTRA_LINE":
                        history.append({"step": str(step), "did": f"fill {target}"[:160],
                                        "result": "refused: this optional address line stays empty; fix something else"})
                        obs.event("ai.page_agent_address_line_refused", target=target[:80])
                        previous = None
                        continue
                own_address = applicant.own_email(raw.get("value"), _scope_text) if name == "fill" else ""
                if own_address:
                    print("      [PAGE-AGENT] e-posta kayıttakiyle değiştirildi")
                    raw["value"] = own_address
                chosen_row = target if name == "click" else str(raw.get("option_text") or raw.get("value") or "")
                asked = " ".join([_scope_text.split(" (in: ", 1)[-1] if " (in: " in _scope_text or name != "click" else "",
                                  str(history[-1].get("did") or "") if history else ""])
                from .answer_truth import agent_lie

                row_text, _, row_group = chosen_row.partition(" (in: ")
                # "group (error text)" and "help | question" are how the
                # observer names a row's question.
                lie = agent_lie((row_group or _scope_text).rstrip(") "), row_text.strip(), dict(form.profile_data or {})) \
                    if name in {"click", "select_option", "fill"} else ""
                if lie:
                    print(f"      [PAGE-AGENT] reddedildi (kayıt): {did[:120]}")
                    history.append({"step": str(step), "did": did[:160], "result": f"refused: {lie}"})
                    obs.event("ai.page_agent_record_refused", target=chosen_row[:120], reason=lie[:120])
                    previous = None
                    continue
                if _foreign_country(chosen_row, asked):
                    print(f"      [PAGE-AGENT] reddedildi (başvuranın ülkesi {applicant.home().name}): {did[:120]}")
                    history.append({"step": str(step), "did": did[:160],
                                    "result": f"refused: the applicant lives in {applicant.home().english}; choose that row"})
                    obs.event("ai.page_agent_country_refused", target=chosen_row[:80])
                    previous = None
                    continue
                own_money = _wrong_currency(form, target if name == "click" else str(raw.get("option_text") or raw.get("value") or ""))
                if own_money:
                    print(f"      [PAGE-AGENT] reddedildi (para birimi {own_money}): {did[:120]}")
                    history.append({"step": str(step), "did": did[:160],
                                    "result": f"refused: the salary figure is in {own_money}; choose that row"})
                    obs.event("ai.page_agent_currency_refused", target=target[:120], expected=own_money)
                    previous = None
                    continue
                if name != "click" and ref is not None and getattr(ref, "detected", None) is not None:
                    stands = _engine_answer_stands(form, ref.detected, str(raw.get("value") or raw.get("option_text") or ""))
                    if stands:
                        print(f"      [PAGE-AGENT] reddedildi (motorun cevabı duruyor): {did[:120]}")
                        history.append({"step": str(step), "did": did[:160],
                                        "result": f"refused: already answered correctly with {stands[:40]!r}; fix something else"[:160]})
                        obs.event("ai.page_agent_overwrite_refused", target=target[:120], kept=stands[:120])
                        previous = None
                        continue
            # A CLICK ON AN OPTION IS AN ANSWER TOO. Camunda: the agent clicked
            # "Yes" under "Are you legally eligible to work in the country...",
            # then "I am a citizen / permanent resident" (2026-11-14) -- the
            # gate below read only fill/select_option.
            if name == "click" and ref is not None:
                try:
                    from ..form_engine.answer_selection import _false_legal_claim
                    from .semantic_base import normalize_text

                    question = normalize_text(target.split(" (in: ", 1)[1].rstrip(")")) if " (in: " in target else ""
                    option = normalize_text(str(ref.label or "").strip().rstrip("…."))[:60]
                    for detected in form.extract_fields():
                        label = normalize_text(str(detected.label or ""))
                        if not label or not option or (question and not (
                            question.startswith(label[:70]) or label.startswith(question[:70])
                        )):
                            continue
                        full = next((str(o) for o in (detected.options or [])
                                     if normalize_text(str(o)).startswith(option)), "")
                        if not full:
                            continue
                        lie = _false_legal_claim(form, detected, full) or ""
                        # THE ENGINE'S LEGAL ANSWER IS NOT THE AGENT'S TO FLIP.
                        # Camunda's "legally eligible ... the country where
                        # you're planning to work from" names no country, so
                        # Yes is not provably false -- the agent still turned
                        # the policy's No into Yes to unlock a follow-up.
                        if not lie:
                            from .legal_claim import read_legal_claim

                            given = getattr(form, "_completed_operations", {}).get(form._operation_key(detected))
                            if (
                                given and normalize_text(str(given)) != normalize_text(full)
                                and (
                                    read_legal_claim(str(detected.label or ""), str(detected.context_text or "")) is not None
                                    or re.search(r"(?i)\b(eligib\w*|authori[sz]\w*|permit|visa|sponsor\w*|citizen\w*|right to work|legally)\b",
                                                 str(detected.label or ""))
                                )
                            ):
                                lie = f"the engine answered this legal question {str(given)[:40]!r}"
                        if not lie:
                            lie = _contradicts_policy(form, detected, full)
                        break
                    # THE RECORD IS NOT THE AGENT'S TO CLAIM. Hydro (2026-11-28):
                    # "Yes (in: Are you fluent in Dutch and in English?)" with no
                    # Dutch on record. Read from the question text alone: the
                    # UI5 radio group is not always an extracted field.
                    if not lie and question and option:
                        from .answer_truth import expected_yes_no, polarity

                        verdict = expected_yes_no(question, getattr(form, "profile_data", {}) or {})
                        said = polarity(option)
                        if verdict and said in {"yes", "no"} and said != verdict[0]:
                            lie = f"record says {verdict[0]} ({verdict[1]})"
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "page_agent.click_legal_gate")
                    lie = ""
                if lie:
                    history.append({"step": str(step), "did": f"click {target}"[:160],
                                    "result": f"refused: false legal claim ({str(lie)[:80]}); leave it as the engine answered"})
                    obs.event("ai.page_agent_lie_refused", target=target[:120], reason=str(lie)[:160])
                    previous = None
                    continue
            # THE AGENT TELLS NO LIE THE ENGINE WOULD NOT. Marriott (Oracle):
            # "Fix work authorization to Yes for applicant's country" -- the
            # agent turned the engine's No into a right-to-work claim
            # (2026-10-28). Its writes pass the same last gate as every answer.
            if name in {"fill", "select_option"} and ref is not None and getattr(ref, "detected", None) is not None:
                try:
                    from ..form_engine.answer_selection import _false_legal_claim
                    from .semantic_base import normalize_text

                    lie = _false_legal_claim(form, ref.detected, str(raw.get("value") or raw.get("option_text") or ""))
                    if not lie and name == "select_option":
                        lie = _contradicts_policy(form, ref.detected, str(raw.get("value") or raw.get("option_text") or ""))
                    if not lie:
                        # The record, as on the click path (Hydro: Dutch fluency).
                        from .answer_truth import expected_yes_no, polarity

                        verdict = expected_yes_no(normalize_text(str(ref.detected.label or "")),
                                                  getattr(form, "profile_data", {}) or {})
                        said = polarity(str(raw.get("value") or raw.get("option_text") or ""))
                        if verdict and said in {"yes", "no"} and said != verdict[0]:
                            lie = f"record says {verdict[0]} ({verdict[1]})"
                    # Zscaler: the agent typed "Maslak Mah. Buyukdere Cad.
                    # No: 255, Sariyer, 34398" -- an address nobody has. A
                    # profile box takes the profile's own value or nothing.
                    # Helsing: a radio whose only label is "No Yes" got Yes
                    # from the agent; nobody knows what it asked.
                    label_words = set(normalize_text(str(ref.detected.label or "")).split())
                    option_words = set(normalize_text(" ".join(str(o) for o in (ref.detected.options or []))).split())
                    if not lie and label_words and label_words <= (option_words | {"yes", "no", "select", "one", "option"}):
                        lie = "a question with no words of its own"
                    semantic = form._semantic_profile_kind(ref.detected)
                    if not lie and semantic in {
                        "street_address", "city", "state", "postal_code", "phone", "email",
                        "first_name", "last_name", "full_name", "date_of_birth",
                    }:
                        own = str(form._deterministic_profile_answer(ref.detected) or "")
                        typed = str(raw.get("value") or raw.get("option_text") or "")
                        if normalize_text(typed) != normalize_text(own):
                            lie = f"profile {semantic} is {own[:60]!r}"
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "page_agent.legal_gate")
                    lie = ""
            # A NUMBER OR ADDRESS NOBODY HAS. meteocontrol: the agent typed
            # "+905555555555" into Phone Number -- the target had no detected
            # field, so the profile check above never ran (2026-11-01). The
            # value's own shape names it: a phone or e-mail must be their.
            if name == "fill" and not locals().get("lie"):
                typed = str(raw.get("value") or "").strip()
                personal = dict((getattr(form, "profile_data", None) or {}).get("personal") or {})
                mine_phone = re.sub(r"\D", "", str(personal.get("phone") or ""))
                mine_mail = str(personal.get("email") or "").strip().casefold()
                digits = re.sub(r"\D", "", typed)
                if mine_phone and re.fullmatch(r"[+\d][\d\s().-]{6,}", typed) and (typed.startswith("+") or len(digits) >= 10) \
                        and not digits.endswith(mine_phone[-9:]):
                    lie = f"profile phone is {mine_phone!r}"
                elif mine_mail and re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", typed, re.I) and typed.casefold() != mine_mail:
                    lie = f"profile email is {mine_mail!r}"
                if locals().get("lie"):
                    print(f"      [PAGE-AGENT] reddedildi ({lie}): {did[:120]}")
                    history.append({"step": str(step), "did": did[:160],
                                    "result": f"refused: untrue statement ({lie}); leave this answer as the engine wrote it"[:160]})
                    previous = None
                    continue
                if lie:
                    print(f"      [PAGE-AGENT] reddedildi ({lie}): {did[:120]}")
                    history.append({"step": str(step), "did": did[:160],
                                    "result": f"refused: untrue statement ({lie}); leave this answer as the engine wrote it"[:160]})
                    previous = None
                    continue
            # A BOX THAT DENIES THE RECORD IS A LIE, NOT A SHORTCUT. Bending
            # Spoons: the degree editor was left unfilled, so the agent ticked
            # "I don't have any degrees" to clear the warning (2026-11-09). The
            # applicant has a degree and work history; this box is never their.
            if name in {"click", "check", "select", "select_option"}:
                said = f"{did} {raw.get('target') or ''} {raw.get('option_text') or ''} {raw.get('value') or ''}"
                if re.search(
                    r"(?i)\b(?:i\s+)?(?:don'?t|do\s+not|have\s+no|haven'?t)\s+(?:have\s+)?(?:any\s+|a\s+)?"
                    r"(?:university\s+|college\s+|academic\s+)?(?:degrees?|diploma|education|work\s+experience|professional\s+experience|experience)\b"
                    r"|\bno\s+(?:university\s+|college\s+)?(?:degrees?|diploma|formal\s+education|work\s+experience)\b",
                    said,
                ):
                    lie = "the applicant has a degree and work experience (profile education/experience)"
                    print(f"      [PAGE-AGENT] reddedildi ({lie}): {did[:120]}")
                    history.append({"step": str(step), "did": did[:160],
                                    "result": "refused: untrue statement; fill the degree/experience entry from the profile instead"[:160]})
                    previous = None
                    continue
            executor = ActionExecutor(
                page, observer.registry, form=form,
                policy=ExecutorPolicy(
                    allow_visual_click=False,
                    allow_final_submit_click=False,
                    allow_account_sensitive_actions=False,
                    settle_ms=700,
                ),
                viewport=observation.viewport,
            )
            address = str(page.url)
            try:
                before_pages = set(page.context.pages)
            except Exception:  # noqa: BLE001
                before_pages = set()
            try:
                action = parse_action(raw)
                execution = executor.execute(action, confidence=0.9)
            except ExecutionRefused as exc:
                history.append({"step": str(step), "did": did[:160], "result": f"refused: {exc}"[:160]})
                previous = None
                continue
            if execution.refused or not execution.executed:
                history.append({"step": str(step), "did": did[:160],
                                "result": f"refused: {execution.error}"[:160]})
                previous = None
                continue
            # THE AGENT'S ANSWER IS THE OPERATOR'S ANSWER. Michael Page wanted
            # digits in "Gewünschte Mindestvergütung"; the agent typed them,
            # the engine resumed, disagreed with the live value and wrote its
            # "70,000 EUR gross" back. A field the agent wrote is locked like
            # a field the person fixed by hand.
            if name in {"fill", "select_option"} and ref is not None and getattr(ref, "detected", None) is not None:
                try:
                    written = str(raw.get("value") or raw.get("option_text") or "")
                    key = form._operation_key(ref.detected)
                    form._manual_locked_operations[key] = written
                    form._completed_operations[key] = written
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "page_agent.lock_answer")
            result.steps.append(did[:160])
            history.append({"step": str(step), "did": did[:160], "result": "?"})
            turned_page = address if name == "click" and bool(_next_pattern().match(re.sub(r"[^\w &-]+", " ", target.split(" (in:")[0]).strip())) else ""
            previous = observation
            # A CONSENT LINK THE AGENT OPENED IS ACCEPTED BY THE ENGINE.
            # Allianz (SuccessFactors) opens its required "Consent to create
            # my candidate profile" dialog only once the form is complete; the
            # agent opened it and clicked the link behind it seven times
            # (2026-11-14). The engine's accepter presses its Proceed/Accept.
            if name == "click" and re.search(r"(?i)consent|privacy|data protection|datenschutz", target):
                try:
                    page.wait_for_timeout(900)
                    if form.accept_privacy_dialog():
                        history[-1]["result"] = "privacy dialog accepted by the engine"
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "page_agent.privacy_dialog")
            # A CLICK THAT OPENS A TAB MOVED THE APPLICATION THERE. BNP's
            # "APPLY (OPENS IN A NEW TAB)" was pressed three times; each tab
            # was left behind, read as a page that did not change, and closed
            # as a stray at the end. The application tab follows it, as
            # _click_and_wait does for the engine's own clicks.
            if name == "click" and before_pages:
                try:
                    page.wait_for_timeout(800)
                    popups = [p for p in page.context.pages if p not in before_pages and not p.is_closed()]
                    popup = popups[-1] if popups else None
                    if popup is not None:
                        try:
                            popup.wait_for_load_state("domcontentloaded", timeout=8_000)
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "page_agent.popup_load")
                        popup_url = str(popup.url or "")
                        if popup_url and popup_url != "about:blank":
                            popup.close()
                            page.goto(popup_url, wait_until="domcontentloaded", timeout=60_000)
                            print(f"      [PAGE-AGENT] yeni sekme başvuru sekmesine alındı: {popup_url[:100]}", flush=True)
                            result.progressed = True
                            break
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "page_agent.popup_adopt")
            try:
                page.wait_for_timeout(500)
            except Exception:  # noqa: BLE001
                break
        # Progress is the page itself: anything the steps changed is handed
        # back for the engine to read from the first step.
        if start_shape is not None and result.steps:
            try:
                final = PageObserver(page, form=form, limits=ObserverLimits(max_input_chars=6_000)).observe(
                    ats=ats, stage=stage, unresolved_only=False,
                )
                result.progressed = _shape(final) != start_shape
            except Exception:  # noqa: BLE001
                result.progressed = True
        obs.event("ai.page_agent_end", outcome=result.outcome, progressed=result.progressed,
                  steps=len(result.steps), calls=result.calls)
        print(f"      [PAGE-AGENT] bitti: {result.outcome or 'steps'}; ilerleme={'evet' if result.progressed else 'hayır'} "
              f"({len(result.steps)} adım, {result.calls} çağrı)", flush=True)
        return result

    _SEARCH_JS = r"""
    (title) => {
      const norm = v => String(v || '').toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
        .replace(/\([^)]*\)/g, ' ').replace(/[^a-z0-9]+/g, ' ').trim();
      const shown = el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
      const boxRx = /keyword|search|such|cerca|buscar|zoek|recherche|szukaj|haku/i;
      const box = [...document.querySelectorAll('input[type=text],input[type=search],input:not([type])')]
        .filter(shown).find(el => boxRx.test([el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
          el.closest('label,div,td')?.innerText?.slice(0, 80), el.closest('tr')?.innerText?.slice(0, 80),
          el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.innerText : ''].join(' ')));
      if (!box) return '';
      box.setAttribute('data-eaa-site-search', '1');
      return 'ok';
    }
    """

    _RESULT_JS = r"""
    (title) => {
      const norm = v => String(v || '').toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
        .replace(/\([^)]*\)/g, ' ').replace(/[^a-z0-9]+/g, ' ').trim();
      const want = norm(title).split(' ').filter(w => w.length > 1);
      const shown = el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
      let best = null, bestScore = 0;
      for (const a of document.querySelectorAll('a[href]')) {
        if (!shown(a)) continue;
        const words = new Set(norm(a.innerText).split(' '));
        if (!words.size) continue;
        const hit = want.filter(w => words.has(w)).length / Math.max(1, want.length);
        if (hit > bestScore) { best = a; bestScore = hit; }
      }
      if (!best || bestScore < 0.75) return '';
      best.setAttribute('data-eaa-search-hit', '1');
      return best.innerText.trim().slice(0, 120);
    }
    """

    def _search_posting_by_title(self, page: Any, job_title: str) -> bool:
        try:
            if not page.evaluate(self._SEARCH_JS, job_title):
                return False
            box = page.locator('[data-eaa-site-search="1"]').first
            box.fill(job_title[:80], timeout=3000)
            box.press("Enter", timeout=2000)
            page.wait_for_timeout(3500)
            hit = str(page.evaluate(self._RESULT_JS, job_title) or "")
            if not hit:
                # Enter did not run it (SuccessFactors' classic search): the
                # page's own search button does.
                button = page.locator(
                    "button, input[type=submit], input[type=button], a[role=button]"
                ).filter(has_text=re.compile(r"^\s*(search jobs|search|suchen|jobs suchen|cerca|buscar|zoeken|rechercher|szukaj)\s*$", re.I)).first
                if button.count():
                    button.click(timeout=3000)
                    page.wait_for_timeout(3500)
                    hit = str(page.evaluate(self._RESULT_JS, job_title) or "")
            if not hit:
                return False
            page.locator('[data-eaa-search-hit="1"]').first.click(timeout=5000)
            page.wait_for_timeout(3000)
            obs.event("ai.page_agent_site_search", title=job_title[:120], hit=hit[:120])
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "page_agent.search_posting_by_title")
            return False

    def _page_agent_decide(
        self, payload: dict[str, Any], job_id: str, used: dict[str, int], result: PageAgentResult,
    ) -> dict[str, Any] | None:
        """One step from the strongest route that answers."""
        factory = self._provider_factory()
        messages = [
            {"role": "system", "content": PAGE_AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        tried = 0
        for role in by_health(PROFESSIONAL_TEXT_CASCADE_ROLES, self.config.model_for):
            model = self.config.model_for(role)
            if model is None:
                continue
            if self._transport is None and rate_limited_for_run(model):
                continue
            if tried >= self.PAGE_AGENT_ROUTES_PER_STEP:
                break
            tried += 1
            began = time.monotonic()
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    messages,
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=_SCHEMA if model.response_mode == "strict_json_schema" else None,
                    max_tokens=300,
                )
                used[job_id] = used.get(job_id, 0) + 1
                result.calls += 1
                data = response.json()
                if isinstance(data, dict) and data.get("action"):
                    return data
            except ProviderError as exc:
                self.log(f"[PAGE-AGENT] {role} unavailable: {getattr(exc, 'category', type(exc).__name__)} "
                         f"({time.monotonic() - began:.1f}s)")
                continue
            except Exception as exc:  # noqa: BLE001
                self.log(f"[PAGE-AGENT] {role} failed: {type(exc).__name__}: {exc}")
                continue
        result.outcome = "no_model"
        return None
