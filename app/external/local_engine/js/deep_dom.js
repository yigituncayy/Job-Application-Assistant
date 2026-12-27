/* Shared deep-DOM helpers: the composed tree, not just the light tree.
 *
 * WHY THIS FILE EXISTS.
 *
 * Every "is there a form on this page?" probe in this engine was written with
 * document.querySelectorAll, which stops at the first open ShadowRoot. That is
 * fine for the ATSs this project met first (Greenhouse, Lever, Recruitee - all
 * server-rendered HTML) and completely wrong for the design-system ATSs:
 * SmartRecruiters OneClick renders every single input inside an <spl-input>
 * web component, and Oracle Recruiting and LWC-based boards do the same.
 *
 * Measured on a live SmartRecruiters application (REXEL1, 2026-09-07):
 *
 *     document.querySelectorAll(controls)  ->  0 visible controls
 *     deepQueryAll(controls)               -> 14 visible controls
 *     document.body.innerText              -> the form labels are absent
 *
 * With zero controls the engine concluded "this is a landing page", went
 * looking for an Apply CTA, and found the only apply-ish button the light DOM
 * had: "Apply with SEEK". Pressing it navigated to seek.com and the
 * application was gone. Every helper below exists so that cannot happen again
 * on any component-based ATS, named or not.
 *
 * Everything here is read-only and bounded. It is injected as a prelude in
 * front of a caller expression by probe.deep_dom.deep_script().
 */
(() => {
  const NS = (window.__EAA = window.__EAA || {});
  /* Re-install whenever this file changes.
   *
   * The guard used to be `if (NS.deepQueryAll) return;`, which is correct in
   * production and a trap during development: a tab that has been open since
   * before an edit keeps running the old helpers, so a fix appears not to
   * work. Python stamps the build id below with a digest of this file. */
  const BUILD = '__EAA_BUILD__';
  if (NS.__build === BUILD) return;
  NS.__build = BUILD;

  /* Bounds. A careers page with a mega-menu can carry thousands of nodes and
   * these helpers run on the critical path before the first field is filled. */
  const ROOT_CAP = 4000;
  const NODE_CAP = 60000;
  // Elements reached through a <slot> by deepRootsWithin (see there).
  const SLOTTED = new WeakSet();

  const clean = (value) => String(value == null ? '' : value)
    .replace(/[\u200b\u2060\ufeff]/g, '')
    .replace(/ /g, ' ').replace(/[\uE000-\uF8FF]/g, ' ').replace(/\s+/g, ' ').trim();
  NS.clean = clean;

  /* One copy of a label that says itself twice. Oracle's Next button reads
   * "NEXT Next" -- a visible caption plus a screen-reader copy -- and every
   * anchored matcher downstream missed it (see action_words.unecho). */
  NS.unecho = (value) => {
    const text = clean(value);
    if (text.length > 200) return text;
    const match = /^(.+?)(?:\s+\1)+$/i.exec(text);
    return match ? match[1] : text;
  };

  /** document plus every open ShadowRoot reachable from it. */
  NS.deepRoots = () => {
    const roots = [document];
    let scanned = 0;
    for (let i = 0; i < roots.length && roots.length < ROOT_CAP; i++) {
      let all;
      try { all = roots[i].querySelectorAll('*'); } catch (_) { continue; }
      for (const el of all) {
        if (++scanned > NODE_CAP) return roots;
        if (el.shadowRoot) roots.push(el.shadowRoot);
      }
    }
    return roots;
  };

  /** querySelectorAll across the composed tree. Document order within a root. */
  NS.deepQueryAll = (selector, roots) => {
    const out = [];
    for (const root of (roots || NS.deepRoots())) {
      // A slotted element is a root of its own subtree AND a candidate.
      if (SLOTTED.has(root)) {
        try { if (root.matches(selector)) out.push(root); } catch (_) { /* invalid selector */ }
      }
      let found;
      try { found = root.querySelectorAll(selector); } catch (_) { continue; }
      for (const el of found) out.push(el);
    }
    return out;
  };

  /** Every shadow root at or below `node`, and `node` itself.
   *
   * `deepQueryAll(sel, [element])` looks only at that element's LIGHT
   * descendants, because that is what `element.querySelectorAll` means. On a
   * web-component ATS that answers zero for every question about a region:
   * "how many controls does this section hold", "which controls belong to
   * this card". Both were asked, both were answered wrongly, and both are
   * what this exists for.
   */
  //
  // SLOTTED CONTENT IS INSIDE TOO. A UI5 list's <ul role=listbox> holds a
  // <slot>; its rows are the host's light children, assigned to that slot,
  // and are no descendant of the <ul>. Read without them, SuccessFactors'
  // Title list was one row, "Contains Selectable Items Mr Mr s".
  NS.deepRootsWithin = (node) => {
    if (!node) return [];
    const roots = [node];
    const seen = new Set(roots);
    const add = (root) => { if (root && !seen.has(root)) { seen.add(root); roots.push(root); } };
    add(node.shadowRoot);
    const slotted = (slot) => {
      let assigned = [];
      try { assigned = slot.assignedElements({ flatten: true }); } catch (_) { assigned = []; }
      for (const el of assigned) { SLOTTED.add(el); add(el); add(el.shadowRoot); }
    };
    if (node.tagName === 'SLOT') slotted(node);
    let scanned = 0;
    for (let i = 0; i < roots.length && roots.length < ROOT_CAP; i++) {
      let all;
      try { all = roots[i].querySelectorAll('*'); } catch (_) { continue; }
      for (const el of all) {
        if (++scanned > NODE_CAP) return roots;
        if (el.shadowRoot) add(el.shadowRoot);
        if (el.tagName === 'SLOT') slotted(el);
      }
    }
    return roots;
  };

  /** querySelectorAll inside one element, shadow roots included. */
  NS.deepQueryWithin = (node, selector) =>
    NS.deepQueryAll(selector, NS.deepRootsWithin(node));

  /** The host elements above el, innermost first. Empty in the light DOM. */
  NS.hostChain = (el) => {
    const chain = [];
    let node = el;
    for (let depth = 0; node && depth < 24; depth++) {
      const root = node.getRootNode ? node.getRootNode() : null;
      if (!root || root.nodeType !== 11 || !root.host) break;
      chain.push(root.host);
      node = root.host;
    }
    return chain;
  };

  /** closest() that keeps going once it runs out of light-DOM ancestors. */
  NS.closestDeep = (el, selector) => {
    let node = el;
    for (let depth = 0; node && depth < 24; depth++) {
      let hit = null;
      try { hit = node.closest ? node.closest(selector) : null; } catch (_) { hit = null; }
      if (hit) return hit;
      const root = node.getRootNode ? node.getRootNode() : null;
      if (!root || root.nodeType !== 11 || !root.host) return null;
      node = root.host;
    }
    return null;
  };

  /** Rendered, and big enough to be a real control. */
  NS.visible = (el, minWidth, minHeight) => {
    if (!el) return false;
    let rect;
    let style;
    try {
      rect = el.getBoundingClientRect();
      style = getComputedStyle(el);
    } catch (_) { return false; }
    if (!rect || rect.width <= (minWidth || 0) || rect.height <= (minHeight || 0)) return false;
    return style.display !== 'none'
      && style.visibility !== 'hidden'
      && Number(style.opacity || 1) > 0;
  };

  NS.enabled = (el) => Boolean(el)
    && !el.disabled
    && (!el.getAttribute || el.getAttribute('aria-disabled') !== 'true');

  /* A web component keeps the applicant-facing name on the HOST, not on the
   * inner input: <spl-input id="first-name-input" label="First name"> wraps a
   * bare <input> with no name, no aria-label and no placeholder. Reading only
   * the input yields nothing; reading the host yields the question. */
  const HOST_LABEL_ATTRS = ['label', 'aria-label', 'title', 'placeholder',
                            'data-testid', 'data-qa', 'data-automation-id'];

  /** Best available human-readable label for a control, shadow DOM included. */
  NS.labelText = (el) => {
    if (!el) return '';
    const parts = [];
    if (el.getAttribute) {
      parts.push(el.getAttribute('aria-label'), el.getAttribute('title'));
    }

    /* <label for=id> lives in the SAME root as the control it labels, so the
     * lookup has to be rooted at getRootNode(), never at document. */
    const root = el.getRootNode ? el.getRootNode() : document;
    if (el.id && root && root.querySelector) {
      try {
        const lab = root.querySelector('label[for="' + (window.__eaaEsc||CSS.escape)(el.id) + '"]');
        if (lab) parts.push(lab.innerText || lab.textContent);
      } catch (_) { /* CSS.escape rejects some exotic ids */ }
    }
    const wrapping = el.closest ? el.closest('label') : null;
    if (wrapping) parts.push(wrapping.innerText || wrapping.textContent);

    for (const host of NS.hostChain(el).slice(0, 3)) {
      for (const attr of HOST_LABEL_ATTRS) {
        const value = host.getAttribute && host.getAttribute(attr);
        if (value) parts.push(value);
      }
    }
    if (el.getAttribute && el.getAttribute('placeholder')) {
      parts.push(el.getAttribute('placeholder'));
    }
    /* A checkbox's caption is not an attribute of anything: it is the text the
     * component was given. <spl-checkbox>I currently work here</spl-checkbox>
     * renders that through a slot, so neither the inner input nor any label[for]
     * knows it, and the field arrived labelled "checkbox off" -- the values of
     * its type and autocomplete attributes. Ask the host what it says. */
    if (!parts.some((part) => clean(part))) {
      for (const host of NS.hostChain(el).slice(0, 3)) {
        const spoken = clean(NS.deepTextOf ? NS.deepTextOf(host, 200) : host.textContent);
        if (spoken && spoken.length <= 90) { parts.push(spoken); break; }
      }
    }
    const seen = new Set();
    const kept = [];
    for (const part of parts) {
      const text = clean(part).slice(0, 180);
      const key = text.toLowerCase();
      if (text && !seen.has(key)) { seen.add(key); kept.push(text); }
    }
    return kept.join(' ').slice(0, 400);
  };

  /** Everything a matcher may look at to decide what a control is for. */
  NS.semantic = (el) => {
    if (!el) return '';
    const bits = [el.name, el.id, el.type, el.autocomplete, el.placeholder];
    if (el.getAttribute) {
      for (const attr of ['aria-label', 'data-testid', 'data-qa', 'data-field',
                          'data-automation-id', 'autocomplete']) {
        bits.push(el.getAttribute(attr));
      }
    }
    for (const host of NS.hostChain(el).slice(0, 3)) {
      bits.push(host.tagName);
      if (!host.getAttribute) continue;
      for (const attr of ['id', 'name', 'label', 'type', 'autocomplete',
                          'aria-label', 'data-testid', 'data-automation-id']) {
        bits.push(host.getAttribute(attr));
      }
    }
    bits.push(NS.labelText(el));
    return clean(bits.filter(Boolean).join(' ')).toLowerCase().slice(0, 700);
  };

  /* The text a person reads on a button or link.
   *
   * FIRST non-empty source, never a join. A button whose aria-label repeats
   * its own caption would otherwise read "Next Next", and every exact matcher
   * in this engine is anchored -- /^next$/ against "Next Next" is a miss, so
   * the page would report zero forward actions while showing one. */
  NS.actionText = (el) => {
    if (!el) return '';
    /* A STATE MESSAGE PAINTED AT OPACITY 0 IS NOT THE CAPTION. HR4
     * (CanadaOne) keeps "Success!" / "Error!" inside its POST button at
     * opacity 0; innerText read "POST SUCCESS! ERROR!" and no vocabulary knew
     * the button. Drop transparent children before reading. */
    let own = el.innerText;
    try {
      const faded = [...el.querySelectorAll('*')].filter(n => getComputedStyle(n).opacity === '0' && (n.textContent || '').trim());
      if (faded.length) {
        const clone = el.cloneNode(true);
        const all = [...el.querySelectorAll('*')];
        const cloneAll = [...clone.querySelectorAll('*')];
        faded.forEach(n => { const i = all.indexOf(n); if (i >= 0 && cloneAll[i]) cloneAll[i].textContent = ''; });
        own = clone.textContent;
      }
    } catch (_) {}
    const sources = [own, el.value];
    if (el.getAttribute) {
      sources.push(el.getAttribute('aria-label'), el.getAttribute('title'));
    }
    for (const source of sources) {
      const text = NS.unecho(source);
      if (text) return text.slice(0, 200);
    }
    /* A web-component button is a bare <button> inside a shadow root whose
     * only children are <slot>s, and Chrome does not flatten slotted text into
     * that element's innerText: it reads "". The caption the applicant sees is
     * a light-DOM child of the HOST.
     *
     * Measured on SmartRecruiters OneClick: the Next button and both Add
     * buttons all reported innerText "" and textContent "", so a page with a
     * visible Next was counted as having zero forward actions. */
    for (const host of NS.hostChain(el).slice(0, 3)) {
      if (!host.getAttribute) continue;
      const labelled = clean(host.getAttribute('aria-label') || host.getAttribute('label')
        || host.getAttribute('title'));
      if (labelled) return labelled.slice(0, 200);
      const rendered = clean(host.innerText || host.textContent);
      // A host that wraps half the page is a layout element, not this control.
      if (rendered && rendered.length <= 90) return rendered;
    }
    return '';
  };

  /* The composed-tree text walk.
   *
   * body.innerText returns only the light tree, so on a component-based ATS it
   * omits the entire form - which is precisely the text handed to the page
   * supervisor when it answered "landing / click_apply" on a page that was
   * already showing First name, Last name and Email. */
  const TEXT_SKIP = new Set(['STYLE', 'SCRIPT', 'TEMPLATE', 'NOSCRIPT', 'HEAD', 'SVG']);

  /* Composed-tree text of ONE node.
   *
   * `innerText` on a light-DOM ancestor does not include what its
   * web-component children render, so the container holding an application's
   * Experience card read as "Fields marked with * are required. I currently
   * work here Cancel Save" -- every actual question missing, because Title,
   * Company and Office location live inside <spl-input> shadow roots. A
   * section context without the section's questions in it is no context. */
  NS.deepTextOf = (node, limit) => NS.deepText(limit, node);

  /* WHAT ONE OPTION ROW SAYS, AS A PERSON READS IT.
   *
   * deepText joins nodes with newlines, so a suggestion built as
   * <strong>Istanbul</strong>, Turkey reads "Istanbul , Turkey" -- while the
   * widget writes "Istanbul, Turkey" into the box. Measured on Teamtailor:
   * the row was clicked, the commit check compared the two spellings, called
   * a real Google Places selection uncommitted, and the address was searched
   * again from the top. Every reader of a row uses this one function. */
  /* A ROW'S TEXT AS IT READS. deepText puts every text node on its own
   * line, so a search highlight split the word: SuccessFactors draws "Mrs"
   * as <b>Mr</b>s and the row read "Mr s", which matches nothing. Inline
   * boundaries glue, block boundaries and real whitespace separate. */
  NS.inlineText = (root, limit) => {
    const cap = Number(limit || 400);
    let text = '';
    const visit = (node, depth) => {
      if (text.length >= cap || depth > 60 || !node) return;
      if (node.nodeType === 3) { text += node.nodeValue; return; }
      if (node.nodeType === 1) {
        if (TEXT_SKIP.has(node.tagName)) return;
        if (node.tagName === 'SLOT') {
          let assigned = [];
          try { assigned = node.assignedNodes({ flatten: true }); } catch (_) {}
          for (const child of assigned) visit(child, depth + 1);
          return;
        }
        let display = 'inline';
        try {
          const style = getComputedStyle(node);
          if (style.display === 'none' || style.visibility === 'hidden') return;
          display = style.display;
        } catch (_) { /* detached */ }
        const block = !/^inline|^contents$/.test(display);
        if (block) text += ' ';
        if (node.shadowRoot) visit(node.shadowRoot, depth + 1);
        else for (const child of node.childNodes) visit(child, depth + 1);
        if (block) text += ' ';
        return;
      }
      if (node.nodeType === 9 || node.nodeType === 11) {
        for (const child of node.childNodes) visit(child, depth + 1);
      }
    };
    visit(root, 0);
    return text.replace(/\s+/g, ' ').trim().slice(0, cap);
  };

  NS.rowText = (el, limit) => {
    if (!el) return '';
    const label = (el.getAttribute && el.getAttribute('aria-label')) || '';
    // GOOGLE PLACES GLUES ITS TWO HALVES. A .pac-item is <span query>Istanbul
    // </span><span>İstanbul</span> with no space: "Istanbulİstanbul" matched
    // no city on any site using the widget (cezanne, 2026-12-11).
    if (el.classList && el.classList.contains('pac-item')) {
      const query = el.querySelector('.pac-item-query');
      const rest = [...el.children].filter(c => c !== query && !c.classList.contains('pac-icon'))
        .map(c => clean(c.textContent || '')).filter(Boolean);
      const head = clean(query ? query.textContent || '' : '');
      if (head) return [head, ...rest].join(', ').slice(0, limit || 200);
    }
    let own = NS.inlineText(el, limit || 200);
    // A WEB-COMPONENT ROW SAYS ITS TEXT THROUGH NESTED SLOTS. SmartRecruiters'
    // <spl-select-option label="Turkey" value="TR"> renders "Turkey +90" via
    // spl-dropdown-item / spl-truncate slots; the composed walk read "" and
    // the row was dropped for its inner halves.
    if (!clean(own) && el.tagName && el.tagName.includes('-')) {
      own = clean(el.textContent || '').slice(0, limit || 200) || (el.getAttribute('label') || '');
    }
    // The label only adds what the text does not already say ("+93 +93").
    const extra = label && !clean(own).toLowerCase().includes(clean(label).toLowerCase()) ? label : '';
    return String(own + ' ' + extra)
      .replace(/\s+/g, ' ')
      .replace(/\s+([,;:.!?)\]])/g, '$1')
      .replace(/([(\[])\s+/g, '$1')
      .trim();
  };

  NS.deepText = (limit, root) => {
    const cap = Number(limit || 120000);
    const out = [];
    let total = 0;
    const visit = (node, depth) => {
      if (total >= cap || depth > 80 || !node) return;
      if (node.nodeType === 3) {
        const text = clean(node.nodeValue);
        if (text) { out.push(text); total += text.length + 1; }
        return;
      }
      if (node.nodeType === 1) {
        if (TEXT_SKIP.has(node.tagName)) return;
        if (node.tagName === 'SLOT') {
          let assigned = [];
          try { assigned = node.assignedNodes({ flatten: true }); } catch (_) {}
          for (const child of assigned) visit(child, depth + 1);
          return;
        }
        try {
          const style = getComputedStyle(node);
          if (style.display === 'none' || style.visibility === 'hidden') return;
        } catch (_) { /* detached nodes have no style */ }
        /* A host renders its shadow tree; its light children reach the screen
         * only through <slot>, which the branch above follows. Walking both
         * would double every slotted string. */
        if (node.shadowRoot) { visit(node.shadowRoot, depth + 1); return; }
      } else if (node.nodeType !== 9 && node.nodeType !== 11) {
        return;
      }
      for (const child of node.childNodes) visit(child, depth + 1);
    };
    visit(root || document.body || document, 0);
    return out.join('\n').slice(0, cap);
  };

  /* ------------------------------------------------------------------ *
   * THE ACTIVE SURFACE: AN OPEN MODAL OWNS THE PAGE.
   *
   * Every probe above reads "the page" as the whole document. With a modal
   * open that is false: everything behind it is inert, and a person sees one
   * thing, the dialog. Measured on reteinformaticalavoro.it (a Bootstrap
   * .modal over the advert): the census counted nothing in the dialog, the
   * supervisor was shown the advert's actions and answered landing /
   * click_apply, the entry scan chose "Candidati Subito" BEHIND the backdrop,
   * Playwright waited 8 s for a click the overlay intercepted, and the forced
   * retry landed on the backdrop -- which dismisses a Bootstrap modal. Apply
   * re-opened it, and the loop ran until the operator stopped it. The
   * dialog's own questions were never looked at.
   *
   * Modality is decided by HIT-TESTING, not by class names: sample the
   * viewport and ask what a click at each point would reach. A dialog is
   * modal when the page around it is covered -- by a full-viewport wrapper
   * that holds the dialog (Bootstrap, MUI, react-modal, SweetAlert, Magnific,
   * Fancybox) or by an empty backdrop beside it (jQuery UI, Radix, Headless
   * UI). A fixed header, a cookie bar or a chat bubble covers a strip, not
   * the page, and is never a surface. `dialog:modal` says it outright.
   *
   * Two modal layers are deliberately NOT surfaces, so the engine keeps
   * reading them the way it always has: a consent/cookie layer (the cookie
   * handler owns it) and a layer with nothing on it (a spinner, a
   * click-catcher).
   * ------------------------------------------------------------------ */

  const composedParent = (node) => {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const root = node.getRootNode ? node.getRootNode() : null;
    return root && root.nodeType === 11 && root.host ? root.host : null;
  };

  /** root contains el, across shadow boundaries. */
  NS.containsDeep = (root, el) => {
    if (!root || !el) return false;
    try { if (root === el || root.contains(el)) return true; } catch (_) { return false; }
    for (const host of NS.hostChain(el)) {
      try { if (root === host || root.contains(host)) return true; } catch (_) { return false; }
    }
    return false;
  };

  /** The nodes of `list` that hold no other node of `list`, across shadow
   * roots. el.contains() stops at a shadow boundary, so a web-component row
   * (cosmos-option) and the element inside its own shadow both survived and
   * Red Bull's 242 dial codes read as 484 rows -- the cap ended before +90. */
  NS.innermost = (list) => {
    // A ROLE=OPTION ROW IS ONE ROW, WHATEVER IS INSIDE IT. talentglade's dial
    // row <li role="option"> holds <span class="_optionName_">Turkey</span>
    // <span class="_optionCode_">+90</span>; both spans match [class*=option],
    // the "innermost" rule read them as two rows and clicked the "+90" span,
    // which selects nothing -- seven times, on eight jobs (2026-11-05).
    const isRowRole = (n) => !!n && n.getAttribute
      && /^(option|menuitem|menuitemradio|menuitemcheckbox|treeitem)$/.test(n.getAttribute('role') || '');
    // ...and so is a custom element NAMED as one (<spl-select-option>): its
    // shadow parts ("Turkey", "+90") are halves of it, not rows. Climbs
    // across shadow roots; 247 dial rows had read as ~490 and the cap ended
    // before Turkey (SmartRecruiters, Deloitte Nordic 2026-11-07).
    const isRowTag = (n) => !!n && !!n.tagName && /-option$/i.test(n.tagName);
    const up = (n) => {
      const root = n.getRootNode ? n.getRootNode() : null;
      return n.parentElement || (root && root.nodeType === 11 ? root.host : null);
    };
    const all = new Set(list);
    list = list.filter((el) => {
      let node = up(el);
      for (let depth = 0; node && depth < 16; depth++, node = up(node)) {
        if (all.has(node) && (isRowRole(node) || isRowTag(node))) return false;
      }
      return true;
    });
    const members = new Set(list);
    const covered = new Set();
    for (const el of list) {
      let node = el;
      for (let depth = 0; node && depth < 40; depth++) {
        const root = node.getRootNode ? node.getRootNode() : null;
        node = node.parentElement || (root && root.nodeType === 11 ? root.host : null);
        if (node && members.has(node)) covered.add(node);
      }
    }
    return list.filter((el) => !covered.has(el));
  };

  /** What a click at (x, y) would reach, through open shadow roots. */
  NS.hitAt = (x, y) => {
    let el = null;
    try { el = document.elementFromPoint(x, y); } catch (_) { return null; }
    for (let i = 0; el && el.shadowRoot && i < 24; i++) {
      let inner = null;
      try { inner = el.shadowRoot.elementFromPoint(x, y); } catch (_) { inner = null; }
      if (!inner || inner === el) break;
      el = inner;
    }
    return el;
  };

  const SURFACE_CONTENT = 'input:not([type="hidden"]),select,textarea,button,a[href],'
    + '[role="button"],[role="combobox"],[role="textbox"],[contenteditable="true"],iframe';
  const DIALOG_WORDS = /(^|[\s_:-])(modal|dialog|popup|pop-up|lightbox|drawer|offcanvas|off-canvas|flyout|fancybox|mfp|swal2?|overlay|sheet)(?=$|[\s_:-])|modal|dialog|lightbox/i;
  const CONSENT_WORDS = /cookie|consent|onetrust|cookiebot|didomi|usercentrics|truste|quantcast|osano|iubenda|klaro|borlabs|termly|\bcmp\b|cmp[-_]|gdpr/i;

  const classOf = (el) => {
    const raw = el && el.getAttribute ? el.getAttribute('class') : '';
    return String(raw || '');
  };

  /** Something a person could read or press. A spinner has neither. */
  const hasContent = (el) => {
    if (!el) return false;
    let controls = [];
    try { controls = NS.deepQueryWithin(el, SURFACE_CONTENT); } catch (_) { controls = []; }
    if (controls.some((c) => {
      let r;
      try { r = c.getBoundingClientRect(); } catch (_) { return false; }
      return r.width > 0 && r.height > 0;
    })) return true;
    const text = clean(NS.deepTextOf(el, 600)).replace(/[^\p{L}\p{N}]/gu, '');
    return text.length >= 12;
  };

  /** Dialog semantics on the element or just inside it. */
  const saysDialog = (el) => {
    if (!el || !el.getAttribute) return false;
    const role = String(el.getAttribute('role') || '').toLowerCase();
    if (role === 'dialog' || role === 'alertdialog') return true;
    if (el.getAttribute('aria-modal') === 'true' || el.tagName === 'DIALOG') return true;
    return DIALOG_WORDS.test([el.id, classOf(el), el.tagName].join(' '));
  };

  /** A consent layer, by its markup or by what it opens with. */
  const isConsentLayer = (el, cover) => {
    const marks = [];
    for (let n = el, d = 0; n && d < 4; d++, n = composedParent(n)) {
      if (n === document.body || n === document.documentElement) break;
      marks.push(n.id, classOf(n), n.tagName, n.getAttribute && n.getAttribute('aria-label'));
    }
    if (cover) marks.push(cover.id, classOf(cover));
    if (CONSENT_WORDS.test(marks.filter(Boolean).join(' '))) return true;
    let asksApplication = false;
    try {
      asksApplication = NS.deepQueryWithin(
        el, 'input[type="file"],input[type="email"],input[type="tel"],textarea'
      ).length > 0;
    } catch (_) { asksApplication = false; }
    const head = clean(NS.deepTextOf(el, 700)).slice(0, 700);
    return !asksApplication && /\bcookies?\b|\bconsent\b|\bgdpr\b/i.test(head);
  };

  /* A PICKER IS NOT A DIALOG. MUI's Select opens its menu in a Popover --
   * a modal with an invisible backdrop over the whole viewport -- and the
   * form behind it is the very form being filled. A layer whose only content
   * is listbox/menu rows, plus at most the box that filters them, is a
   * dropdown in progress, and the code that opened it owns it. */
  const PICKER_ROWS = '[role="listbox"],[role="menu"],[role="tree"],[role="grid"],'
    + '[role="option"],[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"]';
  const isPickerLayer = (el) => {
    let rows = [];
    try { rows = NS.deepQueryWithin(el, PICKER_ROWS); } catch (_) { rows = []; }
    if (!rows.length && !(el.matches && el.matches(PICKER_ROWS))) return false;
    let own = [];
    try {
      own = NS.deepQueryWithin(
        el, 'input:not([type="hidden"]),select,textarea,[contenteditable="true"]'
      );
    } catch (_) { own = []; }
    return !own.some((c) => {
      if (NS.closestDeep(c, PICKER_ROWS)) return false;
      const role = String(c.getAttribute('role') || '').toLowerCase();
      if (String(c.type || '').toLowerCase() === 'search' || role === 'combobox'
          || role === 'searchbox' || c.getAttribute('aria-autocomplete')
          || c.getAttribute('aria-controls')) return false;
      let r;
      try { r = c.getBoundingClientRect(); } catch (_) { return false; }
      return r.width > 0 && r.height > 0;
    });
  };

  /** The open modal a person is looking at, or null for the whole page. */
  NS.surface = () => {
    const W = innerWidth;
    const H = innerHeight;
    if (!(W > 0 && H > 0) || !document.body) return null;

    let native = null;
    try {
      native = NS.deepQueryAll('dialog[open]').filter((d) => {
        try { return d.matches(':modal'); } catch (_) { return false; }
      }).pop() || null;
    } catch (_) { native = null; }
    if (native && NS.visible(native) && hasContent(native)
        && !isConsentLayer(native) && !isPickerLayer(native)) {
      return native;
    }

    const styles = new Map();
    const styleOf = (el) => {
      if (styles.has(el)) return styles.get(el);
      let s = null;
      try { s = getComputedStyle(el); } catch (_) { s = null; }
      styles.set(el, s);
      return s;
    };
    const inFixedLayer = (el) => {
      for (let n = el, d = 0; n && d < 80; d++, n = composedParent(n)) {
        if (n === document.body || n === document.documentElement) return false;
        const s = styleOf(n);
        if (s && s.position === 'fixed') return true;
      }
      return false;
    };
    /* The first element up from the hit that covers the viewport, when it
     * lives in a fixed layer. An in-flow page container is as wide as the
     * viewport too; it simply is not floating over anything. */
    const coverOf = (hit) => {
      for (let n = hit, d = 0; n && d < 80; d++, n = composedParent(n)) {
        if (n === document.body || n === document.documentElement) return null;
        let r;
        try { r = n.getBoundingClientRect(); } catch (_) { continue; }
        if (r.left <= W * 0.05 && r.top <= H * 0.05
            && r.right >= W * 0.95 && r.bottom >= H * 0.95) {
          return inFixedLayer(n) ? n : null;
        }
      }
      return null;
    };

    const COLS = 7;
    const ROWS = 5;
    const points = [];
    for (let row = 0; row < ROWS; row++) {
      for (let col = 0; col < COLS; col++) {
        const x = (col + 0.5) * W / COLS;
        const y = (row + 0.5) * H / ROWS;
        const hit = NS.hitAt(x, y);
        points.push({ hit, cover: hit ? coverOf(hit) : null,
                      center: row === 2 && col === 3 });
      }
    }

    const tally = new Map();
    for (const p of points) {
      if (p.cover) tally.set(p.cover, (tally.get(p.cover) || 0) + 1);
    }
    if (!tally.size) return null;
    const content = new Map();
    const contentOf = (el) => {
      if (!content.has(el)) content.set(el, hasContent(el));
      return content.get(el);
    };

    /* Wrapper case: the cover holds the dialog. It must say it is one --
     * an app shell pinned to the viewport also covers every point. */
    const wrappers = [...tally.entries()]
      .filter(([el, n]) => n >= points.length * 0.3 && contentOf(el))
      .filter(([el]) => {
        if (saysDialog(el)) return true;
        /* A WRAPPER THAT IS MOSTLY EMPTY AROUND A CENTRED PANEL IS A DIALOG,
         * whatever its classes say. Bending Spoons: Tailwind "fixed top-0
         * left-0 z-[60] flex h-full w-full items-center", no role, no word --
         * the degree editor was read as part of the page behind it, its boxes
         * took the advert's labels and "Add degree" was never pressed. An app
         * shell's clicks land on its content, never on the bare wrapper. */
        const own = points.filter((p) => p.cover === el);
        const bare = own.filter((p) => p.hit === el).length;
        const middle = points.find((p) => p.center);
        if (bare >= points.length * 0.3 && middle && middle.cover === el
            && middle.hit && middle.hit !== el) return true;
        for (const p of points) {
          if (p.cover !== el || !p.hit) continue;
          for (let n = p.hit, d = 0; n && n !== el && d < 40; d++, n = composedParent(n)) {
            if (saysDialog(n)) return true;
          }
        }
        return false;
      })
      .sort((a, b) => b[1] - a[1]);
    if (wrappers.length) {
      const found = wrappers[0][0];
      return isConsentLayer(found) || isPickerLayer(found) ? null : found;
    }

    /* Backdrop case: an empty layer over the viewport that takes the click
     * is a backdrop by definition, and the dialog is what sits above it. */
    const backdrop = [...tally.entries()]
      .filter(([el, n]) => n >= 2 && !contentOf(el))
      .sort((a, b) => b[1] - a[1])
      .map(([el]) => el)[0];
    if (!backdrop) return null;
    const panels = new Map();
    for (const p of points) {
      if (!p.hit || p.cover === backdrop) continue;
      let top = null;
      for (let n = p.hit, d = 0; n && d < 80; d++, n = composedParent(n)) {
        if (n === document.body || n === document.documentElement) break;
        if (NS.containsDeep(n, backdrop)) break;
        top = n;
      }
      if (!top) continue;
      const row = panels.get(top) || { n: 0, center: false };
      row.n += 1;
      row.center = row.center || p.center;
      panels.set(top, row);
    }
    const panel = [...panels.entries()]
      .filter(([el]) => NS.visible(el) && contentOf(el))
      .sort((a, b) => (Number(b[1].center) - Number(a[1].center))
        || (Number(saysDialog(b[0])) - Number(saysDialog(a[0])))
        || (b[1].n - a[1].n))
      .map(([el]) => el)[0];
    if (!panel || isConsentLayer(panel, backdrop) || isPickerLayer(panel)) return null;
    return panel;
  };

  /** Would a click at the centre of el reach el (or its own content)? */
  NS.onTop = (el) => {
    let r;
    try { r = el.getBoundingClientRect(); } catch (_) { return false; }
    if (!(r.width > 0 && r.height > 0)) return false;
    if (r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) {
      return false;
    }
    const x = Math.min(Math.max(r.left + r.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
    const hit = NS.hitAt(x, y);
    if (!hit) return false;
    return hit === el || NS.containsDeep(el, hit) || NS.containsDeep(hit, el);
  };

  /* Behind the open modal. A popup the dialog opened -- a select2 list, a
   * MUI menu, a date picker -- is usually portaled to <body>, outside the
   * dialog but ON TOP of it, and stays live: that is what the hit test is
   * for. Pass `surface` when calling in a loop; null means "no modal". */
  /* THE X ON A FILE CARD IS NOT THE FORM'S BUTTON. Schuberg Philis draws a
   * captionless <button> (type defaults to "submit") beside each file input
   * and its real Next outside the <form>: the two X's were pressed as "next"
   * and removed the CV, then the letter (2026-12-12). A captionless button
   * whose nearest field is one file input, inside that input's own box. */
  NS.fileCardButton = (el) => {
    if (!el || NS.actionText(el)) return false;
    for (let n = el.parentElement, d = 0; n && d < 6; n = n.parentElement, d++) {
      if (n.tagName === 'FORM' || n === document.body) return false;
      const fields = n.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]),textarea,select');
      if (fields.length) return fields.length === 1 && fields[0].type === 'file';
    }
    return false;
  };
  NS.inert = (el, surface) => {
    const s = surface === undefined ? NS.surface() : surface;
    if (!s || !el) return false;
    if (NS.containsDeep(s, el)) return false;
    return !NS.onTop(el);
  };

  /** Rendered, big enough, and not behind an open modal. */
  NS.live = (el, minWidth, minHeight, surface) =>
    NS.visible(el, minWidth, minHeight) && !NS.inert(el, surface);

  /* A styled upload is a transparent <input type=file> laid over the
   * button the applicant sees ("Carica il tuo Cv"). visible() rejects it on
   * opacity alone; it is still the control that receives the file. */
  NS.fileControl = (el, surface) => {
    if (!el || String(el.type || '').toLowerCase() !== 'file') return false;
    let r;
    let s;
    try { r = el.getBoundingClientRect(); s = getComputedStyle(el); } catch (_) { return false; }
    if (!(r.width > 0 && r.height > 0)) return false;
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    return !NS.inert(el, surface);
  };

  /** How the dialog names itself, for logs and for the supervisor. */
  NS.surfaceLabel = (el) => {
    if (!el) return '';
    const named = clean(el.getAttribute && (el.getAttribute('aria-label') || ''));
    if (named) return named.slice(0, 90);
    const ref = clean(el.getAttribute && el.getAttribute('aria-labelledby'));
    if (ref) {
      const node = document.getElementById(ref.split(' ')[0]);
      const text = node ? clean(node.innerText || node.textContent) : '';
      if (text) return text.slice(0, 90);
    }
    let head = null;
    try {
      head = NS.deepQueryWithin(el, 'h1,h2,h3,h4,[class*="title" i],legend')
        .find((node) => NS.visible(node) && clean(node.innerText || node.textContent));
    } catch (_) { head = null; }
    const text = head ? clean(head.innerText || head.textContent)
      : clean(NS.deepTextOf(el, 200));
    return (text || el.tagName.toLowerCase()).slice(0, 90);
  };

  /* "SEND THIS TO MY FRIEND" IS NOT THE APPLICATION. Amentum's job page puts a
   * referral form (Your First Name ... Your friend's information) beside the
   * real one (First Name, Last Name, Email, APPLY -> Workday). The friend form
   * was filled, its button pressed, and four jobs were filed "form complete"
   * without an application (2026-12-24). */
  NS.friendForm = (el) => {
    const form = el && el.closest && el.closest('form,[role="form"]');
    if (!form || form.querySelector('input[type="file"]')) return false;
    if (form.querySelector('[name*="referral" i][name*="email" i],[name*="friend" i],[id*="friend" i]')
        && /\bfriend/i.test(form.innerText || '')) return true;
    return [...form.querySelectorAll('button,input[type="submit"],[role="button"]')].some(b =>
      /\b(?:send|share|e-?mail|tell|refer)\b.{0,24}\bfriends?\b/i.test(clean(b.innerText || b.value || '')));
  };

  /* A LIST LABELLED LIKE ITS CONTROL IS THAT CONTROL'S LIST.
   *
   * Hibob's select is div[role=button][aria-haspopup] named by its <label>;
   * the list it opens is a role=tree in a body-level overlay with
   * aria-labelledby pointing at the SAME label, and no aria-controls on the
   * control. Every reader resolves a control's list through
   * aria-controls/aria-owns and found nothing ("seçenekler=[]"). When such a
   * list appears, the control gets the aria-controls the site left out, so
   * all of them read the right list. Installed once per document. */
  NS.adoptLabelledList = (list) => {
    if (!list || !list.getAttribute) return false;
    const ids = String(list.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    let adopted = false;
    for (const id of ids) {
      const label = document.getElementById(id);
      const controls = [];
      try {
        controls.push(...document.querySelectorAll(`[aria-labelledby~="${CSS.escape(id)}"]`));
      } catch (_) { /* odd id */ }
      if (label && label.tagName === 'LABEL' && label.htmlFor) {
        const target = document.getElementById(label.htmlFor);
        if (target) controls.push(target);
      }
      for (const control of controls) {
        if (control === list || list.contains(control) || control.contains(list)) continue;
        if (!control.matches('[aria-haspopup],[role="combobox"],[role="button"],button,input')) continue;
        if (control.getAttribute('aria-controls') || control.getAttribute('aria-owns')) continue;
        if (!list.id) list.id = `eaa-list-${Math.random().toString(36).slice(2, 9)}`;
        control.setAttribute('aria-controls', list.id);
        control.setAttribute('data-eaa-adopted-list', '1');
        adopted = true;
      }
    }
    return adopted;
  };
  /**
   * The words written right after a bare radio/checkbox, up to the next control
   * or block. PeopleAdmin writes `<input type=checkbox value=4619> Microsoft
   * SharePoint` with no label at all; the options were read as "4618, 4619..."
   * and the model ticked one blind (2026-12-25).
   */
  NS.besideText = (control) => {
    if (!control || !control.matches || !control.matches('input[type="radio"],input[type="checkbox"]')) return '';
    const inline = 'SPAN,B,STRONG,EM,I,FONT,SMALL,A,SUP,SUB,LABEL';
    let said = '';
    for (let n = control.nextSibling; n; n = n.nextSibling) {
      if (n.nodeType === 3) { said += n.data; continue; }
      if (n.nodeType !== 1) continue;
      if (!n.matches(inline) || n.querySelector('input,select,textarea,button')) break;
      said += ' ' + (n.innerText || n.textContent || '');
    }
    said = said.replace(/\s+/g, ' ').trim();
    return said.length <= 300 && /[\p{L}\d]/u.test(said) ? said : '';
  };
  if (!window.__eaaListAdopter && window.MutationObserver && document.documentElement) {
    window.__eaaListAdopter = true;
    const LISTS = '[role="listbox"][aria-labelledby],[role="tree"][aria-labelledby],'
      + '[role="menu"][aria-labelledby],[role="grid"][aria-labelledby]';
    const scan = (node) => {
      if (!node || node.nodeType !== 1) return;
      if (node.matches(LISTS)) NS.adoptLabelledList(node);
      for (const list of node.querySelectorAll(LISTS)) NS.adoptLabelledList(list);
    };
    try {
      new MutationObserver((records) => {
        for (const record of records) {
          for (const node of record.addedNodes) scan(node);
        }
      }).observe(document.documentElement, { childList: true, subtree: true });
      scan(document.documentElement);
    } catch (_) { /* best effort */ }
  }
})();
