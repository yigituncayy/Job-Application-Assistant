V100 — ÜLKE / TELEFON KODU / ŞEHİR / VİZE + GECİKME
====================================================

Değişen dosyalar:
    app/external/local_engine/utils.py            (dial-kod eşleştirme)
    app/external/local_engine/ai/form_agent_v2.py (EMEA vize kapsamı)
    app/external/local_engine/form_engine.py      (şehir commit + rescan maliyeti)
    app/external/local_fallback.py                (sekme sırası önizleme)
    tests/test_country_phone_city_visa.py         (TEK tutulan test, 14 test, 0.02s)


1) TELEFON ÜLKE KODU — "+216 5301234566 / Geçersiz numara"
-----------------------------------------------------------
Kök neden ölçüldü. Eşleştirici dial listesiyle baş edemiyordu:

    find_option('90',     [... 'Tokelau +690' ... 'Türkiye +90' ...])
        -> 'Tokelau +690'     (alt-dize! "90" zaten "+690" içinde)
    find_option('Turkey', [... 'Türkiye +90' ...])
        -> None               (seçeneklerdeki "+90" eki yüzünden
                               canonical_country_option hiçbirini tanımıyordu)

None dönünce motor seçmeyi bırakıp YAZMAYA düşüyordu; ekran görüntüsündeki
"ürkiyeu" bozuk metni ve komşu satırın (Tunus) seçilmesi buradan geliyor.

Eklendi: dial-kod farkındalığı.
  - dial_code_of("Türkiye +90") -> "90", "Germany (+49)" -> "49"
  - liste dial listesi ise eşleşme YALNIZCA dial koduyla yapılır (tam eşit),
    isim benzerliğiyle değil
  - isim verilirse ("Turkey") seçenekten dial eki atılıp isim karşılaştırılır
  - kod bulunamazsa None döner — komşu ülkeyi seçmektense CEVAP VERMEMEK

Artık hepsi '+90' satırını buluyor: '+90', '90', 'Türkiye', 'Turkiye',
'Turkey', 'Türkiye +90'. Düz ülke listeleri ve Yes/No etkilenmiyor.


2) ŞEHİR — "yazıyor ama alttan seçmiyor"
-----------------------------------------
İki ayrı kusur:

  a) BEKLEME BÜTÇESİ. Öneriler ağdan geliyor (Google Places/Algolia/ATS geo).
     Eski bütçe 90+160+260 = 510ms idi; liste gelmeden süre doluyordu.
     Yeni: 90/140/220/300/380/460 (~1.6s), ama tıklama başarılı olur olmaz
     çıkıyor — hızlı widget yavaşlamıyor.

  b) TAB TUŞU HAM METNİ KİLİTLİYORDU. Commit başarısız olunca Tab'a basılıyor,
     popup kapanıyor ve kutuda seçilmemiş "İst" kalıyordu. Motor "alan dolu"
     sanıp geçiyor, form gönderimde reddediyordu.
     Artık öneri listesi AÇIKSA Tab'a basılmıyor; alan onaylanmamış sayılıp
     log'a yazılıyor ki doğrulama/onarım devralsın.


3) VİZE — EMEA ilanında yanlışlıkla "Yes"
------------------------------------------
Mantık zaten "iş Türkiye'deyse sponsorluk yok" diyordu ama Runpod ilanı
EMEA kapsamlıydı, location boştu, bu yüzden profildeki
requires_visa_sponsorship=True kazanıyordu.

EMEA = Europe, Middle East & Africa; Türkiye tanımı gereği içinde. Formun
kendisi "Which country in EMEA are you currently located in?" diye soruyor,
yani insanları bulundukları yerde işe alıyor -> sponsorluk gerekmiyor.

_role_scope_covers_turkiye() eklendi. BİLEREK DAR TUTULDU:
  - "EMEA"  -> kapsıyor sayılır
  - "Europe"/"EU" TEK BAŞINA -> SAYILMAZ. Senin sahip olmadığın AB çalışma
    izni zaten sponsorluğa konu olan şey; orada profilin cevabı geçerli kalır.
  - location'da net bir yabancı ülke varsa (Germany/US/Ireland...) bölgesel
    metin ne derse desin kapsam yok sayılır.

Bunlar yanlış beyan riski taşıyan hukuki sorular; o yüzden kural geniş değil.


4) GECİKME
-----------
Log'da şu üç satır arka arkaya çıkıyordu:

    [PROFILE-BARRIER] repaired=1 ... DOM yeniden taranıyor    x3

Her onarım TAM extract_fields() yeniden taraması tetikliyordu (ölçülen
557–965ms). Üç alanlık bir iletişim bloğu, ilk gerçek soruya gelmeden önce
üç tam yeniden gözlem parası ödüyordu.

Onarımlar birbirinden bağımsız ve ucuz. Artık yakınsayana kadar (en fazla 3
tur) çalışıp TEK yeniden tarama yapılıyor. Aynı DOM yazımları, aynı sıra
garantisi, tipik bir formda ~2 tam tarama (≈1.1–1.9s) tasarruf.

NOT: 2(a)'daki bekleme bütçesi en KÖTÜ durumda gecikme ekler (öneri hiç
gelmezse ~1.6s). Bu bilinçli takas: "şehir/ülke/numaradan bir daha hata
almak istemiyorum" dediğin için doğruluk hıza tercih edildi.


5) SEKME SIRASI
----------------
Kalıcı durum YOK — liste her çalıştırmada context.pages'ten taze okunuyor.
Aynı görünmesinin sebebi Brave'in sekmeleri hep aynı OLUŞTURMA sırasıyla
geri yüklemesi; görsel sıra CDP'de hiç yok (V98'de ölçülmüştü).

Eklenen: sırada "g" seçeneği. Sekmeleri listedeki sırayla ~0.9sn öne getirip
numarasını yazar, böylece "[3]" hangi sekme görebilirsin, sonra sıra tekrar
sorulur.

    ENTER = listedeki sıra | r = ters | g = sekmeleri sırayla göster | 3,1,2


TESTLER
-------
Hepsini silmişsin; sadece bir tane geri kondu:

    tests/test_country_phone_city_visa.py   -> 14 test, 0.018 saniye

Sebebi: "şehir/ülke/numara/vize'den bir daha hata almak istemiyorum" dedin.
Bu dosya tam olarak o dört senaryoyu kilitliyor ve tarayıcı gerektirmiyor,
yani çalıştırmak bedava. Kaynak-metin iddiası yok, gerçek davranış testi.

    .venv/Scripts/python.exe -m unittest tests.test_country_phone_city_visa
