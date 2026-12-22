V99 — WORKDAY OPAK DEĞER / TÜRKÇE KİMLİK ETİKETLERİ / EASY APPLY'DA AI
======================================================================

V98'in üzerine. Değişen/eklenen dosyalar:

    app/external/local_engine/form_engine.py    (2 okuyucu + kimlik sınıflandırıcı)
    app/answer_engine.py                        (_ask_user önüne tek AI denemesi)
    app/easy_ai.py                              (YENİ, ~190 satır)
    app/external/external_config.json           (ai.easy_apply_answers)
    easy_core_manifest.json                     (answer_engine hash'i güncellendi)
    tests/test_v99_turkish_identity_and_opaque_values.py   (YENİ, 6 test)
    tests/test_v99_easy_apply_ai_fallback.py               (YENİ, 11 test)

    861 test -> 17 fail / 7 error = DEĞİŞİKLİK ÖNCESİYLE BİREBİR AYNI.
    Yeni arıza: YOK.


1) "SEÇTİ AMA KABUL ETMİYOR" — WORKDAY OPAK DEĞER
-------------------------------------------------
Kaydedilen hata mesajı tam olarak şuydu:

    Country (exact structured state did not commit:
     value=c2e3bac5bbbb47b29dfc6e8b56a1586e selected=[])

Workday seçili seçeneği şöyle yazıyor:

    <button value="c2e3bac5bbbb47b29dfc6e8b56a1586e"
            aria-label="Country Türkiye Required">Türkiye</button>

`.value` Workday'in İÇ GUID'i, GÖRÜNEN değer ise buton metni. İki okuyucu da
(`selectedValueFor` ve `_live_control_state`) `node.value || node.innerText`
sırasıyla okuyordu; `||` boş olmayan GUID'de kısa devre yapıp "Türkiye"ye hiç
ulaşmıyordu. Doğrulama "c2e3bac5..." ile "Türkiye"yi karşılaştırıp seçimi
"kaydedilmemiş" sayıyor, alan tekrar tekrar cevaplanıyordu. (Log'da
"How Did You Hear About Us? -> LinkedIn" üç kez arka arkaya.)

Kural: <button> için METİN değerin kendisidir; `.value` bir form-gönderim
ayrıntısıdır. Opak bir hash/UUID de asla görünen değer olamaz.

ÖLÇÜLDÜ (aynı DOM, aynı çıkarım script'i):
    yama öncesi -> value = "c2e3bac5bbbb47b29dfc6e8b56a1586e"
    yama sonrası -> value = "Türkiye"

Yan fayda: tekrar tekrar cevaplama döngüsü ortadan kalktığı için bu formlarda
geçen süre de düşüyor.


2) "AD" ALANINA 3 YAZILMASI — TÜRKÇE KİMLİK ETİKETLERİ
-------------------------------------------------------
Log:
    [FORM-AGENT] role=heavy intent=EXPERIENCE_YEARS action=fill_text value='3'
    ⊞ Ad: 3

`role=heavy` yani bu kararı MODEL verdi. Vermemeliydi: kimlik alanları
_semantic_profile_kind() güvenlik duvarında yakalanıp profilden doldurulur ve
modele hiç gitmez. Ama o sınıflandırıcı İngilizce/Almanca/Felemenkçe/Fransızca/
Lehçe/İtalyanca biliyordu, TÜRKÇE bilmiyordu — sürekli Türk sitelerine
başvururken.

Eklendi (TAM ETİKET eşleşmesiyle, alt-dize değil — "ad" iki harf ve
"address", "ad hoc", "Active Directory" içinde geçiyor):

    ad / adi / adiniz / isim / isminiz            -> first_name
    soyad / soyadi / soyadiniz / soyisim          -> last_name
    ad soyad / ad-soyad / adiniz soyadiniz ...    -> full_name
    e-posta / eposta / e-posta adresi             -> email
    telefon* / cep telefonu / cep no              -> phone

Yanlış-pozitif testi: "Ad hoc survey", "Active Directory", "Additional
information", "Address Line 2" -> hiçbiri kimlik sayılmıyor.


3) VERİTABANLARI — İNCELENDİ, TEMİZ ÇIKTI
------------------------------------------
4 DB (linkedin_apply, external_apply, external_local_memory, ai_repair):

    integrity_check           : hepsi ok
    foreign_key ihlali        : 0
    boş soru / boş cevap      : 0
    yinelenen soru grubu      : 0
    öksüz application_answers : 0
    geri kazanılabilir alan   : 0 KB

DİKKAT — neredeyse veri kaybettiriyordum: `answer='None'` olan 5 satırı çöp
sanıp silmek üzereydim. Kontrol edince LinkedIn'in kendi seçenek listesi
çıktı: ['None','Conversational','Professional','Native or bilingual'].
Çekçe/Rumence için "None" SENİN verdiğin geçerli cevap. Silinmedi.

Gerçekten hatalı tek satır: field_events id=120 (label='Ad', value='3') —
2. maddedeki hatanın izi. Yedek alınıp silindi.
Yedek: scratchpad/external_local_memory.db.bak

Not: answer_memory (tekrar kullanılan gerçek hafıza) zaten tertemizdi —
3 satır, hepsi VERIFIED/MANUAL_CONFIRMED.


4) EASY APPLY'A AI (bilmediği soruda)
--------------------------------------
Tek kanca noktası: AnswerEngine._ask_user(). Terminal sorusundan ÖNCE bir
deneme yapılıyor, olmazsa akış aynen eskisi gibi sana soruyor.

Sözleşme (hepsi testli):
  - soru başına TEK deneme (_ai_attempted seti; tekrar denemelerde model
    bir daha çağrılmaz)
  - model YALNIZCA profildeki gerçeklerden cevaplar; gerçekler belirlemiyorsa
    "UNKNOWN" der -> sana sorulur
  - seçenekli alanda cevap seçeneklerden biriyle BİREBİR eşleşmezse reddedilir
    (eşleşmeyen değer dropdown'a yazılıp sessizce kaybolurdu)
  - profil boşsa model hiç çağrılmaz (uydurmaktan başka şansı olmazdı)
  - provider hatası / timeout / bozuk JSON -> "" -> sana sorulur

Kapatmak için: external_config.json -> ai.easy_apply_answers = false

Neden bu kadar katı: bunlar gerçek iş başvuruları. "Sponsorluk gerekiyor mu?"
sorusuna uydurma cevap yanlış beyandır. Model fikir üretmiyor, senin kendi
verini sorunun diline çeviriyor.


5) YAPILMADI
------------
- Ctrl+Alt+P: mekanizma DOĞRU bağlanmış (RegisterHotKey -> _check_hot_skip ->
  FormEngine._check_cancelled). Sorun mimari: KOOPERATİF. Yalnızca
  _check_cancelled() çağrılan noktalarda duruyor, bunlar da 10.8k satırlık
  motorda ~8 yer. Uzun bir dropdown süpürmesi (3.5s bütçe) veya AI çağrısı
  sırasında tuşa basınca birkaç saniye gecikiyor. Duruyor ama anında değil.
  Anında olması için motorun bekleme çağrılarının tek bir yardımcıdan
  geçmesi gerekir — ayrı ve daha büyük bir iş.

- Gecikme optimizasyonu ayrıca yapılmadı. Log'daki ham sayılar:
  initial field extraction 965ms, landing cookie/security precheck 1262ms,
  adapter build 355ms, ordered field fill 4800ms (2 alan için).
  1. maddedeki düzeltme tekrar-cevaplama döngüsünü kaldırdığı için Workday
  benzeri formlarda dolaylı kazanç var, ama hedeflenmiş bir perf çalışması
  değil.

- easy_core_manifest.json'da app/database.py hâlâ kaymış görünüyor. Bu BENDEN
  ÖNCE olmuş; bilerek dokunmadım, çünkü hash'i güncellemek gerçek bir
  değişikliğin sinyalini silerdi. Kendi değiştirdiğim answer_engine.py'ın
  hash'i güncellendi.
