EXTERNAL V85 - SEMANTIC OWNER / PROVIDER MANIFEST / SHADOW ROOT
===============================================================

UYGULAMA
--------
Bu paket V84 uzerine uygulanacak DELTA pakettir.
ZIP'i proje kok klasorunde acin ve ayni adli dosyalarin uzerine yazin.

DEGISEN DOSYALAR
----------------
- app/external/local_engine/form_engine.py
- app/external/local_engine/ai/form_agent_v2.py
- app/external/local_engine/ai/runtime.py
- tests/test_v85_semantic_owner_manifest_shadow.py

KOK DUZELTMELER
---------------
1. Gorunur ve anlamli soru etiketi artik zayif DOM data/state ipuclarindan ustundur.
   "Are you currently a R&D employee?" sorusu Province / State'e donusemez.

2. Playwright shadow-piercing locator sonucu yalniz gercek acik ShadowRoot icindeki
   kontroller icin kullanilir. Normal DOM alanlari ikinci kez manifest'e eklenmez.

3. Custom dropdown secenekleri butun sayfadan toplanmaz. aria-controls/aria-owns
   ve tiklanan kontrolun geometrisiyle yalniz ona ait popup okunur.

4. Mevcut hedef sirkette calisan olup olmadigi ayri canonical intent oldu.
   Profilde currently_employed=false ise cumle bicimli "I am not an employee..."
   secenegi AI cagrisi olmadan ve gorunur secenekten dogrulanarak secilir.

5. Gemini/OpenAI-uyumlu gateway'in JSON'u metin olarak ikinci kez sarmasi guvenli,
   sinirli bir acma adimiyla kabul edilir. Gecerli plan gereksiz provider zincirine
   dusmez.

6. FULL_SNAPSHOT halen AI'a tam form baglamini verir; fakat modelden tum formu
   tekrar cikti olarak uretmesi istenmez. Runtime semantics-only manifest'i yerel
   olarak kurar ve sonraki alanlarda DELTA baglam kullanir. Bu hem JSON 400
   hatalarini hem tekrar token/input yukunu azaltir.

7. Cloudflare veya baska bir provider gecerli CURRENT_FIELD plani donup manifest
   vermediyse plan artik atilmaz. Mevcut intent/action/option/grounding guvenlik
   kapilarinin tamamindan gecmeye devam eder.

KORUNAN DAVRANISLAR
-------------------
- Easy Apply izolasyonu
- Tek alan -> tek eylem -> canli DOM dogrulamasi
- Submit icin pozitif CTA kaniti
- CAPTCHA/security manual hold; refresh/F5 yok
- Shortlist kapali
- Hassas veya kanitsiz bilgileri uydurmama

DOGRULAMA
---------
- V85 hedefli regresyon: 8/8 basarili
- Ilgili V66-V84 seti: 107 basarili
- Genis cevrimdisi karsilastirma: V84=165, V85=173 basarili
- V85 yeni hata eklemedi
- Kaynak agaci compileall basarili

Bilinen eski test durumu: V66 sponsorship beklentisi ve kaldirilmis HotSkip / bu
ortamda bulunmayan gercek Playwright kosucusuna ait 3 import uyumsuzlugu V84'te
de aynidir ve V85 degisiklikleriyle ilgili degildir.
