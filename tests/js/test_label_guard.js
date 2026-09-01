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

console.log(fails===0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails===0?0:1);
