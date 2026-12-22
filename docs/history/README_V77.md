# V77 - Gemini multimodal fallback ve input optimizasyonu

Bu paket V76 uzerine uygulanacak delta pakettir.

## Zorunlu guvenlik adimi

Sohbette paylasilan eski Gemini anahtarini Google AI Studio'dan iptal et ve
yeni bir anahtar olustur. Eski anahtar bu pakette kullanilmadi, test edilmedi
ve hicbir dosyaya yazilmadi.

Yeni anahtari kurmak icin PowerShell'de proje klasorunden su dosyayi calistir:

```powershell
powershell -NoProfile -File .\tools\setup_gemini_key.ps1
```

Anahtar ekranda gorunmez. Windows kullanici ortaminda `GEMINI_API_KEY` olarak
saklanir. Kurulumdan sonra acik terminali ve programi kapatip yeniden ac.

## Model sirasi

- Standart alan: Groq Qwen -> Groq GPT-OSS -> Gemini 3.7 Flash -> Compound
- Profesyonel uzun metin: Groq GPT-OSS -> Gemini 3.7 Flash -> Qwen -> Compound
- Gorsel kurtarma: Qwen Vision -> Gemini 3.7 Flash

Bir model 429 verdiginde yalniz o modelin kota kovasi beklemeye alinir. Gemini
ayri saglayici oldugu icin Groq kotasindan etkilenmez.

## Input optimizasyonu

- Ilk form analizi tum alan yapisini gorur ancak yalnız mevcut soruyu
  cevaplamak icin gerekli aday ve ilan kanitlarini tasir.
- Sonraki alanlar tam form/CV/ilan yerine semantik manifest + canlı delta alir.
- `known_facts` icinde bulunan ayni metinler aday kanitinda ikinci kez gonderilmez.
- Ayni alan, secenekler ve validation durumu degismediyse mevcut plan cache'i
  kullanilir; yeni model cagrisi yapilmaz.
- Yurutme hala tek alan -> tek aksiyon -> canlı DOM dogrulama -> yeniden gozlem
  seklindedir. Gelecek alan cevaplari toplu uygulanmaz.
