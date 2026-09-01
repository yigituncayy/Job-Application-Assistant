// The SuccessFactors upload tile: "+" opens a menu, and only then is a real
// input[type=file] mounted. Picking the wrong item here submits the form.
const {El, run} = require('./domstub.js');
const WANTED = ["upload from device","upload from computer","upload a file",
  "from device","from computer","browse","choose file","select file",
  "cihazdan yukle","dosya sec","vom gerat hochladen","datei auswahlen",
  "telecharger depuis","choisir un fichier","subir desde","elegir archivo"];
let fails = 0;
const check = (n,c,d)=>{console.log(`    ${c?'OK  ':'HATA'} ${n}${d?'  '+d:''}`); if(!c) fails++;};

{ // gercek ekran
  const item   = El({text:'Upload from Device'});
  const apply  = El({text:'Apply'});
  const submit = El({text:'Submit application'});
  const r = run([apply, submit, item], WANTED);
  console.log('  [SAP menusu]', JSON.stringify(r));
  check('Upload from Device tiklandi', item.clicked);
  check('Apply tiklanmadi', !apply.clicked);
  check('Submit tiklanmadi', !submit.clicked);
}
{ // turkce
  const item = El({text:'Cihazdan Yukle'});
  const r = run([item], WANTED);
  check('turkce menu tiklandi', item.clicked, JSON.stringify(r));
}
{ // tehlikeli metinler asla
  const bad = ['Delete resume','Remove file','Withdraw application','Save and continue','Sign out'];
  const els = bad.map(t=>El({text:t}));
  const r = run(els, WANTED);
  check('tehlikeli metinlerin hicbiri tiklanmadi', els.every(e=>!e.clicked) && !r.clicked);
}
{ // gorunmez ve cok uzun metin
  const hidden = El({text:'Upload from Device', hidden:true});
  const long = El({text:'Upload from device and then confirm the terms and conditions below'});
  const r = run([hidden, long], WANTED);
  check('gorunmez atlandi', !hidden.clicked);
  check('40 karakterden uzun metin atlandi', !long.clicked, JSON.stringify(r));
}
console.log(fails===0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails===0?0:1);
