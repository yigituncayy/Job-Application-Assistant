EXTERNAL V91 - FORM OWNERSHIP / STEPPER / REPEATABLE COLLECTIONS
================================================================

Kurulum
-------
Bu paket V90 uzerine uygulanacak DELTA pakettir.
ZIP'i proje kokune cikartin ve dosyalarin uzerine yazilmasina izin verin.
Veritabani, profil, API anahtari veya kullanici verisi pakete dahil degildir.

Kok duzeltmeler
---------------
1. Micro1 sayaclari
   - +/- dugmeleri radio secenegi degil, tek sayisal widget olarak modellenir.
   - Haftalik saat, saatlik ucret ve baslangic gunu ayri semantik islem
     kimliklerine sahiptir; telefon makbuzu/sarmalayici metni bu alanlara sizamaz.
   - Telefon kurtarma yolu sayac koklerini kesin olarak reddeder.
   - Mevcut 1 USD/saat arayuz varsayimi dusuk ama gercekci 12 USD/saat
     politikasiyla duzeltilir; haftalik saat 40, baslangic gecikmesi 0 gundur.

2. Gercek basvuru formu sahipligi
   - Sayfadaki form kokleri kontrol, required, CV/file, basvuru metni ve gercek
     Submit/Apply eylemiyle puanlanir.
   - Footer, newsletter, marketing, login/account bolgeleri agir ceza alir.
   - Alan cikarici ve profil/contact kurtarma yollari yalniz kazanan basvuru
     kokunun icinde calisir.

3. Tekrar eden Work Experience / Education bloklari
   - Work Experience icindeki yerel Add dugmesi, CV'de kalan kayit sayisi kadar
     kontrollu ve sirali bicimde acilir; sayfa genelindeki rastgele Add dugmesine
     tiklanmaz.
   - Collapsed kartlarda siradaki CV kaydi korunur; ilk isveren tekrar tekrar
     yazilmaz.
   - Company Name, Job Title ve Description yalniz Work Experience sahibi ise
     kanonik CV kaydina baglanir.
   - University or School, Degree Name ve Degree Level alanlari profil tabanli
     deterministik egitim intentlerine ayrildi.

4. Sanal / aramali dropdownlar
   - Ilk gorunen 90 secenekte Turkiye veya okul/bolum degeri yoksa deger yok
     sayilmaz. Profil hedefi yazilarak filtrelenir, gercek gorunur secenek
     tiklanir ve framework secimi commit etmeden basarili sayilmaz.
   - Bu bilinen profil alanlari AI kotasi olmasa da modelsiz ilerler; V90'daki
     Groq/Gemini/Cloudflare/Compound/local provider zinciri aynen korunur.

Degisen dosyalar
----------------
- app/external/local_engine/form_engine.py
- app/external/local_engine/ai/form_agent_v2.py
- tests/test_v91_form_ownership_repeatables.py
- README_V91.txt

Dogrulama
---------
- V91 yeni regresyonlari: 7/7 gecti.
- Odakli paket: 97 test gecti; V90'da da bulunan 1 eski beklenti hatasi ayni.
- Genis cevrimdisi karsilastirma:
  V90 = 917 gecti / 10 eski hata / 11 eski ortam-test hatasi
  V91 = 924 gecti / 10 ayni hata / 11 ayni ortam-test hatasi
- Python compileall basarili.
- form_engine.py icindeki 58 gomulu JavaScript blogunun Node soz dizimi temiz.

