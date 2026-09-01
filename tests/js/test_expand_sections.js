const {El, run} = require('./domstub.js');
let fails = 0;
function check(name, cond, detail){
  console.log(`    ${cond?'OK  ':'HATA'} ${name}${detail?'  '+detail:''}`);
  if(!cond) fails++;
}

// --- 1. SAP ekranindaki gercek durum -------------------------------------
{
  const expandAll = El({text:'+ Expand all sections'});
  const collapseAll = El({text:'- Collapse all sections'});
  const profile = El({text:'Profile Information', expanded:false});
  const jobinfo = El({text:'Job-Specific Information', expanded:false});
  const apply = El({text:'Apply'});
  const save  = El({text:'Save'});
  const r = run([expandAll, collapseAll, profile, jobinfo, apply, save]);
  console.log('  [SAP formu]', JSON.stringify(r));
  check('Expand all tiklandi', expandAll.clicked);
  check('Collapse all tiklanmadi', !collapseAll.clicked);
  check('Apply tiklanmadi', !apply.clicked);
  check('Save tiklanmadi', !save.clicked);
  check('strategy=expand_all', r.strategy==='expand_all');
}

// --- 2. Expand-all yoksa tek tek basliklar --------------------------------
{
  const profile = El({text:'Profile Information', expanded:false});
  const jobinfo = El({text:'Job-Specific Information', expanded:false});
  const open    = El({text:'My Documents', expanded:true});
  const submit  = El({text:'Submit application', expanded:false});
  const r = run([profile, jobinfo, open, submit]);
  console.log('  [baslik modu]', JSON.stringify(r));
  check('Profile acildi', profile.clicked);
  check('Job-Specific acildi', jobinfo.clicked);
  check('Zaten acik olana dokunulmadi', !open.clicked);
  check('Submit REDDEDILDI', !submit.clicked);
  check('clicked=2', r.clicked===2, `(${r.clicked})`);
}

// --- 3. Combobox/alan kontrolleri korunmali -------------------------------
{
  const combo   = El({text:'Country', expanded:false, role:'combobox'});
  const inCombo = El({text:'Select', expanded:false, parentSection:'[role="combobox"]'});
  const withInp = El({text:'Address', expanded:false, kids:['input']});
  const header  = El({text:'Work Experience', expanded:false});
  const r = run([combo, inCombo, withInp, header]);
  console.log('  [alan koruma]', JSON.stringify(r));
  check('combobox acilmadi', !combo.clicked);
  check('combobox icindeki acilmadi', !inCombo.clicked);
  check('input tasiyan acilmadi', !withInp.clicked);
  check('gercek baslik acildi', header.clicked);
}

// --- 4. Gorunmez ogeler ve sinir ------------------------------------------
{
  const hidden = El({text:'Hidden Section', expanded:false, hidden:true});
  const many = Array.from({length:10}, (_,i)=>El({text:`Section ${i}`, expanded:false}));
  const r = run([hidden, ...many]);
  console.log('  [sinir]', JSON.stringify({clicked:r.clicked}));
  check('gorunmez atlandi', !hidden.clicked);
  check('en fazla 6 tiklama', r.clicked===6, `(${r.clicked})`);
}

console.log(fails===0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails===0?0:1);
