// usableLabelText is what stops a whole-form text blob becoming one field's
// label. Extracted from the production script and run against the exact label
// captured when a run stopped for manual intervention.
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(process.env.EAA_JS_SOURCE, 'utf8');
const start = src.indexOf('const usableLabelText =');
if (start < 0) { console.error('usableLabelText bulunamadi'); process.exit(2); }
// balanced-brace scan to the end of the arrow function
let depth = 0, end = -1;
for (let i = src.indexOf('{', start); i < src.length; i++) {
  if (src[i] === '{') depth++;
  else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
}
const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
const usableLabelText = eval('(' + src.slice(start + 'const usableLabelText ='.length, end) + ')');

let fails = 0;
const check = (n,c,d)=>{console.log(`    ${c?'OK  ':'HATA'} ${n}${d?'  '+d:''}`); if(!c) fails++;};

// --- yakalanan gercek vaka ------------------------------------------------
const captured = fs.readFileSync(path.join(__dirname, 'fixture_label.txt'), 'utf8');
check('yakalanan 1112 karakterlik form metni REDDEDILDI',
      usableLabelText(captured) === '', `(${captured.length} krk)`);

// --- gercek etiketler gecmeli ---------------------------------------------
const good = [
  'I consent to my data being retained for 6 month(s), in line with the Privacy Policy.',
  'What are your salary expectations (gross annual, in EUR)?',
  'First Name',
  'Beklenen maaşınız nedir?',
  'I confirm that I hold citizenship of an EU member state, required for this position.',
];
for (const g of good) {
  check(`gecerli etiket korundu: ${g.slice(0,42)}`, usableLabelText(g) === clean(g));
}

// --- gurultu reddedilmeli -------------------------------------------------
check('"required" reddedildi', usableLabelText('Required') === '');
check('"*" reddedildi', usableLabelText('*') === '');
check('bos reddedildi', usableLabelText('   ') === '');
check('320 karakterden uzun reddedildi', usableLabelText('x'.repeat(400)) === '');

// 140+ karakter VE 3+ alan kelimesi -> form metni
const blob = 'First name Last name Email address Phone number Upload your CV here and '
           + 'tell us about your address so that we can contact you about this role.';
check('140+ krk ve 3+ alan kelimesi reddedildi', usableLabelText(blob) === '', `(${blob.length} krk)`);

// 140+ karakter ama tek alan kelimesi -> gercek uzun soru, korunmali
const longQuestion = 'Please describe your experience administering Linux and Windows servers '
                   + 'in a production environment, including any monitoring you configured.';
check('uzun ama gercek soru korundu', usableLabelText(longQuestion) === clean(longQuestion),
      `(${longQuestion.length} krk)`);

// --- V113: komsu widget'in DEGERI etiket degildir -------------------------
//
// Zoho Recruit telefon satirini [bayrak select][(+90) cipi][numara input]
// olarak dizer. Cip kendi icinde kontrol tasimadigi icin geometrik yedek onu
// etiket sanar ve numara kutusu "(+90)" olarak etiketlenir. Etiket boyle
// olunca PROFILE-FIRST guvenlik duvari alani tanimaz, alan modele duser ve
// model etiketi harfiyen okuyup numara kutusuna 90 yazar.
// Gercek vaka: claranetcareers.zohorecruit.eu, kosu 20260902-043755, e4.
for (const dial of ['(+90)', '(+1)', '+90', '(90)', '( +351 )', '(+ 44)']) {
  check(`cevirme kodu reddedildi: ${dial}`, usableLabelText(dial) === '');
}
for (const ph of ['-None-', 'None', '-Select-', '-- Select --', 'Please select',
                  'Seçiniz', 'Auswählen', 'N/A']) {
  check(`yer tutucu deger reddedildi: ${ph}`, usableLabelText(ph) === '');
}

// Ayni kurallar GERCEK etiketleri yutmamali: alan adi cevirme kodunu veya
// "select"/"none" kelimesini iceriyor olabilir.
const keep = [
  'Phone Number (+90)',
  'Mobile',
  'Country code',
  'Select your country',
  'None of the above',
  'Select all that apply',
  '+90 numaranizi giriniz',
];
for (const k of keep) {
  check(`gercek etiket korundu: ${k}`, usableLabelText(k) === clean(k));
}

console.log(fails===0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails===0?0:1);
