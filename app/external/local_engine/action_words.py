"""One vocabulary for the buttons that move an application forward.

Four copies of these word lists existed -- ``ats/base.py``'s action patterns,
two injected DOM scans (``ats/generic.py`` and ``form_engine.py``) and
``ats/join.py`` -- and each had drifted. The Portuguese "Seguinte" was in none
of them, so a completed ASF form sat on screen with its button visible while
the run reported "Güvenilir Apply/Continue/Next/Submit butonu bulunamadı" and
asked for a human.

Adding a word in one place must reach every matcher, so the lists live here and
each site renders them into the shape it needs: a Python regex tuple, or a
source string handed to an injected script.

Entries are alternation fragments, never anchored and never case-folded here.
Accented forms are listed beside their ASCII fold ("nächster"/"nachster"),
because the text a matcher sees may already have been stripped of accents.
"""

from __future__ import annotations

import re

#: "Take me to the next step." Never a submit, never a back link.
NEXT_WORDS: tuple[str, ...] = (
    # English
    "next", "next step", "continue", "continue application", "save and continue",
    "folytatás", "folytatas", "tovább", "tovabb",
    "save & continue", "save and next", "proceed", "review", "review application",
    "complete profile", "go to next", "forward",
    # softgarden (EOS): an accordion of three steps; section 2's own button
    # is "to the last step" and the engine pressed section 1's "to the next
    # step" above it instead, so section 3 was never filled (2026-11-14).
    "proceed to next step", "proceed to the next step", "continue to next step", "continue to the next step",
    "to the next step", "to the last step", "last step", "go to the last step",
    "zum letzten schritt", "zum nächsten schritt", "zum nachsten schritt",
    # Google Careers: the profile page's only way on (9 jobs LOOPed on
    # action_not_found, 2026-10-18).
    "submit profile & continue", "submit profile and continue",
    "submit & continue", "submit and continue",
    # Lonza's profile step after the upload (2026-12-27).
    "use uploaded cv", "use uploaded resume", "use this cv", "use this resume",
    # A CV parser's "fill the form from my CV" is a step, not the send: LHH's
    # "CARICA E COMPILA AUTOMATICAMENTE" is a form submit button in its modal.
    "carica e compila automaticamente", "compila automaticamente", "autofill",
    "auto-fill", "upload and autofill", "automatisch ausfullen", "automatisch ausfüllen",
    "remplir automatiquement", "rellenar automaticamente", "rellenar automáticamente",
    # German
    "weiter", "weiter zur bewerbung", "fortfahren", "nächster schritt",
    "nachster schritt", "speichern und weiter", "weiter zum nächsten schritt",
    "weiter zum nachsten schritt",
    # DMG MORI (bewerbermanagement.net): a review screen comes before the send.
    "überprüfen & abschicken", "uberprufen & abschicken", "überprüfen und abschicken",
    "uberprufen und abschicken", "prüfen & absenden", "prufen & absenden",
    "überprüfen", "uberprufen", "zur überprüfung", "zur uberprufung",
    # French
    "suivant", "suivante", "continuer", "étape suivante", "etape suivante",
    "poursuivre", "valider et continuer", "page suivante",
    # Dutch
    "volgende", "volgende stap", "doorgaan", "verder", "verdergaan",
    # Italian
    "avanti", "continua", "continuare", "prosegui", "procedi", "successivo",
    "passo successivo",
    # Spanish
    "siguiente", "continuar", "seguir", "paso siguiente", "avanzar",
    # Portuguese -- "seguinte" is the European Portuguese Next, and its absence
    # is what stopped a finished application on a Lisbon careers site.
    "seguinte", "próximo", "proximo", "próximo passo", "proximo passo",
    "avançar", "avancar", "prosseguir",
    # Polish
    "dalej", "kontynuuj", "następny", "nastepny", "następny krok",
    "nastepny krok", "przejdź dalej", "przejdz dalej",
    # Czech / Slovak
    "pokračovat", "pokracovat", "pokračovať", "pokracovat", "další", "dalsi",
    "ďalej",
    # Hungarian
    "tovább", "tovabb", "következő", "kovetkezo",
    # Romanian
    "continuă", "continua", "următorul", "urmatorul", "pasul următor",
    "pasul urmator", "înainte", "inainte",
    # Swedish / Norwegian / Danish / Icelandic
    "nästa", "nasta", "fortsätt", "fortsatt", "gå vidare", "ga vidare",
    "neste", "fortsett", "gå videre", "ga videre",
    "næste", "naeste", "fortsæt", "fortsaet",
    "áfram", "afram",
    # Finnish / Estonian / Latvian / Lithuanian
    "seuraava", "jatka", "seuraava vaihe",
    "järgmine", "jargmine", "jätka",
    "nākamais", "nakamais", "turpināt", "turpinat",
    "kitas", "tęsti", "testi", "toliau",
    # Greek / Bulgarian
    "επόμενο", "συνέχεια", "напред", "продължи", "следващ",
    # Croatian / Serbian / Slovenian
    "dalje", "nastavi", "naprej", "naslednji", "nastavak",
    # Turkish
    "devam", "devam et", "ileri", "sonraki", "sonraki adım", "sonraki adim",
)

#: "This is the last click." Kept separate because clicking one by accident
#: submits an unfinished application.
SUBMIT_WORDS: tuple[str, ...] = (
    # English
    "submit", "submit application", "submit answers", "submit responses",
    "submit job application", "sollicitatie indienen", "verstuur je sollicitatie", "verstuur sollicitatie",
    "submit my application", "submit your application", "submit this application",
    "send application", "send my application", "send", "send now", "submit now",
    "finish", "complete application", "complete and submit",
    "confirm and submit", "finalize application", "finalise application",
    # join.com's review step ends in "Bestätigen & bewerben" / "Confirm & apply";
    # unknown here, it cost a 2 s action-find fallback and an AI call per job.
    "confirm & apply", "confirm and apply",
    # THE SAME WORDS, ON THE OTHER KIND OF PAGE.
    #
    # "Submit your CV" is a landing CTA on some sites and the form's own last
    # button on others -- CPL writes it under a completed application. It was
    # only in APPLY_ENTRY_WORDS, so the entry probe kept offering it as a way
    # IN ("[ENTRY] apply-shaped kontrol var ama skoru dusuk: Submit your CV
    # (45)", five times over) while the submit matcher, which is the one that
    # wanted it, had never heard of it.
    #
    # Being in both lists is not a conflict: the entry phase only runs while no
    # form is open and the submit phase only runs once one is, so the page
    # decides which meaning applies -- exactly as it does for "Apply".
    "submit your cv", "submit your resume", "submit cv", "submit resume",
    "submit my cv", "submit my resume", "submit application form",
    # German
    "absenden", "einreichen", "bewerbung absenden", "bewerbung einreichen",
    "anfrage senden", "anfrage absenden", "jetzt senden", "daten senden",
    "kurzbewerbung senden", "kurzbewerbung absenden",
    "bewerbung senden", "bewerbung abschicken", "abschicken", "fertigstellen",
    "jetzt absenden", "bestätigen & bewerben", "bestätigen und bewerben",
    # HeyJobs ends its last step in "Abschließen"; unknown, the run reported
    # action_not_found on a finished form.
    "abschließen", "abschliessen", "bewerbung abschließen", "bewerbung abschliessen",
    "jetzt abschließen", "jetzt abschliessen",
    # Workday de-DE writes its Review button "Übermitteln". Unknown here, it
    # was read as a step advance and pressed during a --watch run.
    "übermitteln", "ubermitteln", "bewerbung übermitteln", "bewerbung ubermitteln",
    "jetzt übermitteln", "jetzt ubermitteln",
    # French
    "envoyer", "soumettre", "envoyer ma candidature", "envoyer votre candidature",
    "valider ma candidature", "terminer", "envoyer la candidature",
    # Dutch
    "verzenden", "versturen", "sollicitatie verzenden", "sollicitatie versturen",
    "verstuur sollicitatie", "indienen", "voltooien",
    # Italian
    "invia", "invia candidatura", "inviare", "invia la candidatura", "completa",
    "conferma e invia", "termina",
    # reteinformaticalavoro (ACTION ICT): "Invia ora la tua candidatura".
    "invia ora la tua candidatura", "invia la tua candidatura", "invia ora",
    # Spanish
    "enviar", "enviar solicitud", "enviar candidatura", "enviar aplicacion",
    "enviar aplicación", "finalizar", "completar",
    # Portuguese
    "submeter", "enviar candidatura", "submeter candidatura", "concluir",
    "finalizar candidatura",
    # Polish / Czech / Slovak
    "wyślij", "wyslij", "wyślij aplikację", "wyslij aplikacje", "prześlij", "przeslij", "zakończ",
    "zakoncz", "odeslat", "odeslat žádost", "odeslat zadost", "odeslat přihlášku",
    "odeslat prihlasku", "dokončit", "dokoncit", "odeslat odpověď", "odeslat odpoved", "odeslat formulář", "odeslat formular",
    # Hungarian / Romanian
    "küldés", "kuldes", "beküldés", "bekuldes", "befejezés", "befejezes",
    "trimite", "trimite candidatura", "finalizează", "finalizeaza",
    # Nordics / Baltics / Finnish
    "skicka", "skicka ansökan", "skicka ansokan", "slutför", "slutfor",
    "send søknad", "send soknad", "fullfør", "fullfor",
    "send ansøgning", "send ansogning", "afslut",
    # Indeed Apply (smartapply) review screens, per EU locale (2026-11-28).
    "skicka din ansökan", "skicka din ansokan", "indsend ansøgning", "indsend ansogning",
    "indsend din ansøgning", "indsend din ansogning", "send din ansøgning", "send din ansogning",
    "jelentkezés elküldése", "jelentkezes elkuldese", "jelentkezés beküldése", "jelentkezes bekuldese",
    "wyślij zgłoszenie", "wyslij zgloszenie", "wyślij swoją aplikację", "wyslij swoja aplikacje",
    # Finnish "valmis" is "ready/done", not "send": it lives with the weak
    # finals, or a half-filled step could be read as the last click.
    "lähetä", "laheta", "lähetä hakemus", "laheta hakemus",
    "esita", "esitada", "iesniegt", "pateikti",
    # Greek / Bulgarian / Croatian
    "υποβολή", "αποστολή", "изпрати", "подай", "pošalji", "posalji", "predaj",
    # Turkish
    "gönder", "gonder", "başvuruyu gönder", "basvuruyu gonder", "tamamla",
    "bitir", "başvuruyu tamamla", "basvuruyu tamamla",
)

#: Final-ish, but ambiguous: a modal's "Done" or a card's "Complete" is not
#: the same promise as "Submit application". They count when deciding what to
#: click LAST, never when deciding whether the page has an unambiguous final
#: button -- treating one as a submit would send an unfinished application.
WEAK_FINAL_WORDS: tuple[str, ...] = (
    "complete", "done", "apply", "apply now", "fertig", "abgeschlossen", "post",  # HR4 (CanadaOne) ends its application in "POST"
    # "Apply" in German, for the same last-click ranking. Heidelberg's modal
    # ended in "Bewerben", scored as a bare type=submit, and lost to an icon.
    "bewerben", "jetzt bewerben",
    "terminé", "termine", "klaar", "fatto", "listo", "concluído", "concluido",
    "gotowe", "hotovo", "kész", "kesz", "gata", "klar", "ferdig", "færdig",
    "faerdig", "valmis", "tamam", "bitti",
)


#: THE WAY INTO AN APPLICATION, IN THE WORDS SITES ACTUALLY USE.
#:
#: This list was inline JavaScript inside one scan, so it could not be shared,
#: tested or added to from anywhere else -- and it was missing the CTA of one
#: of the largest ATSs there is. SmartRecruiters does not write "Apply" on its
#: postings. It writes "I'm interested", and the scan that was supposed to open
#: the application scored nothing on the page and reported no way in.
#:
#: Matched as a WHOLE label, so "Apply" is here and "Apply with SEEK" cannot
#: reach it.
APPLY_ENTRY_WORDS: tuple[str, ...] = (
    # English
    "apply", "apply now", "apply today", "apply for this job",
    "apply for this position", "apply for this role", "apply to this job",
    "apply here", "apply online", "start application", "start your application",
    "begin application", "begin your application", "apply manually",
    "apply as guest", "continue application", "continue as guest",
    # TÜV Rheinland: "Apply now" opens "Register and apply / Direct application".
    "direct application", "direktbewerbung",
    # Oracle's returning candidate: "Welcome Back ... USE PROFILE FROM
    # 12/11/2026." is the only way on; the engine pressed the posting's
    # APPLY NOW again and looped (Lapp, 2026-12-21). The date is stripped.
    "use profile from", "use my profile", "use profile",
    # A saved draft resumes here; SuccessFactors' "My Applications" offers
    # "Continue Applying" beside a read-only "View Applications" whose Next is
    # disabled (K2/Kuok stood still on it, 2026-11-25).
    "continue applying", "resume application", "continue your application",
    # Siemens' posting with a draft: "Complete application | Discard".
    "complete application", "complete your application", "finish application",
    "i'm interested", "i am interested", "im interested", "interested",
    "join us", "submit your cv", "submit your resume",
    "send your cv", "send your resume", "send cv",
    # hibob: the posting's tabs are "Overview | Application"; the Application
    # tab is the form (/apply). Whole label only.
    "application",
    # German
    "jetzt bewerben", "online bewerben", "bewerben", "zur bewerbung",
    # DMG MORI (bewerbermanagement.net) "Online-Bewerbung".
    "online-bewerbung", "online bewerbung", "zur online-bewerbung", "zur online bewerbung",
    "jetzt online bewerben", "bewerbung starten",
    "hier bewerben", "ich bin interessiert", "interessiert",
    # French
    "postuler", "postuler maintenant", "je postule", "poser ma candidature",
    "ca m'interesse", "ça m'intéresse", "cela m'interesse",
    # Dutch
    "solliciteren", "solliciteer", "solliciteer direct", "direct solliciteren",
    "ik ben geinteresseerd", "ik ben geïnteresseerd",
    # Italian
    "candidati", "candidati ora", "invia candidatura spontanea",
    "sono interessato", "mi interessa",
    # Spanish / Portuguese
    "solicitar", "postular", "postularme", "inscribirme", "me interesa",
    "estoy interesado", "candidatar", "candidatar-se", "candidatura",
    # Personio es / sapo.pt: "Solicitar este puesto de trabajo", "Candidatar-me".
    "solicitar este puesto", "solicitar este puesto de trabajo", "solicitar empleo",
    "aplicar", "aplicar ahora", "postularse", "postular ahora", "inscribirse",
    "candidatar-me", "candidatar me", "candidate-se", "candidatar-se a esta vaga",
    "enviar candidatura", "quero candidatar-me",
    # Accenture es-es: "Envía tu CV" opens the Workday application.
    "envía tu cv", "envia tu cv", "enviar cv", "envía tu candidatura", "envia tu candidatura",
    "tenho interesse", "estou interessado",
    # Nordics
    "ansok", "ansök", "ansok nu", "ansök nu", "sok", "søk", "sok stillingen",
    "søk stillingen", "ansog", "ansøg", "ansog nu", "ansøg nu",
    "hae", "hae nyt", "hae tyopaikkaa", "hae työpaikkaa",
    # Salling Group's "Søg Job" / "Søg stillingen" (Danish), Swedish "Sök jobbet".
    "søg job", "sog job", "søg jobbet", "sog jobbet", "søg stillingen", "sog stillingen",
    "søg nu", "sog nu", "sök jobbet", "sok jobbet", "sök tjänsten", "sok tjansten",
    "søk på stillingen", "sok pa stillingen",
    # Polish / Czech / Slovak / Hungarian / Romanian
    "aplikuj", "aplikuj teraz", "zaaplikuj", "reagovat", "odpovedet na inzerat",
    # jobs.cz (RENOMIA): "Mám zájem" / "Poslat CV" open the reply form.
    "mám zájem", "mam zajem", "poslat cv", "odpovědět", "odpovedet",
    "jelentkezem", "jelentkezes", "jelentkezés", "aplica", "aplica acum",
    # Greek / Bulgarian / Croatian
    "υποβολη αιτησης", "υποβολή αίτησης", "kandidiraj", "prijavi se",
    "кандидатствай",
    # Turkish
    "basvur", "başvur", "basvuru yap", "başvuru yap", "hemen basvur",
    "hemen başvur", "ilgileniyorum",
)


#: "Are you an LLM?": a bot check asked in words. Only the person answers it.
#: A binding agreement to arbitrate gives up the right to go to court: only the person
#: signs it. Two went to Anthropic, one receipt to Coinbase (found 2026-12-28).
ARBITRATION = re.compile(
    r"(?i)\barbitration (?:agreement|clause|provision|terms)\b|\bagree(?:ment|s)? to (?:\w+ ){0,3}arbitrat\w*")
SIGNING_LABEL = re.compile(
    r"(?i)^\W*(?:yes\W+)?(?:i (?:have read|agree|accept|acknowledge|consent|understand)|agree\b|accept\b|acknowledge|signature|sign here|[\s\S]*\bby (?:typing|entering|writing|signing) (?:my|your) (?:\w+ ){0,2}name\b)")
BOT_QUESTION = re.compile(
    r"^\W*are you (?:an? )?(?:llm|large language model|robot|bot|human|ai|ai agent)\s*\?"
    # "select the second word in the following sentence: The purple elephant
    # walks slowly", "To confirm you're not a spam bot, what is 3+5?": both
    # were answered by a model (2026-12-23 and 12-26).
    r"|.*\b(?:first|second|third|fourth|fifth|last) (?:word|letter) (?:in|of|from) (?:the|this)\b.{0,30}\b(?:sentence|phrase|word|text)\b"
    r"|.*\b(?:you.?re|you are|i am|i.?m) (?:not an? (?:\w+ )?(?:ro)?bot|(?:an? )?human)\b"
    # "In order to ensure we are interacting with a person please write the
    # word Tree" and "...which of the following is a made up word" (UltiPro):
    # the page agent answered both (2026-12-27).
    r"|.*\b(?:interacting|dealing|speaking|talking|communicating) with an? (?:real |actual |live )?(?:person|human)\b"
    r"|.*\b(?:prove|verify|confirm|ensure|show)\b.{0,30}\b(?:real person|(?:are|is|am) (?:an? )?(?:human|person)|human being)\b"
    r"|\W*(?:what is|what.?s|solve:?|calculate:?)\s*\d+\s*(?:[+*x-]|plus|minus|times)\s*\d+\s*(?:[?=]|$)", re.I)


#: Word stems that make a label apply-SHAPED. A hit here only earns a look;
#: the whole label is still judged by is_third_party_apply/is_decoy first.
APPLY_STEM_WORDS: tuple[str, ...] = (
    "apply", "application", "bewerb", "sollicit", "postul", "candidat",
    "aplikuj", "aplica", "basvur", "başvur", "interested", "interesse",
    "interessiert", "interesa", "ilgileniyorum", "jelentkez",
)


#: Controls that LOOK like a way into an application and are not. Workday's
#: apply screen offers "Use My Last Application" beside "Apply Manually", and
#: taking the first one leads to a Sign In wall; the supervisor then reads
#: "Back to Job Posting" as the way on, which returns to the posting and
#: starts the same loop. One live run went round it three times in ninety
#: seconds without filling a single field.
DECOY_ACTION_WORDS: tuple[str, ...] = (
    # atsondemand's pane-size toggle, taken for the way into the form.
    "make application bigger", "make application smaller",
    "use my last application", "use my previous application",
    # A chat launcher is never the form's button (HR4 "Open Intercom Messenger"
    # outscored "POST" under the CanadaOne form).
    "intercom", "open messenger", "live chat", "chat with us", "open chat",
    "support chat", "chat support", "start chat", "open support",
    # hackajob's dashboard, pressed three times as the way on (2026-12-28).
    "give us feedback", "give feedback", "send feedback", "share feedback", "leave feedback",
    "use last application", "use previous application",
    "back to job posting", "return to job posting", "back to job description",
    "back to search", "back to results", "return to search",
    "search for all opportunities", "view all jobs", "view other jobs", "see other jobs", "view more jobs", "other jobs", "all opportunities",
    "browse jobs", "similar jobs", "job alerts", "view openings", "view all openings",
    "send me jobs", "email me jobs", "notify me", "create job alert",
    "create an alert", "create a job alert",
    # Supportwave: "looks like an annual figure ... Convert to monthly / Keep as
    # entered". The engine already wrote the monthly figure; converting /12 wrecks it.
    "convert to monthly", "convert to annual", "convert to yearly",
    "sign in", "log in", "login", "sign up", "register", "create account",
    "save job", "saved job", "saved jobs", "job cart", "add to job cart", "save for later", "share", "share this job", "print",
    # Alter Domus: the advert's "Join our Talent Community" form was filled and
    # "Join Community" pressed four times instead of Apply.
    "join community", "join talent community", "join our talent community", "join talent network",
    "join our talent network", "join the talent pool", "join talent pool",
    "refer a friend", "contact us", "apply later", "später bewerben",
    # A SPONTANEOUS APPLICATION IS NOT THIS JOB'S. Richemont's Workday header
    # "Spontaneous Application" was taken as the starter over the posting's
    # Apply: three jobs sent the general CRM form instead (2026-11-14).
    # Proximus' closed advert offers only "Apply spontaneously": its talent
    # community was filled and stored as sent (BICS, 2026-12-22).
    "apply spontaneously", "spontaneously apply", "apply for a spontaneous",
    "spontaneous application", "unsolicited application", "speculative application",
    "open application", "general application", "introduce yourself",
    "initiativbewerbung", "candidature spontanée", "candidature spontanee",
    "candidatura espontánea", "candidatura espontanea", "open sollicitatie",
    # ...nor is the talent pool's door or the candidate's own area: OutSystems
    # "Apply for future opportunities", Roche "Candidate Hub" and Fiserv
    # "Candidate Resources" (pressed three times) were taken as the starter
    # (2026-11-13..16).
    "apply for future opportunities", "future opportunities",
    "candidate hub", "candidate resources", "candidate home", "candidate zone",
    # A LIST'S PAGINATION IS NOT A FORM STEP. Cognizant's link landed on the
    # job list and "Next page" was pressed three times; Service Global's
    # portal got "Load More" the same way.
    "next page", "previous page", "prev page", "load more", "show more jobs",
    "more jobs", "nächste seite", "page suivante", "página siguiente", "sonraki sayfa",
    # Service Global's "application incomplete" notice: [... Now] [Submit Later].
    "submit later", "complete later", "finish later", "do it later", "skip for now",
    # Talemetry's "Continue Later" mails a link back to the draft; its Submit
    # was taken for the application's own, twice (2026-12-26).
    "continue later", "continue application later", "save and continue later", "save & continue later",
    "maybe later", "save and exit", "save & exit", "weiter später", "später fortsetzen",
    # "Pausieren" saves a draft and leaves (bewerbermanagement.net).
    "pausieren", "bewerbung pausieren", "pause", "save draft", "save as draft",
    "entwurf speichern", "zwischenspeichern",
    "spater bewerben", "apply with linkedin", "continue with linkedin",
    "anmelden", "einloggen", "konto erstellen",
    # The portal's own pages, outside this application. Workday's header
    # "Candidate Home" was pressed as Next while the questions page was still
    # a skeleton (Motorola), and "View My Applications" as the entry after
    # account creation (J&J): both left the application for userHome.
    # Greenhouse's "Autofill my application" leads to a MyGreenhouse sign-in
    # while the application form sits on the same page (Second Foundation).
    "autofill my application", "autofill with mygreenhouse", "autofill application",
    "candidate home", "view my applications", "my applications",
    "search for jobs", "mijn sollicitaties", "meine bewerbungen",
    "mes candidatures", "mis solicitudes", "le mie candidature",
    # Applying WITHOUT the CV drops the one document every application
    # carries (Frequentis: the model chose "Ohne Lebenslauf" over "Von Gerät
    # aus" and the form had no CV slot left).
    "ohne lebenslauf", "without cv", "without resume", "without a cv",
    "without a resume", "apply without cv", "apply without resume", "no cv",
    "sans cv", "sin cv", "sin curriculum", "senza cv", "zonder cv", "bez cv",
    "cv'siz", "ozgecmissiz",
    # A PAGE ABOUT APPLYING IS NOT THE APPLICATION (2026-10-26). ABB's header
    # "How to apply" was pressed instead of "Apply now", Lufthansa Systems'
    # "Hogyan jelentkezhetsz?" instead of "JELENTKEZEM"; both looped.
    "how to apply", "how do i apply", "how can i apply", "how to submit",
    "application tips",
    # iCIMS (NSC Global x5, GitHub, Orange, RoviSys, 2026-11-04..06): the
    # header's "Application FAQs" was pressed as the entry, no form opened,
    # and each job waited 4 minutes for a verification mail.
    "application faqs", "application faq", "faqs", "faq", "frequently asked questions",
    "application help", "applicant help", "help with your application", "candidate faq",
    # Siemens' footer "US Only: Review Accommodations for Disability" was pressed
    # as Next on a failed login and left the portal (2026-11-06).
    "accommodations for disability", "review accommodations", "reasonable accommodation",
    "reasonable accommodations", "request an accommodation", "accommodation request",
    "disability accommodation", "hogyan jelentkezhetsz", "hogyan jelentkezz",
    "hogyan jelentkezhetek", "wie bewerbe ich mich", "so bewerben sie sich", "bewerbungsprozess",
    "bewerbungstipps", "comment postuler", "comment candidater", "como aplicar", "cómo aplicar",
    "como postular", "cómo postular", "come candidarsi", "hoe solliciteer", "jak aplikovat",
    "jak aplikować", "nasil basvurulur", "nasıl başvurulur", "basvuru sureci", "başvuru süreci",
)

#: The same, as one pattern for a label read off the page.
WITHOUT_CV_RX = r"\b(ohne lebenslauf|without (?:a )?(?:cv|resume)|sans cv|sin (?:cv|curriculum)|senza cv|zonder cv|bez cv|no cv)\b"


#: A SITE'S OWN FURNITURE IS NEVER THE APPLICATION'S BUTTON.
#:
#: The generic post-form scan accepts a form's own submit control even when
#: its label is in no vocabulary -- that is how Recruitee's bare "Send" was
#: found. Its guard against furniture was an ENGLISH word list, so on
#: skivecollege.dk the header search button, labelled "Søg", scored as the
#: application's final Submit on a page that held no form at all. The
#: pre-transition screenshot caught it about to be pressed.
#:
#: Same doctrine as DECOY_ACTION_WORDS: one vocabulary, every language the
#: bot meets, read by Python and by the injected DOM scans alike.
NON_APPLICATION_WORDS: tuple[str, ...] = (
    # Search
    "search", "suche", "suchen", "recherche", "rechercher", "cerca",
    "buscar", "busca", "procurar", "pesquisar", "zoeken", "zoek",
    "szukaj", "hledat", "keres", "cauta", "caută", "sök", "sok",
    "søg", "sog", "soek", "søk", "haku", "hae", "otsi", "meklet",
    "meklēt", "ieskoti", "ara", "arama", "поиск", "искать",
    # Filter / reset
    "filter", "filtern", "filtre", "filtrer", "filtro", "filtrar",
    "filtruj", "reset", "zurücksetzen", "zurucksetzen", "réinitialiser",
    "reinitialiser", "restablecer", "resetta", "wissen", "clear",
    "temizle", "sıfırla", "sifirla", "löschen", "loschen",
    # Mailing lists and account furniture
    "subscribe", "abonnieren", "s'abonner", "abonneren", "suscribirse",
    "iscriviti", "newsletter", "job alert", "job alerts", "jobalarm",
    "bültene", "bultene", "abone ol",
    # isolvedhire's job-alert box (name, e-mail, ZIP, terms) was filled and
    # "Send Me Jobs" pressed as the application (2026-10-19).
    "send me jobs", "email me jobs", "e-mail me jobs", "send me similar jobs",
    "notify me", "get job alerts", "create job alert", "create alert", "set up alert",
    "create an alert", "create a job alert",
    # Checking on an application already made. Amazon's header "Application
    # status" was pressed as the advert's Apply and the run ended on its
    # check_application_status page.
    "application status", "check status", "track application",
    "my applications", "bewerbungsstatus",
    # Browsing the site rather than applying
    "browse", "durchsuchen", "parcourir", "sfoglia", "bladeren",
    "gözat", "gozat", "keşfet", "kesfet",
    # THE LOCALE SWITCHER, WHICH IS ON EVERY CAREERS PAGE THERE IS.
    #
    # Lenovo's application-method chooser has no forward button the matcher
    # recognises, so it took the top-right control instead and spent 28 steps
    # cycling the page English -> Français -> 中文 - 繁體 while the three
    # routes it needed sat untouched in the middle of the screen. Workday's
    # `languageSelectorButton` does the same thing and had to be sealed by
    # hand on that one adapter; this is the general answer.
    #
    # A locale switcher names itself, either with the word for "language" or
    # with a language's own name. Endonyms, because that is how these menus
    # are written -- a Portuguese option says "Português", never "Portuguese".
    "language", "sprache", "langue", "lingua", "língua", "idioma", "taal",
    "kieli", "språk", "sprak", "sprog", "jezyk", "język", "jazyk", "nyelv",
    "limba", "dil", "язык", "current language", "select language",
    "change language", "sprache wählen", "sprache wahlen",
    "english", "deutsch", "français", "francais", "español", "espanol",
    "português", "portugues", "italiano", "nederlands", "polski", "čeština",
    "cestina", "magyar", "română", "romana", "svenska", "norsk", "dansk",
    "suomi", "türkçe", "turkce", "русский", "українська", "中文", "简体",
    "繁體", "日本語", "한국어", "العربية", "עברית", "ไทย",
    "tiếng việt", "bahasa", "हिन्दी",
)


#: A CONTROL THAT REPORTS A FINISHED ACTION IS NOT AN ACTION.
#:
#: accentgroupe.com answers a successful submit in place: the page does not
#: navigate, the form stays mounted with every value in it, and the orange
#: button relabels itself "Submitted" over the line "Your application has been
#: submitted!". Nothing here made that button unclickable -- it is still
#: type=submit inside the form, so the structural pass scored it 150, and the
#: page supervisor asked for target='Submitted' by name. Pressing it sends a
#: second application to a real employer.
#:
#: These are states, not invitations. Word-bounded at every consumer, because
#: "sent" lives inside "consent" -- and one letter is all that separates the
#: Dutch button "Sollicitatie verzenden" from the state "Sollicitatie
#: verzonden", or "invia" from "inviata".
COMPLETED_STATE_WORDS: tuple[str, ...] = (
    # Workday (Airbus, 2026-12-20): the posting already applied to.
    "view application", "view my application", "view your application",
    "view submitted application",
    # English
    "submitted", "sent", "applied", "already applied",
    "application sent", "application submitted", "successfully submitted",
    # German
    "gesendet", "versendet", "abgeschickt", "eingereicht", "beworben",
    "bewerbung gesendet", "bewerbung eingereicht",
    # Sana Kliniken: after Senden the button reads "Status in Prüfung".
    "status in prüfung", "status in prufung", "in prüfung", "in prufung",
    "under review", "in review", "application under review", "status: submitted",
    # Dutch
    "verzonden", "verstuurd", "gesolliciteerd", "sollicitatie verzonden",
    # French
    "envoyee", "envoyée", "envoye", "envoyé", "candidature envoyee",
    "candidature envoyée",
    # Italian
    "inviata", "inviato", "candidatura inviata",
    # Spanish / Portuguese
    "enviada", "enviado", "solicitud enviada", "candidatura enviada",
    "submetida", "recebida",
    # Nordics / Polish / Czech
    "skickad", "skickat", "sendt", "lahetetty", "lähetetty",
    "wyslano", "wysłano", "odeslano", "odesláno",
    # Turkish
    "gonderildi", "gönderildi", "gonderilmistir", "gönderilmiştir",
    "basvuruldu", "başvuruldu",
)


#: Never click these looking for a way forward.
BACK_WORDS: tuple[str, ...] = (
    "back", "previous", "cancel", "go back", "return",
    "zurück", "zuruck", "vorherige", "abbrechen",
    "précédent", "precedent", "retour", "annuler",
    "vorige", "terug", "annuleren",
    "indietro", "precedente", "annulla",
    "anterior", "atrás", "atras", "cancelar", "volver",
    "voltar", "retroceder",
    "wstecz", "poprzedni", "anuluj",
    "zpět", "zpet", "předchozí", "predchozi", "zrušit", "zrusit",
    "vissza", "mégse", "megse",
    "înapoi", "inapoi", "anulează", "anuleaza",
    "tillbaka", "föregående", "foregaende", "avbryt",
    "tilbake", "tilbage", "fortryd",
    "edellinen", "takaisin", "peruuta",
    "tagasi", "atpakaļ", "atpakal", "atgal",
    "πίσω", "назад", "nazad", "natrag",
    "geri", "iptal", "önceki", "onceki",
)


#: A button that CREATES an entry: a new work-history / education / language
#: card. It never reveals a collapsed section, and clicking it looking for
#: fields opens an empty record the engine then has to fill. SmartRecruiters
#: in Portuguese: "Adicionar | Adicionar" opened a blank experience AND a blank
#: education card, and a rate-limited model wrote the employer in as the school.
ADD_ENTRY_WORDS: tuple[str, ...] = (
    "add", "add another", "add more", "add new",
    "hinzufügen", "hinzufugen", "weitere hinzufügen", "neu anlegen",
    "adicionar", "añadir", "anadir", "agregar", "ajouter", "aggiungi",
    "toevoegen", "dodaj", "přidat", "pridat", "pridať", "hozzáadás",
    "hozzaadas", "adaugă", "adauga", "lägg till", "lagg till", "tilføj",
    "tilfoj", "legg til", "lisää", "lisaa", "προσθήκη", "добавить",
    "ekle", "yeni ekle",
)


def add_entry_alternation() -> str:
    return _alternation(ADD_ENTRY_WORDS)


def _alternation(words: tuple[str, ...]) -> str:
    """Regex alternation, longest first so "next step" beats "next"."""
    ordered = sorted(set(words), key=lambda word: (-len(word), word))
    return "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in ordered)


def next_alternation() -> str:
    return _alternation(NEXT_WORDS)


def submit_alternation() -> str:
    return _alternation(SUBMIT_WORDS)


def back_alternation() -> str:
    return _alternation(BACK_WORDS)


def forward_alternation() -> str:
    """Anything that moves the page on, next or final.

    Used where the question is only "does this page still have a way forward",
    such as proving an upload was accepted.
    """
    return _alternation(NEXT_WORDS + SUBMIT_WORDS + WEAK_FINAL_WORDS)


#: ASKING FOR ANOTHER CODE IS NEVER THE WAY FORWARD.
#:
#: BVI's Salesforce portal mailed a code and showed "Authentication code",
#: "Log in" and "Resend code". "Log in" was refused as a login button, so the
#: form's only surviving control was "Resend code": it was pressed as the step's
#: Next, a second mail went out and the first code died. The account flow may
#: press it once, after the mailbox stayed empty -- nothing else may.
RESEND_CODE_WORDS: tuple[str, ...] = (
    "resend", "re-send", "send again", "send code again", "send a new code",
    "send new code", "request a new code", "request new code", "get a new code",
    "get new code", "didn't receive", "didnt receive", "did not receive",
    "erneut senden", "code erneut", "neuen code", "renvoyer", "reenviar",
    "volver a enviar", "reinvia", "invia di nuovo", "opnieuw verzenden",
    "opnieuw versturen", "tekrar gönder", "tekrar gonder", "yeniden gönder",
    "yeniden gonder",
)


def is_resend_code(label: str) -> bool:
    probe = re.sub(r"\s+", " ", str(label or "")).strip().casefold()
    return bool(probe) and any(word in probe for word in RESEND_CODE_WORDS)


def decoy_alternation() -> str:
    """Substring alternation: these are vetoes, so a partial hit is enough."""
    return _alternation(DECOY_ACTION_WORDS + RESEND_CODE_WORDS)


def decoy_regexes() -> tuple[str, ...]:
    """Unanchored patterns for matchers that take an exclude tuple.

    A label that sends the application is never excluded, account words or
    not -- see APPLICATION_SEND_WORDS.
    """
    sends = _alternation(APPLICATION_SEND_WORDS)
    return tuple(
        rf"^(?![\s\S]*\b(?:{sends})\b)[\s\S]*?"
        + re.escape(word).replace(r"\ ", r"\s+")
        for word in sorted(set(DECOY_ACTION_WORDS))
    # A sign-out carries no send exemption: no label that ends the session
    # also sends the application. See SESSION_EXIT_WORDS.
    ) + session_exit_regexes() + tuple(
        re.escape(word).replace(r"\ ", r"\s+") for word in sorted(set(RESEND_CODE_WORDS))
    )


#: THE SAME WORDS, ON THE ONE PAGE WHERE THEY ARE THE WAY IN.
#:
#: Sign in / Sign up / Continue with Google are decoys on a job advert: the
#: application is elsewhere on that page and these lead away from it. On an
#: authentication wall reached by pressing Apply they are the only forward
#: control there is, and refusing them there is how a run ends with
#: application_entry_not_found while the way in sits on screen.
#:
#: So the vocabulary stays one list and the CALLER supplies the page: this
#: predicate only says "this label is account machinery", never whether
#: pressing it is right. `ats.flow.state.is_account_wall` decides that.
ACCOUNT_ACTION_WORDS: tuple[str, ...] = (
    "sign in", "signin", "sign up", "signup", "log in", "login", "register",
    "registration", "create account", "create an account", "create profile",
    "new user", "continue with", "sign in with", "sign up with", "log in with",
    "anmelden", "einloggen", "registrieren", "konto erstellen", "weiter mit",
    "se connecter", "s'inscrire", "creer un compte", "créer un compte",
    "inloggen", "registreren", "account aanmaken", "doorgaan met",
    "accedi", "registrati", "iniciar sesion", "iniciar sesión", "registrarse",
    "crear cuenta", "kayit ol", "kayıt ol", "uye ol", "üye ol",
    "hesap olustur", "hesap oluştur", "giris yap", "giriş yap",
    # Portuguese / Nordic / Polish: itjobs.pt's "ENTRAR" login page was read
    # as the application and its button pressed nine times.
    "entrar", "iniciar sessao", "iniciar sessão", "criar conta", "registar",
    "cadastrar", "logga in", "log ind", "logg inn", "kirjaudu", "zaloguj",
    "skapa konto", "opret konto", "zarejestruj", "rekisteröidy",
)


#: SIGNING IN TO SOMETHING ELSE. A block whose own button only signs in is a
#: login box, in any language: Teamtailor's "¿Ya trabajas en Orbital?"
#: (e-mail + "Iniciar sesión", the employee referral login) was read as the
#: application while the real form had not loaded, and got the applicant's
#: e-mail. Sign-in only -- registering can be part of an application.
SIGN_IN_WORDS: tuple[str, ...] = (
    "sign in", "signin", "log in", "login", "anmelden", "einloggen",
    "se connecter", "connexion", "ouvrir une session", "ouvrir la session", "aanmelden", "inloggen", "accedi", "iniciar sesion",
    "iniciar sesión", "giris yap", "giriş yap", "oturum ac", "oturum aç",
    "entrar", "iniciar sessao", "iniciar sessão", "logga in", "log ind", "logg inn",
    "kirjaudu", "zaloguj",
)


def sign_in_alternation() -> str:
    """...also written twice on a bilingual site (Compugen: "Login/Se connecter")."""
    words = _alternation(SIGN_IN_WORDS)
    return rf"(?:{words})(?:\s*[/|]\s*(?:{words}))*"


def is_account_action(label: str) -> bool:
    """Is this control account machinery (sign in, register, SSO provider)?"""
    probe = re.sub(r"\s+", " ", str(label or "")).strip().casefold()
    if not probe:
        return False
    if any(word in probe for word in ACCOUNT_ACTION_WORDS):
        return True
    return probe in {
        "google", "microsoft", "microsoft sso", "linkedin", "apple",
        "facebook", "okta", "sso", "single sign-on", "single sign on",
    }


#: A CLICK THAT SENDS THE APPLICATION, whatever else its label says.
#:
#: MailerMen's only submit reads "Create account and send application": the
#: account is a side effect of applying. "create account" made it a decoy, so
#: the page was read as a registration wall, the extractor dropped every field
#: and the button itself was refused. Derived from SUBMIT_WORDS -- the phrases
#: that name the application -- so there is still one vocabulary. "Sign in to
#: apply" is not in it: that opens an application, it does not send one.
_APPLICATION_NOUNS: tuple[str, ...] = (
    "application", "candidature", "candidatura", "bewerbung", "sollicitatie",
    "solicitud", "aplicacion", "aplicación", "aplikac", "resume", " cv",
)
APPLICATION_SEND_WORDS: tuple[str, ...] = tuple(
    word for word in SUBMIT_WORDS
    if any(noun in f" {word}" for noun in _APPLICATION_NOUNS)
)
_SENDS_APPLICATION_RX = re.compile(
    rf"\b(?:{_alternation(APPLICATION_SEND_WORDS)})\b", re.I
)


def application_send_alternation() -> str:
    """Substring alternation: a label containing one sends the application."""
    return _alternation(APPLICATION_SEND_WORDS)


def sends_application(label: str) -> bool:
    """Does pressing this send the application, even if it also makes an account?"""
    return bool(_SENDS_APPLICATION_RX.search(re.sub(r"\s+", " ", str(label or ""))))


#: The careers portal's own lists. The supervisor answered "Álláslehetőségek"
#: (ALDI's "job opportunities" tab), "NÉZD MEG ÁLLÁSAINKAT", "Oportunidades"
#: and "Karriere" as the way into ONE application: each left the posting for
#: the list of all jobs and the run looped there (user, 2026-10-15).
JOB_LISTING_WORDS: tuple[str, ...] = (
    "jobs", "all jobs", "our jobs", "view other jobs", "see other jobs", "view more jobs", "other jobs", "see jobs", "view jobs", "see all jobs", "job openings",
    "open positions", "open roles", "job offers", "job opportunities", "opportunities",
    "careers", "career", "career site", "careers home", "vacancies", "current vacancies",
    "stellenangebote", "offene stellen", "stellenbörse", "stellenborse", "karriere", "jobbörse",
    "vacatures", "werken bij", "offres d'emploi", "nos offres", "carrières", "carrieres",
    "offerte di lavoro", "lavora con noi", "posizioni aperte", "ofertas de empleo", "empleo",
    "trabaja con nosotros", "oportunidades", "ofertas de emprego", "vagas", "carreiras",
    "oferty pracy", "kariera", "pracovní nabídky", "pracovni nabidky", "volná místa", "volna mista",
    "álláslehetőségek", "allaslehetosegek", "állásaink", "allasaink", "nézd meg állásainkat",
    "nezd meg allasainkat", "karrier", "ledige stillinger", "lediga jobb", "lediga tjänster",
    "avoimet työpaikat", "avoimet tyopaikat", "kariyer", "iş ilanları", "is ilanlari", "açık pozisyonlar",
)


def is_job_listing(label: str) -> bool:
    """A link to the portal's list of jobs, with no apply word of its own."""
    probe = re.sub(r"\s+", " ", str(label or "")).strip().casefold().strip(" .!→>»")
    if not probe or re.search(r"(?i)apply|bewerb|sollicit|postul|candidat|aplikuj|jelentkez|basvur|başvur|ansøg|ansok|ansök", probe):
        return False
    return any(re.fullmatch(r"(?:" + re.escape(w) + r")", probe) or (len(w) > 6 and w in probe)
               for w in JOB_LISTING_WORDS)


def is_decoy(label: str) -> bool:
    probe = re.sub(r"\s+", " ", str(label or "")).strip().casefold()
    # Asked before the send exemption: nothing that signs the applicant out is
    # worth clicking, whatever else its label claims.
    if is_session_exit(probe) or is_resend_code(probe):
        return True
    # THE SITE'S HELP PAGE, as a WHOLE label only: "Application Support
    # Engineer" is a job. Kuehne+Nagel's footer link won while the advert's
    # own Apply Now was still drawing, and a talent-pool form was filled.
    if re.fullmatch(r"(?:application|applicant|candidate)s?\s+(?:support|help|faqs?|tips)|bewerbungstipps|faqs?", probe):
        return True
    if is_third_party_apply(probe):
        return True
    # THE PORTAL'S OWN NAVIGATION, as a whole label: Compugen's (Salesforce
    # fRecruit) side menu "My Application" was pressed as the advert's Apply
    # and the run looped on the applicant dashboard (2026-12-21).
    if re.fullmatch(r"(?:my|mein[e]?|mes|mis|mijn)\s+(?:applications?|details|history|profile|account|dashboard|"
                    r"bewerbung(?:en)?|profil|candidatures?|solicitudes|sollicitaties)", probe):
        return True
    # A HELP PAGE IS ABOUT APPLYING, it is not the application: UC San Diego's
    # menu "Application Tutorials" was pressed four times (2026-12-25).
    if re.fullmatch(r"(?:how to apply|(?:application|applying|applicant) (?:tutorials?|help|guide(?:lines)?|tips|faqs?|instructions?|support)|"
                    r"applications? in progress|check my status)", probe):
        return True
    if sends_application(probe):
        return False
    # "Apply now via Sign Up" (Glanbia) is the way in through the portal's
    # own account: the account flow takes it from there.
    if is_apply_entry(probe):
        return False
    return any(word in probe for word in DECOY_ACTION_WORDS)


#: "APPLY WITH <SOMEONE ELSE>" IS NOT THE WAY INTO THIS APPLICATION.
#:
#: A SmartRecruiters OneClick page shows the finished application - name,
#: e-mail, phone, resume, Next - and above it two shortcuts that offer to
#: autocomplete it from a job board account: "Apply With Indeed" and "Apply
#: with SEEK".  Both leave the employer's site for a third-party login wall.
#:
#: The old veto was a list of provider names, and it had "indeed" and
#: "linkedin" in it but not "seek", so a live run pressed "Apply with SEEK",
#: landed on login.seek.com and lost the application.  Naming providers cannot
#: work: there is always one more board.  The SHAPE is the signal -- an apply
#: verb, then a preposition, then somebody else's name.
#:
#: The exceptions below are the routes that lead to a form we can actually
#: fill, and they are the reason this is a regex and not a blanket ban on the
#: word "with": "Apply with e-mail" beside "Apply with LinkedIn" is the good
#: one, and Workday's "Autofill with Resume" uses the applicant's own file.
_THIRD_PARTY_APPLY_VERBS = (
    r"apply|applying|autofill|auto-fill|prefill|pre-fill|import|fill"
    r"|continue|proceed|sign\s?in|sign\s?up|log\s?in|register|connect"
    # Same shape in the languages this engine already speaks.
    r"|bewerben|bewerbung|weiter|anmelden|registrieren"
    r"|postuler|candidature|continuer|se\s+connecter"
    r"|candidati|candidarsi|continua|accedi"
    r"|solliciteren|solliciteer|doorgaan|inloggen"
    r"|solicitar|postular|continuar|iniciar\s+sesi[oó]n"
    r"|candidatar|aplikuj|ans[oö]k|s[oø]k|ans[oø]g|hae|jatka"
    r"|ba[sş]vur|devam|giri[sş]\s+yap"
)

#: What may legitimately follow the preposition.  Anything else is a vendor.
_OWN_CHANNEL_WORDS = (
    r"e-?mail|mail|e-?posta|correo|courriel|posta"
    r"|guest|gast|invitado|convidado|misafir"
    r"|manual(?:ly|e|mente)?|direct(?:ly|e|amente)?|form(?:ular)?"
    r"|resume|r[ée]sum[ée]|cv|curriculum|lebenslauf|[oö]zge[cç]mi[sş]"
    r"|profil(?:e|im)?|account\s+details|my\s+(?:details|information|profile)"
    r"|without"
)

_THIRD_PARTY_APPLY_RE = re.compile(
    r"\b(?:" + _THIRD_PARTY_APPLY_VERBS + r")\b"
    r"[^a-z0-9]{0,12}"
    r"\b(?:with|using|via|through|w/|mit|avec|con|com|met|med|z|za|ile|przez)\b"
    # "Apply with your CV" is the same route as "Apply with CV", so a
    # determiner in front of an own-channel word must not turn it into a vendor.
    r"\s+(?!(?:(?:your|my|our|the|a|an|this|ihr(?:em|er|e)?|mein(?:em|er|e)?"
    r"|votre|mon|ma|mio|mia|su|seu|sua|uw|jouw|kendi)\s+)?"
    r"(?:" + _OWN_CHANNEL_WORDS + r")\b)"
    r"[a-z0-9][\w.\- ]{1,30}",
    re.I,
)


_OWN_CHANNEL_TAIL_RE = re.compile(
    r"\s+(?:with|using|via|mit|avec|con|com|met|med|ile)\s+"
    r"(?:(?:your|my|the|a|an|ihr(?:em|er|e)?|mein(?:em|er|e)?|votre|mon|ma|su|seu|sua|uw|jouw|kendi)\s+)?"
    r"(?:" + _OWN_CHANNEL_WORDS + r")\b.*$",
    re.I,
)


#: "Apply now via Sign Up »" / "Apply by registering": the portal's own
#: account is the channel, not a third party.
_SIGNUP_TAIL_RE = re.compile(
    r"\s+(?:via|by|and|through|with)\s+(?:sign(?:ing)?[\s-]?up|register(?:ing)?|registration|"
    r"creat(?:e|ing)\s+(?:an\s+|your\s+)?account)\b.*$",
    re.I,
)


def is_third_party_apply(label: str) -> bool:
    """Does this control hand the applicant to somebody else's login?

    True for "Apply with SEEK", "Apply With Indeed", "Continue with Google",
    "Bewerben mit LinkedIn", "Autofill with Xing".  False for "Apply with
    e-mail", "Apply manually", "Autofill with Resume", and for a bare "Apply".
    """
    probe = re.sub(r"\s+", " ", str(label or "")).strip()
    if not probe or len(probe) > 120:
        return False
    # THE VENDOR IS THE LOGO. Oracle's "Apply with [Indeed logo]" reads as
    # "Apply with": nothing after the preposition, so no vendor word to see,
    # and the run went to Indeed's login and on to Apple ID.
    if _VENDOR_IS_LOGO_RE.fullmatch(probe):
        return True
    return bool(_THIRD_PARTY_APPLY_RE.search(probe))


_VENDOR_IS_LOGO_RE = re.compile(
    r"(?:" + _THIRD_PARTY_APPLY_VERBS + r")[^a-z0-9]{0,4}"
    r"(?:with|using|via|through|mit|avec|con|com|met|med|ile)\W*",
    re.I,
)


def completed_state_alternation() -> str:
    """Word-bounded by the consumer: see COMPLETED_STATE_WORDS."""
    return _alternation(COMPLETED_STATE_WORDS)


def completed_state_regexes() -> tuple[str, ...]:
    """Anchored patterns for matchers that take an exclude tuple."""
    return tuple(
        r"\b" + re.escape(word).replace(r"\ ", r"\s+") + r"\b"
        for word in sorted(set(COMPLETED_STATE_WORDS))
    )


def is_completed_state(label: str) -> bool:
    """Does this text report a finished action rather than offer one?"""
    probe = re.sub(r"\s+", " ", str(label or "")).strip()
    if not probe:
        return False
    pattern = r"\b(?:" + completed_state_alternation() + r")\b"
    return bool(re.search(pattern, probe, re.I))


def non_application_alternation() -> str:
    """Substring alternation: a veto, so a partial hit is enough."""
    return _alternation(NON_APPLICATION_WORDS)


def non_application_regexes() -> tuple[str, ...]:
    """WHOLE-WORD patterns for matchers that take an exclude tuple.

    Unlike DECOY_ACTION_WORDS, which are phrases and safe as substrings, these
    are single words -- and short ones. "ara" is Turkish for search and sits
    inside "separate"; "sok" sits inside a dozen Scandinavian words. A veto
    that fires on a fragment would refuse real buttons.
    """
    return tuple(
        r"\b" + re.escape(word).replace(r"\ ", r"\s+") + r"\b"
        for word in sorted(set(NON_APPLICATION_WORDS))
    )


_POSTING_CARD_RX = re.compile(
    r"^(?!\W*(?:apply|start|quick|easy)\b).*\w\W+(?:apply by|apply before|closing date|application deadline|closes(?: on)?)\b\W*"
    r"(?:\d{1,4}\b|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b)"
)


def is_non_application(label: str) -> bool:
    probe = re.sub(r"\s+", " ", str(label or "")).strip().casefold()
    # A whole posting card ("Product Manager ... Full-time Apply by: January
    # 20") is another job, not a way into this one: a system administrator's
    # run opened a butcher's posting through it (Jobhound, 2026-12-25).
    if _POSTING_CARD_RX.search(probe):
        return True
    return any(
        re.search(r"\b" + re.escape(word) + r"\b", probe)
        for word in NON_APPLICATION_WORDS
    )


def final_alternation() -> str:
    """Strict submits plus the ambiguous finals, for last-click ranking."""
    return _alternation(SUBMIT_WORDS + WEAK_FINAL_WORDS)


def next_pattern() -> re.Pattern[str]:
    """Whole-label match: a button whose text IS a next word."""
    return re.compile(rf"^(?:{next_alternation()})$", re.I)


def submit_pattern() -> re.Pattern[str]:
    return re.compile(rf"^(?:{submit_alternation()})$", re.I)


def next_regexes() -> tuple[str, ...]:
    """Anchored patterns, one per word, for matchers that take a tuple."""
    return tuple(
        rf"^{re.escape(word).replace(chr(92) + ' ', chr(92) + 's+')}$"
        for word in sorted(set(NEXT_WORDS))
    )


def unecho(label: str) -> str:
    """One copy of a label that says itself twice.

    Oracle Candidate Experience renders its Next button as a visible "NEXT"
    beside a screen-reader "Next", and innerText returns both: "NEXT Next".
    Every whole-label matcher here is anchored, so the page's Next was not a
    Next -- and, being type=submit inside a form, it was taken for the FINAL
    Submit: a pre-submit ceremony, a checkpoint that restarted the whole
    application, and half a minute lost on one button.
    """
    probe = re.sub(r"\s+", " ", str(label or "")).strip()
    # "Absenden *" (FERCHAU) and "Weiter →": decoration, not the caption.
    probe = re.sub(r"^[<‹«←*✱\s]+|[>›»→*✱\s]+$", "", probe)
    # "Send!" (Thinkproject): the exclamation is tone, not the caption.
    probe = re.sub(r"[!.…]+$", "", probe).strip()
    if len(probe) > 200:
        return probe
    match = re.fullmatch(r"(.+?)(?: \1)+", probe, re.I)
    return match.group(1) if match else probe


def _bilingual_halves(label: str) -> list[str]:
    """ "Register/Registre", "Submit / Soumettre": each half is the caption.

    Canadian portals (Compugen, Salesforce fRecruit) print every button in
    English and French; no anchored matcher accepted the pair (2026-11-18).
    """
    probe = unecho(label)
    parts = [p.strip() for p in re.split(r"\s*/\s*", probe)]
    if len(parts) == 2 and all(1 < len(p) <= 40 for p in parts):
        return parts
    return []


def is_next(label: str) -> bool:
    return bool(next_pattern().fullmatch(unecho(label))) or any(
        next_pattern().fullmatch(part) for part in _bilingual_halves(label))


def is_submit(label: str) -> bool:
    return bool(submit_pattern().fullmatch(unecho(label))) or sends_application(label) or any(
        submit_pattern().fullmatch(part) for part in _bilingual_halves(label))


def apply_entry_alternation() -> str:
    """Whole-label alternation for the controls that OPEN an application."""
    return _alternation(APPLY_ENTRY_WORDS)


def apply_stem_alternation() -> str:
    """Substring alternation of apply-shaped stems, for a second-chance look."""
    return _alternation(APPLY_STEM_WORDS)


def is_apply_entry(label: str) -> bool:
    """Is this whole label one of the known ways into an application?"""
    probe = re.sub(r"[\s ]+", " ", str(label or "")).strip().casefold()
    # A screen-reader note is not part of the name: BNP's "APPLY (OPENS IN
    # A NEW TAB)" was no entry word, and the job was dropped as having none.
    probe = re.sub(r"\s*\((?:opens?|öffnet|ouvre|abre|se abre|apre)\b[^)]*\)\s*$", "", probe)
    probe = probe.strip(" .!→>»")
    probe = re.sub(r"\s+\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\.?$", "", probe)
    if not probe:
        return False
    if is_third_party_apply(probe):
        return False
    words = {word.casefold() for word in APPLY_ENTRY_WORDS}
    if probe in words:
        return True
    # "Bewerben mit CV" (Michael Page) is "Bewerben" through the applicant's
    # own channel. Vendors were refused above, so the tail can only be CV,
    # e-mail, manual or guest -- and the entry word before it still decides.
    probe = _SIGNUP_TAIL_RE.sub("", probe).strip(" .!→>»")
    if probe in words:
        return True
    return _OWN_CHANNEL_TAIL_RE.sub("", probe) in words


#: A WAY OUT OF THE SESSION IS NEVER A WAY THROUGH THE APPLICATION.
#:
#: Supermicro's SuccessFactors profile page carries "Sign Out" in its header
#: and almost nothing else the action vocabulary recognises. The label was in
#: no list at all -- not a decoy, not furniture, not account machinery -- so
#: every matcher treated it as an ordinary clickable: the post-form action
#: scan offered it and the AI observer handed it to the model as a plain
#: action. Measured on a live run: the URL after that click was
#: ``career?...loginFlowRequired=true&showLogOutMsg=true``, the account gate
#: signed back in, the form restarted from step 1 and the loop ran again.
#:
#: This is stronger than a decoy. A decoy is refused everywhere EXCEPT on an
#: account wall, where sign-in words are the only way forward. Signing OUT is
#: wrong on every page there is, wall included -- it destroys the session the
#: application lives in. So it is its own vocabulary and its own predicate,
#: and no phase may opt out of it.
#:
#: Word-bounded at every consumer: "sair" sits inside nothing useful, but
#: "esci" sits inside "crescita" and a veto that fires on a fragment would
#: refuse real buttons.
SESSION_EXIT_WORDS: tuple[str, ...] = (
    # English
    "sign out", "signout", "sign-out", "log out", "logout", "log-out",
    "log off", "logoff", "end session", "close session",
    # German
    "abmelden", "abmeldung", "ausloggen",
    # French
    "déconnexion", "deconnexion", "se déconnecter", "se deconnecter",
    "fermer la session",
    # Dutch
    "uitloggen", "afmelden", "log uit",
    # Italian
    "esci", "disconnetti", "disconnettersi",
    # Spanish
    "cerrar sesión", "cerrar sesion", "salir", "desconectar",
    # Portuguese
    "sair", "terminar sessão", "terminar sessao", "encerrar sessão",
    "encerrar sessao",
    # Polish / Czech / Slovak
    "wyloguj", "wyloguj się", "wyloguj sie", "wylogowanie",
    "odhlásit", "odhlasit", "odhlásit se", "odhlasit se", "odhlásiť",
    "odhlasit sa",
    # Hungarian / Romanian
    "kijelentkezés", "kijelentkezes", "kijelentkezik",
    "deconectare", "deconectează-te", "deconecteaza-te",
    # Nordics / Baltics / Finnish
    "logga ut", "logg ut", "logg av", "log ud", "kirjaudu ulos",
    "uloskirjautuminen", "logi välja", "logi valja", "atsijungti",
    # Greek / Bulgarian / Russian / Ukrainian
    "αποσύνδεση", "изход", "излез", "выйти", "выход", "вийти",
    # Croatian / Serbian / Slovenian
    "odjava", "odjavi se", "odjavite se",
    # Turkish
    "çıkış", "cikis", "çıkış yap", "cikis yap", "oturumu kapat",
    "oturumu sonlandır", "oturumu sonlandir", "hesaptan çık", "hesaptan cik",
    # UNDOING AN APPLICATION IS NEVER A WAY FORWARD (2026-10-25): Dayforce's
    # footer link "Delete application" was taken for Next three times on BAI
    # Communications; only the missing confirmation number stopped it.
    "delete application", "delete my application", "delete your application",
    "withdraw application", "withdraw my application", "withdraw your application",
    "withdraw", "cancel application", "cancel my application",
    "delete account", "delete my account", "delete profile", "delete my profile",
    "bewerbung zurückziehen", "bewerbung zuruckziehen", "bewerbung löschen",
    "bewerbung loschen", "konto löschen", "konto loschen",
    "retirer ma candidature", "supprimer ma candidature", "supprimer mon compte",
    "ritira candidatura", "elimina candidatura", "retirar candidatura",
    "eliminar candidatura", "sollicitatie intrekken", "wycofaj aplikację",
    "başvuruyu geri çek", "basvuruyu geri cek", "başvuruyu sil", "basvuruyu sil",
)


def session_exit_alternation() -> str:
    """Alternation for injected scans. Consumers wrap it in ``\\b(?:...)\\b``."""
    return _alternation(SESSION_EXIT_WORDS)


def session_exit_regexes() -> tuple[str, ...]:
    """WHOLE-WORD patterns for matchers that take an exclude tuple."""
    return tuple(
        r"\b" + re.escape(word).replace(r"\ ", r"\s+") + r"\b"
        for word in sorted(set(SESSION_EXIT_WORDS))
    )


def is_session_exit(label: str) -> bool:
    """Does pressing this end the session the application lives in?

    True for "Sign Out", "Abmelden", "Çıkış Yap", "Cerrar sesión". False for
    "Sign in", which is account machinery and, on a wall, the only way in.
    """
    probe = re.sub(r"\s+", " ", str(label or "")).strip().casefold()
    if not probe:
        return False
    return bool(re.search(r"\b(?:" + session_exit_alternation() + r")\b", probe, re.I))
