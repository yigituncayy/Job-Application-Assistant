// Minimal DOM stub: enough for the selection logic, nothing more.
function El(o){
  const e = {
    tag:o.tag||'button', text:o.text||'', role:o.role||null,
    expanded:o.expanded===undefined?null:o.expanded, label:o.label||null,
    kids:o.kids||[], parentSection:o.parentSection||null, hidden:!!o.hidden,
    clicked:false,
  };
  e.innerText=e.text; e.textContent=e.text;
  e.getAttribute=k=>k==='aria-expanded'?(e.expanded===null?null:String(e.expanded))
                   :k==='role'?e.role:k==='aria-label'?e.label:null;
  e.getBoundingClientRect=()=>e.hidden?{width:0,height:0}:{width:120,height:30};
  e.querySelector=sel=>e.kids.find(k=>sel.split(',').includes(k))||null;
  e.closest=sel=>e.parentSection&&sel.includes(e.parentSection)?{}:null;
  e.click=()=>{e.clicked=true;};
  return e;
}
function run(elements, ...args){
  global.getComputedStyle=()=>({display:'block',visibility:'visible',pointerEvents:'auto'});
  global.document={querySelectorAll:()=>elements};
  const f = require(process.env.EAA_JS_UNDER_TEST);
  return f(...args);
}
module.exports={El,run};
