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
from .evidence import evidence, sentences
from .sources import (
    ats_platform,
    company_and_role,
    job_board,
    linkedin_category,
    machine_sender,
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
    r"\bspam\b", r"\bjunk\b", r"\bif you (?:do not|dont) hear", r"\blanger duren\b", r"\btake (?:a (?:bit|little) )?longer\b", r"\bdrukte\b", r"\bdelay\b", r"\bpatience\b", r"\bgeduld\b", r"\blanger dauern\b",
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
    r"\bapplication (?:received|confirmation|submitted)\b",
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
    r"\b(?:choose|pick|select|book) (?:a|your|the) (?:time|slot|date)\b", r"\byour availability\b", r"\b(?:when|what times?) (?:are|would) you (?:be )?(?:available|free)",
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
    r"\b(?:complete|take|start|begin|finish) (?:your |the |our |this |an? |a short )?(?:\w+ ){0,2}(?:assessment|test|challenge|assignment|case study|questionnaire|exercise)",
    r"\b(?:complete|take|start|record|finish) (?:your |the |an? )?(?:\w+ ){0,2}(?:ai|video|recorded|one-way|async(?:hronous)?|online) interview",
    r"\bcomplete your interview\b", r"\bstart (?:the |your )?screening\b", r"\bscreening (?:questions|questionnaire|assessment|test)\b", r"\binterview (?:is )?(?:still )?pending\b", r"\bcoding (?:challenge|test|assignment|exercise)\b",
    r"\btake-home (?:task|assignment|test|challenge|exercise)", r"\b(?:online|video|ai) interview (?:invitation|link)",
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
)

#: Marketing, events, education: about careers, not about an application.
NEWSLETTER = _rx(
    r"\bnewsletter\b", r"\bwebinar\b", r"\bbootcamp\b", r"\bworkshop\b", r"\bevent\b", r"\bmeetup\b",
    r"\bcareer tips\b", r"\bpremium\b", r"\bupgrade\b", r"\bdigest\b", r"\btrending\b", r"\bblog\b",
    r"\bcourse\b", r"\bkurs\b", r"\begitim\b", r"\bkamp\b", r"\betkinlik\b", r"\bbulten", r"\bindirim\b",
    r"\bdiscount\b", r"\bfree trial\b", r"\bpodcast\b", r"\bsurvey\b", r"\banket\b", r"\bprofile views?\b",
    r"\bwho viewed your profile\b", r"\bpeople you may know\b", r"\bvisited your profile\b",
)

#: Candidate-experience surveys: they arrive after a process, ask nothing
#: about the application, and read like a request.
SURVEY = _rx(
    r"\bfeedback (?:efter|survey|on (?:the|your|our) (?:recruitment|application|hiring))", r"\bvad du tyckte\b",
    r"\bmening telt\b", r"\benquete\b", r"\bkorte vragenlijst\b", r"\btell us (?:about|how|what)\b", r"\bshare your (?:experience|feedback|thoughts)\b",
    r"\bcandidate experience\b", r"\bhow was your (?:experience|application experience)\b", r"\brekryteringsstrategin\b", r"\bsubmit feedback\b", r"\bumfrage\b",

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


def find_datetimes(text: str, *, now: datetime | None = None, limit: int = 6) -> list[datetime]:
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
    r"^(?:if|should|once|in case|whether|unless|falls|sofern|wenn|sollten?|sobald|indien|als je|si|se|eger|sayet)\b",
    r"\bif (?:an?|you|your|we|there|this|the|selected|successful|shortlisted|interested|not|so|needed|necessary|applicable)\b",
    r"\b(?:we|i|they|recruiters?|our team|the team|someone|hiring managers?)(?:ll| will| shall| would| may| might) (?:\w+ ){0,2}(?:be in touch|contact|reach out|get back|invite|let you know|review|inform|notify|call)",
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
    invite = INVITE.search(text)

    if OFFER.search(text) and not REJECTION.search(text):
        signals.append("offer")
        return "OFFER"

    rejection = REJECTION.search(text)
    if rejection and job_board(mail) and mail.list_unsubscribe and not received:
        # A job board's marketing talks about "a better match" for its
        # readers; it cannot reject an application it never received.
        rejection = None
    if rejection:
        signals.append(f"rejection:{rejection.group(0)[:40]}")
        if invite and not received:
            # "Unfortunately we must reschedule -- we would like to invite you
            # to a new slot" names both; a person must read it.
            signals.append("conflicting_invite_rejection")
            signals.append("needs_human_review")
            return "REVIEW"
        return "REJECTION"

    # An invitation counts when it is actually extended: a link to book a
    # slot, a personal sender, or invite wording that survived the removal of
    # conditional sentences ("if shortlisted we will invite you").
    if scheduling and (person or invite or MEETING_WORD.search(text)):
        signals.append("scheduling_link")
        return "INTERVIEW"
    # Conditional invitations ("if shortlisted we will invite you") were
    # removed with the other hypotheticals, so an invitation still standing
    # is extended -- even under a receipt's "Vielen Dank fur Ihre Bewerbung".
    if invite:
        signals.append(f"invite:{invite.group(0)[:40]}")
        return "INTERVIEW"
    if meeting and person and MEETING_WORD.search(text):
        signals.append("meeting_link")
        return "INTERVIEW"

    assessment = ASSESSMENT.search(text)
    assessment_link = _first_link(mail, ASSESSMENT_HOSTS)
    # The fifth "your interview is still pending" is a nag about a test that
    # was never started, not a new invitation: micro1.ai sent 22. Its request
    # is phrased as a condition ("if you'd like to stay in consideration,
    # please complete..."), so the nag is read from the whole body.
    nag = re.search(r"\b(?:reminder|pending|incomplete|still interested|stay in consideration|erinnerung|hatirlatma)\b", subject)
    if nag and (assessment or assessment_link or ASSESSMENT.search(fold(mail.body or ""))):
        signals.append("assessment_reminder")
        return "INCOMPLETE"
    if assessment or assessment_link:
        signals.append(f"assessment:{(assessment.group(0) if assessment else assessment_link)[:40]}")
        return "ASSESSMENT"

    survey = SURVEY.search(subject) or SURVEY.search(opening[:300])
    if survey:
        signals.append(f"survey:{survey.group(0)[:40]}")
        return "NEWSLETTER"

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
    if regret and not requests:
        signals.append(f"regret:{regret[:40]}")
        return "REJECTION"

    tasks = [sentence for sentence in requests if ACTION_TOPIC.search(fold(sentence))]
    if job_board(mail) and not person:
        # "Send us your CV" under a job board's listing is the listing.
        tasks = []
    if tasks or re.search(r"\baction required\b|\baksiyon gerekli\b|\bhandlung erforderlich\b", subject):
        signals.append("current_request")
        return "ACTION"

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

    status = STATUS.search(text) or STATUS.search(subject)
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
    signals.append("unclassified")
    return "REVIEW"


def analyze(mail: MailMessage, *, now: datetime | None = None) -> Triage:
    """Categorise and score one message with no network access."""
    now = now or local_now().replace(tzinfo=None)
    subject = fold(mail.subject).replace("_", " ")
    active_body, requests, _future = evidence(mail.body)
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
        triage.category = category
        return _summarise(triage, mail, now, active_body)

    # 2. A parsed calendar invite is a fact.
    event = _live_event(mail)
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
    credential = automated_credential(mail, subject, text) or account_notice(subject, opening)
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
    actual = _actual(active_body, person=person and not ats)
    text = subject + "\n" + "\n".join(actual)
    kept = set(actual)
    requests = [r for r in requests if " ".join(fold(r).split()).lstrip("*-#>|. ") in kept]
    triage.category = _decide(mail, subject, text, opening, requests, person, signals)
    if triage.category in ("INTERVIEW", "RECRUITER") :
        triage.meeting_link = _first_link(mail, SCHEDULING_HOSTS) or _first_link(mail, MEETING_HOSTS)
    triage.requests = requests
    triage.person = person
    # The summary quotes the sentence that decided, never a hypothetical one.
    stated = "\n".join(s for s in active_body.split("\n") if " ".join(fold(s).split()).lstrip("*-#>|. ") in kept)
    return _summarise(triage, mail, now, stated)


_ACCOUNT_NOTICE = _rx(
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
    elif category == "REVIEW" and any(s.startswith(("ats:", "career_domain:")) for s in triage.signals):
        # An application platform's mail the rules cannot read is about a
        # live application; it stays visible. A stranger's does not.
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

    if category in ("INTERVIEW", "ACTION", "ASSESSMENT") and triage.meeting_at is None and triage.deadline is None:
        for candidate in find_datetimes(fold(f"{mail.subject}\n{evidence(mail.body)[0]}"), now=now):
            if candidate >= now - timedelta(days=1):
                if category == "INTERVIEW":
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

    if triage.meeting_at is not None and category in ("INTERVIEW", "MEETING"):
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


#: Reserved band. Only a mail with an actual date -- a meeting, a deadline, or
#: a meeting already missed -- may score above this.
_NO_CLOCK_CEILING = 94

#: An unanswered personal request. Two days is long enough that it was not
#: simply "later today"; after three weeks the moment has passed.
_STALE_AFTER_DAYS = 2
_STALE_UNTIL_DAYS = 21
#: With the interview requests, below a confirmed meeting.
_STALE_SCORE = 88
