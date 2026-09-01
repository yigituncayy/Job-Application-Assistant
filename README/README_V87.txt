EXTERNAL V87 - MULTI-STEP FILE RECEIPT & PROVIDER QUARANTINE
===========================================================

Bu paket V86 üzerine uygulanacak DELTA güncellemedir.
Yalnız V87'de değişen dosyaları içerir; veritabanı, profil, CV, API anahtarı
ve kullanıcı ayarları içermez.

KÖK NEDEN
---------
JOIN ve benzeri çok adımlı ATS'ler set_input_files işleminden hemen sonra
bir sonraki belge inceleme/onay sayfasına geçebiliyor. Eski dosya input'u DOM'dan
kaybolduğu için motor başarılı yüklemeyi hata sanıyor, geçmiş CV alanını bütün AI
sağlayıcılarına tekrar tekrar soruyordu. Cloudflare logu bu zincirin son görünür
adımıydı; asıl sorun Cloudflare modeli değildi.

Ayrıca DeepSeek HTTP 402 / Insufficient Balance cevabı genel 4xx olarak ele
alınıyor ve JSON uyumluluk denemesi adıyla aynı istek ikinci kez gönderiliyordu.

V87 DÜZELTMELERİ
----------------
- Dosya yüklemesi sonrası eski kontrol kaybolursa canlı sonraki adım kanıtı aranır.
- Kabul için birlikte şu kanıtlar gerekir:
  * dosyaya özgü Remove/Delete eylemi,
  * belge/önizleme kanıtı veya görünen dosya adı,
  * görünür Next/Continue/Weiter türü ileri eylem.
- Canlı "Resume/CV required" hatası varsa geçiş asla başarılı sayılmaz.
- Doğrulanmış geçiş [STEP-RECEIPT] olarak kaydedilir ve CV alanı AI zincirine
  gönderilmeden güncel adım işlenir.
- Sağlayıcı sayısı azaltılmadı; AI sayfa analizi ve fallback gücü korunur.
- DeepSeek 402/Insufficient Balance tek gerçek HTTP isteğinden sonra bir saatlik
  ortak karantinaya alınır. Bakiye eklendikten sonra programı yeniden başlatmak
  karantinayı temizler.
- Field-only relaxed JSON retry yalnız kanıtlı structured-output/JSON contract
  hatalarında çalışır. Bakiye, request-too-large ve sıradan 4xx hataları tekrar
  gönderilmez.

BEKLENEN LOG
------------
Başarılı otomatik dosya/adım geçişinde:

  [STEP-RECEIPT] CV / Resume: upload accepted; control moved to review/next step

Bu satırdan sonra motor eski CV alanını Groq/DeepSeek/Gemini/Compound/
Cloudflare'a sormadan canlı yeni sayfaya devam eder.

KURULUM
-------
1. Programı kapatın.
2. ZIP içeriğini V86 kurulu proje köküne çıkartın.
3. Dosyaların üzerine yazılmasına izin verin.
4. Programı normal şekilde başlatın.

DOĞRULAMA
---------
- V87 odaklı + V83-V86 regresyon seti: 37/37 geçti.
- Geniş çevrimdışı takım: 896 test geçti.
- Kalan 5 eski beklenti hatası ve 8 Playwright import sorunu V86 tabanında da
  aynen mevcuttur; V87 yeni geniş-suite hatası eklememiştir.
- Değişen üretim dosyaları Python parse/compile kontrolünden geçti.

