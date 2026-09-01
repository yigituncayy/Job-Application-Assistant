EXTERNAL V60 — FREE-TEXT / CV EVIDENCE ENGINE
=============================================
Base: V59

Kok sorun:
- Recruitee ve benzeri ATS'lerde behavioral/custom application sorulari bazen
  <label for> ile textarea'ya baglanmiyor veya contenteditable rich-text olarak
  render ediliyor.
- Eski extractor etiketsiz + DOM'da required=false gorunen free-text kontrolleri
  dusurebiliyordu. Sonuc: AI-BATCH/CV motoru soruyu hic gormuyordu.

V60:
1. textarea + contenteditable + role=textbox ayni semantic free-text yoluna girer.
2. Etiketsiz/optional gorunen free-text alan artik drop edilmez; cevre metninden
   soru kurtarilir ve AI'ya verilir.
3. Direct/open-tab ATS modunda page body context job.description olarak AI'ya gider.
4. app/external/career_knowledge.json eklendi. Behavioral/role-specific sorular
   profile + work_experience + bu grounded evidence ile cevaplanir.
5. AI behavioral cevaplari Situation-Action-Outcome formatina yonlendirilir;
   olmayan metric/certification/employer/outcome uydurmasi yasaklanir.

Beklenen log:
  [AI-BATCH] Tell us about a time ...: <answer>
veya fallback olarak:
  [AI-FIELD] resolving in order: Tell us about a time ... type=textarea
  [AI-FIELD] ... -> <answer>

Test:
34 passed, 4 subtests passed (V57-V60 targeted regression suite)
Modified Python files compile successfully.
