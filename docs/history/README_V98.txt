V98 — SELECT2 VEKİL ALAN / SARKAN ETİKET / AÇIK SEKME SIRASI
============================================================

V97'nin üzerine. Değişen 4 dosya:

    app/external/local_engine/form_engine.py   (2 blok)
    app/external/local_fallback.py             (_confirm_tab_order)
    app/external/external_config.json          (manual_tabs.order_prompt)
    tests/test_v98_select2_surrogate_and_tab_order.py   (YENİ, 10 test)

    844 test koştu -> 17 fail / 7 error
    Bu 17+7 DEĞİŞİKLİKTEN ÖNCE DE AYNI (baseline ölçüldü, birebir aynı küme).
    Yeni arıza: YOK.


1) ASIL HATA: "DOĞRU YAZIYOR AMA DOĞRULAYAMIYOR"
------------------------------------------------
Şikâyet: "Çoğu bilgiyi CV'den çekti ama hiçbir soruyu dolduramadan manuel
veriyor." Bu üç ayrı şikâyet değil, TEK hata.

Kaydedilmiş DOM üzerinde motorun kendi çıkarım script'i çalıştırılarak
kanıtlandı (ultahost.keka.com, 47 alan). Keka telefonu Select2 ile çiziyor:

    <label for="phone">Mobile Phone *</label>        <- for="phone" HİÇBİR
                                                        elemana denk gelmiyor
    <select id="mobilePhone.countryCode" ...>        <- gerçek native select
    <span role="textbox" aria-readonly="true">+90</span>  <- Select2 GÖSTERİM
    <input id="mobilePhone.number" ...>              <- motorun DOLDURDUĞU alan

Çıkarım bu grubu şöyle görüyordu:

    span  -> kind=textarea  label="Mobile Phone *"  value="Select"   (HAYALET)
    span  -> kind=textarea  label="Select"          value="+90"      (HAYALET)
    input -> kind=tel       label="Select"          value="5301234566"

İki ayrı kusur üst üste biniyordu:

  A) role="textbox" + aria-readonly="true" olan GÖSTERİM span'i doldurulabilir
     alan sanılıyordu. İçine yazılamaz, zaten çıkardığımız native select'i
     tekrarlıyordu.

  B) Konteynerde ilk sırada olduğu için grubun <label>'ını ÇALIYORDU. Gerçekten
     doldurduğumuz input, widget'ın placeholder metni olan "Select" ile
     etiketleniyordu.

Zincir: motor input'a 5301234566 yazıyor (ekran görüntüsünde doğru görünüyor)
-> _verify_field yeniden çıkarım yapıyor -> "Mobile Phone" etiketini HAYALET
span'e bağlıyor -> value "Select" okunuyor -> _phone_digits("Select")="" ->
"alan dolu/seçili görünmedi" -> MANUAL_REQUIRED.

47 alanın 4.'sünde ölüyordu. Formun altındaki 7 screening sorusuna hiç
sıra gelmiyordu. "Hiçbir soruyu dolduramadan manuel veriyor" bu demekti.

DÜZELTME 1 — aria-readonly gösterim vekili atlanıyor.
  Native olmayan (INPUT/TEXTAREA/SELECT değil) ve aria-readonly="true" olan
  düğüm alan olarak çıkarılmıyor. contenteditable olan gerçek yazı yüzeyleri
  korunuyor.

DÜZELTME 2 — sarkan <label for="..."> ödünç alınıyor.
  `for` hedefi belgede YOKSA o etiket kimseye bağlı değildir ve bu konteyneri
  adlandırır. Konteynerde tek bir sarkan etiket varsa ödünç alınıyor.
  (Mevcut konteyner-ödünç yolu "grup 2 kontrol sahibi" diye reddediyordu;
  telefon grubu meşru olarak 2 kontrol sahibi: ülke kodu + numara.)

SONUÇ (aynı DOM, aynı script ile ölçüldü):
    hayalet alanlar: 2 -> 0
    input etiketi:   "Select" -> "Mobile Phone *"
    input değeri:    5301234566  (doğrulama artık GEÇİYOR)

Bu yalnız Keka değil: Select2 çok yaygın. Aynı formdaki maaş para birimi
kutusu da aynı desendeydi.


2) YUKARIDAN AŞAĞI SIRAYLA
--------------------------
Zaten öyleydi: çıkarım `dom_order` ile sıralanıyor (form_engine.py:6931) ve
log `[ORDERED] strict field-by-field mode` yazıyor. Görülmemesinin sebebi
4. alanda ölmesiydi. (1) düzeltilince bu da kendiliğinden düzeliyor.


3) AÇIK SEKME SIRASI — ÖLÇÜLMÜŞ GERÇEK
--------------------------------------
"Soldan sağa gitmiyor" doğru. Sebebi ölçüldü, tahmin değil:

    context.pages    -> sekme OLUŞTURMA sırası
    CDP /json/list   -> EN SON KULLANILAN (MRU) sırası
    görsel sekme no  -> CDP'de HİÇ YOK

Deney (Chromium, 4 sekme AAA,BBB,CCC,DDD sırayla açıldı):
    context.pages   : AAA BBB CCC DDD
    /json/list      : DDD CCC BBB AAA
    BBB sonra DDD odaklandıktan sonra /json/list : DDD BBB CCC AAA

Yani hiçbiri senin gördüğün soldan-sağa sıra değil; üstelik bir sekmeyi
sürükleyip taşımak ikisini de değiştirmiyor. Görsel sıra TÜRETİLEMEZ,
verilmesi gerekir.

Bu yüzden liste numaralanıp sıra sana soruluyor:

    ENTER   = listedeki sıra
    r       = ters
    3,1,2   = kendi sıran (yazmadıkların sona eklenir, ASLA düşürülmez)

Kapatmak için: manual_tabs.order_prompt = false


4) APPLY DÜĞMESİ ARAMASI
------------------------
V97'deki assume_form_open zaten çalışıyor; log'da
"-> form zaten açık; Apply araması atlanıyor" görülüyor.

Workday sekmesindeki "[STARTER-VERIFY] ... Form engine withheld" AYRI bir
durum ve DOĞRU davranış: o sayfa Create Account/Sign In kapısıydı (5 alan,
2 parola). Hesap açma otomatik yapılmaz.


MUTASYON KANITI
---------------
    aria-readonly vekil korumasını kaldır -> 2 fail
    sarkan etiket bloğunu geri al         -> 2 fail
    bahsedilmeyen sekmeyi sessizce düşür  -> 1 fail
    hepsi geri konunca                    -> 10/10 OK


YAPILMADI (bilerek)
-------------------
- form_engine.py BÖLÜNMEDİ. Bölme bu hataların hiçbirini düzeltmezdi;
  hatalar mantık hatasıydı, dosya boyutu değil. Ayrıntı ve öneri için
  konuşmaya bakın.
- Forma başlama süresi optimize edilmedi. Log'daki ham sayılar:
  initial field extraction 965ms, landing cookie/security precheck 1262ms,
  adapter build 177ms. Ayrı bir iş.
- Mevcut 17 fail / 7 error DÜZELTİLMEDİ; bunlar V98 öncesinden geliyor
  (çoğu kaynak-metin iddiası ve manifest hash'i kaymış eski testler).
  Ayrıca pytest ortamda kurulu değil; 3 test modülü bu yüzden import
  edilemiyor (test_v75, test_v76, test_v87).
