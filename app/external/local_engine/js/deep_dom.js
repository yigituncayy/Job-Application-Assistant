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

  const clean = (value) => String(value == null ? '' : value)
    .replace(/ /g, ' ').replace(/\s+/g, ' ').trim();
  NS.clean = clean;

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
  NS.deepRootsWithin = (node) => {
    if (!node) return [];
    const roots = [node];
    if (node.shadowRoot) roots.push(node.shadowRoot);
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
        const lab = root.querySelector('label[for="' + CSS.escape(el.id) + '"]');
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
    const sources = [el.innerText, el.value];
    if (el.getAttribute) {
      sources.push(el.getAttribute('aria-label'), el.getAttribute('title'));
    }
    for (const source of sources) {
      const text = clean(source);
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
  NS.rowText = (el, limit) => {
    if (!el) return '';
    const label = (el.getAttribute && el.getAttribute('aria-label')) || '';
    return String(NS.deepTextOf(el, limit || 200) + ' ' + label)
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
})();
