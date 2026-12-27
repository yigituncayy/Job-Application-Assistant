"""Phone numbers, dial codes and the country selector beside them.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations
from ..dom_utils import clear_of_cover
from ..probe.vendor_frames import app_frames

from .... import obs
from ..probe.deep_dom import deep_script
from app import applicant
from ..country_names import dial_search_terms, home_country_js
from ..utils import find_option, qualification_rows
from ..probe import eval_deep
from ..models import DetectedField
from ..utils import normalize_text
from playwright.sync_api import Locator
import re
from .constants import FormEngineConstants


#: WHAT A PHONE WIDGET CALLS ITSELF. The probes below climb a few parents and
#: ask whether the text around a control names a telephone; they asked it in
#: English only, so on synergiecareers.be ("Telefoonnummer") the react-phone
#: country select was never recognised as part of the phone widget at all.
PHONE_WORDS: tuple[str, ...] = (
    "phone number", "phone", "telephone", "mobile", "cellphone", "cell phone",
    "telefoonnummer", "telefoon", "mobiel", "gsm",
    "telefonnummer", "telefon", "mobiltelefon", "handynummer", "handy",
    "numero de telephone", "telephone portable", "portable",
    "numero di telefono", "telefono", "cellulare",
    "numero de telefono", "movil", "celular", "telemovel",
    "telefonnumer", "numer telefonu", "telefonu",
    "telefonnummer", "mobilnummer",
    "telefon numarasi", "cep telefonu", "telefon numarası",
    # Nordic / Central-European forms (jobylon Finnish "Puhelinnumero").
    "puhelinnumero", "puhelin", "matkapuhelin", "telefonszam", "telefonnummer",
    "telefonni cislo", "telefonne cislo", "tilefono", "tilefwno",
)


def phone_word_alternation() -> str:
    """Regex alternation of :data:`PHONE_WORDS`, longest first."""
    ordered = sorted(set(PHONE_WORDS), key=lambda word: (-len(word), word))
    return "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in ordered)


#: THE CONTROL'S OWN VALUE NAMES IT. Rippling draws the dial half as a
#: combobox labelled "Search" with no options until it opens, and its value
#: reads "+1 US". Nothing else on an application form carries a value shaped
#: like a dial code, so this is decisive where every label-based rule is
#: blind -- and without it the Turkish number went in under the US code.
_DIAL_VALUE_RX = re.compile(
    r"^\s*\+\s*\d{1,4}\s*(?:[A-Za-z]{2,3}|\([A-Za-z]{2,3}\))?\s*$"
)


def dial_code_digits(value: str) -> str:
    """The dial code a control is showing: "+1 US" -> "1", "(+90)" -> "90"."""
    match = re.search(r"\+\s*(\d{1,4})", str(value or ""))
    return match.group(1) if match else ""


#: One row of a dial picker: "+90 TR - Türkiye", "+247 AC - Ascension Island".
_DIAL_ROW_RX = re.compile(r"^\s*\+\s*\d{1,4}\b")


def options_are_dial_rows(options) -> bool:
    """Are these rows a phone-country list, however few of them are drawn?

    ``looks_like_dial_option_list`` needs five rows, which a SEARCHED list
    never has: Rippling's picker renders one row before it is typed into and
    two for "Tur". Every row still opens with a dial code, and nothing else
    on an application form does.
    """
    rows = [str(x) for x in (options or []) if str(x or "").strip()]
    return bool(rows) and all(_DIAL_ROW_RX.match(row) for row in rows)


class PhoneNumberMixin(FormEngineConstants):
    """Phone numbers, dial codes and the country selector beside them."""

    @staticmethod
    def _is_phone_dial_field(field: DetectedField) -> bool:
        """Recognise the country/+dial-code half of a composite phone widget.

        Custom ATS controls often expose ``Code*`` as a combobox with zero
        options until opened.  Structural label/context evidence therefore
        precedes the old large-option-list heuristic.

        V102: the dial half is NOT always a select. Skeeled renders it as a
        numeric input with a spinner and a dropdown arrow, so the old
        select/combobox gate rejected it, the control was treated as an
        ordinary field, and the SUBSCRIBER NUMBER was typed into the country
        code box:

            Code*         + 5301234566      <- wrong, expects 90
            Phone number*   05301234566

        Text-like kinds are therefore admitted, but only through the strict
        "explicit code label + phone context" path below; the looser
        zero-option and long-option-list heuristics stay select/combobox only.
        """
        text_like = field.kind in {"text", "number", "tel"}
        if field.kind not in {"select", "combobox"} and not text_like:
            return False
        # A COUNTRY OF RESIDENCE IS A PLACE, WHATEVER ITS ROWS SHOW. Microsoft's
        # residence list prints "Turkey +90"; read as the dial half it shared
        # phone:dial_country with the real picker and was "damaged" every round.
        own = normalize_text(field.label)
        if re.search(r"\b(?:diploma|degree|education|qualification|diplome|abschluss)\b", own) or qualification_rows(field.options):
            return False
        if re.search(r"\b(residence|resident|country|nationality|citizenship|wohnsitz|wohnort|land|pays|pais|ulke|uyruk)\b", own) \
                and not re.search(r"\b(code|dial|phone|telephone|mobile|prefix|vorwahl|calling)\b", own):
            return False
        if not text_like and _DIAL_VALUE_RX.match(str(field.value or "")):
            return True

        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:500])
        hint = normalize_text(f"{field.label} {field.context_text[:500]}")
        explicit_code = label in {
            "code", "phone code", "country code", "dial code", "calling code",
            "prefix", "phone prefix", "telefon code", "telefonvorwahl",
            "landervorwahl", "laendervorwahl",
        }
        phone_context = any(token in context for token in (
            "phone number", "phone", "mobile", "telephone", "telefonnummer",
            "telefono", "teléfono", "numero de telefono",
        ))
        if explicit_code and phone_context:
            return True
        if text_like:
            # Everything below relies on option lists, which a text input does
            # not have. Without the explicit label above it is not a dial box.
            return False
        # Oracle HCM/Redwood often exposes the left half of the composite phone
        # widget as a zero-option combobox whose extracted label is merely
        # "Phone Number" while the visible placeholder says "Country code".
        # Context evidence is sufficient here because the control is already a
        # select/combobox.
        # THE SECTION'S PHONE IS NOT THIS CONTROL'S. SmartRecruiters' City box
        # sits one row above the phone widget and its context reads
        # "... City * Phone number * + 90 Country code", so this test made City
        # the dial picker: the dial answer went to City, and City's receipt
        # (phone:dial_country) shadowed the real picker's. Context may confirm
        # a label that could be the dial half, never overrule one that names
        # something else.
        foreign_label = bool(label) and not any(token in label for token in (
            "phone", "telephone", "mobile", "code", "dial", "prefix", "country",
            "unlabeled", "telefon", "vorwahl",
        ))
        if (
            not foreign_label
            and any(token in hint for token in ("country code", "dial code", "calling code", "phone code"))
            and any(token in hint for token in ("phone", "telephone", "mobile"))
        ):
            return True

        options = [str(x or "") for x in (field.options or [])]
        if len(options) < 8:
            return False
        dial_count = sum(
            1 for value in options if re.search(r"\+\s*\d{1,4}\b", value)
        )
        if dial_count < min(8, max(4, len(options) // 6)):
            return False
        return (
            any(token in hint for token in (
                "phone", "mobile", "telephone", "telefon", "telefono", "teléfono",
                "dial", "calling code", "country code", "prefix"
            ))
            or dial_count >= 20
        )

    def _names_a_phone_device(self, field: DetectedField) -> bool:
        """The control's own ids say "device type" while its label says "Phone Number"."""
        if field.kind not in {"select", "combobox"} or "phone" not in normalize_text(field.label):
            return False
        seen = getattr(self, "_phone_device_names", None)
        if seen is None:
            seen = self._phone_device_names = {}
        key = (str(getattr(self._scope, "url", "") or ""), str(field.key or ""), str(field.fingerprint or ""))
        if key not in seen:
            try:
                target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                if not target.count():
                    return False
                seen[key] = bool(target.evaluate(
                    """el => /(?:phone|telephone)[\\s_-]*(?:device|type|kind)|device[\\s_-]*type/i.test(
                      [el.id, el.name, el.getAttribute('aria-labelledby'), el.getAttribute('aria-label')].filter(Boolean).join(' '))"""
                ))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_names_a_phone_device")
                return False
        return seen[key]

    def _is_phone_dial_field_runtime(self, field: DetectedField) -> bool:
        """Static semantics + local DOM adjacency for ambiguous ``Code`` fields."""
        # Yes / No is never a dial list: EY's "Are you an EY alumni?", next to
        # the phone box, was searched for +90 (2026-12-12).
        rows = [str(o) for o in (field.options or []) if str(o).strip()]
        if rows and len(rows) <= 4 and not any(re.search(r"\d", row) for row in rows) and all(
            normalize_text(row) in {"yes", "no", "n a", "none", "no selection", "not applicable"} for row in rows
        ):
            return False
        # MOBILE / LANDLINE IS A DEVICE LIST, WHOEVER ASKS. CACI (Eightfold)
        # draws device type, country code and number under one "Phone Number";
        # "Mobile" was chosen, then the writer searched the box for +90 for
        # 61 s and the job was dropped (2026-12-25). A list already read this
        # page counts even when the field object came without its rows.
        if not rows and field.kind in {"select", "combobox"}:
            rows = [str(o) for o in (self._agent_live_option_cache.get(self._agent_option_semantic_key(field)) or [])]
        if self._looks_like_phone_type_options(rows) or self._names_a_phone_device(field):
            return False
        # "START WITH A + AND THEN THE COUNTRY CODE" is said to the NUMBER box:
        # it takes the whole number and there is no picker. Read as a code box
        # it was searched for +90 for 15-20 s a form (Paylocity, 2026-12-25).
        if field.kind in {"tel", "text"} and not rows and re.search(
            r"(?i)\b(?:start(?:ing)?|begin(?:ning)?|prefix(?:ed)?) with (?:a |the )?(?:\+|plus)[^.]{0,40}country code",
            str(field.context_text or "")[:520],
        ):
            return False
        if self._is_phone_dial_field(field):
            return True
        # THE ROWS SETTLE IT BEFORE ANY LABEL RULE DOES. Rippling's picker is
        # labelled "Search", which fails every label gate below, so the
        # control was never recognised as the dial half at all once its box
        # held a half-typed query instead of "+1 US".
        if options_are_dial_rows(list(field.options or [])):
            return True
        # V102: a text/number "Code" box is still a dial control when the DOM
        # below proves a separate subscriber input in the same phone widget.
        if field.kind not in {"select", "combobox", "text", "number", "tel"}:
            return False
        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:520])
        explicit_labels = {
            "code", "prefix", "dial", "dial code", "phone code",
            "country code", "calling code", "telefonvorwahl",
            "landervorwahl", "laendervorwahl",
        }
        if label not in explicit_labels:
            oracle_like = (
                label in {"phone", "phone number", "telephone", "mobile"}
                and (field.kind in {"select", "combobox"} or any(token in context for token in (
                    "country code", "dial code", "calling code", "phone code"
                )))
            )
            # Some phone libraries expose the flag/calling-code surrogate as a
            # plain ``Country`` combobox.  Treat that ambiguous label as a dial
            # field ONLY when local DOM adjacency below proves that a distinct
            # subscriber-number input lives in the same phone widget.
            # V111. Requiring "phone" in the extracted CONTEXT was too strict:
            # Greenhouse puts the flag/dial picker and the number input in
            # SEPARATE containers, so the picker's context never mentions the
            # phone. The field was therefore treated as a residence country,
            # answered with fill_text "Türkiye", and the widget pushed "90"
            # into the number box - destroying a phone number that had already
            # been filled correctly one step earlier.
            #
            # The DOM adjacency test below is the reliable gate anyway: it
            # requires a distinct subscriber input inside the same phone widget.
            # Let that decide instead of the surrounding prose.
            ambiguous_phone_country = label in {
                "country", "country region", "country/region", "phone country",
                "country code", "phone country code",
            }
            if not oracle_like and not ambiguous_phone_country:
                return False
        # An option list made of dial codes settles it without touching the DOM.
        # A residence-country picker lists country names, never "+90" rows.
        try:
            from ..utils import looks_like_dial_option_list

            if looks_like_dial_option_list(list(field.options or [])):
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_is_phone_dial_field_runtime")
        # A WIDGET'S SHAPE DOES NOT CHANGE WHEN A VALUE IS TYPED. This verdict
        # was re-measured in the browser (count + a layout walk) on every
        # _operation_key call -- for every such field, on every pass of the
        # ordered loop. It is kept per control identity until the page moves
        # or a rerender invalidates the DOM generation.
        verdicts = getattr(self, "_dial_runtime_verdicts", None)
        if verdicts is None:
            verdicts = self._dial_runtime_verdicts = {}
        verdict_key = (
            str(getattr(self._scope, "url", "") or ""), str(field.key or ""),
            str(field.fingerprint or ""),
        )
        if verdict_key in verdicts:
            return verdicts[verdict_key]
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return False
            # A label that literally says "code"/"prefix"/"dial" is already
            # explicit about being the dial half. Such a control only needs a
            # phone peer somewhere near it: the strict container rule below
            # exists to protect the ambiguous plain "Country" case, and
            # applying it to these would reject genuine dial boxes.
            explicit_code = any(
                token in label for token in ("code", "prefix", "dial", "vorwahl")
            ) and not any(
                # A post code sits next to the phone box on most address forms
                # and would otherwise be handed "+90".
                token in label for token in (
                    "postal", "post code", "postcode", "zip", "eircode",
                    "plz", "posta kodu", "codice postale", "codigo postal",
                )
            )
            verdict = bool(target.evaluate(
                r"""
                (node, explicitCode) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                  const TEL='input[type="tel"],input[name*="phone" i],input[id*="phone" i],'
                    +'input[name*="mobile" i],input[id*="mobile" i]';
                  if(explicitCode){
                    let node2=node;
                    for(let d=0; node2 && d<6; d++, node2=node2.parentElement){
                      const t=clean(node2.innerText||node2.textContent||'');
                      if(!/phone|mobile|telephone|telefon|tel[eé]fono/.test(t)) continue;
                      if([...node2.querySelectorAll(TEL)].some(el=>el!==node)) return true;
                      // Meta's box is a nameless type=text: only its label says phone.
                      if([...node2.querySelectorAll('input[type="text"],input:not([type])')].some(el=>el!==node
                        && /^(?:mobile |cell )?(?:phone|telephone|mobile|telefon)(?: number|nummer)?\W*$/.test(
                          clean(el.getAttribute('aria-label')||(el.labels&&el.labels[0]&&el.labels[0].innerText))))) return true;
                    }
                  }
                  // Never treat a page/form/section wrapper as "the phone
                  // widget": every country question on the page would then
                  // look like a dial control.
                  const WRAP=new Set(['FORM','FIELDSET','BODY','HTML','MAIN','SECTION','ARTICLE']);
                  // Geometry settles the cases the DOM tree cannot. Greenhouse
                  // puts the dial half and the subscriber box in unrelated
                  // branches, but they are drawn as one row: same vertical
                  // band, a few pixels apart. A residence-country or city
                  // question always sits on its own line.
                  const adjacentPhone=()=>{
                    let shell=node, r=node.getBoundingClientRect();
                    for(let d=0; d<5 && shell.parentElement; d++){
                      shell=shell.parentElement;
                      const s=shell.getBoundingClientRect();
                      if(s.width>=60 && s.height>=20 && s.height<=140){ r=s; break; }
                    }
                    if(!r.width || !r.height) return false;
                    const mid=r.top+r.height/2;
                    for(const el of document.querySelectorAll(TEL)){
                      if(el===node) continue;
                      const b=el.getBoundingClientRect();
                      if(!b.width || !b.height) continue;
                      // Same row: the phone box straddles this control's centre.
                      if(mid < b.top-4 || mid > b.bottom+4) continue;
                      const gapRight=b.left-r.right, gapLeft=r.left-b.right;
                      if(gapRight>=-6 && gapRight<=80) return true;
                      if(gapLeft>=-6 && gapLeft<=80) return true;
                    }
                    return false;
                  };
                  // The SUBSCRIBER input is never the dial half of its own
                  // widget. Identify it by name, not by type: plenty of real
                  // dial controls are also rendered as input[type=tel].
                  try{
                    if(node.matches('input[type="tel"]')){
                      const self=clean((node.getAttribute('name')||'')+' '
                        +(node.id||'')+' '+(node.getAttribute('aria-label')||''));
                      if(/phone|mobile|telefon/.test(self)
                         && !/code|prefix|dial|country|region/.test(self)) return false;
                    }
                  }catch(e){}
                  // A NATIVE LIST WITHOUT A SINGLE DIGIT IS NOT A CALLING-CODE
                  // LIST. talentglade draws "Country you live in" (169 names,
                  // ISO values) in the same grid row as Phone; the geometry
                  // test below took it for the dial half, every pass printed
                  // "dial +90" and continued, and the required residence
                  // country was never written (13 jobs LOOP).
                  try{
                    if(!explicitCode && node.tagName==='SELECT'){
                      const opts=[...node.options].filter(o=>clean(o.value||o.text));
                      if(opts.length>=20 && !opts.some(o=>/\d/.test((o.value||'')+' '+(o.text||''))))
                        return false;
                    }
                  }catch(e){}
                  try{ if(adjacentPhone()) return true; }catch(e){}
                  let cur=node;
                  for(let depth=0; cur && depth<5; depth++,cur=cur.parentElement){
                    if(WRAP.has(cur.tagName)) break;
                    const own=clean(cur.innerText||cur.textContent||'');
                    // Greenhouse renders the dial half as a react-select whose
                    // subscriber input is in a different branch entirely, so no
                    // walk from here can find it. What it does show is its own
                    // value: "+90". A residence-country control shows a country
                    // name, never a dial code, so this is decisive on its own.
                    if(/^\+\s?\d{1,4}$/.test(own)) return true;
                    // Flag/country switchers name themselves, and only phone
                    // widgets have one.
                    const switcher=[...cur.querySelectorAll('button,[role="button"]')].some(el=>{
                      const t=clean(el.getAttribute('aria-label')||el.getAttribute('title')||'');
                      return /change country|select country|country code|calling code/.test(t)
                        || /selected .*\(\+\d/.test(t);
                    });
                    if(switcher) return true;
                    const peers=[...cur.querySelectorAll(TEL)].filter(el=>el!==node);
                    if(!peers.length) continue;
                    // A composite phone widget is a TIGHT row: the country half
                    // plus the subscriber input. A residence-country question
                    // sits in its own block alongside many other controls.
                    const controls=[...cur.querySelectorAll('input,select,textarea')]
                      .filter(el=>clean(el.getAttribute('type'))!=='hidden');
                    if(controls.length>3) continue;
                    if(/phone|mobile|telephone|telefon|tel[eé]fono|numero de telefono/.test(own))
                      return true;
                  }
                  return false;
                }
                """,
                explicit_code,
            ))
            verdicts[verdict_key] = verdict
            return verdict
        except Exception:
            return False

    @staticmethod
    def _home_dial_option(options: list[str]) -> str | None:
        """The visible row carrying the applicant's dial code."""
        country = applicant.phone_country()
        plus = rf"\+\s*{country.dial_pattern}\b"
        candidates = [str(x or "").strip() for x in (options or []) if str(x or "").strip()]
        for value in candidates:
            if re.search(plus, value) and country.named_in(value):
                return value
        for value in candidates:
            if re.search(plus, value):
                return value
        return None

    @staticmethod
    def _phone_digits(value: str) -> str:
        return re.sub(r"\D", "", str(value or ""))

    @staticmethod
    def _phone_value_matches_expected(
        current: str,
        expected: str,
        *,
        allow_local: bool,
    ) -> bool:
        """Country-aware phone comparison.

        The old verifier compared only the last 10 digits.  That made an
        explicitly wrong international value such as ``+53 7...`` look equal
        to the desired Turkish ``+90 530...`` because both ended with the same
        subscriber digits. Ambiguous local numbers require a separate verified
        Türkiye/+90 selector; an explicit Turkish domestic 0 + 10-digit
        subscriber format is also accepted when it matches the profile number.
        """
        raw_current = str(current or "").strip()
        raw_expected = str(expected or "").strip()
        size = applicant.national_length()
        code = applicant.phone_country().dial
        have = re.sub(r"\D", "", raw_current)
        want = re.sub(r"\D", "", raw_expected)
        if not have or not want:
            return False

        # "0090 537..." is the same international claim as "+90 530...".
        # Only the prefix spelling differs, so remember that it WAS one:
        # without this the value fell through to the domestic branch, hit the
        # ">= 12 digits" guard and a correctly filled field was reported as
        # unverified.
        current_is_international = raw_current.lstrip().startswith("+")
        if have.startswith("00"):
            have = have[2:]
            current_is_international = True
        if want.startswith("00"):
            want = want[2:]

        if have == want:
            # A bare 10-digit number says nothing about its country: Manatal
            # showed "(530) 123-4567" under the US flag and this returned True,
            # so the +90 never went in. Same rule as the local branch below.
            if len(have) == size and not current_is_international and not allow_local:
                return False
            return True

        # Any explicit international value ('+90...' or '0090...') is a country
        # claim.  A +53/+31/etc. value must never pass by subscriber-tail
        # coincidence.
        if current_is_international:
            # Some composite widgets keep +90 in the country control but also
            # normalize the subscriber input to a full +90... E.164 value.
            # Accept that exact Turkish international representation when the
            # profile stores the same number in national form.
            local_want = applicant.strip_dial(want)
            if code and have.startswith(code) and len(local_want) == size:
                return have[len(code):] == local_want
            return False

        # A full digits-only international value must also match exactly.
        if len(have) >= size + 2:
            # A numbers-only box cannot hold the "+": the country code and the
            # full number are the same claim, unless a list beside it already
            # shows the code (Piper Companies, 2026-12-25).
            return bool(code) and not allow_local and have == code + applicant.strip_dial(want)

        # National Turkish forms may be 537... or 0537... only when +90/Turkey
        # is verified in the sibling selector.  A leading-zero 11-digit value
        # is already an explicit Turkish domestic representation and can be
        # accepted without a separate selector when its subscriber digits match.
        explicit_domestic = len(have) == size + 1 and have.startswith("0")
        local_have = have[1:] if explicit_domestic else have
        local_want = applicant.strip_dial(want)
        if len(local_have) != size or len(local_want) != size:
            return False
        if not allow_local and not explicit_domestic:
            return False
        return local_have == local_want

    def _named_dial_list_shows_home(self, target: Locator) -> bool:
        """A list NAMED as the phone's country code shows Türkiye."""
        # A LIST NAMED AS THE PHONE'S COUNTRY CODE IS ITS DIAL, WHEREVER IT
        # SITS. Schwarz (SAP UI5) asks "Country / Country code" two rows below
        # "Telephone number without 0/+"; the bare 5301234566 was correct and
        # failed verification because no dial sat beside the box (2026-12-21).
        try:
            return bool(target.evaluate("node => {" + home_country_js(phone=True) + r"""
                  const named=el=>{
                    const by=String(el.getAttribute('aria-labelledby')||'').split(/\s+/).filter(Boolean)
                      .map(i=>(document.getElementById(i)||{}).innerText||'').join(' ');
                    // UI5 points the label at the list's hidden input (__select0-hiddenInput).
                    const ids=[el.id,...[...el.querySelectorAll('input[id]')].map(i=>i.id)].filter(Boolean);
                    const fors=ids.map(i=>document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(i)}"]`)).filter(Boolean).map(l=>l.innerText);
                    return [el.getAttribute('aria-label'),by,...fors,...[...(el.labels||[])].map(l=>l.innerText)].join(' ');
                  };
                  const rx=/country\s*(?:\/\s*(?:(?:territory|region)\s*)?)?(?:dial(?:ing)?\s*)?code|l[äa]ndervorwahl|landesvorwahl|indicatif (?:pays|t[ée]l)|c[óo]digo de pa[ií]s|prefisso internazionale/i;
                  for(const host of document.querySelectorAll('.sapMSlt')){
                    if(!rx.test(named(host))) continue;
                    try{
                      const it=window.sap.ui.getCore().byId(host.id).getSelectedItem();
                      if(it && isHomeCountry(it.getText(), String(it.getKey?.()||''))) return true;
                    }catch(_){}
                  }
                  for(const sel of document.querySelectorAll('select')){
                    if(!rx.test(named(sel))) continue;
                    const o=sel.options[sel.selectedIndex];
                    if(o && isHomeCountry(o.text, o.value)) return true;
                  }
                  return false;
                }"""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_phone_country_verified_near_target.named_code")
            return False

    def _blank_dial_list(self) -> bool:
        """A list NAMED the phone code that still shows its placeholder.

        MetLife (Avature) draws "Country Phone Code" apart from the residence
        "Country"; the residence list already read Türkiye, answered for the
        code, and the required code stayed empty (2026-12-25).
        """
        try:
            return bool(eval_deep(self._scope, r"""() => {
              const NS = window.__EAA, clean = v => String(v || '').replace(/\s+/g, ' ').trim();
              const rx = /\b(?:phone|dial(?:l?ing)?|calling)\s*(?:country\s*)?(?:code|prefix)\b|\bcountry(?:\s*\/\s*(?:territory|region))?\s*code\b/i;
              return NS.deepQueryAll('select,.select2-selection[role="combobox"]').some(el => {
                const box = el.getBoundingClientRect();
                if (box.width < 3 || box.height < 3) return false;
                const root = el.getRootNode(), ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
                const named = [el.getAttribute('aria-label'),
                  ...ids.map(i => root.getElementById && root.getElementById(i)?.innerText),
                  el.id && root.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.innerText].filter(Boolean).join(' ');
                if (!rx.test(clean(named).slice(0, 80))) return false;
                if (el.tagName === 'SELECT') return !clean(el.value);
                return !!el.querySelector('.select2-selection__placeholder');
              });
            }""", default=False))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_blank_dial_list")
            return False

    def _phone_country_verified_near_target(self, target: Locator) -> bool:
        """Verify the ACTUAL selected phone country next to one tel input.

        Never trusts an earlier click attempt or cache flag.  It inspects live
        select/button/combobox/data attributes around the phone control and
        requires Turkey/Türkiye/TR/+90 evidence on the selected country widget.
        """
        if self._named_dial_list_shows_home(target):
            return True
        if self._blank_dial_list():
            return False
        try:
            return bool(target.evaluate(deep_script(
                "node => {" + home_country_js(phone=True) + r"""
                  if(!node) return false;
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const ownCountry=v=>{
                    const t=norm(v);
                    return isHomeCountry(v,'')
                      || (!!homeIso && new RegExp('(^|[^a-z])'+homeIso+'([^a-z]|$)').test(t));
                  };
                  const selectedEvidence=el=>{
                    if(!el || el===node) return false;
                    if(el.matches?.('select')){
                      const selected=el.options?.[el.selectedIndex];
                      // The row's VALUE is the ISO code; its text is in the
                      // page's language ("Turkije") and matched nothing.
                      return !!selected && (
                        isHomeCountry(selected.text, selected.value)
                        || dialAnywhere(selected.text)
                      );
                    }
                    if(el.querySelector?.('select,[role="listbox"],ul,ol')) return false;
                    // A ROW OF THE PICKER'S LIST IS NOT ITS CHOICE.
                    // react-international-phone keeps every country as
                    // li[data-country]; the "tr" row read as a +90 prefix
                    // under the German flag and the bare number became +53.
                    if(el.closest?.('[role="listbox"],[role="option"],ul,ol')
                       && el.getAttribute?.('aria-selected')!=='true') return false;
                    // A flag button that names ANOTHER country is decisive.
                    const own=clean(el.getAttribute?.('data-country'));
                    if(own && el.matches?.('button,[role="combobox"]')) return own.toLowerCase()===homeIso;
                    const attrs=[
                      el.innerText, el.textContent, el.value,
                      el.getAttribute?.('aria-label'), el.getAttribute?.('title'),
                      el.getAttribute?.('data-country'),
                      el.getAttribute?.('data-country-code'),
                      el.getAttribute?.('data-dial-code'),
                      el.getAttribute?.('data-phone-code')
                    ].filter(Boolean).join(' ');
                    return ownCountry(attrs) || dialAnywhere(attrs);
                  };

                  // THE PHONE'S OWN ROW, NOT ITS SECTION. Climbing six parents
                  // reached Diehl's address block, read its residence "Land"
                  // (Türkei) as a +90 prefix, and wrote 5301234566 without a
                  // country code to a German employer. A wrapper that holds
                  // another typed-in control belongs to more than this number.
                  const foreignEntry=el=>[...(window.__EAA.deepQueryWithin(el,
                    'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=search]):not([type=button]):not([type=submit]),textarea'
                  )||[])].some(other=>other!==node
                    // Base UI's 1px aria-hidden twin of its own select (TÜV
                    // Rheinland) is the picker's value, not another entry.
                    && !(other.getAttribute('aria-hidden')==='true' && other.tabIndex<0)
                    && !other.closest('[role="listbox"],[class*="dropdown" i],[class*="country" i],[class*="dial" i],[class*="flag" i]')
                    // Rippling's dial picker is a search combobox labelled
                    // "Search" showing "+90 TR": a picker whose own value is
                    // a dial code is this number's prefix, not another entry.
                    && !(/^(combobox|searchbox)$/i.test(other.getAttribute('role')||'')
                         && /^\s*\+\s?\d{1,4}\b/.test(String(other.value||other.getAttribute('value')||'')))
                    // A part of the same number (area code, extension) is not foreign.
                    && !/phone|tel|mobil|handy|extension|\bext\b|vorwahl|durchwahl|area|prefix|dial|country|nummer|number/i.test(
                      [other.name,other.id,other.getAttribute('autocomplete'),other.getAttribute('aria-label'),other.getAttribute('placeholder')].filter(Boolean).join(' ')));
                  const up=n=>{const r=n.getRootNode?.();return n.parentElement||(r&&r.nodeType===11?r.host:null);};
                  // Composed climb: a cosmos-input's <input> sits in a shadow
                  // root and its dial cosmos-select is the host's sibling.
                  let current=up(node);
                  for(let depth=0; current && depth<6; depth++,current=up(current)){
                    if(foreignEntry(current)) break;
                    for(const sel of window.__EAA.deepQueryWithin(current,'select')||[]){
                      const opt=sel.options?.[sel.selectedIndex];
                      if(opt && selectedEvidence(opt)) return true;
                      if(selectedEvidence(sel)) return true;
                    }
                    const controls=window.__EAA.deepQueryWithin(current,
                      'button,[role="button"],[role="combobox"],'
                      +'[aria-haspopup="listbox"],[class*="country" i],'
                      +'[class*="dial" i],[class*="flag" i],'
                      +'[data-country],[data-country-code],[data-dial-code]'
                    )||[];
                    for(const el of controls){
                      if(selectedEvidence(el)) return true;
                    }
                    const hidden=window.__EAA.deepQueryWithin(current,
                      'input[type="hidden"][name*="country" i],'
                      +'input[type="hidden"][name*="dial" i],'
                      +'input[type="hidden"][name*="phone" i]'
                    )||[];
                    for(const el of hidden){
                      if(selectedEvidence(el)) return true;
                    }
                  }
                  // THE DIAL BOX IN THE SAME ROW. Adecco's Visualforce form is
                  // flat: the "+90" <select> sits left of the number on one
                  // line but in another branch, so the climb above stopped at
                  // a wrapper holding the whole form. A visible select ending
                  // just left of the number, on its line, is its prefix.
                  const nr=node.getBoundingClientRect();
                  for(const sel of document.querySelectorAll('select')){
                    const sr=sel.getBoundingClientRect();
                    if(sr.width<2||sr.height<2) continue;
                    const sameLine=Math.min(sr.bottom,nr.bottom)-Math.max(sr.top,nr.top) > Math.min(sr.height,nr.height)*0.5;
                    const gap=nr.left-sr.right;
                    if(!sameLine||gap<-4||gap>60) continue;
                    const opt=sel.options?.[sel.selectedIndex];
                    if(opt && selectedEvidence(opt)) return true;
                  }
                  // A DEDICATED DIAL-CODE LIST ON ITS OWN ROW. Kuehne+Nagel
                  // (Phenom) draws "Country Code*: Turkey (+90)" as a separate
                  // select above "Phone"; unseen, the number went in as
                  // +905301234566 and the site rejected it ("Invalid Phone
                  // Number") while 5301234566 was valid. Only a list NAMED as
                  // the dial code, inside the same form, counts.
                  const form=node.closest('form,[role="form"],fieldset')||document;
                  for(const sel of form.querySelectorAll('select')){
                    const lab=clean((sel.id && document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(sel.id)}"]`)?.innerText)
                      || sel.getAttribute('aria-label') || sel.name || sel.id || '');
                    if(!/country ?code|dial|phone ?code|calling code|vorwahl|landesvorwahl|indicatif|prefijo|prefisso|landcode|[uü]lke kodu|telefon kodu/i.test(lab)) continue;
                    const opt=sel.options?.[sel.selectedIndex];
                    if(opt && dialAnywhere(opt.text || '') ) return true;
                  }
                  // The same, drawn as a prompt with a chosen pill: Workday's
                  // "Country Phone Code*  [x Türkiye (+90)]" (Nadara). Unseen,
                  // the number went in as +905301234566 and Workday refused it.
                  for(const lab of form.querySelectorAll('label,legend')){
                    if(!/country ?phone ?code|country ?code|dial|phone ?code|calling code|vorwahl|landesvorwahl|indicatif|prefijo|prefisso|[uü]lke kodu/i.test(clean(lab.innerText||''))) continue;
                    let box=lab.parentElement;
                    for(let d=0; box && d<3 && !box.querySelector('input,[role="combobox"],[data-automation-id="selectedItem"]'); d++) box=box.parentElement;
                    const picked=box?.querySelector?.('[data-automation-id="selectedItem"],[class*="selected" i],[class*="single-value" i],[class*="chip" i],[class*="pill" i]');
                    if(picked && dialAnywhere(picked.innerText||picked.textContent||'')) return true;
                  }
                  return false;
                }
                """
            )))
        except Exception:
            return False

    _DIAL_SHOWS_HOME = "(el) => {" + home_country_js(phone=True) + r"""
          const NS = window.__EAA;
          const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
          const norm = v => clean(v).normalize('NFKD')
            .replace(/[\u0300-\u036f]/g, '').toLowerCase();
          const good = (v, val) => {
            const raw = clean(v);
            return dialWord(raw) || isHomeCountry(raw, val || '');
          };
          if (String(el.tagName || '').toLowerCase() === 'select') {
            const option = el.options ? el.options[el.selectedIndex] : null;
            return Boolean(option && good(option.text || option.value, option.value));
          }
          // A FLAG-ONLY BUTTON says its country in attributes:
          // react-international-phone (Lindner) has title="Turkey"
          // data-country="tr" and no text, so Türkiye was picked again on
          // every pass and each pick wiped the number.
          {
            const code = clean(el.getAttribute && el.getAttribute('data-country'));
            if (code) return code.toLowerCase()===homeIso;
            const title = clean(el.getAttribute && el.getAttribute('title'));
            if (title && !clean(el.innerText) && isHomeCountry(title, '')) return true;
          }
          // A painted box over a hidden <select> (dselect, select2, chosen,
          // bootstrap-select): the select is what the form posts.
          {
            const hidden = s => { const cs = getComputedStyle(s), r = s.getBoundingClientRect();
              return cs.display === 'none' || cs.visibility === 'hidden' || r.width < 3 || r.height < 3
                || /select2-hidden-accessible|bs-select-hidden/.test(s.className || ''); };
            const known = el.closest && el.closest('.select2-container,.chosen-container,.dselect-wrapper,.bootstrap-select,.nice-select,.ts-wrapper,.selectize-control,.choices');
            const host = known || el.parentElement;
            let mirror = null;
            for (let p = host && host.previousElementSibling, i = 0; !mirror && p && i < 3; i++, p = p.previousElementSibling) {
              if (p.tagName === 'SELECT' && (known || hidden(p))) mirror = p;
            }
            if (!mirror && host) {
              const marked = [...(host.parentElement ? host.parentElement.querySelectorAll('select[data-eaa-aux-select="surrogate-backed"]') : [])];
              if (marked.length === 1) mirror = marked[0];
            }
            if (mirror) {
              const option = mirror.options ? mirror.options[mirror.selectedIndex] : null;
              if (option && String(option.value || '').trim()) {
                return Boolean(good(option.text || option.value, option.value));
              }
            }
          }
          // A REACT-SELECT KEEPS ITS ANSWER BESIDE THE INPUT, NOT IN IT.
          // The chosen row is rendered as a sibling node, so the control's own
          // text is always empty. Read the small value container around it,
          // and stop before the ancestor that also holds the Phone box.
          // AN OPEN MENU IS NOT AN ANSWER.
          //
          // react-select paints its list INSIDE the same container as the
          // chosen value, and it does not always mark the input expanded. So
          // the container read "Turkey +90" while nothing was selected, every
          // attempt was accepted, and the box was left empty. Read the value
          // display with the list subtree removed, and nothing else.
          const MENU = '[role="listbox"],[role="menu"],[class*="menu" i],'
            + '[id*="listbox" i],[class*="option" i]';
          const textWithoutMenu = node => {
            let out = '';
            for (const child of node.childNodes || []) {
              if (child.nodeType === 3) { out += ' ' + child.nodeValue; continue; }
              if (child.nodeType !== 1) continue;
              if (child.matches && child.matches(MENU)) continue;
              out += ' ' + textWithoutMenu(child);
            }
            return out;
          };
          let shown = '';
          {
            let node = el;
            for (let depth = 0; node && depth < 4; depth++) {
              const text = clean(textWithoutMenu(node));
              if (text.length > 0 && text.length <= 60) { shown = text; break; }
              if (text.length > 60) break;
              const root = node.getRootNode?.();
              node = node.parentElement || ((root && root.nodeType === 11) ? root.host : null);
            }
          }
          // A FLAG BUTTON HAS NO TEXT. intl-tel-input (between.tech) keeps the
          // choice in title="Türkiye: +90" and the flag's class "iti__tr";
          // unread, a correct +90 was clicked again on every pass.
          for (const flag of [el, ...(el.querySelectorAll?.('[class*="flag" i]') || [])]) {
            const iso = (String(flag.className?.baseVal ?? flag.className ?? '').match(
              /(?:^|\s)(?:iti__|flag-icon-|fi-|flag-|flag--|fflag-)([a-z]{2})(?=\s|$)/i) || [])[1] || '';
            if (iso && isHomeCountry('', iso)) return true;
          }
          const evidence = [
            NS.deepTextOf(el, 120), shown, el.value, el.getAttribute?.('title'),
            el.getAttribute?.('aria-valuetext'), el.getAttribute?.('data-value'),
            el.getAttribute?.('data-country-code'), el.getAttribute?.('data-dial-code'),
          ].filter(Boolean).join(' ');
          return good(evidence);
        }
    """

    def _select_dial_row_from_list(self, target, field) -> bool:
        """Open the picker, read its rows, click the +90 row. No typing.

        A dial picker is a LIST, and its rows name the dial code they carry.
        ``find_option`` matches those by dial code, never by fuzzy text, so a
        list that contains "Türkiye (+90)" is answerable without a keyboard --
        which is what a person does with it.
        """
        options = list(getattr(field, "options", None) or [])
        if not options:
            try:
                options = list(self._discover_live_options(field) or [])
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_select_dial_row_from_list.discover")
                options = []
        if not options:
            return False
        country = applicant.phone_country()
        choice = find_option(country.dial_code, options)
        if choice is None:
            choice = find_option(country.english, options)
        if choice is None:
            return False
        print(f"      [DIAL] listede bulundu: {str(choice)[:40]}")
        if self._select_virtualized_dropdown(
            target, answer=choice, known_options=options, phone_dial=True,
        ) and self._await_dial_shows_home(field):
            return True
        if self._await_dial_shows_home(field, 400):
            return True
        return self._typeahead_dial_row(target, field, str(choice))

    def _typeahead_dial_row(self, target, field, row: str) -> bool:
        """Type the row's own name into a list that holds the focus, then Enter.

        Recruitee's picker (hallo.eu) is a Downshift listbox of 240 countries
        with only seven rows drawn and no search box: the focus goes to the
        list itself. A row clicked after scrolling was clicked on a list that
        Downshift had scrolled back to its highlighted item, and the country
        ended as "Cuba". Typing "Turkije" is the list's own typeahead; Enter
        commits the highlighted row -- which is exactly how a person does it.
        """
        try:
            target.click(timeout=3_000)
            self.page.wait_for_function(
                """() => { const a = document.activeElement;
                  return !!a && (a.getAttribute('role') === 'listbox'
                    || !!a.closest?.('[role="listbox"]')); }""",
                timeout=800, polling="raf",
            )
        except Exception as _obs_exc:  # noqa: BLE001 - not a focus-owning list
            obs.swallowed(_obs_exc, "_typeahead_dial_row.focus")
            try:
                self._safe_escape()
            except Exception as _obs_exc2:  # noqa: BLE001
                obs.swallowed(_obs_exc2, "_typeahead_dial_row.escape")
            return False
        try:
            self.page.keyboard.type(row, delay=40)
            highlighted = str(self.page.evaluate(
                """() => { const l = document.activeElement?.closest?.('[role="listbox"]')
                    || document.activeElement;
                  const id = l?.getAttribute?.('aria-activedescendant');
                  const a = id && document.getElementById(id);
                  return a ? a.innerText : ''; }"""
            ) or "")
            if normalize_text(highlighted) != normalize_text(row):
                self._safe_escape()
                return False
            self.page.keyboard.press("Enter")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_typeahead_dial_row.type")
            return False
        if self._await_dial_shows_home(field):
            print(f"      ✓ Phone dial country: listede yazarak seçildi ({row})")
            obs.event("phone.dial_typeahead", row=row[:60])
            return True
        return False

    def _await_dial_shows_home(self, field, budget_ms: int = 1400) -> bool:
        """Give the picker a moment to show what was just clicked.

        A CLICKED ROW READ TOO EARLY IS A ROW CLICKED TWICE. Measured on
        Lucca: the row was selected, the check ran in the same tick and said
        no, the next strategy clicked the same row again -- and a picker that
        toggles left the prefix EMPTY after a selection that had worked.
        """
        import time as _time

        deadline = _time.monotonic() + max(0.2, budget_ms / 1000.0)
        while True:
            if self._dial_control_shows_home(field):
                return True
            if _time.monotonic() >= deadline:
                return False
            self.page.wait_for_timeout(150)

    _DIAL_READY_JS = """() => {
      const a = document.activeElement;
      if (!a || !(a.tagName === 'INPUT' || a.isContentEditable)) return false;
      return !![...document.querySelectorAll('[role="option"],[role="listbox"] li,[class*="option" i]')]
        .find(o => { const r = o.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
    }"""

    def _open_dial_and_type(self, field, terms=None) -> bool:
        """Open the country picker and type into whatever it focuses.

        WHY THE KEYBOARD AND NOT THE INPUT.

        These pickers layer two controls: the one this engine extracted, and
        the widget's OWN search box, which only exists while the list is open
        and which is what receives focus when it opens. Filling the extracted
        control left the list showing all 244 countries -- United States,
        Afghanistan, Åland Islands... -- because nothing had been typed where
        the widget was listening. Keys go to the focused element, which is
        exactly the box a person types into.
        """
        try:
            target = self.field_locator(field.key)
            if not target.count():
                dom_id = str(getattr(field, "dom_id", "") or "").strip()
                if not dom_id:
                    return False
                target = self.page.locator(f'[id="{dom_id}"]').first
                if not target.count():
                    return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_dial_and_type.locate")
            return False
        # A NATIVE <select> IS CHOSEN BY VALUE, NEVER TYPED INTO. Kuehne+Nagel's
        # "Country Code" select took the "T" of "Türkiye" as a type-ahead jump,
        # the page re-rendered, focus fell to Postal Code and the rest of the
        # word went there ("34000ürkiye").
        try:
            if str(target.evaluate("el => el.tagName") or "").upper() == "SELECT":
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_dial_and_type.tag")
        country = applicant.phone_country()
        named = [f"{name} {country.dial_code}" for name in (country.english, country.name)]
        for term in (terms or dial_search_terms()):
            try:
                clear_of_cover(target)
                target.click(timeout=4_000, force=True)
                # Keys go to the focused element: wait until the picker is
                # open with a typing box focused, not a fixed 350 ms.
                ready = True
                try:
                    self.page.wait_for_function(self._DIAL_READY_JS, timeout=350, polling="raf")
                except Exception as _obs_exc:  # noqa: BLE001 - late picker: type anyway
                    ready = False
                    obs.swallowed(_obs_exc, "_open_dial_and_type.ready")
                if not self._keys_reach(target):
                    continue
                # THE SEARCH BOX REMEMBERS THE LAST TERM. TalentGlade reopened
                # with "Turkey" in it; "+90" made "Turkey+90", no row, and the
                # number stayed under +49 (2026-12-20). Only the picker's own
                # box is selected, never an answer of the form.
                self.page.evaluate(
                    """() => { const a = document.activeElement;
                      if (a && a.matches?.('input') && !a.hasAttribute('data-eaa-field') && a.value) a.select(); }""")
                self.page.keyboard.type(term, delay=60)
                # The term makes the wait end on the FILTERED list (<=12 rows
                # or the term on top), which is what the fixed 700 ms
                # sleep before it was guessing at.
                options = self._wait_for_real_dropdown_options(2500, target, term)
                if not options:
                    # No typing box opened and no row came: another spelling
                    # opens nothing either (Paylocity, 3.5 s each, 2026-12-25).
                    if not ready and not getattr(self, "_list_said_empty", False):
                        break
                    continue
                picked = self._click_visible_dropdown_choice(
                    target, named[0],
                    [*named, country.english, country.name, term],
                )
                # _await_dial_shows_home polls; it only needs a first beat.
                self.page.wait_for_timeout(120)
                if picked and self._await_dial_shows_home(field, 900):
                    print(f"      ✓ Phone dial country: '{term}' yazıldı, {country.name} {country.dial_code} seçildi")
                    obs.event("phone.dial_typed", term=term)
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_open_dial_and_type")
                continue
        return False

    def _dial_control_shows_home(self, field) -> bool:
        """Does THIS picker display the applicant's own country?

        The page-wide check answers "is there a control here that says +90",
        which is the right question for a widget whose state lives in a sibling
        and the wrong one for deciding that a particular control is already
        answered: on a live Greenhouse form it said yes while the Country box
        beside Phone was visibly empty, and a required field was skipped.
        """
        try:
            target = self.field_locator(field.key)
            if not target.count():
                # A RERENDER MOVES THE MARKER, NOT THE CONTROL.
                #
                # data-eaa-field is stamped per extraction and react-select
                # replaces its input on every keystroke, so the key can point
                # at nothing a moment after the answer was committed -- and the
                # verifier then reported an empty control and cleared a correct
                # one. The site's own id does not move.
                dom_id = str(getattr(field, "dom_id", "") or "").strip()
                target = (
                    self.page.locator(f'[id="{dom_id}"]').first if dom_id else None
                )
                if target is None or not target.count():
                    # THE PICKER REPLACES ITS OWN INPUT, ID AND ALL.
                    # Rippling's react-select mounts a new node per keystroke
                    # with a new id ("field-158" -> "field-154"), so the marker
                    # AND the extracted id are both gone the moment the row
                    # commits: a write that had worked was reported unverified,
                    # the writer raised, and the visible "+90 TR" was thrown
                    # away on every pass.
                    relocated = self._relocate_field(field)
                    if relocated is None:
                        return False
                    target = self.field_locator(relocated.key)
                    if not target.count():
                        return False
            # Its own placeholder outranks the "+90..." typed in the box beside it.
            if self._blank_dial_list():
                return False
            if eval_deep(target, self._DIAL_SHOWS_HOME, default=False):
                return True
            # THE NUMBER CAN CARRY ITS OWN COUNTRY. Tally's picker button says
            # "Country" while the tel box beside it holds "+90 530 ..."; read
            # as an empty prefix, Turkey was picked again and the widget
            # appended "90" to the number ("+90 530 123 45 6790").
            return bool(target.evaluate(
                r"""(node, code) => {
                  let cur = node.parentElement;
                  for (let d = 0; cur && d < 5; d++, cur = cur.parentElement) {
                    const tels = [...cur.querySelectorAll('input[type="tel"]')];
                    if (tels.length > 1) return false;
                    if (tels.length === 1) return !!code && new RegExp('^\\s*\\+\\s*'+code+'[\\s\\d]{7,}$').test(tels[0].value || '');
                  }
                  return false;
                }""",
                applicant.phone_country().dial,
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_dial_control_shows_home")
            return False

    def _any_verified_home_phone_country(self) -> bool:
        """Return True only when a live phone widget visibly stores Türkiye/+90."""
        if self._blank_dial_list():
            return False
        scopes = [self.page, *[
            frame for frame in app_frames(self.page)
            if frame is not self.page.main_frame
        ]]
        for scope in scopes:
            try:
                tels = scope.locator(
                    'input[type="tel"], input[autocomplete="tel"], '
                    'input[autocomplete="tel-national"], input[name*="phone" i], '
                    'input[id*="phone" i], input[name*="mobile" i], input[id*="mobile" i]'
                )
                for i in range(min(tels.count(), 8)):
                    tel = tels.nth(i)
                    if tel.is_visible(timeout=100) and self._phone_country_verified_near_target(tel):
                        return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_any_verified_home_phone_country")

            # Oracle HCM can render the number as a plain text input. Verify the
            # visible Country-code control directly rather than requiring a TEL
            # neighbour.
            # READ THE COMPOSED TREE, NOT THE LIGHT ONE.
            #
            # This probe used document.querySelectorAll and therefore answered
            # "no phone country control on this page" for every web-component
            # ATS. On a live SmartRecruiters form the picker already showed the
            # applicant's own +90 -- parsed from the CV -- and the writer was
            # told the selection could not be verified, so it re-opened and
            # re-selected the country on every single pass and finally reported
            # the field as unfillable. The control was correct the whole time.
            try:
                if bool(eval_deep(scope, "() => {" + home_country_js(phone=True) + r"""
                      const NS=window.__EAA;
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';};
                      const good=(v,val)=>{const raw=clean(v);return dialWord(raw)||isHomeCountry(raw,val||'');};
                      for(const el of NS.deepQueryAll('select,[role="combobox"],[aria-haspopup="listbox"],button,input,[data-country-code],[data-dial-code]').filter(visible)){
                        const own=norm([el.getAttribute?.('aria-label'),el.getAttribute?.('placeholder'),el.getAttribute?.('title'),el.name,el.id].filter(Boolean).join(' '));
                        let wrap=''; let cur=el;
                        for(let d=0;cur&&d<5;d++){
                          const t=norm(NS.deepTextOf(cur,300));
                          if(/phone number|telephone|mobile/.test(t)){wrap=t;break;}
                          const root=cur.getRootNode?.();
                          cur=cur.parentElement||((root&&root.nodeType===11)?root.host:null);
                        }
                        if(!(/country code|dial code|calling code|phone code/.test(own)||(/country code|dial code|calling code|phone code/.test(wrap)&&/phone number|telephone|mobile/.test(wrap)))) continue;
                        if(String(el.tagName||'').toLowerCase()==='select'){const opt=el.options?.[el.selectedIndex];if(opt&&good(opt.text,opt.value))return true;continue;}
                        const evidence=[NS.deepTextOf(el,120),el.value,el.getAttribute?.('aria-valuetext'),el.getAttribute?.('data-value'),el.getAttribute?.('data-country-code'),el.getAttribute?.('data-dial-code')].filter(Boolean).join(' ');
                        if(good(evidence,'')) return true;
                      }
                      return false;
                    }
                """, default=False)):
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    def _phone_part_probe(field: DetectedField) -> str:
        """The words that name this control, id first.

        THE SITE'S OWN ID OUTRANKS A REPAIRED LABEL. Immediately after Apply
        Manually, Workday has not yet drawn the `label[for]` relations, and
        extraction named BOTH `phoneNumber--phoneType` and
        `phoneNumber--countryPhoneCode` "Phone Number" from the section
        heading. Every receipt then landed on the number's operation, so the
        engine believed the applicant's phone number was "Türkiye (+90)" and
        typed it into the box, which Workday answered with "Enter a valid
        format for Phone Number."

        `phoneNumber--countryPhoneCode` is not ambiguous, and neither is any
        other author's id: camel case and separators are just word breaks.
        """
        machine = " ".join(
            str(getattr(field, name, "") or "")
            for name in ("dom_id", "name", "automation_id")
        )
        machine = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", machine)
        machine = re.sub(r"[_\-.:\[\]]+", " ", machine)
        return normalize_text(machine)

    def _phone_part_role(self, field: DetectedField) -> str:
        """Which HALF of a phone widget this control is.

        A PHONE WIDGET IS SEVERAL QUESTIONS, NOT ONE. Every control whose label
        contains "phone" used to share the single operation key
        `phone:number`, so on Workday -- which renders Phone Device Type,
        Country Phone Code, Phone Number and Phone Extension as four separate
        required controls -- one receipt satisfied all four. The country code
        was committed as `Türkiye (+90)` and the engine then believed the
        SUBSCRIBER NUMBER had been answered with a country name, looked for
        5301234566 among that control's options, and stopped the run.

        A bare "Phone" or "Mobile" is still the number, which is what every
        single-input form asks for.
        """
        label_hint = normalize_text(
            f"{field.label} {getattr(field, 'placeholder', '') or ''}"
        )
        # THE ROWS SAY WHAT THE CONTROL IS. Nordea's SuccessFactors labels the
        # device-type list "Phone Number" too (Cell/Home/Work/...); sharing
        # phone:number with the number box, "Cell" read as damage to
        # 5301234566 and the two were rewritten in turn until the timeout.
        rows = [normalize_text(str(o)) for o in (field.options or []) if str(o).strip()]
        device = {"cell", "mobile", "home", "work", "business", "voip", "fax", "landline", "personal", "other", "pager"}
        if len(rows) >= 2 and sum(1 for r in rows if r in device or r.split(" ")[0] in device) >= max(2, len(rows) - 2):
            return "device_type"
        # A LIST IS NOT THE NUMBER. Alter Domus draws "Phone Number" as a
        # combobox whose rows load only when opened: with no rows read yet it
        # took phone:number beside the real tel box, and coverage held Next.
        # A dial list is recognised before this (phone:dial_country).
        if str(field.kind or "") in {"select", "combobox"} and not rows and not re.search(r"\d{4,}", str(field.value or "")):
            if not any(token in label_hint for token in ("country code", "dial", "calling code", "prefix", "vorwahl", "landcode")):
                return "device_type"
        # The id is asked first and, when it names a part, it decides.
        for hint in (self._phone_part_probe(field), label_hint):
            if not hint:
                continue
            best_role, best_len = "number", 0
            for role, words in self._PHONE_PART_WORDS.items():
                for word in words:
                    if word in hint and len(word) > best_len:
                        best_role, best_len = role, len(word)
            if best_role != "number":
                return best_role
        return "number"

    def _answer_dial_field_first(self, fields=None) -> bool:
        """Set the form's separate dial-code control to +90 before the number.

        THE CODE BEFORE THE NUMBER. The legacy prepass cannot drive every
        picker (Red Bull's cosmos-select): the number was then written as
        "+905301234566" under +43, and the code chosen later left a doubled
        prefix. The dial field is answered through the normal writer.
        """
        try:
            fields = list(fields) if fields is not None else list(self.extract_fields())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_dial_field_first.extract")
            return False
        dial = next((
            other for other in fields
            if other.kind in {"select", "combobox"}
            and self._is_phone_dial_field_runtime(other)
        ), None)
        if dial is None:
            return False
        if self._dial_control_shows_home(dial):
            return True
        try:
            self._fill_field_with_recovery(dial, applicant.phone_country().dial_code)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_dial_field_first.write")
            return False
        return bool(self._dial_control_shows_home(dial))

    def _revalidate_phone_number_after(self, field: DetectedField) -> None:
        """Drop an accepted phone number the widget clobbered on country change."""
        expected = getattr(self, "_completed_operations", {}).get("phone:number")
        if not expected:
            return
        # A NUMBER THE OPERATOR LEFT DURING A PAUSE IS NOT A WIPED NUMBER.
        # This guard restores the value from the receipt, which still holds
        # what the ENGINE wrote; running it after a manual takeover would undo
        # the correction the human had just typed in.
        if "phone:number" in getattr(self, "_manual_locked_operations", {}):
            return
        # THE NUMBER'S OWN FIELD IS NOT A COUNTRY FIELD. This guard exists to
        # notice a subscriber number the widget wiped when its COUNTRY changed,
        # and it reads the surrounding text to recognise one. On Workday the
        # Phone Number box sits directly beneath "Country Phone Code", so its
        # context matched, and answering the number invalidated the number:
        # the receipt was dropped, the value was declared missing, and three
        # retries later a correctly filled required field ended the run.
        if self._operation_key(field) == "phone:number":
            return
        # A previous step's phone receipt is not evidence that this question
        # is a phone widget. Context can contain entire neighbouring questions.
        if not self._is_phone_dial_field_runtime(field):
            return
        digits = re.sub(r"[^0-9]", "", str(expected))[-7:]
        if not digits:
            return
        try:
            live = self._scope.evaluate(
                r"""
                () => [...document.querySelectorAll(
                  'input[type="tel"],input[name*="phone" i],input[id*="phone" i],input[autocomplete^="tel"],input[name="tel" i],input[id="tel" i]'
                )].map(el => String(el.value || ''))
                """
            )
        except Exception:
            return
        if any(digits in re.sub(r"[^0-9]", "", str(value)) for value in (live or [])):
            return
        self._completed_operations.pop("phone:number", None)
        self._deferred_operations.discard("phone:number")
        # The format that was accepted is still the right one - the widget
        # wiped it, it was not rejected. Rewind the candidate rotation so the
        # rewrite repeats that format instead of trying a worse variant.
        self._phone_fill_attempts.pop("phone:number", None)
        self._phone_country_ready = False

        # Queueing the rewrite was not enough. Observed on a live Greenhouse
        # form: the guard fired, the rewrite was queued - and then the country
        # field itself failed twice and stopped the run, so the loop never came
        # back and the number stayed "90" on a submitted-looking form.
        #
        # Restore it here instead. Writing the value back is deterministic and
        # does not depend on the loop surviving whatever went wrong in the
        # field that clobbered it; the queue flags above stay as a second
        # chance if this direct write is refused.
        restored = self._restore_phone_number(str(expected))
        print(
            f"      [PHONE-GUARD] {field.label[:50]}: country change wiped the "
            f"phone number; {'restored immediately' if restored else 'queued for rewrite'}"
        )

    def _restore_phone_number(self, expected: str) -> bool:
        """Write the known-good number straight back into the subscriber box."""
        wanted = re.sub(r"[^0-9]", "", str(expected))
        if not wanted:
            return False
        try:
            written = self._scope.evaluate(
                r"""
                (wanted) => {
                  const nodes = [...document.querySelectorAll(
                    'input[type="tel"],input[name*="phone" i],input[id*="phone" i],input[autocomplete^="tel"],input[name="tel" i],input[id="tel" i]'
                  )];
                  let done = 0;
                  for (const el of nodes) {
                    if (el.disabled || el.readOnly) continue;
                    const digits = String(el.value || '').replace(/[^0-9]/g, '');
                    // Leave a box that already holds the number alone; repair
                    // the one the widget reduced to a dial code or emptied.
                    if (digits.endsWith(wanted.slice(-7))) continue;
                    if (digits && digits.length > 4 && !wanted.endsWith(digits)) continue;
                    const setter = Object.getOwnPropertyDescriptor(
                      window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, wanted);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    done++;
                  }
                  return done;
                }
                """,
                wanted,
            )
        except Exception:  # noqa: BLE001 - the queued rewrite is the fallback
            return False
        if not written:
            return False
        # Only claim success when the value is actually there afterwards.
        try:
            live = self._scope.evaluate(
                r"""
                () => [...document.querySelectorAll(
                  'input[type="tel"],input[name*="phone" i],input[id*="phone" i],input[autocomplete^="tel"],input[name="tel" i],input[id="tel" i]'
                )].map(el => String(el.value || ''))
                """
            )
        except Exception:  # noqa: BLE001
            return False
        tail = wanted[-7:]
        return any(tail in re.sub(r"[^0-9]", "", str(v)) for v in (live or []))

    def _live_applicant_phone_present(self) -> bool:
        """Verify the live composite applicant-phone widget as one unit."""
        self._scope = self._select_scope()
        try:
            return bool(self._scope.evaluate(
                "() => {" + home_country_js(phone=True)
                + f"const minDigits={applicant.national_length()};" + r"""
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el)return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const ownLabel=el=>{
                    const parts=[el.getAttribute?.('aria-label')||'',el.name||'',el.id||'',el.placeholder||''];
                    if(el.id){
                      const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
                      if(lab)parts.unshift(lab.innerText||lab.textContent||'');
                    }
                    const owner=el.closest?.('label,fieldset,[role="group"],[class*="field" i],[class*="form-group" i]');
                    const lab=owner?.querySelector?.('label,legend,[class*="label" i]');
                    if(lab)parts.unshift(lab.innerText||lab.textContent||'');
                    return norm(parts.join(' '));
                  };
                  const phoneRx=/(^|\b)(phone|phone number|telephone|mobile|cell phone|gsm|telefon|telefonnummer|telefono|telephone portable)(\b|$)/i;
                  const nonPhone=/(address|street|city|state|province|postal|zip|first name|last name|email)/i;
                  const candidates=[...document.querySelectorAll('input:not([type="hidden"]),[role="textbox"]')]
                    .filter(el=>visible(el)&&!el.closest?.('footer,[role="contentinfo"]'))
                    .filter(el=>{
                      const hint=ownLabel(el);
                      return (String(el.type||'').toLowerCase()==='tel'||phoneRx.test(hint))&&!nonPhone.test(hint);
                    });
                  for(const el of candidates){
                    const digits=String(el.value||'').replace(/\D/g,'');
                    if(digits.length<minDigits||digits.length>15)continue;
                    if(el.validity && !el.validity.valid)continue;
                    if(clean(el.validationMessage||''))continue;
                    let widget=el.parentElement;
                    for(let depth=0;widget&&depth<4;depth++,widget=widget.parentElement){
                      const dial=[...widget.querySelectorAll('select,[role="combobox"]')].filter(visible)
                        .find(x=>/(country|dial|calling|phone code|prefix)/i.test(ownLabel(x)));
                      if(!dial)continue;
                      const selected=clean(
                        dial.options?.[dial.selectedIndex]?.text
                        ||dial.value||dial.getAttribute?.('aria-valuetext')||dial.innerText||''
                      );
                      if(!isHomeCountry(selected,''))return false;
                      break;
                    }
                    return true;
                  }
                  return false;
                }
                """
            ))
        except Exception:
            return False

    def _try_global_phone_country_selector(self) -> bool:
        """Handle split phone widgets whose dial control is not adjacent to a TEL input.

        Oracle HCM/Redwood is the main example: the visible left control says
        ``Country code`` and the subscriber-number input is a plain text input.
        Older logic started from ``input[type=tel]`` and therefore never even
        discovered the country-code trigger.
        """
        scopes = [self.page, *[
            frame for frame in app_frames(self.page)
            if frame is not self.page.main_frame
        ]]
        for scope in scopes:
            self._check_cancelled()
            try:
                status = scope.evaluate(
                    "(vocab) => {" + home_country_js(phone=True) + r"""
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>1 && r.height>1 && st.display!=='none'
                          && st.visibility!=='hidden';
                      };
                      const phoneRx=new RegExp('(?:'+vocab.phone+')');
                      document.querySelectorAll('[data-eaa-global-phone-trigger]').forEach(
                        el=>el.removeAttribute('data-eaa-global-phone-trigger')
                      );

                      const labelledBy=el=>String(el.getAttribute?.('aria-labelledby')||'')
                        .split(/\s+/).map(id=>id&&document.getElementById(id))
                        .filter(Boolean).map(n=>n.innerText||n.textContent||'').join(' ');
                      const ownHint=el=>norm([
                        el.getAttribute?.('aria-label'), labelledBy(el),
                        el.getAttribute?.('placeholder'),
                        el.getAttribute?.('title'), el.name, el.id, el.innerText
                      ].filter(Boolean).join(' '));
                      const wrapperText=el=>{
                        let cur=el.parentElement;
                        for(let depth=0;cur&&depth<5;depth++,cur=cur.parentElement){
                          const t=norm(cur.innerText||cur.textContent||'');
                          if(phoneRx.test(t)) return t.slice(0,700);
                        }
                        return '';
                      };
                      const candidates=[...document.querySelectorAll(
                        'select,[role="combobox"],[aria-haspopup="listbox"],button,'
                        +'input[role="combobox"],input[aria-haspopup="listbox"],'
                        +'[class*="selected-flag" i],[class*="flag-container" i],'
                        +'[class*="selected-country" i],[class*="country-selector" i],'
                        +'[class*="dial-code" i],[data-country-code],[data-dial-code]'
                      )].filter(visible)
                        // AN OPEN MODAL OWNS THE PAGE. askblue's application
                        // dialog closed when this scan clicked a control behind
                        // it, and every field "vanished from the DOM".
                        .filter(el=>{
                          const NS=window.__EAA;
                          if(NS && typeof NS.inert==='function'){ try{ if(NS.inert(el)) return false; }catch(_){} }
                          const modal=[...document.querySelectorAll('[role="dialog"],[aria-modal="true"],dialog[open]')]
                            .filter(visible).pop();
                          return !modal || modal.contains(el);
                        });
                      // A control that names itself for the dial code wins over
                      // one that only sits near that text: DOM order put Oracle's
                      // "Edit email address" (same card as "Country code") first
                      // and clicking it left the application.
                      const codeRx=/country code|dial code|calling code|phone code/;
                      candidates.sort((a,b)=>Number(codeRx.test(ownHint(b)))-Number(codeRx.test(ownHint(a))));
                      for(const el of candidates){
                        const own=ownHint(el), wrap=wrapperText(el);
                        const codeOwn=codeRx.test(own);
                        // Named for another job (edit email, back, submit): never a
                        // dial trigger, whatever text its wrapper carries.
                        const ownForeign=!!own && !codeOwn
                          && !/\+\s*\d|\bflag|countr|dial|\biti\b/.test(own);
                        const codeWrap=/country code|dial code|calling code|phone code/.test(wrap);
                        const phoneWrap=phoneRx.test(wrap);
                        const structuralHint=norm([
                          el.className, el.getAttribute?.('data-country-code'),
                          el.getAttribute?.('data-dial-code')
                        ].filter(Boolean).join(' '));
                        // "iti" is intl-tel-input's class PREFIX (iti, iti__flag),
                        // never a substring: askblue's submit/close buttons carry
                        // "transition-all", matched "iti" and were clicked as the
                        // dial trigger -- the application dialog closed.
                        const structuralDial=/selected flag|flag container|selected country|country selector|dial code|(?:^|\s)iti(?:__|\s|$)/.test(structuralHint);
                        const tag=String(el.tagName||'').toLowerCase();
                        const role=norm(el.getAttribute?.('role'));
                        const popup=norm(el.getAttribute?.('aria-haspopup'));
                        const subscriberOwn=(phoneRx.test(own)||/subscriber/.test(own)) && !codeOwn;

                        // Subscriber inputs MUST NEVER become a country-code
                        // trigger merely because their wrapper also contains a
                        // dial-code control. The v66 global fallback focused the
                        // phone input then typed 90,+90,Turkey,Türkiye into it.
                        if(tag==='input' && subscriberOwn) continue;
                        if(tag==='input' && !codeOwn && role!=='combobox' && popup!=='listbox') continue;
                        if(!(
                          codeOwn
                          || (!ownForeign && (tag!=='input' || role==='combobox' || popup==='listbox') && codeWrap && phoneWrap)
                          || (structuralDial && phoneWrap)
                        )) continue;

                        if(tag==='select'){
                          const opts=[...(el.options||[])];
                          const wanted=opts.find(o=>dialWord(o.text) && isHomeCountry(o.text,''))
                            || opts.find(o=>dialWord(o.text))
                            || opts.find(o=>isHomeCountry(o.text,o.value));
                          if(wanted){
                            const cur=el.options?.[el.selectedIndex];
                            if(cur && isHomeCountry(cur.text,cur.value)){
                              return {status:'ready'};
                            }
                            const setter=Object.getOwnPropertyDescriptor(
                              window.HTMLSelectElement.prototype,'value')?.set;
                            if(setter){ setter.call(el, wanted.value); }
                            else { el.value=wanted.value; }
                            wanted.selected=true;
                            el.dispatchEvent(new Event('input',{bubbles:true}));
                            el.dispatchEvent(new Event('change',{bubbles:true}));
                            return {status:'changed'};
                          }
                        }

                        const current=clean([
                          el.innerText,el.textContent,el.value,
                          el.getAttribute?.('aria-valuetext'),el.getAttribute?.('data-value'),
                          el.getAttribute?.('title')
                        ].filter(Boolean).join(' '));
                        if(dialWord(current) && isHomeCountry(current,'')){
                          return {status:'ready'};
                        }
                        el.setAttribute('data-eaa-global-phone-trigger','1');
                        return {status:'trigger'};
                      }
                      return {status:'none'};
                    }
                    """,
                    {"phone": phone_word_alternation()},
                ) or {}
            except Exception:
                continue

            state = str(status.get("status") or "")
            if state in {"ready", "changed"}:
                self.page.wait_for_timeout(80)
                if self._any_verified_home_phone_country():
                    self._phone_country_ready = True
                    return state == "changed"
            if state != "trigger":
                continue

            try:
                trigger = scope.locator('[data-eaa-global-phone-trigger="1"]').first
                if not trigger.count() or not trigger.is_visible(timeout=300):
                    continue
                clear_of_cover(trigger)
                trigger.click(force=True, timeout=1200)
                self.page.wait_for_timeout(120)
            except Exception:
                continue

            # Search/typeahead is deterministic and bounded. Oracle JET, MUI,
            # React-Select and many custom listboxes all respond to one of these.
            for term in (*(t for t in dial_search_terms() if t[0] != "+"), applicant.phone_country().dial_code, applicant.phone_country().dial):
                self._check_cancelled()
                try:
                    searches = scope.locator(
                        'input[role="searchbox"]:not([type="tel"]),'
                        'input[placeholder*="search" i]:not([type="tel"]):not([name*="phone" i]):not([id*="phone" i]),'
                        'input[aria-label*="search" i]:not([type="tel"]):not([name*="phone" i]):not([id*="phone" i]),'
                        'input[placeholder*="country" i]:not([type="tel"]):not([name*="phone" i]):not([id*="phone" i])'
                    )
                    typed = False
                    for i in range(min(searches.count(), 6)):
                        box = searches.nth(i)
                        if box.is_visible(timeout=120):
                            box.fill(term, timeout=500)
                            typed = True
                            self.page.wait_for_timeout(70)
                            break
                    # Fail closed when the widget exposes no dedicated
                    # search/typeahead input. Global keyboard typing can land in
                    # the subscriber phone box and corrupt it. We can still click
                    # an already-rendered option below without typing anything.
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_try_global_phone_country_selector")

                try:
                    clicked = bool(scope.evaluate(
                        "() => {" + home_country_js(phone=True) + r"""
                          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                          const norm=v=>clean(v).normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                          const visible=el=>{
                            const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                            return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';
                          };
                          const nodes=[...document.querySelectorAll(
                            '[role="option"],[role="menuitem"],li,oj-option,oj-list-item-layout,'
                            +'[class*="option" i],[class*="result" i],[data-value]'
                          )].filter(visible);
                          const score=el=>{
                            const raw=clean((el.innerText||el.textContent||'')+' '+(el.getAttribute?.('aria-label')||''));
                            const named=isHomeCountry(raw, el.getAttribute?.('data-value')||'');
                            if(named && dialWord(raw)) return 4;
                            if(new RegExp('^\\+?\\s*'+homeDial+'\\b|\\(\\+?\\s*'+homeDial+'\\)').test(raw)&&homeDial) return 3;
                            if(named) return 2;
                            return 0;
                          };
                          const best=nodes.map(el=>({el,s:score(el)})).filter(x=>x.s>0).sort((a,b)=>b.s-a.s)[0];
                          if(!best) return false;
                          best.el.click();
                          return true;
                        }
                    """))
                except Exception:
                    clicked = False
                if clicked:
                    self.page.wait_for_timeout(120)
                    if self._any_verified_home_phone_country():
                        self._phone_country_ready = True
                        return True

                try:
                    self._safe_escape()
                    clear_of_cover(trigger)
                    trigger.click(force=True, timeout=600)
                    self.page.wait_for_timeout(60)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_try_global_phone_country_selector")

            try:
                self._safe_escape()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_try_global_phone_country_selector")
        return False

    _CODED_DIAL_JS = r"""(dial) => {
      const shown = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      document.querySelectorAll('[data-eaa-coded-dial]').forEach(e => e.removeAttribute('data-eaa-coded-dial'));
      for (const box of document.querySelectorAll('input[type=tel],input[id*="phone" i],input[id*="mobile" i],input[name*="phone" i],input[name*="mobile" i]')) {
        if (!shown(box) || box.closest('.iti,.intl-tel-input')) continue;
        for (let up = box.parentElement, d = 0; up && d < 5; d++, up = up.parentElement) {
          if (up.querySelectorAll('input:not([type=hidden]),select,textarea').length > 1) break;
          const code = [...up.querySelectorAll('*')].filter(e => shown(e)
            && /(?:^|[\s_-])(?:intl-?tel|phone|area|dial|tel|country)-?code(?:$|[\s_-])/i.test(' ' + (e.getAttribute('class') || '') + ' ')
            && !e.querySelector('input,select,button')).pop();
          if (!code) continue;
          if ((code.innerText || '').replace(/\D/g, '') === dial) return 'already';
          code.setAttribute('data-eaa-coded-dial', '1');
          return 'open';
        }
      }
      return '';
    }"""

    def _pick_coded_dial_row(self) -> str:
        """A hand-drawn code box whose rows carry the code as data.

        Alibaba Cloud draws an empty ``.intl-tel-code`` beside the number: no
        control, no role, no name. Its panel opens at the end of the body with
        ``li[data-code="90"]`` rows, and Submit answered "Please select the
        area code" (2026-12-27). "picked" / "already" / "" (not this widget).
        """
        dial = applicant.dial()
        try:
            state = str(self.page.evaluate(self._CODED_DIAL_JS, dial) or "")
            if state != "open":
                return state
            self.page.locator('[data-eaa-coded-dial="1"]').first.click(timeout=2_000)
            row = self.page.locator(f'li[data-code="{dial}"]:visible, li[data-dial-code="{dial}"]:visible').first
            row.wait_for(state="visible", timeout=1_500)
            row.click(timeout=2_000)
            self.page.wait_for_timeout(250)
            if self.page.evaluate(self._CODED_DIAL_JS, dial) == "already":
                print(f"      [PHONE-DIAL] çizilmiş kod kutusundan +{dial} seçildi")
                return "picked"
        except Exception as exc:  # noqa: BLE001 - not this widget
            obs.swallowed(exc, "phone.coded_dial_row")
        return ""

    def _ensure_phone_country_selector(self) -> bool:
        """Set a split phone-country widget to Türkiye/+90 without list crawling.

        Fast path:
        1. native select -> one browser-side option scan/change;
        2. custom dropdown -> open once, use its country-search input when
           available, then click Turkey/Türkiye/+90 in one DOM pass;
        3. bounded 4-pass virtual-list fallback.

        The successful country state is cached for the whole application session,
        so the same 200+ country widget is never scanned again.
        """
        if self._phone_country_ready:
            if self._any_verified_home_phone_country():
                return False
            self._phone_country_ready = False

        self._check_cancelled()
        coded = self._pick_coded_dial_row()
        if coded:
            self._phone_country_ready = True
            return coded == "picked"
        scopes = [self.page, *[
            frame for frame in app_frames(self.page)
            if frame is not self.page.main_frame
        ]]

        # Native and custom phone widgets are identified only around tel-like
        # inputs, so the applicant's separate Country field is never touched.
        for scope in scopes:
            self._check_cancelled()
            try:
                result = scope.evaluate(
                    "(vocab) => {" + home_country_js(phone=True) + r"""
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>0 && r.height>0
                          && st.display!=='none' && st.visibility!=='hidden';
                      };
                      const phoneRx=new RegExp('(?:'+vocab.phone+')');

                      const tels=[...document.querySelectorAll(
                        'input[type="tel"], input[autocomplete="tel"], '
                        + 'input[autocomplete="tel-national"], '
                        + 'input[name*="phone" i], input[id*="phone" i], '
                        + 'input[name*="mobile" i], input[id*="mobile" i]'
                      )].filter(visible);
                      document.querySelectorAll('[data-eaa-phone-trigger]')
                        .forEach(el=>el.removeAttribute('data-eaa-phone-trigger'));

                      for(const tel of tels.slice(0,8)){
                        let wrapper=tel.parentElement.closest(
                          '[class*="phone" i], [class*="tel" i], '
                          + '[class*="mobile" i], .form-group, .field, '
                          + '[class*="input-container" i], section, fieldset'
                        ) || tel.parentElement;
                        // HASHED CLASS NAMES NAME NOTHING. Yourfirm's dial button
                        // (div role=select > button "+49") is the input box's
                        // sibling; the box's own parent held only the input and
                        // the number went in beside +971/+49 (wilhelm.tel). Climb
                        // while no other typed-in control joins the wrapper.
                        const dialish='select,button,[role="button"],[role="combobox"],[role="select"],[aria-haspopup]';
                        for(let up=wrapper, k=0; up && k<3 && !up.querySelector(dialish); k++){
                          const next=up.parentElement;
                          if(!next) break;
                          const others=[...next.querySelectorAll('input:not([type=hidden]),textarea')].filter(x=>x!==tel && visible(x));
                          if(others.length) break;
                          wrapper=next; up=next;
                        }
                        // AN ADDRESS BLOCK'S COUNTRY IS NOT THE PHONE'S. BambooHR's
                        // Phone sits in the same section as Address/City/Province/
                        // Country; "Country" was taken for the dial picker, re-picked
                        // after every field, and each re-pick wiped Province. Where
                        // the wrapper also holds address inputs, only a list or
                        // button that SHOWS dial codes (+NN) is the phone's.
                        const addressBlock=[...wrapper.querySelectorAll('input,select,textarea')].some(x=>
                          x!==tel && /(street|address|city|zip|postal|state|province|region)/i.test(
                            [x.name,x.id,x.getAttribute('aria-label'),x.getAttribute('autocomplete')].filter(Boolean).join(' ')));

                        // Hidden styled native SELECTs are common.  Visibility is
                        // intentionally NOT required here.
                        for(const sel of [...wrapper.querySelectorAll('select')].slice(0,10)){
                          const opts=[...(sel.options||[])];
                          const dialCount=opts.filter(o=>/\+\s*\d{1,4}\b/.test(clean(o.text))).length;
                          const own=norm((sel.name||'')+' '+(sel.getAttribute('aria-label')||''));
                          const namedPhoneCountry=phoneRx.test(own)
                            || /country|calling|dial/.test(own);
                          // A TRANSLATED LIST STILL CARRIES ISO CODES. The
                          // Dutch rows say "Turkije" and no row shows a dial
                          // code at all; every value is "BE", "TR", "DE".
                          const isoRows=opts.filter(
                            o=>/^[a-z]{2}$/i.test(String(o.value||'').trim())
                          ).length;
                          const isoList=opts.length>=30 && isoRows>=opts.length*0.8;
                          if(dialCount < 8 && !namedPhoneCountry && !isoList) continue;
                          if(addressBlock && dialCount < 8) continue;
                          const wanted=opts.find(o=>
                            dialPlus(o.text) && isHomeCountry(o.text,'')
                          ) || opts.find(o=>dialPlus(o.text))
                            || ((namedPhoneCountry||isoList)
                                && opts.find(o=>isHomeCountry(o.text,o.value)));
                          if(!wanted) continue;
                          const current=sel.options?.[sel.selectedIndex];
                          const already=current
                            && current.value === wanted.value;
                          if(!already){
                            // React keeps its own copy of the value; a plain
                            // assignment is overwritten on the next render.
                            const setter=Object.getOwnPropertyDescriptor(
                              window.HTMLSelectElement.prototype,'value'
                            )?.set;
                            if(setter){ setter.call(sel, wanted.value); }
                            else { sel.value=wanted.value; }
                            wanted.selected=true;
                            sel.dispatchEvent(new Event('input',{bubbles:true}));
                            sel.dispatchEvent(new Event('change',{bubbles:true}));
                          }
                          return {status: already ? 'ready' : 'changed'};
                        }

                        // Detect an already selected custom +90 button.
                        // Nearest to the number first: elevato initialises
                        // intl-tel-input twice on one box, and the OUTER flag
                        // (+90) answered for the inner one the input obeys (+48).
                        const depth=n=>{let d=0;for(let c=n;c;c=c.parentElement)d++;return d;};
                        const shared=n=>{let c=n;while(c&&!c.contains(tel))c=c.parentElement;return c?depth(c):0;};
                        const nodes=[...wrapper.querySelectorAll(
                          'button,[role="button"],[role="combobox"],'
                          + '[aria-haspopup="listbox"],[class*="country" i],'
                          + '[class*="dial" i],[class*="flag" i]'
                        )].filter(visible)
                          .map((n,i)=>({n,i,s:shared(n)}))
                          .sort((a,b)=>b.s-a.s||a.i-b.i).map(x=>x.n);
                        const nearest=nodes.length?shared(nodes[0]):0;
                        for(const node of nodes){
                          if(shared(node)<nearest) break;
                          const txt=clean(
                            (node.innerText||'')+' '
                            +(node.value||'')+' '
                            +(node.getAttribute('aria-label')||'')+' '
                            +(node.getAttribute('title')||'')
                          );
                          // +90 is Türkiye's code alone: Oracle's combobox
                          // shows just "+90", and reopening it to re-pick the
                          // row left the list open over the form.
                          if(dialPlus(txt) && (isHomeCountry(txt,'') || clean(node.value).replace(/\s+/g,'')==='+'+homeDial)){
                            return {status:'ready'};
                          }
                          // A control that NAMES itself the calling code and
                          // shows Türkiye is answered without "+90" on it:
                          // Recruitee's "Select country calling code: Türkiye"
                          // was reopened and its selected row clicked again.
                          if(/(calling|dial|country)[\s-]*code|vorwahl/i.test(node.getAttribute('aria-label')||'')
                             && isHomeCountry(txt,'')){
                            return {status:'ready'};
                          }
                        }

                        // Return one likely trigger for Python to click.
                        for(const node of nodes){
                          const txt=clean(
                            (node.innerText||'')+' '
                            +(node.getAttribute('aria-label')||'')+' '
                            +(node.getAttribute('title')||'')
                          );
                          if(addressBlock && !/\+\s*\d{1,4}\b/.test(txt)) continue;
                          if(
                            /\+\s*\d{1,4}\b/.test(txt)
                            || /country|dial|calling|flag|phone/i.test(txt)
                            || node.getAttribute('role')==='combobox'
                            || node.getAttribute('aria-haspopup')==='listbox'
                          ){
                            if(!node.dataset.eaaPhoneTrigger){
                              node.dataset.eaaPhoneTrigger='1';
                            }
                            return {status:'trigger'};
                          }
                        }
                      }
                      return {status:'none'};
                    }
                    """,
                    {"phone": phone_word_alternation()},
                ) or {}
            except Exception:
                continue

            status = str(result.get("status") or "")
            if status in {"ready", "changed"}:
                # Only a change needs the widget to settle; an already-correct
                # prefix is verified at once.
                if status == "changed":
                    self.page.wait_for_timeout(55)
                    self.page.evaluate("() => new Promise(requestAnimationFrame)")
                if self._any_verified_home_phone_country():
                    self._phone_country_ready = True
                    return status == "changed"
                # A framework may ignore raw select.value/change on a styled
                # widget. Never cache an attempted mutation as accepted state.
                self._phone_country_ready = False
            if status != "trigger":
                continue

            # Open the custom country dropdown once.
            try:
                trigger = scope.locator('[data-eaa-phone-trigger="1"]').first
                if not trigger.count():
                    continue
                clear_of_cover(trigger)
                trigger.click(force=True, timeout=1200)
                self.page.wait_for_timeout(80)
            except Exception:
                continue

            # There was a "type Turkey into the widget's search box" step here.
            # Its selector ('[role!="combobox"]') is not CSS, so it raised on
            # every page and never typed anything; as written it would also
            # have typed into any page-wide "Search..." or Country box. Removed
            # rather than revived.

            # One-pass option click, then the open list is walked to its end
            # (and once from its top). Four 240px steps from "Finland" never
            # reached Türkiye on Recruitee's 240-row list, and the whole open/
            # close cycle was repeated before every contact field.
            wrapped = False
            for _ in range(40):
                self._check_cancelled()
                try:
                    walk = scope.evaluate(
                        "() => {" + home_country_js(phone=True) + r"""
                          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                          const norm=v=>clean(v).normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                          const visible=el=>{
                            if(!el) return false;
                            const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                            return r.width>0 && r.height>0
                              && st.display!=='none' && st.visibility!=='hidden';
                          };
                          const candidates=[...document.querySelectorAll(
                            '[role="option"],[role="listbox"] li,[role="menuitem"],'
                            +'[class*="option" i],[class*="country" i] li'
                          )].filter(visible);
                          // Paycom names nothing: bare <li>s "Albania +355" in a
                          // plain scroller that draws eight rows at a time. Rows
                          // that END in a calling code are the list themselves.
                          const dialRows=[...document.querySelectorAll('li')].filter(el=>
                            visible(el) && /^\D{3,}\+\s*\d[\d\s-]{0,6}$/.test(clean(el.innerText)));
                          if(dialRows.length>=4)
                            for(const el of dialRows) if(!candidates.includes(el)) candidates.push(el);
                          const score=el=>{
                            const raw=el.innerText||el.textContent||'';
                            const named=isHomeCountry(raw,el.getAttribute?.('data-value')||'');
                            const dial=dialPlus(raw);
                            if(named && dial) return 3;
                            if(dial) return 2;
                            if(named) return 1;
                            return 0;
                          };
                          const scored=candidates
                            .map(el=>({el,s:score(el)}))
                            .filter(x=>x.s>0);
                          // The row, not the list: Oracle's container
                          // "cx-select__options" matches [class*=option] too
                          // and holds the +90 row's text.
                          const best=scored
                            .filter(x=>!scored.some(y=>y!==x && x.el.contains(y.el)))
                            .sort((a,b)=>b.s-a.s)[0];
                          if(best){
                            best.el.click();
                            return true;
                          }

                          // Scroll only the open listbox, never the page.
                          const boxes=[...document.querySelectorAll(
                            '[role="listbox"],[class*="menu" i],[class*="dropdown" i]'
                          )].filter(visible);
                          // The list's scroller can be an unnamed child of the
                          // listbox (Recruitee/downshift: a 14 000px div).
                          const box=boxes.find(el=>el.scrollHeight>el.clientHeight+20)
                            || boxes.flatMap(el=>[...el.querySelectorAll('div,ul')])
                              .find(el=>el.scrollHeight>el.clientHeight+20
                                && /auto|scroll/.test(getComputedStyle(el).overflowY))
                            || (dialRows.length>=4 ? (()=>{
                              let n=dialRows[0].parentElement;
                              while(n && n!==document.body && !(n.scrollHeight>n.clientHeight+20
                                && /auto|scroll/.test(getComputedStyle(n).overflowY))) n=n.parentElement;
                              return n===document.body ? null : n;
                            })() : null);
                          if(!box) return 'nobox';
                          // Country names are alphabetical: start near "T".
                          if(!box.dataset.eaaDialWalk){
                            box.dataset.eaaDialWalk='1';
                            box.scrollTop=Math.round((box.scrollHeight-box.clientHeight)*.78);
                            return 'scrolled';
                          }
                          const before=box.scrollTop;
                          box.scrollTop=Math.min(
                            box.scrollHeight,
                            box.scrollTop+Math.max(240,box.clientHeight*.9)
                          );
                          return box.scrollTop===before ? 'end' : 'scrolled';
                        }
                        """
                    )
                except Exception:
                    walk = False
                clicked = walk is True
                if walk == "nobox":
                    break
                if walk == "end":
                    if wrapped:
                        break
                    wrapped = True
                    try:
                        scope.evaluate(
                            "() => { for (const el of document.querySelectorAll('[data-eaa-dial-walk]')) el.scrollTop = 0; }"
                        )
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_ensure_phone_country_selector.wrap")
                if clicked:
                    self.page.wait_for_timeout(90)
                    if self._any_verified_home_phone_country():
                        self._phone_country_ready = True
                        return True
                    # Click happened, but the widget did not actually select
                    # Türkiye/+90. Continue with the next deterministic route;
                    # clicking the same row again can toggle it back off.
                    self._phone_country_ready = False
                    break
                self.page.wait_for_timeout(60)

            try:
                self._safe_escape()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_ensure_phone_country_selector")

        # Oracle/Redwood fallback: discover a visible Country-code control even
        # when the subscriber number is a plain text input rather than TEL.
        try:
            if self._try_global_phone_country_selector():
                return True
        except Exception as exc:
            print(f"      ! global phone-country fallback skipped: {type(exc).__name__}: {exc}")
        return False

    @staticmethod
    def _phone_prefix_selector_present_near_target(target: Locator) -> bool:
        """Detect a distinct dial-country control without trusting its value.

        Presence and correctness are separate facts.  A widget showing the UK
        flag still has a split prefix selector, so its subscriber input must not
        receive ``90537...``.  Correctness continues to be verified independently
        by :meth:`_phone_country_verified_near_target`.
        """
        try:
            return bool(target.evaluate(deep_script(
                r"""
                node => {
                  if(!node) return false;
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const selectors=[
                    'select','button','[role="button"]','[role="combobox"]',
                    '[aria-haspopup="listbox"]','[class*="selected-flag" i]',
                    '[class*="flag-container" i]','[class*="selected-country" i]',
                    '[class*="country-selector" i]','[class*="dial-code" i]',
                    '[data-country-code]','[data-dial-code]'
                  ].join(',');
                  // THE PHONE'S OWN ROW, NOT ITS SECTION. Climbing six parents
                  // reached Diehl's address block, read its residence "Land"
                  // (Türkei) as a +90 prefix, and wrote 5301234566 without a
                  // country code to a German employer. A wrapper that holds
                  // another typed-in control belongs to more than this number.
                  const foreignEntry=el=>[...(window.__EAA.deepQueryWithin(el,
                    'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=search]):not([type=button]):not([type=submit]),textarea'
                  )||[])].some(other=>other!==node
                    // Base UI's 1px aria-hidden twin of its own select (TÜV
                    // Rheinland) is the picker's value, not another entry.
                    && !(other.getAttribute('aria-hidden')==='true' && other.tabIndex<0)
                    && !other.closest('[role="listbox"],[class*="dropdown" i],[class*="country" i],[class*="dial" i],[class*="flag" i]')
                    // Rippling's dial picker is a search combobox labelled
                    // "Search" showing "+90 TR": a picker whose own value is
                    // a dial code is this number's prefix, not another entry.
                    && !(/^(combobox|searchbox)$/i.test(other.getAttribute('role')||'')
                         && /^\s*\+\s?\d{1,4}\b/.test(String(other.value||other.getAttribute('value')||'')))
                    // A part of the same number (area code, extension) is not foreign.
                    && !/phone|tel|mobil|handy|extension|\bext\b|vorwahl|durchwahl|area|prefix|dial|country|nummer|number/i.test(
                      [other.name,other.id,other.getAttribute('autocomplete'),other.getAttribute('aria-label'),other.getAttribute('placeholder')].filter(Boolean).join(' ')));
                  const up=n=>{const r=n.getRootNode?.();return n.parentElement||(r&&r.nodeType===11?r.host:null);};
                  // Composed climb: a cosmos-input's <input> sits in a shadow
                  // root and its dial cosmos-select is the host's sibling.
                  let current=up(node);
                  for(let depth=0;current&&depth<7;depth++,current=up(current)){
                    if(foreignEntry(current)) break;
                    const peers=[...window.__EAA.deepQueryWithin(current,selectors)||[]]
                      .filter(el=>el!==node && (visible(el)||el.tagName==='SELECT'));
                    for(const el of peers){
                      if(el.tagName==='SELECT'){
                        const opts=[...(el.options||[])];
                        const dialCount=opts.filter(o=>/\+\s*\d{1,4}\b/.test(clean(o.text))).length;
                        if(dialCount>=8) return true;
                      }
                      const evidence=clean([
                        el.className,el.innerText,el.getAttribute?.('aria-label'),
                        el.getAttribute?.('title'),el.getAttribute?.('data-country-code'),
                        el.getAttribute?.('data-dial-code')
                      ].filter(Boolean).join(' '));
                      if(/selected[-_ ]?flag|flag[-_ ]?container|selected[-_ ]?country|country[-_ ]?selector|dial[-_ ]?code|\biti\b/i.test(evidence)) return true;
                      if(/\+\s*\d{1,4}\b/.test(evidence)) return true;
                      // A PICKER NAMED ONLY "CODE". Skeeled (Vuetify) draws the
                      // "+" as an icon and labels the box "Code*": nothing
                      // above matched, the number went in as "+905301234566"
                      // beside its own +90 box. The control's own name says it.
                      if(el.matches('[role="combobox"],[aria-haspopup]')){
                        const inner=el.matches('input')?el:el.querySelector('input');
                        const ids=[el.getAttribute('aria-labelledby'),inner?.getAttribute('aria-labelledby')].filter(Boolean).join(' ').split(/\s+/).filter(Boolean);
                        const name=clean([
                          el.getAttribute('aria-label'),inner?.getAttribute('aria-label'),
                          ...ids.map(id=>document.getElementById(id)?.innerText),
                          inner?.id?document.querySelector('label[for="'+inner.id+'"]')?.innerText:''
                        ].filter(Boolean)[0]);
                        if(/^\+?\s*(country[\s-]*|dial(l?ing)?[\s-]*)?(code|prefix|vorwahl|landesvorwahl|indicatif|prefijo|prefisso|kod|[üu]lke kodu|landcode|landnummer|kengetal|kierunkowy)\s*\*?$/i.test(name)) return true;
                      }
                    }
                  }
                  return false;
                }
                """
            )))
        except Exception:
            return False

    def _phone_has_separate_prefix_selector(self, target: Locator) -> bool:
        """Return structural split state; cache only a verified Türkiye state."""
        verified = self._phone_country_verified_near_target(target)
        if verified:
            self._phone_country_ready = True
            return True
        if self._phone_country_ready:
            # React rerender or an earlier false-positive invalidated the cache.
            self._phone_country_ready = False
        return self._phone_prefix_selector_present_near_target(target)

    @staticmethod
    def _format_phone_for_widget(
        answer: str,
        *,
        split_prefix: bool,
        leading_zero: bool = False,
    ) -> str:
        digits = re.sub(r"\D", "", str(answer or ""))
        if not digits:
            return str(answer or "")

        # The national subscriber digits, without dial code or trunk zero.
        subscriber = applicant.strip_dial(digits)[-applicant.national_length():]

        if split_prefix:
            return ("0" + subscriber) if leading_zero else subscriber
        return applicant.phone_country().dial_code + subscriber

    def _phone_candidates_for_target(
        self,
        target: Locator,
        answer: str,
    ) -> list[str]:
        """Return deterministic phone formats in the site's most likely order."""
        # REACT-PHONE-NUMBER-INPUT READS THE COUNTRY FROM THE "+". Clearing its
        # box resets the country select to the default (US); the subscriber
        # digits then became "+1 905301234566" (dLocal / nodi.global,
        # 2026-11-17). "+90..." typed in full sets Türkiye itself.
        try:
            rpni = bool(target.evaluate("n => n.classList.contains('PhoneInputInput')"))
        except Exception:  # noqa: BLE001
            rpni = False
        if rpni:
            # The writer appends these digits after the widget's own "+90".
            return [self._format_phone_for_widget(answer, split_prefix=True)]
        split = self._phone_has_separate_prefix_selector(target)
        # AN <input type="number"> SHOWS "+90..." AND REPORTS AN EMPTY VALUE.
        # Piper Companies gave up on a phone box that looked filled (2026-12-25).
        try:
            number_box = bool(target.evaluate("n => n.type === 'number'"))
        except Exception:  # noqa: BLE001
            number_box = False
        if number_box:
            national = self._format_phone_for_widget(answer, split_prefix=True)
            full = re.sub(r"\D", "", self._format_phone_for_widget(answer, split_prefix=False))
            return [national, full] if split else [full, national]
        try:
            state = target.evaluate(
                r"""
                node => ({
                  placeholder: node.placeholder || '',
                  pattern: node.getAttribute('pattern') || '',
                  maxLength: Number(node.maxLength || 0),
                  minLength: Number(node.minLength || 0),
                  value: node.value || '',
                  autocomplete: (node.getAttribute('autocomplete') || '').toLowerCase(),
                  // "Telefonnummer (bitte nur Ziffern eintragen)": the label says
                  // what the box accepts (Computacenter refused "+90...").
                  // "Telefonnummer ohne "0" / "+" zu Beginn (z.B. 170123456789)"
                  // (Schwarz Digits): country code and number, digits, no lead.
                  noLead: (() => {
                    const named = [node.getAttribute('aria-label'), node.placeholder,
                      ...[...(node.labels || [])].map(l => l.innerText)].join(' ');
                    let near = '';
                    for (let n = node.parentElement, d = 0; n && d < 2; d += 1, n = n.parentElement) near += ' ' + (n.innerText || '').slice(0, 300);
                    return /ohne\s*["„“']?0["“”']?\s*(?:\/|oder|und)\s*["„“']?\+|without\s+(?:a\s+)?(?:leading\s+)?(?:0|zero)\s*(?:or|\/)\s*\+|no leading (?:0|zero) or \+/i.test(named + ' ' + near);
                  })(),
                  digitsOnly: (() => {
                    const named = [node.getAttribute('aria-label'), node.placeholder,
                      ...[...(node.labels || [])].map(l => l.innerText)].join(' ');
                    let near = '';
                    for (let n = node.parentElement, d = 0; n && d < 2; d += 1, n = n.parentElement) near += ' ' + (n.innerText || '').slice(0, 300);
                    // Siemens Energy (Avature): "Please don't use any special
                    // characters and include a maximum of 15 digits" refused
                    // "+905301234566" at registration (2026-11-21).
                    return /nur ziffern|only digits|digits only|numbers only|only numbers|numeric only|solo n[uú]meros|s[oó]lo d[ií]gitos|uniquement des chiffres|chiffres uniquement|alleen cijfers|tylko cyfry|sadece rakam|solo cifre|(?:do ?n[o']?t|do not|don’t) use (?:any )?special characters|no special characters|keine sonderzeichen/i.test(named + ' ' + near);
                  })(),
                  // Serco (Phenom): "Please enter you country code and phone
                  // number following this example format +country code000000000".
                  plusLabel: (() => {
                    const named = [node.getAttribute('aria-label'), node.placeholder,
                      ...[...(node.labels || [])].map(l => l.innerText)].join(' ');
                    return /\+\s*country\s*code|\+\s*countrycode|include (?:the |your )?country code|with (?:the |your )?country code|including (?:the )?country code|international format|\+\s*\(?\d{1,3}\)?\s*\d{6,}/i.test(named);
                  })(),
                  hint: (() => {
                    let n = node.parentElement;
                    for (let d = 0; n && d < 3; d += 1, n = n.parentElement) {
                      const t = (n.innerText || '').slice(0, 600);
                      if (/(?:[9X#]{3}|555)\)?[ .-](?:[9X#]{3}|555)[ .-](?:[9X#]{4}|5555)/i.test(t)) return t;
                    }
                    return '';
                  })()
                })
                """
            ) or {}
        except Exception:
            state = {}

        placeholder_digits = re.sub(
            r"\D", "", str(state.get("placeholder") or "")
        )
        pattern = str(state.get("pattern") or "")
        max_length = int(state.get("maxLength") or 0)

        # Local examples like 0501 234 56 78 are a strong signal that
        # the widget expects the domestic trunk 0 after a separate +90 selector.
        zero_hint = (
            split
            and (
                (placeholder_digits.startswith("0") and len(placeholder_digits) >= 10)
                or max_length == 11
                or bool(re.search(r"\\?0.{0,6}\\d", pattern))
            )
        )

        local = self._format_phone_for_widget(
            answer, split_prefix=True, leading_zero=False
        )
        local_zero = self._format_phone_for_widget(
            answer, split_prefix=True, leading_zero=True
        )
        international = self._format_phone_for_widget(
            answer, split_prefix=False
        )
        international_digits = re.sub(r"\D", "", international)

        # THE BOX'S OWN EXAMPLE OUTRANKS THE INFERENCE. AFAS InSite
        # (werkenbijneelevat.nl) shows "+31612345678" in a single tel input,
        # so the country code belongs IN this box -- and the prefix-selector
        # test still said split, which wrote a bare "5301234566" to a Dutch
        # employer. A placeholder or pattern that starts with "+" is the page
        # telling us which of the two formats it takes.
        # A BOX THAT ALREADY HOLDS "+CC" IS AN INTERNATIONAL INPUT. Recruitee
        # (react-phone-number-input, hallo.eu) keeps the dial code inside the
        # text: a bare "5301234566" was read as "+53 7..." and the country
        # flipped to Cuba, which wiped the number, which re-picked Turkije --
        # three rounds per form.
        wants_international = (
            str(state.get("placeholder") or "").strip().startswith("+")
            or pattern.lstrip("^").startswith(r"\+")
            or pattern.lstrip("^").startswith("+")
            # The box's own CURRENT value counts only while no separate dial
            # control shows +90: Workday kept our earlier "+905301234566"
            # beside "Country Phone Code: Türkiye (+90)" and that stale value
            # chose the international format again, which it rejects.
            or (
                str(state.get("value") or "").strip().startswith("+")
                and not (split and self._phone_country_verified_near_target(target))
            )
            # A box holding ONLY the dial code is where the code lives: the
            # picker wrote "+90" into it (Recruitee). Workday's stale value
            # above was a whole number, not a bare code.
            or bool(re.fullmatch(r"\+\s*\d{1,4}", str(state.get("value") or "").strip()))
        )
        # THE BOX SAYS NATIONAL. OpenText (Phenom) marks Primary Phone
        # autocomplete="tel-national" and refused "+905301234566" with
        # "Please enter in a valid format" until the job was dropped.
        national_box = str(state.get("autocomplete") or "") == "tel-national"
        # THE COUNTRY CODE IS ASKED BY ITS OWN NAMED LIST: the box takes the
        # national number, whatever a CV parser left in it (Schwarz typed the
        # parser's "+905301234566" and the site refused it, 2026-12-21).
        named_list = not str(state.get("placeholder") or "").strip().startswith("+") \
            and self._named_dial_list_shows_home(target)
        if named_list:
            ordered = [re.sub(r"\D", "", local), re.sub(r"\D", "", local_zero)]
        elif state.get("plusLabel") and not state.get("noLead"):
            ordered = [international, international_digits, local_zero]
        elif state.get("noLead"):
            ordered = [international_digits, re.sub(r"\D", "", local)]
        elif state.get("digitsOnly"):
            # Digits only: with a dial control beside it the national number,
            # alone the international one in digits ("0090...", then "90...").
            ordered = (
                [re.sub(r"\D", "", local), re.sub(r"\D", "", local_zero)]
                if split else ["00" + international_digits, international_digits]
            )
        elif national_box and not (
            str(state.get("placeholder") or "").strip().startswith("+")
            or pattern.lstrip("^").startswith(("+", r"\+"))
        ):
            ordered = [local, local_zero, international_digits]
        elif wants_international:
            ordered = [international, international_digits, local_zero]
        elif split:
            ordered = (
                [local_zero, local, international_digits]
                if zero_hint
                else [local, local_zero, international_digits]
            )
            # A PICKER THAT DOES NOT SHOW TURKEY TAKES "+90" IN THE BOX.
            # Manatal's flag-only button cannot be read or typed into; the bare
            # number sat under the US flag. Typing +90 switches the flag
            # itself (react-phone-number-input, intl-tel-input do the same).
            # FIRST, not second: GoHire's ngx-intl-tel-input opens on the
            # Greek flag; the bare number stayed under it, failed the check
            # three times and was abandoned there.
            if not self._phone_country_verified_near_target(target):
                ordered.insert(0, international)
        else:
            ordered = [international, international_digits, local_zero]

        # THE PAGE'S WRITTEN MASK WINS. Taleo (Scripps) says "Please input
        # with area code using the following format: 999-999-9999" and
        # refuses anything else ("The value does not match the pattern").
        # ...and PeopleAdmin writes it as "Ex: 555-555-5555".
        shown = (str(state.get("hint") or "") + " " + str(state.get("placeholder") or "")).replace("5555", "9999").replace("555", "999")
        mask = re.search(r"\(?[9X#]{3}\)?[ .-]?[9X#]{3}[ .-][9X#]{4}", shown, re.I)
        # "+1 XXX-XXX-XXXX" is the flag's example, not a local mask: Appcast took
        # the bare number under Canada and refused it (2026-12-25); "+90..." turns
        # the flag by itself.
        if mask and re.search(r"\+\s*\d{1,3}[ .-]*$", shown[:mask.start()]):
            mask = None
        if mask:
            slots = len(re.findall(r"[9X#]", mask.group(0), re.I))
            digits = re.sub(r"\D", "", local)
            if len(digits) == slots:
                it = iter(digits)
                masked = "".join(next(it) if re.match(r"[9X#]", ch, re.I) else ch for ch in mask.group(0))
                ordered.insert(0, masked)

        result: list[str] = []
        for value in ordered:
            if value and value not in result:
                result.append(value)
        # A NUMBER THE BOX WOULD CUT IS NOT A CANDIDATE. W3Global's box holds
        # 10 characters: "05301234566" was left as "0530123456" (2026-12-20).
        if max_length > 0:
            fitting = [value for value in result if len(value) <= max_length]
            digits = re.sub(r"\D", "", local)
            if not fitting and digits and len(digits) <= max_length:
                fitting = [digits]
            result = fitting or result
        return result
