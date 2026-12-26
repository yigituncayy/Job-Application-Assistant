"""Workday's My Information page, written out control by control.

THIS FILE IS NOT GENERIC AND IS NOT MEANT TO BE. Everything below was read
off Aristocrat's live My Information step and is addressed by the id Workday
itself puts on the control, because on that page a label is not evidence:
immediately after "Apply Manually" the `label[for]` relations have not been
drawn yet, and the shared extractor named BOTH `phoneNumber--phoneType` and
`phoneNumber--countryPhoneCode` "Phone Number" from the section heading. Every
answer then landed on the same question, and the applicant's phone number was
submitted as "Türkiye (+90)" until the site refused it.

`phoneNumber--countryPhoneCode` is never ambiguous. So the page is answered
here, by id, question by question, and each answer is verified against what
the control shows afterwards. The generic engine is told what was filled and
leaves those controls alone; nothing in this module reaches into it.

The page, in the order Workday draws it::

    How Did You Hear About Us?*                 prompt   Job Board > LinkedIn
    Have you previously worked for <company>?*  radio    No
    Country*                                    listbox  Türkiye
    Given Name*                                 text     profile
    Family Name*                                text     profile
    I have a preferred name                     checkbox left alone
    Street Name                                 text     profile
    Postal Code                                 text     profile
    Neighborhood or City                        text     profile
    Email*                                      text     profile
    Phone Device Type*                          listbox  Mobile
    Country Phone Code*                         prompt   Türkiye (+90)
    Phone Number*                               text     profile
    Phone Extension                             --       left empty
"""

from __future__ import annotations

from app import applicant

import re

from playwright.sync_api import Page

from .... import obs
from . import workday_widgets as widgets

#: The applicant's own answers to the questions that are not personal data.
#: A dial code is written exactly as Workday writes it, because the chip is
#: compared literally.
SOURCE_PATH: tuple[str, ...] = ("Job Board", "LinkedIn")
#: Each answer in the words each tenant language writes it (en-US first).
DEVICE_TYPE: tuple[str, ...] = (
    "Mobile", "Mobil", "Mobiltelefon", "Handy", "Mobile Phone", "Cell / Mobile", "Personal Mobile Phone", "Cell", "Cellular",
    # Oak Valley Health: "Landline / Mobile (SMS Capable)" -- compared
    # literally, "Mobile" found no row and Next stayed blocked (2026-11-20).
    "Mobile (SMS Capable)", "Personal Mobile", "Personal Cell", "Cell Phone", "Mobile/Cell",
    "Mobile Telephone", "Home Cellular", "Mobile Personal", "Mobile - Personal", "Mobile (Personal)", "Personal - Mobile",
    "Portable", "Téléphone mobile", "Mobiel", "Cellulare", "Móvil", "Celular",
    "Telefon komórkowy", "Cep Telefonu",
)
#: Legal-name prefix (Sky: required "Prefix", the run stopped on it). The
#: record's honorific in each tenant language; asked only when rendered.
PREFIX = "honorific"
_HONORIFICS = {
    "mr": ("Mr", "Mr.", "Herr", "M.", "Sig.", "Sr.", "Dhr.", "Pan", "Bay"),
    "ms": ("Ms", "Ms.", "Frau", "Mme", "Sig.ra", "Sra.", "Mevr.", "Pani", "Bayan", "Mrs", "Mrs.", "Miss"),
    "mrs": ("Mrs", "Mrs.", "Frau", "Mme", "Sig.ra", "Sra.", "Mevr.", "Pani", "Bayan", "Ms", "Ms."),
    "miss": ("Miss", "Ms", "Ms.", "Frau", "Mlle", "Mme"),
    "mx": ("Mx", "Mx."),
}
COUNTRY = "country"
DIAL_CODE = "dial"

#: Workday's radio group for the previous-employment question. The words
#: "Yes"/"No" live only in the <label for>; the input carries true/false.
PREVIOUS_WORKER_GROUP = "candidateIsPreviousWorker"
PREVIOUS_WORKER_ANSWER = "false"

#: id -> (question as the page writes it, how to answer it, what to answer).
#: "profile" answers are looked up in the applicant's own record.
PLAN: tuple[tuple[str, str, str, str], ...] = (
    ("source--source", "How Did You Hear About Us?", "prompt", "source"),
    (PREVIOUS_WORKER_GROUP, "Have you previously worked for us?", "radio", PREVIOUS_WORKER_ANSWER),
    ("country--country", "Country", "listbox", COUNTRY),
    ("name--legalName--title", "Prefix", "listbox", PREFIX),
    ("name--legalName--firstName", "Given Name", "text", "first_name"),
    ("name--legalName--lastName", "Family Name", "text", "last_name"),
    ("address--addressLine1", "Street Name", "text", "street_address"),
    ("address--postalCode", "Postal Code", "text", "postal_code"),
    ("address--city", "Neighborhood or City", "text", "city"),
    ("emailAddress--emailAddress", "Email", "text", "email"),
    ("phoneNumber--phoneType", "Phone Device Type", "listbox", DEVICE_TYPE),
    ("phoneNumber--countryPhoneCode", "Country Phone Code", "prompt", DIAL_CODE),
    ("phoneNumber--phoneNumber", "Phone Number", "text", "phone"),
)

#: Left EMPTY on purpose, and said so out loud.
#:
#: "I have a preferred name" opens a section nobody asked for. An extension
#: the applicant does not have is not an answer -- and saying nothing about it
#: is not enough: the shared pass reads "Phone Extension", sees the word
#: phone, and types the subscriber number into it. That reached the live form,
#: so these are cleared and then claimed.
BLANK: tuple[tuple[str, str, str], ...] = (
    ("name--preferredCheck", "I have a preferred name", "checkbox"),
    ("phoneNumber--extension", "Phone Extension", "text"),
)


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _fill_text(page: Page, dom_id: str, value: str) -> bool:
    """Type a value and believe only what the control shows afterwards."""
    box = page.locator(f"#{dom_id}").first
    if not box.count():
        return False
    try:
        if _norm(box.input_value(timeout=1_000)) == _norm(value):
            return True
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.read_before")
    try:
        # fill() reaches a React-controlled input; assigning .value does not.
        box.fill(str(value), timeout=4_000)
        page.wait_for_timeout(120)
        return _norm(box.input_value(timeout=1_000)) == _norm(value)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.fill_text")
        return False


def _pick_radio(page: Page, group: str, wanted_value: str) -> bool:
    """Choose by the radio's own value, then read the group back.

    The visible words are in the <label for>; `value` is "true"/"false". The
    label is what a person clicks, so that is what this clicks.
    """
    radio = page.locator(f'input[name="{group}"][value="{wanted_value}"]').first
    if not radio.count():
        return False
    # THE DRAWN STATE IS aria-checked. Harris: the 'true' row carried
    # aria-checked="true" while .checked read the 'false' row as set, so
    # "previously worked for us" stayed Yes and its follow-up blocked Next.
    def checked() -> bool:
        drawn = radio.get_attribute("aria-checked", timeout=800)
        if drawn in ("true", "false"):
            return drawn == "true"
        return bool(radio.is_checked(timeout=800))

    try:
        if checked():
            return True
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.radio_state")
    try:
        identifier = radio.get_attribute("id") or ""
        if identifier:
            label = page.locator(f'label[for="{identifier}"]').first
            if label.count():
                label.click(timeout=3_000)
            else:
                radio.click(timeout=3_000)
        else:
            radio.click(timeout=3_000)
        page.wait_for_timeout(200)
        if not checked():
            radio.click(timeout=3_000, force=True)
            page.wait_for_timeout(200)
        return checked()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.pick_radio")
        return False


def _leave_blank(page: Page, dom_id: str, how: str) -> bool:
    """Make sure a question that should stay empty IS empty."""
    control = page.locator(f"#{dom_id}").first
    if not control.count():
        return False
    try:
        if how == "checkbox":
            if control.is_checked(timeout=800):
                control.uncheck(timeout=2_000)
            return not control.is_checked(timeout=800)
        current = str(control.input_value(timeout=800) or "").strip()
        if current:
            control.fill("", timeout=3_000)
            page.wait_for_timeout(120)
        return not str(control.input_value(timeout=800) or "").strip()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.leave_blank")
        return False


#: The required questions on this page. Next is pressed only once every one
#: of them is committed, whatever else the shared coverage map believes.
REQUIRED = (
    "source--source", PREVIOUS_WORKER_GROUP, "country--country",
    "name--legalName--firstName", "name--legalName--lastName",
    "emailAddress--emailAddress", "phoneNumber--phoneType",
    "phoneNumber--countryPhoneCode", "phoneNumber--phoneNumber",
)

#: This page's signature. Only the step that HAS these controls is advanced
#: here; every later Workday step still belongs to the generic loop.
SIGNATURE = "#phoneNumber--phoneNumber"

#: Workday says which of its own footer buttons sends the application.
#: `pageFooterNextButton` is a step advance on a five-step form -- My
#: Information, My Experience, Application Questions, Voluntary Disclosures,
#: Review -- and only Review carries `pageFooterSubmitButton`. Nothing here
#: can submit an application.
NEXT_BUTTON = '[data-automation-id="pageFooterNextButton"]'
ERROR_MESSAGE = '[data-automation-id="errorMessage"]'


def _control_present(page: Page, dom_id: str) -> bool:
    """Is this question actually rendered? Ids and radio-group names both."""
    try:
        if page.locator(f"#{dom_id}").first.count():
            return True
        return bool(page.locator(f'[name="{dom_id}"]').first.count())
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.control_present")
        return False


def press_next(page: Page, committed: dict[str, str]) -> bool:
    """Press Workday's own Next once this page's questions are answered.

    THE SHARED GATE IS ABOUT SUBMITTING, AND THIS IS NOT A SUBMIT. It treated
    Workday's Next as the final action, ran the whole pre-submit coverage
    audit against it, and refused over "How Did You Hear About Us?*" -- a
    question already carrying its LinkedIn chip -- on a page that was complete
    and visibly error-free. The application never left step one.

    Workday validates the step itself: if anything really is missing it draws
    an errorMessage and stays put, which the next round reads.
    """
    if not page.locator(SIGNATURE).first.count():
        return False
    # A QUESTION THAT IS NOT ON THE PAGE CANNOT BE MISSING.
    #
    # "Have you previously worked for <company>?" is conditional: it was on
    # the first render and gone from the next, and requiring it unconditionally
    # withheld Next on a page that was complete and error-free -- after which
    # the generic loop went hunting for a forward control and clicked the
    # header's language menu instead.
    missing = [
        dom_id for dom_id in REQUIRED
        if dom_id not in committed and _control_present(page, dom_id)
    ]
    if missing:
        obs.event(
            "workday.next_withheld", level="WARNING",
            missing=", ".join(missing)[:200],
        )
        print(f"      ! [WORKDAY] Next basılmadı; eksik: {', '.join(missing)[:90]}")
        return False
    try:
        errors = page.locator(ERROR_MESSAGE)
        for index in range(min(errors.count(), 8)):
            item = errors.nth(index)
            if item.is_visible(timeout=300):
                text = " ".join((item.inner_text(timeout=500) or "").split())
                obs.event("workday.next_withheld_error", level="WARNING", error=text[:120])
                print(f"      ! [WORKDAY] Next basılmadı; sayfa hata gösteriyor: {text[:70]}")
                return False
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.error_scan")

    try:
        button = page.locator(NEXT_BUTTON).first
        if not button.count() or not button.is_enabled(timeout=800):
            return False
        button.click(timeout=6_000)
        # Jabil took longer than 1.8 s: "sayfa değişmedi" was reported, the
        # step DID move, and the shared pass answered My Experience instead of
        # its module (Turkish became Ukrainian). Wait for the page to say.
        moved = False
        for _ in range(20):
            page.wait_for_timeout(500)
            if not page.locator(SIGNATURE).first.count():
                moved = True
                break
            if page.locator(ERROR_MESSAGE).first.count():
                break
        obs.event(
            "workday.next_pressed" if moved else "workday.next_did_not_move",
            level="INFO" if moved else "WARNING",
        )
        print(
            "      [WORKDAY] Next basıldı; sonraki adım"
            if moved else
            "      ! [WORKDAY] Next basıldı ama sayfa değişmedi"
        )
        return moved
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_info.press_next")
        return False


def _country_rows(item: applicant.Country) -> tuple[str, ...]:
    """The spellings a tenant's list may use: its own name first."""
    return tuple(dict.fromkeys(n for n in (item.name, *item.spellings[:10]) if n))


def fill_my_information(page: Page, personal: dict) -> tuple[dict[str, str], list[str]]:
    """Answer the whole page and report what was actually committed.

    Returns ``({dom_id: committed value}, [dom_id left deliberately empty])``.
    A control that could not be answered is in neither, so the caller never
    claims something the page did not accept.
    """
    committed: dict[str, str] = {}
    for dom_id, question, how, spec in PLAN:
        value = spec
        if how == "text":
            value = str(personal.get(spec) or "").strip()
            if spec == "phone":
                value = re.sub(r"\D+", "", value)
            if not value:
                continue

        if spec == PREFIX:
            said = str(personal.get("honorific") or personal.get("title") or "").strip().rstrip(".").casefold()
            value = _HONORIFICS.get(said, ())
            if not value or not _control_present(page, dom_id):
                continue
        elif spec == COUNTRY:
            value = _country_rows(applicant.home())
            if not value:
                continue

        ok = False
        if how == "text":
            ok = _fill_text(page, dom_id, value)
        elif how == "radio":
            ok = _pick_radio(page, dom_id, value)
        elif how == "listbox":
            ok = widgets.select_listbox_button(page, f"#{dom_id}", value)
            if ok:
                value = widgets.listbox_text(page, f"#{dom_id}") or str(value[0])
        elif how == "prompt":
            if spec == "source" and page.locator(f'button#{dom_id}[aria-haspopup="listbox"]').count():
                # Harris draws the source as a plain list button (no search):
                # the prompt path failed, Next stayed blocked and the generic
                # pass ticked "previously worked for us" Yes (2026-11-01).
                ok = widgets.select_listbox_button(page, f"#{dom_id}", (SOURCE_PATH[-1], "LinkedIn Job Board", "Linkedin"))
                value = (widgets.listbox_text(page, f"#{dom_id}") or SOURCE_PATH[-1]) if ok else SOURCE_PATH[-1]
            elif spec == "source" and not widgets._await_control(page, f"#{dom_id}", what="source", timeout_ms=1_500):
                # The tenant does not ask it. Each of the three ways below
                # waited its own 4 s for the missing box.
                print(f"      [WORKDAY] {question}: bu sitede sorulmuyor")
                continue
            elif spec == "source":
                # Search first -- "LinkedIn" + Enter is the path every tenant
                # takes; the category walk stays as the fallback.
                chip = widgets.search_prompt_for(page, f"#{dom_id}", SOURCE_PATH[-1])
                value = chip or SOURCE_PATH[-1]
                ok = bool(chip) or widgets.select_prompt_with_chip(
                    page, f"#{dom_id}", list(SOURCE_PATH)
                )
                if not ok:
                    chip = widgets.select_linkedin_by_category(page, f"#{dom_id}")
                    ok, value = bool(chip), (chip or value)
                if not ok:
                    # No LinkedIn row on this tenant (BD): the careers site.
                    site = widgets.select_career_site_source(page, f"#{dom_id}")
                    ok, value = bool(site), (site or value)
            else:
                chip = widgets.select_dial_code(
                    page, f"#{dom_id}", applicant.dial_code(), _country_rows(applicant.phone_country()))
                value = chip or applicant.phone_country().dial_label
                ok = bool(chip)

        if ok:
            committed[dom_id] = value
            print(f"      [WORKDAY] {question}: {value}")
        else:
            print(f"      ! [WORKDAY] {question}: cevaplanamadı ({dom_id})")
            obs.event(
                "workday.my_info_unanswered",
                level="WARNING", dom_id=dom_id, question=question[:60],
                wanted=str(value)[:40],
            )

    blank: list[str] = []
    for dom_id, question, how in BLANK:
        if _leave_blank(page, dom_id, how):
            blank.append(dom_id)
            print(f"      [WORKDAY] {question}: bilerek boş bırakıldı")

    obs.event(
        "workday.my_info_filled",
        answered=len(committed), planned=len(PLAN), blank=len(blank),
    )
    return committed, blank
