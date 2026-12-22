# LinkedIn Apply Assistant v4.4 — Solid External pass

Bu patch Easy Apply core dosyalarına dokunmaz. External + Shortlist tarafındaki son canlı testlerden çıkan maddeleri birlikte ele alır.

## 1. Role göre Cover Letter

Üç cover letter patch içinde `assets/cover_letters/` altında bulunur ve Desktop da fallback search path olarak kalır.

Seçim:
- Cloud / DevOps / platform / IaC ağırlıklı roller → `Candidate_CL_Cloud_DevOps.docx`
- IT Support / Service Desk / Helpdesk / Technical Support → `Candidate_CL_IT_Support.docx`
- SysAdmin / Systems / Infrastructure / Network / Linux / M365 admin → `Candidate_CL_Systems_Infrastructure.docx`

ATS file upload Cover Letter / Anschreiben / Motivation alanıysa seçilen DOCX yüklenir. Form cover letter metni istiyorsa DOCX içeriği stdlib ile okunup textarea'ya yazılır.

PDF-only cover-letter upload alanında DOCX zorla yüklenmez; yanlış dosya göndermek yerine field recovery/manual'a bırakılır.

## 2. Shortlist ülke araması artık sonsuz hissi vermiyor

Her ülke için artık üç bağımsız sınır var:
- maksimum 8 search call
- maksimum 35 saniye location budget
- 6 ardışık sorguda uygun sonuç yoksa sonraki ülke

Ayrıca aynı/repeated page yeni URL üretmiyorsa pagination kesilir.

Autopilot query listesi gereksiz alias'lardan sadeleştirildi ve 8 ana role indirildi.

## 3. Join.com sağdaki Apply Now / Jetzt bewerben

Dedicated `JoinAdapter` eklendi.

Akış:
job page → Apply Now / Jetzt bewerben → `/apply/authentication` → email → Continue/Weiter → form/account/verification.

Join sayfasındaki pasif:
`This page is protected by reCAPTCHA`
metni artık CAPTCHA sayılmıyor.

Gerçek CAPTCHA ancak görünür challenge / human verification sinyali varsa manual olur.

## 4. External URL bulunamazsa Local dene

Scanner external URL'yi çözemediğinde artık direkt `MANUAL_REVIEW` bırakmaz.

`linkedin_handoff` local route oluşturulur:
LinkedIn detail → external Apply kontrolünü tekrar/deep-scroll ara → click → LinkedIn dışına çık → gerçek ATS adapter'ını rebuild et.

Easy Apply görülürse bu fallback onu tüketmez.

## 5. Apply Now sonrası ikinci aşama

Join email-auth flow özel işlendi. Generic CTA motorunda da `Apply later / Später bewerben` application CTA olarak seçilmez.

Danish `Ansøg om dette job` ve ek Nordic CTA varyantları eklendi.

## 6. Cookie banner

OneTrust / Cookiebot / Didomi gibi yaygın CMP ID'leri için direkt selector fallback eklendi.

Danish örnekleri:
- `Afvis alle ikke-nødvendige cookies`
- `Accepter alle cookies`

Ayrıca Swedish/Norwegian/Finnish/Czech/Baltic varyantları genişletildi.

Önce non-essential reject denenir; form bloklanırsa accept-all fallback vardır.

## 7. Bir teknik hata = başvuruyu hemen kapatma yok

Her local job için ayrı technical retry budget var (default 2).

Unexpected exception / UNCONFIRMED sonucu:
- debug capture
- aynı canlı DOM üzerinde adapter rebuild
- yeniden analiz
- ancak retry budget biterse job failed/manual

Form verisini silmemek için ilk recovery'de otomatik page reload yapılmaz.

## 8. Join.com formatı özel destek

Son canlı screenshot'lardaki Join.com layout için dedicated adapter vardır:
- right sidebar Apply CTA
- passive reCAPTCHA notice
- email authentication step
- Continue/Weiter
- account gate'e devam

## 9. Sabit ATS account password

Şifre source/config içine plaintext gömülmez.

Bir kez:
`set_external_password.bat`

çalıştırıp istediğin sabit şifreyi iki kez gir.

Windows'ta DPAPI ile `data/external_runtime/credential_vault.json` içine encrypted default olarak kaydedilir. Bundan sonra YENİ oluşturulan ATS hesaplarında aynı şifre kullanılır.

`require_fixed_account_password=true` olduğu için default password kurulmadan yeni site için random password üretilmez.

Önemli: Daha önce gerçekten oluşturulmuş hesapların eski password'ünü local vault'ta sessizce değiştirmek siteyle senkronu bozar. Bu yüzden mevcut host credentials korunur; sabit şifre yeni hesaplar için uygulanır.

## 10. Account / verification

Guest/manual route hâlâ önceliklidir.

Zorunlu account varsa fixed-password vault kullanılır.

E-mail verification / CAPTCHA / MFA / 2FA bypass edilmez. `account_verification_mode=manual_continue` ile tarayıcıda tamamlayıp ENTER ile tekrar analiz edebilirsin; diğer işler tek bir exception yüzünden kapanmaz.

## Bilerek uydurulmayan alanlar

Street address / postal code gibi profile'da bulunmayan gerçek kişisel veriler otomatik tahmin edilmez. Bir form bunları zorunlu isterse mevcut semantic DB cevabı kullanılır; veri yoksa manual/learned answer gerekir.

## Test

- Python compile: PASS
- Existing External/Shortlist regression + v4.4: **85/85 PASS**
- Yeni v4.4 testleri:
  - passive reCAPTCHA false-positive
  - active CAPTCHA classification
  - Join ATS routing
  - fixed-password DPAPI vault behavior
  - no-random-password when fixed default required
  - role-based 3-way cover letter selection
  - empty Shortlist country early exit / next-country behavior

## Kurulum

ZIP'i:
`C:\linkedin_apply_assistant_v31\`

üzerine overwrite et.

Sonra:
1. `self_test.bat`
2. `set_external_password.bat` (bir kere)
3. `start.bat -> 2` External
4. `start.bat -> 3` Shortlist Autopilot
