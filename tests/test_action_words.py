"""The vocabulary that decides which button moves an application forward.

A finished ASF application sat on screen in Lisbon with its button visible and
the run asked for a human: the button read "Seguinte", the European Portuguese
Next, and it was in none of the four word lists the engine kept. The lists are
one list now, and every matcher renders it into its own shape.
"""

from __future__ import annotations

import re

import pytest

from app.external.local_engine.action_words import (
    BACK_WORDS,
    NEXT_WORDS,
    SUBMIT_WORDS,
    WEAK_FINAL_WORDS,
    is_next,
    is_submit,
    next_regexes,
)


NEXT_IN_EVERY_LANGUAGE = [
    "Next", "Continue", "Save and continue", "Proceed", "Review",
    "Weiter", "Fortfahren", "Nächster Schritt",
    "Suivant", "Continuer", "Étape suivante",
    "Volgende", "Doorgaan", "Verder",
    "Avanti", "Continua", "Prosegui",
    "Siguiente", "Continuar", "Avanzar",
    "Seguinte", "Próximo", "Avançar", "Prosseguir",
    "Dalej", "Kontynuuj", "Następny",
    "Pokračovat", "Další",
    "Tovább", "Következő",
    "Continuă", "Următorul", "Înainte",
    "Nästa", "Fortsätt", "Neste", "Næste", "Fortsett",
    "Seuraava", "Jatka", "Järgmine", "Nākamais", "Toliau",
    "Επόμενο", "Напред", "Dalje", "Nastavi",
    "Devam", "Devam Et", "İleri", "Sonraki Adım",
]


@pytest.mark.parametrize("label", NEXT_IN_EVERY_LANGUAGE)
def test_every_next_word_is_recognised(label):
    assert is_next(label), f"{label!r} would stop the run on a finished form"


@pytest.mark.parametrize(
    "label",
    ["Back", "Previous", "Cancel", "Zurück", "Voltar", "Cancelar", "Geri",
     "Annuler", "Wstecz", "Tillbaka", "Vissza"],
)
def test_a_back_button_is_never_a_way_forward(label):
    assert not is_next(label)
    assert not is_submit(label)


@pytest.mark.parametrize(
    "label",
    ["Submit", "Submit application", "Send application", "Absenden",
     "Bewerbung absenden", "Envoyer ma candidature", "Verzenden",
     "Invia candidatura", "Enviar candidatura", "Submeter", "Wyślij",
     "Odeslat", "Skicka", "Lähetä hakemus", "Gönder", "Başvuruyu Gönder"],
)
def test_every_submit_word_is_recognised(label):
    assert is_submit(label)


@pytest.mark.parametrize("label", ["Done", "Complete", "Apply", "Apply now"])
def test_an_ambiguous_final_is_not_a_submit(label):
    """A modal's "Done" is not a promise to send the application.

    It may still be clicked last, which is what final_alternation() is for,
    but it must never prove that the page has a real final button.
    """
    assert not is_submit(label)


def test_next_and_submit_never_overlap():
    overlap = {word.casefold() for word in NEXT_WORDS} & {
        word.casefold() for word in SUBMIT_WORDS
    }
    assert not overlap, f"a word cannot mean both advance and send: {overlap}"


def test_next_and_back_never_overlap():
    overlap = {word.casefold() for word in NEXT_WORDS} & {
        word.casefold() for word in BACK_WORDS
    }
    assert not overlap, f"clicking one of these would go backwards: {overlap}"


def test_submit_and_weak_final_never_overlap():
    overlap = {word.casefold() for word in SUBMIT_WORDS} & {
        word.casefold() for word in WEAK_FINAL_WORDS
    }
    assert not overlap


def test_a_longer_phrase_wins_over_its_prefix():
    """"Save and continue" must not be read as the word "save"."""
    assert is_next("Save and continue")
    assert not is_next("Save")
    assert not is_next("Save progress")


def test_the_regex_tuple_matches_the_predicate():
    patterns = [re.compile(pattern, re.I) for pattern in next_regexes()]
    for label in NEXT_IN_EVERY_LANGUAGE:
        assert any(pattern.fullmatch(label) for pattern in patterns), label


def test_the_ats_adapter_patterns_carry_the_vocabulary():
    """base.py builds its Apply/Next/Submit tuple from the shared list."""
    from app.external.local_engine.ats.base import ATSAdapter

    patterns = ATSAdapter._action_patterns(None)
    for label in ("Seguinte", "Következő", "Nākamais"):
        assert any(re.search(pattern, label, re.I) for pattern in patterns), label
    for label in ("Guardar", "Cancelar", "Voltar"):
        assert not any(re.search(pattern, label, re.I) for pattern in patterns), label


def test_join_reads_the_same_list():
    from app.external.local_engine.ats.join import JoinAdapter

    assert any(
        re.match(pattern, "seguinte", re.I)
        for pattern in JoinAdapter.CONTINUE_PATTERNS
    )
