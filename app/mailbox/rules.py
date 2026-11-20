from __future__ import annotations

"""Deterministic triage: what a mail is, and how badly it needs attention.

This runs before -- and independently of -- the model.  Three reasons it is
not simply "ask the AI about every mail":

* an invite that has an actual ``text/calendar`` part is a fact, not a
  judgement, and a fact must not depend on a provider being reachable;
* the mailbox contains hundreds of job alerts, and paying a model to read
  each one is both slow and pointless when ``List-Unsubscribe`` plus a
  no-reply sender already settles it;
* when the model is unavailable, rate limited, or wrong, the report still has
  to be correct about the one thing the user cannot afford to miss.

The model's job is the residue: the mails whose *meaning* is unclear from
their surface, and the one-line Turkish summary of what is being asked.

A note on folding.  CLAUDE.md records three ``normalize_text``
implementations that disagree on Turkish characters.  This is not a fourth of
those: ``fold`` here never has to round-trip a form value or match a select
option, it only lowercases for substring search, so it folds the dotted/undotted
i pair in both directions and leaves everything else alone.  It is deliberately
not imported from either engine, because a change made for a form control must
not silently re-rank somebody's mailbox.
"""

import re
import unicodedata
from datetime import datetime, timedelta

from .models import (
    OUTCOME_BY_CATEGORY,
    CalendarEvent,
    MailMessage,
    Triage,
)
from .timezones import local_now, to_local
from .evidence import clean_body, evidence, sentences, without_quote
from .sources import (
    ats_platform,
    company_and_role,
    job_board,
    linkedin_category,
    machine_sender,
    personal_address,
    written_by_person,
)

# --------------------------------------------------------------------------
# Text folding
# --------------------------------------------------------------------------

_APOSTROPHE = re.compile(r"['‘’ʼ`]")

_I_MAP = str.maketrans({"ı": "i", "İ": "i", "I": "i", "i": "i"})


def fold(text: str) -> str:
    """Casefold for substring matching, with Turkish i handled both ways."""
    if not text:
        return ""
    lowered = str(text).translate(_I_MAP).casefold()
    decomposed = unicodedata.normalize("NFKD", lowered)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # Contractions are written four ways -- don't, don’t, don`t, dont -- and a
    # vocabulary can only spell one of them. A rejection reading "we don't see
    # a strong match" went uncaught against the needle "dont see a strong
    # match", so the apostrophe is removed on both sides instead of being
    # guessed. Every needle in this module is therefore written without one.
    stripped = _APOSTROPHE.sub("", stripped)
    return re.sub(r"\s+", " ", stripped)


#: One compiled alternation per vocabulary table, built on first use.
_PATTERN_CACHE: dict[int, "re.Pattern[str]"] = {}


def _compile(needles: tuple[str, ...]) -> "re.Pattern[str]":
    parts = []
    for needle in needles:
        escaped = re.escape(needle)
        # Anchor only against word characters, so "take-home" and "e-sign"
        # still match at their real edges.
        if needle[:1].isalnum():
            escaped = r"\b" + escaped
        if needle[-1:].isalnum():
            escaped = escaped + r"\b"
        parts.append(escaped)
    return re.compile("|".join(parts))


def _hit(haystack: str, needles: tuple[str, ...]) -> str:
    """First vocabulary entry present in the text, as a whole word.

    Plain ``in`` was the first implementation and it was wrong in a way only a
    real mailbox shows: the German "termin" is inside the English "determine",
    so an OpenRouter welcome mail was filed as an interview request. "visa"
    inside a Swedish sentence and "eksik" inside longer Turkish words did the
    same. Every needle here is a word or a phrase, never a fragment.
    """
    pattern = _PATTERN_CACHE.get(id(needles))
    if pattern is None:
        pattern = _compile(needles)
        _PATTERN_CACHE[id(needles)] = pattern
    match = pattern.search(haystack)
    return match.group(0) if match else ""



# --------------------------------------------------------------------------
# Vocabulary.  Every table is a regex over ``fold()``ed text: lowercase, no
# accents, no apostrophes, Turkish i folded both ways. Languages are the ones
# this mailbox actually receives (EN, DE, TR, NL, FR, ES, IT, PT, PL, plus
# the Nordic receipts).
# --------------------------------------------------------------------------


def _rx(*parts: str) -> "re.Pattern[str]":
    return re.compile("|".join(f"(?:{part})" for part in parts))


#: The answer is no. Each of these only appears when it is.
REJECTION = _rx(
    r"\bnot (?:be )?(?:moving|move|going) forward\b", r"\bnot to (?:move|go) forward\b",
    r"\b(?:decided|decision) (?:not to|to not) (?:proceed|progress|move|pursue|continue|take)",
    r"\bwill not be (?:proceeding|progressing|moving|taking|pursuing|continuing|considering|offering)",
    r"\bwont be (?:proceeding|progressing|moving|taking|pursuing|continuing|able to offer)",
    r"\bnot (?:been |be )?(?:selected|shortlisted|successful|progressed)\b",
    r"\b(?:was|were|has been|have been) unsuccessful\b", r"\bunsuccessful (?:on this occasion|this time)",
    r"\bregret to (?:inform|tell|let you know|advise)\b",
    r"\b(?:unable|not able) to (?:offer you|progress|proceed|move forward|take your application)",
    r"\b(?:decided|chosen|chose|opted) to (?:proceed|move forward|go ahead|continue|progress|pursue) with (?:other|another|a different|candidates|applicants|someone)",
    r"\bpursue other (?:candidates|applicants)", r"\b(?:selected|chosen|chose|hired) (?:another|a different|other) (?:candidate|applicant)",
    r"\bposition (?:has been|was|is now) (?:filled|closed|cancelled|canceled)\b",
    r"\b(?:role|vacancy|job|requisition) (?:has been|was|is now) (?:filled|closed|cancelled|canceled)\b",
    r"\bno longer (?:under consideration|being considered|considering|in consideration)",
    r"\b(?:more closely|better|closer|stronger) (?:match|matches|align|aligns|aligned|suited|fit)\b",
    r"\b(?:candidates?|applicants?|profiles?) (?:whose|who|that|with) (?:\w+ ){0,8}(?:even )?(?:better|closer|more closely|more suitable|stronger|more relevant)\b",
    r"\b(?:meets?|match(?:es)?|fits?) (?:\w+ ){0,4}even better\b", r"\bprioriti[sz]e (?:other )?(?:candidates|applicants|profiles)",
    r"\bthis door (?:might be|is) closing\b", r"\bnot (?:been )?(?:invited|chosen|considered) (?:for|to)\b",
    r"\b(?:moving|move|going|proceeding|proceed|continuing|continue|progressing) (?:forward )?with (?:other|another|a different|different|more suitable|candidates|applicants|someone)",
    r"\b(?:unable|not able|cannot|cant) to invite you\b", r"\bnot (?:be )?able to consider you\b",
    r"\bnot (?:be )?consider(?:ing)? you(?:r application)? (?:any )?further\b", r"\bnot (?:be )?(?:inviting|invite) you\b",
    r"\bnot (?:the right|a) (?:fit|match)\b", r"\bdo(?:nt| not) see a (?:strong )?(?:match|fit)\b",
    r"\b(?:decline|declined|rejected) your (?:application|candidacy)\b",
    r"\b(?:decided|chosen|opted) not to invite\b", r"\bnot to invite you\b", r"\bwill not invite you\b",
    r"\bwe (?:wont|will not|cannot|cant) be able to invite you\b",
    r"\b(?:position|role|vacancy) is no longer (?:available|open)\b", r"\bpause the recruitment\b",
    r"\b(?:decision|decided) to close (?:this|the) (?:role|position|vacancy)\b", r"\bnot (?:be )?conducting further (?:candidate )?interviews\b",
    r"\bnot taking (?:it|your application) forward\b", r"\bwe will not invite you\b",
    r"\b(?:application|candidacy) (?:has been|was) (?:declined|rejected)\b",
    r"\bnot (?:to )?progress(?:ing)? your application\b", r"\bnot (?:taking|take) your application (?:any )?further\b",
    # German
    r"\babsage\b", r"\bnicht (?:weiter )?berucksichtig", r"\bnicht weiter (?:verfolgen|beruck|im prozess)",
    r"\b(?:fur|zugunsten) (?:eine[nr]? )?(?:andere[nr]?|weitere[nr]?) (?:bewerber|kandidat)",
    r"\banderweitig (?:besetzt|entschieden|vergeben)", r"\bstelle (?:wurde |ist )?(?:bereits )?(?:besetzt|vergeben)",
    r"\bkeine (?:positive|gute) (?:ruckmeldung|nachricht)", r"\bnicht in die (?:engere|nachste)",
    r"\bnicht fur (?:sie|dich) entschieden", r"\bgegen (?:ihre|deine) bewerbung",
    r"\bmit anderen (?:bewerber|bewerbenden|kandidat)", r"\bnicht (?:weiter )?fortzusetzen\b", r"\bnicht weiter fortsetzen\b",
    r"\bkeine (?:offene|vakante|passende) (?:position|stelle)", r"\bandre kandidater\b", r"\bandra kandidater\b",
    r"\bnicht alle\b.{0,50}\bkandidaten\b.{0,50}\beinladen\b", r"\bαποφασισαμε να προχωρησουμε με\b", r"\bandra sokande\b", r"\bgatt vidare med andra\b", r"\bga vidare med andra\b",
    r"\bnicht mit (?:ihrer|deiner) bewerbung fortfahren\b", r"\bnicht (?:fur|in) (?:die|den) weitere[nr]? ",
    r"\bcu alti candidati\b", r"\btesti su kandidatais\b", r"\bnusprendeme testi\b", r"\bjau (?:uzdaryta|uzpildyta)\b",
    r"\bvaga (?:para a qual se candidatou )?(?:ja )?foi encerrada\b", r"\bnao (?:vamos|iremos) avancar\b",
    r"\bil tuo profilo\b.{0,80}\bnon\b", r"\bnon in linea\b", r"\bpostupak\b.{0,40}\bdrug",
    r"\bnao (?:iremos|vamos|podemos) (?:avancar|prosseguir|continuar)\b",
    # Dutch
    r"\bhelaas (?:niet|hebben|moeten|is)\b", r"\bafgewezen\b", r"\bniet verder (?:gaan|met)\b", r"\bandere kandida",
    # French / Spanish / Italian / Portuguese / Polish
    r"\bde ne pas (?:poursuivre|donner suite|retenir|aller plus loin)", r"\bne correspond(?:ait)? pas\b",
    r"\bz drugimi kandidati\b", r"\bniste prisli\b", r"\bjinymi? kandidat", r"\bmasik jelolt",
    r"\bpas (?:pu )?(?:donner )?(?:une )?suite favorable", r"\bne (?:pas )?(?:pouvons|pourrons) pas donner suite",
    r"\bpas (?:ete )?retenu", r"\bautres? candidat",
    r"\bno (?:ha|has) sido seleccionad", r"\bno (?:continuar|seguir adelante|avanzar)", r"\botros? candidat",
    r"\bnon (?:e stata|sei stato|e stato) (?:selezionat|accolt|ammess|scelt)", r"\bnon siamo in grado di procedere\b", r"\baltri candidati\b", r"\bnon (?:proseguire|procedere)",
    r"\bnao (?:foi|fomos|ser) selecionad", r"\boutros? candidat",
    r"\bnie zostal[ao]? (?:wybran|zakwalifikowan)", r"\binn(?:ego|ych) kandydat",
    # Turkish
    r"\bolumsuz (?:sonuc|degerlendir|donus|karar)", r"\bbasvurunuz(?:la ilgili)? olumsuz", r"\buygun (?:gorulmedi|bulunmadi|degil)", r"\bdevam (?:etmeme|edemeyecegiz|etmeyecegiz)",
    r"\bdegerlendirmeye alinamadi", r"\bbasvurunuz(?:u)? (?:olumlu )?(?:degerlendiremiyoruz|ilerletemiyoruz)",
    r"\bbaska (?:bir )?aday",
)

#: Regret. A tone, not a decision: alone it says nothing, paired with "your
#: application" and nothing asked of you it is how most firms say no.
REGRET = _rx(
    r"\bunfortunately\b", r"\bwe regret\b", r"\bregretfully\b", r"\bsorry to (?:inform|tell|say|let)",
    r"\bdo(?:nt| not) have (?:good|positive) news", r"\bleider\b", r"\bbedauer", r"\bhelaas\b",
    r"\bmaalesef\b", r"\bne yazik ki\b", r"\bmalheureusement\b", r"\blamentablemente\b",
    r"\blamentamos\b", r"\bpurtroppo\b", r"\binfelizmente\b", r"\bniestety\b", r"\btyvarr\b",
    r"\bdesvaerre\b", r"\bdessverre\b", r"\bvalitettavasti\b",
)

#: Regret aimed at the volume of applications, not at you: "unfortunately we
#: cannot reply to every applicant individually" sits in half the receipts.
REGRET_IS_BOILERPLATE = _rx(
    r"\b(?:volume|number) of (?:applications|applicants|candidates)", r"\beach (?:applicant|candidate|application)",
    r"\bevery (?:applicant|candidate|application)", r"\bindividual(?:ly)?\b", r"\bpersonal(?:ly)? (?:respond|reply)",
    r"\bnot (?:be )?able to respond\b", r"\bunable to respond\b", r"\bcannot respond\b", r"\bcant respond\b",
    r"\bnicht (?:jede|allen|einzeln)", r"\bjede(?:r|n)? (?:bewerbung|einzelne)", r"\bherkese\b", r"\btek tek\b",
    r"\bnot everyone\b", r"\bfeedback to (?:all )?candidates\b", r"\bpersonally (?:reach|contact|respond|reply)\b", r"\btremendous amount\b", r"\bspam\b", r"\bjunk\b", r"\bif you (?:do not|dont) hear", r"\blanger duren\b", r"\btake (?:a (?:bit|little) )?longer\b", r"\bdrukte\b", r"\bdelay\b", r"\bpatience\b", r"\bgeduld\b", r"\blanger dauern\b",
)

#: The firm received the application. Thanks alone is not receipt: rejections
#: open with "thank you for your application" too.
RECEIVED = _rx(
    r"\b(?:we have|weve|we|have|has) (?:successfully )?(?:received|got) (?:your|the)\b",
    r"\b(?:application|candidacy|cv|resume|submission) (?:has been |was |is )?(?:successfully )?(?:received|submitted|sent|delivered|completed|registered)\b",
    r"\bsuccessfully (?:submitted|applied|sent|received)", r"\b(?:confirm|confirming|acknowledge|acknowledging) (?:the )?receipt",
    r"\breceipt of your (?:application|cv)", r"\backnowledge?ment of your application\b", r"\bconfirmation of your application\b",
    r"\bthank(?:s| you)(?: (?:very|so) much)?(?: again)? for (?:applying|submitting|your (?:application|interest|recent application|job application|cv|resume|patience))",
    r"\b(?:great|nice|good|happy|glad) (?:that you (?:have )?applied|to see your application)", r"\bthanks for stepping\b",
    r"\bwir freuen uns (?:sehr )?uber (?:ihr|dein|ihre|deine) (?:interesse|bewerbung)", r"\b(?:wir )?bedanken uns (?:herzlich |recht herzlich )?fur (?:ihre|deine|die)",
    r"\b(?:vielen|herzlichen) dank fuer", r"\bschon,? dass (?:sie|du) (?:sich|dich)", r"\bder erste schritt ist getan\b", r"\bvorauswahl\b",
    r"\bbedankt voor (?:jouw|je|uw) (?:reactie|sollicitatie|interesse)", r"\b(?:je|jouw|uw) sollicitatie is (?:binnen|in goede orde|ontvangen)",
    r"\bhartelijk dank voor (?:je|jouw|uw)", r"\bleuk dat je (?:hebt )?gesolliciteerd", r"\bontvangstbevestiging\b",
    r"\btak for din ans(?:o|ø)gning", r"\btusind tak for\b", r"\btack for att du\b", r"\bvi har (?:tagit emot|modtaget) din",
    r"\bdziekujemy za\b", r"\bhvala na (?:prijavi|interesu)", r"\bzahvaljujemo (?:ti|vam) na", r"\bdekojame,? kad\b",
    r"\bgrazie (?:\w+ ){0,3}per (?:esserti candidat|la (?:tua|sua) candidatura|aver)", r"\bla ringraziamo\b", r"\bti sei (?:appena )?candidat",
    r"\bcandidatura (?:efetuada|enviada|registada|registrada) com sucesso", r"\bestamos muito satisfeitos por receber",
    r"\bnous vous remercions (?:pour|de) (?:l'?interet|votre candidature)", r"\bmerci d'?avoir pris le temps de (?:soumettre|postuler)",
    r"\bprise en compte de votre candidature", r"\bconfirmation de (?:votre|ta) candidature",
    r"\bη αιτηση σας\b", r"\bkopie van (?:uw|je|jouw) (?:motivatie|sollicitatie)",
    r"\bapplication acknowledge?ment\b", r"\bapplication (?:received|confirmation|submitted)\b", r"\bapplication is on its way\b",
    r"\bthank(?:s| you) (?:very much )?for (?:expressing (?:your )?interest|taking the time to (?:apply|submit)|considering (?:us|a career)|sending (?:us )?your|your submission|connecting with us)",
    r"\bgracias por (?:hacernos llegar|enviarnos|enviar|postular)", r"\bobrigad[oa] por (?:considerar|se candidatar|enviar)",
    r"\bzahvaljujemo se vam za prijavo\b", r"\bdekujeme za (?:vas |tvuj )?zajem", r"\bweve got your application\b", r"\bwe have your application\b",
    r"\byour application is (?:now )?(?:in|with us|complete)\b",
    # German
    r"\beingang (?:ihrer|deiner)", r"\beingangsbestatigung", r"\bbewerbung (?:ist )?(?:erfolgreich )?(?:bei uns )?(?:eingegangen|erhalten|ubermittelt|abgeschickt|angekommen)",
    r"\b(?:vielen )?dank fur (?:ihre|deine|die) (?:bewerbung|zusendung|interesse|online-bewerbung)", r"\bdanke fur (?:ihre|deine) bewerbung",
    r"\bzusendung (?:ihrer|deiner) bewerbung", r"\bbewerbung erhalten\b", r"\bwir haben (?:ihre|deine) bewerbung",
    # Dutch / French / Spanish / Italian / Portuguese / Polish / Nordic / Czech / Hungarian
    r"\bbedankt voor (?:je|uw) (?:sollicitatie|interesse)", r"\b(?:sollicitatie|cv) (?:is )?ontvangen", r"\bwe hebben (?:je|uw) sollicitatie",
    r"\bmerci (?:pour|de) (?:votre|ta) (?:candidature|interet)", r"\bnous avons (?:bien )?recu", r"\bcandidature (?:a bien ete )?(?:recue|envoyee|enregistree)",
    r"\bgracias por (?:tu|su) (?:candidatura|postulacion|interes|solicitud)", r"\bhemos recibido", r"\b(?:candidatura|solicitud) (?:ha sido )?recibida",
    r"\bgrazie per (?:la tua|la sua|aver|il tuo|il suo)", r"\babbiamo ricevuto", r"\bcandidatura (?:e stata )?(?:ricevuta|inviata)", r"\bconferma di ricezione",
    r"\bobrigad[oa] pela (?:sua )?candidatura", r"\brecebemos a sua",
    r"\bdziekujemy za (?:aplikacje|zgloszenie|przeslanie)", r"\botrzymalismy",
    r"\btack for din ansokan", r"\btak for din ansogning", r"\btakk for din soknad", r"\bkiitos hakemuksestasi",
    r"\bdekujeme za", r"\bkoszonjuk",
    # Turkish
    r"\bbasvurunuz (?:basariyla )?(?:alinmistir|alindi|bize ulasti|tarafimiza ulasti|iletildi|kaydedildi)",
    r"\bbasvurun(?:uz)? (?:icin|için) tesekkur", r"\bbasvurunuz icin tesekkur",
    r"\bbasvurunuzu aldik\b", r"\bbasvuru icin tesekkur", r"\bbasvurunuz tarafimiza ulasmis",
    r"\bvă multumim pentru\b", r"\bva multumim pentru (?:aplicatie|candidatura)", r"\bkiitoksia hakemuksestasi\b", r"\bkiitos hakemuksesta",
    r"\baitah,? et kandideeri", r"\bdekojame uz\b", r"\baciu,? kad\b", r"\bagradecemos o (?:teu|seu) interesse",
    r"\bobrigad[oa] pelo (?:teu|seu) interesse", r"\bgracias por registrar", r"\bdekujeme (?:vam|ti),? ze", r"\bdekujeme vam\b",
    r"\bdekujeme,? ze\b", r"\bdekujeme,? vase reakce\b", r"\bje sollicitatie\b.{0,40}\bis binnen\b", r"\bleuk dat je\b", r"\bjouw sollicitatie\b",
    r"\bmegadott adataidat\b", r"\bmottagit din ansokan\b", r"\btack for visat intresse\b",
    r"\bfor (?:your|the) application\b", r"\bsuccesfully applied\b", r"\bcompleted your application\b",
    r"\bapplication (?:is|has been) (?:officially )?(?:in|received|confirmed)\b", r"\bjust got your application\b",
    r"\bgreat to (?:hear from you|see you)\b", r"\bnice to see your interest\b", r"\bthanks for (?:your interest|considering)\b",
    r"\bthank you for (?:sharing|contacting|your message|the application)\b", r"\bthanks a lot for (?:your interest|applying)\b",
    r"\b(?:ihre|deine) bewerbung ist\b", r"\bwir freuen uns (?:sehr )?(?:ueber|uber)\b", r"\b(?:vielen|herzlichen) dank (?:fur|fuer) (?:dein|ihr)\b",
    r"\bdanke fur (?:ihr|dein)\b", r"\bbewerbungsunterlagen sind\b", r"\bubersendung ihrer bewerbung",
    r"\bbedanken uns sehr fur\b", r"\bsichtung und bewertung\b", r"\bfinished the application\b", r"\bte has inscrito\b",
    r"\bkandideerimissoovi\b",
)

#: Something moved without a decision.
STATUS = _rx(
    r"\b(?:moved?|moving|progressed?|advanced?) (?:you |your application )?(?:on |forward )?(?:to|into) the next (?:stage|step|round|phase)",
    r"\bshortlisted\b", r"\b(?:position|role|process|recruitment|hiring) (?:is |has been |was )?(?:put )?on hold\b",
    r"\bstill (?:reviewing|evaluating|considering|in the process)", r"\b(?:status|stage) of your application (?:has )?(?:changed|been updated)",
    r"\bapplication status (?:has )?(?:changed|update)", r"\bviewed your application\b", r"\bapplication was viewed\b",
    r"\bin der (?:engeren|naheren) auswahl", r"\bnachste (?:runde|phase|stufe)", r"\bin bearbeitung\b",
    r"\bverzogert", r"\bdelay(?:ed)? in (?:the|our) (?:process|review)", r"\bapologi[sz]e for (?:this|the) delay",
    r"\b(?:havent|have not) (?:yet )?(?:reviewed|looked at) your",
    r"\bstill (?:on|in) the running\b", r"\bjos u tijeku\b", r"\buppdatering i processen\b", r"\bi full gang med processen\b",
    r"\bgute neuigkeiten\b.{0,60}\bbeurteilung\b", r"\bbefindet sich nun in\b",
)

#: Weak status: true of every receipt, so it only counts when nothing else does.
STATUS_WEAK = _rx(
    r"\b(?:under|in) review\b", r"\bbeing (?:reviewed|considered|evaluated)", r"\b(?:are )?(?:currently )?reviewing (?:your|all|the)",
    r"\bwird (?:derzeit |aktuell )?gepruft", r"\bin prufung\b", r"\bdegerlendirme (?:asamasinda|surecinde)",
    r"\bincelen(?:iyor|mektedir)", r"\bcurrently screening\b", r"\bevaluation of your application\b",r"\b(?:esta|estamos) a? ?(?:analisar|analizando|revisando)\b", r"\bvaloraremos\b",
)

#: The application was started and not finished; the portal is nagging.
INCOMPLETE = _rx(
    r"\b(?:complete|finish|finalize|continue|resume) (?:your |the )?(?:job )?application\b",
    r"\bcontinue (?:to apply|applying|where you left)", r"\bapplication (?:is |was |remains )?(?:still )?(?:incomplete|unfinished|not (?:yet )?(?:complete|submitted|finished))",
    r"\b(?:incomplete|unfinished|pending|draft) application\b", r"\bdid(?:nt| not) (?:finish|complete|submit) your application",
    r"\bproblem with your .{0,80}application\b", r"\bsign in and continue\b",
    r"\bstarted an application\b", r"\bpick it back up\b", r"\bsteps? away from completing\b",
    r"\bbewerbung (?:ist )?(?:noch )?(?:nicht )?(?:abgeschlossen|vervollstandig|unvollstandig|fortsetzen|abschliessen)",
    r"\b(?:unvollstandige|unvollendete) bewerbung", r"\bbewerbung fortsetzen",
    r"\bnon e ancora stata completata", r"\bcandidatura (?:non )?(?:completata|incompleta)",
    r"\bcandidature (?:incomplete|non finalisee)", r"\bfinalisez votre candidature",
    r"\bsolicitud (?:incompleta|sin terminar)", r"\bcompleta tu (?:candidatura|solicitud)",
    r"\bbefejezetlen", r"\bniedokonczon", r"\btamamlanmamis basvuru", r"\bbasvurunu(?:zu)? tamamla",
)

#: A job offer, extended. Process descriptions name offers too ("the steps
#: are interviews, references and job offer"; "we will issue an employment
#: agreement"), so only the act of offering counts.
OFFER = _rx(
    r"\b(?:pleased|happy|delighted|excited|thrilled) to (?:extend|offer you|make you an? (?:formal )?offer|inform you that you have been selected)",
    r"\bwe (?:would like|want|are able) to offer you (?:the|a|an)\b", r"\bcongratulations\b.{0,80}\b(?:offer|selected for the|successful candidate)",
    r"\b(?:attached|enclosed|please find)\b.{0,60}\b(?:offer letter|offer|employment contract|arbeitsvertrag|contract)\b",
    r"\byour (?:job |employment )?offer (?:letter|from)\b", r"\boffer letter (?:is )?(?:attached|enclosed|ready)",
    r"\bfreuen uns,? (?:ihnen|dir) (?:eine zusage|die stelle|ein (?:vertrags)?angebot)", r"\bvertragsangebot\b", r"\bstellenzusage\b",
    r"\bsize (?:bir )?is teklifi", r"\bis teklifimiz", r"\bteklif mektubu(?:nuz)?\b",
    r"\bproposta di (?:lavoro|assunzione)", r"\bpromesse d'?embauche",
)

#: An invitation to talk, worded as one. Boilerplate ("we will invite
#: shortlisted candidates") is removed before this is read -- see evidence.
INVITE = _rx(
    r"\binvite you (?:to|for) (?:an? |the |our )?(?:\w+ ){0,2}(?:interview|call|meeting|conversation|chat|discussion|talk|assessment centre)",
    r"\binvitation (?:to|for) (?:an? |the |your )?(?:\w+ ){0,2}(?:interview|call|meeting|conversation|chat)", r"\binterview invitation\b", r"\binterview request\b",
    r"\b(?:schedule|arrange|book|set up|organi[sz]e) (?:an?|the|your|our|a short|a quick) (?:\w+ ){0,2}(?:interview|call|meeting|chat|conversation|time|slot)",
    r"\b(?:choose|pick|select|book) (?:a|your|the) (?:time|slot|date|timeslot|time slot)\b",
    r"\b(?:share|send|provide|confirm|indicate|let (?:us|me) know|tell (?:us|me)|what is|what are|with) (?:\w+ ){0,2}your availability\b",
    r"\b(?:when|what times?) (?:are|would) you (?:be )?(?:available|free)",
    r"\bavailable for (?:a|an) (?:quick |short |brief )?(?:call|chat|interview|conversation)", r"\b(?:would|could) you be available\b",
    r"\b(?:like|love|want|wanted|wanting) to (?:speak|talk|chat|meet) (?:with|to) you\b",
    r"\b(?:like|love|want|wanted|wanting|happy|glad) to (?:have|set up|arrange|schedule|book|jump on) an? (?:\w+ ){0,3}(?:call|chat|conversation|meeting|interview)\b", r"\bnext step (?:is|will be|would be) (?:an?|the) (?:\w+ ){0,2}(?:interview|call|conversation|chat)",
    r"\beinladung (?:zu|zum|fur) (?:einem |einen |ein )?(?:\w+ ){0,2}(?:vorstellungsgesprach|gesprach|interview|kennenlernen|telefonat|videocall)",
    r"\b(?:laden|lade) (?:wir |ich )?(?:sie|dich) (?:herzlich |gerne |gern )?(?:zu|ein)\b.{0,60}\b(?:gesprach|interview|kennenlernen|telefonat|termin|call|videocall|treffen)", r"\bterminvorschlag", r"\bgesprachstermin",
    r"\b(?:mochten|wurden) (?:wir )?(?:sie|dich) gerne (?:kennenlernen|einladen|sprechen)",
    r"\b(?:mochten|wurden|wollen) (?:wir )?(?:sie|dich) (?:gerne |gern |herzlich )?(?:\w+ ){0,4}einladen\b",
    r"\beinladen,? zu (?:einem |einen |unserem )?(?:\w+ )?(?:gesprach|vorstellungsgesprach|interview|kennenlernen|telefonat)",
    r"\buitnodiging voor (?:een |het )?(?:\w+ )?(?:gesprek|sollicitatiegesprek|interview)", r"\bwillen (?:we )?(?:je|u) graag (?:uitnodigen|spreken)",
    r"\b(?:gorusmeye|mulakata|toplantiya) davet", r"\bmulakat (?:daveti|talebi|planla)", r"\bgorusme (?:planla|ayarla|icin uygun)",
    r"\binvitation a (?:un )?entretien", r"\bconvocation a (?:un )?entretien", r"\binvito (?:a|al|per) (?:un )?colloquio", r"\binvitacion a (?:una )?entrevista",
    r"\bconvite para (?:uma )?entrevista",
)

#: A test the applicant has to take, as opposed to one that may come later.
ASSESSMENT = _rx(
    r"\b(?:online |technical |skills? |coding |cognitive |personality |psychometric |aptitude )?(?:assessment|test) (?:invitation|link|request)",
    r"\b(?:complete|take|start|begin|finish) (?:your |the |our |this |an? |a short )(?:\w+ ){0,2}(?:assessment|test|challenge|assignment|case study|questionnaire|exercise)\b",
    r"\bvirtual screening\b", r"\bcomplete questionnaire\b", r"\b(?:invited|invitation) to (?:\w+ ){0,3}screening\b", r"\bonline[- ]?assessment\b",
    r"\bpre-?screening interview\b", r"\bparticipate in (?:\w+ ){0,3}(?:assessment|screening|test)\b",
    r"\b(?:complete|take|start|record|finish) (?:your |the |an? )?(?:\w+ ){0,2}(?:ai|video|recorded|one-way|async(?:hronous)?|online) interview",
    r"\bcomplete your interview\b", r"\bstart (?:the |your )?screening\b",
    r"\b(?:answer|complete|fill(?: out| in)?) (?:the |your |our |these )?(?:\w+ )?screening (?:questions|questionnaire)\b",
    r"\bscreening (?:assessment|test)\b", r"\binterview (?:is )?(?:still )?pending\b", r"\bcoding (?:challenge|test|assignment|exercise)\b",
    r"\b(?:complete|submit|start|finish|receive[ds]?|sending you|attached is) (?:the |your |a |our |this )?take-home (?:task|assignment|test|challenge|exercise)",
    r"\b(?:online|video|ai) interview (?:invitation|link)",
    r"\b(?:einen |den )?(?:online-?)?test (?:absolvieren|durchfuhren|ausfullen)", r"\beignungstest\b",
    r"\b(?:personliga|personlige) (?:lank|link)\b.{0,40}\btest", r"\bbjudit in dig till nasta steg\b",
)

#: The tools that put an assessment in a link.
ASSESSMENT_HOSTS = (
    "hackerrank.com", "codility.com", "testgorilla.com", "codesignal.com", "hirevue.com",
    "coderbyte.com", "alooba.com", "shl.com", "pymetrics.ai", "harver.com", "mettl.com",
    "willo.video", "canditech.io", "talentlens", "cut-e", "aon.com/assessment", "testdome.com",
    "devskiller.com", "tg.testgorilla", "micro1.ai/interview", "alvalabs.io", "app.alvalabs",
)

#: An instruction sentence that is genuinely a task (evidence.REQUEST finds
#: the shape; these are the topics that make it work rather than marketing).
ACTION_TOPIC = _rx(
    r"\bdocuments?\b", r"\bunterlagen\b", r"\bbelge", r"\bevrak", r"\bcertificate", r"\bzeugnis",
    r"\bself-identification\b", r"\bquestionnaire\b", r"\bfragebogen\b", r"\bform\b", r"\bformular",
    r"\breference", r"\bbackground check", r"\bwork permit\b", r"\bvisa\b", r"\bsalary expectation",
    r"\bgehaltsvorstellung", r"\bnotice period\b", r"\bkundigungsfrist", r"\bavailability\b",
    r"\bconfirm (?:your )?interest\b", r"\bstill interested\b", r"\binterest(?:ed)? in (?:moving forward|continuing)",
    r"\bsign\b", r"\bdocusign\b", r"\bcontract\b", r"\bupload\b", r"\bhochladen\b", r"\bcv\b", r"\bresume\b",
    r"\blebenslauf\b", r"\bportfolio\b", r"\bdeadline\b", r"\bfrist\b", r"\breply\b", r"\brespond\b",
    r"\bantworten\b", r"\bquestions?\b", r"\bfragen\b", r"\bwork history\b", r"\bverify\b",
    r"\b(?:information|details|informazioni|informationen|informacion|bilgi)\b",
)

#: Job listings and digests.
ALERT = _rx(
    r"\bjob alerts?\b", r"\bjobs? for you\b", r"\bnew jobs?\b", r"\brecommended (?:jobs|for you)\b",
    r"\bθεσεις εργασιας\b", r"\bveroffentlichte stellen\b", r"\bfur dich gefunden\b", r"\bjobs you (?:are|were|might be) (?:looking|interested)",
    r"\bjobs? matching\b", r"\bjob match(?:es)?\b", r"\btop job picks\b", r"\bhiring now\b", r"\bis hiring\b",
    r"\bhiring:", r"\bnew (?:positions|openings|vacancies|roles)\b", r"\bjobs? (?:near|in) you\b", r"\bjobs posted\b",
    r"\bsimilar jobs\b", r"\blatest (?:remote )?jobs?\b", r"\bjob rundown\b", r"\bopportunit(?:y|ies) (?:for you|matching)",
    r"\bjobbenachrichtigung", r"\bstellenangebote fur", r"\bneue (?:jobs|stellen)", r"\bjobempfehlung", r"\bpassende (?:jobs|stellen)",
    r"\bvacatures voor", r"\bnieuwe vacatures",
    r"\bis ilanlari\b", r"\bsana ozel ilan", r"\byeni ilanlar", r"\bis uyarisi\b", r"\bilan(?:lar)? (?:onerisi|onerileri)",
    r"\bofertas de empleo\b", r"\bnouvelles offres\b", r"\bofferte di lavoro\b",
    r"\blatest (?:opportunities|roles|vacancies)\b", r"\bnueva vacante\b", r"\bnauja darbo\b", r"\bnaujas darbas\b",
    r"\bshared an? .{0,30}job opportunity\b", r"\bexciting opportunity\b", r"\bjob opportunity with\b", r"\bjob alert from\b",
)

#: Marketing, events, education: about careers, not about an application.
NEWSLETTER = _rx(
    r"\bnewsletter\b", r"\bwebinar\b", r"\bbootcamp\b", r"\bworkshop\b", r"\bevent\b", r"\bmeetup\b",
    r"\bcareer tips\b", r"\bpremium\b", r"\bupgrade\b", r"\bdigest\b", r"\btrending\b", r"\bblog\b",
    r"\bcourse\b", r"\bkurs\b", r"\begitim\b", r"\bkamp\b", r"\betkinlik\b", r"\bbulten", r"\bindirim\b",
    r"\bdiscount\b", r"\bfree trial\b", r"\bpodcast\b", r"\bsurvey\b", r"\banket\b", r"\bprofile views?\b",
    r"\bwho viewed your profile\b", r"\bpeople you may know\b", r"\bvisited your profile\b",
    r"\bbest employers?\b", r"\bstay connected with\b", r"\bheadhunting\b",
)

#: Candidate-experience surveys: they arrive after a process, ask nothing
#: about the application, and read like a request.
SURVEY = _rx(
    r"\bfeedback (?:efter|survey|on (?:the|your|our) (?:recruitment|application|hiring))", r"\bvad du tyckte\b",
    r"\bmening telt\b", r"\benquete\b", r"\bkorte vragenlijst\b", r"\btell us (?:about|how|what)\b", r"\bshare your (?:experience|feedback|thoughts)\b",
    r"\bcandidate experience\b", r"\bhow was your (?:experience|application experience)\b", r"\brekryteringsstrategin\b", r"\bsubmit feedback\b", r"\bumfrage\b",
    r"\bshare your feedback\b", r"\bmereni spokojenosti\b", r"\bhjalp oss att bli battre\b", r"\blamna feedback\b",
    r"\bwelk cijfer\b", r"\bselection process feedback\b",
)

#: A person asking something, in the words people use.
QUESTION = _rx(
    r"\b(?:could|can|would) you\b", r"\bare you (?:available|interested|open)\b", r"\b(?:let me|let us) know\b",
    r"\bplease (?:reply|respond|get back)\b", r"\blooking forward to (?:your|hearing)\b", r"\bdo you have\b",
    r"\bwhat (?:is|are) your\b", r"\bwhen (?:are|would|could) you\b", r"\binterested in\b",
    r"\b(?:konnten|konnen|wurden) sie\b", r"\bsind sie\b", r"\bgeben sie (?:uns|mir) bescheid", r"\bhatten sie\b",
    r"\blaat (?:me|ons) weten\b", r"\bkun je\b", r"\bheeft u\b",
    r"\bmusait misiniz\b", r"\bbize bildir", r"\bgeri donus", r"\bcevap bekl", r"\bmisiniz\b", r"\bmusunuz\b",
    r"\?",
)

#: A question put to the reader, specifically. QUESTION's bare "?" and
#: "let us know" sit at the bottom of every receipt ("Questions? Let us
#: know!"), so deciding that a person wants an answer needs these.
ASKS = _rx(
    r"\b(?:could|can|would) you (?:please )?(?:send|share|tell|let me|confirm|provide|reply|give|forward|call|join|make|do|be)\b",
    r"\bare you (?:still )?(?:available|interested|open)\b", r"\bwhat (?:is|are|would be) your\b",
    r"\bwhen (?:are|would|could|will) you\b", r"\bdo you have (?:time|availability|a (?:valid|work)|experience|any availability)\b",
    r"\bplease (?:reply|respond|get back|send|share|confirm|let me know|let us know)\b",
    r"\b(?:konnten|konnen|wurden) sie (?:uns |mir )?(?:bitte )?(?:\w+ ){0,3}(?:senden|schicken|mitteilen|bestatigen|zukommen)",
    r"\bhatten sie (?:zeit|interesse)\b", r"\bsind sie (?:noch )?(?:interessiert|verfugbar)\b",
    r"\bkun je\b.{0,40}\b(?:sturen|laten weten|bevestigen)", r"\bmusait misiniz\b", r"\bpaylasabilir misiniz\b",
    r"\biletebilir misiniz\b", r"\bilgileniyor musunuz\b", r"\bpodrias\b", r"\bpotresti\b", r"\bpourriez-vous\b",
)

#: Asked of the reader, now, with a clock on it.
DEADLINE = _rx(
    r"\bdeadline\b", r"\bby the end of\b", r"\bno later than\b", r"\bexpires?\b", r"\bexpiring\b",
    r"\bwithin (?:24|48|72) hours\b", r"\bwithin \d+ (?:days|business days|working days)\b", r"\basap\b",
    r"\bas soon as possible\b", r"\blast day\b", r"\btime sensitive\b",
    r"\bfrist\b", r"\bbis (?:spatestens|zum)\b", r"\buiterlijk\b", r"\bson tarih\b", r"\ben gec\b", r"\bsona eriyor\b",
)

MEETING_WORD = _rx(
    r"\binterview\b", r"\bmeeting\b", r"\bcall\b", r"\bconversation\b", r"\bchat\b", r"\bgesprach\b",
    r"\btermin\b", r"\bkennenlernen\b", r"\btelefonat\b", r"\bgesprek\b", r"\bgorusme\b", r"\bmulakat\b",
    r"\btoplanti\b", r"\bentretien\b", r"\bcolloquio\b", r"\bentrevista\b",
)

SCHEDULING_HOSTS = (
    "calendly.com", "meetings.hubspot.com", "cal.com", "savvycal.com",
    "youcanbook.me", "doodle.com", "calendar.google.com", "outlook.office.com/book",
    "hire.withgoogle.com/interview", "goodtime.io", "modernloop.io",
    "scheduling.", "book.me", "timetree", "chilipiper.com", "calendar.app.google",
    "zcal.co", "tidycal.com", "microsoft.com/bookings", "outlook.office365.com/owa/calendar",
)

MEETING_HOSTS = (
    "meet.google.com", "zoom.us", "teams.microsoft.com", "teams.live.com",
    "webex.com", "whereby.com", "gotomeeting.com", "bluejeans.com",
    "meet.jit.si", "around.co",
)

#: Does this concern a job at all? Generous on purpose: a miss hides a real
#: recruiter, a false hit only costs a low row.
JOB_WORD = _rx(
    r"\bapplication\b", r"\bapplied\b", r"\bapplying\b", r"\bapplicant\b", r"\bcandidate\b", r"\bcandidacy\b",
    r"\bposition\b", r"\bvacanc(?:y|ies)\b", r"\bjobs?\b", r"\brole\b", r"\bhiring\b", r"\brecruit\w*",
    r"\bresume\b", r"\bcv\b", r"\binterview\b", r"\bcareers?\b", r"\bemployment\b", r"\btalent\b",
    r"\bshortlist", r"\bonboarding\b", r"\bjob description\b", r"\bbackground check\b", r"\breference check\b",
    r"\bbewerb\w*", r"\bstelle\b", r"\bstellenangebot", r"\blebenslauf\b", r"\bvorstellungsgesprach",
    r"\bkarriere\b", r"\bsollicit\w*", r"\bvacature", r"\bkandida\w*", r"\bcandidat\w*", r"\bcandidatura\b",
    r"\bbasvur\w*", r"\bozgecmis", r"\bmulakat", r"\bpozisyon", r"\bkariyer\b", r"\bise alim", r"\bis ilan",
    r"\baday\b", r"\bistihdam", r"\binsan kaynaklari", r"\bpostulaci", r"\bcandidature\b", r"\bstanowisk",
    r"\bansokan\b", r"\bans(?:o|ø)gning\b", r"\bs(?:o|ø)knad\b", r"\bhakemu", r"\brekryter", r"\brekrut", r"\bjobb\b",
    r"\btjanst\b", r"\bstilling\b", r"\bpozic", r"\bvyberov\w* rizen", r"\bprihlask", r"\bzivotopis", r"\boneletrajz",
    r"\bpalyazat", r"\bregistrazione all'?annuncio", r"\bpraca\b", r"\brekrutacj",
    r"\bonline[- ]?assessment\b", r"\b(?:coding|skills?|technical) (?:assessment|test|challenge)\b", r"\bscreening process\b",
    r"\bjob opportunity\b", r"\bjob offer\b", r"\bgesprach\b", r"\bgorusme\b",
    r"\bθεση\b", r"\bαιτηση\b", r"\bυποψηφι", r"\bkandideeri",
)

#: A sender whose very domain is a careers mailbox (careers.x.com,
#: x-recruitment.com, talent.x.ee).
CAREER_DOMAIN = re.compile(r"(?:^|[.-])(?:careers?|jobs?|talent|recruit\w*|hiring|bewerb\w*|karriere|kariyer|rekry\w*|hr)(?:[.-]|$)")

#: Bulk subdomains: a person never writes from these.
BULK_SUBDOMAIN = re.compile(
    r"^(?:e|em|email|emails|mail|mailer|mailing|news|newsletter|info|iletisim|ileti|marketing|promo|"
    r"m|msg|send|bounce|bounces|notify|notifications|alerts?|commerce|campaign|go|click|t|tm|"
    r"comms|engage|hello|reply|crm|mkt|edm|lists?)\d*\."
)


# --------------------------------------------------------------------------
# Loose date extraction (the ICS path is exact; this is for prose)
# --------------------------------------------------------------------------

_MONTHS = {
    "jan": 1, "january": 1, "januar": 1, "januari": 1, "ocak": 1,
    "feb": 2, "february": 2, "februar": 2, "februari": 2, "subat": 2,
    "mar": 3, "march": 3, "marz": 3, "maart": 3, "mart": 3,
    "apr": 4, "april": 4, "nisan": 4,
    "may": 5, "mai": 5, "mei": 5, "mayis": 5,
    "jun": 6, "june": 6, "juni": 6, "haziran": 6,
    "jul": 7, "july": 7, "juli": 7, "temmuz": 7,
    "aug": 8, "august": 8, "augustus": 8, "agustos": 8,
    "sep": 9, "sept": 9, "september": 9, "eylul": 9,
    "oct": 10, "october": 10, "oktober": 10, "ekim": 10,
    "nov": 11, "november": 11, "kasim": 11,
    "dec": 12, "december": 12, "dezember": 12, "aralik": 12,
}

_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th|\.)?\s+([a-z]{3,9})\b")
_MONTH_DAY = re.compile(r"\b([a-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?\b")
# A colon is unambiguously a clock.  A dot is not: "15.09.2025" contains
# "15.09", and reading that as 15:09 silently rewrote the time of a meeting
# whose date the same pass had just parsed correctly.  So the dotted form is
# only tried when no colon time exists, and only when neither side of it looks
# like the rest of a date.
_TIME_COLON = re.compile(r"\b(\d{1,2}):(\d{2})\s*(am|pm)?\b")
_TIME_DOT = re.compile(r"(?<![\d./-])(\d{1,2})\.(\d{2})(?![\d./-])\s*(am|pm)?")
_TIME_AMPM = re.compile(r"\b(\d{1,2})\s*(am|pm)\b")


def find_datetimes(text: str, *, now: datetime | None = None, limit: int = 6,
                   anchor: datetime | None = None) -> list[datetime]:
    """Best-effort date/time candidates from prose, newest-first bias.

    Intentionally conservative: it returns *dates it is sure it read*, pairs
    them with the first plausible clock time in the same text, and lets the
    model handle anything ambiguous.  A wrong date here would move a mail up
    the report for no reason, so silence beats a guess.
    """
    if not text:
        return []
    folded = fold(text)
    now = now or local_now().replace(tzinfo=None)
    # "6 October" in a mail from September is this October even when it is read
    # in November. Rolling it to next year kept a finished interview at 98.
    now = anchor or now
    found: list[datetime] = []

    def _add(year: int, month: int, day: int) -> None:
        try:
            candidate = datetime(year, month, day)
        except ValueError:
            return
        if abs((candidate - now).days) <= 400 and candidate not in found:
            found.append(candidate)

    for match in _ISO_DATE.finditer(folded):
        _add(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    for match in _NUMERIC_DATE.finditer(folded):
        first, second, year = (int(part) for part in match.groups())
        if year < 100:
            year += 2000
        # Day-first is the European convention and this mailbox is European;
        # a value above 12 settles it either way.
        day, month = (first, second) if first > 12 or second <= 12 else (second, first)
        _add(year, month, day)
    for match in _DAY_MONTH.finditer(folded):
        month = _MONTHS.get(match.group(2))
        if month:
            _add(now.year if month >= now.month else now.year + 1, month, int(match.group(1)))
    for match in _MONTH_DAY.finditer(folded):
        month = _MONTHS.get(match.group(1))
        if month:
            _add(now.year if month >= now.month else now.year + 1, month, int(match.group(2)))

    clock: tuple[int, int] | None = None
    for pattern in (_TIME_COLON, _TIME_DOT):
        time_match = pattern.search(folded)
        if not time_match:
            continue
        hour, minute = int(time_match.group(1)), int(time_match.group(2))
        meridiem = time_match.group(3)
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            clock = (hour, minute)
            break
    if clock is None:
        ampm = _TIME_AMPM.search(folded)
        if ampm:
            hour = int(ampm.group(1))
            if ampm.group(2) == "pm" and hour < 12:
                hour += 12
            elif ampm.group(2) == "am" and hour == 12:
                hour = 0
            if 0 <= hour <= 23:
                clock = (hour, 0)

    if clock:
        found = [moment.replace(hour=clock[0], minute=clock[1]) for moment in found]
    return found[:limit]
#: Words that name a credential rather than describe a task. Kept separate
#: from ACTION_WORDS on purpose: "verify" alone also appears in "please verify
#: your work history", which IS a task.
_CREDENTIAL_WORDS = (
    "verification code", "confirmation code", "registration code",
    "security code", "access code", "one-time code", "one time code",
    "one-time password", "one-time pass code", "one time pass code",
    "pass code", "passcode", "otp", "verify your account", "verify your email",
    "verify your email to complete", "confirm your email to complete",
    "confirm your identity", "identity verification", "verify your identity",
    "confirm your account", "account verification", "email verification",
    "verify your candidate account", "confirm your email address",
    "activate your account", "account activation", "reset your password",
    "password reset", "forgot your password", "set your password",
    "password setup", "set up your password", "create your password",
    "passwort erstellen", "passwort festlegen", "wachtwoord instellen",
    "sifre olusturun", "sifrenizi belirleyin",
    "bestatigungscode", "verifizierungscode", "sicherheitscode",
    "passwort zurucksetzen", "konto bestatigen", "e-mail bestatigen",
    "verificatiecode", "bevestigingscode", "wachtwoord herstellen",
    "dogrulama kodu", "onay kodu", "guvenlik kodu", "tek kullanimlik",
    "sifre sifirlama", "sifrenizi sifirlayin", "hesabinizi dogrulayin",
    "e-posta adresinizi dogrulayin", "kimliginizi dogrulayin",
    "identitat bestatigen", "identiteit bevestigen",
)

#: A bare code on its own line: 4-8 digits, or 6-8 alphanumerics in caps.
_CODE_SHAPE = re.compile(r"(?:^|\s)(\d{4,8}|[A-Z0-9]{6,8})(?:\s|$)")

#: Senders that exist only to deliver one-time codes.
_OTP_HOSTS = ("otp.workday.com", "otp.", "verify.", "verification.",
              "noreply-otp.", "accounts.")


def automated_credential(mail: MailMessage, subject: str, haystack: str) -> str:
    """Why this mail is a machine credential, or "" when it is real work.

    Two independent routes, because either alone is wrong:

    * the sender exists only for codes (``otp.workday.com``) -- conclusive on
      its own, whatever the body says;
    * a credential phrase in the SUBJECT. The subject is where a transactional
      mail states its purpose; the same phrase buried in a body footer
      ("if you need to reset your password, click here") is boilerplate under
      a real message, so the body alone never decides this.

    A visible code makes the subject route certain but is not required: some
    portals send only a button.
    """
    host = mail.sender_domain
    if any(token in host for token in _OTP_HOSTS):
        return f"credential_sender:{host}"
    hit = _hit(subject, _CREDENTIAL_WORDS)
    if hit:
        opening = ""
    else:
        # Not in the subject, so look at the OPENING of the body only. A
        # transactional mail states its purpose in its first breath --
        # Teamtailor's "Verify your email to complete the application" is the
        # first line under a subject that says only "Complete the application
        # for Systems Engineer". The same phrase 2000 characters down is the
        # footer every mail carries ("if you need to reset your password..."),
        # which is why the whole body is never searched.
        opening = fold(mail.body or "")[:240]
        hit = _hit(opening, _CREDENTIAL_WORDS)
        if hit and RECEIVED.search(subject):
            # "We have received your application" over "please confirm your
            # e-mail": the receipt is the news, the confirmation is the
            # engine's job.
            return ""
        if hit:
            return f"credential_opening:{hit}"
    if not hit:
        return ""
    if _CODE_SHAPE.search(mail.body or "") or len(fold(mail.body or "")) < 1200:
        # Either a code is visible, or the message is short enough to be
        # nothing but the credential. A long mail with this subject is
        # something else that mentions it.
        return f"credential_subject:{hit}"
    return ""



# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------

def _first_link(mail: MailMessage, hosts: tuple[str, ...]) -> str:
    for link in mail.links:
        folded = link.casefold()
        if any(host in folded for host in hosts):
            return link
    return ""


def _live_event(mail: MailMessage) -> CalendarEvent | None:
    """The event this mail is about: the earliest one that has a start."""
    dated = [event for event in mail.events if event.start is not None]
    if not dated:
        return mail.events[0] if mail.events else None
    dated.sort(key=lambda event: to_local(event.start) or datetime.max)
    return dated[0]


def _sentence_with(pattern: "re.Pattern[str]", body: str) -> str:
    """The original sentence a pattern matched, for a readable summary."""
    for sentence in sentences(body or ""):
        if pattern.search(fold(sentence)):
            return sentence[:180]
    return ""


#: What each category is worth before the clock, the silence and the read
#: flag move it. The report shows ``WORTH_LOOKING_AT`` (55) and up, so the
#: line runs between REVIEW and INCOMPLETE on purpose: everything above it
#: asks something of the applicant, everything below only informs.
BASE_SCORE = {
    "MEETING": 95,
    "OFFER": 92,
    "INTERVIEW": 88,
    "ASSESSMENT": 80,
    "ACTION": 74,
    "RECRUITER": 70,
    "REVIEW": 45,
    "INCOMPLETE": 40,
    "STATUS": 30,
    "RECEIVED": 15,
    "REJECTION": 12,
    "ACCOUNT": 5,
    "JOB_ALERT": 4,
    "NEWSLETTER": 2,
    "OTHER": 0,
}

#: Categories the read flag and a human sender may lift. Information stays
#: where it is however unread it is.
_ATTENTION = {"MEETING", "OFFER", "INTERVIEW", "ASSESSMENT", "ACTION", "RECRUITER", "REVIEW"}


def _event_triage(triage: Triage, mail: MailMessage, event: CalendarEvent, now: datetime) -> Triage:
    signals = triage.signals
    triage.category = "MEETING"
    triage.score = 95
    triage.meeting_at = to_local(event.start)
    triage.meeting_link = event.url or _first_link(mail, MEETING_HOSTS) or event.location
    signals.append("ics_invite")
    if event.method == "CANCEL":
        signals.append("ics_cancelled")
        triage.score = 90
        triage.action = "Iptal edildi - takvimden dus"
    elif event.method == "REPLY":
        signals.append("ics_reply")
        triage.score = 60
    if event.method in {"CANCEL", "REPLY"}:
        triage.summary = ("Görüşme iptal edildi: " if event.method == "CANCEL" else "Takvim davetine yanıt: ") + (event.summary or mail.subject)
        if event.method == "REPLY":
            triage.action = "Takvim yanıtını kontrol et"
        triage.outcome = OUTCOME_BY_CATEGORY["MEETING"]
        return triage
    if triage.meeting_at is not None:
        delta = triage.meeting_at.replace(tzinfo=None) - now
        if delta < timedelta(0):
            # A past meeting only matters if it was never opened; the missed
            # Meet invite is the whole reason this tool exists.
            if not mail.seen and delta > -timedelta(days=14):
                triage.missed = True
                triage.score = 100
                signals.append("missed_meeting")
            else:
                triage.score = 20
                signals.append("meeting_past")
        elif delta <= timedelta(hours=24):
            triage.score = 100
            signals.append("meeting_within_24h")
        elif delta <= timedelta(days=3):
            triage.score = 97
            signals.append("meeting_soon")
    triage.action = triage.action or "Takvime ekle ve katil"
    # An invite is never sent to the model, so its summary is built here from
    # the VEVENT, which carries better material than the body does.
    title = event.summary or mail.subject
    who = triage.company or mail.from_name
    if who and fold(who) in fold(title):
        who = ""
    when_text = triage.meeting_at.strftime("%d.%m %H:%M") if triage.meeting_at else ""
    triage.summary = " - ".join(part for part in (who, title, when_text) if part)[:200]
    return _finish(triage, mail, now)


#: A sentence that describes what MAY happen, not what is happening:
#: "if your profile matches we will invite you", "should you have questions,
#: please reply", "in the meantime follow us". Receipts are made of these,
#: and each one contains exactly the words an invitation or a task is made of.
CONDITIONAL = _rx(
    r"^(?:if|should|once|in case|whether|unless|falls|sofern|wenn|sollten?|sobald|indien|als je|si|se|eger|sayet|"
    r"jesli|jezeli|gdyby|pokud|kdyz|daca|hvis|om|jos|mikali|ha|ako|kui|jei)\b",
    r"^(?:hinweis|note|nb|ps|p\.s\.)\W+(?:wenn|if|falls|should)\b",
    r"\bgood news: we will\b", r"\btwo outcomes\b", r"\bless favou?rable news\b",
    r"\bif (?:an?|you|your|we|there|this|the|selected|successful|shortlisted|interested|not|so|needed|necessary|applicable)\b",
    r"\b(?:we|i|they|recruiters?|our team|the team|someone|hiring managers?)(?:ll| will| shall| may| might) (?!not\b|be not\b)(?:\w+ ){0,2}(?:be in touch|contact|reach out|get back|invite|let you know|review|inform|notify|call)",
    r"\bin the meantime\b", r"\bwhile you wait\b", r"\bmeanwhile\b", r"\bin der zwischenzeit\b",
    r"\bentretemps\b", r"\bnel frattempo\b", r"\bmientras tanto\b", r"\bondertussen\b",
    r"\b(?:to ensure|make sure) you (?:do(?:nt| not) )?(?:miss|receive)\b", r"\bcheck your (?:spam|junk|inbox)",
    r"\b(?:werden|melden) (?:wir )?(?:uns|ihnen|dir|sie|dich)\b", r"\bwir melden uns\b",
    r"\b(?:typically|usually|generally|normally) (?:looks|consists|includes|involves)\b",
    r"\b(?:process|steps?) (?:typically |usually )?(?:include|includes|consists?|looks like)\b",
)

#: "Please do not reply to this message", in any of the ways it is written.
DO_NOT_REPLY = _rx(
    r"\b(?:do not|dont|not|please don't|nicht|niet|no) (?:\w+ ){0,2}(?:reply|respond|antworten|beantworten|antwoorden|responder|rispondere|repondre)",
    r"\b(?:reply|respond|antworten)\w* (?:\w+ ){0,3}(?:nicht|not)\b", r"\bunmonitored\b", r"\bnot monitored\b", r"\bnicht uberwacht",
    r"\bautomatically generated\b", r"\bautomatisch (?:erstellt|generiert|versendet)", r"\byanitlamayin\b", r"\bcevaplamayin\b",
    r"\bif you have (?:any )?(?:further |additional )?questions\b", r"\bbei (?:weiteren )?fragen\b", r"\bsorulariniz (?:icin|olursa)",
    r"\b(?:received|got) this (?:message|email|e-mail) (?:by|in) (?:mistake|error)",
)


#: How the firm's process works, in general. An invitation is addressed to
#: this reader, now; these talk about candidates in the third person, the
#: firm's habits, or what is on offer elsewhere.
PROCESS_TALK = _rx(
    r"\b(?:candidates|applicants|those who|shortlisted|what happens|teams that|companies that|employers)\b",
    r"\bour (?:\w+ )?(?:hiring|recruitment|recruiting|application|selection|interview) process\b",
    r"\brecruitment steps\b",
    r"\bbewerbungsprozess", r"\bauswahlprozess", r"\bwahrend unseres\b", r"\bjeweils\b",
    r"\bwe also invite\b", r"\balso invite you\b", r"\bemployee\b", r"\boptional\b",
    r"\bexpo\b", r"\bconference\b", r"\bbooth\b", r"\bfair\b", r"\bwebinar\b", r"\bmeetup\b", r"\bopen day\b",
    r"\bkeep an eye\b", r"\bfollow us\b", r"\bjoin our talent\b", r"\btalent (?:pool|community)\b",
    r"\bapply for the vacancy\b", r"\breceive everything you need\b",
    r"\bmay be invited\b", r"\bwill be sent\b", r"\bif (?:you|your)\b",
    r"\bsign in to (?:view|access|check|see)\b", r"\bview your application status\b", r"\bcreate job alerts\b",
    r"\bupdate your\b", r"\bcalendar\b.{0,20}\bsync\b",
)

#: What the firm keeps about you. "If you agree, confirm we may store your CV"
#: is a formality, and it sits under half the rejections.
DATA_CONSENT = _rx(
    r"\bdsgvo\b", r"\bgdpr\b", r"\bconsent\b", r"\beinverstandnis\b", r"\bpersonal data\b", r"\byour data\b",
    r"\bdeine daten\b", r"\bihre daten\b", r"\bdata protection\b", r"\bdatenschutz\b", r"\bdelete\b", r"\bloschen\b",
    r"\btalent ?pool\b", r"\bstore your\b", r"\bkeep your (?:cv|details|data|resume)\b", r"\bprivacy\b", r"\bopt(?:ing)? out\b",
    r"\bunsubscribe\b", r"\bno longer wish\b", r"\bintended recipient\b", r"\bby mistake\b", r"\bin error\b",
)

#: A message waiting inside an application portal: the mail is only the bell,
#: and what it rings for was written by a recruiter.
PORTAL_MESSAGE = _rx(
    r"\bsent you a message\b", r"\bmessage from (?:the |your |a )?recruiter\b", r"\bnew message (?:from|regarding|about)\b",
    r"\bhar sendt dig en besked\b", r"\bhar skickat ett meddelande\b", r"\bein meddelande fran\b", r"\bett meddelande fran\b",
    r"\bhat (?:dir|ihnen) eine nachricht\b", r"\bneue nachricht (?:von|zu)\b", r"\bheeft je een bericht\b",
    r"\bsize bir mesaj\b", r"\bvous a envoye un message\b",
)

#: A task or account step inside the applicant portal, Workday's above all.
PORTAL_TASK = re.compile(r"\ba task awaits you\b|\b[1-9]\d* action items?\b")
PORTAL_ACCOUNT_STEP = _rx(
    r"\blink your workday\b", r"\bnot yet linked\b", r"\bisnt yet linked\b",
    r"\b(?:please|reminder to|need to|must) (?:\w+ ){0,3}(?:create|set ?up|activate) (?:\w+ ){0,3}candidate home\b",
)

#: "Thanks" in a job mail, in any language: closes what is left once every
#: stronger question was asked. Languages this module cannot read for an
#: invitation stay REVIEW, so the fallback checks for one first.
THANKS = _rx(
    r"\bthank(?:s| you)\b", r"\b(?:vielen |herzlichen )?dank\b", r"\bdanke\b", r"\bbedankt\b", r"\bmerci\b", r"\bgracias\b", r"\bgrazie\b",
    r"\bobrigad[oa]\b", r"\bagradec", r"\bmultumim\b", r"\bkiito", r"\baitah\b", r"\btack\b", r"\btak\b", r"\btakk\b",
    r"\bhvala\b", r"\bdekuj", r"\bdziekuj", r"\bkoszon", r"\bdekoj", r"\baciu\b", r"\btesekkur", r"\bευχαριστ", r"\btaname\b",
)
INTERVIEW_ANY_LANGUAGE = _rx(
    r"\binterview", r"\bmulakat", r"\bgorusme", r"\bgesprach", r"\bgesprek", r"\bentretien", r"\bentrevista", r"\bcolloquio",
    r"\brozmow", r"\bpohovor", r"\bintervju", r"\binterjuu", r"\bpokalbi", r"\binterviu", r"\brazgovor", r"\bhaastattelu",
    r"\bsamtal", r"\bsamtale", r"\bσυνεντευξ", r"\bassessment", r"\btest\b", r"\bteklif", r"\boffer\b",
)

#: A mail from a list that never refers to an application it received.
_REFERS_TO_APPLICATION = _rx(
    r"\byour (?:\w+ )?(?:application|candidacy|cv|resume|profile)\b", r"\byou applied\b", r"\byou recently applied\b",
    r"\b(?:ihre|ihrer|deine|deiner|dein|ihr) (?:\w+ )?(?:bewerbung|lebenslauf|profil)\b", r"\bbasvuru", r"\bje sollicitatie\b",
    r"\bthanks? (?:you )?for applying\b", r"\bapplying for\b", r"\bapplied (?:for|to)\b",
)


def _addressed(text: str) -> str:
    """The lines that speak to this reader, about now."""
    return "\n".join(line for line in text.split("\n") if not PROCESS_TALK.search(line))


def _actual(text: str, *, person: bool) -> list[str]:
    """The sentences that state something, minus hypotheticals and footers.

    A person's "if you are still interested, please reply" IS the request,
    so a human sender keeps conditionals; only the do-not-reply family goes.
    """
    kept = []
    for sentence in (text or "").split("\n"):
        folded = fold(sentence)
        if DO_NOT_REPLY.search(folded):
            continue
        if not person and CONDITIONAL.search(folded):
            continue
        kept.append(folded)
    return kept


def _decide(mail: MailMessage, subject: str, text: str, opening: str,
            requests: list[str], person: bool, signals: list[str]) -> str:
    """The category, by an ORDER of questions rather than a vote.

    The engine this replaced let every vocabulary vote and took the heaviest,
    and the same "Thanks for applying" receipt came out as UPDATE, REVIEW,
    ACTION, RECRUITER, INTERVIEW or REJECTION depending on which stray word
    its footer happened to carry. A fixed order makes the answer the first
    true statement about the mail, from the most consequential down.
    """
    received = RECEIVED.search(text) or RECEIVED.search(subject)
    scheduling = _first_link(mail, SCHEDULING_HOSTS)
    meeting = _first_link(mail, MEETING_HOSTS)
    ats = ats_platform(mail)
    board = job_board(mail)
    # Marketing borrows every word of an invitation ("find you and invite you
    # to interview", "take on meaningful challenges"); it never refers to an
    # application the firm received.
    bulk = bool(mail.list_unsubscribe or BULK_SUBDOMAIN.match(mail.sender_domain))
    marketing = bulk and not ats and not personal_address(mail) and not _REFERS_TO_APPLICATION.search(text)
    addressed = "" if marketing else _addressed(text)
    invite = INVITE.search(addressed)
    # Consent to keep a CV on file is never the task.
    requests = [r for r in requests if not DATA_CONSENT.search(fold(r))]

    if OFFER.search(addressed) and not REJECTION.search(text):
        signals.append("offer")
        return "OFFER"

    rejection = REJECTION.search(text)
    if rejection and job_board(mail) and mail.list_unsubscribe and not received:
        # A job board's marketing talks about "a better match" for its
        # readers; it cannot reject an application it never received.
        rejection = None
    if rejection:
        signals.append(f"rejection:{rejection.group(0)[:40]}")
        # "We decided not to invite you for an interview" contains an invitation
        # only to a regex; the conflict needs a line that invites and does not refuse.
        standing = any(INVITE.search(line) and not REJECTION.search(line) for line in addressed.split("\n"))
        if standing and not received:
            # "Unfortunately we must reschedule -- we would like to invite you
            # to a new slot" names both; a person must read it.
            signals.append("conflicting_invite_rejection")
            signals.append("needs_human_review")
            return "REVIEW"
        return "REJECTION"

    # An invitation counts when it is actually extended: a link to book a
    # slot, a personal sender, or invite wording that survived the removal of
    # conditional sentences ("if shortlisted we will invite you").
    # A booking link in a template or a signature is nobody's invitation
    # unless the words around it say so.
    if scheduling and (person or ((invite or MEETING_WORD.search(subject)) and not board)) and not marketing:
        signals.append("scheduling_link")
        return "INTERVIEW"
    # Conditional invitations ("if shortlisted we will invite you") were
    # removed with the other hypotheticals, so an invitation still standing
    # is extended -- even under a receipt's "Vielen Dank fur Ihre Bewerbung".
    if invite and not (board and not person):
        signals.append(f"invite:{invite.group(0)[:40]}")
        return "INTERVIEW"
    if meeting and person and MEETING_WORD.search(addressed):
        signals.append("meeting_link")
        return "INTERVIEW"

    reply_subject = re.match(r"(?:re|aw|antw|sv|ynt)\s*:", subject)
    if reply_subject and not ats and SLOT_PROPOSAL.search(addressed):
        signals.append("slot_proposal")
        return "INTERVIEW"
    if reply_subject and not received and not board and not marketing and SUBJECT_INVITATION.search(subject):
        # An answer in a thread about an invitation or a test is that
        # conversation, not noise, even from a shared mailbox.
        signals.append("invitation_thread")
        return "RECRUITER"

    portal = PORTAL_MESSAGE.search(subject) or PORTAL_MESSAGE.search(opening[:400])
    if portal and not bulk and not received:
        signals.append(f"portal_message:{portal.group(0)[:40]}")
        return "RECRUITER"
    if PORTAL_TASK.search(subject) or PORTAL_TASK.search(opening[:200]):
        signals.append("portal_task")
        return "ACTION"
    # The application counts only once confirmed, and the clock is short.
    if CONFIRM_APPLICATION.search(subject) or CONFIRM_APPLICATION.search(fold(mail.body or "")):
        signals.append("confirm_application")
        return "ACTION"

    assessment = ASSESSMENT.search(addressed)
    assessment_link = "" if marketing else _first_link(mail, ASSESSMENT_HOSTS)
    # The fifth "your interview is still pending" is a nag about a test that
    # was never started, not a new invitation: micro1.ai sent 22. Its request
    # is phrased as a condition ("if you'd like to stay in consideration,
    # please complete..."), so the nag is read from the whole body.
    nag = re.search(r"\b(?:reminder|pending|incomplete|still interested|stay in consideration|erinnerung|hatirlatma)\b", subject)
    if nag and not board and not received and re.search(r"\binterview|\bassessment\b|\bscreening\b|\btest\b|\bmulakat|\bgesprach", subject):
        signals.append("subject_reminder")
        return "ASSESSMENT"
    if nag and (assessment or assessment_link or ASSESSMENT.search(fold(mail.body or ""))):
        signals.append("assessment_reminder")
        # A board's AI interview nags by the dozen; an employer's reminder is
        # the same test as its invitation, and usually on a shorter clock.
        return "INCOMPLETE" if board else "ASSESSMENT"
    if assessment or assessment_link:
        signals.append(f"assessment:{(assessment.group(0) if assessment else assessment_link)[:40]}")
        return "ASSESSMENT"

    survey = SURVEY.search(subject) or SURVEY.search(opening[:300])
    if survey:
        signals.append(f"survey:{survey.group(0)[:40]}")
        return "NEWSLETTER"

    step = PORTAL_ACCOUNT_STEP.search(subject) or PORTAL_ACCOUNT_STEP.search(text)
    if step:
        # "Link your Workday account" arrives once per application and asks
        # for a chore, not for the applicant.
        signals.append(f"account_step:{step.group(0)[:40]}")
        return "INCOMPLETE"
    incomplete = INCOMPLETE.search(subject) or INCOMPLETE.search(opening)
    if incomplete:
        signals.append(f"incomplete:{incomplete.group(0)[:40]}")
        return "INCOMPLETE"

    # Regret aimed at the application, with nothing asked: a rejection in
    # the firm's own words. "Unfortunately we cannot reply to everyone" is
    # aimed at the volume of mail and does not count.
    regret = ""
    for sentence in text.split("\n"):
        if REGRET.search(sentence) and not REGRET_IS_BOILERPLATE.search(sentence):
            regret = sentence
            break
    aimed = regret and _APPLICATION_WORD.search(regret) and not _REGRET_FIXABLE.search(text)
    if regret and (aimed or not requests):
        signals.append(f"regret:{regret[:40]}")
        return "REJECTION"

    tasks = [s for s in requests if ACTION_TOPIC.search(fold(s)) and not PROCESS_TALK.search(fold(s))]
    if (board and not person) or marketing:
        # "Send us your CV" under a job board's listing is the listing.
        tasks = []
    if tasks or re.search(r"\baction required\b|\baksiyon gerekli\b|\bhandlung erforderlich\b", subject):
        signals.append("current_request")
        return "ACTION"

    # The news is in a PDF these rules cannot read: never assume what it says.
    if mail.has_attachments and not received and ATTACHMENT_NEWS.search(text):
        signals.append("attachment_news")
        return "REVIEW"

    if person:
        # A name in the From line is not a person: HR systems send their
        # receipts in a recruiter's name (hubert.warszta@...teamtailor-mail
        # .com), with "Do you have questions?" at the bottom. A person is
        # someone who asks the reader something specific, or answers them.
        asks = bool(requests or ASKS.search(text))
        reply = bool(re.match(r"(?:re|aw|antw|sv|ynt)\s*:", subject))
        if asks or (reply and not received):
            signals.append("human_sender")
            return "RECRUITER"
        listing = ALERT.search(subject) or ALERT.search(opening)
        if listing and not asks and not received:
            signals.append(f"alert:{listing.group(0)[:40]}")
            return "JOB_ALERT"
        if not (received or ats_platform(mail)):
            # A person wrote about a job and asked nothing the rules can
            # read: an outreach, or a reply in words this vocabulary lacks.
            # Unknown is not a recruiter yet -- the model reads it.
            signals.append("human_sender")
            return "REVIEW"
    elif (
        mail.list_unsubscribe and not machine_sender(mail) and not job_board(mail)
        and not ats_platform(mail) and (requests or ASKS.search(text))
    ):
        # Sourcing tools send a recruiter's outreach with an unsubscribe
        # header (jsample@example.com, "If you're interested, please reply
        # with..."), and the applicant answered it.
        signals.append("recruiter_outreach")
        return "RECRUITER"

    status = STATUS.search(addressed) or STATUS.search(subject)
    if status:
        signals.append(f"status:{status.group(0)[:40]}")
        return "STATUS"
    if received:
        signals.append(f"received:{received.group(0)[:40]}")
        return "RECEIVED"
    weak = STATUS_WEAK.search(text)
    if weak:
        signals.append(f"status:{weak.group(0)[:40]}")
        return "STATUS"

    alert = ALERT.search(subject) or ALERT.search(opening)
    if alert:
        signals.append(f"alert:{alert.group(0)[:40]}")
        return "JOB_ALERT"
    if NEWSLETTER.search(subject) or NEWSLETTER.search(opening):
        signals.append("newsletter")
        return "NEWSLETTER"
    if job_board(mail):
        # A board's mail that is neither a receipt, a decision nor a listing
        # is its own marketing: courses, events, "improve your CV score".
        signals.append(f"job_board:{mail.sender_domain}")
        return "NEWSLETTER"
    if mail.list_unsubscribe and not ats_platform(mail):
        signals.append("bulk_mail")
        return "NEWSLETTER"
    if THANKS.search(subject + "\n" + opening[:300]) and not INTERVIEW_ANY_LANGUAGE.search(fold(mail.body or "")):
        # Thanked for something, in a job mail, nothing asked and no word for
        # a meeting or a test anywhere in it: a receipt in a language the
        # vocabulary does not cover.
        signals.append("thanks_only")
        return "RECEIVED"
    signals.append("unclassified")
    return "REVIEW"


def analyze(mail: MailMessage, *, now: datetime | None = None) -> Triage:
    """Categorise and score one message with no network access."""
    now = now or local_now().replace(tzinfo=None)
    mail.body = clean_body(mail.body)
    mail.subject = clean_body(mail.subject)
    subject = fold(mail.subject).replace("_", " ")
    active_body, requests, _future = evidence(without_quote(mail.body))
    body = fold(active_body)
    opening = fold(" ".join((mail.body or "").split())[:700])
    text = f"{subject}\n{body}"
    company, role = company_and_role(mail)
    triage = Triage(company=company, role=role)
    signals = triage.signals

    ats = ats_platform(mail)
    board = job_board(mail)
    person = written_by_person(mail) and not BULK_SUBDOMAIN.match(mail.sender_domain)
    if (
        not person and (ats or board) and not mail.list_unsubscribe
        and re.match(r"(?:re|aw|antw|sv|ynt)\s*:", subject)
    ):
        # Breezy relays a recruiter's reply as candidate-6b26...@x.breezy-mail
        # .com: the address is a system's, the "Re:" thread is a person's.
        person = True

    # 1. LinkedIn names its own template; nothing to infer.
    category, signal = linkedin_category(mail)
    if category:
        signals.append(signal)
        if category == "RECRUITER":
            # A recruiter's InMail can be the no: "Leider muessen wir Ihnen
            # mitteilen..." came through hit-reply and read as a person asking.
            said = fold(active_body)
            if REJECTION.search(said) or any(
                REGRET.search(line) and not REGRET_IS_BOILERPLATE.search(line) and _APPLICATION_WORD.search(line)
                for line in said.split("\n")
            ):
                category = "REJECTION"
                signals.append("inmail_rejection")
        triage.category = category
        return _summarise(triage, mail, now, active_body)

    # 2. A parsed calendar invite is a fact.
    event = _live_event(mail)
    if event is not None and mail.list_unsubscribe and NEWSLETTER.search(
        fold(f"{mail.subject}\n{event.summary}\n{(mail.body or '')[:600]}")
    ) and not INVITE_ANY_JOB.search(fold(f"{mail.subject}\n{event.summary}")):
        signals.append("webinar_invite")
        triage.category = "NEWSLETTER"
        return _summarise(triage, mail, now, active_body)
    if event is not None:
        return _event_triage(triage, mail, event, now)

    # 3. Does it concern a job at all? An application platform, a job board
    # or a careers mailbox is evidence by itself; otherwise the words are.
    if ats:
        job = f"ats:{ats}"
    elif board:
        job = f"job_board:{board}"
    elif CAREER_DOMAIN.search(mail.sender_domain):
        job = f"career_domain:{mail.sender_domain}"
    else:
        word = JOB_WORD.search(text)
        job = f"job_word:{word.group(0)}" if word else ""

    # 4. A code or a password link is the machine's, not the applicant's:
    # the ATS engine reads these itself (local_engine/email_code.py). Google's
    # "security alert" and a bank's "password changed" are the same shape and
    # are simply not about a job.
    # A person's opening is theirs to word; only a template's opening states
    # its purpose, so only the subject can make a person's mail an account one.
    credential = automated_credential(mail, subject, text) or account_notice(subject, "" if person and not ats else opening)
    if credential and job:
        signals.extend((job, credential))
        triage.category = "ACCOUNT"
        return _summarise(triage, mail, now, active_body)

    # 5. Not about a job: not this tool's business, never ranked.
    if not job:
        triage.category = "OTHER"
        triage.off_topic = True
        signals.append("off_topic")
        triage.summary = mail.snippet[:180]
        return triage
    signals.append(job)

    # 6. What the mail says, first true statement wins.
    # A platform relay in a recruiter's name is still a template: only a
    # person writing from their own mail server keeps their conditionals.
    # An address with a person's name keeps its conditionals even with an
    # unsubscribe header: sourcing tools (jsample@example.com) send real
    # outreach that way, and "if you're interested, please reply" is its point.
    actual = _actual(active_body, person=personal_address(mail) and not ats and not board)
    text = subject + "\n" + "\n".join(actual)
    kept = set(actual)
    requests = [r for r in requests if " ".join(fold(r).split()).lstrip("*-#>|. ") in kept]
    triage.category = _decide(mail, subject, text, opening, requests, person, signals)
    if triage.category in ("INTERVIEW", "RECRUITER") :
        triage.meeting_link = _first_link(mail, SCHEDULING_HOSTS) or _first_link(mail, MEETING_HOSTS)
    triage.requests = requests
    triage.person = person
    if SUBJECT_INVITATION.search(subject):
        signals.append("subject_invitation")
    if triage.category in _SUSPECT_FROM and personal_address(mail) and not ats and not board and (
        requests or ASKS.search(text) or INVITE.search(_addressed(text))
        or re.match(r"(?:re|aw|antw|sv|ynt)\s*:", subject)
    ) and not any(s.startswith("recruiter") for s in signals):
        # Filed low, but a named person on their own server seems to ask for
        # something: exactly where one wrong rule hides a real recruiter.
        signals.append("suspect")
    # The summary quotes the sentence that decided, never a hypothetical one.
    stated = "\n".join(s for s in active_body.split("\n") if " ".join(fold(s).split()).lstrip("*-#>|. ") in kept)
    return _summarise(triage, mail, now, stated)


#: Regret about a file or a form, which the applicant can put right.
_REGRET_FIXABLE = _rx(
    r"\b(?:send|upload|submit|resend) (?:\w+ ){0,3}again\b", r"\bresend\b", r"\bcould not (?:open|read)\b", r"\bcannot (?:open|read)\b",
    r"\bcorrupt", r"\berneut\b.{0,30}\b(?:senden|hochladen|zusenden)", r"\bnoch einmal\b.{0,30}\b(?:senden|zu)\b", r"\bmissing\b",
    r"\bfehlen\b", r"\bfehlende\b", r"\bincomplete\b", r"\breschedul", r"\bverschieb", r"\bnew (?:date|time|slot)\b",
)

#: A concrete slot: a weekday with a clock near it. In a reply that is someone
#: proposing a time, whatever words carry it ("could you arrange Thursday, Nov
#: 5th at 14:00?") and whichever shared mailbox it comes from.
SLOT_PROPOSAL = _rx(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|montag|dienstag|mittwoch|donnerstag|freitag|"
    r"pazartesi|sali|carsamba|persembe|cuma|maandag|dinsdag|woensdag|donderdag|vrijdag|"
    r"lundi|mardi|mercredi|jeudi|vendredi)\b.{0,50}\b\d{1,2}[:.]\d{2}\b",
)

#: A button without which the application is thrown away.
CONFIRM_APPLICATION = _rx(
    r"\bcandidate confirmation\b", r"\b(?:click|press)\b.{0,30}\bconfirm application\b",
)

#: "The current status of your application is attached."
ATTACHMENT_NEWS = _rx(
    r"\bim anhang finden\b", r"\bin der anlage finden\b", r"\banbei (?:finden|erhalten)\b",
    r"\b(?:see|find) (?:the )?attached\b", r"\battached (?:you will find|is|please find)\b", r"\bplease find attached\b",
    r"\bin (?:the )?attachment\b", r"\bin bijlage\b", r"\bekte (?:bulabilir|yer al)", r"\ben piece jointe\b",
)

#: The subject itself says invitation or test. The model may not overrule that.
SUBJECT_INVITATION = _rx(
    r"\binvit", r"\beinladung\b", r"\bdavet", r"\buitnodiging\b", r"\bconvocation\b", r"\binterview\b", r"\bmulakat\b",
    r"\bassessment\b", r"\bscreening\b", r"\bnext steps?\b", r"\bresponse required\b", r"\baction required\b", r"\boffer\b",
    r"\bfehlende unterlagen\b", r"\bmissing documents\b",
)

#: An event title that is about the applicant's own process.
INVITE_ANY_JOB = _rx(r"\binterview", r"\bgesprach", r"\bmulakat", r"\bgorusme", r"\bkennenlernen\b", r"\bassessment\b", r"\bcall with\b")

#: The low shelves a named person's mail is double-checked on.
_SUSPECT_FROM = {"RECEIVED", "STATUS", "NEWSLETTER", "JOB_ALERT"}

#: Regret alone is a tone; aimed at one of these it is an answer.
_APPLICATION_WORD = _rx(
    r"\bapplication\b", r"\bcandidacy\b", r"\bprofile\b", r"\bposition\b", r"\brole\b", r"\bbewerbung\b", r"\bunterlagen\b",
    r"\bstelle\b", r"\bprofil\b", r"\bbasvuru", r"\bsollicitatie\b", r"\bkandidatuur\b", r"\bcandidatura\b", r"\bcandidature\b",
    r"\bwerden wir\b.{0,30}\bnicht\b", r"\bmussen wir\b",
)

_ACCOUNT_NOTICE = _rx(
    r"\bthank(?:s| you) for joining\b(?!.{0,40}\b(?:interview|call|meeting|conversation|chat))", r"\bwelcome to (?:humanforce|seek|\w+ talent)\b",
    r"\bunlock instructions\b", r"\bfinish account registration\b", r"\bset up a user name\b", r"\bsign-in link\b",
    r"\bsecurity alert\b", r"\bconfirm register\b", r"\bkeep receiving our email\b", r"^privacy policy\b",
    r"\bconfirmed the data privacy policy\b",
    r"\bcomplete the setup of your new account\b", r"\bwelcome to viewjobs\b", r"\bhas been blocked\b",
    r"\bcandidate account home\b", r"\buser account has been\b", r"\bcreated an account\b", r"^your profile with\b",
    r"\baccount\b.{0,40}\bis almost ready\b", r"\bportal registration\b", r"\bregistration in our applicant portal\b",
    r"\bverifizierung des kandidatenkontos\b", r"\bbestatige deine identitat\b", r"\bbestatigung der registrierung\b",
    r"\bbewerbungsprofil wurde\b", r"\bpotvrzeni o registraci\b", r"\bperfil de candidato\b", r"\bpersoonlijke omgeving\b",
    r"\btoegang tot werken bij\b", r"\bviimeistele hakemus\b", r"\bf(?:ae|\u00e6)rdigg(?:o|\u00f8)r ans(?:o|\u00f8)gningen\b", r"\bbekr(?:ae|\u00e6)ft din e-mail\b",
    r"\bdogrulama istegi\b", r"\be-?(?:mail|posta) adres\w* dogrula", r"\bkimlik dogrulama", r"\bprofil baglantin\b",
    r"\bregistered with us\b", r"\bcreated (?:a|your) profile\b", r"\bregistreret dig\b",
    r"\bwelcome to (?:the |our )?(?:\w+ ){0,3}(?:careers?|talent|candidate|job) (?:portal|site|community|network|account|center|centre)",
    r"\bwelcome to \w+ careers\b", r"\b(?:candidate |your )?(?:account|profile) (?:has been |was )?(?:created|registered|activated)",
    r"\bnew account has been created\b", r"\bregistration (?:successful|complete|confirmed)", r"\bthank(?:s| you) for (?:registering|signing up|creating)", r"\baccount (?:at|with|on) .{0,40}(?:was|has been) created", r"\baccount e stato creato",
    r"\bpassword (?:has been )?(?:changed|updated|reset)\b", r"\bnew device\b", r"\bsign-?in attempt\b", r"\blogin (?:link|attempt)\b",
    r"\bmagic link\b", r"\baccess to (?:the )?applicant management", r"\bkonto (?:wurde )?(?:erstellt|angelegt|aktiviert)",
    r"\bregistrierung (?:erfolgreich|bestatig|abgeschlossen)", r"\bwillkommen (?:im|in unserem|bei) (?:\w+ )?(?:karriere|bewerber)",
    r"\bhesabiniz (?:olusturuldu|aktif)", r"\buyeliginiz\b", r"\bsifreniz (?:degisti|guncellendi)",
    r"\bjob alert (?:created|activated|confirmed|subscription)", r"\b(?:subscribed|subscription) to job alerts?\b",
    r"\bconfirm your (?:job alert|subscription)\b",
    r"\baccount (?:creation|confirmation)\b", r"\bsuccessfully created (?:an?|your) (?:account|profile)", r"\bcreating (?:an?|your) (?:account|profile)",
    r"\b(?:set up|setting up|created) (?:an?|your) (?:\w+ )?candidate profile", r"\bcandidate profile (?:at \w+ )?has been created",
    r"\bregistered an account\b", r"\bconfirm your (?:e-?mail|signup|sign-up|registration)\b", r"\bsign in to \w+\b",
    r"\bregistration has been confirmed\b", r"\b(?:le tue|your) credenziali\b", r"\bskapa losenord\b", r"\bgodkann konto\b",
    r"\bvacature ?alert bevestiging\b", r"\bregistrierung im bewerbungsportal\b", r"\bapplication account information\b", r"\bihr login fur\b", r"\bjob ?alert (?:bestatig|confirm)",
    r"\b(?:joining|joined|join) (?:the |our )?talent (?:community|network|pool)\b", r"\bwe are now connected\b", r"\bbeing connected to us\b",
    r"\bverifi\w* (?:o seu|tu|deine|din|je|uw|votre|il tuo) (?:e-?mail|correo|e-?mail-adresse|e-postadress)",
    # Consent to keep the CV on file: a formality, never the news.
    r"\bgdpr\b", r"\bdata processing consent\b", r"\bprivacy notice\b", r"\bgegevens (?:mogen )?bewaren\b",
    r"\bzustimmung zum datenschutz\b", r"\bconsent to (?:store|keep|retain|process)",
)


def account_notice(subject: str, opening: str) -> str:
    """An account event on a careers portal: created, registered, signed in.

    The opening only counts when it is not also a receipt: "your profile has
    been created and we have received your application" is the receipt.
    """
    match = _ACCOUNT_NOTICE.search(subject)
    if not match and not RECEIVED.search(opening):
        match = _ACCOUNT_NOTICE.search(opening[:300])
    return f"account:{match.group(0)[:40]}" if match else ""


def own_thread(mail: MailMessage, last_sent: "datetime | None") -> str:
    """Where this mail stands against the applicant's own last reply in its thread.

    "answered": they already wrote back after it. "live": it came after their
    reply, so somebody answered them. Gmail only flags the exact message that
    was replied to; the thread says it for all of them.
    """
    if last_sent is None or mail.date is None:
        return ""
    try:
        return "answered" if mail.date.timestamp() <= last_sent.timestamp() else "live"
    except (OSError, OverflowError, ValueError):
        return ""


def promote_live_thread(triage: Triage) -> None:
    """A reply in a conversation the applicant joined is never a receipt.

    Whatever template it wears: only a decision closes it. Their own replies
    are the strongest ground truth in the mailbox -- a recruiter they answered
    (Seneca, filed as a newsletter) is by definition one they wanted.
    """
    triage.signals.append("live_thread")
    if triage.category in {"REJECTION", "OFFER", "MEETING", "INTERVIEW", "ASSESSMENT", "ACTION", "RECRUITER"}:
        return
    triage.category = "RECRUITER"
    triage.outcome = OUTCOME_BY_CATEGORY["RECRUITER"]
    triage.score = max(triage.score, BASE_SCORE["RECRUITER"] + 10)
    triage.action = triage.action or _DEFAULT_ACTION["RECRUITER"]


def _who(triage: Triage, mail: MailMessage) -> str:
    return triage.company or mail.from_name or mail.sender_domain


_SUMMARY = {
    "RECEIVED": "{who}: başvurun alındı{role}",
    "REJECTION": "{who}: başvurun olumsuz sonuçlandı{role}",
    "INCOMPLETE": "{who}: başvuru yarım kalmış, portal tamamlamanı istiyor{role}",
    "ACCOUNT": "{who}: hesap/doğrulama maili - motor kendisi kullanır",
    "JOB_ALERT": "İlan önerisi: {subject}",
    "NEWSLETTER": "Bülten/tanıtım: {subject}",
}

_DEFAULT_ACTION = {
    "MEETING": "Takvime ekle ve katil",
    "INTERVIEW": "Musait saatini bildir",
    "OFFER": "Teklifi incele ve cevap ver",
    "ASSESSMENT": "Testi/degerlendirmeyi tamamla",
    "ACTION": "Istenen islemi tamamla",
    "RECRUITER": "Cevap yaz",
    "REVIEW": "Orijinal e-postayi kontrol et",
}


def _summarise(triage: Triage, mail: MailMessage, now: datetime, active_body: str) -> Triage:
    category = triage.category
    triage.score = BASE_SCORE.get(category, 0)
    if "conflicting_invite_rejection" in triage.signals:
        # Not ignorance but a contradiction: a person must read it.
        triage.score = 70
    elif "attachment_news" in triage.signals:
        triage.score = 70
        triage.action = "Eki ac ve oku"
    elif category == "REVIEW" and (
        any(s.startswith(("ats:", "career_domain:")) for s in triage.signals)
        or _REFERS_TO_APPLICATION.search(fold(f"{mail.subject}\n{mail.body}"))
    ):
        # A mail about a live application that the rules cannot read stays
        # visible until something reads it. A stranger's does not.
        triage.score = 55
    who = _who(triage, mail)
    role = f" ({triage.role})" if triage.role else ""
    template = _SUMMARY.get(category)
    if template:
        triage.summary = template.format(who=who, role=role, subject=" ".join(mail.subject.split())[:120])
    if any(s.startswith("linkedin:") or s.startswith("linkedin_") for s in triage.signals):
        if category == "RECEIVED":
            triage.summary = f"{who}: başvurun LinkedIn üzerinden gönderildi{role}"
        elif category == "STATUS":
            triage.summary = f"{who} başvurunu görüntüledi{role}"
        elif category == "RECRUITER":
            triage.summary = f"LinkedIn mesajı: {' '.join(mail.subject.split())[:120]}"
    if category == "STATUS" and not triage.summary:
        sentence = _sentence_with(STATUS, active_body) or _sentence_with(STATUS_WEAK, active_body)
        triage.summary = f"{who}: başvurunun durumu - {sentence}" if sentence else f"{who}: başvurunun durumu güncellendi{role}"
    if category == "INTERVIEW" and not triage.summary:
        sentence = _sentence_with(INVITE, active_body)
        triage.summary = f"{who}: görüşme talebi - {sentence}" if sentence else f"{who}: görüşme talebi{role}"
    if category == "ASSESSMENT" and not triage.summary:
        sentence = _sentence_with(ASSESSMENT, active_body)
        triage.summary = f"{who}: test/değerlendirme isteniyor - {sentence}" if sentence else f"{who}: test/değerlendirme isteniyor{role}"
    if category == "OFFER" and not triage.summary:
        triage.summary = f"{who}: iş teklifi{role}"
    if category == "ACTION" and not triage.summary:
        tasks = [s for s in getattr(triage, "requests", []) if ACTION_TOPIC.search(fold(s))]
        triage.summary = f"{who}: istenen - {tasks[0][:160]}" if tasks else f"{who}: senden bir işlem isteniyor{role}"
    if category == "RECRUITER" and not triage.summary:
        first = next((s for s in sentences(active_body) if len(s) > 25), "")
        triage.summary = f"{mail.from_name or who} yazdı: {first[:160]}" if first else f"{mail.from_name or who} yazdı"
    return _finish(triage, mail, now)


def _finish(triage: Triage, mail: MailMessage, now: datetime) -> Triage:
    """Clock, silence and read flag; then clamp and fill the defaults."""
    category = triage.category
    signals = triage.signals
    text = fold(f"{mail.subject}\n{mail.body}")

    # A recruiter proposing a slot ("could you arrange Thursday at 14:00") has
    # the same clock as an invitation.
    proposes = category == "RECRUITER" and MEETING_WORD.search(text)
    if (category in ("INTERVIEW", "ACTION", "ASSESSMENT") or proposes) and triage.meeting_at is None and triage.deadline is None:
        written = mail.date.replace(tzinfo=None) if mail.date is not None else None
        for candidate in find_datetimes(fold(f"{mail.subject}\n{evidence(without_quote(mail.body))[0]}"), now=now, anchor=written):
            if candidate >= now - timedelta(days=1):
                if category == "INTERVIEW" or proposes:
                    triage.meeting_at = candidate
                else:
                    triage.deadline = candidate
                signals.append("date_in_text")
                break

    if category in _ATTENTION:
        if DEADLINE.search(text) and category != "REVIEW":
            triage.score += 6
            signals.append("deadline_word")
        if getattr(triage, "person", False) and category not in ("RECRUITER", "REVIEW"):
            triage.score += 4
        if not mail.seen:
            triage.score += 6
            signals.append("unread")
        if mail.answered:
            triage.score -= 12
            signals.append("already_answered")
        # A person asked and nobody has replied for days: the real shape of
        # "I missed one". Measured directly, no time invented.
        if (
            getattr(triage, "person", False)
            and category in ("RECRUITER", "INTERVIEW", "ACTION", "OFFER")
            and not mail.seen and not mail.answered and mail.date is not None
        ):
            try:
                waiting = (now - mail.date.replace(tzinfo=None)).days
            except (TypeError, ValueError, OverflowError):
                waiting = 0
            if _STALE_AFTER_DAYS <= waiting <= _STALE_UNTIL_DAYS:
                triage.score = max(triage.score, _STALE_SCORE)
                signals.append(f"unanswered_days:{waiting}")
                triage.action = triage.action or f"{waiting} gundur cevapsiz - geri don"

    if triage.meeting_at is not None and (category in ("INTERVIEW", "MEETING") or proposes):
        delta = triage.meeting_at.replace(tzinfo=None) - now
        if timedelta(0) <= delta <= timedelta(hours=48):
            triage.score = max(triage.score, 96)
            if "meeting_within_24h" not in signals:
                signals.append("meeting_imminent")
    if triage.deadline is not None:
        delta = triage.deadline.replace(tzinfo=None) - now
        if timedelta(0) <= delta <= timedelta(days=3):
            triage.score = max(triage.score, 80)
            signals.append("deadline_close")

    # The ball is theirs once answered, unless a date is still ahead.
    ahead = any(
        moment is not None and moment.replace(tzinfo=None) >= now - timedelta(hours=2)
        for moment in (triage.meeting_at, triage.deadline)
    )
    if mail.answered and category in _ATTENTION and not ahead:
        triage.score = min(triage.score, _ANSWERED_CEILING)
        signals.append("answered_no_date")
    # An invitation two months old with no date is a closed door, not a task.
    if mail.date is not None and category in _ATTENTION and not ahead and not triage.missed:
        try:
            age = (now - mail.date.replace(tzinfo=None)).days
        except (TypeError, ValueError, OverflowError):
            age = 0
        if age > _STALE_UNTIL_DAYS:
            triage.score = min(triage.score, _ANSWERED_CEILING)
            signals.append(f"stale_days:{age}")

    # The 95-100 band means "you are about to miss something", and missing
    # something needs a known time; wanting attention is not having a clock.
    if triage.meeting_at is None and triage.deadline is None and not triage.missed and triage.score > _NO_CLOCK_CEILING:
        triage.score = _NO_CLOCK_CEILING
        signals.append("no_time_known")
    # Information never climbs into the attention band however it is flagged.
    if category not in _ATTENTION:
        triage.score = min(triage.score, BASE_SCORE.get(category, 0) + 6)
    triage.score = max(0, min(100, int(triage.score)))
    triage.outcome = OUTCOME_BY_CATEGORY.get(category, "")
    triage.action = triage.action or _DEFAULT_ACTION.get(category, "")
    if category == "REVIEW" and not triage.summary:
        triage.summary = "Kesin sınıflandırılamadı: " + (mail.snippet or mail.preview(140))[:140]
    if not triage.summary:
        triage.summary = (mail.snippet or mail.subject)[:180]
    return triage


#: Below the report line: kept on its shelf, off the to-do list.
_ANSWERED_CEILING = 50

#: Reserved band. Only a mail with an actual date -- a meeting, a deadline, or
#: a meeting already missed -- may score above this.
_NO_CLOCK_CEILING = 94

#: An unanswered personal request. Two days is long enough that it was not
#: simply "later today"; after three weeks the moment has passed.
_STALE_AFTER_DAYS = 2
_STALE_UNTIL_DAYS = 21
#: With the interview requests, below a confirmed meeting.
_STALE_SCORE = 88
