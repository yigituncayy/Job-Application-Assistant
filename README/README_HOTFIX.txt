LinkedIn Apply Assistant v3.2.1 HOTFIX

Düzeltmeler:
1) Windows batch dosyasında npx.cmd artık CALL ile çalıştırılıyor.
   Böylece install_external.bat ve self_test.bat npx satırında kapanmıyor.

2) self_test.bat artık mevcut Easy Apply projesindeki eski tests/test_simple_flow.py
   testini çalıştırmıyor. O test Linux /usr/bin/chromium yoluna hard-code edilmiş.
   Easy Apply bütünlüğü verify_easy_core.py SHA-256 kontrolüyle korunmaya devam ediyor.

3) External local ATS salary policy:
   Türkiye:
     - aylık: 100000 TRY
     - yıllık sorulursa: 1200000 TRY
   Türkiye dışı varsayılan:
     - yıllık: 45000 EUR
     - aylık sorulursa: 3750 EUR
     - 40k-45k yıllık hedef aralığı configte kayıtlıdır.
   GBP/USD/SEK/NOK/DKK/PLN/CZK/CHF vb. açıkça farklı para birimi istenirse
   sistem yanlış dönüşüm uydurmaz; mevcut manuel cevap akışına düşer.

Kurulum:
Bu ZIP'in içeriğini C:\linkedin_apply_assistant_v31 üzerine kopyala/overwrite et.
Sonra:
  install_external.bat
  self_test.bat

Beklenen external test sonucu: 16 test OK.

NOT:
Shortlist profilindeki expectedSalary tek global sayıdır; ülkeye göre aylık/yıllık
iki farklı kuralı aynı alanda doğru saklayamaz. Bu nedenle 50000 global değerini
körlemesine kullanmamak gerekir. Shortlist destekli ilanlarda prefill review
aşamasında salary alanını kontrol edeceğiz; local ATS fallback ise bu hotfix ile
ülke/periyot bazlı salary policy kullanır.
