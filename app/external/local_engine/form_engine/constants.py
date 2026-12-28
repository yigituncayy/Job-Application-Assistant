"""Class-level vocabularies, regexes and injected scripts.

Every mixin inherits this, so a constant is written once and read from
wherever it is needed -- including from a @classmethod called on a single
mixin rather than on the composed engine.
"""

from __future__ import annotations

import re
from .common import (
    _MONTH_NAMES,
)


class FormEngineConstants:
    """The vocabularies and injected scripts the mixins share."""

    #: (label, wanted answer) -> the row actually chosen in its place ("Anadolu
    #: University" is not listed -> "Other"). Every check that compares the
    #: live value with the wanted answer accepts that row (Greenhouse School:
    #: the guard and coverage kept re-asking after "Other" was picked).
    _SUBSTITUTED_ROWS: dict = {}

    #: A box whose label names ANOTHER owner (the employer, a school, a
    #: referee) is that owner's, never the applicant's contact field.
    #: Paylocity's work-history "Company Phone Number" / "Company Website" got
    #: the applicant's own phone and GitHub. Prefix match: ids like
    #: ``workHistory.companyPhone`` normalise to "companyphone".
    _OTHER_OWNER_RX = re.compile(
        r"\b(company|employer|organi[sz]ation|firm|school|university|institution|college|"
        r"reference|referee|supervisor|manager|emergency|recruiter|arbeitgeber|firma|"
        r"unternehmen|werkgever|bedrijf|empresa|entreprise|sirket|isveren|"
        # The person who referred you (RENOMIA, Czech: "pracovni e-mail osoby,
        # ktera Vas doporucila" got the applicant's own e-mail).
        # "connections within Lepaya ... their full name", "made aware by a
        # Boehringer employee ... first and last name", Telekom "ajanlo email".
        r"referr|referred|recommend|doporu|empfohlen|consigliat|recomend|aanbevolen|polecon|tavsiye|"
        # "...applying as a teaching couple, the full name of your spouse"
        # got the applicant's own name (H-FARM, 2026-12-12).
        r"relatives?\b|family members?\b|spouse|partner|husband|wife|next of kin|parent|guardian|"
        r"employee|colleague|coworker|connections?|their|ajanl|"
        # "Do you have a personal EMAIL NEWSLETTER or blog?" is no contact box (AWeber).
        r"e ?mail newsletter|newsletter or blog)"
    )

    #: A number that is not a phone. ``type=tel`` only asks for the numeric
    #: keypad: Hibob's "Desired salary" is ``<input type=tel
    #: name=desiredSalary>``, was named Phone Number and got the applicant's
    #: number ("905,377,098,736"). Substring match: ids glue words together.
    _NUMERIC_NOT_PHONE_RX = re.compile(
        r"(salar|wage|compensat|income|amount|price|budget|expected pay|"
        r"gehalt|lohn|verguetung|salaire|remuneration|stipendio|retribu|maas|ucret|"
        r"years? of|how many|number of|quantity|percent|zip|postal|postcode|plz|"
        r"notice period|hourly rate|day rate)"
    )

    #: Captions a control writes on its own answer buttons. They travel in the
    #: same context text as the question and must never become the label.
    _ANSWER_CAPTION_WORDS = {
        "yes", "no", "evet", "hayir", "ja", "nee", "nein", "oui", "non",
        "si", "sim", "nao", "tak", "ano", "ne", "kylla", "ei", "true",
        "false", "select", "select one", "choose", "choose one", "sec",
        "seciniz", "auswahlen", "select an option", "n a", "na",
    }

    #: Month names in the languages these forms use, normalised.
    _MONTH_NAMES = {
        "january", "february", "march", "april", "may", "june", "july",
        "august", "september", "october", "november", "december",
        "januar", "februar", "marz", "april", "mai", "juni", "juli",
        "august", "september", "oktober", "november", "dezember",
        "ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz",
        "agustos", "eylul", "ekim", "kasim", "aralik",
        "janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet",
        "aout", "septembre", "octobre", "novembre", "decembre",
        "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
        "agosto", "septiembre", "octubre", "noviembre", "diciembre",
        "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
        "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre",
        # Abbreviated forms. The captured failure that motivated this whole
        # check reported `seçenekler=['Jan...`, so the full-name set alone did
        # not match the very case it was written for. Most pickers render the
        # short form; a few append a period.
        "jan", "feb", "mar", "apr", "may", "jun",
        "jul", "aug", "sep", "sept", "oct", "nov", "dec",
        "oca", "sub", "nis", "haz", "tem", "agu", "eyl", "eki", "kas", "ara",
        "mrz", "mai", "okt", "dez",
        "janv", "fevr", "avr", "juin", "juil", "aou", "dec",
    }

    #: The parts of a composite phone widget, and the words each answers to.
    #: Only the subscriber number is "phone:number"; every other part is its
    #: own question with its own answer.
    _PHONE_PART_WORDS: dict[str, tuple[str, ...]] = {
        "country": (
            "country phone code", "country code", "phone code", "dial code",
            "calling code", "area code", "phone prefix", "prefix",
            "telefonvorwahl", "landervorwahl", "laendervorwahl", "vorwahl",
            "ulke kodu", "alan kodu", "indicatif", "prefijo", "prefisso",
        ),
        "device_type": (
            "phone device type", "device type", "phone type", "type of phone",
            "telefontyp", "telefon turu", "telefon tipi", "tipo de telefono",
        ),
        "extension": (
            "phone extension", "extension", "durchwahl", "dahili", "poste",
            "extensao", "interno",
        ),
    }

    #: Controls a value can be forced back into without opening a widget.
    _TEXT_LIKE_KINDS = {"text", "email", "tel", "url", "number", "textarea", "date"}

    #: How a form spells "I would rather not say". A control sitting on one of
    #: these was not necessarily answered -- JazzHR ships its EEO selects with
    #: "Decline to answer" preselected.
    _DECLINE_VALUE_MARKERS = (
        "decline to", "prefer not", "rather not", "do not wish", "don t wish",
        "do not want to answer", "don t want to answer", "not disclosed",
        "choose not to", "keine angabe",
    )

    _PLACEHOLDER_RX = re.compile(
        r"^[\s\-–—_:*]*("
        r"select( one| an option)?|choose( one| an option)?|please select|"
        # Taleo starts every select on "Not Specified"; read as an answer, five
        # mandatory diversity questions were never asked (Scripps).
        r"pick( one)?|no selection|none selected|not specified|--+|"
        # JazzHR's questionnaire selects sit on "-- No answer --" and its
        # citizenship select on "No answer". Both counted as real answers, so
        # four required questions were never asked and the coverage gate
        # declared the form clean.
        r"no answer|no response|not answered|no selection made|nothing selected|"
        r"enter [a-z ]{0,24}(here)?|type [a-z ]{0,24}(here)?|"
        r"your [a-z ]{0,24}(here)?|"
        # A CV parser's template, not a place: Oracle's education card came
        # back with City = "City,Province".
        r"(city|town|province|state|region|country)(\s*[,/]\s*(city|town|province|state|region|country))+|"
        r"bitte (w[aä]hlen|ausw[aä]hlen)|ausw[aä]hlen|"
        r"s[eé]lectionner|choisir|seleccionar|selecciona|"
        r"seleziona|selecteer|kies|wybierz|v[aä]lj|v[aæ]lg|"
        r"se[cç]iniz|se[cç]im yap[iı]n[iı]z|l[uü]tfen se[cç]"
        r")[\s\-–—_:*.]*$",
        re.I,
    )

    #: Words that identify a cover-letter surface in any of the supported
    #: application languages. Shared by the field test and the rescue guard.
    #: THE ONE LIST. There were three copies of this -- here, inside
    #: `_is_cover_letter_field`, and in the plan firewall -- and they had
    #: already drifted: a live Spanish form headed its box "Carta de
    #: motivacion", only one copy knew the wording, and a SALUTATION plan wrote
    #: "Mr" into the applicant's motivation letter.
    COVER_LETTER_MARKERS: tuple[str, ...] = (
        "cover letter", "motivation letter", "motivation statement",
        "why are you interested", "why you are interested",
        "why do you want to join", "why would you like to join",
        "interest in joining", "why are you applying", "why this role",
        "what interests you about", "tell us why",
        # SmartRecruiters heads the box "Message to the Hiring Team" and
        # prompts "Let the company know about your interest working there".
        # None of that said "cover letter", so the field went to the ordinary
        # answer engine and an employer received one flat sentence where a
        # letter belonged.
        "message to the hiring team", "message to the hiring manager",
        # Legora "Optional Note to Hiring Team", Moon Active "Personal Note": the
        # box waited for a model with no quota and blocked Next (2026-11-03).
        "note to hiring team", "personal note", "optional note",
        "note to the hiring team", "note to the hiring manager",
        "let the company know about your interest",
        "anschreiben", "motivationsschreiben", "bewerbungsschreiben", "sollicitatiebrief", "covering letter", "lettre de motivation",
        "lettera di presentazione", "carta de presentacion",
        "carta de motivacion", "carta de apresentacao", "carta motivacional",
        "lettera motivazionale", "motivasyon mektubu", "on yazi",
        "niyet mektubu", "motivatiebrief", "list motywacyjny",
        "motiveret ansogning", "personligt brev", "motivationsbrev",
        "hakemuskirje", "sprievodny list", "motivacny list", "pruvodni dopis", "motivacni dopis", "kiserolevel", "motivacios level", "scrisoare de intentie",
        # A box headed with the one word (Aurilo "Saatekirje", AFAS
        # "Motivatie") was not a letter slot: optional, it went to a model
        # that had no quota and blocked Submit.
        "saatekirje", "motivatie", "motivering", "motivazione", "motivacion",
        "motivacao", "motywacja", "motivace", "motivacio",
    )

    #: The QUESTION-shaped subset of the markers above. "Tell us why you are
    #: the best fit" is a question with its own answer, not a letter slot:
    #: SmartRecruiters' box got the whole cover letter pasted in (cut at its
    #: 1440-character limit) under the very next box's attached letter. Such a
    #: box goes to the model with prose_box_brief; the letter firewall still
    #: guards it against Yes/No and salutation plans.
    COVER_LETTER_QUESTION_MARKERS: tuple[str, ...] = (
        "why are you interested", "why you are interested",
        "why do you want to join", "why would you like to join",
        "interest in joining", "why are you applying", "why this role",
        "what interests you about", "tell us why",
    )

    #: A phone DEVICE-TYPE picker, which Workday labels "Phone Number" just
    #: like the number box beside it. The engine tried to select 5301234566
    #: among ["Select One", "Mobile", "Telephone", "VoIP"] and stopped the run
    #: for manual intervention on a field whose answer is one word.
    _PHONE_TYPE_WORDS = frozenset({
        "mobile", "cell", "cell phone", "cellular", "home", "home phone",
        "work", "work phone", "business", "telephone", "landline", "land line",
        "voip", "fax", "pager", "mobil", "festnetz", "privat", "geschaftlich",
        "cep", "ev",
    })

    #: Facts that are a piece of TEXT. A tick box asking "I have a preferred
    #: name" is a claim about the applicant, not a place to put one: the
    #: engine wrote "Zoe" into it on a live Workday form, which ticked the
    #: box and opened a preferred-name section nobody had asked for.
    _TEXT_ONLY_PROFILE_FACTS = frozenset({
        "first_name", "last_name", "full_name", "full_name_last_first", "middle_name", "preferred_name",
        "email", "phone", "linkedin_url", "website", "social_profile",
        "street_address", "postal_code", "house_number",
        "date_of_birth", "professional_title",
    })

    #: What a language row calls its own skill columns. Workday splits one
    #: language into Comprehension / Overall / Reading / Speaking / Writing and
    #: names NONE of them "proficiency" -- so the deterministic resolver never
    #: recognised them, every column went to the model, and the model answered
    #: "5 - Fluent" for a language the record grades A1.
    _LANGUAGE_SKILL_LABELS: frozenset[str] = frozenset({
        "comprehension", "overall", "reading", "speaking", "writing",
        "listening", "understanding", "spoken", "written",
        "leseverstehen", "sprechen", "schreiben", "horverstehen",
        "okuma", "yazma", "konusma", "anlama",
    })

    #: Names only a LANGUAGE list carries. A nationality list shares
    #: "German" and "French" with it but says "Arab", "Indian", "Kenyan".
    _LANGUAGE_ONLY_NAMES: frozenset[str] = frozenset({
        "arabic", "hindi", "swahili", "urdu", "bengali", "tagalog",
        "esperanto", "latin", "mandarin", "afrikaans",
    })

    #: Which half of a split date a control is, from its own label.
    _DATE_SECTION_WORDS: dict[str, tuple[str, ...]] = {
        "month": ("month", "mm", "monat", "mois", "mese", "mes", "maand", "ay"),
        "year": ("year", "yyyy", "jahr", "annee", "année", "anno", "ano", "jaar", "yil", "yıl"),
        "day": ("day", "dd", "tag", "jour", "giorno", "dia", "dag", "gun", "gün"),
    }

    #: What a repeatable section's heading says, and what proves a button
    #: belongs to a DIFFERENT one. Workday renders Work Experience, Education,
    #: Languages and Skills as four empty sections whose only control is a bare
    #: "Add" -- so a matcher that looks for the words "Add education", or that
    #: needs an existing control to anchor on, finds nothing at all and the
    #: applicant's degree and languages are never entered.
    _REPEATABLE_SECTION_WORDS: dict[str, tuple[str, str]] = {
        "work_history": (
            # A bare "Experience" heading is safe HERE in a way it is not in
            # the intent classifier: this pattern only ever selects an Add-ish
            # button that sits under the heading, and a "Years of experience"
            # question has no Add button. Without it, SmartRecruiters -- whose
            # heading is exactly that one word -- got no work-history row
            # opened at all, so two of the three CV entries were never offered
            # a card to go in.
            r"\bexperience\b|work experience|employment history|work history"
            r"|professional experience|add(?: another)? position"
            r"|career history|berufserfahrung|werkervaring|experiencia laboral"
            r"|experiencia profesional|experiencia profissional|\bexperiencia\b|experience professionnelle|esperienza lavorativa"
            r"|deneyim|is deneyimi|iş deneyimi",
            r"education|training|school|degree|university|language|skill|certification|referen|formacao|formacion",
        ),
        "education": (
            r"education|training|school|university|degree|academic|ausbildung|bildung"
            r"|opleiding|formacion|formacao|educacao|scolarite|istruzione|formazione",
            # "Prior Experience 1..3" beside a stepper that says "Applicant
            # Education" got an empty 4th job row (Turner UI5, 2026-12-27).
            r"(?:work|prior|previous|professional|job|relevant) experience|employment|work history|language|skill|certification|referen",
        ),
        "languages": (
            r"language|proficiency|sprachen|sprachkenntnisse|talen|idiomas|langues"
            r"|lingue|diller",
            r"work experience|employment|education|school|degree|(?<!language )skill|certificat|licen[cs]e",
        ),
    }

    #: One JS pass: every visible Add-ish button, walked up to its own section
    #: heading. The work-history expander proved the approach on a live
    #: Workday form; education and languages had their own weaker matchers and
    #: found nothing.
    _SECTION_ADD_JS = r"""
        ({section, wanted, forbidden}) => {
          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
          const norm=v=>clean(v).normalize('NFKD').replace(/[̀-ͯ]/g,'').toLowerCase();
          const visible=el=>{
            if(!el) return false;
            const r=el.getBoundingClientRect(), s=getComputedStyle(el);
            return r.width>2 && r.height>2 && s.display!=='none'
              && s.visibility!=='hidden' && !el.disabled
              && el.getAttribute('aria-disabled')!=='true';
          };
          const wantedRx=new RegExp(wanted,'i');
          const forbiddenRx=new RegExp(forbidden,'i');
          const addRx=/^(?:\+\s*)?(?:add|add another|add more|hinzufugen|hinzufügen|toevoegen|ajouter|aggiungi|anadir|anadir otro|agregar|adicionar|dodaj|ekle|lagg till|lägg till|legg til|tilfoj|tilføj|lisaa|lisää)(?:\s+.{0,40})?$/i;
          const app=document.querySelector('[data-eaa-application-root="1"]')||document;
          app.querySelectorAll(`[data-eaa-repeat-add="${section}"]`)
            .forEach(el=>el.removeAttribute('data-eaa-repeat-add'));
          const buttons=[...app.querySelectorAll(
            // SAP UI5 web components (SuccessFactors 2026 portal, Hydro): the
            // host carries ui5-button / accessible-role, its <button> is shadow.
            'button,[role="button"],input[type="button"],a,[ui5-button],[accessible-role="Button" i]'
          )].filter(visible);
          for(const button of buttons){
            const own=clean(
              button.innerText||button.value||button.getAttribute('aria-label')
              ||button.getAttribute('title')||''
            ).replace(/[\uE000-\uF8FF]/g,'').trim();  // icon-font glyph (SuccessFactors " Add")
            // An icon-only "+" (CVWarehouse: title-less <i>, data-button="add-…")
            // is the same Add.
            const plus=/^[+＋]$/.test(own)
              || /(^|[-_ ])add([-_ ]|$)/i.test(button.getAttribute('data-button')||button.getAttribute('data-action')||'');
            if(!addRx.test(own) && !plus) continue;
            // A button that names its own section decides immediately.
            const ownNorm=norm(own+' '+(button.getAttribute('accessible-name')||''));
            if(wantedRx.test(ownNorm) && !forbiddenRx.test(ownNorm)){
              button.setAttribute('data-eaa-repeat-add',section);
              return true;
            }
            // "ADD LICENSE" NAMES ANOTHER SECTION. Oracle's one-page form (Citco)
            // had it pressed for Languages, the section below; its empty
            // required editor then stopped the job (2026-12-22).
            if(forbiddenRx.test(ownNorm) || /\b(?:licen[cs]es?|certificates?|certifications?)\b/.test(ownNorm)) continue;
            let node=button.parentElement;
            for(let depth=0;node&&depth<8;depth++,node=node.parentElement){
              // THE HEADING CAN BE THE BOX'S PREVIOUS SIBLING. Bizneo draws
              // <div class="h1">Work experience</div><div class="mb-6">
              // <template/>...<button>Add</button></div>: nothing inside the
              // box names it, and the climb reached the whole form.
              const prev=node.previousElementSibling;
              if(prev && !prev.querySelector?.('input,select,textarea,button')){
                const prevText=norm(clean(prev.innerText||prev.textContent||'').slice(0,80));
                if(prevText && prevText.length<=80){
                  if(wantedRx.test(prevText) && !forbiddenRx.test(prevText)){
                    button.setAttribute('data-eaa-repeat-add',section);
                    return true;
                  }
                  if(forbiddenRx.test(prevText)) break;
                }
              }
              const headings=clean([...(node.querySelectorAll?.(
                'h1,h2,h3,h4,h5,h6,legend,[ui5-title],[class*="heading" i],[class*="section-title" i],[class*="title" i]'
              )||[])].slice(0,6).map(el=>el.innerText||el.textContent||'').join(' '));
              const probe=norm(headings||clean(node.innerText||node.textContent||'').slice(0,600));
              if(!probe) { if(node.matches?.('form,[data-eaa-application-root]')) break; continue; }
              if(wantedRx.test(probe)){
                // The nearest heading wins: an ancestor wide enough to contain
                // another section's heading is not this button's owner.
                if(forbiddenRx.test(probe)) break;
                button.setAttribute('data-eaa-repeat-add',section);
                return true;
              }
              if(forbiddenRx.test(probe)) break;
              if(node.matches?.('form,[data-eaa-application-root]')) break;
            }
          }
          return false;
        }
    """

    #: JS to install a mutation counter once per document. The attribute filter
    #: deliberately omits our own data-eaa-* tags, so extraction cannot
    #: invalidate its own cache.
    _DOM_SIGNATURE_JS = r"""
        () => {
          if (window.__eaaMutations === undefined) {
            window.__eaaMutations = 0;
            try {
              new MutationObserver(records => {
                window.__eaaMutations += records.length;
              }).observe(document.documentElement, {
                childList: true, subtree: true, characterData: true,
                attributes: true,
                attributeFilter: ['value', 'disabled', 'aria-invalid', 'hidden',
                                  'style', 'class', 'required', 'aria-expanded',
                                  'selected', 'checked', 'aria-checked'],
              });
            } catch (e) { window.__eaaMutations = -1; }
          }
          // Values must be part of the signature. React writes a control's
          // value as a PROPERTY, which fires no attribute mutation, so a
          // counter alone would happily serve a cached "this field is empty"
          // after the engine had just filled it. A digest of the live values
          // is the only honest way to notice.
          let digest = 0;
          const controls = document.querySelectorAll('input,select,textarea');
          for (let i = 0; i < controls.length; i++) {
            const el = controls[i];
            const state = (el.value || '') + '|' + (el.checked ? 1 : 0)
              + '|' + (el.selectedIndex === undefined ? '' : el.selectedIndex)
              + '|' + (el.getAttribute('aria-invalid') || '');
            for (let k = 0; k < state.length; k++) {
              digest = (digest * 31 + state.charCodeAt(k)) | 0;
            }
            digest = (digest * 131 + i) | 0;
          }
          return [String(location.href), window.__eaaMutations,
                  controls.length
                    + document.querySelectorAll('button').length,
                  digest];
        }
    """

    #: WHAT A CONSENT LOOKS LIKE ONCE IT HAS BEEN GIVEN.
    #:
    #: SuccessFactors answers an accepted data-privacy statement by writing
    #: "Data privacy statement has been accepted." beside the link that opened
    #: it. Nothing else changes -- the hidden `fbclc_dpcsId` holds the
    #: statement's id (241) before AND after, so it is not a receipt.
    #:
    #: These are COMPLETED statements, never invitations: the opener itself
    #: reads "Click to read and accept the data privacy statement", so a bare
    #: /accept/ would read the invitation as proof it had been done.
    _CONSENT_RECEIPT_JS = r"""
      /(has been accepted|have been accepted|was accepted|you have accepted
        |already accepted|accepted on|acceptance recorded
        |wurde akzeptiert|akzeptiert am|wurde angenommen
        |a ete accepte|a été accepté|accepte le|accepté le
        |ha sido aceptado|aceptado el|fue aceptado
        |e stato accettato|è stato accettato|accettato il
        |is geaccepteerd|geaccepteerd op
        |kabul edildi|kabul edilmistir|kabul edilmiştir|onaylandi|onaylandı)/i
    """

    #: Menu items that reveal a real file input. A "+" tile on SuccessFactors
    #: opens a small menu and only then mounts the input; the tagged element the
    #: engine was holding is gone by that point.
    _UPLOAD_MENU_TEXT = (
        "upload from device", "upload from computer", "upload a file",
        "from device", "from computer", "browse", "choose file", "select file",
        "cihazdan yukle", "dosya sec", "vom gerat hochladen", "datei auswahlen",
        "telecharger depuis", "choisir un fichier", "subir desde", "elegir archivo",
    )


    #: A box whose placeholder is the word "search" filters a list; it does not
    #: take free text. Workday gives its prompts no other clue at all.
    _SEARCH_PLACEHOLDERS = frozenset({
        "search", "ara", "arama", "aramak", "suche", "suchen", "rechercher",
        "recherche", "buscar", "busqueda", "cerca", "ricerca", "zoeken",
        "szukaj", "wyszukaj", "hledat", "sok", "sök", "søk", "haku", "hae",
        "otsi", "meklet", "paieska", "cauta", "keres", "search here",
        "type to search", "start typing", "search or select",
    })

    #: What a control tells us about a suggestion list it may open. Read once
    #: per decision; both the "should I hunt?" and the "should I stop?" checks
    #: below run off this same snapshot.
    _POPUP_SIGNAL_SCRIPT = (
        "el=>({tag:String(el.tagName||''),"
        "role:String(el.getAttribute('role')||''),"
        # A places/suggest widget announces itself by its wrapper (cezanneHR
        # <div class="googlePlaces">), not by ARIA.
        "auto:String(el.getAttribute('aria-autocomplete')||(el.closest('[class*=\"places\" i],"
        "[class*=\"autocomplete\" i],[class*=\"typeahead\" i],[class*=\"suggest\" i]')?'list':'')),"
        "haspopup:String(el.getAttribute('aria-haspopup')||''),"
        "expanded:String(el.getAttribute('aria-expanded')||''),"
        "cls:String(el.className||''),"
        "owns:String(el.getAttribute('aria-controls')||el.getAttribute('aria-owns')||''),"
        "multi:String(el.closest('[data-automation-id*=\"multiselect\" i],"
        "[class*=\"multiselect\" i],[class*=\"multi-select\" i]')?'1':''),"
        "placeholder:String(el.getAttribute('placeholder')||''),"
        "listbox:String((()=>{let n=el;for(let i=0;i<5&&n;i++,n=n.parentElement){"
        "if(n.querySelector?.('[role=\"listbox\"],[data-automation-id*=\"promptOption\" i],"
        "[data-automation-id=\"promptSearch\"]'))return '1';}return '';})())})"
    )

    #: The rows of an option list, wherever the ATS puts them. One string,
    #: because the code that READS a list and the code that CLICKS a row have
    #: to be looking at the same thing.
    #: A combobox may own a GRID instead of a listbox (ARIA 1.2): Oracle's
    #: cx-select rows are role=gridcell, and every list read came back empty,
    #: so "Türkiye" in its Country list was never found.
    _OPTION_ROW_SELECTORS = (
        '[role="option"],[role="menuitem"],[role="listbox"] li,[role="grid"] [role="gridcell"],'
        '[data-automation-id*="option"],[data-value],'
        '[class*="option" i],[id*="-select-row-" i],[class*="ListItem"],[class*="dropdown" i] li,[class*="menu" i] li,'
        '[class*="dropdown-results" i] > *,[class*="dropdown-item" i],'
        '[class*="dropdown-location" i],[class*="suggestion" i] li,'
        '[class*="typeahead" i] li,[class*="autocomplete" i] li,'
        # cezanneHR: <div class="googlePlaces__results"><div class="googlePlaces__resultsItem">.
        '[class*="resultsItem" i],[class*="results__item" i],[class*="result-item" i],'
        '[class*="places" i] [class*="results" i] > *,'
        # Google Places draws its own rows at the end of <body>.
        '.pac-container .pac-item'
    )

    #: Containers an ATS opens a suggestion list in when the control names no
    #: listbox of its own (react-select portals, Radix poppers).
    _OPTION_CONTAINER_SELECTORS = (
        '[role="listbox"],[role="menu"],[data-radix-popper-content-wrapper],.pac-container,'
        '[class*="popover" i],[class*="dropdown" i],[class*="select-menu" i],'
        '[class*="menu-list" i],[class*="autocomplete" i],'
        # GWT draws its list in a body-level <div class="gwt-combo-box-popup">.
        '[class*="combo-box-popup" i],[class*="combobox-popup" i],'
        '[class*="places__results" i],[class*="suggestions" i]'
    )

    #: How far from the control an unnamed popup may sit and still be ITS
    #: popup. A suggestion list touches the box it belongs to; a site header
    #: that happens to match the same selectors does not.
    OPTION_CONTAINER_MAX_GAP_PX = 320

    #: What a list says when it found nothing. Unlike the rows below this is
    #: matched ANYWHERE in the row: widgets write it as a sentence ("We
    #: couldn't find any results that match your search."), and counting that
    #: sentence as an option made an empty list look like a list that had
    #: answered -- so the engine clicked at it, and stopped searching.
    _DROPDOWN_EMPTY_ROW_RX = re.compile(
        r"(couldn.{0,2}t find|find any result|no results?|no matches|"
        r"nothing found|not found|hicbir sonuc|sonuc bulunamadi|"
        r"keine ergebnisse|nichts gefunden|aucun resultat|sin resultados|"
        r"geen resultaten|nessun risultato)",
        re.I,
    )

    #: Status rows that still owe an answer (the rest of the placeholder
    #: rows -- "No options", "Keine Ergebnisse" -- are the answer).
    _DROPDOWN_PENDING_ROW_RX = re.compile(
        r"^(loading|searching|please wait|working|type to search|start typing|"
        r"aranyor|aran[ıi]yor|y[uü]kleniyor|laden|suche|chargement|cargando|caricamento|"
        r"please enter \d+|enter \d+ or more|type \d+ or more|(?:enter|type) at least \d+)\b",
        re.I,
    )
    #: How long an own-popup "no results" must hold before the wait ends.
    EMPTY_VERDICT_HOLD_S = 0.6
    #: How long an open, empty, untyped search box may take to draw rows.
    AWAITING_INPUT_GRACE_S = 0.4

    #: A WEB COMPONENT KEEPS ITS ANSWER AS AN OPTION ID. SmartRecruiters'
    #: spl-autocomplete commits by writing the chosen row's id to its host
    #: (value="582b5af6-..."); the multiselect clears its input and draws a
    #: tag. Read from the input alone, a committed answer looked empty or like
    #: typed text, was retried three times and sent to a human. The ids are
    #: translated through the host's own rows; an id without a row is dropped.
    #: ``(node) => [texts]`` -- shared by the state reader and the commit check.
    _HOST_OPTION_VALUES_JS = r"""(node) => {
      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
      let host=null;
      for(let n=node,d=0;n&&d<10;d++){
        const r=n.getRootNode?.();
        n=n.parentElement||(r&&r.host)||null;
        if(n && String(n.tagName||'').includes('-')
           && (Array.isArray(n.value) || n.hasAttribute?.('value')
               || (typeof n.value==='string' && n.value))){host=n;break;}
      }
      if(!host) return [];
      const ids=(Array.isArray(host.value)?host.value:[host.getAttribute('value')||host.value])
        .map(v=>clean(v)).filter(Boolean);
      if(!ids.length) return [];
      const nodes=[];
      const walk=root=>{root.querySelectorAll?.('*').forEach(e=>{nodes.push(e);if(e.shadowRoot)walk(e.shadowRoot);});};
      walk(host); if(host.shadowRoot) walk(host.shadowRoot);
      const out=[];
      for(const id of ids){
        const row=nodes.find(e=>e!==host && e.getAttribute?.('value')===id
          && !/^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName));
        const text=row ? clean(row.innerText||row.textContent||'') : '';
        if(text && !out.includes(text)) out.push(text);
      }
      return out;
    }"""

    #: A validation message that only says "required" (normalized text).
    _STALE_REQUIRED_RX = re.compile(
        r"^(this field is required|this is a required field|required|field required|"
        r"verplicht|pflichtfeld|dieses feld ist erforderlich|erforderlich|obligatoire|"
        r"ce champ est obligatoire|obbligatorio|obligatorio|campo obligatorio|wymagane|"
        r"bu alan zorunludur|zorunlu)[.!\s]*$"
    )

    #: Rows a suggestion list shows while it has nothing to offer yet.
    _DROPDOWN_PLACEHOLDER_RX = re.compile(
        r"^(loading|searching|please wait|working|no results?|no options?|"
        r"no items?|no data|keine (?:eintrage|einträge|ergebnisse)|"
        r"no matches?|nothing found|not found|type to search|start typing|"
        r"aranyor|aran[ıi]yor|y[uü]kleniyor|sonuc yok|sonuclar yok|"
        r"laden|suche|chargement|cargando|caricamento|"
        # select2's own prompt: "Please enter 3 or more characters".
        r"please enter \d+|enter \d+ or more|type \d+ or more|"
        r"(?:enter|type) at least \d+|input too short|"
        # The same prompt in the form's language (Noesis: "Introduza 3 ou
        # mais caracteres").
        r"introduza \d+|digite \d+|introduzca \d+|escriba \d+|inserisci \d+|"
        r"bitte \d+|mindestens \d+|saisissez \d+|veuillez saisir \d+|en az \d+)\b",
        re.I,
    )

    #: How many rows an ArrowDown walk may cross before giving up. A filtered
    #: list is a handful of rows; an unfiltered country list is not walked.
    KEYBOARD_ROW_WALK_LIMIT = 40

    #: Keystroke pacing for a search box: slow enough that a per-key handler
    #: and its debounce both get to run before the next key lands, cheap enough
    #: that a 13-character city costs 0.7s.
    AUTOCOMPLETE_KEY_DELAY_MS = 55

    #: Whole-field ceiling for the spelling ladder. Each spelling costs a
    #: keystroke burst plus a wait for rows, so an unanswerable widget must
    #: not be allowed to spend a minute proving it.
    AUTOCOMPLETE_TOTAL_BUDGET_MS = 12000

    #: Above this length only the tail is typed. A 60-character street address
    #: does not need 60 key events to make a search box query: the widget reads
    #: the input's whole value when the last keystroke lands.
    AUTOCOMPLETE_FULL_TYPE_MAX = 16
    AUTOCOMPLETE_TAIL_KEYS = 3

    #: Süpürme sınırları. Uzun ülke listeleri ~250 satır; 0.12'lik adım
    #: yaklaşık 8-9 ekran demek ve tipik bir listeyi tamamen kapsıyor.
    SWEEP_STEP_RATIO = 0.12
    SWEEP_MAX_STEPS = 12
    SWEEP_BUDGET_MS = 3500


    #: Documents a whole application STEP can be dedicated to, in the
    #: languages the supported boards ship. Ordered so that a compound phrase
    #: is tested before the bare word it contains.
    DOCUMENT_SLOT_TOKENS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("cover", (
            "cover letter", "coverletter", "cover-letter",
            "motivation letter", "motivationletter", "motivation statement",
            # The Tech Collective: "Letter of motivation", input name="letter";
            # the CV went into it (2026-11-14).
            "letter of motivation", "motivational letter", "letter of interest", "letter of intent",
            "anschreiben", "motivationsschreiben", "bewerbungsschreiben", "sollicitatiebrief", "covering letter", "lettre de motivation",
            "lettera di presentazione", "carta de presentacion",
            "carta de motivacion", "motivatiebrief", "list motywacyjny",
            "personligt brev", "motivationsbrev", "on yazi", "niyet mektubu",
        )),
        ("photo", (
            "profile photo", "profile picture", "profilephoto", "headshot",
            "passport photo", "candidate photo", "profilfoto", "photo", "foto",
        )),
        ("resume", (
            "curriculum vitae", "lebenslauf", "ozgecmis", "resume", "cv",
        )),
    )

    _PAGE_HEADING_JS = r"""
    () => {
      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
      const visible=el=>{
        if(!el) return false;
        const s=getComputedStyle(el), r=el.getBoundingClientRect();
        return s.display!=='none' && s.visibility!=='hidden'
          && r.width>0 && r.height>0;
      };
      const nodes=[...document.querySelectorAll(
        'h1,h2,[role="heading"][aria-level="1"]'
      )];
      for(const el of nodes){
        if(!visible(el)) continue;
        const text=clean(el.innerText||el.textContent||'');
        if(text && text.length<=160) return text;
      }
      return '';
    }
    """

    #: A heading has to ASK for the document, not merely contain its name.
    #: Without this, the h1 of a photography advert ("Senior Photo Editor")
    #: reads as a photo-upload step and blocks the CV on an ordinary form.
    _DOCUMENT_REQUEST_WORDS: tuple[str, ...] = (
        "upload", "attach", "add", "confirm", "provide", "choose", "select",
        "drag", "drop", "share", "include", "your", "please", "hochladen",
        "hinzufugen", "bestatigen", "ihren", "ihre", "deine", "votre",
        "telecharger", "ajouter", "tu ", "su ", "yukle", "ekle",
    )
