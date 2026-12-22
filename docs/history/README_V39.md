LinkedIn Apply Assistant v3.9
SHORTLIST APPROVE RECOVERY + DE/LOCAL SCROLL AUTOMATION
=======================================================

Bu patch Easy Apply core'a dokunmaz.

1) SHORTLIST APPROVE 500 FIX
----------------------------
Görülen hata:
  Convex /mcp/queue/approve failed (500): Internal server error

Düzeltmeler:
- Queue her approve öncesi yeniden okunur.
- URL üzerinden sunucudaki GERÇEK queue ID yeniden çözülür.
- Eski parser'ın kaçırdığı "ID: ..." satırları artık okunur.
- Aggregate hosted endpoint için context içine jobId/queueId/URL eklenir.
- 500/502/503/504 için retry + queue-state verification yapılır.
- Server mutation yapıp yine 500 döndürürse, queue "approved" olmuşsa başarılı sayılır.
- Sadece hedef job queue'daki TEK pending job ise son güvenli fallback olarak approve_all denenebilir.
- External LinkedIn route'unda Shortlist approve 5xx kalıcıysa ilan kaybolmaz:
    SHORTLIST -> LOCAL_PENDING
  yapılıp bizim local ATS motoruna aktarılır.
- Shortlist Autopilot bir approve server hatasında tüm cycle'ı durdurmaz.

2) LOCAL EXTERNAL: DERİN SCROLL / LAZY CTA
------------------------------------------
Yeni application sayfası açıldığında buton ilk ekranda görünmüyorsa artık hemen
manual checkpoint'e düşmez.

Motor:
- mevcut görünür CTA'ları arar
- bulamazsa sayfayı kademeli aşağı kaydırır
- büyük nested scroll container'ları da kaydırır
- lazy-loaded içeriğin gelmesini bekler
- cookie banner'ı tekrar kontrol eder
- her adımda CTA'yı yeniden arar
- en sonda güçlü /apply /application /bewerbung /candidat /sollicit href'lerini
  fallback olarak tarar

Default:
  14 scroll pass
  400 ms lazy-load wait

3) ALMANCA + AVRUPA CTA'LARI
----------------------------
Eklenen örnekler:
German:
  Jetzt bewerben
  Online bewerben
  Hier bewerben
  Direkt bewerben
  Bewerbung starten
  Bewerbung fortsetzen
  Zur Bewerbung
  Weiter zur Bewerbung
  Zum Bewerbungsformular
  Nächster Schritt
  Weiter
  Fortfahren
  Bewerbung absenden / einreichen

Italian:
  Candidati / Candidati ora / Continua / Avanti / Invia candidatura

French:
  Postuler / Postuler maintenant / Continuer / Suivant / Envoyer candidature

Dutch:
  Solliciteren / Solliciteer nu / Doorgaan / Volgende / sollicitatie versturen

Spanish:
  Solicitar / Postularme / Inscribirme / Continuar / Siguiente / Enviar solicitud

Portuguese:
  Candidatar-se / Continuar / Próximo / Enviar candidatura

Polish/Czech/Nordic:
  Aplikuj / Dalej / Kontynuuj / Pokračovat / Ansök / Søk / Søg

Ayrıca başarı ekranı tespiti de bu dillerde genişletildi.

4) ALMANCA FORM SORULARI
------------------------
Answer engine genişletildi:
- Führerschein
- Kündigungsfrist
- frühestmöglicher Eintrittstermin
- Gehaltsvorstellung / Wunschgehalt / Jahresgehalt
- Arbeitserlaubnis / Arbeitsberechtigung
- Visum / Sponsorship
- Umzugsbereitschaft
- Reisebereitschaft
- Homeoffice / vor Ort
- Postleitzahl / PLZ / Wohnort / Anschrift
- Deutschkenntnisse / Sprachniveau
- Datenschutz / Einwilligung / Nutzungsbedingungen
- aktuelle Beschäftigung
- Berufserfahrung

German A1:
  Beginner / A1 -> Grundkenntnisse gibi seçeneklerle eşleştirilebilir.

5) UNKNOWN CUSTOM SITES
-----------------------
auto_submit_unknown_sites artık TRUE.
Ama motor final submit'e gelmeden önce:
- görünür form alanlarını doldurur
- required boş alan kontrolü yapar
- güvenilir final CTA bulur
- security challenge varsa manual checkpoint bırakır

6) TEST
-------
İlgili birleşik regression suite:
  43 tests -> OK

Yeni testler:
- public queue output'tan "ID:" parse
- stale queue ID -> fresh ID refresh
- approve endpoint 500 ama server state mutation olmuşsa recovery
- aggregate context içinde queueId/jobId
- German CTA pattern coverage
- German form answers (Führerschein, Berufserfahrung, Deutschkenntnisse)

INSTALL
=======
ZIP içeriğini:
  C:\linkedin_apply_assistant_v31\

üzerine overwrite et.

Sonra:
  self_test.bat

İlk canlı Shortlist test:
  start.bat -> 3 Shortlist AUTOPILOT

İlk local external test:
  start.bat -> 2 LinkedIn External

Not:
Shortlist hosted sunucusu gerçekten 500 üretmeye devam ederse local kod bunu
sunucu içinde düzeltemez; fakat artık yanlış/stale ID ihtimalini temizler,
retry/state verification yapar ve LinkedIn External'da local fallback'a geçer.
