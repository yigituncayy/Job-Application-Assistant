(vocab) => {
              // ICON-FONT GLYPHS ARE NOT WORDS. Poolar labels its boxes with
              // Font Awesome characters (U+F007 user, U+F0E0 envelope): "\uf0e0 Mail"
              // was no e-mail field and the name boxes had no name at all.
              // MUI paints an EMPTY list as one zero-width space (Ohio Cat, 2026-12-27).
              const clean = value => String(value || '').replace(/[\uE000-\uF8FF]/g, ' ').replace(/[\u200b\u2060\ufeff]/g, '').replace(/\s+/g, ' ').trim();
              const norm = value => clean(value).toLowerCase();
              // AN INPUT THAT CALLS ITSELF A LISTBOX IS A COMBOBOX. Vuetify 3
              // draws its autocomplete as <input role="listbox" aria-controls>;
              // read as "the search box inside a list" the question was never
              // seen and Lonza's country stayed Germany (2026-12-27).
              for (const box of document.querySelectorAll('input[role="listbox"][aria-controls],input[role="listbox"][aria-expanded]')) {
                box.setAttribute('role', 'combobox');
              }
              // Its frame says listbox too: it OWNS the list, it is not the list.
              for (const frame of document.querySelectorAll('div[role="listbox"][aria-owns],div[role="listbox"][aria-expanded]')) {
                if (frame.querySelector('input[role="combobox"]') && !frame.querySelector('[role="option"]')) frame.setAttribute('role', 'combobox');
              }
              // YES / NO DRAWN AS TWO CLICKABLE DIVS (Paycor "gnewton": 2026-12-25).
              // No input, no role, no state but a class: Continue was pressed three
              // times over two questions nobody had seen. The pair is given the
              // standard names, and the class keeps aria-checked true to the page.
              for (const yes of document.querySelectorAll('div[onclick],span[onclick]')) {
                const plainPick = node => !node.children.length && !node.getAttribute('role') && !node.closest('a,button,label,[role="radiogroup"]');
                if (!/^(yes|no)$/i.test(clean(yes.textContent)) || !plainPick(yes)) continue;
                let box = yes.parentElement, picks = [];
                for (let d = 0; box && d < 3; d += 1, box = box.parentElement) {
                  picks = [...box.querySelectorAll('div[onclick],span[onclick]')].filter(node => /^(yes|no)$/i.test(clean(node.textContent)) && plainPick(node));
                  if (picks.length >= 2) break;
                }
                if (!box || picks.length !== 2 || norm(picks[0].textContent) === norm(picks[1].textContent)
                    || box.querySelector('input:not([type="hidden"]),select,textarea')) continue;
                const asked = [...box.children].find(node => !picks.some(pick => node.contains(pick)) && clean(node.innerText).length > 5);
                if (!asked) continue;
                if (!asked.id) asked.id = 'eaa-pair-' + Math.random().toString(36).slice(2, 9);
                box.setAttribute('role', 'radiogroup');
                box.setAttribute('aria-labelledby', asked.id);
                box.setAttribute('aria-required', 'true');
                const sync = () => picks.forEach(pick => {
                  const on = String([...pick.classList].some(token => /^(is[-_]?)?(selected|checked|active|chosen)$/i.test(token)));
                  if (pick.getAttribute('aria-checked') !== on) pick.setAttribute('aria-checked', on);
                });
                picks.forEach(pick => pick.setAttribute('role', 'radio'));
                sync();
                const watch = new MutationObserver(sync);
                picks.forEach(pick => watch.observe(pick, {attributes: true, attributeFilter: ['class', 'aria-checked']}));
              }
              // A SELECT DRAWN AS A PLAIN DIV (Revolut People): data-name, required and
              // aria-invalid sit on a <div> that says "Select"; no role, no input. The
              // work-permit question was never seen and the form left as complete.
              for (const box of document.querySelectorAll('div[data-name][aria-invalid]:not([role])')) {
                if (box.querySelector('input:not([type="hidden"]),select,textarea,[role="radio"],[role="checkbox"],[contenteditable="true"]')
                    || box.closest('label') || clean(box.innerText).length > 200) continue;
                box.setAttribute('role', 'combobox');
                box.setAttribute('aria-haspopup', 'listbox');
                box.setAttribute('data-eaa-drawn-select', '1');
                if (box.hasAttribute('required')) box.setAttribute('aria-required', 'true');
                const named = document.getElementById(box.parentElement?.getAttribute('aria-labelledby') || '');
                if (!clean(box.getAttribute('aria-label')) && named) box.setAttribute('aria-label', clean(named.innerText));
              }
              // ...AND ONE WITHOUT EVEN THAT: a label whose `for` names no element, over
              // a div of class "select" with an arrow (SoftServe). The required source
              // list was never seen and the form was left as complete.
              for (const name of document.querySelectorAll('form label[for]')) {
                const block = name.parentElement;
                if (!name.htmlFor || document.getElementById(name.htmlFor) || name.control || !block
                    || block.querySelectorAll('label').length !== 1
                    || block.querySelector('input:not([type="hidden"]),select,textarea,button,[role],[contenteditable="true"]')) continue;
                const box = [...block.querySelectorAll('div,span')].find(el => el.querySelector('svg,i,img')
                  && [...el.classList].some(token => /^(?:[\w-]*[-_])?(?:select|dropdown)$/i.test(token)));
                if (!box) continue;
                box.setAttribute('role', 'combobox');
                box.setAttribute('aria-haspopup', 'listbox');
                box.setAttribute('data-eaa-drawn-select', '1');
                box.setAttribute('aria-label', clean(name.textContent));
                if (/\*\s*$/.test(clean(name.textContent))) box.setAttribute('aria-required', 'true');
                // Its rows are born on opening, plain divs too: named as they appear.
                const nameRows = () => {
                  const first = [...block.querySelectorAll('div,li,span')].find(el => !box.contains(el) && !el.children.length
                    && clean(el.textContent) && el.className && [...el.parentElement.children].filter(x => x.className === el.className).length > 1);
                  const list = first && first.parentElement;
                  box.setAttribute('aria-expanded', String(Boolean(list)));
                  if (!list) { box.removeAttribute('aria-controls'); return; }
                  if (!list.id) list.id = 'eaa-list-' + Math.random().toString(36).slice(2, 9);
                  list.setAttribute('role', 'listbox');
                  for (const row of list.children) if (!row.children.length && clean(row.textContent)) row.setAttribute('role', 'option');
                  box.setAttribute('aria-controls', list.id);
                };
                nameRows();
                new MutationObserver(nameRows).observe(block, {childList: true, subtree: true});
              }
              // SAP UI5 SPEAKS ITS OWN DIALECT (Schwarz / Lidl / Kaufland easyapply).
              // Its switch is a role=switch named "Reject", its single-choice table
              // names every radio "Item Selection", and one label ("Zip code / City")
              // sits over two boxes. Same node, standard name: the rest of the engine
              // reads it like any other page. Re-applied each read; UI5 re-renders.
              const ui5Core = (() => { try { return document.querySelector('[data-sap-ui]') && window.sap?.ui?.getCore?.() || null; } catch (_) { return null; } })();
              if (ui5Core) {
                const nameBy = (node, source) => {
                  if (!source) return;
                  if (!source.id) source.id = 'eaa-ui5-' + Math.random().toString(36).slice(2, 9);
                  if (node.getAttribute('aria-labelledby') !== source.id) node.setAttribute('aria-labelledby', source.id);
                };
                for (const sw of document.querySelectorAll('.sapMSwtCont[role="switch"],.sapMSwtCont[data-eaa-ui5-switch]')) {
                  let said = null;
                  for (let up = sw, d = 0; up && d < 3 && !said; d += 1, up = up.parentElement) {
                    const before = up.previousElementSibling;
                    if (before && clean(before.innerText) && clean(before.innerText).length < 600) said = before;
                  }
                  if (!said) continue;
                  sw.setAttribute('data-eaa-ui5-switch', '1');
                  sw.setAttribute('role', 'checkbox');
                  nameBy(sw, said);
                  // The star is drawn by a class on the label, not written in it.
                  if (said.querySelector('.sapMLabelRequired,.requiredFormattedText') || said.matches('.sapMLabelRequired')) sw.setAttribute('aria-required', 'true');
                }
                // A single-choice table is one question, named by the label block before it.
                for (const table of document.querySelectorAll('.sapMListTbl')) {
                  if (!table.querySelector('tr [role="radio"].sapMRb')) continue;
                  let said = null;
                  for (let up = table, d = 0; up && d < 5 && !said; d += 1, up = up.parentElement) {
                    const before = up.previousElementSibling;
                    if (before && clean(before.innerText) && clean(before.innerText).length < 300) said = before;
                  }
                  if (!said) continue;
                  const body = table.querySelector('tbody') || table;
                  body.setAttribute('role', 'radiogroup');
                  nameBy(body, said);
                }
                for (const radio of document.querySelectorAll('tr [role="radio"].sapMRb')) {
                  const native = radio.querySelector('input[type="radio"]');
                  const cell = [...radio.closest('tr').querySelectorAll('td')].find(td => !td.contains(radio) && clean(td.innerText));
                  if (!native?.name || !cell) continue;
                  radio.setAttribute('name', native.name);
                  nameBy(radio, cell);
                }
                // ONE "A / B" LABEL OVER A ROW OF BOXES ("Zip code / City"): each
                // box is named by its part through a hidden span. The site's own
                // aria-labelledby is replaced, never removed, so a UI5 re-render
                // that restores one box cannot leave the city box holding the
                // whole label (34000 went into City, Schwarz 2026-12-21).
                const partSpan = (labelId, i, text) => {
                  const sid = `eaa-part-${labelId}-${i}`;
                  let span = document.getElementById(sid);
                  if (!span) { span = document.createElement('span'); span.id = sid; span.hidden = true; document.body.appendChild(span); }
                  span.textContent = text.replace(/[:*\s]+$/, '');
                  return sid;
                };
                const cellOf = box => box.closest('[id*="Grid-wrapperfor-"]');
                for (const label of document.querySelectorAll('label[id], .sapMLabel[id]')) {
                  const parts = clean(label.innerText || '').split(/\s*\/\s*/).filter(Boolean);
                  if (parts.length !== 2) continue;
                  const named = [...document.querySelectorAll('input.sapMInputBaseInner')].filter(b =>
                    String(b.getAttribute('aria-labelledby') || '').split(/\s+/).includes(label.id)
                    || (label.getAttribute('for') && b.id === label.getAttribute('for')));
                  if (!named.length) continue;
                  const first = named.find(b => { const c = cellOf(b); const prev = c && c.previousElementSibling; return !(prev && named.some(o => prev.contains(o))); }) || named[0];
                  const cell = cellOf(first);
                  const next = cell && cell.nextElementSibling;
                  const second = next && !next.querySelector('label') ? next.querySelector('input.sapMInputBaseInner') : null;
                  if (!second || second === first) continue;
                  first.setAttribute('aria-labelledby', partSpan(label.id, 0, parts[0]));
                  second.setAttribute('aria-labelledby', partSpan(label.id, 1, parts[1]));
                  if (label.querySelector('.sapMLabelRequired') || label.matches('.sapMLabelRequired') || first.getAttribute('aria-required') === 'true') second.setAttribute('aria-required', 'true');
                }
              }
              const ui5Select = node => {
                if (!ui5Core) return null;
                const host = node.closest?.('.sapMSlt');
                const control = host && ui5Core.byId(host.id);
                return control && typeof control.getItems === 'function' && typeof control.getSelectedItem === 'function' ? control : null;
              };
              // A TYPING BOX NOBODY CAN SEE IS NOT A QUESTION. Workable puts
              // <input name="city" aria-hidden="true" tabindex="-1"> and
              // name="country" inside a 1x1 overflow:hidden box under Address,
              // for the browser's autofill. Its own rect is 42x42, so it read
              // as visible: city, state and postal code were written into it
              // three times each, and Workable appended every one of them to
              // the Address ("Balıkesir, Türkiye, Istanbul, Istanbul, ...,
              // 34000, 34000"). Only text-like boxes: a native select or radio
              // hidden behind its styled twin is still read through the twin.
              const hiddenTypingBox = node => {
                const tag = String(node.tagName || '').toLowerCase();
                const type = String(node.type || '').toLowerCase();
                if (!(tag === 'textarea' || (tag === 'input'
                  && ['', 'text', 'email', 'tel', 'number', 'url', 'search'].includes(type)))) return false;
                if (node.getAttribute('aria-hidden') === 'true' && node.getAttribute('tabindex') === '-1') return true;
                // A BOT TRAP IS NOT A QUESTION. rexx (q.beyond) puts
                // <input name="website"> in an aria-hidden div at left:-9999px;
                // "Website / Portfolio" got the GitHub URL and the server
                // answered every Send with "unable to process your enquiry".
                // A box outside the document (nobody can scroll to it)
                // is for robots only. (An aria-hidden wrapper is not enough: a
                // consent dialog marks the whole app root aria-hidden.)
                const own = node.getBoundingClientRect();
                // The page may scroll INSIDE a box, even one in a shadow root
                // around the slotted form (UltiPro): window.scrollY stays
                // 0 and every box scrolled above the view read as "off the page".
                // Rows vanished as they were filled, row 2 became row 1 and took
                // its receipt, answers were written twice (2026-12-20).
                let sx = window.scrollX, sy = window.scrollY;
                if (own.right + sx <= 0 || own.bottom + sy <= 0) {
                  const above = n => n.assignedSlot || n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
                  for (let up = above(node); up; up = above(up)) {
                    if (up === document.scrollingElement) continue;
                    sx += up.scrollLeft || 0; sy += up.scrollTop || 0;
                  }
                }
                if (own.right + sx <= 0 || own.bottom + sy <= 0) return true;
                // A readonly box a few pixels wide is an autofill decoy
                // (ApplyToEducation: <input id="username" class="dummy"
                // readonly>, CSS width 1px): it held the "Create an account"
                // step as an unanswered required "Email Address*".
                if (node.readOnly && own.width > 0 && (own.width <= 4 || own.height <= 4)) return true;
                // A readonly TEXTAREA is text to read (Simplication's "Terms &
                // Conditions" box holds the terms): typed into, its text was
                // wiped and the step held as unanswered. Widgets that paint a
                // choice into a readonly box are inputs, not textareas.
                if (tag === 'textarea' && node.readOnly) return true;
                for (let cur = node.parentElement, depth = 0; cur && depth < 6; cur = cur.parentElement, depth++) {
                  const box = cur.getBoundingClientRect();
                  if ((box.width <= 2 || box.height <= 2)
                      && /(hidden|clip)/.test(getComputedStyle(cur).overflow)) return true;
                  // Schuberg Philis: <input name="notes"> with an empty label in
                  // a 0x0 transparent div is a trap; a motivation was typed in.
                  if (box.width <= 2 && box.height <= 2 && getComputedStyle(cur).opacity === '0') return true;
                }
                return false;
              };
              // ONE PASS, ONE ANSWER PER NODE. ownBlockFor/contextFor climb
              // every ancestor and re-ask visibility of every control under
              // it: O(n^2) getComputedStyle + layout reads, ~300 ms per scan
              // on Greenhouse (CPU-profiled). Nothing in this pass changes
              // layout, so each node's verdict is computed once.
              const rawVisibleMemo = new Map();
              const rawVisible = node => {
                if (!node) return false;
                let known = rawVisibleMemo.get(node);
                if (known === undefined) {
                  known = rawVisibleUncached(node);
                  rawVisibleMemo.set(node, known);
                }
                return known;
              };
              const rawVisibleUncached = node => {
                // CKEDITOR: the hidden textarea IS the question; the editor's
                // chrome (toolbars, the iframe body) is not (ELMO: "Editor
                // toolbars" was read as a required field, the textarea never).
                // An open calendar's month and year lists move the calendar;
                // the date box is the question (STERIS: "Company Name" = 2026).
                if (node.closest?.('.react-datepicker-popper')) return false;
                if (node.closest?.('.cke, .cke_editable, .tox-editor-header, .tox-toolbar, .tox-menubar, .mce-toolbar')) return false; // TinyMCE's bar (Deloitte: "Edit View Insert")
                // A TEMPLATE ROW IS NOT A ROW. Siemens (Avature) keeps each
                // repeatable section's blank copy in <fieldset hidden
                // aria-hidden="true" class="datasetField__row--sample">, which
                // the page's CSS still draws: its "Is current study?" was read
                // as unanswered and blocked Next in three jobs (2026-10-31).
                if (node.closest?.('[hidden][aria-hidden="true"], [class*="row--sample"]')) return false;
                if (node.tagName === 'TEXTAREA' && node.id && window.CKEDITOR?.instances?.[node.id]) {
                  const chrome = document.getElementById(`cke_${node.id}`);
                  if (!chrome) return false;
                  const box = chrome.getBoundingClientRect();
                  const look = getComputedStyle(chrome);
                  return box.width > 0 && box.height > 0 && look.display !== 'none' && look.visibility !== 'hidden';
                }
                const style = getComputedStyle(node);
                const rect = node.getBoundingClientRect();
                // A SELECT'S INVISIBLE SEARCH BOX IS STILL THE SELECT. Ant
                // Design (Dayforce, Buckland) draws a non-searchable select as
                // .ant-select-selector over an opacity:0 readonly input; both
                // required lists ("Preferred Contact Method", "How did you
                // hear") were never read and Submit stood blocked.
                const transparentCombo = style.opacity === '0'
                  && node.getAttribute?.('role') === 'combobox'
                  && (!!node.closest?.('.ant-select,[class*="select__control" i],[class*="select-selector" i],.v-autocomplete,.v-select,.v-combobox')
                    // react-select with isSearchable=false and hashed classes
                    // (EPAM: "css-1hac4vs-dummyInput"): English level was never
                    // a field and Next stood blocked (2026-12-11).
                    || /dummyInput/.test(String(node.className || '')));
                return style.display !== 'none'
                  && style.visibility !== 'hidden'
                  && (style.opacity !== '0' || transparentCombo)
                  && style.clip !== 'rect(0px, 0px, 0px, 0px)'
                  && style.clipPath !== 'inset(50%)'
                  && rect.width > 0
                  && rect.height > 0
                  && !hiddenTypingBox(node);
              };

              // THE OPEN MODAL OWNS THE PAGE. Nothing behind it can be
              // answered, and nothing behind it may name a field: the CV
              // upload in reteinformaticalavoro's dialog came out labelled
              // "Remote working: Parziale" -- a tag on the advert, beside it
              // on screen but under the backdrop (js/deep_dom.js, surface()).
              const EAA = window.__EAA;
              const surface = EAA && EAA.surface ? EAA.surface() : null;
              const inSurface = node => !surface || EAA.containsDeep(surface, node);
              const clampToSurface = node =>
                (surface && node && !EAA.containsDeep(surface, node)) ? surface : node;

              // V91 APPLICATION ROOT OWNERSHIP. Careers pages often carry a
              // second newsletter/account form in the footer. A document-wide
              // scan can fill that smaller form while the actual application
              // above remains empty. Score bounded roots by application proof,
              // required controls and the real submit action; heavily penalise
              // newsletter/login/footer regions. The rest of this extraction
              // pass sees controls only inside the winning root.
              document.querySelectorAll('[data-eaa-application-root]').forEach(
                node => node.removeAttribute('data-eaa-application-root')
              );
              const controlSelector = 'input:not([type="hidden"]):not([type="button"]):not([type="submit"]),textarea,select,[role="combobox"],[contenteditable="true"]';
              const submitRx = /\b(submit(?: application)?|send application|apply(?: now| for this job)?|solliciteer|verstuur sollicitatie|bewerbung absenden|envoyer (?:la )?candidature|invia candidatura)\b/i;
              // Anchored, because a footer "Send us a message" must not
              // score as this page's application submit.
              const submitBareRx = /^(send|gönder|gonder|başvur|başvuruyu gönder|submit|apply)$/i;
              // THE PAGE'S OWN LAST BUTTON, IN THE SHARED VOCABULARY. Celonic
              // (GWT) ends its form in "JETZT BEWERBEN": no regex above knew
              // it, the whole-form root was never a candidate, and the
              // Personendaten table won -- start date, salary and all three
              // document slots were never extracted (action_words finals +
              // apply entries, whole label).
              const finalsAlt = (typeof vocab === 'object' && vocab && vocab.finals) || '';
              const finalsRx = finalsAlt ? new RegExp('^(?:' + finalsAlt + ')$', 'i') : null;
              const isSubmitText = value => submitRx.test(value) || submitBareRx.test(value)
                || Boolean(finalsRx && finalsRx.test(clean(value)));
              const applicationRx = /\b(application|applicant|candidate|candidature|sollicitatie|bewerbung|bewerbungsunterlagen|bewerber|resume|curriculum vitae|lebenslauf|work experience|employment history|education history)\b/i;
              // A talent-community sign-up on the advert is not the application (Alter Domus).
              const badRootRx = /\b(newsletter|subscribe|subscription|job alerts?|send me (?:jobs|similar jobs|job alerts)|email me (?:similar )?jobs|(?:receive|send|for|about)\s+marketing|marketing\s+(?:e-?mails?|communications?|messages?|updates|purposes|consent|information|materials?|offers)|promotional|sign[ -]?in(?!\s+(?:the|a|an|this|that|here|below|where|each)\b)|log[ -]?in|create account|member login|talent (?:community|network|pool)|join (?:our )?(?:talent|community)|let'?s connect|get in touch|contact (?:us|sales|our experts)|send (?:us )?(?:a )?message|request (?:a )?demo|talk to (?:sales|an expert))\b/i;
              const rootCandidates = new Set();
              document.querySelectorAll('form,[role="form"]').forEach(root => {
                if (rawVisible(root) && inSurface(root) && !window.__EAA?.friendForm?.(root)) rootCandidates.add(root);
              });
              if (surface) rootCandidates.add(surface);
              // Framework pages frequently implement the real application as
              // a div/section while the only native <form> belongs to a footer
              // newsletter. Seed bounded ancestors around strong application
              // controls as candidates as well.
              const climbCounts = new Map();
              for (const marker of document.querySelectorAll(
                'input[type="file"],input[type="email"],input[type="tel"],'
                +'input[required],textarea[required],select[required],'
                +'[aria-required="true"],[data-automation-id*="application" i]'
              )) {
                if (!rawVisible(marker) || !inSurface(marker)) continue;
                let node = marker.parentElement;
                for (let depth = 0; node && depth < 9; depth += 1, node = node.parentElement) {
                  if (!inSurface(node)) break;
                  let count = climbCounts.get(node);
                  if (count === undefined) climbCounts.set(node, count = node.querySelectorAll?.(controlSelector)?.length || 0);
                  if (count >= 3 && count <= 120) rootCandidates.add(node);
                  if (node.matches?.('main,article,[role="main"]')) break;
                }
              }
              for (const action of document.querySelectorAll('button,input[type="submit"],[role="button"],a')) {
                if (!rawVisible(action) || !inSurface(action)) continue;
                const actionText = clean(action.innerText || action.value || action.getAttribute('aria-label') || '');
                if (!isSubmitText(actionText)) continue;
                const explicit = action.closest('form,[role="form"]');
                if (explicit && inSurface(explicit)) rootCandidates.add(explicit);
                let node = action.parentElement;
                for (let depth = 0; node && depth < 8; depth += 1, node = node.parentElement) {
                  if (!inSurface(node)) break;
                  const count = node.querySelectorAll?.(controlSelector)?.length || 0;
                  if (count >= 2 && count <= 100) rootCandidates.add(node);
                  if (node.matches?.('main,article,section')) break;
                }
              }
              // Accents are not meaning: MailerMen labels its field "Résumé",
              // and every ASCII test below read it as no resume at all.
              const plain = value => clean(value).normalize('NFKD').replace(/[̀-ͯ]/g, '');
              const documentRx = /\b(resume|curriculum vitae|cv upload|cover letter|cover note|motivation letter|lebenslauf|anschreiben|motivationsschreiben|lettre de motivation|lettera di motivazione|ozgecmis)\b/i;
              // A BUTTON THAT SENDS THE APPLICATION IS APPLICATION PROOF,
              // whatever else it says. MailerMen's only submit is "Create
              // account and send application"; badRootRx read "create account"
              // in it, called the whole form a login region, and all ten fields
              // were dropped -- the extractor returned the header search box.
              // Vocabulary: action_words.APPLICATION_SEND_WORDS.
              const sendsAlt = (typeof vocab === 'object' && vocab && vocab.sends) || '';
              const sendsApplicationRx = sendsAlt ? new RegExp('\\b(?:' + sendsAlt + ')\\b', 'i') : null;
              const sendsApplicationText = value => Boolean(sendsApplicationRx) && sendsApplicationRx.test(plain(value));
              // A block whose own button only SIGNS IN is a login box in any
              // language (action_words.SIGN_IN_WORDS, whole label). badRootRx
              // knew English only: Teamtailor's employee box "¿Ya trabajas en
              // Orbital?" + "Iniciar sesión" took the applicant's e-mail.
              const signInAlt = (typeof vocab === 'object' && vocab && vocab.signin) || '';
              const signInRx = signInAlt ? new RegExp('^(?:' + signInAlt + ')$', 'i') : null;
              const signsIn = region => Boolean(signInRx) && [...region.querySelectorAll('button,input[type="submit"],[role="button"]')]
                .some(action => signInRx.test(plain(action.innerText || action.value || action.getAttribute('aria-label') || '')));
              const scoreRoot = root => {
                const controls = [...root.querySelectorAll(controlSelector)].filter(rawVisible);
                if (!controls.length) return -999;
                // A <select>'s rows are not the page's words: Roche's Field of
                // Study list offers "Marketing", badRootRx called the whole
                // application a marketing box and the work-experience fieldset
                // became the root -- Education and the CV were never read.
                let ownText = root.innerText || root.textContent || '';
                for (const select of root.querySelectorAll('select')) {
                  const rows = select.innerText || '';
                  if (rows) ownText = ownText.replace(rows, ' ');
                }
                const text = plain(ownText).slice(0,12000);
                const actions = [...root.querySelectorAll('button,input[type="submit"],[role="button"],a')]
                  .filter(rawVisible)
                  .map(node => clean(node.innerText || node.value || node.getAttribute('aria-label') || ''));
                const hasUpload = Boolean(root.querySelector('input[type="file"]'));
                const documentWords = documentRx.test(text);
                const applicationWords = applicationRx.test(text);
                const submitAction = actions.some(isSubmitText);
                // A FORM'S OWN TYPED SUBMIT CAPTIONED "Apply Now" SENDS IT. Michael
                // Page's step 3 ends in <input type=submit value="Apply Now">
                // under a "...set up personalized job alerts" note; the alert
                // words cost it 55, no root won and its three required boxes
                // were never read (2026-12-11).
                const sendsApplication = actions.some(sendsApplicationText)
                  || (root.matches('form') && [...root.querySelectorAll('input[type="submit"],button[type="submit"]')]
                    .filter(rawVisible)
                    .some(b => /^\s*(?:apply(?: now)?|submit(?: (?:my )?application)?|send application|jetzt bewerben|bewerben|postuler|solliciteer|candidati|inviare candidatura)\s*$/i
                      .test(clean(b.value || b.innerText || ''))));
                let score = Math.min(36, controls.length * 2);
                score += Math.min(30, controls.filter(node => node.required || node.getAttribute('aria-required') === 'true').length * 4);
                if (hasUpload) score += 24;
                if (documentWords) score += 18;
                if (applicationWords) score += 18;
                if (submitAction || sendsApplication) score += 32;
                // A WIZARD STEP'S OWN "NEXT" IS APPLICATION EVIDENCE TOO. Mettler
                // Toledo's (Avature) "Job specific questions" step is four required
                // boxes and Next/Cancel: it scored exactly the 24 threshold, no
                // root won, nothing was extracted, and the four answers were only
                // seen when the server refused the send.
                else if (root.matches('form') && actions.some(a => /^(next|continue|next step|weiter|suivant|siguiente|avanti|volgende|dalej|ileri|devam)$/i.test(a))) score += 12;
                if (controls.some(node => node.matches('input[type="tel"]') || /phone|mobile|telephone/i.test([node.name,node.id,node.getAttribute('autocomplete'),node.getAttribute('aria-label')].join(' ')))) score += 8;
                // AN AGREEMENT STEP IS ONE REQUIRED TICK AND NEXT. EA's (Avature)
                // NDA page scored 18, under the 24 bar: nothing was extracted,
                // the box stayed empty and Next never counted (2026-11-11).
                if (root.matches('form')
                    && controls.some(node => node.matches('input[type="checkbox"]') && (node.required || node.getAttribute('aria-required') === 'true'
                      || /\*\s*$/.test(clean(node.closest('label,div,p,li,fieldset')?.innerText || ''))))
                    && actions.some(a => /^(next|continue|weiter|submit|suivant|siguiente|avanti|volgende|dalej|ileri|devam)$/i.test(a))) score += 10;
                // A form that submits AND carries the documents is the
                // application, whatever opt-in it ends with: Oracle's closing
                // "I agree to receive marketing communications" cost the whole
                // form 55 and section 1's list won -- every application
                // question below it was never extracted.
                // AN APPLICANT'S NAME AND E-MAIL WITHOUT A PASSWORD IS THE APPLICATION.
                // Remitly's "Apply Now" box (First Name / Last Name / Email,
                // then Workday) also offers "career marketing and job alert
                // emails"; the opt-in made it a newsletter box, it lost 55 and
                // the extractor returned nothing -- three required fields empty.
                const said = node => [node.name, node.id, node.getAttribute('autocomplete'),
                  node.getAttribute('aria-label'), node.getAttribute('placeholder')].join(' ');
                const identityForm = !root.querySelector('input[type="password"]')
                  && controls.some(node => /first.?name|given.?name|vorname|prenom|nombre/i.test(said(node)))
                  && controls.some(node => /last.?name|surname|family.?name|nachname|apellido|cognome/i.test(said(node)))
                  && controls.some(node => node.matches('input[type="email"]') || /e-?mail|uname/i.test(said(node)));
                // A CV UPLOAD UNDER WORK/EDUCATION HISTORY IS THE APPLICATION, even
                // when its SMS consent says "marketing" and it ends in "Continue":
                // Slalom's form lost 55, the root shrank to Personal Information
                // and six sections (password, terms, education...) were never read.
                // UniCredit's (Avature) last wizard step: CV slots, then "Create
                // account" (e-mail + password) and "Talent Community", ending in
                // "Continue". The talent/account words cost the form 55, its
                // Attachments fieldset won, and e-mail/password were never read:
                // Continue x3, four jobs lost (2026-11-11). An uploaded CV with
                // its document words is the application's own proof.
                // NAME, WORK HISTORY AND EDUCATION IN ONE <form> IS THE APPLICATION.
                // MANTECH's (Avature) second step took the CV one step earlier,
                // asks "join the Talent Community?" and ends in "Create an
                // account" + Continue: 65 controls lost 55, General Information
                // won, and history, degree and password were never read (x5,
                // 2026-12-25).
                const historyForm = root.matches('form') && controls.length >= 12
                  && /\b(?:work|professional|employment) (?:experience|history)\b/i.test(text)
                  && /\beducation(?:al)?\b/i.test(text)
                  && controls.some(node => node.matches('input[type="email"]') || /e-?mail/i.test(said(node)));
                const applicationProof = (submitAction && (hasUpload || documentWords)) || identityForm || historyForm
                  || (hasUpload && applicationWords && controls.length >= 12)
                  || (hasUpload && root.matches('form') && (documentWords || /\b(?:cv|attachments?)\b/i.test(text)));
                // A LINK IS NAVIGATION, NOT THE FORM'S PURPOSE. Mettler Toledo's
                // (Avature) wizard form carries an "Edit job alert" link; the
                // newsletter penalty fired, no root won and its four required
                // questions were never extracted.
                let purposeText = text;
                for (const link of root.querySelectorAll('a')) {
                  const said = plain(link.innerText || '');
                  if (said) purposeText = purposeText.replace(said, ' ');
                }
                // AN ANSWER ROW IS NOT THE FORM'S PURPOSE. Qualtrics' "Where
                // have you seen Qualtrics?" offers "I am a member of the
                // Qualtrics Talent Community"; read as a talent-community
                // sign-up, the screening form lost its root and 0 fields were
                // extracted (2026-11-22).
                for (const box of root.querySelectorAll('input[type="checkbox"],input[type="radio"],[role="checkbox"],[role="radio"]')) {
                  const said = plain(box.closest('label')?.innerText || box.getAttribute('aria-label') || '');
                  if (said && said.length < 200) purposeText = purposeText.replace(said, ' ');
                }
                if (badRootRx.test(purposeText) && !sendsApplication && !applicationProof) score -= 55;
                else if (signsIn(root) && !sendsApplication && !applicationProof) score -= 55;
                // A SALES CONTACT FORM HAS NAMES AND AN EMAIL TOO. Service Global's
                // footer "Let's Connect" (First/Last name, Email, Company Name,
                // "Send message") was taken for the application, so "Apply Now"
                // was never pressed on eleven Iron Systems jobs (2026-11-06).
                {
                  const actions = [...root.querySelectorAll('button,input[type="submit"],[role="button"]')]
                    .map(b => String(b.innerText || b.value || b.getAttribute('aria-label') || '').trim()).filter(Boolean).join(' | ');
                  if (!hasUpload && !sendsApplication
                      && /\b(?:send (?:us )?(?:a |your )?message|contact (?:us|sales)|get in touch|request (?:a )?(?:demo|quote|call(?:back)?)|talk to (?:sales|an expert|us)|book a (?:demo|call))\b/i.test(actions)) score -= 120;
                }
                if (root.closest('footer,[role="contentinfo"]')) score -= 100;
                // A PASSWORD BOX INSIDE AN APPLICATION IS NOT A LOGIN FORM.
                //
                // The penalty was written to reject a sign-in panel. It also
                // rejected every ATS that creates the account inline, at the
                // bottom of the application: Supportwave's <form> carries the
                // CV upload, 27 controls and Submit Application, and scored
                // 111 against a bare inner .row of the same form scoring 128.
                // The winner was a strict SUBSET of the real form, so the
                // motivation textarea and both password boxes -- everything
                // below the chosen div -- were never extracted, never
                // answered, and Submit was pressed on an incomplete form.
                //
                // A root that carries the application's own proof owns its
                // password box. Only a password surface with none of that
                // proof is the login form this penalty was written for.
                if (
                  root.querySelector('input[type="password"]')
                  && !(hasUpload || documentWords || applicationWords || submitAction)
                ) score -= 55;
                if (controls.length > 80) score -= 20;
                return score;
              };
              let applicationRoot = null;
              let applicationScore = 24;
              // Debug aid: the last scoring, read with live tools when no root wins.
              const scored = [];
              window.__eaaRootScores = scored;
              for (const root of rootCandidates) {
                const score = scoreRoot(root);
                if (scored.length < 40) scored.push([root.tagName + '.' + String(root.className || '').slice(0, 40), score]);
                if (score > applicationScore
                    || (score === applicationScore && applicationRoot
                        && root.querySelectorAll(controlSelector).length < applicationRoot.querySelectorAll(controlSelector).length)) {
                  applicationRoot = root;
                  applicationScore = score;
                }
              }
              // A BETTER ROOT ABOVE THE WINNER WINS. Candidates are seeded at
              // most nine levels above a marker; Henkel's Cornerstone panel
              // (41 controls, CV, cover letter, contact) sits eleven above its
              // e-mail box, so the "how did you hear" radio group won and
              // First/Last name and e-mail were never extracted -- Submit was
              // reached with them blank. Climb while an ancestor scores higher.
              if (applicationRoot) {
                let node = applicationRoot.parentElement;
                for (let depth = 0; node && depth < 18; depth += 1, node = node.parentElement) {
                  if (!inSurface(node) || node.matches?.('body,html')) break;
                  const count = node.querySelectorAll?.(controlSelector)?.length || 0;
                  // ...unless the wider box is still ONE application: medmix
                  // (Cornerstone) parsed the CV into 130 skill rows; capped at
                  // 120, the root stayed on work history and the empty First
                  // Name / Last Name / Email above it held Next (2026-11-22).
                  if (count > 600) break;
                  if (count > 120 && !(node.querySelector?.('input[type="file"]')
                      && node.querySelector?.('input[type="email"]')
                      && !node.querySelector?.('input[type="password"]'))) continue;
                  const score = scoreRoot(node);
                  if (score > applicationScore) {
                    applicationRoot = node;
                    applicationScore = score;
                  }
                  if (node.matches?.('main,article,[role="main"]')) break;
                }
              }
              // THE FORM'S TAIL BELONGS TO THE APPLICATION. rexx (ACP) wins with
              // div#application_elements; the required "Ich akzeptiere die
              // elektronische Speicherung meiner Daten" box and Senden sit
              // after it in the same <form>, were never extracted, and every
              // Senden was refused. A few controls outside the chosen root but
              // inside its own form (no password) widen the root to the form.
              if (applicationRoot && applicationRoot.tagName !== 'FORM') {
                const form = applicationRoot.closest('form');
                if (form && form !== applicationRoot && !form.querySelector('input[type="password"]')) {
                  const outside = [...form.querySelectorAll(controlSelector)]
                    .filter(node => rawVisible(node) || node.matches('input[type="checkbox"],input[type="radio"]'))
                    .filter(node => !applicationRoot.contains(node));
                  if (outside.length && outside.length <= 8) applicationRoot = form;
                }
              }
              // ONE APPLICATION, SEVERAL <form>s. UltiPro draws Contact
              // Information, Work Experience, Education and Skills as sibling
              // forms; the work-history form won, the climb stopped at 120
              // controls (MNP: 50 skill lists), and the required Address,
              // City and Postal Code were never extracted -- "Save and
              // continue" was pressed three times into them. A visible sibling
              // form holding required boxes, no password and no login,
              // newsletter or search words is part of the application.
              if (applicationRoot) {
                const siblings = [...document.querySelectorAll('form')].filter(form =>
                  !form.contains(applicationRoot) && !applicationRoot.contains(form)
                  && rawVisible(form) && inSurface(form)
                  && !form.querySelector('input[type="password"]')
                  && !form.closest('header,nav,footer,[role="banner"],[role="navigation"],[role="contentinfo"],[role="search"]')
                  && !signsIn(form)
                  && !badRootRx.test(plain(form.innerText || '').slice(0, 3000))
                  && ([...form.querySelectorAll(controlSelector)].some(node => rawVisible(node)
                    && (node.required || node.getAttribute('aria-required') === 'true'))
                    // Phenom (Serco): the CV upload won and the rjsf <form>
                    // beside it -- Title, names, phone, address, country --
                    // marks "required" only with a red "*" in its labels.
                    || [...form.querySelectorAll(controlSelector)].filter(node => rawVisible(node)).length >= 4));
                for (const form of siblings) {
                  let node = applicationRoot.parentElement;
                  for (let depth = 0; node && depth < 14 && !node.contains(form); depth += 1) node = node.parentElement;
                  if (node && node.contains(form) && !node.matches('body,html') && inSurface(node)) applicationRoot = node;
                }
              }
              // THE SUBMIT BUTTON'S BOX IS THE APPLICATION. Dayforce (Mark
              // Anthony) draws contact info as a <form>; experience, education
              // and the required Yes/No questions sit outside any form, above
              // Submit. The contact form won and Submit was refused three
              // times over questions never extracted (2026-12-21).
              if (applicationRoot) {
                const buttonText = node => plain(node.innerText || node.value || node.getAttribute('aria-label') || '');
                // UKG/Dayforce draws Submit as <ukg-button data-tag-name="button">.
                const submits = region => [...region.querySelectorAll('button,input[type="submit"],[role="button"],[data-tag-name="button"],[data-automation*="submit" i]')]
                  .filter(node => rawVisible(node) && isSubmitText(buttonText(node)));
                if (!submits(applicationRoot).length) {
                  let node = applicationRoot.parentElement;
                  for (let depth = 0; node && depth < 12; depth += 1, node = node.parentElement) {
                    if (!inSurface(node) || node.matches?.('body,html')) break;
                    if (node.querySelector?.('input[type="password"]') || signsIn(node)) break;
                    if (!submits(node).length) continue;
                    const extra = [...node.querySelectorAll(controlSelector)]
                      .filter(c => !applicationRoot.contains(c) && (rawVisible(c) || c.matches('input[type="radio"],input[type="checkbox"]'))
                        && (c.required || c.getAttribute('aria-required') === 'true'));
                    if (extra.length && node.querySelectorAll(controlSelector).length <= 600) applicationRoot = node;
                    break;
                  }
                }
              }
              // REQUIRED BOXES IN THE SAME PANEL ARE THE SAME APPLICATION. A
              // Cornerstone step with no <form> and only "Next": the CV block
              // won, First/Last Name, Email and Full Legal Name above it were
              // never read and Next was refused (UIC, 2026-12-25). Boxes of
              // another form, a sign-in or the page's furniture do not count.
              if (applicationRoot) {
                let node = applicationRoot.parentElement;
                let wider = null;
                for (let depth = 0; node && depth < 12; depth += 1, node = node.parentElement) {
                  if (!inSurface(node) || node.matches?.('body,html')) break;
                  if (node.querySelector?.('input[type="password"]') || signsIn(node)) break;
                  if (node.querySelectorAll(controlSelector).length > 600) break;
                  // Workday's select is a BUTTON that says "Select One Required":
                  // a start-date box won and its five neighbours were never
                  // read (NCR, 2026-12-27).
                  const missed = [...node.querySelectorAll(controlSelector + ',button[aria-haspopup="listbox"]')].filter(c =>
                    !applicationRoot.contains(c) && !(wider && wider.contains(c)) && rawVisible(c)
                    && (c.required || c.getAttribute('aria-required') === 'true'
                      || (c.tagName === 'BUTTON' && /\brequired\b/i.test(c.getAttribute('aria-label') || '')))
                    && !c.closest('header,nav,footer,aside,[role="banner"],[role="navigation"],[role="contentinfo"],[role="search"],[role="complementary"]')
                    && !(c.closest('form') && !c.closest('form').contains(applicationRoot)));
                  if (missed.length) wider = node;
                  if (node.matches?.('main,[role="main"]')) break;
                }
                if (wider) applicationRoot = wider;
              }
              if (applicationRoot) applicationRoot.setAttribute('data-eaa-application-root', '1');
              // ASKED PER ELEMENT, ANSWERED PER REGION. These checks read innerText and
              // walk the buttons of an ANCESTOR; medmix (80 boxes, one <form>) read the
              // same form hundreds of times: 2.8 s a scan, before every field
              // (2026-12-12). Each ancestor is judged once per scan.
              const perScan = judge => {
                const known = new Map();
                return item => {
                  if (!known.has(item)) known.set(item, judge(item));
                  return known.get(item);
                };
              };
              const innerTextOf = perScan(item => String(item.innerText || ''));
              const otherPurposeForm = perScan(side => {
                if (side.querySelector('input[type="file"]')) return false;
                if (window.__EAA?.friendForm?.(side)) return true;
                const head = String((side.parentElement?.querySelector?.('h1,h2,h3,h4,legend')?.innerText) || '')
                  + ' ' + innerTextOf(side).slice(0, 200);
                if (/\b(?:reasonable accommodation|accommodation request|request (?:an? )?(?:reasonable )?accommodation|accessibility (?:request|assistance))\b/i.test(head)) return true;
                // A SALES CONTACT FORM IS NOT THE APPLICATION. Service Global's
                // footer "Let's Connect ... Send message" (Email, Company Name,
                // message, reCAPTCHA) was filled with "Iron Systems, Inc"
                // and its CAPTCHA held the job (2026-11-06).
                const sends = [...side.querySelectorAll('button,input[type="submit"],[role="button"]')]
                  .map(b => String(b.innerText || b.value || b.getAttribute('aria-label') || '').trim()).join(' | ');
                return /\b(?:send (?:us )?(?:a |your )?message|contact (?:us|sales)|get in touch|request (?:a )?(?:demo|quote|call(?:back)?)|talk to (?:sales|an expert|us)|book a (?:demo|call))\b/i.test(sends)
                  && !sendsApplicationText(sends);
              });
              // 'big' ends the climb, 'login' excludes, '' keeps climbing.
              const loginBox = perScan(box => {
                if ([...box.querySelectorAll(controlSelector)].filter(rawVisible).length > 3) return 'big';
                if (box.querySelector('input[type="file"]') || !signsIn(box)) return '';
                if ([...box.querySelectorAll('input[type="password"]')].some(rawVisible)) return 'login';
                // AN E-MAIL-ONLY SIGN-IN BESIDE THE REAL FORM. Compugen (Salesforce)
                // draws Register (names, e-mail, CV) and "Login/Se connecter" (one
                // e-mail box) in one <form>; counted as ours, that box put the form's
                // end below its own Register button (2026-12-20).
                const mine = [...box.querySelectorAll(controlSelector)].filter(rawVisible);
                return mine.length === 1 && /e-?mail|login|user/i.test([mine[0].id, mine[0].name, mine[0].type].join(' '))
                  && [...document.querySelectorAll(controlSelector)].filter(node => rawVisible(node) && !box.contains(node)).length >= 3 ? 'login' : '';
              });
              const foreignOwner = perScan(owner => {
                let text=plain(owner.innerText||owner.textContent||'').slice(0,4000);
                // An answer row is not the region's purpose (Qualtrics: "I am a
                // member of the Qualtrics Talent Community" dropped the form).
                for (const box of owner.querySelectorAll('input[type="checkbox"],input[type="radio"],[role="checkbox"],[role="radio"]')) {
                  const said = plain(box.closest('label')?.innerText || box.getAttribute('aria-label') || '');
                  if (said && said.length < 200) text = text.replace(said, ' ');
                }
                // A VOLUNTARY-DISCLOSURE STEP IS THE APPLICATION. TD SYNNEX
                // (Phenom): the gender/EEO <form> carries the privacy notice
                // ("marketing", "terms") and was dropped as a newsletter --
                // 0 fields, the required gender held Submit for 8 minutes.
                const strong=/\b(resume|curriculum vitae|cover letter|cover note|work experience|education|application questions?|candidate information|voluntary (?:self[- ]identification|disclosures?)|gender|ethnicity|veteran|disability)\b/i.test(text)
                  || !!owner.querySelector('input[type="file"]')
                  || [...owner.querySelectorAll('button,input[type="submit"],[role="button"]')]
                    .some(action => sendsApplicationText(action.innerText || action.value || action.getAttribute('aria-label') || ''))
                  // Scripps' pre-apply box (name, email, consent, a marketing
                  // opt-in) ends in "Continue to Application": its opt-in's
                  // "marketing ... unsubscribe" is not what the box is.
                  || [...owner.querySelectorAll('button,input[type="submit"],[role="button"],a')]
                    .some(action => /\b(?:continue|proceed|start|begin)\b[^.]{0,20}\bapplication\b/i
                      .test(clean(action.innerText || action.value || action.getAttribute('aria-label') || '')))
                  // Serco (Phenom): the rjsf <form> with Title, names, phone,
                  // address and country ends in a required "consent to receive
                  // ... marketing messages" box; read as a newsletter form, all
                  // of it was dropped and 0 fields were answered.
                  || (!owner.querySelector('input[type="password"]')
                      // Schwarz/Lidl (SAP UI5) names its boxes __input0: the label
                      // says "First name"; its "talent pool" switch dropped names,
                      // e-mail, phone and address from the form (2026-12-20).
                      && [...owner.querySelectorAll('input,select,textarea')].some(n => /first.?name|given.?name|vorname|prenom/i
                        .test([n.name, n.id, n.getAttribute('autocomplete'), n.getAttribute('aria-label'), n.labels?.[0]?.innerText].join(' ')))
                      && [...owner.querySelectorAll('input,select,textarea')].some(n => /last.?name|surname|family.?name|nachname/i
                        .test([n.name, n.id, n.getAttribute('autocomplete'), n.getAttribute('aria-label'), n.labels?.[0]?.innerText].join(' ')))
                      && [...owner.querySelectorAll(controlSelector)].filter(rawVisible).length >= 5);
                return (badRootRx.test(text) || signsIn(owner)) && !strong;
              });
              const excludedRegion = node => {
                if (!node) return true;
                // A CAPTCHA'S TEXT BOX IS NOT A QUESTION. Keka's image captcha
                // (input#captcha, placeholder "Captcha") took the consent label
                // beside it and was reported as an unanswered consent (2026-11-17).
                if (/captcha/i.test([node.id, node.name, node.getAttribute?.('placeholder'), node.getAttribute?.('aria-label')].filter(Boolean).join(' '))) return true;
                // ...nor when only its label says so: NATEK's "Please enter the
                // CAPTCHA above:" got "Yes" typed into it (2026-12-11).
                if (node.matches?.('input[type="text"],input:not([type])')
                    && [...(node.labels || [])].some(l => /captcha|security code|verification code shown|characters (?:shown|above|in the image)/i.test(l.innerText || ''))) return true;
                // AN OPEN PICKER'S ROWS ARE NOT QUESTIONS. Workday's
                // Nationality prompt draws its rows as checkboxes while open;
                // read mid-pick they became two "Please specify your Gender"
                // tick boxes and "Male" was written into one (Maersk).
                if (node.matches?.('input[type="checkbox"],input[type="radio"]')
                    && node.closest?.('[role="listbox"],[data-automation-widget="wd-popup"],[data-automation-id="activeListContainer"],[data-automation-id="promptOption"]')) return true;
                if (node.closest?.('footer,[role="contentinfo"]')) return true;
                // THE JOB PAGE'S OWN WIDGETS ARE NOT THE APPLICATION (ABB/Phenom,
                // 2026-10-26): "Save ... to job cart", "Email this job to: Your
                // Name / Recipient's Email" and the chatbot box were answered,
                // so "Apply now" beside them was read as the final Submit.
                {
                  // Each attribute alone: id "..._email" + name "job_application[...]" joined read
                  // "email job" and PFISTERER's (MHM) e-mail box vanished as a share-job widget.
                  const own = [node.id, node.name, node.getAttribute?.('aria-label'), node.getAttribute?.('placeholder')].filter(Boolean);
                  // The site's own job search ("AI-Powered Search", textarea#search-query).
                  if (/^search[-_ ]?query$|^(?:rai-)?chatbot[-_ ]?search$/i.test(String(node.id || ''))) return true;
                  if (own.some(said => /save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|refer[-_ ]?a[-_ ]?friend|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|chat[-_ ]?(?:input|box|message)|talent[-_ ]?community|job[-_ ]?alert/i.test(said))) return true;
                  let near = node.parentElement;
                  for (let d = 0; near && d < 4; d += 1, near = near.parentElement) {
                    if (applicationRoot && near.contains(applicationRoot)) break;
                    const said = innerTextOf(near).slice(0, 300);
                    if (/^\s*(?:email this job|share this job|send this job|refer a friend|save (?:this )?job|job alerts?)\b/i.test(said)) return true;
                    if (said.length > 300) break;
                  }
                  // A "JOIN OUR TALENT COMMUNITY ... create your job alert" block
                  // is a sign-up, not this application: Alter Domus' posting page
                  // had its Job Category / Location / Email filled (2026-11-13).
                  // ...but a REQUIRED question inside the application is still a
                  // question: Saab (Workday) asks "Would you like to stay in
                  // touch?*" under "Join our Talent Community"; hidden, Next was
                  // pressed three times into its error (2026-11-16).
                  const requiredHere = Boolean(node.required) || node.getAttribute?.('aria-required') === 'true'
                    || /\brequired\b/i.test(String(node.getAttribute?.('aria-label') || ''));
                  for (let up = node.parentElement, d = 0; !requiredHere && up && d < 9; d += 1, up = up.parentElement) {
                    if (applicationRoot && up.contains(applicationRoot)) break;
                    const head = innerTextOf(up).slice(0, 260);
                    // Arm (careers.arm.com): "Get Job Alerts ... Register to be
                    // notified as soon as new jobs become available" was filled as
                    // the application; Apply was never pressed (2026-11-15).
                    if (/\bjoin (?:our )?talent (?:community|network)\b|\bcreate (?:your|a) job alert\b|\bsign up today to stay up to date\b|^\s*get job alerts\b|\bbe notified (?:as soon as|when) new jobs\b/i.test(head)) return true;
                  }
                }
                // A LIST'S OWN FILTER BOX IS NOT A QUESTION. talentglade's dial
                // popover holds <input aria-label="Search country or code"> over
                // its listbox; extracted as "Country", its typed text never read
                // as a choice and +90 was rewritten seven times while the
                // trigger already showed +90 (2026-11-06).
                if (node.matches?.('input') && /^\s*search\b/i.test(node.getAttribute?.('aria-label') || node.getAttribute?.('placeholder') || '')) {
                  const pop = node.closest?.('[class*="popover" i],[class*="dropdown-menu" i],[class*="popup" i],[role="dialog"]');
                  if (pop && pop.querySelector?.('[role="listbox"],[role="option"]')) return true;
                }
                // AN ACCOMMODATION REQUEST IS ITS OWN FORM. Siemens' apply page
                // carries "Reasonable Accommodation Request (for US applicants
                // only)" -- Job ID, Description, Comments * -- in a separate
                // <form>; its Comments held the finished application five times
                // (2026-11-04..06). A side form named so, without a file slot,
                // is not the application.
                {
                  const side = node.closest?.('form,[role="form"]');
                  if (side && side !== applicationRoot && !(applicationRoot && side.contains(applicationRoot))
                      && otherPurposeForm(side)) return true;
                }
                // SITE CHROME IS NOT THE APPLICATION. ALPLA's step 1 keeps its
                // Dropzone input outside the form, the root fell back to
                // <body>, and the header's CSS-hack toggles became fields:
                // "corporate-menustate" was ticked as a privacy consent (label
                // "Direkt zum Inhalt"), "Languages" was answered "Turkish",
                // the menu overlay opened and swallowed "Nächster Schritt".
                // Header/nav controls, and a nameless menu/search switch
                // hanging off <body>, are never application answers.
                if (!applicationRoot || !applicationRoot.closest?.('header,nav,[role="banner"],[role="navigation"]')) {
                  if (node.closest?.('header,nav,[role="banner"],[role="navigation"],[role="search"]')) return true;
                }
                // A LOGIN BOX INSIDE THE APPLICATION'S OWN <form>. hr-manager
                // (ASP.NET: one form per page) puts "Log in here if you
                // previously applied" -- email, password, "Log in" -- above
                // the application; the stored password was typed into it.
                // A small box with a password and its own sign-in button,
                // smaller than the application, is not part of it.
                for (let box = node.parentElement, d = 0; box && d < 4; box = box.parentElement, d += 1) {
                  if (applicationRoot && box.contains(applicationRoot)) break;
                  const verdict = loginBox(box);
                  if (verdict === 'big') break;
                  if (verdict === 'login') return true;
                }
                if (node.matches?.('input[type="checkbox"],input[type="radio"]') && !node.name
                    && !node.closest?.('form,[role="form"]')
                    && (node.parentElement === document.body
                        || /(menu|nav|search|drawer|burger|hamburger|sidebar|offcanvas|mobile)[-_]?(state|toggle|trigger|open|switch)?/i
                          .test(`${node.id || ''} ${node.className || ''}`))) return true;
                let owner=node.closest?.('form,[role="form"],[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                // An owner that ENCLOSES the chosen root is the page's
                // wrapper, not a separate region. Salesforce Visualforce
                // (BVI fRecruit) puts Register and Login in one <form>; the
                // root was the Register table, the form's text said "log in",
                // and every Register control was dropped (0 fields, 6 live).
                if (!owner || owner===applicationRoot || (applicationRoot && owner.contains(applicationRoot))) return false;
                return foreignOwner(owner);
              };
              const visibleMemo = new Map();
              const visible = node => {
                if (!node) return false;
                let known = visibleMemo.get(node);
                if (known === undefined) {
                  known = rawVisible(node)
                    && (!applicationRoot || applicationRoot.contains(node))
                    && !excludedRegion(node)
                    && inSurface(node);
                  visibleMemo.set(node, known);
                }
                return known;
              };

              // V111 STYLED CHOICE CONTROLS.
              //
              // Modern CSS hides the native radio/checkbox (opacity:0) and
              // paints the visible control on the linked <label> or a wrapping
              // span. Ashby does exactly this: all 15 language-skill radios and
              // the required "I agree" consent box reported opacity 0 with no
              // ancestor <label>, so rawVisible() rejected every one of them and
              // the extractor returned 5 fields for a form that asked 7
              // questions. The application was submitted with both required
              // choice questions blank.
              //
              // Visibility for a choice control is therefore decided on the node
              // the applicant can actually SEE: the linked label, an ancestor
              // label, or the nearest painted wrapper. A control inside a
              // display:none branch still fails, because its label collapses to
              // a zero box as well.
              const choiceProxy = node => {
                if (!node) return null;
                if (rawVisible(node)) return node;
                // A CSS-ONLY MENU SWITCH IS NOT A QUESTION. Manatal (Right
                // Fit): a hidden input#menu-toggle beside the header <nav>;
                // its wrapper is painted, so it was read as a checkbox named
                // by the whole header, and the form's owner became the page.
                if (node.matches?.('input[type="checkbox"]')) {
                  const next = node.nextElementSibling;
                  if ((next && next.matches('nav,[role="navigation"]'))
                      || /(menu|nav)[-_]?(toggle|trigger|switch)|hamburger/i.test(`${node.id} ${node.className}`)) return null;
                }
                const candidates = [];
                const ownLabel = node.closest?.('label');
                if (ownLabel) candidates.push(ownLabel);
                if (node.id) {
                  // One map of label[for] per extraction: a lookup per box over
                  // 3,332 labels was most of moovijob's remaining 4 s.
                  if (!labelForMap) {
                    labelForMap = new Map();
                    for (const lab of document.querySelectorAll('label[for]')) {
                      const key = lab.getAttribute('for');
                      if (key && !labelForMap.has(key)) labelForMap.set(key, lab);
                    }
                  }
                  const linked = labelForMap.get(node.id);
                  if (linked) candidates.push(linked);
                }
                let parent = node.parentElement;
                for (let depth = 0; parent && depth < 3; depth += 1) {
                  candidates.push(parent);
                  parent = parent.parentElement;
                }
                return candidates.find(rawVisible) || null;
              };
              let labelForMap = null;
              // A COOKIE PANEL'S BOXES ARE NOT THE APPLICATION'S. GMV (CSOD)
              // keeps a hidden third-party-cookies tick in the page footer
              // (div#cookiesInfo); its painted ancestor spoke for it, and a
              // page agent clicked the "required" box seven times. Judged on
              // the control, not the proxy; a "cookie" class on <body> or on
              // a box that also holds the form means nothing (2026-12-12).
              const inCookiePanel = node => {
                let box = node.closest?.('[id*="cookie" i],[class*="cookie" i],#onetrust-consent-sdk');
                return Boolean(box) && !box.matches('body,html,form')
                  && !box.querySelector('input[type="email"],input[type="tel"],input[type="file"],textarea');
              };
              const choiceVisible = node => {
                if (inCookiePanel(node)) return false;
                const proxy = choiceProxy(node);
                return Boolean(proxy) && visible(proxy);
              };
              const placeholderRx = /^\s*[-–—_:]*\s*(required|valj(?: ett varde)?|select a value|choose a value|wahle einen wert|kies een waarde|selecteer een waarde|choisir une valeur|selectionner une valeur|seleccione un valor|seleziona un valore|wybierz wartosc|vaelg en vaerdi|vælg en værdi|velg en verdi|valitse arvo|vyberte hodnotu|select|select one|choose one|please choose|required selection|select an option|choose an option|please select|please choose an option|please select an option|select one option|bitte wahle eine option|wahle eine option|eine option auswahlen|option auswahlen|eine option wahlen|wybierz opcje|wybierz opcję|selecciona una opcion|seleziona un'?opzione|valj ett alternativ|vaelg en mulighed|vælg en mulighed|velg et alternativ|vyberte moznost|valassz egy lehetoseget|valasszon egy lehetoseget|selecteaza o optiune|valitse vaihtoehto|bitte wahlen sie eine option|bitte eine option wahlen|lutfen bir secenek secin|no answer|no response|not answered|no selection made|no selection|nothing selected|not specified|selecteer een optie|kies een optie|selecionar opcao|selecione uma opcao|selectionner une option|choisir une option|auswahlen|bitte auswahlen|auswahl treffen|bitte wahlen|seleziona un opzione|scegli un opzione|seleccione una opcion|bir secenek sec|seciniz|seleziona|scegli|seleccionar|seleccione|selecionar|selecione|selectionner|choisir|auswahlen|wahlen|selecteer|kies|wybierz|valj|velg)\s*[-–—_:]*\s*$/i;
              // Accents are not part of the meaning. A German tenant's
              // "- Bitte auswählen -" is the same empty selection as
              // "auswahlen", and testing the raw text let that placeholder
              // count as an answered country -- which is how a required
              // chooser the engine had never touched looked filled.
              // A row that is only a dash IS the empty choice: Taleo's required
              // "1. Gender" / "2. Age" opened on "-", read as answered, and
              // "Save and Continue" was refused three times (Cognizant).
              const isPlaceholder = value => placeholderRx.test(
                String(value || '').normalize('NFKD').replace(/[̀-ͯ]/g, '')
              ) || /^[\s\-–—_.:*]+$/.test(String(value || ''));
              const marketingRx = /(follow .*page|stay up to date|newsletter|marketing|promotional|job alerts|job notifications|email updates|receive emails|send me emails|email me|email communications|sms updates|text messages)/i;
              const resumeRx = /\.(pdf|docx?|rtf)\b/i;

              document.querySelectorAll('[data-eaa-field]').forEach(node => node.removeAttribute('data-eaa-field'));
              document.querySelectorAll('[data-eaa-radio-group]').forEach(node => node.removeAttribute('data-eaa-radio-group'));
              document.querySelectorAll('[data-eaa-choice-group]').forEach(node => node.removeAttribute('data-eaa-choice-group'));
              document.querySelectorAll('[data-eaa-checkbox-group]').forEach(node => node.removeAttribute('data-eaa-checkbox-group'));

              let counter = 0;
              const keyFor = node => {
                const key = `e${counter++}`;
                node.setAttribute('data-eaa-field', key);
                return key;
              };

              const fieldContainer = node => clampToSurface(node.closest(
                'fieldset, [role="radiogroup"], [role="group"], .form-group, .field, '
                + '[data-automation-id*="formField"], [class*="form-field"], '
                + '[class*="question"], [class*="input-container"], [class*="formElement"]'
              ) || node.parentElement);

              const sectionContainer = node => clampToSurface(node.closest(
                'section, article, fieldset, [role="group"], [class*="card"], '
                + '[class*="section"], [data-automation-id*="section"]'
              ) || fieldContainer(node));

              const precedingQuestionText = (node, stopContainer) => {
                // Several custom ATS pages (including MyCompas) render the
                // question as a paragraph/div immediately BEFORE a bare select
                // instead of using <label for=>. Walk backwards through a few
                // DOM levels and capture the nearest visible text block.
                let current = node;
                // A QUESTION'S DESCRIPTION IS NOT THE QUESTION. Ashby draws
                // title, description, Yes/No; the Yes/No group was labelled
                // "We may provide immigration and sponsorship support..." and
                // answered No, flipping the sponsorship Yes beside it (OpenAI).
                const describes = el => /(?:^|[-_\s])(?:description|desc|helper|help|hint|subtitle|instructions?)(?:[-_\s]|$)/i
                  .test(String(el.className || ''));
                for (let depth = 0; current && depth < 5; depth += 1) {
                  let sibling = current.previousElementSibling;
                  let checked = 0;
                  let described = '';
                  while (sibling && checked < 5) {
                    checked += 1;
                    if (visible(sibling)) {
                      const hasControl = Boolean(sibling.querySelector?.(
                        'input:not([type="hidden"]), textarea, select, [role="combobox"], [role="radio"], [role="checkbox"]'
                      ));
                      const text = clean(sibling.innerText || sibling.textContent || '');
                      if (text && !hasControl && text.length <= 2200) {
                        if (described || !describes(sibling)) return text;
                        described = text;
                      } else if (described) return described;
                    }
                    sibling = sibling.previousElementSibling;
                  }
                  if (described) return described;
                  if (current === stopContainer) break;
                  current = current.parentElement;
                  if (current === stopContainer?.parentElement) break;
                }
                return '';
              };

              const usableLabelText = (value, ownLabel = false) => {
                const text = clean(value);
                if (!text) return '';
                if (/^(required|verplicht|erforderlich|obligatoire|obbligatorio|obrigatorio|requerido|wymagane|\*)$/i.test(text)) return '';
                // A QUESTION NUMBER IS NOT THE QUESTION. Taleo prescreening puts
                // "1." in its own cell before "Please indicate what type of
                // eligibility you have to work in Canada"; labelled "1.", the
                // legal reader took the permit note below for the question and
                // refused the honest "Not eligible" row (City of Edmonton).
                if (/^[(\[]?\s*(?:\d{1,3}|[a-z])\s*[.):\]]?\s*$/i.test(text)) return '';
                // A VALIDATION MESSAGE IS NOT THE QUESTION. Google Careers prints
                // "The answer is required" under each radio group; the trimmed
                // "The answer is" named both legal questions and the legal
                // reader never saw "Are you legally eligible to work...".
                if (/^(the )?(answer|field|selection|value|response|this field|this question)( is| must be)?( required| mandatory)?\.?$/i.test(text)
                    || /\b(is|are) required\.?$/i.test(text) && text.split(/\s+/).length <= 6) return '';
                // A widget's type is not its question: HR4 labels every list
                // aria-label="custom selector"; Province read as that name.
                if (/^(custom selector|custom select|dropdown|select|selector|combobox|select an option|please select\.*|no selection)$/i.test(text)) return '';
                // The formats a file box takes are not its name: Infineon's resume
                // slot was "Accepted file format: doc, docx or pdf" and got no CV.
                if (/^(?:accepted|supported|allowed|permitted|valid|erlaubte|zul[aä]ssige|unterst[uü]tzte)\s+(?:file\s*|datei)?(?:formats?|types?|files?|extensions?|formate?|typen)\b.{0,160}$/i.test(text)) return '';
                // A link's call to action names nothing (jobposting.pro: the motivation
                // box took "click here!" from the privacy line beside it).
                if (/^(click here|here|read more|more info|cliquez ici|ici|hier klicken|klicken sie hier|haga clic aqu[ií]|clicca qui)[!.]?$/i.test(text)) return '';

                // V113 A NEIGHBOUR WIDGET'S VALUE IS NOT A LABEL.
                //
                // Zoho Recruit renders each phone row as [flag select][(+90)
                // chip][number input] and each name row as [-None- salutation
                // select][text input]. The chip carries no control of its own,
                // so it survives the hasControl filter in geometricLabelFor(),
                // and it sits a few pixels to the LEFT of the input while the
                // real "Mobile" label is above -- so it wins on score and the
                // number box gets labelled "(+90)".
                //
                // The damage is not cosmetic. _semantic_profile_kind() matches
                // on the label, so a field labelled "(+90)" never reaches the
                // PROFILE-FIRST firewall; it falls through to the model, which
                // reads the label literally and answers PROFILE_PHONE_PREFIX=90
                // (claranetcareers.zohorecruit.eu, run 20260902-043755, e4) and
                // then invents 5300000000 for the next one instead of the
                // profile's real number.
                //
                // A rendered dial code or an unselected placeholder is never a
                // question. Rejecting it here -- rather than in one fallback --
                // covers every path, and the caller simply moves on to the next
                // strategy, which finds the real label above the row.
                if (/^\(\s*\+?\s*\d{1,4}\s*\)$|^\+\s*\d{1,4}$/.test(text)) return '';
                if (/^[-–—\s]*(none|null|n\/a|no selection|select|choose|select one|select an option|please select|choose one|please choose an option|please select an option|(?:bitte )?w(?:ä|a)hle eine option|eine option ausw(?:ä|a)hlen|bitte w(?:ä|a)hlen sie eine option|seciniz|seçiniz|lütfen seçiniz|selecteer|auswählen|bitte wählen|choisir|sélectionner|seleccionar|selezionar[ae])[-–—\s]*$/i.test(text)) return '';

                // A few legacy forms wrap the entire application in one label-ish
                // container. Never use a concatenation of Name/Email/Phone/CV/etc
                // as the label for every single field.
                const fieldWords = [/'?name'?/i,/email/i,/phone|telephone/i,/cv|resume/i,/eligib/i,/address/i];
                const hits = fieldWords.filter(rx => rx.test(text)).length;
                // A <label for=id> / aria-labelledby node that holds no control
                // IS this control's name, however long: IONOS's talent-pool
                // consent is 355 characters, and refusing it handed the
                // combobox the previous question's label ("Please select all
                // of your tools and competencies").
                if (!ownLabel && (text.length > 320 || (text.length > 140 && hits >= 3))) return '';
                return ownLabel ? text.slice(0, 1200) : text;
              };

              // V65 PERFORMANCE: geometry fallback used to rebuild and measure
              // every label/p/span/div candidate separately for EVERY input. On
              // large careers pages that becomes O(fields × DOM) layout work and
              // can stall before the first [ORDERED] log. Snapshot candidates
              // once per extraction pass and reuse their measured rectangles.
              const CONTROL_ISH = 'input, textarea, select, button, [role=button], [role=combobox]';
              let geometryTextCache = null;
              const geometryTextCandidates = () => {
                if (geometryTextCache) return geometryTextCache;
                geometryTextCache = [...document.querySelectorAll(
                  'label, legend, p, h1, h2, h3, h4, h5, h6, span, div'
                )]
                  .filter(visible)
                  .map(el => ({
                    el,
                    rect: el.getBoundingClientRect(),
                    text: usableLabelText(el.innerText || el.textContent || ''),
                    // V113 ...OR IS ONE ITSELF. querySelector only looks at
                    // descendants, so a custom widget -- a div carrying
                    // role=combobox and rendering its own selected value --
                    // passed this filter and offered that value as a label.
                    // Zoho's salutation dropdown next to First Name is exactly
                    // that shape, which is how the name box came back labelled
                    // "-None-". A control's rendered state is never a question.
                    hasControl: Boolean(
                      el.matches?.(CONTROL_ISH) || el.querySelector?.(CONTROL_ISH)
                    ),
                  }))
                  .filter(item => item.text && item.text.length <= 420);
                return geometryTextCache;
              };

              // A <label> that WRAPS its control (JazzHR: <label>Race/Ethnicity<select>)
              // has the option rows in its innerText. "Gender Decline to answer Female
              // Male" missed every demographic rule, and the 9-row race list was too
              // long to be a label at all, so the select took its neighbour's "City"
              // and kept the preselected decline. The name is the label minus the
              // controls inside it.
              // A label wrapping its widget also holds what the widget SHOWS.
              // Paylocity's <label for=country> read "Country United States";
              // "states" then renamed the country list Province / State.
              const WIDGET_TEXT = 'select, textarea, [role="listbox"], [role="option"],'
                + '[class*="single-value" i],[class*="singleValue" i],.ng-value-label,[class*="placeholder" i]';
              const labelOwnText = label => {
                // A <label> that names itself in aria-label says so; its text is
                // the <select>'s 194 country names (Proximus "Nationality":
                // unlabelled, dropped, "Could not insert the application").
                const named = clean(label?.getAttribute?.('aria-label') || '');
                if (named) return named;
                // AN ERROR LINE INSIDE THE LABEL IS NOT ITS NAME. Reply keeps
                // "Something's not right" in every label; it became the question.
                const faults = [...(label?.querySelectorAll?.('small[class*="error" i],[class*="error-message" i],[class*="error-text" i],[role="alert"]') || [])]
                  .filter(n => !n.querySelector('input,select,textarea'));
                if (faults.length && label.querySelector('input,textarea')) {
                  const kept = [];
                  const words = document.createTreeWalker(label, NodeFilter.SHOW_TEXT);
                  for (let t = words.nextNode(); t; t = words.nextNode()) {
                    if (!faults.some(n => n.contains(t)) && !t.parentElement?.closest?.(WIDGET_TEXT)) kept.push(t.nodeValue);
                  }
                  const rest = clean(kept.join(' ')) || clean(label.getAttribute('title') || '');
                  if (rest) return rest;
                }
                if (!label?.querySelector?.(WIDGET_TEXT)) return label?.innerText;
                const parts = [];
                const walk = document.createTreeWalker(label, NodeFilter.SHOW_TEXT);
                for (let t = walk.nextNode(); t; t = walk.nextNode()) {
                  if (t.parentElement?.closest?.(WIDGET_TEXT)) continue;
                  parts.push(t.nodeValue);
                }
                const own = parts.join(' ');
                // A CAPTION DRAWN AS A FLOATING PLACEHOLDER IS THE NAME when the
                // label says nothing else: <label><input><span class=
                // "..._placeholder">Last name</span></label> took the box
                // above's name and got the first name (CompatibL, 2026-12-25).
                if (!usableLabelText(own, true) && label.querySelector('input:not([type="hidden"]),textarea')
                    && !label.querySelector('select,[role="combobox"],[role="listbox"]')) {
                  const drawn = [...label.querySelectorAll('[class*="placeholder" i]')]
                    .filter(n => !n.querySelector('input,textarea')).map(n => usableLabelText(n.innerText, true)).filter(Boolean);
                  if (drawn.length === 1) return drawn[0];
                }
                return own;
              };
              const ownedCountMemo = new Map();
              const ownedControlCount = container => {
                if (!container?.querySelectorAll) return 0;
                let known = ownedCountMemo.get(container);
                if (known === undefined) {
                  known = ownedControlCountUncached(container);
                  ownedCountMemo.set(container, known);
                }
                return known;
              };
              const ownedControlCountUncached = container => {
                try {
                  return [...container.querySelectorAll(
                    'input:not([type="hidden"]), textarea, select, '
                    + '[role="combobox"], [role="radio"], [role="checkbox"], '
                    + '[contenteditable="true"]'
                  )].filter(visible).length;
                } catch (_) {
                  return 0;
                }
              };

              // A LIST WITHOUT ARIA IS STILL A LIST.
              //
              // PeopleForce (Alpine selectComponentController) renders every
              // dropdown as a readonly <input> -- pointer-events:none, inside a
              // clickable wrapper -- with its rows as hidden .item[data-value]
              // nodes in the same widget: no <select>, no role, no
              // aria-haspopup. Read as text, the work-authorization box got a
              // typed "Yes" and the Languages row had no options to pick from.
              // A readonly box cannot take a typed answer, so a row list in its
              // own widget is the only way in: it is a select.
              const rowText = row => clean(
                row.getAttribute('data-text') || row.getAttribute('title') || row.textContent
              );
              // A LISTBOX WITHOUT A COMBOBOX ROLE IS STILL A SELECT.
              //
              // Amadeus Fire: <label for="Anrede"> points at nothing, the value
              // rides in <input type=hidden name=Anrede>, the painted control is
              // a bare <span class="listbox-button">BITTE AUSWÄHLEN</span> and
              // its rows are <ul role=listbox><li role=option data-value=Herr>.
              // No control in the census, so three required questions were never
              // seen and the hard gate reported the form clean. Filled below.
              const listboxTriggerRows = new Map();
              const listRowsFor = node => {
                if (listboxTriggerRows.has(node)) return listboxTriggerRows.get(node);
                // HR4 (CanadaOne) does not mark its box readonly but gives it
                // data-value like its .opt[data-value] rows: the same select.
                // Read as text it took "Istanbul", the form refused to post.
                // multiselect-react-dropdown (cezanneHR, Broadway Gaming): a DISABLED
                // search box over <ul class="optionContainer"><li class="option">.
                const reactMulti = node?.tagName === 'INPUT' && !!node.closest?.('.multiSelectContainer,.multiselect-container');
                if (node?.tagName !== 'INPUT' || !(node.readOnly || node.hasAttribute('data-value') || reactMulti)) return [];
                let root = node.parentElement;
                for (let depth = 0; root && depth < 5; depth += 1, root = root.parentElement) {
                  // The widget's own filter box is part of the list, not a
                  // second control.
                  const others = [...root.querySelectorAll(
                    'input:not([type="hidden"]):not([type="search"]), textarea, select, '
                    + '[role="combobox"], [role="radio"], [role="checkbox"]'
                  )].filter(el => el !== node && visible(el));
                  if (others.length) return [];
                  const rows = [...root.querySelectorAll(reactMulti ? '.optionContainer li' : '[data-value]')].filter(row =>
                    !row.contains(node) && !row.matches('input,select,textarea') && rowText(row));
                  if (rows.length >= 2) return rows;
                }
                return [];
              };

              const geometricLabelFor = node => {
                try {
                  const nr = node.getBoundingClientRect();
                  const candidates = geometryTextCandidates()
                    .filter(item => item.el !== node && !item.el.contains?.(node))
                    .filter(item => {
                      if (item.hasControl) return false;
                      // AN OPEN LIST'S ROWS ARE NOT A LABEL. Rippling draws the
                      // open menu over the next question; "Are you legally
                      // authorized to work in the United States?" was read as
                      // "Yes No" and the job stopped (VB Spine, 2026-12-22).
                      if (item.el.closest?.('[role="listbox"],[role="option"]')
                        || item.el.querySelector?.('[role="option"]')) return false;
                      // ANOTHER WIDGET'S VALUE IS NOT A LABEL. Bending Spoons'
                      // degree editor: "Country of degree" took "Bachelor" (the
                      // Degree type box's chosen row, same line) and GPA took
                      // "Out of 4" (the Grading box above it).
                      if (item.el.closest?.('[class*="value-container" i],[class*="single-value" i],[class*="singleValue" i],.ng-value-label,'
                        + '[class*="__control" i],[class*="multi-value" i],.select2-selection__rendered,.choices__item,[role="combobox"],'
                        + '[aria-live],[class*="a11yText" i],[class*="sr-only" i],[class*="visually-hidden" i]')) return false;
                      // Ignore icon-only adornments such as the @/phone glyph
                      // immediately beside an input. They are closer than the
                      // real row label but carry no field semantics.
                      if (item.text.replace(/[^A-Za-z0-9\u00c0-\u024f]/g, '').length < 2) return false;
                      const verticalOverlap = Math.min(nr.bottom, item.rect.bottom)
                        - Math.max(nr.top, item.rect.top);
                      const centerDelta = Math.abs(
                        (nr.top + nr.bottom) / 2 - (item.rect.top + item.rect.bottom) / 2
                      );
                      const leftGap = nr.left - item.rect.right;
                      const sameRow = (verticalOverlap > 0 || centerDelta <= 24)
                        && leftGap >= -12 && leftGap <= 380;
                      const aboveGap = nr.top - item.rect.bottom;
                      const horizontalOverlap = Math.min(nr.right, item.rect.right)
                        - Math.max(nr.left, item.rect.left);
                      // An intl-tel-input wrapper rises 6px into its heading
                      // (Levi9 "Phone number*"): a little overlap is still above.
                      const directlyAbove = aboveGap >= -12 && aboveGap <= 180
                        && horizontalOverlap > Math.min(40, nr.width * 0.25);
                      // A LABEL STANDING OVER ANOTHER FIELD IS THAT FIELD'S.
                      // Levi9's two-column grid: the phone box's row also holds
                      // "Email address*" 336px to the left, which won, and the
                      // e-mail address was typed into the phone box (2026-11-17).
                      if (sameRow && !directlyAbove && leftGap > 120) {
                        const owned = [...document.querySelectorAll('input:not([type="hidden"]),select,textarea')]
                          .some(c => {
                            if (c === node || !rawVisible(c)) return false;
                            const cr = c.getBoundingClientRect();
                            const gap = cr.top - item.rect.bottom;
                            const over = Math.min(cr.right, item.rect.right) - Math.max(cr.left, item.rect.left);
                            return gap >= -12 && gap <= 80 && over > 20;
                          });
                        if (owned) return false;
                      }
                      return sameRow || directlyAbove;
                    })
                    .map(item => {
                      const verticalOverlap = Math.min(nr.bottom, item.rect.bottom)
                        - Math.max(nr.top, item.rect.top);
                      const centerDelta = Math.abs(
                        (nr.top + nr.bottom) / 2 - (item.rect.top + item.rect.bottom) / 2
                      );
                      const leftGap = nr.left - item.rect.right;
                      const sameRow = (verticalOverlap > 0 || centerDelta <= 24)
                        && leftGap >= -12 && leftGap <= 380;
                      const semanticTag = item.el.matches?.('label,legend') ? 0 : 30;
                      const score = sameRow
                        ? semanticTag + centerDelta * 3 + Math.abs(leftGap)
                        : semanticTag + 500 + Math.abs(nr.top - item.rect.bottom);
                      return {...item, score};
                    })
                    .sort((a, b) => a.score - b.score);
                  return candidates[0]?.text || '';
                } catch (_) {
                  return '';
                }
              };

              const selectToggleCarrier = new Map();
              const refereeMemo = new Map();
              // "Reference 1" over Name / Email / Phone (Paylocity): the block says
              // whose they are. The applicant's own name went out as all three
              // referees (2026-12-25).
              const refereeBlock = node => {
                for (let a = node.parentElement, d = 0; a && d < 7; a = a.parentElement, d += 1) {
                  const boxes = a.querySelectorAll('input:not([type=hidden]),select,textarea').length;
                  if (boxes > 8) return false;
                  if (/^\s*(?:(?:professional|personal|work|character|employment)\s+)?(?:reference|referee)\s*(?:#|no\.?\s*)?\d{1,2}\b(?!\s*(?:code|number|id))/i.test(a.innerText || '')) return true;
                }
                return false;
              };
              const refereeForm = node => {
                if (refereeBlock(node)) return true;
                const root = node.closest?.('form') || document.body;
                if (refereeMemo.has(root)) return refereeMemo.get(root);
                const own = clean(root.innerText || '').slice(0, 20000);
                const page = clean(document.body.innerText || '').slice(0, 20000);
                const named = /\breferee(?:s)?\b|\breferences?\s+(?:information|details|contact)|\bprovide\s+(?:\w+\s+){0,3}references?\b/i.test(own)
                  || /\breferee information\b|\breferee details\b/i.test(page);
                const shaped = [...root.querySelectorAll('select')].some(sel =>
                    /character reference|line manager|direct report|former supervisor|academic contact/i.test(sel.innerText || ''))
                  || /\bpermission to contact\b|\byears known\b|\bhow long have you known\b/i.test(own);
                // A form that asks for the applicant's own record too (job history,
                // work permission, pay) only HOLDS a references section: every box
                // of it, the applicant's street included, was read as the
                // referee's and left blank (ClearCompany, 2026-12-27).
                const applicants = /\breasons? for leaving\b|\bapplicant information\b|\bauthori[sz]ed to work\b|\bsponsorship\b|\bself-identif|\b(?:desired|expected) (?:salary|pay|compensation)\b|\bcompensation target\b/i.test(own);
                const verdict = Boolean(named && shaped && !applicants);
                refereeMemo.set(root, verdict);
                return verdict;
              };
              const popupSelectLabel = new Map();
              const labelFor = (node, container) => {
                // HALF A DATE IS NAMED BY ITS OWN aria-label. UltiPro draws
                // "Year (YYYY)" over a box whose aria-label is "From year": as a
                // bare "Year" no row rule knew it, the model wrote the END year
                // into the start, and the site refused every MDA Space form
                // ("Start date must be earlier than end date", 2026-12-20).
                if (/^(INPUT|SELECT)$/.test(node.tagName)) {
                  const half = clean(node.getAttribute('aria-label') || '');
                  if (/^(from|to|start|end|begin|completion|graduation)\b.{0,20}\b(year|month|day)$/i.test(half)) return half;
                }
                // A LOOSE <mat-label> NAMES THE ONE CONTROL IN ITS BLOCK.
                // hackajob draws "Minimum expected yearly salary" outside any
                // mat-form-field; the box had no name and stayed at 0.
                if (/^(INPUT|MAT-SELECT)$/.test(node.tagName) && !(node.labels && node.labels.length)
                    && !node.getAttribute('aria-label') && !node.getAttribute('placeholder')) {
                  for (let up = node.parentElement, d = 0; up && d < 9; up = up.parentElement, d += 1) {
                    const names = up.querySelectorAll('mat-label');
                    if (!names.length) continue;
                    if (names.length === 1 && up.querySelectorAll('input:not([type="hidden"]),mat-select,textarea,select').length === 1) {
                      const said = clean(names[0].innerText || '').replace(/\s*\*\s*$/, '').trim();
                      if (said.length >= 2) return said;
                    }
                    break;
                  }
                }
                // THE LABEL DRAWN RIGHT ABOVE A LIST IS ITS NAME. Paylocity's
                // dropdowns have no `for`: "Race and/or Ethnicity" read as
                // "Gender" and "Degree Obtained" as "Did you Graduate?", so
                // race and degree went out wrong (Goodwill, 2026-12-25).
                if (node.getAttribute('role') === 'combobox' && !/^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName)
                    && !node.getAttribute('aria-labelledby') && !node.getAttribute('aria-label')) {
                  let above = node.previousElementSibling;
                  if (!above && node.parentElement && node.parentElement.children.length === 1) above = node.parentElement.previousElementSibling;
                  if (above && above.tagName === 'LABEL' && !above.getAttribute('for')) {
                    const said = clean(above.innerText || '').replace(/\(\s*required\s*\)/i, '').trim();
                    if (said.length >= 2) return said;
                  }
                }
                // A UI5 FILE UPLOADER'S INPUT LIVES IN ITS OWN SHADOW ROOT.
                // Nothing there names it; the name is the block around the
                // <ui5-file-uploader> host. SuccessFactors' new apply page
                // (Hiab, "Resume / CV ... uploading your CV ... Browse") was
                // read as "Skip to main content" and the CV never went up
                // (2026-11-17).
                if (node.tagName === 'INPUT' && String(node.type || '').toLowerCase() === 'file') {
                  const host = node.getRootNode && node.getRootNode().host;
                  if (host && /file-uploader/i.test(host.tagName + ' ' + (host.getAttribute('data-testid') || ''))) {
                    for (let up = host.parentElement, d = 0; up && d < 12; up = up.parentElement, d += 1) {
                      if (up.querySelectorAll('[data-testid="file-uploader"],[ui5-file-uploader]').length > 1) break;
                      const said = clean(String(up.innerText || '').replace(/\bBrowse\b/gi, ' ')).slice(0, 220);
                      if (said.length >= 3) return said;
                    }
                  }
                }
                // A WORKDAY PROMPT WHOSE aria-label ECHOES ITS VALUE ("I'm not
                // authorized to work in this country right now Required") is
                // named by its fieldset legend. Acronis' "Work Eligibility"
                // read as "Country" and took "I'm a citizen" (2026-11-12).
                if (node.matches?.('button[aria-haspopup="listbox"]')) {
                  const shown = clean(node.innerText || '');
                  const aria = clean(node.getAttribute('aria-label') || '').replace(/\s*\brequired\b\s*$/i, '').trim();
                  const legend = node.closest('fieldset')?.querySelector(':scope > legend');
                  const said = legend ? clean(legend.innerText || '').replace(/\*\s*$/, '').trim() : '';
                  if (said && shown && aria && (aria === shown || aria.endsWith(shown))) return said;
                }
                // A SUCCESSFACTORS QUESTION IS AN INSTRUCTION BLOCK ABOVE AN
                // EMPTY "*" LABEL. Swiss Re's "Are you authorized/eligible to
                // work ...?", "worked for any affiliate?", "applied before?"
                // each read as "No Selection" (2026-11-12).
                const rcm = node.closest?.('.RCMFormField');
                if (rcm && !rcm.classList.contains('instructionField')) {
                  const ownLab = rcm.querySelector(':scope > label.rcmFormFieldLabel');
                  const ownSaid = clean(ownLab?.textContent || '').replace(/[*\s]+/g, ' ').trim();
                  // ...or a label that only says the box is optional (Swiss Re's
                  // salary question was labelled "This question is optional").
                  if (ownLab && (!ownSaid || /^(?:this (?:question|field) is )?(?:optional|required|mandatory)\.?$/i.test(ownSaid))) {
                    const col = rcm.closest('[class*="col-"]') || rcm;
                    let sib = col.previousElementSibling;
                    for (let k = 0; sib && k < 4; k += 1, sib = sib.previousElementSibling) {
                      if (sib.querySelector('input,select,textarea')) break;
                      const note = sib.querySelector('.instructionField .fieldComponentInput');
                      const said = note ? clean(note.innerText || note.textContent || '') : '';
                      if (said) return said;
                    }
                  }
                }
                // A COMBOBOX WHOSE LABEL IS ITS WRAPPER'S SIBLING. Bending Spoons:
                // <div><label>Question</label></div><div id=slug>react-select</div>;
                // with no for= the box took the page's "Back to job description
                // Security engineer ..." and every question stayed unanswerable.
                if (node.getAttribute?.('role') === 'combobox') {
                  for (let up = node.parentElement, d = 0; up && d < 6; up = up.parentElement, d += 1) {
                    if ([...up.querySelectorAll(controlSelector)].filter(rawVisible).length > 1) break;
                    const prev = up.previousElementSibling;
                    if (!prev || prev.querySelector('input,select,textarea,button')) continue;
                    const lab = prev.matches('label') ? prev : prev.querySelector('label');
                    const said = lab ? usableLabelText(labelOwnText(lab)) : '';
                    if (said) return said;
                  }
                }
                // A SELECT2 LIST IS NAMED BY ITS SELECTION BOX. Amazon wraps the
                // hidden <select> AND the widget in <label for="dropDownValues">,
                // whose text is the options ("Yes No Select an option"); the real
                // question sits behind the box's aria-labelledby. Read as
                // "Yes No", the illegal-drugs clearance question was answered Yes.
                if (node.tagName === 'SELECT' || node.classList?.contains('select2-selection')) {
                  const box = node.classList?.contains('select2-selection')
                    ? node
                    : node.parentElement?.querySelector?.('.select2-selection[aria-labelledby]');
                  const ids = String(box?.getAttribute?.('aria-labelledby') || '').split(/\s+/).filter(Boolean);
                  const said = ids.map(id => document.getElementById(id)).filter(Boolean)
                    .map(el => clean(el.innerText || el.textContent || '')).filter(Boolean).join(' ');
                  if (said && !/^select2-/.test(ids[0] || '')) return said;
                }
                // A CKEditor textarea is named by its question's <label>, not by
                // the editor's voice label "Rich Text Editor, question_4".
                if (node.tagName === 'TEXTAREA' && node.id && window.CKEDITOR?.instances?.[node.id]) {
                  for (let up = node.parentElement, d = 0; up && d < 5; up = up.parentElement, d += 1) {
                    const lab = [...up.querySelectorAll('label')].find(l => !l.closest('.cke'));
                    const said = lab && usableLabelText(labelOwnText(lab));
                    if (said) return said;
                  }
                }
                // Its label was found when it was recognised; the nearest text
                // can be a neighbour's error ("Error Phone is required" named
                // Hibob's salary currency Phone Number and +90 was sought).
                if (popupSelectLabel.has(node)) {
                  const said = usableLabelText(labelOwnText(popupSelectLabel.get(node)));
                  if (said) return said;
                }
                if (node.getAttribute?.('data-eaa-select-toggle') === '1') {
                  const remembered = usableLabelText(node.getAttribute('data-eaa-toggle-label') || '');
                  const carrier = selectToggleCarrier.get(node);
                  const own = carrier?.id
                    ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(carrier.id)}"]`) : null;
                  const said = usableLabelText(own ? labelOwnText(own) : carrier?.getAttribute('aria-label'));
                  if (said) return said;
                  if (remembered) return remembered;
                }
                // THE ONE LABEL IN A ONE-CONTROL GROUP IS THIS CONTROL'S. cezanneHR
                // labels every field <label for="name">, and Location's label
                // holds an info <button>; the box took the group above's
                // "LinkedIn profile", got the LinkedIn URL and its place search
                // said "No results found" -- three jobs looped (2026-11-06).
                if (node.tagName === 'INPUT' && !/^(checkbox|radio|file|hidden|submit|button)$/i.test(node.type || '')
                    && !node.getAttribute('aria-label') && !node.getAttribute('aria-labelledby')
                    && !(node.id && document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`))) {
                  for (let up = node.parentElement, d = 0; up && d < 4; up = up.parentElement, d += 1) {
                    const others = [...up.querySelectorAll('input:not([type="hidden"]),select,textarea')]
                      .filter(el => el !== node && rawVisible(el));
                    if (others.length) break;
                    const lab = [...up.querySelectorAll('label')].find(l => !l.contains(node));
                    // It IS this control's own label, however long: Broadway's
                    // 330-character GDPR question read as "Select a value" and
                    // its required tick went "No" (2026-11-06).
                    const said = lab ? usableLabelText(labelOwnText(lab), true) : '';
                    if (said) return said;
                  }
                }
                // A DROPZONE INPUT LIVES AT THE END OF <body>. Dropzone.js
                // appends its hidden <input type=file> outside the form, so
                // nothing around it names the slot: ALPLA's cover-letter and
                // certificate zones both read "CV / Resume" and both got the
                // CV. The owning zone, found through the instance, names it.
                if (node.matches?.('input[type="file"]')) {
                  const acceptList = String(node.getAttribute('accept') || '').toLowerCase()
                    .split(',').map(v => v.trim().split(';')[0]).filter(Boolean);
                  const recorderHint = `${node.className || ''} ${node.id || ''} ${node.getAttribute('name') || ''}`;
                  if ((acceptList.length && acceptList.every(v => v.startsWith('video/')))
                      || /video|recorder|camcorder|webcam/i.test(recorderHint)) {
                    return 'Video recording';
                  }
                  const zones = [
                    ...(window.Dropzone?.instances || []).map(z => z.element),
                    ...document.querySelectorAll('.dropzone, .dz-clickable'),
                  ];
                  const zone = zones.find(el => el?.dropzone?.hiddenFileInput === node)
                    || (window.Dropzone?.instances || []).find(z => z.hiddenFileInput === node)?.element;
                  if (zone) {
                    const named = clean(zone.getAttribute('aria-label'))
                      || clean(zone.previousElementSibling?.innerText)
                      || clean(zone.closest('label, fieldset')?.querySelector('label, legend')?.innerText)
                      || clean(zone.id);
                    if (named && named.length <= 80) return named;
                  }
                  // THE CARD'S FIRST LINE NAMES THE SLOT. onlyfy wraps every
                  // input in the same "Click to upload or drag and drop" label;
                  // the slot's name ("Certificates", "Cover letter/application
                  // documents") is the first line of the card holding only it.
                  // All five read "CV / Resume" and every one received the CV.
                  // skeeled: "Drag your file to this area or press the button below".
                  const genericUpload = /^(click to upload|drag (and|&) drop|drag (?:your |a )?files? |drop (?:your |a )?files? |add file|\.[a-z]{2,4}(?:,\.[a-z]{2,4})*$|upload( a)? file|choose file|browse|datei (hochladen|auswählen|hinzufügen|anhängen)|add (a )?file|attach( a)? file|ajouter un fichier|añadir archivo|aggiungi file|bestand toevoegen|dodaj plik|dosya ekle|hochladen|t[eé]l[eé]charger|subir|carica|uploaden|prześlij)/i;
                  for (let box = node.parentElement, d = 0; box && d < 12; box = box.parentElement, d += 1) {
                    if (box.querySelectorAll('input[type="file"]').length !== 1) break;
                    // A box holding the form's other fields is the form, not
                    // the card: sage.hr's CV input climbed to <form> and was
                    // named by its first line, "FIRST NAME *".
                    if ([...box.querySelectorAll('input,select,textarea')].some(el => el !== node
                        && !/^(hidden|file|submit|button)$/i.test(el.type || ''))) break;
                    const lines = String(box.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
                    // A bare section word is a heading over the real name:
                    // skeeled "Document" / "Cover letter (optional)".
                    const sectionWord = /^(documents?|attachments?|files?|uploads?|dokumente?|unterlagen|anhänge?|belgeler)\s*\*?$/i;
                    const first = clean((sectionWord.test(lines[0] || '') && lines[1] && !genericUpload.test(lines[1])) ? lines[1] : (lines[0] || ''));
                    // 'Click to upload "CV" or drag it here' names its slot in quotes.
                    const quoted = genericUpload.test(first) && first.match(/["“„']([^"”“']{2,40})["”“']/);
                    if (quoted) return clean(quoted[1]);
                    if (first && !genericUpload.test(first) && first.length <= 80 && !/^(png|jpg|pdf|doc|max)/i.test(first)) return first;
                  }
                }
                // A DATE PICKER'S PAINTED BOX HAS NO ID. flatpickr turns the
                // original <input id> into type=hidden and inserts the visible
                // altInput after it; label[for] names the hidden twin. Dstny's
                // "To" box was read as "From (max)".
                const labelledId = node.id
                  || (!node.id && node.previousElementSibling?.matches?.('input[type="hidden"][id]')
                      ? node.previousElementSibling.id : '');
                if (labelledId) {
                  // TWO LABELS MAY NAME ONE ID: Dstny heads each experience card
                  // with <label for=company>Experience #1</label> above the real
                  // "Company" label. The one nearest the control names it.
                  let all = [...document.querySelectorAll(`label[for="${(window.__eaaEsc||CSS.escape)(labelledId)}"]`)];
                  // Avature's money box has a second label that is only "€";
                  // a sign names nothing while the question stands above it.
                  const worded = all.filter(lab => /\p{L}/u.test(lab.textContent || ''));
                  // The sign is kept beside the words: without it a box in
                  // euros got the lei figure, 9900 (Deloitte Bucharest).
                  const sign = worded.length
                    ? (all.filter(lab => !worded.includes(lab)).map(lab => clean(lab.textContent)).find(t => /^[$€£¥₺₹]$/.test(t)) || '') : '';
                  if (worded.length) all = worded;
                  const reach = lab => {
                    let d = 0;
                    for (let n = node.parentElement; n; n = n.parentElement, d++) if (n.contains(lab)) return d;
                    return 99;
                  };
                  const direct = all.length > 1 ? all.sort((a, b) => reach(a) - reach(b))[0] : all[0];
                  const directOwn = Boolean(direct) && ownedControlCount(direct) === 0;
                  if (direct && usableLabelText(labelOwnText(direct), directOwn)) {
                    const words = usableLabelText(labelOwnText(direct), directOwn);
                    return sign && !words.includes(sign) ? `${words} (${sign})` : words;
                  }
                }
                // AN UPLOAD CARD NAMES ITS OWN HIDDEN INPUT. Paylocity: <label>Upload
                // Additional Files</label> + a display:none file input in one card,
                // the cover-letter card just above. With no label[for] the slot was
                // read from context, found "Cover Letter" and got the letter twice.
                if (node.matches?.('input[type="file"]')) {
                  for (let card = node.parentElement, d = 0; card && d < 2; d += 1, card = card.parentElement) {
                    if (card.querySelectorAll('input[type="file"]').length > 1) break;
                    // A card's own caption: before the input, holding no control
                    // (a radio's label is an answer, not the slot) and no file name.
                    const own = [...card.querySelectorAll('label,legend,h2,h3,h4,h5')]
                      .find(el => !el.getAttribute('for') && usableLabelText(el.innerText)
                        && clean(el.innerText).length <= 60
                        && !el.querySelector('input,select,textarea,button')
                        && !/\.(pdf|docx?|odt|rtf|txt|png|jpe?g)\b/i.test(el.innerText || '')
                        && (el.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING));
                    if (own) return usableLabelText(own.innerText);
                  }
                }
                // A LABEL WHOSE for= NAMES THE FIELD'S WRAPPER. Cornerstone
                // writes <label for="actionItem.email.idTag"> beside an input
                // with no id (the wrapper carries data-tag); the e-mail box
                // took its neighbour's "First Name". The label in the smallest
                // box that holds this control alone is its name.
                if (!node.id && !node.matches?.('input[type="file"],input[type="checkbox"],input[type="radio"]')) {
                  for (let box = node.parentElement, d = 0; box && d < 5; box = box.parentElement, d += 1) {
                    if (box.querySelectorAll(controlSelector).length > 1) break;
                    const own = [...box.querySelectorAll('label')].find(el =>
                      !el.querySelector('input,select,textarea')
                      && (el.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING));
                    const said = own ? usableLabelText(labelOwnText(own), true) : '';
                    if (said) return said;
                  }
                }
                const wrappingLabel = node.closest?.('label');
                // A <label> wrapping only this control is its name however long:
                // between.tech's 400-character RGPD consent was refused and the
                // box took the question above it ("¿Cuál es tu nivel de inglés?").
                if (
                  wrappingLabel
                  && ownedControlCount(wrappingLabel) <= 1
                  && usableLabelText(labelOwnText(wrappingLabel), true)
                ) return usableLabelText(labelOwnText(wrappingLabel), true);
                const labelledIds = clean(node.getAttribute('aria-labelledby')).split(' ').filter(Boolean);
                const labelled = labelledIds
                  .map(id => {
                    const named = document.getElementById(id);
                    // A node INSIDE the control is its value display, not its
                    // name: select2 labels its box by its own rendered span,
                    // which reads "× Istanbul" once a city is chosen -- the
                    // answered City became a new unlabelled question.
                    if (named && node.contains(named) && named !== node) return '';
                    return usableLabelText(named?.innerText, Boolean(named) && ownedControlCount(named) === 0);
                  })
                  .filter(Boolean)
                  .join(' ');
                if (labelled) return labelled;
                // MATERIAL NAMES ITSELF "LABEL VALUE". Google Careers' select
                // says aria-labelledby="c310 c311": its floating label
                // ("Country / Region") and its value, both inside the anchor.
                // Both were dropped as value displays and the field took the
                // helper text above it ("Enter a valid major") -- a country
                // list answered with "Computer Engineering".
                if (labelledIds.length >= 2) {
                  const first = document.getElementById(labelledIds[0]);
                  if (first && node.contains(first) && first !== node) {
                    const own = usableLabelText(first.innerText, true);
                    if (own) return own;
                  }
                }
                // A select2 search box is named by its selection span's
                // aria-labelledby ("1193-label": "Titel vor dem Namen"). Unread,
                // the nearest captions named it: the prefix-title box became
                // "Anrede" and took "Ing.", the suffix box "Nachname" (Frequentis).
                const s2Selection = node.closest?.('.select2-container')?.querySelector?.('.select2-selection[aria-labelledby]');
                if (s2Selection && s2Selection !== node) {
                  const s2Name = clean(s2Selection.getAttribute('aria-labelledby')).split(' ').filter(Boolean)
                    .map(id => {
                      const named = document.getElementById(id);
                      if (!named || s2Selection.contains(named)) return '';
                      return usableLabelText(named.innerText, ownedControlCount(named) === 0);
                    })
                    .filter(Boolean)
                    .join(' ');
                  if (s2Name) return s2Name;
                }

                // A Radix/shadcn bubble input is named by its twin button
                // (see optionText). eRecruiter's consent box otherwise took
                // the section heading "Zgody" for its question.
                if (node.matches?.('input[type="checkbox"], input[type="radio"]')) {
                  const twinRx = '[role="radio"],[role="checkbox"],[role="switch"]';
                  const prev = node.previousElementSibling;
                  const siblings = [...(node.parentElement?.querySelectorAll(twinRx) || [])];
                  const twin = prev?.matches?.(twinRx) ? prev : (siblings.length === 1 ? siblings[0] : null);
                  if (twin && twin !== node) {
                    const named = labelFor(twin, container);
                    if (named) return named;
                  }
                }

                // Atomic names on history inputs outrank a section caption.
                // Breezy's Work History caption otherwise names the company,
                // title and description alike and their adjacent date leaks
                // into all three answers.
                const explicitName = usableLabelText(node.getAttribute('aria-label'));
                // Workday questionnaire buttons announce only their current
                // choice ("Select One Required", "Yes Required"). The nearest
                // single-control fieldset's legend owns the QUESTION.
                const caption = clean(node.innerText || node.textContent || '');
                const spokenChoice = clean(node.getAttribute('aria-label')).replace(/\s*required\s*$/i, '').trim();
                if (node.matches('button[aria-haspopup="listbox"],[role="combobox"]')
                    && (!spokenChoice || spokenChoice.toLowerCase() === caption.toLowerCase())) {
                  const owner = node.closest('fieldset');
                  const peers = owner ? [...owner.querySelectorAll('select,[role="combobox"],button[aria-haspopup="listbox"]')].filter(visible) : [];
                  const legend = owner?.querySelector(':scope > legend');
                  // This is an explicitly owned legend, not a geometric label
                  // candidate. Keep long consent questions as well.
                  const question = clean(legend?.innerText).replace(/\s*\*\s*$/, '').slice(0, 1000);
                  if (peers.length === 1 && peers[0] === node && question) return question;
                }
                if (explicitName) return explicitName;
                // A date input never paints its placeholder: Breezy's Start/End
                // date boxes carry placeholder="Company", and read as a name it
                // made both dates "Company" -- the row turned into employment
                // and NORTHWIND was typed into a school's calendar. The visible
                // caption above names it. Education atoms name their box the
                // same way the history atoms do; the section caption
                // ("Education *") otherwise named School, Field of Study and
                // Summary alike.
                // Split name boxes too: Recruiterflow paints one caption
                // "Full Name *" over First name + Last name boxes; read as the
                // caption, Zoe Sample went into First name and bounced. Same for the
                // address parts under one "Location *" (Zip code got "Turkey").
                const paintsPlaceholder = !/^(date|datetime-local|month|week|time)$/i.test(String(node.getAttribute('type') || ''));
                const placeholderName = paintsPlaceholder ? usableLabelText(node.getAttribute('placeholder')) : '';
                // A sentence in a prose box's placeholder IS its question
                // ("Describe your motivations for this position").
                if (node.tagName === 'TEXTAREA' && placeholderName && placeholderName.split(/\s+/).length >= 3) {
                  return placeholderName;
                }
                // THE "OTHER" BOX OF A CHOICE GROUP. BambooHR draws
                // <input name="..._other" placeholder="Please Specify"> right
                // after the radio group; geometry named it after the option
                // above ("International Student") and it was answered "Yes".
                // It is the group's question, asked for the Other option.
                if (node.matches?.('input:not([type]),input[type="text"]')
                    && (/(^|[-_.\[])other\]?$/i.test(String(node.name || node.id || ''))
                      || /^(please )?(specify|explain|describe)\b|^(bitte )?angeben|^pr[ée]cise[zr]|^especifique|^specificare|^belirtin/i.test(String(node.getAttribute('placeholder') || '').trim()))) {
                  let hop = node;
                  for (let i = 0; i < 5 && hop && !hop.previousElementSibling; i++) hop = hop.parentElement;
                  const group = hop?.previousElementSibling;
                  const choices = group ? [...group.querySelectorAll('input[type="radio"],input[type="checkbox"]')] : [];
                  const lastText = choices.length ? clean(choices[choices.length - 1].closest('label')?.innerText || '') : '';
                  if (choices.length >= 2 && /^(other|others|autre|andere|sonstige|otro|otra|altro|outro|inne|diğer|overig)\b/i.test(lastText)) {
                    const ask = clean(group.querySelector('legend,[role="radiogroup"] label,label:not(:has(input))')?.innerText || '').replace(/\s*\*\s*$/, '');
                    if (ask) return `${ask.replace(/[?:]+/g, '').trim().slice(0, 300)} - ${lastText}, please specify`;
                  }
                }
                if (placeholderName && /^(company(?: name)?|employer(?: name)?|job title|position(?: title)?|title|description|responsibilities|school(?: name)?|institution|university|college|field of study|major|degree|discipline|summary|first name|last name|given name|family name|middle name|surname|vorname|nachname|prénom|prenom|nom|zip(?: code)?|postal code|post ?code|postleitzahl|plz|code postal|city|town|state|province|street(?: address)?|name|full name|e-?mail(?: address)?|phone(?: number)?|mobile(?: (?:phone|number))?|telephone(?: number)?|message|location|address)\s*\*?$/i.test(placeholderName)) {
                  // AKESO: placeholders "Name*" / "E-mail*" / "Phone number*" under one
                  // heading "Are you interested in this position?" (2026-12-11).
                  return placeholderName;
                }

                // A BARE CONSENT BOX IS NAMED BY THE SENTENCE BESIDE IT.
                // careers-page.com: <div><input type=checkbox
                // name=terms_and_condition> <span>Concordo com a termos e
                // condições & política de privacidade</span></div> -- no
                // <label>, so geometry named it after the question above it,
                // "Languages:". Only a sentence counts: a short caption beside
                // a box is one option of a checkbox group, not its question.
                if (node.matches?.('input[type="checkbox"]') && node.parentElement
                    && ownedControlCount(node.parentElement) <= 1) {
                  const sentence = usableLabelText(node.parentElement.innerText);
                  if (sentence && sentence.length >= 25) return sentence;
                }

                // A .field/.input wrapper may actually contain an entire form
                // section. Its first label belongs to the first control, not to
                // every descendant. Only borrow a container label when the
                // container owns exactly this one visible data-entry control.
                if (ownedControlCount(container) <= 1) {
                  const selectors = [
                    'legend',
                    ':scope > label',
                    '[data-automation-id*="label"]',
                    '[data-testid*="label"]',
                    '[class*="label"]'
                  ];
                  for (const selector of selectors) {
                    try {
                      const item = container?.querySelector(selector);
                      if (item && usableLabelText(item.innerText)) return usableLabelText(item.innerText);
                    } catch (_) {}
                  }
                }

                // V98 DANGLING <label for="...">.
                //
                // Many ATS templates point the group label at an id that does
                // not exist (Keka: <label for="phone"> next to
                // #mobilePhone.number). The `label[for=]` lookup above misses,
                // and the container borrow above refuses to help because the
                // group legitimately owns two controls (dial-code select +
                // number input). The control we actually fill then falls
                // through to the widget's own placeholder text and is labelled
                // "Select" — meaningless to the answering engine, to the answer
                // memory key, and to _match_field() during verification.
                //
                // A label whose `for` target does not exist is unambiguous: it
                // names this container. Borrow it when the container owns
                // exactly one such dangling label.
                if (container) {
                  let dangling = [];
                  try {
                    dangling = [...container.querySelectorAll('label[for]')].filter(item => {
                      const target = clean(item.getAttribute('for'));
                      if (!target) return false;
                      if (!usableLabelText(item.innerText)) return false;
                      try { return !document.getElementById(target); } catch (_) { return false; }
                    });
                  } catch (_) { dangling = []; }
                  const named = [];
                  for (const item of dangling) {
                    const text = usableLabelText(item.innerText);
                    if (text && !named.includes(text)) named.push(text);
                  }
                  if (named.length === 1) return named[0];
                }

                // A WRITING BOX ALONE IN ITS FIELDSET IS NAMED BY THE LEGEND,
                // ALL OF IT. Geometry took the legend's nearest line: three
                // Workday reference boxes were called "Disclaimer" (2026-12-27).
                if (node.matches('textarea,input[type="text"],input:not([type])') && !clean(node.getAttribute('aria-label'))) {
                  const set = node.closest('fieldset');
                  const legend = set?.querySelector(':scope > legend');
                  const said = legend && !legend.contains(node) ? clean(legend.innerText || '').slice(0, 1200) : '';
                  if (usableLabelText(said, true)
                      && [...set.querySelectorAll(controlSelector)].filter(visible).every(c => c === node)) return said;
                }

                // A NAME THE CONTROL CARRIES ITSELF OUTRANKS A GUESS ABOUT
                // THE LAYOUT.
                //
                // Everything below this point infers the label from where the
                // control sits on the page. Infoniqa's two-column table put
                // the "Email (repeated)" input far enough from its own cell
                // that geometry matched the FIRST row instead, and the email
                // confirmation was extracted as "Sex*" -- another field's
                // question, which is the one thing a label must never be.
                //
                // Its `aria-label="Email (repeated)"` was on the node the
                // whole time. So a positional guess is accepted only while it
                // does not CONTRADICT that name; agreement is either one
                // containing the other, which keeps the visible "Email*" over
                // the bare "Email" and with it the required asterisk.
                const ownName = clean(node.getAttribute('aria-label'));
                const genericName = /^(input|text|field|value|search|select|choose|option|combobox|listbox|dropdown|picker|custom selector|custom select|selector)$/i;
                const ownIsSpecific = ownName.length >= 3 && !genericName.test(ownName);
                const agreesWithOwn = text => {
                  if (!ownIsSpecific) return true;
                  const mine = norm(ownName), theirs = norm(text);
                  if (!mine || !theirs) return true;
                  return mine.includes(theirs) || theirs.includes(mine);
                };

                // Geometry is evaluated before the broad preceding-sibling
                // fallback. It covers both modern labels above the control and
                // legacy two-column rows where the label is to the LEFT. This
                // prevents a previous row's Name label from being assigned to
                // the current Email input.
                // THE QUESTION RIGHT BEFORE THE CONTROL'S OWN WRAPPER WINS
                // OVER GEOMETRY. Helsing draws two columns: the office
                // dropdown sat beside German's long CEFR description, geometry
                // named it after that description and the model sent "Berlin"
                // for a Munich role (2026-11-22). A wrapper holding only this
                // control, preceded by a control-free question text, is the
                // structure saying which text names it.
                // HEADING, THEN ITS HELP TEXT, THEN THE BOX: the heading asks.
                // Breezy names no control: <h3>question</h3><p>help</p><input>
                // took the help ("We use this only for legal and tax purposes")
                // and the money box took "US Dollar ($)", so the salary went
                // out as a guess (2026-12-27).
                const headed = (() => {
                  if (!node.matches?.('input,textarea,select') || !node.parentElement) return '';
                  const between = [];
                  for (let prev = node.previousElementSibling, i = 0; prev && i < 4; prev = prev.previousElementSibling, i += 1) {
                    if (prev.matches('label') || prev.matches(controlSelector) || prev.querySelector('label,' + controlSelector)) return '';
                    if (!visible(prev)) continue;
                    const said = clean(prev.innerText || '');
                    if (!/^H[1-6]$/.test(prev.tagName)) { if (said) between.unshift(said); continue; }
                    if (!between.length) return '';
                    const head = said.replace(/\s*\*\s*$/, '');
                    const paint = clean(node.getAttribute('placeholder'));
                    if (!head || (paint && norm(paint) !== norm(head))) return '';
                    const rest = between.join(' ');
                    const adds = /\?/.test(rest) || rest.length <= 25;
                    return adds && head.length + rest.length < 380 ? `${head} ${rest}` : head;
                  }
                  return '';
                })();
                const headedName = usableLabelText(headed, true);
                if (headedName && agreesWithOwn(headedName)) return headedName;

                const tightQuestion = (() => {
                  const controlSel = 'input:not([type="hidden"]), textarea, select, button[aria-haspopup], [role="combobox"], [role="radio"], [role="checkbox"]';
                  let cur = node;
                  for (let depth = 0; cur && depth < 4; depth += 1) {
                    const prev = cur.previousElementSibling;
                    if (prev) {
                      if (!visible(prev) || prev.querySelector?.(controlSel)) return '';
                      if (cur.querySelectorAll?.(controlSel).length > 1) return '';
                      const text = clean(prev.innerText || prev.textContent || '');
                      if (!text || text.length > 1200) return '';
                      return /[?*:]/.test(text.split('\n')[0]) || /\?/.test(text) ? text : '';
                    }
                    cur = cur.parentElement;
                  }
                  return '';
                })();
                const tight = usableLabelText(tightQuestion);
                if (tight && agreesWithOwn(tight)) return tight;

                const geometric = usableLabelText(geometricLabelFor(node));
                if (geometric && agreesWithOwn(geometric)) return geometric;

                const preceding = usableLabelText(precedingQuestionText(node, container));
                if (preceding && agreesWithOwn(preceding)) return preceding;

                if (ownIsSpecific) return ownName;

                return clean(
                  node.getAttribute('aria-label')
                  || node.getAttribute('placeholder')
                  || node.getAttribute('name')
                  || ''
                );
              };

              const groupLabelFor = container => {
                if (!container) return '';
                const legend = container.querySelector('legend');
                if (legend && clean(legend.innerText)) return clean(legend.innerText);
                const labelledIds = clean(container.getAttribute?.('aria-labelledby')).split(' ').filter(Boolean);
                const labelled = labelledIds
                  .map(id => clean(document.getElementById(id)?.innerText))
                  .filter(Boolean)
                  .join(' ');
                if (labelled) return labelled;
                // Microsoft: aria-labelledby names a missing legend; each radio
                // says "Yes, <question>" / "No, <question>" in its aria-label.
                {
                  const asks = [...container.querySelectorAll('input[aria-label]')]
                    .map(i => (clean(i.getAttribute('aria-label')).match(/^[^,]{1,20},\s*(.{10,})$/) || [])[1])
                    .filter(Boolean);
                  if (asks.length >= 2 && asks.every(a => a === asks[0])) return asks[0];
                }
                for (const selector of [
                  ':scope > label',
                  ':scope > [class*="label"]',
                  ':scope > h1', ':scope > h2', ':scope > h3', ':scope > h4',
                  ':scope > p'
                ]) {
                  try {
                    const item = container.querySelector(selector);
                    if (item && clean(item.innerText)) return clean(item.innerText);
                  } catch (_) {}
                }
                return '';
              };

              const commonAncestorFor = controls => {
                const nodes = (controls || []).filter(Boolean);
                if (!nodes.length) return null;
                let current = nodes[0];
                while (current && !nodes.every(node => current.contains(node))) {
                  current = current.parentElement;
                }
                return current || nodes[0].parentElement;
              };

              const textAboveOptions = (controls, common, optionLabels) => {
                let block = common;
                for (let depth = 0; block?.parentElement && depth < 14; depth++) {
                  const parent = block.parentElement;
                  if (parent.matches('form,body,main,[role="dialog"]')) break;
                  const foreign = [...parent.querySelectorAll('input:not([type="hidden"]),textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]')]
                    .some(node => !(controls || []).some(control => control === node || control.contains(node) || node.contains(control)));
                  if (foreign) break;
                  block = parent;
                }
                if (!block || block === common) return '';
                const lines = String(block.innerText || '').split(/\n+/).map(clean).filter(Boolean);
                const first = lines.findIndex(line => optionLabels.has(line)
                  || line === [...optionLabels].join(' '));
                if (first <= 0) return '';
                // "2", "*", "." and the question may each be a line of their own.
                const head = lines.slice(0, first);
                const starred = head.some(line => /^(?:\d{1,3}\s*)?[.)]?\s*\*|\*\s*[.)]?$/.test(line));
                const said = head.map(line => line.replace(/^\d{1,3}\s*(?:\*\s*)?[.)]\s*|^[\s*.)]+|[\s*]+$/g, ''))
                  .filter(line => usableLabelText(line, true));
                const text = (said.filter(line => /\?/.test(line)).pop() || said[said.length - 1] || '').replace(/\?{2,}/, '?').slice(0, 1200);
                return text.length >= 4 ? (starred ? `${text} *` : text) : '';
              };

              const groupQuestionLabelFor = (controls, fallbackContainer) => {
                const common = commonAncestorFor(controls) || fallbackContainer;
                const optionLabels = new Set(
                  (controls || []).map(control => clean(optionText(control))).filter(Boolean)
                );

                // THE LABEL NAMED AFTER THE RADIOS. Pinpoint (GiG, Infor): <label
                // for="..._boolean_answer">Are you employed by GiG?</label> over
                // radios "..._boolean_answer_true/_false"; the group read as the
                // page's heading "3.Questions" and was answered blind.
                const firstId = String((controls || [])[0]?.id || '');
                const baseId = firstId.replace(/[_-](?:true|false|yes|no|\d+)$/i, '');
                if (baseId && baseId !== firstId) {
                  const named = document.querySelector(`label[for="${CSS.escape(baseId)}"]`);
                  const said = named ? usableLabelText(named.innerText, true) : '';
                  if (said && !optionLabels.has(said)) return said;
                }

                // THE GROUP'S OWN ARIA NAME FIRST. Google Careers' radiogroup is
                // the controls' common ancestor and says aria-label="Are you
                // legally eligible to work in the country of employment?"; the
                // geometric read took the validation line above the options.
                const ariaOwner = common?.closest?.('[role="radiogroup"]');
                if (ariaOwner) {
                  const ariaName = usableLabelText(
                    clean(ariaOwner.getAttribute('aria-labelledby')).split(' ').filter(Boolean)
                      .map(id => clean(document.getElementById(id)?.innerText)).filter(Boolean).join(' ')
                    || ariaOwner.getAttribute('aria-label'), true);
                  // A LONG QUESTION IS STILL THE QUESTION. VICTUS (Workable)
                  // asks its GDPR consent in 1,900 characters; dropped for its
                  // length, the group was named "YES NO" and the job stopped.
                  if (ariaName && !optionLabels.has(ariaName) && ariaName.length <= 4000) {
                    return ariaName.length <= 700 ? ariaName : `${ariaName.slice(0, 500)} … ${ariaName.slice(-180)}`;
                  }
                  // Its legend missing, each radio names the question itself:
                  // "Yes, Do you currently possess 3+ years ..." (Microsoft).
                  const asks = [...ariaOwner.querySelectorAll('input[aria-label]')]
                    .map(i => (clean(i.getAttribute('aria-label')).match(/^[^,]{1,20},\s*(.{10,})$/) || [])[1])
                    .filter(Boolean);
                  if (asks.length >= 2 && asks.every(a => a === asks[0])) return asks[0].slice(0, 700);
                }
                const direct = usableLabelText(groupLabelFor(common));
                // THE OPTIONS READ TOGETHER ARE NOT THE QUESTION. Helsing's
                // Metaview consent group came out as "No Yes" and was left to
                // a model that could not tell what it asked (2026-11-21).
                const onlyOptions = direct && direct.split(/\s+/).join(' ')
                  === [...optionLabels].join(' ').split(/\s+/).join(' ');
                if (direct && !onlyOptions && !optionLabels.has(direct) && direct.length <= 180) {
                  return direct;
                }
                // The group's own ARIA name is the question, however long:
                // Oracle's consent radiogroup names a 350-character paragraph
                // via aria-labelledby, and the first option became the label.
                const owner = common?.closest?.('[role="radiogroup"],[role="group"],fieldset');
                if (owner && owner !== common) {
                  const named = usableLabelText(
                    clean(owner.getAttribute('aria-labelledby')).split(' ').filter(Boolean)
                      .map(id => clean(document.getElementById(id)?.innerText)).filter(Boolean).join(' ')
                    || owner.getAttribute('aria-label')
                    || clean(owner.querySelector(':scope > legend')?.innerText)
                  , true);
                  if (named && !optionLabels.has(named) && named.length <= 4000) {
                    return named.length <= 700 ? named : `${named.slice(0, 500)} … ${named.slice(-180)}`;
                  }
                }

                // A radiogroup often owns only options. Its question is a
                // preceding sibling of an outer wrapper, not inside the group.
                // Climb only while the wrapper owns this SAME set of choices;
                // stop before another question's controls enter the scope.
                let stop = common;
                for (let depth = 0; stop?.parentElement && depth < 4; depth++) {
                  const parent = stop.parentElement;
                  if (parent.matches('form,body,main')) break;
                  const foreign = [...parent.querySelectorAll('input:not([type="hidden"]),textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]')]
                    .some(node => !(controls || []).some(control => control === node || control.contains(node) || node.contains(control)));
                  if (foreign) break;
                  stop = parent;
                }
                const precedingRaw = precedingQuestionText(common || controls?.[0], stop);
                const preceding = usableLabelText(precedingRaw);
                // A LONG QUESTION IS STILL THE QUESTION. Helsing's Metaview
                // consent is a 600-character paragraph ending in "*" right
                // before its No/Yes; refused for length, the group was named
                // "No Yes". Its own starred/asked line names it.
                if (!preceding && precedingRaw) {
                  const raw = clean(precedingRaw);
                  const starred = raw.match(/^(.{12,1200}?)\s*\*/);
                  const asked = starred ? `${starred[1]} *`
                    : (raw.match(/[^.?!]{12,400}\?/) || [])[0] || '';
                  if (asked && !optionLabels.has(asked)) return asked.slice(0, 1200);
                  // A paragraph that only TELLS what Yes/No mean is the question
                  // too: Eurobank's privacy note ("... please click 'Yes' to
                  // provide your consent ... click 'No' to start") had no "?"
                  // or "*"; the group was named "No" and never answered.
                  if (raw.length >= 40 && [...optionLabels].some(o => raw.includes(o))) return raw.slice(-700);
                }
                if (preceding) {
                  const lines = preceding
                    .split(/\n|\|/)
                    .map(value => usableLabelText(value))
                    .filter(Boolean)
                    .filter(value => !optionLabels.has(value));
                  if (lines.length) return lines[lines.length - 1];
                }

                // THE QUESTION ABOVE, HOWEVER DEEP THE OPTIONS SIT. Paycom nests
                // its radios more wrappers down than the climb above goes, so
                // "2 * . Are you eligible to work in the United States?" was
                // read as "Yes No", no policy answered it, and Yes was sent
                // (SCCI, 2026-12-24). The largest block owning only this group
                // holds the question before its first option.
                const above = textAboveOptions(controls, common, optionLabels);
                if (above) return above;

                try {
                  const first = controls?.[0];
                  if (first) {
                    const rr = first.getBoundingClientRect();
                    const candidates = geometryTextCandidates()
                      .filter(item => {
                        if (!item.text || optionLabels.has(item.text) || item.text.length > 180) return false;
                        if (item.hasControl) return false;
                        const overlap = Math.min(rr.bottom, item.rect.bottom) - Math.max(rr.top, item.rect.top);
                        const gap = rr.left - item.rect.right;
                        return overlap > -10 && gap >= -30 && gap < 360;
                      })
                      .sort((a,b) => Math.abs(rr.left-a.rect.right) - Math.abs(rr.left-b.rect.right));
                    if (candidates.length) return candidates[0].text;
                  }
                } catch (_) {}

                const last = usableLabelText(groupLabelFor(fallbackContainer)) || '';
                const lastIsOptions = last === [...optionLabels].join(' ');
                return optionLabels.has(last) || lastIsOptions ? '' : last;
              };

              // CONTEXT IS THE FIELD'S OWN SURROUNDINGS, NOT THE WHOLE FORM.
              //
              // sectionContainer() matches [class*="card"], and InRecruiting
              // wraps every control of the application in one
              // div#vacancy__form.card-body: 46 controls, 28k characters. Its
              // innerText was handed to EVERY field as "context", so
              // classify_intent read the neighbouring "Anni totali di
              // esperienza" and locked Genere, Codice fiscale italiano,
              // Numero di cellulare and Cap residenza to EXPERIENCE_YEARS.
              // The intent lock then rejected every route that read the field
              // correctly (FILL_DEMOGRAPHIC, SKIP_OPTIONAL, FILL_TEXT), burned
              // the whole cascade per field until one echoed the locked label,
              // and wrote the years answer "2" into the Italian tax code.
              //
              // The section still names the field (its headings); the BODY
              // text may only be the block this control actually owns.
              const ownBlockFor = node => {
                let block = node;
                const mine = Math.max(1, ownedControlCount(node));
                let parent = block.parentElement;
                while (parent && parent !== document.body && parent !== document.documentElement) {
                  // Never out of the open modal: above it is the advert.
                  if (block === surface) break;
                  if (ownedControlCount(parent) > mine) break;
                  block = parent;
                  parent = parent.parentElement;
                }
                return block;
              };

              const headingsOf = perScan(section => [...section.querySelectorAll('h1,h2,h3,h4,h5,h6,legend')]
                .filter(visible));
              const contextFor = node => {
                const section = sectionContainer(node);
                if (!section) return '';
                const block = ownBlockFor(node);
                // The nearest headings ABOVE this control, not the first four
                // in a section that spans the page: on a one-card form those
                // were "Dati anagrafici | Esperienze professionali | Altre
                // informazioni" for every single field.
                const allHeadings = headingsOf(section);
                const above = allHeadings.filter(item => !block.contains(item)
                  && Boolean(item.compareDocumentPosition(block) & Node.DOCUMENT_POSITION_FOLLOWING));
                const headings = (above.length ? above.slice(-2) : allHeadings.slice(0, 2))
                  .map(item => clean(item.innerText))
                  .filter(Boolean);
                // A question rendered as a plain paragraph before the control
                // (Recruitee, MyCompas) is part of this field and sits outside
                // its block. Take only text siblings that own no control.
                const lead = [];
                let sibling = block.previousElementSibling;
                for (let step = 0; sibling && step < 3 && lead.length < 2; step += 1) {
                  if (visible(sibling) && !ownedControlCount(sibling)) {
                    const text = clean(sibling.innerText).slice(0, 180);
                    if (text && !headings.includes(text)) lead.unshift(text);
                  }
                  sibling = sibling.previousElementSibling;
                }
                const text = clean(block.innerText).slice(0, 1400);
                return clean([...headings, ...lead, text].join(' | '));
              };

              // "Please provide an answer to question 2" in plain red text, no
              // error class, no role, under a tick-box group: Apply was pressed
              // five times on a "clean" form (Scalis, 2026-12-27). Only for a
              // question with no answer yet, and only in a box it does not share.
              const plainMissing = (node, container) => {
                const own = 'input:not([type="hidden"]), textarea, select, [role="combobox"]';
                const held = [...container.querySelectorAll(own)];
                if (node ? held.length > 1 : (!held.length || held.some(c => !/^(checkbox|radio)$/.test(c.type)))) return '';
                if (node ? clean(node.value) : held.some(c => c.checked)) return '';
                if (!node && [...container.querySelectorAll('[aria-checked="true"],[data-state="checked"]')].length) return '';
                let box = container;
                for (let i = 0; box && i < 4; i++, box = box.parentElement) {
                  if (box.querySelectorAll(own).length !== held.length) return '';
                  const said = [...box.querySelectorAll('p,span,div,small')].find(e => !e.children.length && visible(e)
                    && /^please (?:provide|give|enter) an? answer\b/i.test(clean(e.textContent)));
                  if (said) return clean(said.textContent);
                }
                return '';
              };

              const errorFor = (node, container) => {
                if (!container) return '';
                const missing = plainMissing(node, container);
                if (missing) return missing;

                // Prefer errors explicitly associated with THIS control.
                // Some ATS layouts wrap several controls in one large .field
                // container; using every visible "Required" message from that
                // container made a valid First Name look invalid because a
                // neighbouring Citizenship field was still empty.
                // A DESCRIPTION IS NOT A FAULT.
                //
                // aria-describedby is where a form puts a hint, and Workday
                // puts the screen-reader announcement of what is CHOSEN there:
                // <div data-automation-id="promptAriaInstruction">1 item
                // selected, Türkiye (+90)</div>. Reading that as this control's
                // error made a correctly answered Country Phone Code invalid on
                // a page where the site itself reported aria-invalid="false"
                // and checkValidity() true -- so a complete My Information step
                // never pressed Next and the run ended asking for a human.
                //
                // The evidence a message is an error is the same evidence the
                // container scan below already requires: the author's own error
                // marking, or the control saying it is invalid.
                const errorMarkers = '[role="alert"],[aria-live="assertive"],'
                  + '[class*="error" i],[class*="invalid" i],'
                  + '[data-automation-id*="error" i]';
                const controlSaysInvalid =
                  node?.getAttribute?.('aria-invalid') === 'true';
                // A LIVE REGION ANNOUNCES; IT DOES NOT ACCUSE.
                //
                // SuccessFactors writes "Password accepted" (with an okIcon) and
                // "Password matches" into aria-live="assertive" regions named by
                // the password boxes' aria-describedby. Read as errors, both
                // boxes were invalid after a correct write and the answer guard
                // re-answered them on every pass. Only a region with nothing
                // but aria-live to its name is judged by what it says.
                const strongError = '[role="alert"],[class*="error" i],[class*="invalid" i],'
                  + '[data-automation-id*="error" i]';
                const confirms = item => {
                  if (item.matches?.(strongError) || item.querySelector?.(strongError)) return false;
                  const tokens = [item, ...item.querySelectorAll('*')]
                    .flatMap(el => String(el.className?.baseVal ?? el.className ?? '').split(/\s+/));
                  if (tokens.some(t => /^(ok|Ok|OK|success|Success|valid|Valid|passed|Passed)(?:[A-Z_-]|$)/.test(t)
                    || /^(is-valid|has-success)$/.test(t))) return true;
                  return /^\W*(password\s+(accepted|matches|is\s+strong)|passwords?\s+match\b|passwort\s+(akzeptiert|stimmt|ist\s+sicher)|passw(o|ö)rter\s+stimmen)/i
                    .test(clean(item.innerText));
                };
                const described = clean(node?.getAttribute?.('aria-describedby'))
                  .split(' ').filter(Boolean)
                  .map(id => document.getElementById(id))
                  .filter(Boolean)
                  .filter(visible)
                  .filter(item => controlSaysInvalid
                    || item.matches?.(errorMarkers)
                    || item.querySelector?.(errorMarkers))
                  .filter(item => controlSaysInvalid || !confirms(item))
                  .map(item => clean(item.innerText))
                  .filter(Boolean);
                if (described.length) return clean(described.join(' '));

                const controls = [...container.querySelectorAll(
                  'input:not([type="hidden"]), textarea, select, [role="combobox"], [aria-haspopup="listbox"]'
                )].filter(item => visible(item) || item === node);
                if (controls.length > 1) return '';

                // THE MESSAGE SITS BESIDE THE BOX'S WRAPPER. Eurobank (Vue):
                // <div class=form-floating><input class="has-error"></div>
                // <div><div class=error>Only Latin characters...</div></div>;
                // the wrapper scan never saw it and Next was pressed three
                // times on a "clean" form (2026-12-11). Only for a control that
                // marks itself in error, and only a control-free sibling.
                if (/(?:^|\s)(?:has-error|is-invalid|invalid|error)(?:\s|$)/i.test(String(node?.className || ''))) {
                  let sib = container.nextElementSibling;
                  for (let i = 0; sib && i < 2; i++, sib = sib.nextElementSibling) {
                    if (sib.querySelector('input,select,textarea')) break;
                    const err = sib.matches('[class*="error" i],[role="alert"]') ? sib : sib.querySelector('[class*="error" i],[role="alert"]');
                    const said = err && visible(err) ? clean(err.innerText) : '';
                    if (said) return said;
                  }
                }

                return clean([...container.querySelectorAll(
                  '[role="alert"], [aria-live="assertive"], [class*="error"], [class*="invalid"]'
                )]
                  .filter(visible)
                  .filter(item => controlSaysInvalid || !confirms(item))
                  // THE CONTROL'S OWN LABEL IS NOT A FAULT. Oracle draws its
                  // tick box's <label for=...> as role=status
                  // aria-live=assertive; its text "Use SMS for communication"
                  // became the optional box's error and blocked Next.
                  .filter(item => controlSaysInvalid || !(
                    item.matches?.('label') && (item.control === node
                      || (node?.id && item.getAttribute('for') === node.id))))
                  .map(item => clean(item.innerText))
                  .filter(Boolean)
                  .join(' '));
              };

              const optionText = control => {
                // THE LABEL AROUND THE CHOICE IS ITS NAME. Amazon (Stencil) puts
                // a second <label for=...-YES> holding the QUESTION in the
                // legend; read first, every option was the question and the
                // group's name became "Yes" (2026-12-21).
                const wrapping = control.closest?.('label');
                if (wrapping && control.matches?.('input[type="radio"], input[type="checkbox"]')
                    && clean(wrapping.innerText) && wrapping.querySelectorAll('input').length === 1) {
                  return clean(wrapping.innerText);
                }
                if (control.id) {
                  const label = document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(control.id)}"]`);
                  if (label && clean(label.innerText)) return clean(label.innerText);
                }
                // Named elsewhere: Recruitee's agreement box points at its rich-text
                // terms with aria-labelledby; read as its value it became 'true'.
                // The GROUP's own name is not the option's: Workable points each
                // box at "<question> <option>" (VSN, 2026-12-04).
                const groupIds = new Set((control.parentElement?.closest('[role="radiogroup"],[role="group"],fieldset')
                  ?.getAttribute('aria-labelledby') || '').split(' ').filter(Boolean));
                // An alert named there is not the option (ADP: "q_1-error").
                const byIds = (control.getAttribute('aria-labelledby') || '').split(' ').filter(id => id && !groupIds.has(id))
                  .map(id => document.getElementById(id))
                  .filter(n => n && !n.matches('[role="alert"],[slot="alert"],[id$="-error"]'))
                  .map(n => clean(n.innerText || n.textContent)).join(' ');
                if (byIds) return byIds;
                const own = clean(
                  control.getAttribute('data-automation-label')
                  || control.getAttribute('aria-label')
                  || control.closest('label')?.innerText
                );
                if (own) return own;
                // THE BUBBLE INPUT SPEAKS THROUGH ITS TWIN. Radix/shadcn draw
                // the choice as <button role=radio aria-label=...> with its
                // <label for=button> and put an unlabeled hidden native radio
                // beside it for form posting. eRecruiter's four questions read
                // as options '0','1','2','3' and nothing could answer them.
                if (control.matches?.('input[type="radio"], input[type="checkbox"]')) {
                  const twinRx = '[role="radio"],[role="checkbox"],[role="switch"]';
                  const prev = control.previousElementSibling;
                  const siblings = [...(control.parentElement?.querySelectorAll(twinRx) || [])];
                  const twin = prev?.matches?.(twinRx) ? prev : (siblings.length === 1 ? siblings[0] : null);
                  if (twin && twin !== control) {
                    const spoken = optionText(twin);
                    if (spoken && spoken !== clean(twin.getAttribute('value'))) return spoken;
                  }
                }
                // A web component draws the option's words in its own shadow
                // root: ADP's "No, I am not an Active Employee" was read as
                // "25515539" and answered blind (2026-12-27).
                if (control.shadowRoot && window.__EAA?.deepTextOf) {
                  const drawn = clean(window.__EAA.deepTextOf(control, 200));
                  if (drawn) return drawn;
                }
                return window.__EAA?.besideText?.(control) || clean(control.value || control.innerText);
              };

              // A CHOICE DRAWN ONLY WITH CLASSES. GoHire paints each option as
              // <div class="...-checkbox ...-checkbox-unchecked"> + text, no
              // input and no ARIA; the class token is the whole state.
              const CLASS_STATE_RX = /(checkbox|radio)[-_]?(un)?(checked|selected)$/i;
              const classIndicatorOf = control => {
                if (!control) return null;
                const own = [...(control.classList || [])].some(t => CLASS_STATE_RX.test(t));
                if (own) return control;
                return [...(control.querySelectorAll?.('[class]') || [])].find(
                  el => [...el.classList].some(t => CLASS_STATE_RX.test(t))) || null;
              };
              const classIndicatorState = control => {
                const ind = classIndicatorOf(control);
                if (!ind) return null;
                const token = [...ind.classList].find(t => CLASS_STATE_RX.test(t));
                const m = CLASS_STATE_RX.exec(token || '');
                return m ? !m[2] : null;
              };

              const semanticChoiceSelected = control => {
                if (!control) return false;
                {
                  const byClass = classIndicatorState(control);
                  if (byClass !== null && !control.matches?.('input')) return byClass;
                }
                if (control.matches?.('input[type="radio"],input[type="checkbox"]')) {
                  return Boolean(control.checked);
                }
                const truthy = value => ['true','checked','selected','on','active'].includes(norm(value));
                if (truthy(control.getAttribute?.('aria-checked'))) return true;
                if (truthy(control.getAttribute?.('aria-pressed'))) return true;
                if (truthy(control.getAttribute?.('data-selected'))) return true;
                if (truthy(control.getAttribute?.('data-checked'))) return true;
                if (truthy(control.getAttribute?.('data-state'))) return true;
                const stateClasses = [...(control.classList || [])];
                return stateClasses.some(token =>
                  token === 'active'
                  || /(^|[-_])(selected|checked|chosen|pressed)([-_]|$)/i.test(token)
                );
              };

              const visuallySelectedChoice = controls => {
                // Ashby-style segmented buttons can expose selection only by a
                // changed fill colour. Semantic state always wins; visual
                // contrast is used only when exactly one choice differs clearly
                // from the shared parent background.
                const explicit = controls.filter(semanticChoiceSelected);
                if (explicit.length === 1) return explicit[0];
                const rgb = value => {
                  const nums = String(value || '').match(/[\d.]+/g) || [];
                  return nums.length >= 3 ? nums.slice(0,3).map(Number) : [255,255,255];
                };
                const effectiveBackground = node => {
                  let current = node;
                  while (current) {
                    const raw = getComputedStyle(current).backgroundColor;
                    const nums = String(raw || '').match(/[\d.]+/g) || [];
                    const transparent = String(raw).includes('rgba') && Number(nums[3] || 0) === 0;
                    if (raw && raw !== 'transparent' && !transparent) return rgb(raw);
                    current = current.parentElement;
                  }
                  return [255,255,255];
                };
                const parentRgb = effectiveBackground(controls[0]?.parentElement || document.body);
                const scored = controls.map(control => {
                  const style = getComputedStyle(control);
                  const bg = rgb(style.backgroundColor);
                  const distance = Math.sqrt(bg.reduce((sum, part, index) => sum + ((part-parentRgb[index]) ** 2), 0));
                  const shadow = style.boxShadow && style.boxShadow !== 'none' ? 8 : 0;
                  return {control, score: distance + shadow};
                }).sort((a,b) => b.score-a.score);
                if (scored.length && scored[0].score >= 55 && scored[0].score-(scored[1]?.score || 0) >= 28) {
                  return scored[0].control;
                }
                return null;
              };

              const identityFor = (node, label, kind, context, extra='') => {
                // RERENDER-STABLE identity.  Context text contains current
                // values/errors and changes after every React/Workday render;
                // raw ids are also frequently generated.  Neither belongs in
                // a logical field identity.  Prefer semantic DOM attributes
                // that ATS frameworks keep stable across rerenders.
                const stableAttrs = [
                  node?.getAttribute?.('data-automation-id') || '',
                  node?.getAttribute?.('data-testid') || '',
                  node?.getAttribute?.('name') || '',
                  node?.getAttribute?.('autocomplete') || '',
                  node?.getAttribute?.('aria-labelledby') || '',
                  node?.getAttribute?.('aria-label') || '',
                  node?.getAttribute?.('role') || '',
                ].map(clean).filter(Boolean);
                return clean([kind, ...stableAttrs, label, extra].join('|'));
              };


              // A MULTISELECT KEEPS ITS ANSWER BESIDE THE INPUT.
              //
              // Workday commits a prompt as a chip and leaves the box empty
              // for ever: <ul role="listbox" data-automation-id="selectedItemList">
              // <div role="option" data-automation-id="selectedItem">LinkedIn.
              // Reading node.value therefore said "How Did You Hear About Us?"
              // was unanswered on every pass, so the engine kept reopening a
              // prompt it had already answered -- and one of those repeated
              // clicks left the application. react-select (multiValue) and Ant
              // (selection-item) render the same way.
              const CHOSEN_SEL = '[data-automation-id*="selectedItem" i],'
                + '[class*="selectedItem" i],[class*="selected-item" i],'
                + '[class*="multiValue" i],[class*="selection-item" i],'
                + '[class*="multi-select-pill" i] [class*="label" i],[class*="multi-select-pill__value-text" i],'
                + '.react-tagsinput-tag,.bootstrap-tagsinput .tag,tag.tagify__tag';
              // A CONTROL THAT TAKES SEVERAL ANSWERS SAYS SO IN ITS SHAPE.
              // Greenhouse "Please select all of your tools and competencies"
              // is react-select `value-container--is-multi` (id ends in `[]`);
              // written as one option it kept one chip and its verifier could
              // not tell a second from the first. Workday draws single prompts
              // (Country Phone Code, source) with the SAME multiselect markup,
              // so only its field id (`formField-skills`) says multi there.
              // Same list: form_engine/multi_select.py MULTI_SELECT_JS.
              const multiSelectFor = (node) => {
                if (!node) return false;
                if (node.tagName === 'SELECT') return Boolean(node.multiple);
                if (node.getAttribute('aria-multiselectable') === 'true') return true;
                if (/\bmulti-?select\b/i.test(node.getAttribute('aria-label') || '')) return true;
                const owned = clean(`${node.getAttribute('aria-controls') || ''} ${node.getAttribute('aria-owns') || ''}`)
                  .split(' ').filter(Boolean).map(id => document.getElementById(id)).filter(Boolean);
                if (owned.some(el => el.getAttribute('aria-multiselectable') === 'true')) return true;
                // SmartRecruiters' <spl-multiselect-autocomplete>: the input
                // lives in its shadow root; read as a single select, every
                // re-click toggled the chosen row off (Bosch, 2026-11-10).
                for (let n = node, i = 0; n && i < 12; i++) {
                  if (/^spl-multiselect/i.test(String(n.tagName || ''))) return true;
                  n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
                }
                try {
                  return Boolean(node.closest(
                    '[class*="value-container--is-multi"],[class*="ValueContainer--is-multi"],'
                    + '[data-automation-id="formField-skills"],.ant-select-multiple,'
                    + '.select2-selection--multiple,.select2-container--multiple,.chosen-container-multi,'
                    + '.selectize-control.multi,.ts-wrapper.multi,[data-type="select-multiple"],'
                    + '.MuiAutocomplete-root:has(.MuiAutocomplete-tag),.v-select--chips,.v-select--multiple'
                    + ',[class*="multi-select-selected-options" i]'
                    // Microsoft careers: select-wrapper-multiple + pills.
                    + ',[class*="select-wrapper-multiple" i],.cx-multi-select'
                  ));
                } catch (_) { return false; }
              };

              // A TAG BOX IS A LIST WITH NO ROWS. Paylocity "Skills"
              // (react-tagsinput, "Type a skill and press enter") takes one
              // tag per Enter; read as text the whole comma list went in as
              // one tag, twice, beside the tags the CV parser had made.
              const TAG_BOX_SEL = '.react-tagsinput,[class*="tagsinput" i],[class*="tags-input" i],'
                + '[class*="tag-input" i],[class*="taginput" i],.bootstrap-tagsinput,.tagify';
              const tagInputFor = (node) => {
                if (!node || node.tagName !== 'INPUT') return false;
                const type = String(node.getAttribute('type') || 'text').toLowerCase();
                if (!['text', 'search', ''].includes(type)) return false;
                try { if (node.closest(TAG_BOX_SEL)) return true; } catch (_) {}
                return /\b(press|hit|and)\s+enter\b|enter to add/i.test(String(node.getAttribute('placeholder') || ''));
              };

              // A LIST WHOSE ARIA SITS ON THE WRAPPER. Paylocity's country
              // picker (pcty input-select) is a bare <input aria-autocomplete=
              // list>; aria-haspopup=listbox + aria-owns live on the div around
              // it, and "Turkey" is drawn in a sibling single-value div. Read as
              // text the country was always '' and was re-typed three times.
              const listboxWrapperFor = (node) => {
                if (!node || node.tagName !== 'INPUT') return null;
                let a = node.parentElement;
                for (let d = 0; a && d < 5; d += 1, a = a.parentElement) {
                  if ([...a.querySelectorAll('input,select,textarea')]
                    .some(x => x !== node && String(x.type || '').toLowerCase() !== 'hidden')) return null;
                  // Only a wrapper drawn as a SELECT (pcty "input-select"): Zoho's
                  // lyte-autocomplete City/Zip boxes also sit under a listbox
                  // popup but take free text.
                  if (clean(a.getAttribute('aria-haspopup')).toLowerCase() === 'listbox'
                      && (a.getAttribute('aria-owns') || a.getAttribute('aria-controls'))
                      && /select/i.test(String(a.className || ''))) return a;
                }
                return null;
              };
              // The chosen value drawn beside an input inside its own wrapper.
              const singleValueBeside = (node) => {
                for (let a = node?.parentElement, d = 0; a && d < 4; d += 1, a = a.parentElement) {
                  if ([...a.querySelectorAll('input,select,textarea')]
                    .some(x => x !== node && String(x.type || '').toLowerCase() !== 'hidden')) break;
                  const s = a.querySelector('[class*="single-value" i],[class*="singleValue" i],.ng-value-label');
                  if (s) return clean(s.innerText || s.textContent || '');
                }
                return '';
              };

              const committedChipsFor = (node) => {
                let owner = node;
                for (let depth = 0; depth < 5 && owner; depth++, owner = owner.parentElement) {
                  if (depth > 0) {
                    // Stop before an ancestor wide enough to hold a NEIGHBOUR's
                    // chip: Country Phone Code sits directly above Phone Number
                    // and its chip must never be read as the number's answer.
                    let others = 0;
                    for (const other of (owner.querySelectorAll?.('input,select,textarea') || [])) {
                      if (other !== node) others++;
                    }
                    if (others) break;
                  }
                  const texts = [];
                  for (const chip of (owner.querySelectorAll?.(CHOSEN_SEL) || [])) {
                    const t = clean(chip.innerText || chip.textContent || '');
                    if (t && !isPlaceholder(t) && !texts.includes(t)) texts.push(t);
                  }
                  if (texts.length) return texts.join('||');
                }
                return '';
              };

              const selectedValueFor = (node, container) => {
                // V99 WORKDAY OPAQUE CONTROL VALUE.
                //
                // Workday renders a committed choice as
                //   <button value="c2e3bac5bbbb47b29dfc6e8b56a1586e"
                //           aria-label="Country Turkiye Required">Turkiye</button>
                // where .value is an internal GUID and the DISPLAY is the button
                // text. Reading `node.value || node.innerText` short-circuits on
                // the non-empty GUID, so verification compared "c2e3bac5..." with
                // "Turkiye", judged the selection uncommitted, and answered the
                // same field over and over ("selected ok but not accepted").
                //
                // For a <button> the text IS the value; .value is a submission
                // detail. An opaque hash/UUID is never a display value either.
                const _tagName = String(node?.tagName || '').toLowerCase();
                const _rawValue = clean(node?.value);
                const _opaque = /^[0-9a-f]{16,}$/i.test(_rawValue)
                  || /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(_rawValue);
                const _displayText = clean(node?.innerText || node?.textContent || '');
                const _preferDisplay = (_tagName === 'button' || _opaque) && _displayText;
                // A row-list box (HR4 .cust-sel-input) holds its choice in
                // data-value; text typed into it is not a choice. Its empty
                // data-value read past to the typed "Istanbul" as answered.
                const _ownRows = (_tagName === 'input' && node.hasAttribute?.('data-value') && !node.readOnly)
                  ? (listRowsFor(node) || []) : [];
                if (_ownRows.length) {
                  const code = clean(node.getAttribute('data-value'));
                  if (!code) return '';
                  const row = _ownRows.find(r => clean(r.getAttribute('data-value')) === code);
                  return row ? rowText(row) : code;
                }
                const direct = clean(
                  node?.getAttribute?.('aria-valuetext')
                  || node?.getAttribute?.('data-value')
                  || (_preferDisplay ? _displayText : '')
                  || node?.value
                  || node?.innerText
                  || ''
                );
                if (direct && !isPlaceholder(direct)) return direct;

                // ARIA-compliant custom comboboxes: the selected/active option
                // may live in a controlled listbox rather than on the button/input.
                const ids = clean(
                  `${node?.getAttribute?.('aria-controls') || ''} ${node?.getAttribute?.('aria-owns') || ''}`
                ).split(' ').filter(Boolean);
                for (const id of ids) {
                  const owned = document.getElementById(id);
                  if (!owned) continue;
                  const selected = owned.querySelector?.(
                    '[aria-selected="true"],[data-selected="true"],[data-state="checked"],[data-state="selected"]'
                  );
                  const text = clean(selected?.innerText || selected?.textContent || '');
                  if (text && !isPlaceholder(text)) return text;
                }
                const activeId = node?.getAttribute?.('aria-activedescendant');
                if (activeId) {
                  const active = document.getElementById(activeId);
                  // THE HIGHLIGHT IS NOT THE CHOICE. emply's eui-dropdown keeps
                  // aria-activedescendant on the keyboard row ("5 - 10 years")
                  // after "3 - 5 years" was picked; read as the value, a right
                  // answer was reported as a wrong row and the job stopped.
                  // A row the list itself calls unselected is only a highlight.
                  const highlightOnly = active && active.getAttribute('aria-selected') === 'false';
                  const text = highlightOnly ? '' : clean(active?.innerText || active?.textContent || '');
                  if (text && !isPlaceholder(text)) return text;
                }

                // REACT-SELECT'S VALUE IS THE INPUT'S UNCLE. The field
                // container stops at `select__input-container`, and the chosen
                // `select__single-value` sits beside it in the value container:
                // Greenhouse's Location read '' after every commit, the damage
                // guard re-read it on every field and once re-answered it.
                const valueBox = node?.closest?.('[class*="value-container" i],[class*="valueContainer" i]');
                const single = valueBox?.querySelector?.('[class*="single-value" i],[class*="singleValue" i],.ng-value-label')
                  || (n=>{for(let a=n?.parentElement,d=0;a&&d<4;d+=1,a=a.parentElement){if([...a.querySelectorAll('input,select,textarea')].some(x=>x!==n&&x.type!=='hidden'))break;const s=a.querySelector('[class*="single-value" i],[class*="singleValue" i],.ng-value-label');if(s)return s;}return null;})(node);
                if (single) {
                  const text = clean(single.innerText || single.textContent || '');
                  if (text && !isPlaceholder(text)) return text;
                }

                // Framework-specific renderers (Workday/React/Material/etc.)
                // commonly expose the chosen display value in a sibling node.
                // Restrict to value/selected/prompt INPUT-ish nodes and never use
                // all option text from the open listbox.
                const local = container?.querySelectorAll?.(
                  '[data-automation-id*="selected" i],'
                  + '[data-automation-id*="value" i],'
                  + '[data-automation-id="promptInput"],'
                  + '[data-testid*="selected" i],'
                  + '[class*="selected-value" i],'
                  + '[class*="single-value" i]'
                ) || [];
                for (const el of local) {
                  // A selected-items list carries role="listbox" too, and it is
                  // the answer, not an open menu. Only a real menu is skipped.
                  const menu = el.closest?.('[role="listbox"],[role="menu"]');
                  if (menu && !menu.matches?.(CHOSEN_SEL)) continue;
                  // ANOTHER REACT-SELECT'S VALUE IS NOT THIS ONE'S. Bending Spoons'
                  // empty "How did you learn about the job?" and "overall level of
                  // English" read the "🇹🇷 Turkey" of the country box in the same
                  // section, counted as answered, and Continue stayed disabled
                  // on four jobs (2026-11-04..06).
                  const ownerBox = el.closest?.('[class*="value-container" i],[class*="valueContainer" i],[class*="-control" i]');
                  if (ownerBox && !ownerBox.contains(node)) continue;
                  const text = clean(el.value || el.innerText || el.textContent || '');
                  if (text && !isPlaceholder(text)) return text;
                }
                // A FLAG-ONLY DIAL BUTTON IS ITS OWN VALUE. Tally's "Country"
                // picker shows <img alt="TR flag"> and no text; read as empty,
                // the coverage gate held a finished form (BlueOcean, x2).
                const flagImg = node?.querySelector?.('img[alt$=" flag" i]');
                const flagCode = (String(flagImg?.getAttribute('alt') || '').match(/^([A-Za-z]{2}) flag$/i) || [])[1]
                  || ([...String(node?.querySelector?.('[class*="flag" i]')?.className || '')
                    .matchAll(/(?:^|[\s_-])(?:iti__|fi-|flag-icon-|flag-)?([a-z]{2})(?=\s|$)/gi)]
                    .map(m => m[1]).find(c => !/^(fi|ss)$/i.test(c)) || '');
                if (flagCode) {
                  try { return new Intl.DisplayNames(['en'], { type: 'region' }).of(flagCode.toUpperCase()) || ''; } catch (_e) {}
                }
                return '';
              };

              const collectionEditorFor = (node, label, container) => {
                // Search/typeahead inputs inside repeatable collections are EDITORS,
                // not the logical answer themselves. Workday's "Type to Add Skills"
                // is a common example: aria-required may be inherited by the search
                // input even when the Skills collection is optional. Treat these as
                // optional until the collection itself exposes an explicit star or a
                // field-specific validation error.
                const hint = norm([
                  label,
                  node?.getAttribute?.('placeholder') || '',
                  node?.getAttribute?.('aria-label') || '',
                  node?.getAttribute?.('data-automation-id') || '',
                  container?.querySelector?.('label,legend,h1,h2,h3,h4')?.innerText || ''
                // Ashby's placeholder "Type here..." beside "Do you have experience in
                // ...?" read as "type to add experience": every such required question
                // was optional and stayed empty (Fellow, 2026-12-28).
                ].map(part => String(part).replace(/\btype (?:it |your [\w ]{2,20}|a response |an answer )?here\b|\btype your (?:answer|response)\b/ig, ' ')).join(' '));
                return /\b(type|search|find)\b.{0,30}\b(add|skills?|languages?|experience|education|certifications?|websites?)\b/.test(hint)
                  || /\btype to add\b/.test(hint)
                  || /\badd skills?\b/.test(hint);
              };

              const NS_forStar = node => {
                try {
                  return [...node.getRootNode().querySelectorAll(`span[for="${CSS.escape(node.id)}"]`)]
                    .some(el => /^\s*\*\s*\w/.test(el.textContent || ''));
                } catch (_e) { return false; }
              };

              const requiredFor = (node, label, container, errorText='') => {
                // "* Prerequisite: ..." is a FOOTNOTE, not the required mark
                // (Schwarz talent-pool opt-in, 2026-12-20).
                const explicitLabelRequired = /\*/.test(String(label || '').replace(/\*+\s*(?:prerequisite|note|hinweis|voraussetzung|footnote)\b.*$/i, ''));
                const editor = collectionEditorFor(node, label, container);
                if (editor && !explicitLabelRequired && !clean(errorText)) {
                  return false;
                }
                // select2 draws a span; the <select> it stands for, just before
                // it, says the answer is required (Yello, 2026-12-27).
                const drawn = node?.closest?.('.select2-container')?.previousElementSibling;
                if (drawn?.tagName === 'SELECT' && (drawn.required || drawn.getAttribute('aria-required') === 'true')) return true;
                if (node?.required || node?.getAttribute?.('aria-required') === 'true' || explicitLabelRequired) {
                  return true;
                }
                // ASP.NET names a box from a <span for="id">*State</span> under it.
                if (node?.id && NS_forStar(node)) return true;
                // The mark can sit on the group itself (Cornerstone, Three
                // Ireland: role=radiogroup aria-required=true, bare radios).
                if (node?.type === 'radio'
                    && node.closest?.('[role="radiogroup"]')?.getAttribute('aria-required') === 'true') {
                  return true;
                }
                // V111 CSS-DRAWN REQUIRED MARKER.
                //
                // Ashby paints the red asterisk with a ::after rule attached to
                // a CSS-module class (`_required_f7cvd_91`) on the question
                // heading. The label text carries no `*` and the input carries
                // neither `required` nor `aria-required`, so every question on
                // the captured Enpal form reported required=false - including
                // the two language questions the applicant was obliged to
                // answer. A `required` CLASS TOKEN is an explicit author marker
                // rather than leaked neighbour text, so unlike the visual-star
                // rule below it may also speak for a choice GROUP, whose members
                // are collectively the one answer. Verified on that form: the
                // seven real questions carry the token, the optional self-ID
                // question does not.
                try {
                  // "mandatory" is the same author marker under another
                  // house style. Infoniqa writes class="mandatory" on the
                  // INPUT itself for every obliged field, and the visible
                  // asterisk lives in a separate table cell -- so a control
                  // whose own label came from aria-label carried no marker at
                  // all and eleven required fields read as optional.
                  const requiredToken = /(^|[\s_-])(required|mandatory)([\s_-]|$)/i;
                  const optionalToken = /(^|[\s_-])(optional|not[-_]?required|non[-_]?mandatory)([\s_-]|$)/i;
                  const classMarked = element => {
                    // Angular's state classes are not markers: every input of
                    // Jobvite carries "ng-valid-required", and INNIO's optional
                    // Middle Name stopped the job as a required identity field.
                    const tokens = String(element?.className || '').split(/\s+/)
                      .filter(token => !/^ng-/.test(token)).join(' ');
                    return Boolean(tokens)
                      && requiredToken.test(tokens)
                      && !optionalToken.test(tokens);
                  };
                  // A class on the CONTROL is unambiguous: it cannot have
                  // leaked from a neighbour, so it needs none of the group
                  // scoping the container marker below does.
                  if (classMarked(node)) return true;
                  // Scope it the way the visual-star rule below is scoped. A
                  // rich-text editor sits inside the required question's own
                  // container, so an unscoped marker made all twelve of its
                  // toolbar selects and list buttons "required" and deadlocked
                  // the submit gate. The marker applies to the container's sole
                  // control, or to a choice group whose members ARE the answer.
                  const marked = classMarked(container)
                    || classMarked(container?.querySelector?.('label,legend'));
                  if (marked) {
                    const groupMember = Boolean(node?.matches?.(
                      'input[type="radio"],input[type="checkbox"],[role="radio"],[role="checkbox"]'
                    ));
                    const siblings = [...(container?.querySelectorAll?.(
                      'input:not([type="hidden"]), textarea, select, [role="combobox"], [role="radio"], [role="checkbox"]'
                    ) || [])];
                    if (groupMember || siblings.length <= 1) return true;
                  }
                  // PeopleForce puts <label class="required"> in the
                  // question's own block, with the control three wrappers down
                  // inside a widget -- out of reach of `container`. The block
                  // owns this control alone, so its label speaks for it.
                  // A label FOR another control is that control's marker: Red
                  // Bull's Anhänge section opens with the CV's required
                  // label[for=cv-input-additionals], and the optional
                  // "zusätzliche Unterlagen" box below read as required.
                  const block = ownBlockFor(node);
                  const blockLabel = block?.querySelector?.('label,legend');
                  const labelsOther = Boolean(blockLabel?.htmlFor) && blockLabel.htmlFor !== node?.id;
                  if (block && block !== container && !labelsOther
                      && classMarked(blockLabel)) return true;
                  // A choice option's own block is its <li>; the question's
                  // label sits beside the whole group (Oracle pills:
                  // label.input-row__label--required + ul[role=radiogroup]).
                  if (container && node?.matches?.('[role="radio"],[role="checkbox"],input[type="radio"],button[aria-pressed]')) {
                    const groupBlock = ownBlockFor(container);
                    if (groupBlock && groupBlock !== container
                        && classMarked(groupBlock.querySelector?.('label,legend'))) return true;
                  }
                } catch (_) { /* className may be an SVGAnimatedString */ }
                // Only inherit a container-level aria-required marker when this
                // container belongs to a single control. A large ATS row may
                // contain multiple fields and previously made every neighbour
                // appear required/invalid.
                try {
                  const controls = [...(container?.querySelectorAll?.(
                    'input:not([type="hidden"]), textarea, select, [role="combobox"], [role="radio"], [role="checkbox"]'
                  ) || [])];
                  if (controls.length <= 1) {
                    if (Boolean(container?.querySelector?.('[aria-required="true"]'))) return true;
                    // V58: eRecruiter/Recruitee can render the red asterisk in a
                    // sibling label node while the input itself has neither
                    // required nor aria-required. Only inherit this visual star
                    // from a SINGLE-control container to avoid leaking one
                    // neighbour's required state to the whole row.
                    const visual = clean(container?.innerText || container?.textContent || '');
                    if (/\*/.test(visual) || /\b(required|wymagane|obligatoire|erforderlich)\b/i.test(visual)) {
                      return true;
                    }
                  }
                  return false;
                } catch (_) {
                  return false;
                }
              };

              const rows = [];
              // V105 MEDIA CONTROLS - ONE SHARED TEST.
              //
              // A careers page that embeds a culture video exposes the player's
              // seek bar and volume slider as real controls, and the seek bar's
              // label becomes the running timestamp:
              //   [FORM-COVERAGE] AI analysis required for: 0:00 / 2:19
              // ...so the application never reached Apply.
              //
              // V102 added this test to the MAIN candidate loop only. The
              // radio/checkbox group passes run FIRST and claim their nodes via
              // handledControls, so a player control collected as a "radio
              // group" never reached the guard and was still extracted. The
              // test therefore lives here now and every path calls it.
              // ONE ANSWER PER ANCESTOR, AND NONE WITHOUT MEDIA. moovijob carries
              // 3,334 hidden filter boxes; two subtree scans per ancestor per
              // control made one extraction take 26 s and the run looked hung.
              const pageHasMedia = !!(window.__EAA?.deepQueryAll
                ? window.__EAA.deepQueryAll('video,audio').length
                : document.querySelector('video,audio'));
              const mediaVerdict = new Map();
              const isMediaControl = el => {
                if (!el) return false;
                if (!pageHasMedia) return false;
                if (el.closest?.('video,audio')) return true;
                // Walk up rather than trusting the NEAREST player-ish ancestor:
                // the video often sits in a sibling subtree, so the closest
                // element matching the player selector may hold no media at all
                // and the check silently failed.
                //
                // An ancestor counts as a player only when it CONTAINS media and
                // owns NO form controls. That second half is what keeps a page
                // wrapper - which contains both the video and the application -
                // from swallowing the whole form.
                let node = el.parentElement;
                for (let depth = 0; node && depth < 8; depth += 1, node = node.parentElement) {
                  let verdict = mediaVerdict.get(node);
                  if (verdict === undefined) {
                    verdict = !node.querySelector?.('video,audio') ? 'none'
                      : (node.querySelector?.('input,select,textarea') ? 'form' : 'player');
                    mediaVerdict.set(node, verdict);
                  }
                  if (verdict === 'none') continue;
                  return verdict === 'player';
                }
                return false;
              };

              const handledControls = new Set();

              // Stable form order independent of scrolling/sticky layouts.
              const orderedControls = [...document.querySelectorAll(
                'input, textarea, select, [role="combobox"], [aria-haspopup="listbox"], '
                + '[contenteditable="true"], [role="radio"], [role="checkbox"], '
                + 'button, [role="button"]'
              )];
              const orderMap = new Map();
              orderedControls.forEach((node, index) => orderMap.set(node, index));
              const domOrderFor = node => {
                if (!node) return Number.MAX_SAFE_INTEGER;
                if (orderMap.has(node)) return orderMap.get(node);
                const descendant = node.querySelector?.(
                  'input, textarea, select, [role="combobox"], [aria-haspopup="listbox"], '
                  + '[contenteditable="true"], [role="radio"], [role="checkbox"], '
                  + 'button, [role="button"]'
                );
                return descendant && orderMap.has(descendant)
                  ? orderMap.get(descendant)
                  : Number.MAX_SAFE_INTEGER;
              };

              // Radio groups are grouped by native name first, then by nearest fieldset/group.
              const radioGroups = new Map();
              const modelGroupKeys = new Map();
              // A STYLED ICON IS NOT A SECOND CHOICE.
              //
              // Jobvite writes every option as
              //   <label><i role="checkbox" aria-checked=""></i><input type="checkbox">Yes</label>
              // The <i> is only the tick mark, but it carries a role and its
              // own aria-checked, so it was collected as a control in its own
              // right. Every Yes/No question arrived as four controls instead
              // of two, and the sponsorship question came out as TWO fields:
              // the real inputs, plus a phantom group built from the icons
              // alone. The phantom had no writable control, so filling it
              // failed with "Alan DOM'dan kayboldu" and stopped the run.
              //
              // A node that CONTAINS the native input is the option wrapper,
              // not decoration -- that shape is already handled below by
              // skipping the inner input, and must keep working.
              const mirrorsNativeControl = node => {
                if (!node || node.matches('input')) return false;
                if (node.querySelector?.('input[type="radio"],input[type="checkbox"]')) return false;
                const row = node.closest('label') || node.parentElement;
                return Boolean(row?.querySelector('input[type="radio"],input[type="checkbox"]'));
              };

              for (const radio of document.querySelectorAll('input[type="radio"], [role="radio"]')) {
                if (mirrorsNativeControl(radio)) continue;
                // A styled ARIA option can wrap its native input. They are one
                // choice, not two groups that overwrite the same container key.
                if (radio.matches('input[type="radio"]') && radio.parentElement?.closest('[role="radio"]')) continue;
                if (!choiceVisible(radio)) continue;
                if (isMediaControl(radio)) continue;
                const container = fieldContainer(radio);
                // ONE RADIOGROUP IS ONE QUESTION, whatever the names say.
                // Microsoft's AI-insights pair has name=...-choice-0 / -choice-1
                // inside one role=radiogroup; read as two questions, one got
                // "Yes" and the other "No" and each click undid the other.
                const ownGroup = radio.closest('[role="radiogroup"]');
                const sharedGroup = ownGroup
                  && ownGroup.querySelectorAll('input[type="radio"]').length >= 2
                  && new Set([...ownGroup.querySelectorAll('input[type="radio"]')].map(r => r.getAttribute('name') || '')).size > 1;
                // ONE ng-model IS ONE QUESTION, whatever the names say.
                // Cezanne/Occupop (Angular) names the referral No/Yes pair
                // name=18 / name=19 with one ng-model; read as two
                // one-option questions, each answer clicked the other one
                // off. The group is the smallest ancestor holding a sibling
                // with the same model, and only if every radio in it shares
                // that model (an ng-repeat of questions never merges).
                const ngModel = radio.matches('input[type="radio"]')
                  ? (radio.getAttribute('ng-model') || radio.getAttribute('data-ng-model') || '') : '';
                let modelGroup = null;
                if (!sharedGroup && ngModel) {
                  for (let up = radio.parentElement; up && up !== document.body && !up.matches('form'); up = up.parentElement) {
                    const all = [...up.querySelectorAll('input[type="radio"]')];
                    if (all.length < 2) continue;
                    const same = all.every(r => (r.getAttribute('ng-model') || r.getAttribute('data-ng-model') || '') === ngModel);
                    const names = new Set(all.map(r => r.getAttribute('name') || ''));
                    if (same && names.size > 1) modelGroup = up;
                    break;
                  }
                }
                if (modelGroup && !modelGroupKeys.has(modelGroup)) modelGroupKeys.set(modelGroup, `ngmodel:${modelGroupKeys.size}:${ngModel}`);
                const identity = sharedGroup ? ownGroup : modelGroup ? modelGroupKeys.get(modelGroup) : radio.getAttribute('name')
                  ? `name:${radio.getAttribute('name')}`
                  : ownGroup || container;
                if (!radioGroups.has(identity)) radioGroups.set(identity, {container, controls: []});
                radioGroups.get(identity).controls.push(radio);
              }

              // NAMELESS OPTIONS ARE STILL ONE QUESTION.
              //
              // talentstorm (Angular) writes Ja/Nein as two radios with no
              // name, each in its own div.custom-radio. The fallback container
              // is that per-option div, so the question came out as TWO
              // fields: "Ja" (checked) and "Nein" (never checked). The Nein
              // half stayed unanswered forever and the coverage gate blocked
              // "Naechster Schritt" on a finished form.
              //
              // The page may be flat -- label, Ja and Nein are sibling
              // div.row's of one tab pane that holds every other field -- so
              // no ancestor encloses just this question. Each option's ROW is
              // the widest wrapper holding no other control; an option joins
              // the previous group when its row follows that group's last row
              // with only empty siblings between (Angular leaves empty rows).
              // Text in between is the next question's label. Option texts
              // must stay distinct: "Ja, Nein, Ja, Nein" is two questions.
              const radioEntries = [...radioGroups.entries()].map(([identity, entry]) => ({
                ...entry,
                nameless: identity === entry.container,
              }));
              const anyControlSelector =
                'input:not([type="hidden"]),select,textarea,[role="combobox"],[role="checkbox"],[role="radio"]';
              const optionRowFor = controls => {
                let row = controls[0];
                while (row.parentElement && [...row.parentElement.querySelectorAll(anyControlSelector)]
                  .every(control => controls.includes(control))) {
                  row = row.parentElement;
                }
                return row;
              };
              let previousNameless = null;
              for (const entry of radioEntries) {
                if (!entry.nameless) continue;
                const row = optionRowFor(entry.controls);
                let sibling = row.previousElementSibling;
                while (sibling && !clean(sibling.innerText || '') && !sibling.querySelector(anyControlSelector)) {
                  sibling = sibling.previousElementSibling;
                }
                const target = previousNameless;
                const texts = target
                  ? [...target.controls, ...entry.controls].map(c => norm(optionText(c)))
                  : [];
                // A row that says more than its option carries the next
                // question's label: that option starts a question of its own.
                let rowRest = norm(row.innerText || '');
                for (const control of entry.controls) rowRest = rowRest.replace(norm(optionText(control)), '');
                const optionOnlyRow = !rowRest.replace(/[\s*:()\-]/g, '');
                // NOTHING BETWEEN THE TWO OPTIONS, WHATEVER WRAPS THEM. On
                // kuennecke's talentstorm form "Nein" shares its div.row with
                // the next section's consent checkbox, so its row is an inner
                // column with no previous sibling at all: Ja and Nein came out
                // as two questions, each answer unticked the other and the
                // answer guard rewrote them in turn, forever.
                const emptyBetween = (() => {
                  if (!target || !target.lastRow) return false;
                  if (!(target.lastRow.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
                  if (target.lastRow.contains(row) || row.contains(target.lastRow)) return false;
                  try {
                    const range = document.createRange();
                    range.setStartAfter(target.lastRow);
                    range.setEndBefore(row);
                    if (clean(range.toString())) return false;
                    return !range.cloneContents().querySelector(anyControlSelector);
                  } catch (_) {
                    return false;
                  }
                })();
                if (target && ((sibling && sibling === target.lastRow) || emptyBetween) && optionOnlyRow
                    && new Set(texts).size === texts.length) {
                  target.controls.push(...entry.controls);
                  target.lastRow = row;
                  // The options' common ancestor may be the whole form; the
                  // first option keeps speaking for label, key and context.
                  const common = commonAncestorFor(target.controls);
                  target.ownCommon = Boolean(common) && [...common.querySelectorAll(anyControlSelector)]
                    .every(control => target.controls.includes(control));
                  entry.merged = true;
                  continue;
                }
                entry.lastRow = row;
                previousNameless = entry;
              }

              for (const entry of radioEntries.filter(e => !e.merged)) {
                const controls = entry.controls;
                const spread = entry.ownCommon === false;
                const container = spread ? entry.container : (commonAncestorFor(controls) || entry.container);
                let options = controls.map(optionText).filter(Boolean);
                // THE QUESTION IS NOT PART OF THE OPTION. Workable names each
                // role=radio by aria-labelledby="<question> <option>": options
                // read "Pronouns The applicant/Him" while the writer saw "The applicant/Him", and
                // no radio on the form could be chosen (Datacom).
                const sharedIds = controls.map(c => (c.getAttribute('aria-labelledby') || '').split(/\s+/)[0]);
                const sharedNode = sharedIds[0] && sharedIds.every(id => id === sharedIds[0]) && controls.length >= 2
                  ? document.getElementById(sharedIds[0]) : null;
                const question = sharedNode ? clean(sharedNode.innerText || sharedNode.textContent || '') : '';
                if (question && options.length === controls.length
                    && options.every(option => option.startsWith(question) && option.length > question.length)) {
                  options = options.map(option => option.slice(question.length).trim());
                }
                if (!options.length || options.some(option => resumeRx.test(option))) continue;
                controls.forEach(control => handledControls.add(control));
                const selected = controls.find(control => control.matches('input')
                  ? Boolean(control.checked)
                  : control.getAttribute('aria-checked') === 'true');
                // THE OPTION CAN CARRY ITS QUESTION. Heyflow's picture cards
                // put "Hast du ein abgeschlossenes Studium?" in each radio's
                // data-label; read from the page the group was "Ja Nein".
                const ownQuestion = clean(controls[0]?.getAttribute?.('data-label') || '');
                const label = (ownQuestion && !options.includes(ownQuestion) && ownQuestion.length <= 300 ? ownQuestion : '')
                  || groupQuestionLabelFor(spread ? controls.slice(0, 1) : controls, entry.container)
                  // usableLabelText, not the raw container text. clean()
                  // collapses every whitespace run into a single space, so
                  // the .split() that followed never split anything and this
                  // returned the WHOLE container. On a form whose consent
                  // boxes sit in a wrapper spanning the page, the group's
                  // label became 'First name* Last name* Email* Phone*
                  // Your resume* ...', which failed option matching and
                  // stopped the run for manual intervention. usableLabelText
                  // exists to refuse exactly that shape; this path never
                  // called it.
                  || usableLabelText(container?.innerText || '');
                const context = contextFor(container);
                const rect = container.getBoundingClientRect();
                const key = keyFor(container);
                controls.forEach(control => control.setAttribute('data-eaa-radio-group', key));
                rows.push({
                  key,
                  kind: 'radio',
                  label,
                  options,
                  required: controls.some(control => requiredFor(control, label, container)),
                  value: selected ? optionText(selected) : '',
                  // Checked in the page's own HTML: the site's default, not an answer.
                  default_selection: Boolean(selected && selected.defaultChecked),
                  valid: Boolean(selected),
                  error: errorFor(null, container),
                  context_text: context,
                  identity: identityFor(controls[0], label, 'radio', context, controls.map(c => c.getAttribute('name') || '').join(',')),
                  top: rect.top,
                  dom_order: domOrderFor(controls[0] || container)
                });
              }

              // V74 CUSTOM CHOICE GROUPS. Frameworks such as Ashby render
              // required Yes/No and card choices as ordinary buttons, without
              // input[type=radio] or role=radio. Group only sibling option
              // buttons with a real nearby question; navigation, submit and
              // upload actions are explicitly excluded.
              const customChoiceGroups = new Map();
              const actionButtonRx = /^(submit|submit application|apply|apply now|next|continue|back|previous|cancel|close|save|upload|replace|choose file|browse|add|remove|search|overview|application|job description)$/i;
              const boolChoiceRx = /^(yes|no|true|false|evet|hayir|hayır|ja|nein|oui|non|si|sí|sim|nao|não|nee|nej|tak|ano|da|nu)$/i;
              const choiceSelector = 'button:not([type="submit"]):not([type="reset"]),[role="button"],input[type="button"]';
              const widgetFurniture = el => {
                // A BUTTON INSIDE A PICKER IS THE PICKER'S. Oracle draws "x"
                // (Remove value for the Country field.) and a caret (Open the
                // drop-down list for Country.) beside its combobox input; they
                // were read as a two-option radio and as collapsed section
                // headers, clicked, and the committed "Turkiye" was emptied.
                // The nearest wrapper holding any input holds only that one
                // picker input.
                let node = el.parentElement;
                for (let depth = 0; node && depth < 3; depth++, node = node.parentElement) {
                  const inputs = [...new Set(node.querySelectorAll(
                    'input:not([type="hidden"]),select,textarea,[role="combobox"]'))];
                  if (!inputs.length) continue;
                  return inputs.length === 1 && inputs[0].matches(
                    'select,[role="combobox"],[aria-autocomplete],[aria-haspopup="listbox"]');
                }
                return false;
              };
              for (const control of document.querySelectorAll(choiceSelector)) {
                if (!visible(control) || control.disabled || control.getAttribute('aria-disabled') === 'true') continue;
                if (control.matches('[role="radio"],[role="checkbox"]')) continue;
                if (control.querySelector?.('input[type="radio"],input[type="checkbox"]')) continue;
                if (control.closest('nav,header,footer,[role="navigation"],[role="tablist"],[role="menu"],[role="listbox"]')) continue;
                if (control.getAttribute('role') === 'tab') continue;
                if (widgetFurniture(control)) continue;
                const text = optionText(control);
                if (!text || text.length > 160 || actionButtonRx.test(text)) continue;
                let parent = control.parentElement;
                if (!parent) continue;
                // ONE BUTTON PER LIST ITEM IS STILL ONE GROUP. Oracle's
                // cx-select-pills draws "Pay Frequency" as ul > li > button
                // [aria-pressed]; grouped by <li>, every group had one button,
                // the required question was never seen and Next stayed disabled.
                if (parent.matches('li,[role="listitem"]')
                    && parent.parentElement?.matches('ul,ol,[role="list"]')) parent = parent.parentElement;
                if (!customChoiceGroups.has(parent)) customChoiceGroups.set(parent, []);
                customChoiceGroups.get(parent).push(control);
              }

              for (const [parent, rawControls] of customChoiceGroups.entries()) {
                const controls = [...new Set(rawControls)].filter(visible);
                if (controls.length < 2 || controls.length > 12) continue;
                const options = controls.map(optionText).filter(Boolean);
                if (options.length !== controls.length || new Set(options.map(norm)).size !== options.length) continue;
                if (options.some(option => resumeRx.test(option) || actionButtonRx.test(option))) continue;
                const fieldRoot = fieldContainer(parent) || parent.parentElement || parent;
                const label = groupQuestionLabelFor(controls, fieldRoot);
                if (!label || options.map(norm).includes(norm(label)) || label.length > 260) continue;

                // V91: a numeric stepper is one number control with two action
                // buttons; it is not a radio group whose answers are '-' / '+'.
                // Treating those buttons as choices made the first write appear
                // successful, then the verification rescan reconstructed a radio
                // field and rejected values such as 0/3/40. Leave the buttons
                // unhandled so the ordinary input pass owns the editable value.
                const stepperToken = value => norm(value).replace(/\s+/g, '');
                const stepperActions = new Set([
                  '-', '−', '–', '—', '+', '＋',
                  'minus', 'plus', 'decrement', 'increment', 'decrease', 'increase',
                  // Dayforce (Buckland) G.P.A. spinner: "Increase Value" / "Decrease Value".
                  'increasevalue', 'decreasevalue', 'incrementvalue', 'decrementvalue'
                ]);
                const stepperPair = options.length === 2
                  && options.every(option => stepperActions.has(stepperToken(option)))
                  && Boolean(
                    fieldRoot.querySelector?.(
                      'input[type="number"], input[inputmode="numeric"], input[inputmode="decimal"], '
                      + 'input[min], input[max], input[step]'
                    )
                    || (
                      /hours? per week|hourly rate|in days|how soon|start (?:the )?work|weekly hours|expected rate/i.test(label)
                      && fieldRoot.querySelector?.(
                        'input:not([type="hidden"]):not([type="button"]):not([type="submit"])'
                      )
                    )
                  );
                if (stepperPair) continue;
                // A WIZARD'S STEP LIST IS NOT A QUESTION. LHH lists "Carica il
                // tuo Curriculum / Aggiungi i tuoi dati personali / ..." as
                // job-apply-steps-nav-button-* under "Hai già un account LHH?";
                // read as a radio question it blocked Continua forever.
                if (controls.every(control => /(^|[-_\s])steps?([-_\s]|$)|stepper|wizard/i.test(
                  `${control.getAttribute('data-testid') || ''} ${control.id || ''} ${control.getAttribute('data-step') !== null ? 'step' : ''}`
                ))) continue;
                const stateful = controls.some(control =>
                  control.hasAttribute('aria-pressed')
                  || control.hasAttribute('aria-checked')
                  || control.hasAttribute('data-state')
                  || control.hasAttribute('data-selected')
                  || control.hasAttribute('data-checked')
                );
                const allBoolean = options.every(option => boolChoiceRx.test(option));
                const questionLike = /[?*]/.test(label)
                  || /question|field|form/i.test(String(fieldRoot.className || ''));
                if (!allBoolean && !stateful && !questionLike) continue;
                // A CALENDAR'S ARROWS ARE NOT ANSWERS. Infosys' "Today's Date"
                // was right in its box; the hidden month arrows were read as a
                // second question of that name and looped (2026-12-25).
                if (controls.every(c => /^(previous|next|prev) (month|year)$|^[‹›«»<>]$/i.test(
                    clean(c.getAttribute('aria-label') || c.innerText)))) continue;

                // THE HEART ON A JOB CARD IS NOT AN ANSWER. TalentHop's similar
                // jobs ("Save Cloud Network Engineer" + "...") made the advert a
                // form, and its "Proceed to Application" was never reached
                // (2026-12-27). An icon toggle has no text of its own.
                if (controls.some(c => c.hasAttribute('aria-pressed') && !clean(c.innerText)
                    && /^(?:un)?(?:save|favou?rite|bookmark|like)\b/i.test(clean(c.getAttribute('aria-label'))))) continue;

                const selected = visuallySelectedChoice(controls);
                const context = contextFor(fieldRoot);
                const rect = parent.getBoundingClientRect();
                const key = keyFor(parent);
                controls.forEach(control => {
                  handledControls.add(control);
                  control.setAttribute('data-eaa-choice-group', key);
                });
                // THE GROUP'S POSTING INPUT IS NOT A SECOND QUESTION. Ashby's
                // Yes/No buttons keep a hidden checkbox that is checked only
                // for Yes; read as its own required field, every "No" answer
                // stayed unanswered and Submit was held (Epidemic Sound, OpenAI).
                if (stateful) {
                  for (const companion of parent.querySelectorAll('input[type="checkbox"],input[type="radio"]')) {
                    if (!controls.some(control => control.contains(companion))) handledControls.add(companion);
                  }
                }
                rows.push({
                  key,
                  kind: 'radio',
                  label,
                  options,
                  required: controls.some(control => requiredFor(control, label, fieldRoot)),
                  value: selected ? optionText(selected) : '',
                  // Checked in the page's own HTML: the site's default, not an answer.
                  default_selection: Boolean(selected && selected.defaultChecked),
                  valid: Boolean(selected),
                  error: errorFor(null, fieldRoot),
                  context_text: context,
                  identity: identityFor(controls[0], label, 'radio', context, options.join(',')),
                  top: rect.top,
                  dom_order: domOrderFor(controls[0] || parent)
                });
              }

              // CLASS-ONLY CHOICE GROUPS (GoHire). Every option is a text
              // wrapper around a state-classed indicator; the wrappers of one
              // question share a parent whose header names it. Fifteen
              // "Which ... have you used?" lists were invisible to the engine
              // and the form went to Submit with all of them empty.
              {
                const groups = new Map();
                for (const ind of document.querySelectorAll('[class*="checkbox" i],[class*="radio" i]')) {
                  const token = [...(ind.classList || [])].find(t => CLASS_STATE_RX.test(t));
                  if (!token) continue;
                  if (ind.matches('input') || ind.closest('label,[role="radio"],[role="checkbox"]') || ind.querySelector('input')) continue;
                  // An open select's row tick (Angular Material's
                  // mat-pseudo-checkbox-checked) is the list, not a question:
                  // Sanofi's Phone Device Type panel became a "Landline" group.
                  if (ind.closest('[role="option"],[role="listbox"],[role="menu"]')) continue;
                  let opt = ind.parentElement;
                  for (let d = 0; opt && d < 3 && !clean(opt.innerText); d++) opt = opt.parentElement;
                  if (!opt || !visible(opt) || handledControls.has(opt)) continue;
                  if (opt.querySelector('input,select,textarea,button')) continue;
                  const text = clean(opt.innerText);
                  if (!text || text.length > 160) continue;
                  const parent = opt.parentElement;
                  if (!parent) continue;
                  const kindHint = CLASS_STATE_RX.exec(token)[1].toLowerCase();
                  if (!groups.has(parent)) groups.set(parent, {kindHint, controls: []});
                  const g = groups.get(parent);
                  if (!g.controls.includes(opt)) g.controls.push(opt);
                }
                for (const [parent, g] of groups.entries()) {
                  const controls = g.controls.filter(c => !handledControls.has(c));
                  if (!controls.length || controls.length > 30) continue;
                  const options = controls.map(c => clean(c.innerText));
                  if (new Set(options.map(norm)).size !== options.length) continue;
                  const label = groupQuestionLabelFor(controls, parent);
                  if (!label || options.map(norm).includes(norm(label)) || label.length > 400) continue;
                  // GoHire paints single answers with the same checkbox: "How
                  // many years...", "How would you rate...", Yes/No. Only a
                  // question that asks for several ("Which ... have you used?",
                  // "select all") is a tick list; one lone box is a consent.
                  const asksForSeveral = /\bwhich\b|select all|all that apply|check all|multiple|tick all|choose all/i.test(label)
                    && !/\bhow (many|much|long|would you rate)\b/i.test(label);
                  const multi = g.kindHint === 'checkbox' && (asksForSeveral || controls.length === 1);
                  const selected = controls.filter(c => classIndicatorState(c) === true);
                  const context = contextFor(parent);
                  const rect = parent.getBoundingClientRect();
                  const key = keyFor(parent);
                  controls.forEach(c => {
                    handledControls.add(c);
                    c.setAttribute(multi ? 'data-eaa-checkbox-group' : 'data-eaa-choice-group', key);
                  });
                  const required = /\*/.test(clean(parent.innerText).slice(0, label.length + 40))
                    || controls.some(c => requiredFor(c, label, parent));
                  rows.push({
                    key,
                    kind: multi ? 'checkbox_group' : 'radio',
                    label,
                    options,
                    required,
                    value: multi ? selected.map(c => clean(c.innerText)).join('||') : (selected[0] ? clean(selected[0].innerText) : ''),
                    valid: selected.length > 0,
                    error: errorFor(null, parent),
                    context_text: context,
                    identity: identityFor(controls[0], label, multi ? 'checkbox_group' : 'radio', context, options.join(',')),
                    top: rect.top,
                    dom_order: domOrderFor(controls[0] || parent)
                  });
                }
              }

              // Checkbox groups: only group checkboxes that share a real fieldset/group
              // or a common non-empty name. This avoids combining unrelated consent boxes.
              const checkboxGroups = new Map();
              // A TICK LIST THAT MIRRORS A HIDDEN SELECT IS THAT SELECT'S
              // QUESTION. Umantis draws "Wie sind Sie auf uns aufmerksam
              // geworden?" as a hidden <select> plus one checkbox per option,
              // each with its own id and no shared name. Taken one by one, 13
              // optional boxes each went to the model ("Kununu" got a
              // motivation paragraph, "Sonstiges" a profile summary). The
              // select owns the question; its options name the boxes.
              const mirroredSelectFor = checkbox => {
                const text = clean(optionText(checkbox));
                if (!text) return null;
                let node = checkbox.parentElement;
                for (let depth = 0; node && depth < 8; depth++, node = node.parentElement) {
                  if (node.matches('form,body,main')) break;
                  const select = [...node.querySelectorAll('select')].find(
                    s => !visible(s) && [...s.options].some(o => clean(o.text) === text)
                  );
                  if (select) return select;
                  // THE CLIMB ENDS AT THIS QUESTION'S OWN LABEL. Bizneo's
                  // "send your CV to our clients?" Yes/No boxes climbed into
                  // the next question's hidden Yes/No <select> (Law 4/2019)
                  // and took its label: the consent was answered "No".
                  const ownQuestion = [...node.children].some(child =>
                    child.matches('label:not([for]),legend,[class*="control-label"]')
                    && !child.querySelector('input,select,textarea')
                    && clean(child.innerText) && clean(child.innerText) !== text);
                  if (ownQuestion) break;
                }
                return null;
              };
              // A mirror only counts when the boxes ARE its options: most of
              // the select's rows must exist as boxes. One consent box whose
              // text happens to equal a row of some hidden select is not one.
              // A FIELDSET IS A LIST ONLY WHEN THE BOXES ARE ITS CONTENT.
              // Phenom (Thales) wraps the whole form in one rjsf <fieldset>
              // legended "You are applying for -": four unrelated boxes (AI
              // consent yes/no, other roles, email updates) became one group
              // at the top of the form, answered first, then re-ticked by the
              // consent pass. A group holding more other fields than boxes is
              // a form section, not the boxes' question.
              const explicitGroupFor = checkbox => {
                // A LIST A <label for> NAMES IS ITS OWN GROUP. Phenom wraps the
                // whole step in one <fieldset>; Qualtrics' "Where have you
                // seen Qualtrics?" and "Have you ever worked at Qualtrics?"
                // became one 19-box list named "Apply" (2026-11-22). Each list
                // is div#question_N under <label for="question_N">.
                for (let up = checkbox.parentElement, d = 0; up && d < 6; up = up.parentElement, d += 1) {
                  if (up.matches('fieldset,[role="group"],form')) break;
                  if (!up.id) continue;
                  const named = document.querySelector(`label[for="${(window.__eaaEsc || CSS.escape)(up.id)}"]`);
                  if (named && !named.contains(checkbox)
                      && up.querySelectorAll('input[type="checkbox"],[role="checkbox"]').length >= 2) return up;
                }
                const group = checkbox.closest('fieldset, [role="group"]');
                if (!group) return null;
                const boxes = group.querySelectorAll('input[type="checkbox"],[role="checkbox"]').length;
                const others = group.querySelectorAll(
                  'input:not([type="checkbox"]):not([type="hidden"]):not([type="radio"]),select,textarea,[role="combobox"],[role="textbox"]'
                ).length;
                return others < boxes ? group : null;
              };
              const mirrorOf = new Map();
              const mirrorHits = new Map();
              for (const checkbox of document.querySelectorAll('input[type="checkbox"], [role="checkbox"]')) {
                if (mirrorsNativeControl(checkbox) || !choiceVisible(checkbox)) continue;
                if (explicitGroupFor(checkbox)) continue;
                const select = mirroredSelectFor(checkbox);
                if (!select) continue;
                mirrorOf.set(checkbox, select);
                mirrorHits.set(select, (mirrorHits.get(select) || 0) + 1);
              }
              const trueMirror = select => {
                const rows = [...select.options].filter(o => clean(o.text)).length;
                const hits = mirrorHits.get(select) || 0;
                return hits >= 2 && hits >= Math.ceil(rows * 0.6);
              };
              // A LIST OF TICK BOXES IS ONE QUESTION. Oracle's "Location
              // Preference" draws twelve boxes with no fieldset and no shared
              // name; one by one, the model answered each with a sentence
              // naming the others. The nearest wrapper holding three or more
              // boxes and no other control is the list.
              const checkboxListFor = checkbox => {
                let node = checkbox.parentElement;
                for (let depth = 0; node && depth < 5; depth++, node = node.parentElement) {
                  if (node.matches('form,body,main')) return null;
                  if (node.querySelectorAll('input[type="checkbox"],[role="checkbox"]').length < 3) continue;
                  return node.querySelector(
                    'input:not([type="checkbox"]):not([type="hidden"]),select,textarea,[role="combobox"],[role="radio"],[role="textbox"]'
                  ) ? null : node;
                }
                return null;
              };
              // A CLOSED CHECKBOX DROPDOWN IS STILL A QUESTION. Sii's required
              // "Office location" is an <a> trigger over a display:none panel of
              // name=location_code boxes: never read, the coverage said clean
              // and Apply was pressed into "Option was not selected" until the
              // job looped (2026-12-20/21). The rows' label.click() works with
              // the panel shut, so the box is listed as it stands.
              const inClosedDropdown = checkbox => {
                if (!checkbox.matches?.('input[type="checkbox"]') || !checkbox.name) return false;
                for (let up = checkbox.parentElement, d = 0; up && d < 9; up = up.parentElement, d += 1) {
                  if (up.matches('form,body,main')) return false;
                  // The panel itself (…dropdown__scrollableOptions) is hidden;
                  // the box that holds it and its trigger is the one drawn.
                  if (!/dropdown/i.test(String(up.className || '')) || !rawVisible(up)) continue;
                  if (!visible(up)) return false;
                  const peers = [...up.querySelectorAll('input[type="checkbox"]')]
                    .filter(c => c.name === checkbox.name);
                  if (peers.length < 2 || peers.some(c => rawVisible(c))) return false;
                  const drawn = [...up.querySelectorAll('a,button,[role="button"]')]
                    .some(t => rawVisible(t) && !t.contains(checkbox) && !t.closest('label'));
                  // The outermost dropdown box holds the label too
                  // (…filter-dropdown > label + …filter-dropdown__main).
                  let box = up;
                  while (box.parentElement && /dropdown/i.test(String(box.parentElement.className || ''))
                    && !box.parentElement.matches('form,body,main')) box = box.parentElement;
                  if (drawn) closedDropdownBox.set(checkbox, box);
                  return drawn;
                }
                return false;
              };
              const closedDropdownBox = new Map();
              for (const checkbox of document.querySelectorAll('input[type="checkbox"], [role="checkbox"]')) {
                if (mirrorsNativeControl(checkbox)) continue;
                if (!choiceVisible(checkbox) && !inClosedDropdown(checkbox)) continue;
                const explicitGroup = explicitGroupFor(checkbox);
                const candidate = explicitGroup ? null : mirrorOf.get(checkbox);
                const mirror = candidate && trueMirror(candidate) ? candidate : null;
                const name = checkbox.getAttribute('name') || '';
                // ONE QUESTION, ONE NAME PER OPTION. Keka names each box
                // "screeningQuestions.<uuid>.multipleAnswers.Option N": by
                // name every box was its own optional field, the required
                // "(Select all that apply)" question above them was never
                // read and its list was left almost empty. Boxes of one
                // checkbox-only list whose names share a long stem are one
                // group.
                let stemList = null;
                if (name && !explicitGroup && !mirror) {
                  const list = checkboxListFor(checkbox);
                  if (list) {
                    const names = [...list.querySelectorAll('input[type="checkbox"]')].map(c => c.getAttribute('name') || '');
                    let stem = names[0] || '';
                    for (const other of names) { while (stem && !other.startsWith(stem)) stem = stem.slice(0, -1); }
                    if (names.every(Boolean) && new Set(names).size === names.length && stem.length >= 12) stemList = list;
                  }
                }
                const identity = explicitGroup || mirror || stemList || (name ? `name:${name}` : null)
                  || checkboxListFor(checkbox);
                if (!identity) continue;
                if (!checkboxGroups.has(identity)) {
                  checkboxGroups.set(identity, {
                    container: explicitGroup || (mirror && fieldContainer(mirror))
                      || closedDropdownBox.get(checkbox)
                      || (typeof identity === 'object' ? identity : null) || fieldContainer(checkbox),
                    controls: [],
                    question: mirror ? usableLabelText(clean(mirror.labels?.[0]?.innerText || '')) : '',
                  });
                }
                checkboxGroups.get(identity).controls.push(checkbox);
              }

              for (let {container, controls, question} of checkboxGroups.values()) {
                if (controls.length < 2) continue;
                // A GROUP BY NAME IS HELD BY ITS COMMON ANCESTOR, not by the
                // first box's own wrapper. Bizneo wraps every box in its own
                // .form-group; from the first one the label search reached the
                // NEXT question, and "Do you allow us to send your CV to our
                // clients?" was answered as the disability-quota question: No.
                if (container && !controls.every(control => container.contains(control))) {
                  let shared = controls[0].parentElement;
                  while (shared && !controls.every(control => shared.contains(control))) shared = shared.parentElement;
                  if (shared) container = shared;
                }
                // A HIDDEN COPY INSIDE THE DRAWN BOX IS THE SAME OPTION. Workable nests
                // an aria-hidden input in its role=checkbox: every row was read
                // twice, ticked twice (off again), and "None of these" with them.
                const copies = controls.filter(control => control.matches('input') && control.getAttribute('aria-hidden') === 'true'
                  && controls.some(other => other !== control && other.contains(control)));
                if (copies.length) {
                  copies.forEach(control => handledControls.add(control));
                  controls = controls.filter(control => !copies.includes(control));
                  if (controls.length < 2) continue;
                }
                const options = controls.map(optionText).filter(Boolean);
                const groupRequired = controls.some(control => requiredFor(control, optionText(control), container));
                if (options.length < 2 || (options.some(option => marketingRx.test(option)) && !groupRequired)) continue;
                // THE SAME BOX REPEATED IS NOT A LIST. Workday's three work
                // rows each carry "I currently work here"; grouped, the list
                // was named after the next label ("From") and given a date.
                if (new Set(options.map(option => clean(option).toLowerCase())).size === 1) continue;
                // EVERY BOX REQUIRED ON ITS OWN IS A SET OF SEPARATE TICKS, NOT A
                // LIST. eBay's fieldset "termAndConditions" held the T&C consent
                // and the privacy "Agree", each `required`; grouped, one answer
                // could never satisfy both and the job looped (2026-11-12).
                // ...unless they share one name: ATG's "What is your preferred
                // work location?" marks both sites `required` under
                // name="candidate.locations.value" -- one list, not two ticks;
                // split, each box got its own site name as its answer and the
                // job stopped (2026-11-16).
                const oneName = controls.every(control => control.name && control.name === controls[0].name);
                // ...and unless the GROUP itself is what is required: Workday's
                // "How long ago was your date of graduation?" is fieldset
                // [aria-required] over three required boxes; split, all three
                // durations were ticked (Ciena, 2026-12-12).
                const groupDeclared = container?.getAttribute?.('aria-required') === 'true'
                  || /CheckboxGroup$/.test(container?.getAttribute?.('data-automation-id') || '');
                if (!oneName && !groupDeclared && controls.length <= 4 && controls.every(control =>
                    control.matches('input') && (control.required || control.getAttribute('aria-required') === 'true'))) continue;
                controls.forEach(control => handledControls.add(control));
                const checked = controls.filter(control => control.matches('input')
                  ? Boolean(control.checked)
                  : control.getAttribute('aria-checked') === 'true');
                // An option's own wrapper is not the question: Bizneo's
                // .input_checkbox_label row matched [class*=label] and named
                // the group "Yes".
                const ownLabel = groupLabelFor(container);
                // Workday nests the list's fieldset in one that holds the
                // question as its <legend>; unread, the list was called by its
                // own rows ("<1 year 1-2 years 2+ years").
                const outerLegend = (() => {
                  for (let up = container?.parentElement, d = 0; up && d < 8; up = up.parentElement, d += 1) {
                    if ([...up.querySelectorAll('input:not([type=hidden]),select,textarea')].some(x => !controls.includes(x))) return '';
                    if (up.tagName !== 'FIELDSET') continue;
                    const legend = [...up.children].find(x => x.tagName === 'LEGEND');
                    return legend ? usableLabelText(legend.innerText, true) : '';
                  }
                  return '';
                })();
                const label = question || outerLegend
                  || (ownLabel && !options.some(option => clean(option) === clean(ownLabel)) ? ownLabel : '')
                  // The list's heading sits before it (Oracle's "Location
                  // Preference"), the way a radio group's question does.
                  || groupQuestionLabelFor(controls, container)
                  // usableLabelText, not the raw container text. clean()
                  // collapses every whitespace run into a single space, so
                  // the .split() that followed never split anything and this
                  // returned the WHOLE container. On a form whose consent
                  // boxes sit in a wrapper spanning the page, the group's
                  // label became 'First name* Last name* Email* Phone*
                  // Your resume* ...', which failed option matching and
                  // stopped the run for manual intervention. usableLabelText
                  // exists to refuse exactly that shape; this path never
                  // called it.
                  || usableLabelText(container?.innerText || '');
                const context = contextFor(container);
                const rect = container.getBoundingClientRect();
                // The box may already be tagged for the radio question it also
                // holds (Paycor: Veteran / Not a Veteran above three tick
                // boxes): a second tag erased the first (2026-12-25).
                const key = keyFor(container.hasAttribute('data-eaa-field') ? controls[0] : container);
                controls.forEach(control => control.setAttribute('data-eaa-checkbox-group', key));
                rows.push({
                  key,
                  kind: 'checkbox_group',
                  label,
                  options,
                  required: groupRequired || controls.some(control => requiredFor(control, label, container)),
                  value: checked.map(optionText).join('||'),
                  valid: true,
                  error: errorFor(null, container),
                  context_text: context,
                  identity: identityFor(controls[0], label, 'checkbox_group', context, controls.map(c => c.getAttribute('name') || '').join(',')),
                  top: rect.top,
                  dom_order: domOrderFor(controls[0] || container)
                });
              }

              // A SLIDER IS A QUESTION WITH NUMBERED ANSWERS. Teamtailor's
              // "On a scale of 0 to 5, how familiar are you with ServiceNow?"
              // is an opacity:0, 1px <input type=range> under a painted widget:
              // no pass read it, it stayed on 0, and the form's own "You must
              // select a value" waited behind Submit. Its rows are its steps.
              for (const range of document.querySelectorAll('input[type="range"]')) {
                if (handledControls.has(range) || !inSurface(range) || range.disabled) continue;
                const host = range.closest('[data-controller],.question,[class*="question" i],.form-group,fieldset')
                  || range.parentElement;
                if (!host || !visible(host)) continue;
                const min = Number(range.min || 0), max = Number(range.max || 100);
                const step = Number(range.step) > 0 ? Number(range.step) : 1;
                const count = Math.floor((max - min) / step + 1e-9) + 1;
                if (!(count >= 2 && count <= 21)) continue;
                handledControls.add(range);
                const options = Array.from({length: count}, (_, i) => String(+(min + i * step).toFixed(4)));
                const container = range.closest('.question,[class*="question" i],.form-group,fieldset') || host;
                const label = labelFor(range, container);
                // The page loads on a number; only a moved slider is an answer.
                const moved = range.getAttribute('data-eaa-range-set') === '1'
                  || String(range.value) !== String(range.defaultValue);
                const rect = host.getBoundingClientRect();
                const context = contextFor(container);
                rows.push({
                  key: keyFor(range),
                  kind: 'select',
                  label,
                  options,
                  required: requiredFor(range, label, container),
                  value: moved ? String(range.value) : '',
                  valid: true,
                  error: errorFor(range, container),
                  context_text: context,
                  identity: identityFor(range, label, 'select', context, range.getAttribute('name') || ''),
                  top: rect.top,
                  dom_order: domOrderFor(range)
                });
              }

              for (const list of document.querySelectorAll('[role="listbox"]')) {
                const wrap = list.parentElement;
                if (!wrap || handledControls.has(wrap)) continue;
                // AN OPEN CALENDAR'S MONTH IS NOT A QUESTION. react-datepicker
                // draws the month as role=listbox of day cells; its header became
                // a second "earliest start date" field whose options were 27..8,
                // got "Immediately", and Ashby (Arago) stopped as unrecoverable.
                // The date input beside the popup is the field.
                if (list.closest('.react-datepicker,.react-datepicker-popper,.flatpickr-calendar,.ui-datepicker,.air-datepicker,[class*="datepicker" i],[class*="date-picker" i]')) continue;
                // Avature's skills box offers "Suggestions: AWS, Arabic, ..." under
                // itself: extra chips, not a question (Deloitte, 2026-12-25).
                if (list.closest('.SemanticSuggestions,[role="region"][aria-labelledby*="suggestion" i]')) continue;
                const rows = [...list.querySelectorAll('[role="option"]')].filter(row => rowText(row));
                if (rows.length < 2) continue;
                // Its own widget only: a real control beside the list already
                // owns it (Select2, Workday, a filter box).
                if (wrap.querySelector(
                  'input:not([type="hidden"]), textarea, select, [role="combobox"], [aria-haspopup="listbox"]'
                )) continue;
                const trigger = [...wrap.children].find(el =>
                  el !== list && !el.contains(list) && visible(el) && clean(el.textContent));
                if (!trigger) continue;
                trigger.setAttribute('data-eaa-listbox-trigger', '1');
                listboxTriggerRows.set(trigger, rows);
              }

              // A BUTTON THAT PAINTS A HIDDEN SELECT IS THAT SELECT. BambooHR's
              // Fabric select: a zero-width <select> carrying the value (one
              // option) and a button[aria-haspopup=true] "Country Canada" that
              // opens the real list. Neither was a field, so Country stayed
              // Canada and Province offered Alberta..Yukon to an applicant in
              // Istanbul. The toggle is the control; the select names it.
              for (const btn of document.querySelectorAll('button[aria-haspopup]:not([aria-haspopup="listbox"]):not([role="combobox"])')) {
                if (!visible(btn)) continue;
                for (let box = btn.parentElement, d = 0; box && d < 4; d += 1, box = box.parentElement) {
                  const selects = [...box.querySelectorAll('select')];
                  const typed = [...box.querySelectorAll('input:not([type="hidden"]),textarea')].filter(visible);
                  const buttons = [...box.querySelectorAll('button[aria-haspopup]')].filter(visible);
                  if (typed.length || buttons.length > 1 || selects.length > 1) break;
                  if (selects.length === 1) {
                    const r = selects[0].getBoundingClientRect();
                    if (r.width < 3 || r.height < 3 || !visible(selects[0])) {
                      btn.setAttribute('data-eaa-select-toggle', '1');
                      selectToggleCarrier.set(btn, selects[0]);
                      // The button paints the question until something is
                      // chosen, then the choice: remember the question.
                      const picked = selects[0].options[selects[0].selectedIndex];
                      if (!btn.hasAttribute('data-eaa-toggle-label') && !(picked && clean(picked.value)) && clean(btn.innerText))
                        btn.setAttribute('data-eaa-toggle-label', clean(btn.innerText));
                    }
                    break;
                  }
                }
              }

              // A POPUP BUTTON WITH ITS OWN FORM LABEL IS A SELECT. Hibob's
              // b-single-select is div[role=button][aria-haspopup=true] named
              // by <label for=its id>: Preferred Location, the salary currency
              // and every Language/Proficiency row were never fields, and the
              // form stopped on "Both fields are required". A site menu has no
              // <label>; that is what keeps navigation out.
              for (const btn of document.querySelectorAll(
                '[role="button"][aria-haspopup]:not([aria-haspopup="listbox"]):not([aria-haspopup="false"]), button[aria-haspopup]:not([aria-haspopup="listbox"]):not([aria-haspopup="false"])'
              )) {
                if (btn.getAttribute('data-eaa-select-toggle') === '1' || !visible(btn)) continue;
                if (btn.querySelector('input:not([type="hidden"]),textarea,select')) continue;
                // A PHONE WIDGET'S COUNTRY BUTTON IS THE PHONE's, NOT A QUESTION.
                // intl-tel-input v24 (Teamtailor) titles it "Turkiet" with no
                // "+90"; claimed as a labelled popup select it became a second
                // required "Telefon*" field read as empty, and every Teamtailor
                // form stopped on it. The phone module sets the dial code.
                if (btn.closest('.iti, .intl-tel-input, [class*="PhoneInput" i], [class*="phone-input" i]')
                    || /(^|\s)iti__/.test(String(btn.className || ''))
                    || btn.getAttribute('data-eaa-global-phone-trigger') === '1') continue;
                // A DATE PICKER'S BUTTON IS THE DATE BOX'S HELPER. BambooHR's
                // "Pick a date." (aria-haspopup=dialog) beside the yyyy-mm-dd box
                // borrowed "Date Available" and became a 31-row select whose
                // day cells could never be committed: the job stopped there.
                if (/^dialog$/i.test(btn.getAttribute('aria-haspopup') || '')
                    && /\b(date|calendar|datum|fecha|data|date|tarih|kalender|calendrier|calendario|päivä|dato)\b/i.test(
                      `${btn.getAttribute('aria-label') || ''} ${btn.getAttribute('title') || ''} ${btn.closest('[data-fabric-component]')?.getAttribute('data-fabric-component') || ''}`
                    )) continue;
                // Paylocity's calendar button has no name of its own; its flyout is
                // called "info.dateAvailableToStart-flyout" and the MM/DD/YYYY box
                // sits beside it (Goodwill, 2026-12-25).
                if (/^dialog$/i.test(btn.getAttribute('aria-haspopup') || '')) {
                  let dateBox = null;
                  for (let box = btn.parentElement, d = 0; box && d < 4 && !dateBox; d += 1, box = box.parentElement) {
                    const typed = [...box.querySelectorAll('input:not([type="hidden"])')].filter(visible);
                    if (typed.length > 1) break;
                    if (typed.length === 1) dateBox = typed[0];
                  }
                  if (dateBox && (dateBox.type === 'date'
                      || /^\W*(?:(?:dd|mm|yyyy|yy|tt|jj|jjjj|aaaa|gg)\W+){1,2}(?:dd|mm|yyyy|yy|tt|jj|jjjj|aaaa|gg)\W*$/i.test(dateBox.getAttribute('placeholder') || ''))) continue;
                }
                // A LINK THAT OPENS A POLICY IS NOT A LIST. SuccessFactors'
                // "Read the Privacy Notice" (a, aria-haspopup=dialog) was read as a
                // select with no rows and ended a finished form (Getinge,
                // 2026-12-12); accept_privacy_dialog opens and accepts it.
                if (/^dialog$/i.test(btn.getAttribute('aria-haspopup') || '')
                    && /privacy|data protection|datenschutz|confidentialit|privacidad|privacybeleid|personal data|terms (?:of|and)/i.test(
                      `${btn.innerText || ''} ${btn.getAttribute('aria-label') || ''}`)) continue;
                const ownId = btn.getAttribute('id') || '';
                let named = null;
                if (ownId) {
                  named = [...document.querySelectorAll('label[for]')].find(l => l.getAttribute('for') === ownId) || null;
                }
                if (!named) {
                  named = (btn.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
                    .map(x => document.getElementById(x)).find(n => n && n.tagName === 'LABEL') || null;
                }
                // Its label may belong to the composite it sits in: Hibob's
                // salary currency is the second half of "Desired salary",
                // beside the amount box, with a dangling aria-labelledby.
                if (!named) {
                  for (let box = btn.parentElement, d = 0; box && d < 5; d += 1, box = box.parentElement) {
                    const typing = [...box.querySelectorAll('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]),textarea')]
                      .filter(visible);
                    const popups = [...box.querySelectorAll('[aria-haspopup]')].filter(visible);
                    if (typing.length > 1 || popups.length > 1) break;
                    const own = box.querySelector('label');
                    if (own && clean(own.textContent) && typing.length === 1) { named = own; break; }
                  }
                }
                if (!named || !clean(named.textContent)) continue;
                btn.setAttribute('data-eaa-popup-select', '1');
                popupSelectLabel.set(btn, named);
              }

              for (const node of document.querySelectorAll(
                'input, textarea, select, [role="combobox"], [aria-haspopup="listbox"], [contenteditable="true"], [role="textbox"], [data-eaa-listbox-trigger="1"], [data-eaa-select-toggle="1"], [data-eaa-popup-select="1"], [role="checkbox"]'
              )) {
                // A LONE ARIA CHECKBOX IS A QUESTION TOO. ADP's consent is
                // <sdf-checkbox role=checkbox aria-checked> under "I agree to the
                // above*" with no native input: only lists of 2+ were read, the
                // required box was never seen and the run stopped (2026-11-10).
                // Tick marks that mirror a native box, and wrappers around one,
                // are not.
                if (node.getAttribute?.('role') === 'checkbox' && !node.matches('input')
                    && (mirrorsNativeControl(node) || node.querySelector?.('input')
                      || node.closest?.('[role="listbox"],[role="menu"],[role="tree"],[role="grid"]'))) continue;
                if (node.tagName === 'SELECT' && [...selectToggleCarrier.values()].includes(node)) continue;
                if (handledControls.has(node)) continue;
                if (!inSurface(node)) continue;
                // A LIST'S OWN SEARCH BOX IS PART OF THE LIST. emply's open
                // eui-dropdown holds <input placeholder="Search..."> inside its
                // role=listbox popup; extracted as a second question with the
                // dropdown's label, it was "answered" as text, failed, and held
                // Submit on a dropdown already set to "No" (NSPA, Blue Water).
                if (node.tagName === 'INPUT' && node.closest?.('[role="listbox"]')
                    && !node.closest?.('[role="option"]')
                    && /^(text|search|)$/i.test(node.getAttribute('type') || '')) continue;
                // ...and a combobox's painted title is its display, not a box:
                // emply's <div role="combobox"><div role="textbox"
                // class="dropdown_title"> No </div> became a textarea twin.
                if (node.getAttribute?.('role') === 'textbox' && !/^(INPUT|TEXTAREA)$/.test(node.tagName)
                    && node.parentElement?.closest?.('[role="combobox"]')) continue;
                // ...and a rich-text DISPLAY is not a box. Ashby draws its
                // consent text and radio labels as tiptap editors with
                // contenteditable="false" role="textbox"; read as textareas,
                // "Yes - I consent to receiving text messages" became a
                // question that could never be typed into (Neko Health).
                if (node.getAttribute?.('role') === 'textbox' && !/^(INPUT|TEXTAREA)$/.test(node.tagName)
                    && norm(node.getAttribute('contenteditable')) === 'false') continue;
                // The filter box of a web component's own list (ADP sdf-select).
                if (node.hasAttribute?.('data-eaa-shadow-filter')) continue;
                // "I DECLINE TO SAY" UNDER AN ANSWERED LIST IS THAT LIST'S OTHER
                // ANSWER, not a question: ticking it empties the list (UltiPro
                // "Are you an Indigenous Person?", 2026-12-20).
                if (node.tagName === 'INPUT' && node.type === 'checkbox') {
                  node.removeAttribute('data-eaa-aux-display');
                  const own = clean(node.closest('label')?.innerText || '');
                  if (!node.checked && own.length < 80 && /^(i (decline|prefer not|choose not|do not wish|don.t wish)|decline to|prefer not)\b/i.test(own)) {
                    for (let up = node.parentElement, d = 0; up && d < 5; up = up.parentElement, d += 1) {
                      const lists = [...up.querySelectorAll('select')].filter(visible);
                      if (!lists.length) continue;
                      if (lists.length === 1 && lists[0].value && up.querySelectorAll('input[type="checkbox"]').length === 1)
                        node.setAttribute('data-eaa-aux-display', 'declined-alternative');
                      break;
                    }
                    if (node.hasAttribute('data-eaa-aux-display')) continue;
                  }
                }
                // THE SEARCH BOX OF A LIST THAT ALREADY HOLDS ITS CHIPS. UltiPro's
                // required "Skills" typeahead is empty by nature; the CV filled
                // 25 skills below it, a comma list was typed into the box, failed
                // twice and cost 25 s (2026-12-20).
                if (node.tagName === 'INPUT' && /(^|\s)(tt-input|typeahead-control)(\s|$)/.test(String(node.className || '')) && !node.value) {
                  let held = false;
                  for (let up = node.parentElement, d = 0; up && d < 8 && !held; up = up.parentElement, d += 1) {
                    if ([...up.querySelectorAll('input:not([type="hidden"]),textarea')].filter(x => x !== node && visible(x)).length) break;
                    held = [...up.querySelectorAll('button[aria-label]')].some(b => /^(remove|delete|entfernen|supprimer)\b/i.test(b.getAttribute('aria-label') || '') && visible(b));
                  }
                  if (held) { node.setAttribute('data-eaa-aux-display', 'typeahead-with-chips'); continue; }
                }
                // A disabled dependent control is not an unanswered question.
                // It may become active after its parent is selected; the strict
                // re-observation loop will then discover it in the right order.
                if ((node.disabled || node.getAttribute('aria-disabled') === 'true')
                    && !(node.closest?.('.multiSelectContainer,.multiselect-container') && listRowsFor(node).length)) continue;
                const type = norm(node.getAttribute('type'));
                // Hidden inputs inside an OPEN dropzone are upload controls.
                // Inputs inside an unopened method/panel are not active yet.
                if (type === 'file') {
                  // A TEMPLATE IS CLONED, NEVER POSTED. Taleo CWS v2 keeps
                  // name="resume_template"/"attachment_template" beside the
                  // real input; the CV set on the template went nowhere and
                  // "Add Resume / Required field" held Next (CNL).
                  if (/_template$/i.test(node.getAttribute('name') || '')) continue;
                  let hiddenPanel = false;
                  for (let owner = node.parentElement; owner; owner = owner.parentElement) {
                    const style = getComputedStyle(owner);
                    if (style.display === 'none' || style.visibility === 'hidden' || owner.hidden) {
                      // THE UPLOADER'S OWN SHELL IS NOT A CLOSED PANEL. GWT
                      // (Celonic) keeps every FileUpload in a display:none
                      // <form> that holds nothing else; the painted paperclip
                      // box beside it is the control. Read as a closed panel,
                      // Anschreiben / Lebenslauf / Sonstiges never became
                      // fields and a rescue put the CV in the first box. A
                      // closed panel says something or holds other controls.
                      // A hidden <label hidden> holding only the input and a
                      // caption ("Kies een bestand", deBanenSite) is the shell
                      // too: the painted "Bestand kiezen" button opens it, and
                      // the CV was never uploaded.
                      const onlyFiles = [...owner.querySelectorAll('input,select,textarea,button')]
                        .every(el => ['file', 'hidden'].includes(norm(el.getAttribute('type'))));
                      const shell = onlyFiles && (!clean(owner.textContent)
                        || (clean(owner.textContent).length <= 40 && owner.querySelectorAll('input[type="file"]').length === 1));
                      if (shell) continue;
                      hiddenPanel = true;
                      break;
                    }
                  }
                  if (hiddenPanel) continue;
                  // AN UPLOADER'S SPENT INPUTS ARE NOT QUESTIONS.
                  //
                  // Uploadifive hides the original <input type=file> and lays a
                  // fresh transparent clone over its button; every file picked
                  // leaves the used clone behind, hidden. On
                  // reteinformaticalavoro's CV dialog that was four upload
                  // "fields" for one button, and a file set on a hidden one
                  // reaches no listener, so the dialog never advances. When a
                  // rendered clone (no name, no id) or a rendered input of the
                  // same name sits beside a hidden one, the rendered one is the
                  // control.
                  if (getComputedStyle(node).display === 'none' && node.parentElement) {
                    const live = [...node.parentElement.children].find(other =>
                      other !== node
                      && other.tagName === 'INPUT'
                      && norm(other.getAttribute('type')) === 'file'
                      && getComputedStyle(other).display !== 'none'
                      && other.getBoundingClientRect().width > 0
                      && ((!other.name && !other.id) || other.name === node.name));
                    if (live) {
                      node.setAttribute('data-eaa-aux-display', 'uploader-spent-input');
                      continue;
                    }
                  }
                }
                const role = norm(node.getAttribute('role'));
                const hasListbox = norm(node.getAttribute('aria-haspopup')) === 'listbox'
                  || node.getAttribute('data-eaa-select-toggle') === '1'
                  || node.getAttribute('data-eaa-popup-select') === '1';
                if (['hidden','submit','button','radio','image','reset'].includes(type) && role !== 'combobox' && !hasListbox) continue;
                // THE SITE'S JOB SEARCH IS NOT A QUESTION.
                // SuccessFactors career sites keep "Search by Keyword" /
                // "Search by Location" (type=search, name=q) above the posting;
                // the model was asked what to type into them and wrote a job
                // title and "Istanbul, Türkiye" into the employer's search bar.
                if (type === 'search' && role !== 'combobox' && !hasListbox
                    && !node.getAttribute('aria-autocomplete')
                    && (node.closest('[role="search"]')
                      || /^(q|query|keywords?|locationsearch|location|search|s)$/i.test(node.name || '')
                      || /^\s*search\b|\bsearch by\b|^\s*suche\b|^\s*rechercher\b|^\s*buscar\b/i.test(
                        `${node.getAttribute('aria-label') || ''} ${node.placeholder || ''}`.trim()))) continue;
                // SuccessFactors' UI5 "Search Skills Input" (placeholder
                // "Search", optional) adds chips to a skill list the CV already
                // filled (95 rows); answering it vanished the box and Atlas
                // Copco / K2 stopped on it (2026-11-25).
                {
                  const host = node.getRootNode && node.getRootNode().host;
                  if (host && /^UI5-/i.test(host.tagName || '')
                      && !node.required && norm(node.getAttribute('aria-required')) !== 'true'
                      && norm(host.getAttribute && host.getAttribute('required')) !== 'true'
                      && /^\s*search\b/i.test(node.getAttribute('aria-label') || '')
                      && /^\s*search\b/i.test(node.placeholder || host.getAttribute('placeholder') || '')) continue;
                }

                // V98 ARIA-READONLY PRESENTATION SURROGATE.
                //
                // Select2/Chosen render the chosen option into a
                //   <span role="textbox" aria-readonly="true">+90</span>
                // that sits next to the REAL native <select>. It is a display
                // node: it cannot be typed into and it duplicates a control we
                // already extract. Worse, being first in the container it wins
                // labelFor() and STEALS the group's <label>, so the field the
                // engine actually fills is left labelled with the widget's
                // placeholder ("Select"). Verification then re-binds the
                // semantic label to this span, reads "Select"/"+90" instead of
                // the value we just wrote, and reports a correctly filled field
                // as unanswered -> false MANUAL_REQUIRED on the whole form.
                if (
                  node.tagName !== 'INPUT'
                  && node.tagName !== 'TEXTAREA'
                  && node.tagName !== 'SELECT'
                  && norm(node.getAttribute('aria-readonly')) === 'true'
                  && norm(node.getAttribute('contenteditable')) !== 'true'
                ) {
                  node.setAttribute('data-eaa-aux-display','aria-readonly-surrogate');
                  continue;
                }

                // V103 FRAMEWORK FIELD WRAPPER.
                //
                // Vuetify (and MUI/Vue-form relatives) put role="combobox" on
                // BOTH the wrapper and the real input inside it:
                //
                //   <div class="v-field" role="combobox" aria-haspopup="menu">
                //     <label>Code*</label>
                //     <div class="v-field__input">
                //       <input role="combobox" type="number">
                //
                // Extracting both produced a PHANTOM combobox that inherited
                // the group label "Phone number*". The engine then tried to
                // pick the subscriber number out of a dropdown:
                //   Dropdown eslesmedi/secilemedi: 5301234566; secenekler=[]
                // ...which is exactly the captured skeeled failure.
                //
                // A non-native node that CONTAINS a native control is a
                // wrapper, never the control itself. Genuine custom widgets
                // (a div with no inner input) are untouched.
                if (
                  node.tagName !== 'INPUT'
                  && node.tagName !== 'TEXTAREA'
                  && node.tagName !== 'SELECT'
                  && node.querySelector?.(
                    'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),'
                    + 'textarea,select'
                  )
                ) {
                  node.setAttribute('data-eaa-aux-display','framework-field-wrapper');
                  continue;
                }

                // V102 MEDIA PLAYER CONTROLS.
                //
                // A careers page that embeds a culture video exposes the
                // player's seek bar and volume slider as real <input> elements.
                // They were extracted as form fields and the seek bar's
                // geometric label became the running timestamp, so the engine
                // reported an unanswerable required field:
                //   [FORM-COVERAGE] AI analysis required for: 0:00 / 2:19
                // ...and the application never reached the Apply button.
                //
                // Nothing inside a media player is part of an application.
                if (isMediaControl(node)) {
                  node.setAttribute('data-eaa-aux-display','media-player-control');
                  continue;
                }
                // A RICH-TEXT TOOLBAR IS NOT A QUESTION. Sapindex (Viterbit) puts
                // a Quill editor under each question; its colour picker was read
                // as a 0-option select carrying the question's label and the job
                // stopped twice (2026-12-19). The editor (.ql-editor) is the field.
                // The open calendar's own month and year lists.
                if (node.closest?.('.react-datepicker-popper')) {
                  node.setAttribute('data-eaa-aux-display','calendar');
                  continue;
                }
                if (node.closest?.('.ql-toolbar,.tox-toolbar,.cke_top,.ProseMirror-menubar,[role="toolbar"]')) {
                  node.setAttribute('data-eaa-aux-display','editor-toolbar');
                  continue;
                }

                // A template row's list is no row either (Bloomberg, Avature: the
                // first language row counted as the second and was deleted, 4x).
                if (node.closest?.('[hidden][aria-hidden="true"], [class*="row--sample"]')) continue;

                const container = fieldContainer(node);
                // OTYS hides the <select> inside its own hidden .select_hider;
                // the visible widget is the box two levels up. Any visible
                // ancestor within three levels is the select's painted face.
                const paintedFace = node.tagName === 'SELECT' && !(container && visible(container))
                  ? [node.parentElement, node.parentElement?.parentElement, node.parentElement?.parentElement?.parentElement]
                      .find(el => el && !/^(FORM|BODY)$/i.test(String(el.nodeName || '')) && typeof el.closest === 'function' && visible(el)) : null;
                const hiddenNativeSelect = node.tagName === 'SELECT'
                  && node.options?.length > 1
                  && ((container && visible(container)) || Boolean(paintedFace));
                // A lone consent checkbox is styled the same way as a radio
                // group member (opacity:0 native input + painted label), so it
                // needs the same surrogate before it can be dropped.
                const styledChoice = type === 'checkbox' && choiceVisible(node);
                if (!visible(node) && type !== 'file' && !hiddenNativeSelect && !styledChoice) continue;
                // A SEARCH BOX INSIDE A SELECT WIDGET IS THAT WIDGET'S SELECT.
                // select2/chosen/selectize/tom-select draw a MULTI-select as
                // chips plus an <input type=search role=searchbox> -- no
                // combobox role on the input, the hidden <select multiple> two
                // levels away. Read as text, careers-page.com "Languages" got
                // one pasted "Turkish (Native), English (C1), German (A2)" and
                // "No results found" instead of three chips. The single-choice
                // select2 kept working only because its span carries
                // role=combobox.
                const selectBehindWidget = el => {
                  if (!el) return null;
                  const host = el.closest?.('.select2-container,.chosen-container,.selectize-control,.ts-wrapper,.choices');
                  if (!host) return null;
                  const inside = host.querySelector?.('select');
                  if (inside) return inside;
                  const rendered = host.querySelector?.('[id^="select2-"][id$="-container"]');
                  const byId = rendered ? document.getElementById(rendered.id.replace(/^select2-/, '').replace(/-container$/, '')) : null;
                  if (byId?.tagName === 'SELECT') return byId;
                  if (/_chosen$/.test(host.id || '')) {
                    const chosen = document.getElementById(host.id.replace(/_chosen$/, ''));
                    if (chosen?.tagName === 'SELECT') return chosen;
                  }
                  let prev = host.previousElementSibling;
                  for (let i = 0; prev && i < 3; i++, prev = prev.previousElementSibling) {
                    if (prev.tagName === 'SELECT') return prev;
                  }
                  return null;
                };
                // Only a search INPUT is re-typed as the widget; the single
                // select2's span already says role=combobox.
                const widgetSelect = node.tagName === 'INPUT' ? selectBehindWidget(node) : null;
                // A SURROGATE INHERITS THE NAME AND THE OBLIGATION OF THE
                // CONTROL IT REPLACES.
                //
                // bootstrap-select paints a visible button[role=combobox] over
                // a display:none <select class="selectpicker field required">,
                // and neither the name nor the obligation is on the button:
                // the label is an unassociated <label class="required"> in the
                // field's own box. Read from the button alone, InRecruiting's
                // "Regione residenza" came out as the geometric neighbour
                // "Province / State", "Provincia residenza" came out as its own
                // placeholder "Seleziona" -- a question no engine can answer --
                // and all three obliged selects reported required=false, so the
                // form was declared complete with them empty.
                const backingNative = (node.tagName === 'INPUT'
                  || node.tagName === 'TEXTAREA' || node.tagName === 'SELECT')
                  ? null
                  // The select beside the button first: a block holding two
                  // questions gave the second one the first one's label.
                  : [...(node.parentElement?.children || [])]
                      .find(item => item.tagName === 'SELECT' && !visible(item) && item.options?.length > 1)
                    || [...(ownBlockFor(node)?.querySelectorAll?.('select') || [])]
                      .filter(item => !visible(item) && item.options?.length > 1)[0] || null;
                // fieldContainer() stops at the first `.field`, and this
                // widget paints that class on the BUTTON itself -- so the
                // container is the button, holding neither the label nor the
                // native control. The field's own block holds both.
                // The select behind a search-box widget names it the same way:
                // once chips fill the box its placeholder is gone, and read by
                // geometry "Languages" became the upload above it ("Escolher
                // ficheiro") -- a new field after every chip.
                const labelCarrier = backingNative || widgetSelect;
                const labelScope = labelCarrier ? ownBlockFor(labelCarrier) : container;
                // A role-less listbox trigger: its <label for> names the hidden
                // value carrier, not the painted span. Read by geometry, the
                // right-hand column took its neighbour's rows as a label.
                const carrierLabel = listboxTriggerRows.has(node) ? (() => {
                  const carrier = [...(node.parentElement?.parentElement?.children || [])]
                    .find(el => el.tagName === 'INPUT' && norm(el.getAttribute('type')) === 'hidden' && el.name);
                  const owned = carrier
                    ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(carrier.name)}"]`) : null;
                  return owned ? clean(owned.textContent) : '';
                })() : '';
                // Heyflow names each input by data-label ("Wann könntest du
                // deinen neuen Job starten?"); the page draws no <label>.
                // OTYS (In4Matic) draws a floating label from data-placeholder
                // ("First name*"); without it the box was named by its machine
                // name "Q_1246891" and nothing filled it.
                const dataLabel = clean(node.getAttribute?.('data-label') || node.getAttribute?.('data-placeholder') || '');
                // select2 names its search box through the selection span's
                // aria-labelledby; that beats the backing select's geometry
                // (Frequentis "Titel vor dem Namen" read as "Anrede").
                const s2Named = widgetSelect ? (() => {
                  const sel = node.closest?.('.select2-container')?.querySelector?.('.select2-selection[aria-labelledby]');
                  if (!sel) return '';
                  return clean(sel.getAttribute('aria-labelledby')).split(' ').filter(Boolean)
                    .map(id => {
                      const named = document.getElementById(id);
                      if (!named || sel.contains(named)) return '';
                      return usableLabelText(named.innerText, ownedControlCount(named) === 0);
                    })
                    .filter(Boolean)
                    .join(' ');
                })() : '';
                const found = s2Named || (labelCarrier
                  ? (labelFor(labelCarrier, labelScope) || labelFor(node, container))
                  : (carrierLabel || labelFor(node, container)));
                const machineName = found && (found === node.getAttribute?.('name') || found === node.id
                  || /^[A-Za-z]{0,4}[_-]?\d{3,}[A-Za-z]{0,6}$/.test(found) || /^\d+$/.test(found));
                // OTYS paints a hidden <select> as div.select: its caption is
                // the widget's .select_label, or the block's own <label> (Date
                // of birth) with the part the select's name ends in.
                let faceLabel = '';
                if (node.tagName === 'SELECT' && (machineName || !found)) {
                  const face = node.closest('.select');
                  const shown = clean(face?.querySelector('.select_label')?.innerText || '');
                  const caption = clean(node.closest('.formInput,.form-group,fieldset')?.querySelector('label,legend')?.innerText || '');
                  const part = (String(node.getAttribute('name') || '').match(/(Day|Month|Year)$/i) || [])[1];
                  if (caption && part) faceLabel = `${caption} (${part})`;
                  else if (shown && !isPlaceholder(shown)) faceLabel = shown;
                  else if (caption) faceLabel = caption;
                }
                // The control's own attribute outranks a label found by looking
                // around it: In4Matic's E-mail and Postal code boxes took the
                // "Date of birth" caption above them and were typed as dates.
                const explicitOwn = Boolean(
                  (node.id && document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`))
                  || node.getAttribute?.('aria-label') || node.getAttribute?.('aria-labelledby'));
                // A SALESFORCE FIELD NAMES ITSELF IN ITS WRAPPER'S id. Adecco's
                // number box has no label and no id; its <div id=
                // "CORE_Local_Phone__c"> says what it is, while geometry handed
                // it the "Last Name" caption above and the surname was typed
                // into the phone number.
                let apiLabel = '';
                if (!explicitOwn && !dataLabel && !faceLabel) {
                  for (let up = node.parentElement, d = 0; up && d < 2 && !apiLabel; d++, up = up.parentElement) {
                    const id = String(up.id || '');
                    if (/__c$/i.test(id) && /(phone|mobile|email|zip|postal|city|country|street|first|last|name)/i.test(id)) {
                      apiLabel = id.replace(/__c$/i, '').replace(/^[A-Z]+_(?=[A-Z])/, '').replace(/_+/g, ' ').trim();
                    }
                  }
                }
                // Zoho draws the Mr./Mrs. list inside the First Name row; only its
                // wrapper says "Salutation". Called First Name, it was asked to
                // hold the given name and the form stopped (2026-12-25).
                // Its "Currently pursuing" tick took the caption "Duration *" above it.
                const namedByNobody = !clean(node.getAttribute?.('aria-label') || '') && !String(node.getAttribute?.('aria-labelledby') || '')
                  .split(/\s+/).some(id => id && clean(document.getElementById(id)?.innerText || ''));
                if ((!explicitOwn || (!node.id && namedByNobody)) && !faceLabel && !apiLabel) {
                  apiLabel = clean(node.closest?.('crux-picklist-component[cx-prop-label],crux-boolean-component[cx-prop-label]')?.getAttribute('cx-prop-label') || '');
                }
                // The box that adds a skill sits behind the chips; its neighbour
                // chip ("Virtual servers") is not its question (Zoho, 2026-12-25).
                if (!explicitOwn && !faceLabel && !apiLabel
                    && /^search and add skills$/i.test(clean(node.getAttribute?.('placeholder') || ''))) {
                  apiLabel = clean(node.getAttribute('placeholder'));
                }
                let label = faceLabel || apiLabel
                  || ((dataLabel && dataLabel.length <= 300 && (!found || machineName || !explicitOwn)) ? dataLabel : found);
                // A FILE BOX IS NOT CALLED AFTER ITS FORMATS OR ITS FILE. Infineon's
                // "Upload your resume *" read "Accepted file format: doc, docx or
                // pdf" and got no CV; Mingle's read "Candidate_CV.pdf".
                const notAFileName = t => !clean(t)
                  || /^(?:accepted|supported|allowed|permitted|valid)\s+(?:file\s*)?(?:formats?|types?|files?|extensions?)\b/i.test(clean(t))
                  || /^[^\s/]{1,80}\.(?:pdf|docx?|odt|rtf|txt)$/i.test(clean(t))
                  || /^(?:upload|replace|change|select|choose|browse|attach|add)\s+(?:an?\s+|your\s+)?(?:other\s+)?files?\b/i.test(clean(t));
                if (type === 'file' && notAFileName(label)) {
                  for (let up = node.parentElement, d = 0; up && d < 14; d += 1, up = up.parentElement) {
                    if (up.matches('form,body,main')
                        || [...up.querySelectorAll('input:not([type=hidden]),select,textarea')].some(x => x !== node)) break;
                    const named = [...up.querySelectorAll('label,legend')]
                      .map(x => usableLabelText(x.innerText, true)).find(t => !notAFileName(t));
                    if (named) { label = named; break; }
                  }
                }
                // A HIDDEN FILE INPUT THAT BORROWED "EMAIL" BELONGS TO A LATER STEP.
                // atsondemand keeps the attachments page's inputs in the page
                // while the e-mail step shows; the CV went at "Email" three
                // times and the real box stayed empty (Mission Bank, 2026-12-23).
                // ...unless its own upload card has a title: CareerPlug's CV card
                // is headed "Resume/CV *" and keeps a hidden "Name" beside the
                // input, so the CV was never sent (Rysun, 2026-12-25).
                if (type === 'file' && !visible(node)
                    && /^(?:e-?mail(?: address)?|(?:first |last |full )?name|(?:mobile |phone )?(?:phone|number|mobile))\s*\*?$/i.test(clean(label))) {
                  const DOC = /\b(?:resume|résumé|cv|curriculum|lebenslauf|cover letter|anschreiben|motivation|attachments?|documents?|portfolio|transcript|certificates?|photo)\b/i;
                  let title = '';
                  for (let up = node.parentElement, d = 0; up && d < 9 && !title; d += 1, up = up.parentElement) {
                    if (up.matches('form,body,main') || up.querySelectorAll('input[type="file"]').length > 1) break;
                    title = [...up.querySelectorAll(':scope > label, :scope > legend, :scope > h2, :scope > h3, :scope > h4')]
                      .map(x => usableLabelText(x.innerText, true)).find(t => t && t.length <= 60 && DOC.test(t)) || '';
                  }
                  if (!title) continue;
                  label = title;
                }
                // AN NG-SELECT'S CHOSEN ROW IS ITS VALUE, NOT ITS NAME. Angular's
                // <ng-select> draws the choice in span.ng-value-label beside
                // the input; once "Da / Yes" was chosen the question itself
                // was called "Da / Yes" and answered again (HKSW / Mingle).
                const ngSelect = node.closest?.('ng-select,.ng-select');
                if (ngSelect && (!clean(label) || [...ngSelect.querySelectorAll('.ng-value-label,.ng-placeholder,.ng-option-label')]
                    .some(x => clean(x.textContent || '') === clean(label)))) {
                  for (let up = ngSelect.parentElement, d = 0; up && d < 5; d += 1, up = up.parentElement) {
                    if ([...up.querySelectorAll('input:not([type=hidden]),select,textarea')].some(x => !ngSelect.contains(x))) break;
                    const named = [...up.querySelectorAll('label,legend,[class*="label" i]')]
                      .filter(x => !ngSelect.contains(x) && !x.contains(ngSelect))
                      .map(x => usableLabelText(x.innerText, true)).find(Boolean);
                    if (named) { label = named; break; }
                  }
                }
                // A LONE BOX CALLED "YES" IS NAMED BY ITS QUESTION. Cpl asks "I
                // agree to Cpl's Privacy Policy ... *" over one tick reading
                // "Yes"; named "Yes" it was nobody's question and Submit was
                // refused three times (2026-12-12).
                if (type === 'checkbox' && /^(yes|true|evet|ja|oui|s[ií]|sim|tak|ano|da|kyllä|igen)\s*\*?$/i.test(clean(label))) {
                  for (let up = node.parentElement, d = 0; up && d < 5; d += 1, up = up.parentElement) {
                    if ([...up.querySelectorAll('input:not([type=hidden]),select,textarea,[role=checkbox],[role=radio],[role=combobox]')].some(x => x !== node)) break;
                    const asked = [...up.querySelectorAll('label,legend,[class*="label" i],[class*="question" i]')]
                      .filter(x => !x.contains(node))
                      .map(x => clean(x.innerText || x.textContent || ''))
                      .find(t => t.length >= 8 && t.length <= 900 && t !== clean(label));
                    if (asked) { label = asked; break; }
                  }
                }
                const containerText = clean(container?.innerText);
                const preliminaryError = errorFor(node, container);
                const numericErrorRx = /(number|numeric|decimal|digit|greater than|more than|numero|nombre|zahl|getal|cijfer|maggiore di|superior a|meer dan|groesser als)/i;
                if (type === 'checkbox' && marketingRx.test(containerText)) {
                  // Optional marketing/talent-pool opt-ins stay out of the
                  // question flow. Required consent checkboxes must NEVER be
                  // discarded merely because their privacy text mentions
                  // future opportunities or data retention.
                  const checkboxLabel = labelFor(node, container);
                  if (!requiredFor(node, checkboxLabel, container)) continue;
                }

                const semanticHint = norm([
                  label,
                  node.getAttribute('name'),
                  node.getAttribute('id'),
                  node.getAttribute('autocomplete'),
                  node.getAttribute('placeholder'),
                  node.getAttribute('aria-label'),
                  node.getAttribute('data-testid'),
                  node.getAttribute('data-qa'),
                  node.getAttribute('data-field'),
                  node.getAttribute('data-automation-id')
                // "input-signup-with-email-first-name" names the way in, not
                // the box: all of Lonza's boxes became e-mail (2026-12-27).
                ].filter(Boolean).join(' ')).replace(/\b(?:sign[-_ ]?(?:up|in)|log[-_ ]?in|regist(?:er|ration)|continue)[-_ ]?with[-_ ]?e-?mail(?=[-_ ]\w)/g, ' ');

                // intl-tel-input/vue-tel-input style components frequently keep
                // a hidden 200-country native SELECT next to the real TEL input.
                // It is implementation detail, not a second application field.
                // The Python phone prepass owns it. Keep genuinely visible
                // country-code selects (Ricoh-style) in the normal field map.
                if (node.tagName === 'SELECT' && !visible(node) && node.options?.length >= 8) {
                  const dialTexts = [...node.options].map(opt => clean(opt.text));
                  const dialCount = dialTexts.filter(text => /\+\s*\d{1,4}\b/.test(text)).length;
                  let phoneRoot = node.closest('[class*="phone" i], [class*="tel" i], [class*="iti" i], [class*="mobile" i]');
                  if (!phoneRoot) phoneRoot = container;
                  const relatedTel = phoneRoot?.querySelector?.(
                    'input[type="tel"], input[autocomplete="tel"], input[autocomplete="tel-national"], input[name*="phone" i], input[id*="phone" i]'
                  );
                  if (relatedTel && dialCount >= 8) {
                    node.setAttribute('data-eaa-phone-aux', 'dial-select');
                    continue;
                  }
                }

                // V70 GENERAL HIDDEN-SURROGATE GUARD.  Modern ATS widgets often
                // keep a hidden native SELECT beside the visible React/search
                // combobox. Extracting both creates a phantom second required
                // field (RecruitCRM surfaced it as "Province / State") that the
                // user cannot even see. If a genuinely visible surrogate exists
                // in the SAME local field container, the hidden native control
                // is implementation detail and must not enter the ordered queue.
                if (node.tagName === 'SELECT' && !visible(node) && container) {
                  const surrogates=[...container.querySelectorAll(
                    '[role="combobox"],[aria-haspopup="listbox"],input:not([type="hidden"]),button[aria-haspopup="listbox"]'
                  )].filter(el=>el!==node && visible(el));
                  if (surrogates.length) {
                    node.setAttribute('data-eaa-aux-select','surrogate-backed');
                    continue;
                  }
                }

                const emailHintRx = /(^|\b)(e-?mail|emailadresse|e-mail-adresse|courriel|correo electronico|correo electrónico|posta elettronica|adres e-mail|e-mailadres)(\b|$)/i;
                // German writes the mobile as "Handy" and compounds the rest
                // (Telefonnummer, Mobilnummer): read as text, Celonic's Handy
                // got the bare national number beside a +90 Telefon.
                const telHintRx = /(^|\b)(phone|telephone|telefon|telefono|téléphone|mobile|mobil|gsm|cellulare|telefono cellulare|numero di cellulare|num[eé]ro de t[eé]l[eé]phone|handy|handynummer|mobilnummer|mobilfunknummer|telefonnummer|rufnummer|cep telefonu)(\b|$)/i;
                const urlHintRx = /(^|\b)(url|website|web site|linkedin|portfolio|homepage|profil url|profile url)(\b|$)/i;
                const postalHintRx = /(^|\b)(postal code|postcode|post code|zip code|zip|plz|postleitzahl|code postal|codice postale|c[oó]digo postal|codigo postal|kod pocztowy|poštovní směrovací číslo|psc|postnummer|postinumero|pasta indekss|pašto kodas|pasto kodas)(\b|$)/i;
                const dateHintRx = /(^|\b)(date of birth|birth date|birthday|dob|geburtsdatum|fecha de nacimiento|date de naissance|data di nascita|geboortedatum|mm\s*\/\s*dd\s*\/\s*yyyy|dd\s*\/\s*mm\s*\/\s*yyyy)(\b|$)/i;
                // THE WIDGET SAYS WHAT THE CONTROL IS, NOT THE QUESTION.
                // Ashby asks "When can you start a new role" -- no date word in
                // it anywhere -- through a react-datepicker whose input is a
                // plain type=text. Classified as text, the field received the
                // word "Immediately", the picker discarded it, and a required
                // field stopped the run. Its own class and its wrapper say
                // date, and typing an ISO date into it works.
                const datePickerRx = /(^|[\s_-])(date|datepicker|date-?picker|date-?box|calendar)([\s_-]|$)|react-datepicker|flatpickr|air-datepicker|\bdatepicker\b|hasdatepicker/i;  // jQuery UI marks its input hasDatepicker (Notino)
                const datePlaceholderRx = /(^|\b)(pick (a )?date|select (a )?date|choose (a )?date|tarih se[cç]|datum (aus)?w[aä]hlen|s[eé]lectionner une date|seleccionar fecha|scegli una data|dd\s*[.\/-]\s*mm\s*[.\/-]\s*yyyy|mm\s*[.\/-]\s*dd\s*[.\/-]\s*yyyy|yyyy\s*[.\/-]\s*mm\s*[.\/-]\s*dd)(\b|$)/i;
                const looksLikeDateWidget = (() => {
                  if (node.tagName !== 'INPUT') return false;
                  if (datePlaceholderRx.test(clean(node.getAttribute('placeholder')))) return true;
                  if (/^date$/i.test(node.getAttribute('data-cf') || node.getAttribute('data-type') || '')) return true;
                  const classes = [
                    node.getAttribute('class'),
                    node.parentElement?.getAttribute?.('class'),
                    node.parentElement?.parentElement?.getAttribute?.('class')
                  ].filter(Boolean).join(' ');
                  return datePickerRx.test(classes);
                })();

                const listRows = looksLikeDateWidget ? [] : listRowsFor(node);
                // A TYPE-TO-PICK BOX OVER A HIDDEN <select> IS THAT SELECT.
                // FERCHAU (Salesforce cxsForm) paints Anrede/Land as
                // <input type=text data-placeholder="Anrede auswählen"> beside
                // <select class="form--hidden">Frau/Herr/...</select>; read as
                // text it was typed "Mr" and "Turkey", which the form refused.
                const siblingSelect = (node.tagName === 'INPUT' && ['text', 'search', ''].includes(type))
                  ? [...(node.parentElement?.children || [])].find(el =>
                      el !== node && el.tagName === 'SELECT' && !visible(el) && el.options?.length > 1)
                  : null;
                // A PICK-LIST SAYS SO IN ITS OWN CLASS. GWT's
                // <input class="gwt-combo-box-input"> has no role, no ARIA and
                // no rows until its arrow is pressed; read as text, Anrede was
                // typed "Mr" where the list offers Frau/Herr/Divers.
                const comboWidget = node.tagName === 'INPUT' && ['text', 'search', ''].includes(type)
                  && /(^|[\s_-])(combo-?box|select-?box|pick-?list)(-input|-field)?([\s_-]|$)/i
                    .test(clean(node.getAttribute('class')));
                // A VALUE-HELP BOX IS A PICK-LIST. SuccessFactors' UI5 input
                // says aria-autocomplete="list" aria-haspopup="dialog" and
                // opens its rows (F / M / O) only from the arrow button in its
                // own host; read as text, "Male" and "Mr" were typed and
                // searched, Gender and Title went to a human on every run.
                const valueHelp = node.tagName === 'INPUT' && ['text', 'search', ''].includes(type)
                  && /^(list|both)$/i.test(node.getAttribute('aria-autocomplete') || '')
                  && /^(dialog|true|menu|grid|tree)$/i.test(node.getAttribute('aria-haspopup') || '')
                  && (() => {
                    const host = node.getRootNode && node.getRootNode().host;
                    const box = host || node.parentElement;
                    return !!box && !!box.querySelector(
                      '[icon*="arrow" i],[icon*="down" i],[class*="dropdown" i],[class*="arrow" i],[class*="chevron" i]');
                  })();
                let kind = 'text';
                if (type === 'password') kind = 'password';
                else if (type === 'file') kind = 'file';
                else if (node.tagName === 'TEXTAREA' || norm(node.getAttribute('contenteditable')) === 'true' || (role === 'textbox' && !widgetSelect)) kind = 'textarea';
                else if (node.tagName === 'SELECT') kind = 'select';
                else if (tagInputFor(node) || listboxWrapperFor(node)) kind = 'combobox';
                // A TEL BOX THAT SEARCHES COUNTRIES IS STILL THE PHONE. Tally's
                // <input type=tel role=combobox value="+"> lists countries only
                // when letters are typed; read as a dropdown, the number was
                // "selected" from an empty list and the field stayed "+".
                // A TEL BOX WHOSE EXAMPLE IS A DATE IS A DATE. Heyflow asks the
                // start date in <input type=tel placeholder="31.05.2022"> for
                // the numeric keypad; read as a phone, the number went in as
                // "05.03.7098" and the step looped.
                else if (node.tagName === 'INPUT' && type === 'tel'
                  && /^\s*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2}|(dd|tt|jj)[./-](mm)[./-](yy|jj|aa)+)\s*$/i.test(node.getAttribute('placeholder') || '')) kind = 'date';
                else if (node.tagName === 'INPUT' && type === 'tel') kind = 'tel';
                // A DATE PICKER THAT CALLS ITSELF A COMBOBOX IS A DATE. Amazon's
                // "Please give the date of application." is role=combobox,
                // aria-haspopup=dialog, placeholder "YYYY-MM": matched as a
                // list, the month calendar's labels were its options.
                else if (looksLikeDateWidget && node.getAttribute('aria-haspopup') === 'dialog') kind = 'text';
                else if (role === 'combobox' || hasListbox || listRows.length || siblingSelect || widgetSelect || comboWidget || valueHelp) kind = 'combobox';
                else if (type === 'checkbox' || role === 'checkbox') kind = 'checkbox';

                // Strong DOM/semantic types MUST win before every numeric
                // heuristic. This prevents email/tel/url/date/postal fields
                // from being routed into float conversion merely because a
                // pattern, min/max, or validation message contains digits.
                else if (type === 'email' || emailHintRx.test(semanticHint)) kind = 'email';
                // THE PICKER'S CLASS BEATS A WORD IN THE LABEL. The Talent
                // Hunter's "Last time on the phone:" is a flatpickr date box;
                // read as a phone, the number was typed into a calendar and
                // the job stopped (2026-11-17).
                else if (looksLikeDateWidget && type !== 'tel' && type !== 'phone') kind = 'date';
                else if (type === 'tel' || type === 'phone' || telHintRx.test(semanticHint)) kind = 'tel';
                else if (type === 'url' || urlHintRx.test(semanticHint)) kind = 'url';
                else if (dateHintRx.test(semanticHint)) kind = 'date';
                else if (type === 'date' || type === 'month') kind = 'date';
                else if (looksLikeDateWidget) kind = 'date';
                // A DATE BOUNDED BY DATES. HRworks (HEM) draws "Frühester
                // Eintrittstermin" as type=text min="1900-01-01" max="2100-01-01"
                // beside a calendar button; read as a number it refused every
                // answer and the required start date stayed empty.
                else if (['min', 'max'].some(name => /^\s*\d{4}-\d{2}-\d{2}/.test(node.getAttribute(name) || ''))) kind = 'date';

                // Postal/ZIP codes are identifiers, not quantities. Keep them
                // string-like even when the site uses inputmode=numeric or a
                // digits-only validation pattern, so leading zeroes survive.
                else if (postalHintRx.test(semanticHint)) kind = 'text';

                else if (
                  type === 'number'
                  || ['numeric','decimal'].includes(norm(node.getAttribute('inputmode')))
                  // Indeed Apply draws its number question as a text box whose own
                  // id/testid says so ("number-input-_r_9a_"): read as text, the salary
                  // got "51000 EUR gross per year" and Weiter was refused (2026-11-28).
                  || /^number-input-/.test(node.id || '')
                  || /(?:^|\s)number-question-helper-text-/.test(node.getAttribute('aria-describedby') || '')
                  // Only a NUMBER bounds a number: Scripps' schema-form puts
                  // step="any" on every text box, and First Name became numeric.
                  // A step alone is not a bound: emply (NSPA) puts step="0.1"
                  // min="undefined" on every text box, and City, First Name
                  // and Last Name all became numeric -- 'City' was refused.
                  || ['min', 'max'].some(name => /^\s*-?\d/.test(node.getAttribute(name) || ''))
                  || (() => {
                      const pattern = clean(node.getAttribute('pattern')) || '';
                      if (!pattern) return false;
                      const hasDigitToken = /\d|\[0-9\]|\\d/.test(pattern);
                      const withoutDigitTokens = pattern
                        .replace(/\\d/g, '')
                        .replace(/[0-9\[\]\-+.,{}()^$\s]/g, '');
                      return hasDigitToken && withoutDigitTokens.length === 0;
                    })()
                  // "digits(0-9) are not allowed" (UCB First Name) forbids a number.
                  || (numericErrorRx.test(preliminaryError)
                      && !/(not allowed|not permitted|no (?:digits|numbers)|without (?:digits|numbers)|nicht erlaubt|non (?:autoris|consentit)|no se permiten)/i.test(preliminaryError)
                      // TEKsystems First Name: "Numbers and/or special characters
                      // have been entered in a name field" complains ABOUT digits.
                      && !/(have been entered|special characters|name field|contains? (?:numbers|digits)|invalid characters)/i.test(preliminaryError))
                ) kind = 'number';

                let options = [];
                let value = '';
                // The toggle's own carrier first: AKESO's Bootstrap dropdown sits
                // in a div beside its hidden <select>, the button painting the
                // question -- read as its value, the required box counted as
                // answered and stayed empty (2026-12-11).
                const pairedNative = (kind === 'combobox' && selectToggleCarrier.get(node)) ? selectToggleCarrier.get(node)
                  : (kind === 'combobox' && backingNative
                    && backingNative.parentElement === node.parentElement) ? backingNative
                  : (kind === 'combobox' ? [...(node.parentElement?.children || [])].find(el =>
                      el !== node && el.tagName === 'SELECT' && !visible(el) && el.options?.length > 1) || null : null);
                // THE OPTION THE BROWSER PICKED IS NOT AN ANSWER.
                //
                // A native <select> always has a selected option. When it is
                // still the first one, nobody has chosen anything: that is the
                // state the page loads in. Supportwave's Skills Matrix asks
                // "years of experience" per skill through selects whose first
                // option is "0", so four required questions read back as
                // answered=0 before the engine had looked at them, and the
                // applicant's real 3 years never reached the form.
                //
                // Reported separately from `value`, never folded into it: the
                // write receipt compares against the live value, and blanking
                // it here would make every accepted select look rejected.
                let defaultSelection = false;
                if (kind === 'select') {
                  const optionRows = [...node.options].map(option => ({
                    text: clean(option.text),
                    value: clean(option.value),
                    disabled: Boolean(option.disabled),
                    selected: Boolean(option.selected)
                  }));
                  options = optionRows
                    .filter(option => option.value && !option.disabled && !isPlaceholder(option.text))
                    .map(option => option.text);
                  const selected = optionRows.find(option => option.selected);
                  value = selected && selected.value && !isPlaceholder(selected.text) ? selected.text : '';
                  defaultSelection = node.selectedIndex <= 0;
                } else if (kind === 'checkbox') {
                  const checked = node.matches('input') ? Boolean(node.checked) : node.getAttribute('aria-checked') === 'true';
                  value = checked ? 'Yes' : '';
                } else if (kind === 'file') {
                  value = node.files?.length ? node.files[0].name : '';
                  if (!value) {
                    // Many ATS uploaders reset the native input after upload.
                    // A visible nearby filename is strong evidence the upload
                    // actually persisted.
                    let nearby = clean(container?.innerText || '');
                    // A FILE ON OFFER IS NOT A FILE ATTACHED. Oracle lists old
                    // uploads beside the empty slot, each with "Use": the CV's
                    // name there read as the slot's value and the required
                    // resume was never uploaded (Digital Realty).
                    for (const offer of container?.querySelectorAll?.('a,button,[role=button]') || []) {
                      if (!/^(?:use|use this(?: file)?|select|choose|verwenden|auswählen|utiliser|choisir|usar|seleccionar|selecionar|usa|seleziona|gebruik(?:en)?|kullan|seç)$/i.test(clean(offer.innerText || ''))) continue;
                      const row = clean(offer.parentElement?.innerText || '');
                      if (row && row.length < 200) nearby = nearby.replace(row, ' ');
                    }
                    // ...NOR IS THE FILE IN THE COVER LETTER'S CARD: the same
                    // wrapper holds both slots, and "Candidate_CV.pdf /
                    // Remove Cover Letter" filled the resume slot on paper.
                    if (!/cover|letter|anschreiben|motivation/i.test(clean([...(node.labels || [])].map(l => l.innerText).join(' ')))) {
                      for (const bin of container?.querySelectorAll?.('button,a,[role=button]') || []) {
                        if (!/\b(?:remove|delete|entfernen|löschen|supprimer|eliminar|rimuovi|verwijder\w*)\b.*\b(?:cover|letter|motivation\w*)\b|\banschreiben\b.*\b(?:entfernen|löschen)\b/i.test(clean(bin.innerText || bin.getAttribute('aria-label') || ''))) continue;
                        const card = bin.parentElement;
                        if (card && !card.contains(node)) nearby = nearby.replace(clean(card.innerText || ''), ' ');
                      }
                    }
                    // "Drop or select (.doc / .docx / .pdf)" is an accept
                    // hint, not an uploaded file. Require a real basename.
                    const fileMatch = nearby.match(/[^\s()[\]{}\/\\,;]{0,150}[\p{L}\p{N}_-][^\s()[\]{}\/\\,;]{0,20}\.(?:pdf|docx?|rtf|txt|jpg|jpeg|png)\b/iu);
                    if (fileMatch) value = fileMatch[0];
                  }
                } else if (kind === 'combobox') {
                  // SELECT2/CHOSEN PAINT OVER A HIDDEN NATIVE <select>, WHICH IS
                  // THE ANSWER AND THE OPTION LIST. Michael Page's "In welchem
                  // Fachbereich arbeiten Sie aktuell?*" displayed its
                  // placeholder "Berufsfeld auswählen"; read as a value, the
                  // fill skipped it, coverage passed, and only the DOM hard
                  // gate stopped the finished form. Its options were [] too.
                  const mirrored = siblingSelect || selectBehindWidget(node);
                  if (mirrored) {
                    const picked = mirrored.options[mirrored.selectedIndex];
                    value = picked && clean(picked.value) && !isPlaceholder(picked.text) ? clean(picked.text) : '';
                    // An ajax select2 writes <option value="Istanbul-id-..."> with
                    // NO text: the choice is real, its name is only painted.
                    if (!value && picked && clean(picked.value) && !clean(picked.text)) {
                      const painted = node.cloneNode(true);
                      painted.querySelectorAll('[class*="clear" i],[class*="remove" i],[class*="arrow" i]')
                        .forEach(el => el.remove());
                      const shown = clean(painted.textContent);
                      value = shown && !isPlaceholder(shown) ? shown : clean(picked.value);
                    }
                    // A multi-select's answer is every chip, in the engine's
                    // own A||B form -- not the first selected option.
                    if (mirrored.multiple) {
                      value = [...mirrored.selectedOptions]
                        .filter(option => clean(option.value) && !isPlaceholder(option.text))
                        .map(option => clean(option.text)).join('||');
                    }
                    options = [...mirrored.options]
                      .filter(option => clean(option.value) && !option.disabled && !isPlaceholder(option.text))
                      .map(option => clean(option.text));
                  } else if (pairedNative) {
                    // BOOTSTRAP-SELECT'S BUTTON SHOWS ITS PLACEHOLDER AS TEXT.
                    // helixjobs (EDEKABANK) paints "Keine Angabe" on Land and
                    // Staatsangehörigkeit and "Bitte Dokument-Typ auswählen..."
                    // under an upload; read as values, all three counted as
                    // answered and were never touched. The native select holds
                    // the choice; the button says it is a placeholder in its
                    // own class or by repeating the select's title.
                    // Only the select BESIDE the button: the field's block can
                    // hold the neighbour question's select too (helixjobs'
                    // "Empfehlung ... ?" beside "aufmerksam über").
                    const backingNative = pairedNative;
                    const picked = backingNative.options[backingNative.selectedIndex];
                    const native = picked && clean(picked.value) && !isPlaceholder(picked.text) ? clean(picked.text) : '';
                    const shown = selectedValueFor(node, container) || '';
                    const placeholderShown = /placeholder/i.test(String(node.getAttribute('class') || ''))
                      || ['title', 'data-none-selected-text', 'placeholder', 'data-placeholder']
                        .some(attr => clean(backingNative.getAttribute(attr)) && clean(backingNative.getAttribute(attr)) === clean(shown));
                    // RADIX SAYS "NOTHING CHOSEN" ON THE TRIGGER. onlyfy's
                    // Salutation button carries data-placeholder while its
                    // hidden <select> sits on its first row "Mr": read as Mr,
                    // the required box was never opened and Send was refused.
                    const radixEmpty = node.hasAttribute('data-placeholder');
                    value = radixEmpty ? '' : (native || (placeholderShown || node.getAttribute('data-eaa-select-toggle') === '1' ? '' : shown));
                    options = [...backingNative.options]
                      .filter(option => clean(option.value) && !option.disabled && !isPlaceholder(option.text))
                      .map(option => clean(option.text));
                  } else if (listboxTriggerRows.has(node)) {
                    // The trigger paints its placeholder; the answer is the
                    // chosen row, or the hidden input the widget writes.
                    const carrier = [...(node.parentElement?.parentElement?.children || [])]
                      .find(el => el.tagName === 'INPUT' && norm(el.getAttribute('type')) === 'hidden');
                    const rows = listboxTriggerRows.get(node);
                    const chosen = rows.find(row => row.getAttribute('aria-selected') === 'true')
                      || (carrier && clean(carrier.value)
                        ? rows.find(row => clean(row.getAttribute('data-value')) === clean(carrier.value))
                        : null);
                    value = chosen ? rowText(chosen) : '';
                  } else {
                    value = selectedValueFor(node, container) || committedChipsFor(node);
                    // THE WIDGET SAYS ITS TEXT IS A PLACEHOLDER. onboard.org
                    // (PrimeVue) paints "None" in a span of class p-placeholder;
                    // read as the answer, "How did you hear about this position?"
                    // stayed empty and Send was refused (Alpitronic, 2026-12-22).
                    const hint = node.tagName === 'INPUT' ? null
                      : [...node.querySelectorAll('[class*="placeholder" i]')].find(el => clean(el.textContent) === value);
                    if (value && hint && visible(hint)) value = '';
                    // Empty, it paints its own name ("Preferred work locations").
                    if (value && node.hasAttribute('data-eaa-drawn-select')
                        && norm(value) === norm(node.getAttribute('aria-label'))) value = '';
                  }
                  const ui5 = !options.length ? ui5Select(node) : null;
                  if (ui5) {
                    options = ui5.getItems().map(item => clean(item.getText?.())).filter(text => text && !isPlaceholder(text));
                    const picked = clean(ui5.getSelectedItem()?.getText?.());
                    value = picked && !isPlaceholder(picked) ? picked : '';
                  }
                  if (!mirrored && !pairedNative && listRows.length) {
                    options = [...new Set(
                      listRows.map(rowText).filter(text => text && !isPlaceholder(text))
                    )];
                  }
                } else {
                  value = clean(node.value || node.innerText);
                  // OTYS writes its hint into the value: "E-mail" stood as the
                  // answer of the E-mail box and i4m's was left empty.
                  if (value && value === clean(node.getAttribute('data-placeholder'))) value = '';
                  if (!value) value = committedChipsFor(node) || singleValueBeside(node);
                  // CKEditor keeps HTML in its textarea; the answer is the text.
                  const editor = node.tagName === 'TEXTAREA' && node.id && window.CKEDITOR?.instances?.[node.id];
                  const quillBox = !editor && node.tagName === 'TEXTAREA' && node.parentElement?.querySelector?.('.ql-editor[contenteditable="true"]');
                  if (quillBox) value = clean(quillBox.innerText || quillBox.textContent || '');
                  if (editor) {
                    const box = document.createElement('div');
                    box.innerHTML = String(editor.getData() || '');
                    value = clean(box.textContent || '');
                  }
                }

                const ariaInvalid = node.getAttribute('aria-invalid') === 'true';
                let nativeValid = true;
                try { nativeValid = node.checkValidity(); } catch (_) {}
                // A picker's search box is required and empty once a row is
                // chosen (pcty input-select shows "Turkey" beside it).
                if (!nativeValid && kind === 'combobox' && node.validity?.valueMissing && value) nativeValid = true;
                // AN EMPTY pattern="" MATCHES ONLY THE EMPTY STRING. Heyflow
                // ships it on every input; the site validated "03.10.2026"
                // while checkValidity() said patternMismatch, and the engine
                // rewrote a correct start date until the step looped.
                if (!nativeValid && node.validity?.patternMismatch && node.getAttribute('pattern') === ''
                  && !node.validity.valueMissing && !node.validity.typeMismatch) nativeValid = true;
                let valid = !ariaInvalid && nativeValid;
                let error = preliminaryError;
                // Some custom ATS controls expose a shared aria-describedby
                // containing the neighbour field's literal "Required" text.
                // A non-empty control that passes its own native validity must
                // not be marked invalid solely by that generic shared message.
                const genericRequiredRx = /^(required|verplicht|erforderlich|obligatoire|obbligatorio|obrigatorio|requerido|wymagane)$/i;
                const currentValue = kind === 'combobox'
                  ? selectedValueFor(node, container)
                  : (clean(node.value || node.getAttribute('aria-valuetext') || node.getAttribute('data-value') || node.innerText)
                     || committedChipsFor(node));
                if (error && genericRequiredRx.test(error) && currentValue && nativeValid && !ariaInvalid) {
                  error = '';
                }
                // A LENGTH ERROR THE TEXT NOW SATISFIES IS OLD. SIXT's server keeps
                // "must not be greater than 1000 characters" beside the box until
                // the next Submit; 981 characters read as refused, and Submit was
                // never pressed (2026-12-22).
                const tooLong = /(?:greater|longer|more) than\s*(\d{2,5})\s*char|(?:maximum(?: of)?|at most|not exceed|up to)\s*(\d{2,5})\s*char/i.exec(String(error || ''));
                if (tooLong && /^(TEXTAREA|INPUT)$/.test(node.tagName) && clean(node.value)
                  && String(node.value).length <= Number(tooLong[1] || tooLong[2]) && nativeValid) {
                  error = '';
                  valid = true;
                }
                if (error) valid = false;
                // A flag button (intl-tel-input) has no text: its choice is the
                // title "Türkiye: +90". Read as empty, the answered prefix was
                // reported missing and chosen again on every pass.
                if (!value && kind === 'combobox' && /\+\s*\d{1,4}\b/.test(clean(node.getAttribute('title')))) {
                  value = clean(node.getAttribute('title'));
                }
                const context = contextFor(backingNative || container);
                const rect = node.getBoundingClientRect();
                // THE CONTROL SAYS IT IS THE DIAL CODE. Skeeled (Vuetify): the
                // "Code*" box is input type=tel autocomplete=tel-country-code
                // under the group "Phone number"; read as a second Phone Number,
                // the number went into it ("+90530123456", max 10) and Submit
                // was pressed three times (JAO, 2026-11-01).
                // vue-phone-number-input (SoftServe): the dial half is a text
                // input#country-selector-phone showing "+90" beside the tel box;
                // read as a second Phone Number it took the number and failed
                // verification three times (2026-12-11).
                const dialCodeBox = /\btel-country-code\b/i.test(node.getAttribute('autocomplete') || '')
                  || (/country[-_]?(?:selector|code|dial)/i.test(`${node.id || ''} ${node.name || ''}`)
                      && /^\s*\+?\d{0,4}\s*$/.test(String(node.value || '')));
                // "ANSWER" IS NOT A QUESTION. Skeeled labels every question's
                // box "Answer*" and names the question in its group heading
                // (role=group aria-labelledby). Read as "Answer", "Are you
                // authorized to work in Luxembourg?" got a model's "yes" past
                // the legal gate, and it was sent (Félix Giorgetti, 2026-11-01).
                let ownLabel = label;
                // A numbered page heading is not the box's name: Pinpoint's country
                // react-select read "1.Personal Details ..."; its id ends [country].
                const idTail = (String(node.id || node.name || '').match(/\[([a-z_]+)\]$/i) || [])[1];
                if (idTail && /^\s*\d+\.\s*\S/.test(String(label || ''))) {
                  ownLabel = idTail.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
                }
                // "No" is the radio row above the box, never its question (Paylocity
                // "Please list persons ... we may contact", 2026-12-26).
                if (/^\s*(answer|your answer|response|your response|antwort|réponse|reponse|respuesta|risposta|yes|no)\s*\*?\s*$/i.test(String(label || ''))) {
                  const group = node.closest('[role="group"][aria-labelledby]');
                  const heads = group ? String(group.getAttribute('aria-labelledby') || '').split(/\s+/)
                    .map(id => document.getElementById(id)).filter(Boolean) : [];
                  const said = clean(heads.map(h => h.innerText || h.textContent || '').join(' '));
                  if (said) ownLabel = said;
                  // Deel has no group: <p>question</p> above a box labelled "Your
                  // answer". Twelve questions shared one name, and "require
                  // sponsorship?" got a sales sentence (2026-12-26).
                  for (let up = node.parentElement, d = 0; !said && up && d < 7; d += 1, up = up.parentElement) {
                    if ([...up.querySelectorAll('input:not([type=hidden]),select,textarea')]
                      .some(x => x !== node && x.getAttribute('aria-hidden') !== 'true')) break;
                    const asked = clean([...up.children]
                      .filter(x => !x.contains(node) && (x.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING))
                      .map(x => clean(x.innerText || '')).filter(t => t && t !== clean(label)).join(' ')).replace(/\s*\*\s*$/, '');
                    if (asked.length >= 8 && asked.length <= 1500) { ownLabel = asked.slice(0, 700); break; }
                  }
                }
                // A BARE "MONTH" / "YEAR" BOX IS HALF OF A NAMED DATE. Eurobank
                // draws "From" / "To" as plain text above MONTH + YEAR pairs;
                // read bare, every row got the answer bank's "July 2023"
                // (2026-12-11). The nearest preceding short From/To/Start/End
                // line names which date it is.
                if (/^(month|year|day|monat|jahr|tag|mois|annee|année|mes|ano|año|ay|yil|yıl|maand|jaar)\s*\*?$/i.test(String(ownLabel || '').trim())) {
                  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                  let said = '';
                  walker.currentNode = node;
                  for (let hops = 0; hops < 40; hops++) {
                    const t = walker.previousNode();
                    if (!t) break;
                    if (t.parentElement?.closest?.('select,option,script,style')) continue;
                    const text = clean(t.nodeValue || '');
                    if (!text) continue;
                    if (/^(from|to|start(?: date)?|end(?: date)?|von|bis|du|au|desde|hasta|van|tot|baslangic|bitis|since|until)\s*:?\s*\*?$/i.test(text)) { said = text; break; }
                    if (text.length > 40) break;
                  }
                  if (said) ownLabel = `${said.replace(/[:*\s]+$/, '')} ${ownLabel}`;
                }
                // A REFEREE FORM'S NAME / E-MAIL / PHONE ARE THE REFEREE'S. DCU
                // (CoreHR) "Referee Information (Must Provide 3)" draws plain
                // First Name / Surname / Company / Email boxes beside a
                // "Professional Relationship" list; PROFILE-FIRST wrote their own
                // name and e-mail there and saved it (2026-12-11). Named by
                // their owner, every reader's other-owner rule applies.
                // The whole form is the referee's: relationship, permission,
                // comments too (a referee form holds no application question).
                if (ownLabel && !/\breferee\b/i.test(String(ownLabel)) && String(ownLabel).length <= 60 && refereeForm(node)) {
                  ownLabel = `Referee ${ownLabel}`;
                }
                rows.push({
                  key: keyFor(node),
                  kind: dialCodeBox ? 'combobox' : kind,
                  label: dialCodeBox ? 'Phone country code' : ownLabel,
                  options,
                  required: requiredFor(node, label, container, preliminaryError)
                    || (Boolean(labelCarrier)
                        && requiredFor(labelCarrier, label, labelScope, preliminaryError)),
                  value,
                  valid,
                  error,
                  context_text: context,
                  identity: identityFor(node, label, kind, context),
                  // Workday splits one date into two spinbuttons whose only
                  // labels are "Month" and "Year"; which DATE they belong to
                  // lives in the id ("workExperience-51--startDate-...").
                  dom_id: clean(node.id || node.getAttribute('data-automation-id')
                    || node.getAttribute('aria-describedby') || ''),
                  // The control's OWN type. `kind` is this engine's reading of
                  // the control and is deliberately given to a text box whose
                  // label writes a date format -- so it cannot answer "is this
                  // the browser's native date picker?", which is the one
                  // control that must be handed an ISO value.
                  input_type: clean(node.getAttribute?.('type') || ''),
                  // The box's own format example ("MM/YYYY"): the only place a
                  // Paylocity history date says which shape it takes.
                  // A validator's declared date format is the box's format hint
                  // (Hirebridge: data-fv-date-format="MM/DD/YYYY", no placeholder;
                  // ISO 2026-11-17 stayed "Required", 2026-11-17).
                  placeholder: clean(node.getAttribute?.('placeholder') || node.getAttribute?.('data-fv-date-format')
                    || node.getAttribute?.('data-date-format') || node.getAttribute?.('data-format') || '').slice(0, 80),
                  // A native select still sitting on its first option: the
                  // page's own loading state, not a choice anyone made.
                  default_selection: defaultSelection,
                  multiple: (kind === 'combobox' || kind === 'select')
                    && (multiSelectFor(node) || multiSelectFor(backingNative) || multiSelectFor(widgetSelect)
                      || tagInputFor(node)),
                  // What the control will actually take. A cover letter ships
                  // as .docx and join.com's dropzone declares accept=".pdf";
                  // without this the engine only learns that after the upload
                  // has already been refused.
                  accept: kind === 'file'
                    ? clean(node.getAttribute('accept')
                        || container?.querySelector('input[type="file"]')?.getAttribute('accept')
                        || '')
                    : '',
                  semantic_hint: semanticHint,
                  top: rect.top,
                  dom_order: domOrderFor(node)
                });
              }

              return rows.sort((a, b) => {
                const ao = Number.isFinite(a.dom_order) ? a.dom_order : Number.MAX_SAFE_INTEGER;
                const bo = Number.isFinite(b.dom_order) ? b.dom_order : Number.MAX_SAFE_INTEGER;
                return ao - bo;
              });
            }
