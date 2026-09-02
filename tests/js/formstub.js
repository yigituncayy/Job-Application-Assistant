// A DOM stub with enough of a selector engine for the ACTION-FINDING scripts.
//
// domstub.js models a flat list of buttons, which is all the expand/upload
// scripts read. The submit finders ask structural questions instead -- is this
// control inside a <form>, how many fields does that form hold, is it inside
// the marked application root -- so they need ancestry, attributes and
// :not() support. That is what this adds, and nothing else.

function parseSimple(selector) {
  const raw = selector.trim();
  // A tag name may carry digits: "h3" used to parse as "h" and matched
  // nothing, so a section-heading lookup came back empty in the stub while
  // working perfectly in a browser.
  const tag = (/^([a-zA-Z][a-zA-Z0-9]*)?/.exec(raw) || ['', ''])[1] || '';
  const conditions = [];
  const pattern = /(:not\(\[[^\]]*\]\))|(\[[^\]]*\])/g;
  let match;
  while ((match = pattern.exec(raw.slice(tag.length)))) {
    if (match[1]) conditions.push({negate: true, attr: match[1].slice(6, -2)});
    else conditions.push({negate: false, attr: match[2].slice(1, -1)});
  }
  return {tag: tag.toLowerCase(), conditions};
}

function attrMatches(el, expression) {
  const eq = expression.indexOf('=');
  if (eq === -1) return el.getAttribute(expression) !== null;
  const name = expression.slice(0, eq).trim();
  const want = expression.slice(eq + 1).trim().replace(/^["']|["']$/g, '');
  const have = el.getAttribute(name);
  return have !== null && String(have) === want;
}

function matchesOne(el, simple) {
  if (simple.tag && el.tag !== simple.tag) return false;
  for (const condition of simple.conditions) {
    const hit = attrMatches(el, condition.attr);
    if (condition.negate ? hit : !hit) return false;
  }
  return true;
}

function El(options) {
  const el = {
    tag: (options.tag || 'button').toLowerCase(),
    attrs: Object.assign({}, options.attrs),
    children: [],
    parentElement: null,
    rect: Object.assign({top: 100, left: 0, width: 220, height: 40}, options.rect),
    hidden: !!options.hidden,
    disabled: !!options.disabled,
    clicked: false,
  };
  if (options.type) el.attrs.type = options.type;
  if (options.id) el.attrs.id = options.id;
  if (options.name) el.attrs.name = options.name;
  if (options.role) el.attrs.role = options.role;
  if (options.href) el.attrs.href = options.href;

  el.innerText = options.text || '';
  el.textContent = el.innerText;
  el.value = options.value === undefined ? el.attrs.value : options.value;
  el.type = el.attrs.type;
  el.id = el.attrs.id;
  el.name = el.attrs.name;

  el.getAttribute = key => {
    if (key === 'id') return el.id === undefined ? null : el.id;
    if (key === 'name') return el.name === undefined ? null : el.name;
    const value = el.attrs[key];
    return value === undefined ? null : value;
  };
  el.setAttribute = (key, value) => { el.attrs[key] = String(value); };
  el.removeAttribute = key => { delete el.attrs[key]; };
  el.getBoundingClientRect = () => el.hidden
    ? {top: 0, left: 0, width: 0, height: 0}
    : el.rect;
  el.scrollIntoView = () => {};
  el.click = () => { el.clicked = true; };

  el.matches = selector => selector.split(',').some(
    part => matchesOne(el, parseSimple(part))
  );
  el.closest = selector => {
    let node = el;
    while (node) {
      if (node.matches && node.matches(selector)) return node;
      node = node.parentElement;
    }
    return null;
  };
  el.contains = other => {
    let node = other;
    while (node) {
      if (node === el) return true;
      node = node.parentElement;
    }
    return false;
  };
  el.descendants = () => {
    const out = [];
    for (const kid of el.children) { out.push(kid); out.push(...kid.descendants()); }
    return out;
  };
  el.querySelectorAll = selector => el.descendants().filter(
    node => node.matches(selector)
  );
  el.querySelector = selector => el.querySelectorAll(selector)[0] || null;

  for (const kid of options.kids || []) {
    kid.parentElement = el;
    el.children.push(kid);
  }
  return el;
}

// Installs a document whose root children are `roots`, then loads and calls
// the script under test.
function run(roots, ...args) {
  const all = [];
  for (const root of roots) { all.push(root); all.push(...root.descendants()); }
  global.innerHeight = 900;
  global.getComputedStyle = el => ({
    display: el.hidden ? 'none' : 'block',
    visibility: 'visible',
    opacity: '1',
    overflowY: 'visible',
    pointerEvents: 'auto',
  });
  global.document = {
    querySelectorAll: selector => all.filter(node => node.matches(selector)),
    querySelector: selector => all.filter(node => node.matches(selector))[0] || null,
  };
  delete require.cache[require.resolve(process.env.EAA_JS_UNDER_TEST)];
  const fn = require(process.env.EAA_JS_UNDER_TEST);
  return fn(...args);
}

module.exports = {El, run};
