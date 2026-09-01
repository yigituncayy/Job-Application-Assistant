// The page's own identity, not any mention of a name on it. A blocklist that
// matched the job description would refuse unrelated employers.
const f = require(process.env.EAA_JS_UNDER_TEST);
let fails = 0;
const check = (n,c,d)=>{console.log(`    ${c?'OK  ':'HATA'} ${n}${d?'  '+d:''}`); if(!c) fails++;};

function El(o){
  const e={
    text:o.text||'', cls:o.cls||'', id:o.id||'', tag:o.tag||'div',
    top:o.top===undefined?0:o.top, imgs:o.imgs||[],
  };
  e.innerText=e.text; e.textContent=e.text;
  e.getBoundingClientRect=()=>({top:e.top});
  e.querySelectorAll=()=>e.imgs.map(a=>({getAttribute:k=>a[k]||null}));
  return e;
}
function setup({title='', ogSite=null, chrome=[]}){
  global.document={
    title,
    querySelector:sel=>sel.includes('og:site_name')&&ogSite
      ?{getAttribute:()=>ogSite}:null,
    querySelectorAll:()=>chrome,
  };
}

{ // bildirilen vaka: sol ustte micro1 wordmark
  setup({title:'Apply — Senior Engineer', chrome:[
    El({cls:'logo', text:'micro1', top:12}),
  ]});
  const r = f(['micro1']);
  check('sol ustteki micro1 yakalandi', r === 'micro1', JSON.stringify(r));
}
{ // logo bir resim, metin yok
  setup({title:'Careers', chrome:[
    El({cls:'brand', text:'', top:8, imgs:[{alt:'micro1 logo'}]}),
  ]});
  check('img alt uzerinden yakalandi', f(['micro1']) === 'micro1');
}
{ // sayfa basligi
  setup({title:'micro1 | Application', chrome:[]});
  check('document.title uzerinden yakalandi', f(['micro1']) === 'micro1');
}
{ // og:site_name
  setup({title:'Apply', ogSite:'micro1', chrome:[]});
  check('og:site_name uzerinden yakalandi', f(['micro1']) === 'micro1');
}

// --- YANLIS POZITIF OLMAMALI --------------------------------------------
{ // ilan metninde gecen ad, sayfanin markasi degil
  setup({title:'Senior Engineer — Acme', chrome:[
    El({cls:'logo', text:'Acme', top:10}),
    El({cls:'job-description', text:'You will work with micro1 as a partner', top:900}),
  ]});
  check('ilan metnindeki ad engellemedi', f(['micro1']) === '', JSON.stringify(f(['micro1'])));
}
{ // sayfa altindaki chrome (footer benzeri, top>400)
  setup({title:'Acme Careers', chrome:[
    El({cls:'logo', text:'micro1', top:1200}),
  ]});
  check('sayfa altindaki marka sayilmadi', f(['micro1']) === '');
}
{ // alakasiz isveren
  setup({title:'Acme — Apply', chrome:[El({cls:'logo', text:'Acme', top:5})]});
  check('alakasiz isveren gecti', f(['micro1']) === '');
}
{ // bos liste hicbir seyi engellemez
  setup({title:'micro1', chrome:[]});
  check('bos blocklist engellemiyor', f([]) === '');
}
{ // buyuk/kucuk harf ve bosluk
  setup({title:'  MICRO1   Careers ', chrome:[]});
  check('buyuk harf/bosluk normalize edildi', f(['micro1']) === 'micro1');
}

console.log(fails===0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails===0?0:1);
