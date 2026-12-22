V54 — DENETİM / EASY APPLY KORUMASI / MANUEL SEKME MODU
=======================================================

V53'ün üzerine. Değişen 4 dosya:

    app/external/local_engine/form_engine.py
    app/external/local_fallback.py
    app/external/runner.py
    app/external/external_config.json

    python -m pytest tests -q   -> 99 passed, 129 subtests


1) ASIL SORUN: DENETİM DOLU FORMU "BOŞ" SANIYORDU
--------------------------------------------------
Ekran görüntüsü: form tamamen dolu (Yigit / TUNCAY / email / +90 537... /
İstanbul / Turkey / onay kutusu işaretli). Submit'e basılacak durumda.

Log aynı anda:
    [AI-BATCH] 9/9 alan tek çağrıda cevaplandı
    ⊞ First Name: Yigit
    ⊞ First Name: session receipt found; duplicate operation suppressed
    Manuel müdahale gerekiyor: hâlâ açık: First Name, Last Name, Email

Mesajın kaynağı hard_required_dom_issues DEĞİL, required_unanswered().

Ve o fonksiyon hâlâ YALNIZCA extract_fields()'e bakıyordu. Doldurucu
React/Vue stale-extraction sorunu için çoktan _live_control_state'e geçmişti
(bu yüzden "duplicate operation suppressed" diyerek doğru karar veriyordu),
ama son denetim geride kalmıştı.

Sonuç: iş bitmiş, ekranda dolu, motor kendi başarısını göremediği için
manuel'e düşüyordu. Senin gönderdiğin TÜM örneklerdeki ortak desen buydu —
Workday'de "Türkiye seçili ama seçili görünmedi", burada "form dolu ama hâlâ
açık".

Artık denetim de canlı DOM'u birincil kaynak kabul ediyor. Gerçekten boş
alanlar hâlâ raporlanıyor (test edildi): koruma gevşetilmedi, sadece iki
taraf aynı gerçeğe bakıyor.

Log'da göreceğin yeni satır:
    ~ denetim: First Name canlı DOM'da dolu; bayat çıkarım yok sayıldı


2) EASY APPLY MODALINA BAŞVURMA
-------------------------------
Görüntü 2: LinkedIn'in KENDİ Easy Apply modalı açılmış ("Apply to E-Frontiers",
Contact info, Next) ve External motor onu harici form sanıp dolduruyordu.

Kök neden: Easy Apply tespiti yalnızca liste kartından yapılıyordu. Gerçek
kanıt ancak Apply'a basıldıktan SONRA ortaya çıkıyor.

Artık navigasyondan hemen sonra kontrol var: host linkedin.com VE Easy Apply
modal imzalarından biri görünürse -> modal kapatılır, iş NOT_EASY_APPLY
işaretlenir, sıradaki ilana geçilir. Easy Apply koduna dokunulmadı, import
bile edilmiyor (test ediliyor).


3) MANUEL SEKME MODU
--------------------
external_config.json:

    "external": { "source_mode": "ask" }

    ask           -> her çalıştırmada sorar (şu anki ayar)
    linkedin_scan -> mevcut sistem
    open_tabs     -> doğrudan sekme modu

Program açılışında:

    [1] LinkedIn taraması (mevcut sistem)
    [2] Açık sekmelerden ilerle (kendi açtığın ilanlar)

[2] seçersen: LinkedIn taraması HİÇ çalışmaz. İlanları sekmelerde açarsın,
ENTER'a basarsın, motor her sekmeyi sırayla işler.

Önemli ayrıntılar:
- Sekme YENİDEN YÜKLENMEZ. Kullanıcının açtığı sayfa olduğu gibi işlenir;
  yeniden gezinmek oturum/çerez durumunu kaybettirirdi.
- LinkedIn / Google / ChatGPT / YouTube gibi sekmeler otomatik elenir.
- Ctrl+C yine yalnızca o sekmeyi atlar.
- Idempotency ledger, AI bütçesi, öğrenme ve hot-skip aynen çalışır:
  sekme için sentetik bir iş kaydı üretilir, motor hiç değişmez.

Türkiye ilanları için bu doğru çözüm: LinkedIn filtrelerine hiç bağımlı değil.


MUTASYON KANITI
---------------
    denetimi bayat çıkarıma döndür  -> 1 fail
    Easy Apply korumasını kaldır    -> 2 fail
    sekme modunu runner'dan kaldır  -> 1 fail
