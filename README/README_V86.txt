EXTERNAL V86 - PROVIDER PAYLOAD + DEEPSEEK + CASCADE CONTROL

Bu paket V85 uzerine uygulanacak DELTA pakettir.
Easy Apply dosyalarini degistirmez.

Canli hatalarin kok nedeni
--------------------------
- Form Agent'in tam-form yolu GPT-OSS structured JSON 400 hatasinda ayni modeli
  uyumlu JSON modunda yeniden denemiyordu.
- Compound'a her fallback'te tam form + uzun sistem promptu gidiyor ve HTTP 413
  request_too_large olusuyordu.
- Tum provider'lar bittikten sonra ACTIVE-AI ayni DOM/alan imzasi icin zinciri
  yeniden baslatiyor, kullaniciyi tekrar tekrar bekletiyordu.
- Gemini/Groq ayni anda kotaya girdiginde bagimsiz guclu bir provider yoktu.

V86 davranisi
-------------
- Guclu provider'lar formu analiz etmeye devam eder. AI yetenegi kapatilmaz.
- Ilk tam form analizi sonrasi semantik manifest + canli alan delta'si kullanilir.
- Compound, Cloudflare ve yerel Ollama sadece mevcut alan, gorunen secenekler,
  gerekli profil/ilan kaniti ve yakin bagimliliklari alir. Tum form tekrarlanmaz.
- GPT-OSS/Gemini json_validate_failed 400 verirse ayni modele bir kez plain JSON
  uyumluluk istegi gider. Cevap yine intent/action/visible-option/grounding
  guvenlik kapilarindan gecmek zorundadir.
- Ayni alan icin tum provider zinciri biterse 45 saniye ayni zincir tekrarlanmaz.
  DOM, alan degeri, hata veya secenekler degisirse hemen yeni analiz yapilir.
- Yeni fallback sirasi:
  Groq Qwen -> GPT-OSS -> DeepSeek V4 Flash -> Gemini -> Gemini Lite ->
  Compound (compact) -> Cloudflare (compact) -> Ollama qwen3:4b (compact).

DeepSeek kurulumu (opsiyonel)
----------------------------
1. DeepSeek API platformundan bir API key olustur.
2. Proje klasorunde PowerShell ac.
3. Calistir:
   powershell -ExecutionPolicy Bypass -File .\tools\setup_deepseek_key.ps1
4. Anahtari gizli gir ve program/terminali tamamen kapatip yeniden ac.

Anahtar config/ZIP/log icine yazilmaz. DEEPSEEK_API_KEY yoksa DeepSeek sessizce
atlanir. DeepSeek bulut API'si sinirsiz/bedava degildir; bagimsiz, yuksek
eszamanlilikli ve dusuk maliyetli bir fallback'tir.

Yerel Ollama'yi yeniden acma
---------------------------
Proje klasorunde:
  powershell -ExecutionPolicy Bypass -File .\tools\enable_local_ai.ps1

Ollama kurulu ve qwen3:4b mevcut olmali. Model yoksa scriptin gosterdigi:
  ollama pull qwen3:4b
komutunu bir kez calistir. Yerel model ancak tum bulut yollarindan sonra kullanilir.

Beklenen yeni loglar
--------------------
[FORM-AGENT-COMPAT] heavy structured JSON rejected; retrying once with relaxed JSON
[AI-PAYLOAD] role=compound compact_chars=... full_chars=...
[AI-CONTEXT] identical exhausted field suppressed; retry_in=...
[FORM-AGENT] role=deepseek ...

Test
----
- Tum Python agaci compile kontrolunden gecti.
- 115 hedefli provider/router/form-context/education/security regresyonu gecti.
- API anahtari ve canli ucretli istek kullanilmadi.
