// mirrorsNativeControl is what keeps a styled icon from being counted as a
// second choice. Extracted from the production script and run against the
// exact markup Jobvite renders for every Yes/No question.
const fs = require('fs');

const src = fs.readFileSync(process.env.EAA_JS_SOURCE, 'utf8');
const start = src.indexOf('const mirrorsNativeControl =');
if (start < 0) { console.error('mirrorsNativeControl bulunamadi'); process.exit(2); }
let depth = 0, end = -1;
for (let i = src.indexOf('{', start); i < src.length; i++) {
  if (src[i] === '{') depth++;
  else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
}
const mirrorsNativeControl = eval(
  '(' + src.slice(start + 'const mirrorsNativeControl ='.length, end) + ')'
);

let fails = 0;
const check = (n,c)=>{console.log(`    ${c?'OK  ':'HATA'} ${n}`); if(!c) fails++;};

// Minimal element stub: only what the predicate reads.
function el(tag, {role = '', children = [], type = ''} = {}) {
  const node = {
    tag, role, type, children, parentElement: null,
    matches(sel) {
      if (sel === 'input') return this.tag === 'input';
      return sel.split(',').some(part => {
        const t = part.trim();
        if (t.startsWith('input[type=')) {
          return this.tag === 'input' && `input[type="${this.type}"]` === t.replace(/'/g, '"');
        }
        return false;
      });
    },
    querySelector(sel) {
      for (const child of this.children) {
        if (child.matches(sel)) return child;
        const deep = child.querySelector(sel);
        if (deep) return deep;
      }
      return null;
    },
    closest(sel) {
      let n = this;
      while (n) { if (n.tag === sel) return n; n = n.parentElement; }
      return null;
    },
  };
  for (const child of children) child.parentElement = node;
  return node;
}

// --- Jobvite: <label><i role=checkbox/><input type=checkbox>Yes</label> ---
//
// jobs.jobvite.com/asus/job/oN0DAfwK/apply, kosu 20260907-2030. Ikon kendi
// role ve aria-checked'ini tasidigi icin ayri bir kontrol sayildi: her Yes/No
// sorusu iki yerine dort kontrolle geldi ve sponsorluk sorusu ikinci, sahte
// bir radio grubu dogurdu. Sahte grupta yazilabilir kontrol olmadigi icin
// doldurma "Alan DOM'dan kayboldu" ile kosuyu durdurdu.
const icon = el('i', {role: 'checkbox'});
const nativeBox = el('input', {type: 'checkbox'});
el('label', {children: [icon, nativeBox]});
check('kardes suslu ikon dekorasyon sayildi', mirrorsNativeControl(icon) === true);
check('gercek input kontrol olarak kaldi', mirrorsNativeControl(nativeBox) === false);

// --- Sarmalayan ARIA secenegi: <div role=radio><input type=radio></div> ---
//
// Bu sekil zaten ic input atlanarak isleniyor. Sarmalayici da elenirse secenek
// tamamen kaybolur, o yuzden ICEREN dugum dekorasyon degildir.
const inner = el('input', {type: 'radio'});
const wrapper = el('div', {role: 'radio', children: [inner]});
el('label', {children: [wrapper]});
check('native input SARMALAYAN aria secenegi korundu', mirrorsNativeControl(wrapper) === false);

// --- Yaninda hicbir native kontrol olmayan gercek ARIA widget'i ------------
const lone = el('div', {role: 'radio'});
el('label', {children: [lone]});
check('yalniz ARIA secenegi korundu', mirrorsNativeControl(lone) === false);

check('null guvenli', mirrorsNativeControl(null) === false);

console.log(fails===0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails===0?0:1);
