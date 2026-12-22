LinkedIn Apply Assistant v3.8 — SHORTLIST AUTOPILOT
=======================================================

AMAÇ
----
Shortlist tarafındaki:
- rol yaz
- ülke yaz
- tarih seç
- sonuçları tek tek seç
- queue'ya ekle
- prefill seç
- approve seç
- submit başlat

akışını günlük kullanım için kaldırmak.

Yeni üretim modu:
  Shortlist AUTOPILOT
    -> kayıtlı hedef ülkeler
    -> kayıtlı dar rol sorguları
    -> birden fazla search
    -> local deterministic fit scoring
    -> ilgisiz/senior ilanları ele
    -> otomatik queue
    -> job-specific salary/work-auth profile
    -> ülkeye göre CV default seçimi (endpoint destekliyorsa)
    -> prefill
    -> risk kontrolü
    -> otomatik approve
    -> start_applying
    -> progress bitene kadar bekle
    -> yeni batch
    -> cycle sonunda bekle ve tekrar ara

KULLANIM
--------
start.bat

[1] Easy Apply
[2] LinkedIn External
[3] Shortlist AUTOPILOT
[4] Easy + External paralel
[5] Tüm 3 kol paralel
[6] Shortlist Manual Center / debug

GUI:
  run_gui.bat

GUI'deki 3. kart artık Shortlist Autopilot'u açar.

NEDEN "SYSTEM AND NETWORK" GİBİ TEK QUERY YOK?
-----------------------------------------------
Shortlist search recall ağırlıklı. Broad bir query çok farklı iş ailelerini
döndürebiliyor. Autopilot bunun yerine ayrı ayrı dar sorgular yapar:

- System Administrator
- Network Engineer
- Infrastructure Engineer
- Systems Engineer
- Cloud Support Engineer
- Technical Support Engineer
- IT Support Engineer
- Microsoft 365 Administrator
- Azure Administrator
- SOC Analyst
- Linux System Administrator
- Data Center Technician

Sonra sonuçları bir kez daha title/snippet üzerinden filtreler.

Örneğin:
  Principal HW System Architect -> REJECT
  Product Owner POS             -> REJECT
  Senior Manager                -> REJECT
  HPE Networking System Engineer-> MATCH
  Linux System Administrator    -> MATCH

HEDEF LOKASYONLAR
-----------------
external_config.json -> shortlist_autopilot.locations

Remote ayrı bir lokasyon olarak aranır.

DEFAULT DAVRANIŞ
----------------
date_posted: month
employment_type: fulltime
max_pages_per_query: 2
max_matches_per_location: 8
max_queued_per_cycle: 30
apply_batch_size: 10
min_match_score: 72
continuous_until_stopped: true
cycle_sleep_seconds: 1800

Lokasyon cursor'u tutulur:
  data/shortlist_autopilot_cursor.json

Böylece her cycle hep Germany'den başlayıp diğer ülkeleri aç bırakmaz.

AUTO APPROVE / RISK KONTROLÜ
----------------------------
Normal prefill'ler otomatik approve edilir.

Aşağıdaki türler pipeline'ı durdurmaz; AUTO_REVIEW_REQUIRED olarak ayrılır:
- desteklenmeyen/şüpheli salary currency
- current salary sorusu
- security clearance/citizenship riskleri
- açık zorunlu yerel dil seviyesi sinyali
- prefill'in manual/unanswered işaretlemesi

Diğer ilanlar başvurmaya devam eder.

Gerçekten "ne olursa olsun approve et" istersen:
external_config.json:
  shortlist_autopilot.skip_risky_prefills = false

Ama default güvenli mod önerilir.

SALARY / WORK AUTH
------------------
Türkiye:
  salary 100000 TRY / ay
  annual açıkça sorulursa 1200000
  work auth yes
  sponsorship no

Türkiye dışı:
  salary 45000 EUR / yıl
  monthly açıkça sorulursa 3750
  work auth no
  sponsorship yes

Başka para birimi açıkça sorulursa otomatik kötü değer göndermek yerine
AUTO_REVIEW_REQUIRED.

CV POLICY
---------
Shortlist endpoint manage_resumes/set_default destekliyorsa:

Default:
  Candidate_CV.pdf

Netherlands / Belgium / Ireland / United Kingdom:
  Candidate_CV_International.pdf

Prefill sonrası normal CV default'a geri döndürülür.

Endpoint bu action'ı sunmuyorsa başvuruyu crash ettirmez; warning verir ve
Shortlist'teki mevcut default ile devam eder.

LINKEDIN EXTERNAL SHORTLIST DAHA OTOMATİK
-----------------------------------------
LinkedIn External içindeki Shortlist route'u da artık safe prefill'leri
otomatik approve eder ve page pipeline devam eder.

Shortlist queue bir ATS URL'sini reddederse ilan kaybolmaz:
  LOCAL_PENDING
rotasına düşürülür ve Local ATS fallback işleyebilir.

MANUAL CENTER
-------------
Eski arama/seçme ekranı silinmedi.
Debug/elle kullanım için:
  start.bat -> 6

TEST
----
Bu release oluşturulmadan önce ilgili regression suite:
  34 tests -> OK

Easy Apply core akışı bu patch'te değiştirilmedi.
