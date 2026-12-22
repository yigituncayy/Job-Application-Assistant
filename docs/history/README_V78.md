# V78 - Gemini schema, Lite fallback ve gorunen secenekler

Bu paket V77 uzerine uygulanacak delta pakettir.

## Gemini duzeltmesi

- `gemini-3.7-flash` birincil guclu Gemini modeli olarak korunur.
- Gemini cevaplari artik alanin gercek JSON Schema sozlesmesiyle istenir.
- Dusunme seviyesi `low` olarak ayarlanir. Bu modeli zayiflatmaz; kisa JSON
  cevabinin dusunme tokenlari tarafindan bogulmasini engeller.
- Guclu model kota, ulasilabilirlik veya bozuk cevap nedeniyle kullanilamazsa
  ayri model kota kovasindaki `gemini-3.1-flash-lite` denenir.
- Siralama: Groq Qwen -> Groq GPT-OSS -> Gemini 3.7 Flash -> Gemini 3.1
  Flash-Lite -> Compound.
- Gorsel kurtarma: Qwen Vision -> Gemini 3.7 Flash -> Gemini 3.1 Flash-Lite.
- Google 429 cevabindaki guvenli kota kimligi/model/retry suresi loglanir;
  ham cevap, prompt veya API anahtari loglanmaz.

## Ekrandaki Clue sorulari

- `Do you speak English comfortably?` profildeki `Professional` English
  seviyesiyle `Yes` olarak, AI cagrisi yapmadan secilir.
- Cumle bicimli sponsorship secenekleri anlamsal olarak siralanir. Turkiye'de
  yasayan ve AB calisma hakki olmayan aday icin Ispanya orneginde
  `I require VISA sponsorship right now` secilir.
- Salary sorusu V74'teki ulke/para birimi/donem politikasini kullanmaya devam
  eder.

## Input optimizasyonu

V77'nin full-form semantic manifest + sonraki alanlarda canli delta modeli
korunur. Ayni CV/ilan/profil metni her alanda tekrar gonderilmez; degismemis
alan planlari oturum cache'inden kullanilir. Fallback saglayiciya yalniz bir
onceki saglayici gercekten kullanilamazsa ayni kompakt olay paketi gider.

## Anahtar kurulumu

Mevcut `GEMINI_API_KEY` Windows kullanici ortaminda tanimliysa yeniden anahtar
girmek gerekmez. Model degiskenlerini de kurmak istersen proje klasorunden:

```powershell
powershell -NoProfile -File .\tools\setup_gemini_key.ps1
```

Anahtar config/ZIP/log icine yazilmaz. Programi ve terminali kurulumdan sonra
yeniden ac.
