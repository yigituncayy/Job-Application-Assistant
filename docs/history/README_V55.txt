V55 — "LINKEDIN APPLY" YENİDEN ADLANDIRMASI
===========================================

V53'ün üzerine (V54 dosyaları da dahil). Değişen 5 dosya:

    app/external/linkedin_scanner.py      <-- ASIL DÜZELTME
    app/external/local_fallback.py        (V54)
    app/external/runner.py                (V54)
    app/external/external_config.json     (V54)
    app/external/local_engine/form_engine.py (V54)

    python -m pytest tests -q   -> 120 passed, 133 subtests


KÖK NEDEN
---------
LinkedIn "Easy Apply"ı "LinkedIn Apply" olarak yeniden adlandırdı ve butonun
GÖRÜNEN metnini sadece "Apply" yaptı.

Eski sınıflandırıcı yalnızca metne bakıyordu:

    easy     : /^(easy apply|kolay başvuru|...)/     -> artık HİÇ eşleşmiyor
    external : /^\s*apply(\s+(to|for|on)\b.*)?\s*$/  -> düz "Apply" EŞLEŞİYOR

Sonuç: her LinkedIn Apply ilanı "external" sanılıyor, External motor
LinkedIn'in KENDİ modalını doldurmaya çalışıyordu. Üstelik
`if(external) return 'external'` önceliği yanlış tarafa veriyordu.

Loglardan gerçek kanıt:
    [PERF-LI] Apply click: target=Apply LinkedIn Apply to IT Infrastructure...
    [PERF-LI] Apply clicked but external URL timeout: 6751ms
    LOCAL ATS -> LinkedIn handoff (scanner Apply resolve fallback)

"external URL timeout" = dışarı çıkmadı, çünkü external değildi.


YENİ SINIFLANDIRMA
------------------
Metin artık tek başına delil değil. Sırayla:

  1. aria-label'da "linkedin apply" / "easy apply"      -> EASY
     (logdaki gerçek aria-label bunu içeriyor)
  2. Butonun içinde LinkedIn logosu (linkedin-bug ikonu) -> EASY
  3. Butonun içinde dış-bağlantı ikonu (link-external)   -> EXTERNAL
  4. "Apply on company website" veya ↗ → › » glifi       -> EXTERNAL
  5. Hiçbiri yoksa: sayfada "Responses managed off LinkedIn"
     yazıyorsa EXTERNAL, yoksa EASY

Görüntülerdeki fark tam olarak buydu:
    KCS iT (easy)            : "Apply" + LinkedIn logosu, ikon yok
    Clayton (external)       : "Apply" + dış-bağlantı ikonu,
                               "Responses managed off LinkedIn"


ÖNCELİK KASITLI OLARAK TERS ÇEVRİLDİ
------------------------------------
Hataların maliyeti simetrik değil:

    easy -> external yanlışı : External motor LinkedIn'in kendi modalını
                               doldurmaya çalışır. Kötü.
    external -> easy yanlışı : Bir ilan atlanır. Zararsız.

Belirsizlikte artık güvenli tarafa düşülüyor: easy kazanır.


İKİNCİ AĞ
---------
V54'teki tıklama-sonrası modal tespiti duruyor. Sınıflandırıcı yine de
yanılırsa, navigasyondan sonra LinkedIn modalı görülür ve iş NOT_EASY_APPLY
işaretlenip atlanır. İki bağımsız koruma.


YOL BOYUNCA BULUNAN EK HATA
---------------------------
CTA tanıma regex'inde \bsolicitar\b İspanyolca "Solicitud"u kaçırıyordu;
\bbewerben\b de "bewerbung" varyantını kaçırıyordu. Testim yakaladı,
\bsolicit / \bbewerb / \bcandidat olarak genişletildi.


MUTASYON KANITI
---------------
    LinkedIn logosu kontrolünü kaldır + önceliği geri çevir -> 1 fail
    düz "Apply" varsayılanını external yap (eski davranış)   -> 1 fail
