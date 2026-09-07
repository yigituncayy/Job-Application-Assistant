from __future__ import annotations

"""Coğrafi ret sayfası: gerçek sayfadan alınan metinle pinlenmiş.

Gözlenen koşu: LinkedIn "Sr. Network Systems Engineer" ilanını External olarak
verdi, Apply bestjobtool.com üzerinden jobg8.com/403.aspx'e düştü ve sayfada
tek bir cümle vardı. Motor bunu tanımadığı için ``application_entry_not_found``
ile generic recovery'ye girdi, sonra da kimsenin çözemeyeceği bir
MANUAL-PAUSE'ta durdu.

Aşağıdaki ``JOBG8_403`` metni uydurma değil: 2026-09-07'de canlı sayfadan
okundu (``document.title`` + ``document.body.innerText``, iframe yok).
"""

from app.external.local_engine.location_block import _dead_end_hit, _explicit_hit


JOBG8_403 = "403 - Forbidden\nSorry, this job is not available in your location."


def test_the_real_jobg8_page_is_recognised_without_the_dead_end_fallback() -> None:
    # Kart daha adapter kurulmadan düşsün diye kanıt "explicit" olmalı.
    assert _explicit_hit(JOBG8_403) == "Sorry, this job is not available in your location."


def test_a_bare_403_shell_is_only_a_dead_end() -> None:
    # Aynı sayfa cümlesiz gelseydi: kurtarma denenmeden atlanmaz, yalnızca
    # motor zaten çıkışsız kaldığında sorulan dead_end koluna düşer.
    assert _explicit_hit("403 - Forbidden") == ""
    assert _dead_end_hit("403 - Forbidden", "https://www.jobg8.com/403.aspx") == "403 - Forbidden"


def test_the_notice_is_found_however_small_and_in_any_language() -> None:
    for line in (
        "Unfortunately, this position is no longer available in your country.",
        "We are unable to accept applications from your location at this time.",
        "Applications from your country are not accepted.",
        "Your location is not supported.",
        "This vacancy is geo-restricted.",
        "Bu ilan bulunduğunuz konumda mevcut değil.",
        "Diese Stelle ist in Ihrer Region nicht verfügbar.",
        "Cette offre n'est pas disponible dans votre pays.",
        "Este empleo no está disponible en tu país.",
        "Questa offerta non è disponibile nel tuo paese.",
        "Deze vacature is niet beschikbaar in jouw land.",
    ):
        assert _explicit_hit(f"Careers\n{line}\nBack to search"), line


def test_a_job_advert_is_not_a_geo_wall() -> None:
    # Kalıp okuyucunun KENDİ konumuna hitap eden iyelik biçimini ister; bir
    # ülke adı, bir yan hak cümlesi veya çıplak "Not available" ilanı düşürmez.
    for line in (
        "This position is not available in Germany after 1 March.",
        "Relocation assistance is not available.",
        "Please note that remote work is available in your region.",
        "Your location: Istanbul, Türkiye",
        "Not available",
    ):
        assert _explicit_hit(line) == "", line


def test_a_long_paragraph_cannot_trip_the_wall() -> None:
    # Duvar kendi satırıdır. Yan hak paragrafının ortasında geçen aynı sözcükler
    # ilanı düşürmemeli.
    paragraph = (
        "We offer a competitive salary, private health insurance and a yearly "
        "training budget; the office gym is not available in the summer months "
        "while it is refurbished, and parking is limited to twenty spaces "
        "allocated each quarter to staff commuting by car from your area."
    )
    assert _explicit_hit(paragraph) == ""


def test_a_real_application_page_is_never_a_dead_end() -> None:
    assert _dead_end_hit("Apply for this job\nUpload your CV\nSubmit", "https://boards.x.com/job") == ""
    # Uzun bir sayfa hata sayfası değildir, "access denied" geçse bile.
    assert _dead_end_hit("Access denied " + "detail " * 200, "https://boards.x.com/job") == ""
