from __future__ import annotations
from .probe.vendor_frames import app_frames

import re
from dataclasses import dataclass, field
from typing import Iterable

from playwright.sync_api import Page

from .dom_utils import page_text
from .utils import normalize_text
from ... import obs


@dataclass(slots=True)
class SuccessEvidence:
    score: int = 0
    confirmed: bool = False
    probable: bool = False
    reasons: list[str] = field(default_factory=list)
    confirmation: str = ""


class SubmissionSuccessDetector:
    """Multi-signal post-submit success detection.

    A single literal phrase is too fragile for European ATS pages.  This class
    combines strong confirmation text, URL/title transitions, confirmation IDs
    and the disappearance of the application form.  Visible validation/server
    errors subtract from the score so a generic "thank you" footer cannot create
    a false positive.
    """

    STRONG_TEXT = tuple(
        normalize_text(x)
        for x in (
            # Google Careers lands on its dashboard: "<title> Updated 1 second
            # ago Submitted" -- only a just-sent application reads that fresh.
            "second ago submitted", "seconds ago submitted",
            # Phenom's last page (Disney, 2026-12-25): "Thanks <name>! We have all
            # of the information we need." and only "Back to Careers Home".
            "we have all of the information we need",

            # CV/resume-centric confirmations.
            #
            # Skeeled answers a finished application with "CV SUBMITTED / Your
            # CV has been submitted" at .../message?messageKey=applySuccessfully.
            # Every phrase below was application-centric, so that page scored
            # only the +65 URL signal against a confirmation threshold of 85:
            # a genuinely submitted application was never recognised and the
            # engine kept working on a page that no longer had a form.
            "cv submitted",
            "cv has been submitted",
            "we have received your cv",
            "your cv was submitted",
            "cv received",
            "resume submitted",
            "resume has been submitted",
            "we have received your resume",
            "cv envoye",
            "cv ontvangen",
            "cv inviato",
            "lebenslauf erhalten",
            "cv gonderildi",
            "basvurunuz alinmistir",
            "basvurunuz gonderildi",
            # English. Measured gaps: a careers-page confirmation reading
            # "Thank you for your application! Your application was
            # successfully submitted" scored ZERO, because the list held
            # "thank you for applying" and "application successfully
            # submitted" - neither survives the wording actually used. The
            # engine then hunted for a Submit button on a page that had none
            # and stopped for manual help on a finished application.
            "thank you for your application",
            "thanks for your application",
            "application was successfully submitted",
            "application has been successfully submitted",
            "successfully submitted",
            "we received your application",
            "application sent successfully",
            "application successfully completed",
            "application successfully sent",
            "your application is complete",
            "thank you for applying",
            "thanks for applying",
            "application submitted",
            "application received",
            "application successfully submitted",
            "we have received your application",
            "your application has been sent",
            "your application has been received",
            "your application was submitted",
            # Bending Spoons: "All done! Keep an eye on your email to see what
            # comes next." after the e-mailed code (2026-11-09).
            "keep an eye on your email to see what comes next",
            # Cpl (Salesforce perFORM): "Thank you! Your response has been submitted."
            "your response has been submitted",
            # Teamdash embedded form (Insly, 2026-11-27): "Thank you! Your
            # details have been sent!" inside the iframe; the sent form was
            # left as "no Apply/Next button".
            "your details have been sent",
            # SuccessFactors' new wizard (Hiab): a "Success" dialog says "Your
            # application for <title> has been submitted. Additionally, your
            # profile has been updated" -- the title splits every phrase above
            # and the sent application stopped as "no button" (2026-11-17).
            "additionally your profile has been updated with this information",
            # An explicit acknowledgement of receipt is a confirmation, even
            # when the page immediately asks for more. jobposting.pro answers
            # a finished application with "We acknowledge receipt of your
            # application and thank you for your interest", then renders an
            # optional profile form underneath it. That scored 75 against a
            # threshold of 85 -- weak thanks plus a reference number -- so a
            # submitted application was captured as submit_unconfirmed.
            # Elementor form widgets (BlueIT, 2026-10-08) answer with their
            # default "Your submission was successful." and RESET every box;
            # the emptied form was read as a server rejection and refilled
            # for a second Submit.
            "your submission was successful",
            "the form was sent successfully",
            "thank you for your submission",
            "acknowledge receipt of your application",
            "receipt of your application",
            # Noesis (2026-10-06): "Registration completed! ... You will
            # receive a confirmation email with the details of your
            # candidacy" under an optional "Create your password" dialog, and
            # "You are already applied for this job" beside it. Its password
            # fields were read as the next step and the run stopped manual.
            "details of your candidacy",
            "you have confirmed your job application",
            "already applied for this job",
            "you are already applied",
            # Teamtailor (tr) re-renders the form after the send with "Bu is
            # icin zaten basvurdunuz"; read as a rejection, the page agent
            # refilled it (Ticimax, 2026-11-22).
            "zaten basvurdunuz",
            "you have already applied for this job",
            # Taleo lands on "My Jobs" after the send: "Positions to which you
            # have applied: System Admin, Level 2" (Crane NXT went unrecognised).
            "positions to which you have applied",
            "accusons reception de votre candidature",
            "accuse de reception de votre candidature",
            "eingang ihrer bewerbung",
            "basvurunuzu aldik",
            # Measured on live confirmation screens that scored ZERO before:
            # join.com renders "You've applied to <Company>." above a bare
            # "Application sent", and normalize_text turns an apostrophe into a
            # space - so every "we've/you've" wording missed the list entirely.
            "you ve applied to",
            "you have applied to",
            "you ve successfully applied",
            "application sent",
            "we ve received your application",
            "we ve got your application",
            "we ve received your candidature",
            # German
            "vielen dank fur ihre bewerbung",
            "vielen dank fur deine bewerbung",
            "danke fur ihre bewerbung",
            "ihre bewerbung ist eingegangen",
            "ihre bewerbung wurde erfolgreich ubermittelt",
            "bewerbung erfolgreich gesendet",
            "bewerbung erfolgreich eingereicht",
            "bewerbung wurde eingereicht",
            "wir haben ihre bewerbung erhalten",
            # Personio (LeitWerk): "Wir freuen uns uber Ihr Vertrauen und werden Ihre
            # Bewerbung mit groser Sorgfalt prufen."
            "werden ihre bewerbung mit grosser sorgfalt prufen",
            "werden ihre bewerbung mit groer sorgfalt prufen",
            "wir freuen uns uber ihr vertrauen und werden ihre bewerbung",
            # Personio (MobiLab, en): "Thank you for your interest in one of our
            # positions! We will be getting in touch soon."
            "thank you for your interest in one of our positions",
            "we will be getting in touch soon",
            # HRworks (HEM): "Wir haben Ihre Bewerbungsdaten erhalten ... vielen Dank
            # fur die Ubersendung Ihrer Bewerbungsunterlagen".
            "wir haben ihre bewerbungsdaten erhalten",
            "ubersendung ihrer bewerbungsunterlagen",
            # rexx (Hamburg Port Authority): "Du hast deine Daten erfolgreich hochgeladen".
            "daten erfolgreich hochgeladen",
            "deine daten erfolgreich",
            # join.com in German: "Bewerbung gesendet / Du hast dich bei <Firma>
            # beworben." Three submitted applications on 2026-09-13 scored 65
            # on the /apply/success URL alone, were stored LOCAL_UNCONFIRMED
            # and stayed eligible for a second send.
            "bewerbung gesendet",
            "bewerbung versendet",
            "bewerbung abgeschickt",
            "bewerbung ubermittelt",
            # Dutch
            "bedankt voor uw sollicitatie",
            "bedankt voor je sollicitatie",
            "sollicitatie verzonden",
            "sollicitatie ontvangen",
            "wij hebben uw sollicitatie ontvangen",
            # French
            "merci pour votre candidature",
            "candidature envoyee",
            "candidature recue",
            "nous avons bien recu votre candidature",
            # Italian
            "grazie per la candidatura",
            "candidatura inviata",
            "candidatura ricevuta",
            "abbiamo ricevuto la tua candidatura",
            # Spanish
            "gracias por tu solicitud",
            "gracias por su solicitud",
            "solicitud enviada",
            "solicitud recibida",
            "hemos recibido tu solicitud",
            # Portuguese
            "obrigado pela candidatura",
            "obrigada pela candidatura",
            "candidatura enviada",
            "candidatura recebida",
            "cadastrou com sucesso para esta oferta",
            "ja esta inscrito nesta oferta",
            "candidatura submetida",
            # Polish
            "dziekujemy za aplikacje",
            "aplikacja wyslana",
            "aplikacja otrzymana",
            # Czech
            "dekujeme za vas zajem",
            "dekujeme za prihlasku",
            "prihlaska byla odeslana",
            # Danish
            "tak for din ansogning",
            "ansogning modtaget",
            "din ansogning er sendt",
            # Swedish
            "tack for din ansokan",
            "ansokan mottagen",
            "din ansokan har skickats",
            # Norwegian
            "takk for soknaden",
            "soknad mottatt",
            "soknaden er sendt",
            # Finnish
            "kiitos hakemuksestasi",
            "hakemus vastaanotettu",
            "hakemus lahetetty",
            # Estonian
            "taname kandideerimast",
            "avaldus on saadetud",
            # Teamdash confirms in Estonian with wording the two entries above
            # do not cover: "Aitah! Oleme sinu kandidatuuri katte saanud."
            "kandidatuuri katte saanud",
            "oleme sinu kandidatuuri",
            "taname sind kandideerimast",
            # Latvian
            "paldies par pieteikumu",
            "pieteikums ir nosutits",
            # Lithuanian
            "aciu uz paraiska",
            "paraiska pateikta",
            # Languages the night runs met with no entry (user, 2026-10-15:
            # "farklı dillerdeki submit sonrası açıklamaları tanıyamıyor").
            # Croatian / Serbian / Slovenian / Bosnian
            "hvala na prijavi", "hvala na vasoj prijavi", "prijava je poslana",
            "uspjesna prijava", "uspjesno je zaprimljena", "uspesna prijava", "uspesno je primljena",
            "prijava je uspjesno poslana", "vasa prijava je zaprimljena",
            "prijava je zaprimljena", "prijava je uspesno poslata", "prijava je oddana",
            "hvala za prijavo", "vasa prijava je bila uspesno oddana",
            # Hungarian
            "koszonjuk jelentkezeset", "koszonjuk a jelentkezest", "jelentkezeset sikeresen",
            "jelentkezesed sikeresen", "sikeres jelentkezes", "megkaptuk jelentkezeset",
            # Romanian
            "va multumim pentru aplicare", "multumim pentru aplicare", "aplicarea a fost trimisa",
            "candidatura a fost trimisa", "aplicatia ta a fost trimisa", "am primit aplicatia",
            # Slovak / Czech
            "dakujeme za prihlasku", "dakujeme za vas zaujem", "vasa ziadost bola odoslana",
            "vase odpoved byla odeslana", "dekujeme za odeslani", "reakce byla odeslana", "formular byl uspesne odeslan", "formular byl odeslan",
            # Polish
            "dziekujemy za przeslanie aplikacji", "twoja aplikacja zostala wyslana",
            "dziekujemy za zgloszenie", "aplikacja zostala wyslana", "zgloszenie zostalo wyslane",
            "dziekujemy za aplikowanie",
            # Spanish / Portuguese
            "tu candidatura ha sido enviada", "hemos recibido tu candidatura", "gracias por tu candidatura",
            "gracias por postularte", "inscripcion realizada", "su candidatura ha sido enviada",
            "a sua candidatura foi submetida", "recebemos a sua candidatura", "candidatura submetida com sucesso",
            # Italian
            "grazie per esserti candidato", "grazie per esserti candidata", "la tua candidatura e stata inviata",
            "candidatura inviata con successo", "abbiamo ricevuto la sua candidatura",
            # French
            "votre candidature a bien ete envoyee", "votre candidature a bien ete transmise",
            "votre candidature a bien ete enregistree", "votre candidature a ete envoyee",
            "merci d avoir postule", "merci pour votre postulation",
            # Dutch
            "je sollicitatie is verstuurd", "uw sollicitatie is verzonden", "je sollicitatie is ontvangen",
            "bedankt voor het solliciteren",
            # German
            "ihre bewerbung wurde versendet", "erfolgreich beworben", "deine bewerbung ist bei uns eingegangen",
            "wir haben deine bewerbung erhalten", "ihre bewerbung wurde erfolgreich versendet",
            "bewerbung erfolgreich abgeschickt", "vielen dank fur ihr interesse und ihre bewerbung",
            # Nordic
            "tak for din ansoegning", "vi har modtaget din ansogning", "tack for din ansokan",
            "vi har tagit emot din ansokan", "takk for din soknad", "vi har mottatt soknaden din",
            # rexx (q.beyond Riga): "The application submission is complete!"
            "application submission is complete", "submission is complete",
            "bewerbung ist abgeschlossen", "bewerbung wurde erfolgreich abgeschlossen",
            "ubermittlung ihrer bewerbung ist abgeschlossen",
            # English
            "your application has been submitted", "we have successfully received your application",
            "your application was successfully sent", "application complete", "thanks for submitting your application",
        )
    )


    WEAK_TEXT = tuple(
        normalize_text(x)
        for x in (
            "thank you", "thanks", "vielen dank", "danke", "merci", "grazie",
            "bedankt", "gracias", "obrigado", "obrigada", "dziekujemy", "dekujeme",
            "tak for", "tack for", "takk for", "kiitos", "paldies", "aciu",
        )
    )

    POST_SUBMIT_REVIEW_TEXT = tuple(
        normalize_text(x)
        for x in (
            "we will review your application",
            "we'll review your application",
            "we will review your documents",
            "we will check your application",
            "we will get back to you",
            "get back to you as soon as possible",
            "your application is now under review",
            "wir werden ihre bewerbung prufen",
            "nous examinerons votre candidature",
            "esamineremo la tua candidatura",
            "revisaremos tu solicitud",
            "wij zullen uw sollicitatie beoordelen",
        )
    )

    POST_SUBMIT_DESTINATION_TEXT = tuple(
        normalize_text(x)
        for x in (
            "check the current status of your application",
            "check your application status",
            "view application status",
            "create your own profile",
            "back to search",
            "return to job search",
            "return to jobs",
        )
    )

    TITLE_PATTERNS = tuple(
        normalize_text(x)
        for x in (
            "application submitted",
            "application received",
            "thank you",
            "bewerbung eingegangen",
            "bewerbung erfolgreich",
            "merci pour votre candidature",
            "grazie per la candidatura",
            "sollicitatie ontvangen",
            "solicitud enviada",
        )
    )

    URL_TOKENS = (
        "thank-you", "thankyou", "thanks", "submitted", "submission-success",
        "application-success", "application-complete", "confirmation", "success",
        "bewerbung-erfolgreich", "danke", "merci", "grazie",
        # talentlyft (Combis): /jobs/<slug>/applied
        "/applied",
    )

    ERROR_MARKERS = tuple(
        normalize_text(x)
        for x in (
            "please enter a valid answer",
            "please complete the required fields",
            "please fill in all required fields",
            "there was an error",
            "something went wrong",
            "submission failed",
            "could not submit",
            "bitte fullen sie alle pflichtfelder aus",
            "bitte korrigieren sie die markierten felder",
            "fehler beim senden",
            "une erreur est survenue",
            "si e verificato un errore",
            "se produjo un error",
            # SuccessFactors re-renders the collapsed profile under this line;
            # Dentsply and Epiroc were stored as sent on it (2026-12-22 audit).
            "please correct the errors below",
            "please complete the marked fields",
        )
    )

    #: THE SITE NAMES THE REFUSAL, OR WHAT IT TOOK WAS NOT AN APPLICATION.
    #: The audit of 5,213 stored successes (2026-12-22) found: Ashby "We
    #: couldn't submit your application ... thank you for your interest"
    #: (NEURA, Mistral), Phenom's /jtcthankyou "you have successfully joined
    #: our talent community" (BICS, Campari, MSD, Equinix), and Consort's
    #: "Verifiez votre adresse email" hold page whose mail was never opened.
    NOT_AN_APPLICATION_RE = re.compile(
        r"\bwe (?:couldn t|could not|were unable to) submit your application\b"
        r"|\bapplication (?:was )?not submitted\b"
        r"|\b(?:successfully )?joined (?:our|the) talent (?:community|network)\b"
        r"|\bthank you for joining our (?:talent )?(?:community|network)\b"
        r"|\byou re now part of our (?:talent )?community\b"
        r"|\bverifiez votre adresse e ?-?mail\b"
        # Atlassian's stand-in form while its ATS was down took a name and an
        # e-mail and was recorded as an application, twice (2026-12-28).
        r"|\b(?:e ?-?mail|notify|contact) you when applications (?:re ?-?)?open\b"
        r"|\bthen be able to return and submit your application\b"
    )

    LENGTH_REFUSAL_RE = re.compile(
        r"\b(?:must|may|should|can)\s?not (?:be (?:greater|longer|more) than|exceed) \d{2,5} characters\b")

    #: A THANKS THAT NAMES THE SUBMISSION, HOWEVER THE MIDDLE IS WORDED.
    #:
    #: Aplitrak answers a finished application with the whole form gone and
    #: one line: "Thank you for submitting your application." The literal list
    #: above holds "thank you for your application" and "thank you for
    #: applying", and that phrasing is neither. It scored 30 as a generic
    #: thanks against a threshold of 85, so a submitted application was
    #: recorded as unconfirmed and the LinkedIn card was never dismissed --
    #: the applicant sees the advert again tomorrow.
    #:
    #: A literal list is always one site behind. This is the shape instead:
    #: thanks, then a verb of having sent, then the word application. The
    #: sentence-ending guard keeps it from spanning "thank you for your
    #: interest. Please complete your application."
    STRONG_RE = re.compile(
        r"\b(?:thank you|thanks|vielen dank|danke|merci|grazie|bedankt|"
        r"gracias|obrigad[oa]|dziekujemy|tesekkur(?:ler|ederiz)?)\b"
        r"[^.!?;]{0,40}?"
        r"\b(?:submitting|submitted|sending|sent|completing|completed|"
        r"applying|applied|eingereicht|einreichung|einreichen|gesendet|"
        r"senden|abgesendet|envoye|envoi|envoyer|soumission|soumettre|"
        # whunt.es: "Gracias por enviarnos tu candidatura" -- the enclitic
        # form missed "enviar" at the word boundary and scored 30.
        r"inviato|invio|inviare|enviada|enviado|enviar|enviarnos|"
        r"verzonden|verzenden|verstuurd|versturen|"
        r"gonderdiginiz|gonderdigin|gonderilen|gonderimi)\b"
        r"[^.!?;]{0,40}?"
        r"\b(?:application|applications|bewerbung|candidature|candidatura|"
        r"solicitud|sollicitatie|basvuru(?:nuz|yu)?)\b",
        re.I,
    )

    #: THE SAME SENTENCE, EVERY AUXILIARY.
    #:
    #: STRONG_TEXT enumerates fully inflected sentences and STRONG_RE needs a
    #: word of thanks, so "Your application has been submitted!" -- the whole
    #: of accentgroupe.com's confirmation -- matched neither. It held
    #: "application submitted", "your application was submitted" and
    #: "application has been successfully submitted", and none of them is a
    #: substring of the one wording the site used. The page scored ZERO: the
    #: run waited, asked for a human, and the application it had genuinely
    #: sent was skipped by hand and stored as LOCAL_SKIPPED.
    SUBMITTED_RE = re.compile(
        r"\b(?:your|the|this)\s+(?:job\s+)?application\s+"
        # "Your application for Technical Support Specialist has been
        # submitted" (SuccessFactors' new wizard, Hiab 2026-11-17).
        r"(?:for\s+(?:(?!\b(?:before|after|until|unless|when|once|if|it|will|be)\b)[^.!?;\n]){2,90}?\s+(?=(?:has|have|had) been\b|was\b))?"
        r"(?:has been|have been|had been|was|were|is)\s+"
        r"(?:successfully\s+)?"
        r"(?:submitted|sent|received|registered|recorded|forwarded)\b"
        # d.vinci "Wir haben die Bewerbung erhalten", softgarden "die
        # Bewerbung ist bei uns erfolgreich eingegangen": both scored 30 and
        # the sent applications were stored as submit_unconfirmed.
        r"|\b(?:ihre|deine|eure|die) bewerbung (?:wurde|ist)\s+(?:bei uns\s+)?"
        r"(?:erfolgreich\s+)?"
        r"(?:gesendet|versendet|ubermittelt|eingegangen|eingereicht|abgeschickt)\b"
        r"|\bwir haben (?:ihre|deine|eure|die) (?:bewerbung|unterlagen)\s+"
        r"(?:erfolgreich\s+|vollstandig\s+)?(?:erhalten|empfangen)\b"
        r"|\bvotre candidature a (?:bien )?ete\s+"
        r"(?:envoyee|enregistree|transmise|recue)\b"
        r"|\b(?:je|uw|jouw) sollicitatie is\s+(?:succesvol\s+)?"
        r"(?:verzonden|verstuurd|ontvangen)\b"
        r"|\b(?:tu|su|sua) (?:solicitud|candidatura) (?:ha sido|fue|foi)\s+"
        r"(?:enviada|recibida|registrada|recebida|submetida)\b"
        r"|\bla tua candidatura e stata\s+(?:inviata|ricevuta|registrata)\b"
        r"|\b(?:du hast dich|sie haben sich)\s+(?:erfolgreich\s+)?bei\b[^.!?]{1,80}?\bbeworben\b"
        r"|\bbasvurunuz\s+(?:basariyla\s+)?"
        r"(?:gonderildi|gonderilmistir|alinmistir|alindi|iletildi|kaydedildi)\b",
        re.I,
    )

    FORM_SUBMITTED_RE = re.compile(
        r"\b(?:the|your|this) form (?:was|has been|is) "
        r"(?:successfully (?:submitted|sent)|(?:submitted|sent) successfully)\b"
        r"|\bform (?:submitted|sent) successfully\b"
        r"|\b(?:le|votre) formulaire a (?:bien )?ete (?:envoye|soumis)(?: avec succes)?\b",
        re.I,
    )

    #: AFTER A SUBMIT, "ALREADY APPLIED" MEANS THE APPLICATION EXISTS.
    #:
    #: Heidelberg (talentsconnect) answered a press of its "Bewerben" with
    #: "Sie haben sich bereits auf diese Position beworben"; the run read it as
    #: a validation error and kept pressing. Counted only after a submit, and
    #: not in a conditional ("if you have already applied, ...").
    ALREADY_APPLIED_RE = re.compile(
        r"\b(?:sie haben sich|du hast dich|ihr habt euch) bereits\s+"
        r"(?:(?:auf|fur|um) (?:diese|die|dieses|das|eine) (?:\w+ ){0,2})?beworben\b"
        r"|\byou (?:have |ve )?already (?:applied|submitted (?:an|your) application)\b"
        # Workday: "You applied for this job on October 5, 2026." + "View
        # Application" in place of Apply (Jabil). Noesis: "You are already
        # applied for this job".
        r"|\byou (?:have )?applied for this (?:job|position|role) on\b"
        r"|\byou are already applied\b"
        r"|\bwe (?:already )?(?:have|received) (?:already )?(?:an|your) application from you\b"
        r"|\bvous avez deja postule\b"
        r"|\b(?:u heeft|je hebt|jij hebt) al gesolliciteerd\b"
        r"|\bya (?:has|te has) (?:aplicado|postulado|enviado tu candidatura)\b"
        r"|\b(?:bu ilana|bu pozisyona|bu is ilanina) (?:zaten|daha once) basvur\w*",
        re.I,
    )

    #: A rule that shows up IN PLACE OF the form. rexx (q.beyond) answers a
    #: second visit with "Please note! Only one application per vacancy is
    #: possible." and no form; the run looked for an Apply button twice and
    #: asked the model. Only evidence where the page holds no form.
    ONE_APPLICATION_RULE_RE = re.compile(
        r"\bonly one application per (?:vacancy|position|job|posting|role)\b"
        r"|\byou can only apply once\b"
        r"|\bnur eine bewerbung (?:pro|je) (?:stelle|stellenangebot|ausschreibung)\b",
        re.I,
    )

    @classmethod
    def reports_existing_application(cls, text: str) -> bool:
        """The page says this applicant already has an application here."""
        normalized = normalize_text(text)
        for regex in (cls.ALREADY_APPLIED_RE, cls.ONE_APPLICATION_RULE_RE):
            for match in regex.finditer(normalized):
                if not cls.CONDITIONAL_PREFIX_RE.search(normalized[: match.start()]):
                    return True
        return False

    #: The same words describe what WILL happen. "Once your application has
    #: been submitted you will receive an email" is instructions, and it sits
    #: on plenty of forms that have not been sent yet.
    CONDITIONAL_PREFIX_RE = re.compile(
        r"\b(?:once|after|when|whenever|while|if|as soon as|before|until|"
        r"nachdem|wenn|sobald|bevor|apres|apres que|lorsque|una vez|"
        r"despues de|dopo|quando|nadat|zodra|voordat)\s*$",
        re.I,
    )

    CONFIRMATION_RE = re.compile(
        r"\b(?:confirmation|application|reference|bewerbung|referenz|candidature|solicitud)"
        r"\s*(?:(?:number|no\.?|nr\.?|id|numero|n°)\b\s*[:#-]?|[:#])"
        r"\s*([A-Z0-9][A-Z0-9_-]{5,})\b",
        re.I,
    )

    @classmethod
    def _reports_submitted(cls, normalized: str) -> bool:
        """A statement that the application went through -- not a promise."""
        for match in cls.SUBMITTED_RE.finditer(normalized):
            if cls.CONDITIONAL_PREFIX_RE.search(normalized[: match.start()]):
                continue
            return True
        return False

    #: A THANK-YOU THAT OPENS THE APPLICATION. Sparkasse's chat greets with
    #: "Thank you for applying! I'm Mia, and I'll guide you through this quick
    #: application ... are you ready to get started?": no name was given yet
    #: and the job was recorded as submitted (2026-12-12).
    OPENING_GREETING_RE = re.compile(
        r"\b(?:thank you for applying|thanks for applying|danke fur (?:deine|ihre) bewerbung|vielen dank fur (?:deine|ihre) bewerbung)\b"
        r"(?=.{0,500}?\b(?:guide you through (?:this|the|your) (?:\w+ ){0,2}application|ready to get started|ready to start|let s (?:get started|start with)|"
        r"start with your|bereit loszulegen|fuhre (?:dich|sie) durch)\b)",
        re.I | re.S,
    )

    PENDING_CONFIRM_RE = re.compile(
        r"\bdo you want to confirm your (?:job )?application\b"
        # Meta: "Before you submit your application, ... You can still apply" [Submit anyway]
        r"|\bbefore you submit your application\b.{0,900}\b(?:submit|send|apply) anyway\b", re.I | re.S)

    @staticmethod
    def _applied_today(text: str) -> bool:
        from datetime import date
        day = date.today()
        for found in re.finditer(r"(?i)\bapplied on:?\s+(\d{1,4})[/.-](\d{1,2})[/.-](\d{1,4})\b", str(text or "")):
            if sorted(int(part) for part in found.groups()) == sorted((day.year, day.month, day.day)):
                return True
        return False

    @classmethod
    def assess_text(
        cls,
        *,
        text: str,
        url: str = "",
        title: str = "",
        before_url: str = "",
        before_field_count: int = 0,
        after_field_count: int | None = None,
        submitted: bool = False,
        page_closed: bool = False,
        before_text: str = "",
    ) -> SuccessEvidence:
        normalized = cls.OPENING_GREETING_RE.sub(" ", normalize_text(text).replace("\u2019", "'").replace("'", " "))
        # Oracle (Wesco): "You already applied for this job ... Do you want to
        # confirm your job application?" [Remove] [Confirm] -- unsent until
        # Confirm is pressed, recorded as submitted (2026-12-12).
        if cls.PENDING_CONFIRM_RE.search(normalized):
            return SuccessEvidence()
        if cls.NOT_AN_APPLICATION_RE.search(normalized) and not (
            cls._reports_submitted(normalized) or cls.reports_existing_application(normalized)
        ):
            return SuccessEvidence(reasons=["not_an_application"])
        before_normalized = normalize_text(before_text) if before_text else ""
        ntitle = normalize_text(title)
        nurl = str(url or "").casefold()
        score = 0
        reasons: list[str] = []

        # "ONCE your application has been submitted you will receive..." is an
        # instruction, not a receipt: a phrase counts only where no
        # conditional word (once/when/after/if...) introduces it.
        def _asserted(marker: str) -> bool:
            start = normalized.find(marker)
            while start >= 0:
                if not cls.CONDITIONAL_PREFIX_RE.search(normalized[max(0, start - 40): start]):
                    return True
                start = normalized.find(marker, start + 1)
            return False

        strong_hits = [marker for marker in cls.STRONG_TEXT if marker and _asserted(marker)]
        if not strong_hits and cls.STRONG_RE.search(normalized):
            strong_hits = ["thanks_for_submitting_application"]
        # FABAMAQ writes its receipt "Application submited with success!".
        if not strong_hits and submitted and re.search(
                r"\bapplication (?:was |has been )?submit+ed with success\b", normalized) \
                and "with success" not in before_normalized:
            strong_hits = ["application_reported_submitted"]
        if not strong_hits and cls._reports_submitted(normalized):
            strong_hits = ["application_reported_submitted"]
        if not strong_hits and submitted:
            for match in cls.ALREADY_APPLIED_RE.finditer(normalized):
                if not cls.CONDITIONAL_PREFIX_RE.search(normalized[: match.start()]):
                    strong_hits = ["ats_reports_existing_application"]
                    break
        # "The form was submitted successfully." (Ateko) says FORM, not
        # application: after our own submit it is the receipt. Unread, the same
        # application was sent three times (2026-12-20).
        if not strong_hits and submitted:
            for match in cls.FORM_SUBMITTED_RE.finditer(normalized):
                if match.group(0) not in before_normalized and not cls.CONDITIONAL_PREFIX_RE.search(
                    normalized[max(0, match.start() - 40): match.start()]
                ):
                    strong_hits = ["form_reported_submitted"]
                    break
        # ORACLE'S OWN LIST: after Submit and the mailed code Texas Instruments
        # opened "My Applications": "Status: Application/Resume Received ...
        # Applied on 12/27/2026" -- called unconfirmed (2026-12-27). Today's
        # date on the row, a form that is gone, and nothing like it before.
        if not strong_hits and submitted and not after_field_count and cls._applied_today(text) \
                and not cls._applied_today(before_text):
            strong_hits = ["listed_as_applied_today"]
        # THE THANK-YOU THAT WAS ALREADY THERE PROVES NOTHING. softgarden (EOS)
        # renders "Thank you, we have successfully received your application!"
        # in its template; Submit behind an unsolved FriendlyCaptcha was
        # called confirmed with the form still on screen (2026-11-14).
        if strong_hits and before_normalized and after_field_count not in (None, 0) and all(
            (hit in before_normalized) if hit in normalized and hit not in {
                "thanks_for_submitting_application", "application_reported_submitted", "ats_reports_existing_application"}
            else bool(cls.STRONG_RE.search(before_normalized) or cls._reports_submitted(before_normalized))
            for hit in strong_hits
        ):
            strong_hits = []
            reasons.append("confirmation_text_present_before_submit")
        if strong_hits:
            score += 100
            reasons.append("strong_confirmation_text")
        # A "Thanks!" that stood there before Submit (Meta's chat) is not one.
        elif submitted and any(marker and marker in normalized and normalized.count(marker) > before_normalized.count(marker)
                               for marker in cls.WEAK_TEXT):
            # Generic thanks alone is not enough; it becomes useful only after
            # a real submit and must combine with form/url/title evidence.
            score += 30
            reasons.append("weak_thanks_after_submit")

        if submitted and any(
            marker and marker in normalized for marker in cls.POST_SUBMIT_REVIEW_TEXT
        ):
            score += 60
            reasons.append("post_submit_review_message")

        if submitted and any(
            marker and marker in normalized for marker in cls.POST_SUBMIT_DESTINATION_TEXT
        ):
            score += 55
            reasons.append("post_submit_destination")

        if any(marker and marker in ntitle for marker in cls.TITLE_PATTERNS):
            score += 55
            reasons.append("confirmation_title")

        # THE HOST IS NOT A RECEIPT. "success" sits in "successfactors.eu", so
        # every page there scored 65: Scania, three ESA jobs and Epiroc were
        # stored as sent with the form still open (2026-12-22, mail-proven).
        address = re.sub(r"^[a-z][a-z0-9+.-]*://[^/?#]*", "", nurl).replace("successfactors", "")
        if any(token in address for token in cls.URL_TOKENS):
            score += 65
            reasons.append("confirmation_url")
        # THE ATS NAMED THE APPLICATION IT CREATED. Teamtailor sends the
        # applicant on to /jobs/<id>/surveys?job_application_id=<uuid> once the
        # application exists; the optional survey page has no thank-you text
        # and Eurovision Services was left UNCONFIRMED (2026-11-25).
        if submitted and re.search(r"[?&]job_application_id=[0-9a-f-]{16,}", nurl):
            score += 90
            reasons.append("ats_application_created_url")

        confirmation = ""
        m = cls.CONFIRMATION_RE.search(text or "")
        if m:
            confirmation = m.group(1)
            score += 45
            reasons.append("confirmation_reference")

        if submitted and before_url and url and before_url != url:
            score += 18
            reasons.append("url_changed_after_submit")
            # THE SEND LANDED ON A PAGE NAMED FOR SUCCESS. heyjobs (MEGA):
            # Abschließen -> .../apply/success scored 83 against 85 and the
            # sent application was stored UNCONFIRMED.
            path = str(url).split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()
            if re.search(r"/(?:success|thank-?you|thanks|confirmation|confirmed|danke|merci|gracias|bedankt|tesekkurler)$", path):
                score += 25
                reasons.append("terminal_success_path")

        if (
            submitted
            and before_field_count > 0
            and after_field_count is not None
            and after_field_count == 0
        ):
            score += 65
            reasons.append("application_form_disappeared_after_final_submit")

        if page_closed and submitted:
            # Some popup-based ATS close the application window after a final
            # submit.  This is not strong enough on its own to call success, but
            # combined with a real final-submit action it should not hang.
            score += 72
            reasons.append("window_closed_after_submit")

        if any(marker and marker in normalized for marker in cls.ERROR_MARKERS):
            score -= 90
            reasons.append("visible_error")
        elif submitted:
            # Laravel's stock refusal, new since the click: Net-Connect waited
            # 30 s for a thanks under "must not be greater than 1000
            # characters". Help text that stood before Submit is not one.
            refusal = cls.LENGTH_REFUSAL_RE.search(normalized)
            if refusal and refusal.group(0) not in before_normalized:
                score -= 90
                reasons.append("visible_error")

        confirmed = score >= 85
        probable = confirmed or score >= 60
        return SuccessEvidence(
            score=score,
            confirmed=confirmed,
            probable=probable,
            reasons=reasons,
            confirmation=confirmation,
        )

    @classmethod
    def assess_page(
        cls,
        page: Page,
        *,
        before_url: str = "",
        before_field_count: int = 0,
        after_field_count: int | None = None,
        submitted: bool = False,
        before_text: str = "",
    ) -> SuccessEvidence:
        if page.is_closed():
            return cls.assess_text(
                text="",
                url="",
                title="",
                before_url=before_url,
                before_field_count=before_field_count,
                after_field_count=0,
                submitted=submitted,
                page_closed=True,
            )
        try:
            title = page.title()
        except Exception:
            title = ""
        try:
            url = page.url
        except Exception:
            url = ""
        texts = [page_text(page, limit=80_000)]
        # Some ATS forms/confirmation screens live in an iframe. Include visible
        # frame text so a thank-you page inside the embedded application does not
        # look like an endless main-page form.
        try:
            for frame in app_frames(page)[1:8]:
                try:
                    value = frame.locator("body").inner_text(timeout=1_000)
                except Exception:
                    value = ""
                if value:
                    texts.append(str(value)[:30_000])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "assess_page")
        return cls.assess_text(
            text="\n".join(texts),
            url=url,
            title=title,
            before_url=before_url,
            before_field_count=before_field_count,
            after_field_count=after_field_count,
            submitted=submitted,
            page_closed=False,
            before_text=before_text,
        )
