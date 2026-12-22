V97 — YENİDEN-YAZMA KORUMASI / SEKME MODU / DROPDOWN SÜPÜRME
============================================================

V96'nın üzerine. Değişen 6 dosya:

    app/external/local_engine/form_engine.py
    app/external/local_engine/ats/base.py
    app/external/local_engine/ats/generic.py
    app/external/local_engine/ai/config.py
    app/external/local_fallback.py
    app/external/external_config.json

    python -m pytest tests -q   -> 34 passed, 19 subtests

Eksik dosya YOK; ağaç tam (80 .py, 45.077 satır).


1) "DOĞRU YAZIYOR AMA ONAYLAYAMIYOR, YAZMAYA DEVAM EDİYOR"
---------------------------------------------------------
Bu sadece zaman kaybı değil, KALICI BOZULMA üretiyordu:

  1. Motor "+905301234566" yazar
  2. Widget yeniden biçimlendirir: "+90 530 123 4567"
  3. Katı eşleşme tutmaz -> yeniden deneme
  4. Çoğu ATS input'u EKLEMELİ davranır
     -> "+90 530 123 4567+905301234566"
  5. Bu değer doğrulamayı BİR DAHA ASLA geçemez

Yani ikinci deneme, ilk denemenin başarısını yok ediyordu.

Artık yeniden yazmadan ÖNCE karar veriliyor (_settle_before_retype):
  - anlamlı biçimde doğruysa           -> KABUL, yeniden yazma yok
  - telefon rakamları eşleşiyorsa      -> KABUL
  - dolu ama farklıysa                 -> ÖNCE TEMİZLE, sonra yaz

Temizleme React state'ini de günceller (native value setter + input/change
event). Düz el.value='' React kontrollü input'larda işe yaramaz.


2) SEKME MODU
-------------
SIRA: Playwright görsel sekme sırasını doğrudan VERMEZ; context.pages
oluşturma sırasını verir. Sekmeleri sırayla açtığında ikisi aynıdır.
Sıra artık açıkça kontrol ediliyor ve yazdırılıyor. Ters istersen:

    "manual_tabs": { "tab_order": "right_to_left" }

FORM ZATEN AÇIKSA APPLY ARAMA: assume_form_open bayrağı eklendi, sekme
modunda otomatik açık. Karar yapısal — görünür kontrol sayısı VE başvuru
semantiği (first name / e-posta / özgeçmiş ...). Landing sayfasındaki
"hızlı iletişim" kutusu bu eşiği geçemez.

Log'da: "-> form zaten açık; Apply araması atlanıyor"


3) DROPDOWN: SIRALI SÜPÜRME
---------------------------
DÜZELTME: önceki mesajımda "kaydırma stratejisi yok" demiştim, YANLIŞTI.
Strateji 4 zaten var ve oran tabanlı sıçrama yapıyor.

Gerçek boşluk şu: oran tahmini ALFABETİK sıralamayı varsayıyor ve yalnızca
~5 nokta örnekliyor (0 / .25 / .5 / .75 / 1). Keyfi sıralı listelerde
("How did you hear about us?", deneyim seviyesi, departman) tahmin işe
yaramıyor ve aradaki seçenekler HİÇ görülmüyordu.

Eklenen strateji 4b: listeyi 0.12'lik adımlarla baştan sona süpürür, her
adımda görünür seçenekleri dener. Sıralamadan bağımsız.

Sınırlı: 12 adım, 3.5 saniye bütçe, liste sonu (atEnd) ve takılma
(aynı içerik iki kez) tespiti. Çözülemeyen widget işi kilitlemez.
Yalnızca listeyi kaydırır, sayfayı asla.

Sıra: süpürme ÖNCE (ucuz, deterministik), oran tahmini SONRA.


4) KULLANILMAYAN MODELLER
-------------------------
DeepSeek ve Compound config'de yoktu ama config.py HER AÇILIŞTA otomatik
enjekte ediyordu — sadece ortamda anahtar bulunması yetiyordu. Router'a ölü
dal ekliyor ve hata ayıklamayı zorlaştırıyordu.

Artık opt-in:
    ENABLE_DEEPSEEK=1
    ENABLE_GROQ_COMPOUND=1

Aktif rotalar yalnızca Groq (qwen3.6-27b + gpt-oss-120b).


MUTASYON KANITI
---------------
    yeniden-yazma korumasını kaldır  -> 2 fail
    form-açık kontrolünü kapat       -> 2 fail
    süpürmeyi devre dışı bırak       -> 1 fail
    süpürme sınırını kaldır          -> 1 fail

Not: son mutasyon ilk denemede ISIRMADI — testim sabitin yalnızca TANIMLI
olmasına bakıyordu, KULLANILDIĞINA değil. Assertion sıkılaştırıldı.


BİLİNEN SINIR
-------------
form_engine.py 10.589 satır. V53'te 4.155'ti. Bölünmesi gereken doğal
sınırlar: alan çıkarımı / doldurma-doğrulama / dropdown çözümleme /
telefon-ülke / dosya yükleme. Bir sonraki iş bu olmalı.
