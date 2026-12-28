"""Commit checkbox, radio and combobox selections."""
from __future__ import annotations

from app import applicant

from dataclasses import replace
import re
import time

from ..dom_utils import clear_of_cover
from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..country_names import dial_search_terms
from ..models import DetectedField
from ..utils import checkbox_intent
from ..utils import find_option
from ..utils import normalize_text
from playwright.sync_api import Locator
from .common import _EMPTY_SELECT_JS
from .constants import FormEngineConstants
from ..probe import eval_deep

#: Other names a tenant's row uses for the same answer (Workday prompts).
_PROMPT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "white": ("Caucasian", "European", "White European"),
    "male": ("Man",),
    "female": ("Woman",),
    "no": ("None", "Not applicable"),
    # Moneris (Workday, Canada) lists "Yes (Canada)" / "No (Canada)" / "Prefer
    # not to answer (Canada)"; the profile's sentence searched fuzzily and
    # chipped "Prefer not to answer" (2026-11-25).
    "no, i do not have a disability": ("No", "I do not have a disability", "No Disability",
                                       "I don't have a disability"),
}


def _own_country_spellings(answer: str) -> tuple[str, ...]:
    """The other spellings of the applicant's country or nationality.

    Medline's "Citizenship Status" prompt lists "Türkiye" only; the search for
    "Turkey" came back empty and the job looped (2026-11-21).
    """
    for item in applicant.own_countries():
        said = normalize_text(answer)
        if said in {normalize_text(n) for n in (*item.spellings[:3], item.demonym)}:
            return tuple(n for n in (*item.spellings[:4], item.demonym) if n and normalize_text(n) != said)
    return ()


class ChoiceWriterMixin(FormEngineConstants):
    def _component_list_is_empty(self, field: DetectedField) -> bool:
        """Does this list, opened now, hold nothing but "-"?

        ADP's State has no rows once Country is Turkey. Read before that choice
        it still lists the US states and counts as required (2026-12-27).
        """
        if field.kind != "combobox":
            return False
        try:
            target = self.page.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count() or not target.evaluate(
                    "el => el.hasAttribute('data-eaa-shadow-select') && !!el.getRootNode().host"):
                return False
            tag = str(target.evaluate("el => el.getRootNode().host.localName"))
            rows = self._scope.locator(tag).filter(has=target).first.locator('[role="option"]:visible')
            if target.get_attribute("aria-expanded") != "true":
                target.click(timeout=2_500)
            seen: list[str] = []
            for _ in range(20):
                self.page.wait_for_timeout(200)
                now = [" ".join(t.split()) for t in rows.all_inner_texts()]
                if now and now == seen:
                    break
                seen = now
            if target.get_attribute("aria-expanded") == "true":
                target.click(timeout=2_000)
            return bool(seen) and not any(row.strip("- ") for row in seen)
        except Exception as _obs_exc:  # noqa: BLE001 - the ordinary writer decides
            obs.swallowed(_obs_exc, "_component_list_is_empty")
            return False

    def _write_filtering_component_select(self, target, field: DetectedField, answer: str) -> bool:
        """A web component's list with its own filter box (ADP sdf-select-simple).

        Its rows arrive about a second after it opens and two seconds after a
        filter is typed; read at once it was an empty list, and Country stayed
        on "United States" (2026-12-27).
        """
        try:
            if not target.evaluate("el => el.hasAttribute('data-eaa-shadow-select') && !!el.getRootNode().host"
                                   " && !!el.getRootNode().querySelector('[data-eaa-shadow-filter]')"):
                return False
            tag = str(target.evaluate("el => el.getRootNode().host.localName"))
            host = self._scope.locator(tag).filter(has=self.page.locator(f'[data-eaa-field="{field.key}"]')).first
            rows = host.locator('[role="option"]:visible')

            def shown() -> list[str]:
                return [" ".join(t.split()) for t in rows.all_inner_texts()]

            def wait_rows(old: list[str], seconds: float) -> list[str]:
                deadline, seen = time.monotonic() + seconds, []
                while time.monotonic() < deadline:
                    self.page.wait_for_timeout(200)
                    now = shown()
                    if now and now != old and now == seen:
                        return now
                    seen = now
                return seen if seen != old else []

            def pick(offered: list[str]) -> bool:
                real = [o for o in offered if o.strip("- ")]
                choice = find_option(answer, real) if real else None
                if choice is None and normalize_text(answer) == "mobile":
                    choice = next((o for o in real if re.fullmatch(r"(?i)cell(?:ular)?(?: phone)?", o)), None)
                if choice is None:
                    return False
                rows.nth(offered.index(choice)).click(timeout=3_000)
                for _ in range(12):
                    self.page.wait_for_timeout(150)
                    if normalize_text(choice) == normalize_text(str(target.inner_text() or "")):
                        return True
                return False

            if target.get_attribute("aria-expanded") != "true":
                target.click(timeout=2_500)
            first = wait_rows([], 5.0)
            if pick(first):
                return True
            box = host.locator("[data-eaa-shadow-filter]:visible").first
            if box.count() and len(first) > 8:
                box.fill(str(answer).strip()[:4], timeout=2_000)
                if pick(wait_rows(first, 6.0)):
                    return True
            if target.get_attribute("aria-expanded") == "true":
                target.click(timeout=2_000)
        except Exception as _obs_exc:  # noqa: BLE001 - the general writer still runs
            obs.swallowed(_obs_exc, "_write_filtering_component_select")
        return False

    def _drop_other_prompt_chips(self, prompt_id: str, spellings: list[str]) -> None:
        """A single answer leaves one chip: a stale wrong chip from an earlier
        attempt stays beside the right one otherwise (BCI kept "02 - Asian"
        next to "04 - Caucasian", 2026-11-20)."""
        wanted = [normalize_text(s) for s in spellings if normalize_text(s)]
        container = self.page.locator('[data-automation-id="multiSelectContainer"]').filter(
            has=self.page.locator(f'[id="{prompt_id}"]')
        )
        for _ in range(6):
            try:
                chips = container.locator('[data-automation-id="selectedItem"]')
                stale = None
                for i in range(chips.count()):
                    text = normalize_text(chips.nth(i).inner_text(timeout=500) or "")
                    if not any(re.search(rf"\b{re.escape(w)}\b", text) for w in wanted):
                        stale = chips.nth(i)
                        break
                if stale is None:
                    return
                print(f"      [WORKDAY-PROMPT] eski yanlış seçim kaldırılıyor: {(stale.inner_text(timeout=500) or '')[:60]}")
                stale.locator('[data-automation-id="DELETE_charm"]').first.click(force=True, timeout=2_000)
                self.page.wait_for_timeout(500)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_drop_other_prompt_chips")
                return

    def _fill_checkbox(self, target: Locator, answer: str, field: DetectedField | None = None) -> None:
        wanted = checkbox_intent(answer)
        # A BOX NAMED IN THE ANSWER IS TICKED. Belden's availability page is a
        # row of single boxes ("Afternoons", "Nights", "Saturdays", days); the
        # answer names the chosen ones ("Monday||...||Friday", "Afternoons")
        # and every box was skipped as "no state" (2026-11-17).
        if wanted is None and field is not None:
            own = {normalize_text(str(field.label or "").rstrip(" :*"))}
            own |= {normalize_text(str(o or "")) for o in (field.options or [])}
            own.discard("")
            parts = {normalize_text(p) for p in re.split(r"\|\||,|;", str(answer or "")) if p.strip()}
            if own and parts:
                wanted = bool(own & parts)
        if wanted is None:
            # A sentence that neither opens with yes/no nor names a state is
            # not an instruction for a tick box; writing "no" for it is how an
            # unticked required consent was reported as answered.
            raise RuntimeError(f"checkbox cevabı durum belirtmiyor: {str(answer)[:60]}")
        yes = wanted
        # A Radix/shadcn bubble input: the <button role=checkbox> beside it
        # holds the state and takes the click; the hidden input only posts.
        try:
            twin = target.evaluate(
                """(el, want) => {
                  if (!el.matches?.('input[type="checkbox"]')) return null;
                  const rx = '[role="checkbox"],[role="switch"]';
                  const prev = el.previousElementSibling;
                  const sibs = [...(el.parentElement?.querySelectorAll(rx) || [])];
                  const twin = prev?.matches?.(rx) ? prev : (sibs.length === 1 ? sibs[0] : null);
                  if (!twin) return null;
                  if ((twin.getAttribute('aria-checked') === 'true') !== want) twin.click();
                  return true;
                }""",
                yes,
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_checkbox.twin")
            twin = None
        if twin:
            self.page.wait_for_timeout(120)
            return
        try:
            checked = target.is_checked()
        except Exception:
            checked = target.get_attribute("aria-checked") == "true"
        if checked == yes:
            # AN EMPTY HIDDEN BOX IS NOT A "NO" THE FORM RECEIVED. Ashby's
            # Yes/No pair keeps its value in a display:none checkbox that is
            # unchecked before anyone answers; "No" returned here without a
            # press and the required clearance question stayed blank.
            if field is not None and not yes:
                self._press_boolean_button(field, False)
            return
        # A LABEL INSIDE A LINK OPENS A DOCUMENT, NOT THE BOX. Aygaz
        # (Peoplise): <a data-toggle="modal"><label for=chk>Bu metni
        # onaylayarak...</label></a>. Every click on the label opened the KVKK
        # dialog, "Kapat" closed it, the box stayed empty and Submit looped.
        # The input's own click() toggles it without the link.
        try:
            toggled = target.evaluate(
                """(el, want) => {
                  if (!el.matches?.('input[type="checkbox"]')) return null;
                  const label = (el.id && document.querySelector(
                    `label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`)) || el.closest('label');
                  const trigger = label?.closest?.('a[href],[data-toggle],[data-bs-toggle]');
                  if (!trigger || trigger.contains(el)) return null;
                  if (el.checked !== want) el.click();
                  return el.checked === want;
                }""",
                yes,
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_checkbox.link_label")
            toggled = None
        if toggled:
            self.page.wait_for_timeout(120)
            return
        # THE STATEMENT'S OWN "ACCEPT" TICKS THE BOX. SuccessFactors' capture
        # form (Yamaha): the hidden box sits in a label whose link opens the
        # privacy dialog; set by hand it reads checked while Submit stays
        # disabled until the dialog's Accept is pressed (2026-12-20).
        if yes:
            try:
                behind = target.evaluate(
                    """el => {
                      if (!el.matches?.('input[type="checkbox"]')) return false;
                      const label = el.closest('label') || (el.id && document.querySelector(
                        `label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`));
                      const r = el.getBoundingClientRect();
                      const link = label?.querySelector('[data-toggle="modal"],[data-bs-toggle="modal"]');
                      if (!link || (r.width > 4 && r.height > 4)) return false;
                      // The link is drawn only once a country is chosen; the
                      // box ticked before that is accepted again at the gate.
                      if (!link.getBoundingClientRect().width) { el.setAttribute('data-eaa-unread-statement', '1'); return false; }
                      return true;
                    }""")
                if behind and self.accept_privacy_dialog():
                    self.page.wait_for_timeout(200)
                    if target.is_checked():
                        print("      [CONSENT] gizlilik metni kendi 'Accept' düğmesiyle onaylandı")
                        return
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_checkbox.statement_dialog")
        # A 1px box is painted by its label (rexx: <i> icon at the label's
        # left edge). A forced click on the pixel landed on <body>; the
        # label's middle is its "Privacy policy" link. Click the painted edge.
        try:
            box = target.bounding_box()
            label_for = target.evaluate(
                "el => { const l = el.id && document.querySelector("
                "`label[for=\"${(window.__eaaEsc||CSS.escape)(el.id)}\"]`); if (!l) return null;"
                " const r = l.getBoundingClientRect(); return r.width > 8 && r.height > 4"
                " ? {h: r.height} : null; }"
            )
        except Exception:  # noqa: BLE001
            box, label_for = None, None
        if box and box["width"] <= 4 and box["height"] <= 4 and label_for:
            try:
                label = self._scope.locator(
                    f'label[for="{target.get_attribute("id")}"]'
                ).first
                label.click(position={"x": 6, "y": min(12, float(label_for["h"]) / 2)})
                self.page.wait_for_timeout(120)
                if target.is_checked() == yes:
                    return
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_checkbox.label_edge")
        # Named elsewhere and painted there: Recruitee's 1px agreement box is
        # toggled by its aria-labelledby node (Nearfield, Bally's Intralot).
        try:
            named_by = str(target.get_attribute("aria-labelledby") or "").split()
            if named_by and box and box["width"] <= 4 and box["height"] <= 4:
                node = self._scope.locator(f'[id="{named_by[0]}"]').first
                if node.count():
                    node.click(position={"x": 10, "y": 10}, timeout=4_000)
                    self.page.wait_for_timeout(150)
                    if target.is_checked() == yes:
                        return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_checkbox.labelledby")
        # A sticky footer can sit over the box (Workday's Back/Next bar over
        # "I have read and consent"): the forced click lands on the bar. Bring
        # the box to the middle of the viewport when something else is on top.
        try:
            target.evaluate(
                """el => {
                  const r = el.getBoundingClientRect();
                  const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                  const label = (el.id && document.querySelector(
                    `label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`)) || el.closest('label');
                  const mine = top && (top === el || el.contains(top) || top.contains(el)
                    || (label && label.contains(top)) || el.parentElement?.contains(top));
                  if (!mine) el.scrollIntoView({block: 'center', inline: 'nearest'});
                }"""
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_checkbox.unocclude")
        # A FORCED CLICK MAY LAND ON ANOTHER BOX. Raise (Salesforce LWC):
        # both "checkbox-overlap" inputs share one spot; the Terms click ticked
        # the SMS consent, Terms stayed empty and Apply stayed disabled
        # (2026-12-20). Every other box the click changed is put back.
        try:
            before = target.evaluate(
                """el => { document.querySelectorAll('[data-eaa-cb-self]').forEach(n => n.removeAttribute('data-eaa-cb-self'));
                  el.setAttribute('data-eaa-cb-self', '1');
                  return [...document.querySelectorAll('input[type=checkbox]')].map(c => c.checked); }"""
            )
        except Exception:  # noqa: BLE001
            before = None
        try:
            clear_of_cover(target)
            target.click(force=True)
            if isinstance(before, list):
                try:
                    self.page.wait_for_timeout(120)
                    undone = int(self.page.evaluate(
                        """before => {
                          const boxes = [...document.querySelectorAll('input[type=checkbox]')];
                          if (boxes.length !== before.length) return 0;
                          let n = 0;
                          boxes.forEach((c, i) => {
                            if (c.getAttribute('data-eaa-cb-self') === '1' || c.checked === before[i]) return;
                            c.click(); n += 1;
                          });
                          return n;
                        }""", before) or 0)
                    if undone:
                        print(f"      [CHECKBOX] tık başka kutuya düştü; {undone} kutu geri alındı")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_checkbox.neighbour_restore")
            # A wrapper painted over the box takes a forced click (Formie's
            # .fui-checkbox div on Royal A-ware's privacy box): nothing
            # toggled. The input's own click() is what the box listens to.
            try:
                self.page.wait_for_timeout(120)
                if target.evaluate("el => el.matches('input[type=\"checkbox\"]')") and target.is_checked() != yes:
                    target.evaluate("el => el.click()")
                    self.page.wait_for_timeout(120)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_checkbox.own_click")
            return
        except Exception as click_error:
            # A checkbox the page never means the applicant to click.  Ashby
            # renders "Are you willing to work from the required location?" as
            # two aria-pressed buttons with a display:none checkbox holding the
            # value; force=True cannot help, because an element with no box has
            # no point to click.  The visible surrogate is the answer.
            if field is None or not self._toggle_surrogate_checkbox(field, yes):
                raise click_error

    def _press_boolean_button(self, field: DetectedField, want: bool) -> None:
        """Press the Yes/No button beside a hidden checkbox unless it already is."""
        try:
            result = self._scope.evaluate(
                r"""
                async ({key, want}) => {
                  const norm = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase()
                    .normalize('NFKD').replace(/[̀-ͯ]/g, '');
                  const YES = ['yes','evet','ja','oui','si','sim','true','tak','ano','da'];
                  const NO  = ['no','hayir','nein','nee','non','nao','false','nie','nej'];
                  const node = document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`);
                  const wrap = node?.parentElement;
                  if (!wrap) return '';
                  const words = el => [el.getAttribute('data-option'), el.getAttribute('aria-label'),
                    el.value, el.innerText].map(norm).filter(Boolean);
                  const buttons = [...wrap.querySelectorAll('button,[role="button"],[data-option]')];
                  const match = buttons.find(el => words(el).some(w => (want ? YES : NO).includes(w)));
                  if (!match || !buttons.some(el => words(el).some(w => (want ? NO : YES).includes(w)))) return '';
                  const pressed = () => match.getAttribute('aria-pressed') === 'true'
                    || /(^|[-_])(selected|active|pressed)([-_]|$)/i.test(match.className || '');
                  if (pressed()) return 'already';
                  match.click();
                  await new Promise(done => setTimeout(() => requestAnimationFrame(done), 70));
                  return pressed() ? 'pressed' : 'refused';
                }
                """,
                {"key": field.key, "want": bool(want)},
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_press_boolean_button")
            return
        if result in {"pressed", "refused"}:
            print(
                f"      [CHECKBOX-SURROGATE] {str(field.label)[:40]}: "
                f"{'Yes' if want else 'No'} düğmesi {'basıldı' if result == 'pressed' else 'basılamadı'}"
            )

    def _toggle_surrogate_checkbox(self, field: DetectedField, want: bool) -> bool:
        """Drive a hidden checkbox through whatever the page shows instead.

        Three surrogates, in the order a person would find them: the control's
        own ``<label>``, a boolean button beside it (Ashby's
        ``aria-pressed`` / ``data-option`` pair), and finally the native
        ``checked`` setter with bubbled events, which is how a React form is
        reached when it offers nothing clickable at all.
        """
        try:
            result = self._scope.evaluate(
                r"""
                async ({key, want}) => {
                  const clean = v => String(v || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
                  const norm = v => clean(v).toLowerCase()
                    .normalize('NFKD').replace(/[̀-ͯ]/g, '');
                  const YES = ['yes','evet','ja','oui','si','sim','true','on','tak','ano','da'];
                  const NO  = ['no','hayir','nein','nee','non','nao','false','off','nie','nej'];
                  const wantWords = want ? YES : NO;
                  // React 18 batches: the DOM does not carry the new state in
                  // the same tick as the click.  Checking synchronously made an
                  // Ashby button that HAD worked look like a failure.
                  const settle = () => new Promise(done => setTimeout(
                    () => requestAnimationFrame(() => done()), 70
                  ));
                  const node = document.querySelector(
                    `[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`
                  );
                  if (!node) return {ok:false, why:'no-node'};
                  const state = () => node.matches('input')
                    ? Boolean(node.checked)
                    : node.getAttribute('aria-checked') === 'true';

                  const clickable = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0
                      && s.display !== 'none' && s.visibility !== 'hidden';
                  };
                  const tryClick = el => {
                    if (!clickable(el)) return false;
                    el.click();
                    return true;
                  };

                  // 1. The control's own label.
                  const own = (node.id
                    ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`)
                    : null) || node.closest('label');
                  if (tryClick(own)) {
                    await settle();
                    if (state() === want) return {ok:true, via:'label'};
                  }

                  // 2. A boolean button in the same wrapper.  Only an exact
                  //    boolean word counts: a stray "Save" button beside a
                  //    consent box must never be pressed on the applicant's
                  //    behalf.
                  const wrap = node.parentElement;
                  const buttons = wrap ? [...wrap.querySelectorAll(
                    'button,[role="button"],[role="switch"],[role="radio"],[data-option]'
                  )] : [];
                  const booleanWord = el => [
                    el.getAttribute('data-option'),
                    el.getAttribute('aria-label'),
                    el.value,
                    el.innerText
                  ].map(norm).filter(Boolean);
                  const match = buttons.find(
                    el => booleanWord(el).some(w => wantWords.includes(w))
                  );
                  if (tryClick(match)) {
                    await settle();
                    const pressed = match.getAttribute('aria-pressed') === 'true'
                      || match.getAttribute('aria-checked') === 'true';
                    if (state() === want || pressed) {
                      return {ok:true, via:'button', text:clean(match.innerText)};
                    }
                    // The page HAS a visible answer for this question and it
                    // did not take.  Forcing the hidden input now would report
                    // an answer the form never received.
                    return {ok:false, why:'button-refused'};
                  }
                  if (buttons.some(el => booleanWord(el).some(
                    w => YES.includes(w) || NO.includes(w)
                  ))) {
                    return {ok:false, why:'no-button-for-answer'};
                  }

                  // 3. The input's own drawn box: the nearest visible ancestor
                  //    that holds this input and nothing else a person could
                  //    press.  Victron: <div class="cursor-pointer"><input
                  //    class="hidden"><div class="w-4 h-4"></div></div>, the
                  //    toggle lives in React's onClick on that div.  Measured:
                  //    the setter below reads checked=true, and the next
                  //    keystroke in First Name re-renders it back to false,
                  //    so the answer guard rewrote consent after every field
                  //    and the form was submitted with the box empty.
                  const pressable = 'input,select,textarea,button,a[href],[role="button"],[role="checkbox"],[role="switch"],[role="radio"]';
                  let box = node.parentElement;
                  for (let depth = 0; box && depth < 3; depth += 1, box = box.parentElement) {
                    const others = [...box.querySelectorAll(pressable)].filter(el => el !== node);
                    if (others.length || box.matches('form,fieldset,body')) break;
                    if (!clickable(box)) continue;
                    box.click();
                    await settle();
                    if (state() === want) return {ok:true, via:'box'};
                    break;  // A second press on a toggle undoes the first.
                  }

                  // 4. Nothing visible to press at all.  Set the value the way
                  //    React listens for it.
                  if (node.matches('input')) {
                    const setter = Object.getOwnPropertyDescriptor(
                      HTMLInputElement.prototype, 'checked'
                    )?.set;
                    setter?.call(node, want);
                    node.dispatchEvent(new Event('input', {bubbles:true}));
                    node.dispatchEvent(new Event('change', {bubbles:true}));
                    await settle();
                    if (state() === want) return {ok:true, via:'setter'};
                  }
                  return {ok:false, why:'no-surrogate'};
                }
                """,
                {"key": field.key, "want": bool(want)},
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_toggle_surrogate_checkbox")
            return False
        if not isinstance(result, dict) or not result.get("ok"):
            obs.event(
                "checkbox.surrogate_missing",
                field=str(field.key or ""),
                label=str(field.label or "")[:120],
                why=str((result or {}).get("why", "")),
                level="WARNING",
            )
            return False
        via = str(result.get("via", ""))
        print(
            f"      [CHECKBOX-SURROGATE] {str(field.label)[:40]}: gizli kutu "
            f"{via} ile ayarlandi -> {'Yes' if want else 'No'}"
        )
        obs.event(
            "checkbox.surrogate_used",
            field=str(field.key or ""),
            label=str(field.label or "")[:120],
            via=via,
            want=bool(want),
        )
        return True

    #: Mark the wanted native radio's label (only when it has one and no
    #: Radix twin) for a trusted click; report whether it is already checked.
    _RADIO_PICK_JS = r"""
    ({key, wanted}) => {
      const clean = value => String(value || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
      const norm = value => clean(value).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');
      const NS = window.__EAA;
      NS.deepQueryAll('[data-eaa-radio-pick]').forEach(el => el.removeAttribute('data-eaa-radio-pick'));
      const esc = window.__eaaEsc || CSS.escape;
      const radios = NS.deepQueryAll(`input[type="radio"][data-eaa-radio-group="${esc(key)}"]`);
      const textOf = r => {
        const root = r.getRootNode?.() || document;
        const byFor = r.id ? root.querySelector?.(`label[for="${esc(r.id)}"]`) : null;
        return clean(byFor?.innerText || r.getAttribute('aria-label') || NS.closestDeep(r, 'label')?.innerText || r.getAttribute('data-answer') || '');
      };
      // ARIA radios (Oracle CX "cx-select-pills": <button role=radio>) take
      // the trusted click themselves; a scripted .click() left "Yes" selected
      // after "No" was written (People First Bank).
      if (!radios.length) {
        const aria = NS.deepQueryAll(`[role="radio"][data-eaa-radio-group="${esc(key)}"]`)
          .filter(el => !el.matches('input'));
        const pick = aria.find(el => norm(el.getAttribute('aria-label') || el.innerText || el.textContent) === norm(wanted));
        if (!pick) return {marked: false};
        if (pick.getAttribute('aria-checked') === 'true') return {marked: true, checked: true};
        const box = pick.getBoundingClientRect();
        if (box.width < 2 || box.height < 2) return {marked: false};
        pick.setAttribute('data-eaa-radio-pick', '1');
        return {marked: true, checked: false};
      }
      // aria-label "Not a Veteran" over the drawn "No, I am not a protected veteran."
      // (Planet DDS, 2026-12-28): the drawn text is what was read, so it counts too.
      const chosen = radios.find(r => norm(textOf(r)) === norm(wanted))
        || radios.find(r => norm(NS.closestDeep(r, 'label')?.innerText) === norm(wanted));
      if (!chosen) return {marked: false};
      if (chosen.checked) return {marked: true, checked: true};
      const root = chosen.getRootNode?.() || document;
      const label = (chosen.id ? root.querySelector?.(`label[for="${esc(chosen.id)}"]`) : null)
        || NS.closestDeep(chosen, 'label');
      if (!label) return {marked: false};
      const r = label.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return {marked: false};
      label.setAttribute('data-eaa-radio-pick', '1');
      return {marked: true, checked: false};
    }
    """

    def _fill_radio(self, field: DetectedField, answer: str) -> None:
        choice = find_option(answer, field.options)
        if choice is None:
            raise RuntimeError(
                f"Radio eşleşmedi: {answer}; seçenekler={field.options}"
            )
        # A REAL CLICK FIRST. Heyflow's picture cards ignore a synthetic
        # label.click(): the radio stayed unchecked, the value "reverted"
        # every pass and "Fortfahren" never advanced (ECD, 8 loops). The
        # script below marks the option's own label; the trusted click goes
        # there, and the scripted path only runs if that did not take.
        try:
            marked = eval_deep(self._scope, self._RADIO_PICK_JS, {"key": field.key, "wanted": choice}, default={})
            if (marked or {}).get("marked") and not (marked or {}).get("checked"):
                self._scope.locator('[data-eaa-radio-pick="1"]').first.click(timeout=2_500)
                self.page.wait_for_timeout(350)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_radio.trusted_click")
        result = eval_deep(
            self._scope,
            r"""
            ({key, wanted}) => {
              const clean = value => String(value || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
              const norm = value => clean(value).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');
              const boolValue = value => {
                const x = norm(value);
                if (['yes','evet','ja','oui','si','sim','true','1','ano','tak'].includes(x)) return 'yes';
                if (['no','hayir','nee','nein','non','nao','false','0','nie','nej'].includes(x)) return 'no';
                return '';
              };
              // The options can be custom elements in a shadow root, and
              // their visible text can be inside one too: SmartRecruiters
              // renders <spl-radio value="1"> that READS "Yes".
              const NS = window.__EAA;
              const controls = NS.deepQueryAll(
                `[data-eaa-radio-group="${(window.__eaaEsc||CSS.escape)(key)}"],[data-eaa-choice-group="${(window.__eaaEsc||CSS.escape)(key)}"]`
              );
              // Radix/shadcn: the answer is a <button role=radio> and the
              // unlabeled hidden native radio beside it only posts the value
              // (extract_fields.js optionText, "bubble input").
              const twinOf = control => {
                if (!control.matches?.('input[type="radio"], input[type="checkbox"]')) return null;
                const rx = '[role="radio"],[role="checkbox"],[role="switch"]';
                const prev = control.previousElementSibling;
                if (prev?.matches?.(rx)) return prev;
                const siblings = [...(control.parentElement?.querySelectorAll(rx) || [])];
                if (siblings.length === 1) return siblings[0];
                // Teamtailor's single choice: a hidden radio per option and a
                // role=menuitemradio row with the same data-value in the
                // dropdown (bridge351 "availability": the radio was set, the
                // picker stayed "Select an option").
                const q = control.closest?.('fieldset,.question,[role="group"]');
                const v = control.getAttribute?.('value');
                return (q && v) ? q.querySelector(`[role="menuitemradio"][data-value="${(window.__eaaEsc||CSS.escape)(v)}"]`) : null;
              };
              const optionText = control => {
                if (control.id) {
                  const root = control.getRootNode?.() || document;
                  const label = root.querySelector?.(`label[for="${(window.__eaaEsc||CSS.escape)(control.id)}"]`);
                  if (label) return clean(label.innerText);
                }
                const own = clean(control.getAttribute('aria-label'))
                  || clean(NS.closestDeep(control, 'label')?.innerText);
                if (own) return own;
                // SuccessFactors (juic) names <span role=radio> through
                // aria-labelledby a sibling <label>: options read '' and
                // "Do you have the right to work...?" could not be answered.
                const root = control.getRootNode?.() || document;
                // Workable: "<question id> <option id>"; the group's own label
                // is not part of the option.
                const groupIds = new Set((control.closest?.('[role="radiogroup"],fieldset')?.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean));
                const byIds = clean((control.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
                  .filter((id, i, all) => !(all.length > 1 && groupIds.has(id)))
                  .map(id => (root.getElementById ? root.getElementById(id) : document.getElementById(id)))
                  .filter(n => n && !n.matches('[role="alert"],[slot="alert"],[id$="-error"]')).map(n => n.innerText || n.textContent).join(' '));
                if (byIds) return byIds;
                const twin = twinOf(control);
                const spoken = twin ? optionText(twin) : '';
                if (spoken && spoken !== clean(twin.getAttribute('value'))) return spoken;
                return clean(NS.deepTextOf(control, 200)) || window.__EAA?.besideText?.(control) || clean(control.value);
              };
              const wantedNorm = norm(wanted);
              const wantedBool = boolValue(wanted);
              const chosen = controls.find(control => {
                const text = optionText(control);
                return norm(text) === wantedNorm || (wantedBool && boolValue(text) === wantedBool);
              }) || (wantedNorm ? controls.find(control => norm(NS.closestDeep(control, 'label')?.innerText) === wantedNorm) : null);
              if (!chosen) return {ok:false, options:controls.map(optionText)};
              const twin = twinOf(chosen);
              if (twin) {
                // The button owns the state; forcing the posting input would
                // report a choice the widget never made. React commits on its
                // next render, so the ordered verifier reads the result.
                if (twin.getAttribute('aria-checked') !== 'true') twin.click();
                return {ok:true, selected:optionText(chosen), options:controls.map(optionText)};
              }
              const customChoice = chosen.hasAttribute('data-eaa-choice-group');
              // A CHOSEN RADIO IS NOT CLICKED AGAIN. Ashby un-selects a radio
              // clicked a second time: the trusted click above chose "LinkedIn
              // job listing" and this script's click took it back, every pass.
              if (chosen.matches('input[type="radio"]') && chosen.checked) {
                return {ok:true, selected:optionText(chosen), options:controls.map(optionText)};
              }
              if (!chosen.matches('input') && chosen.getAttribute('role') === 'radio'
                  && chosen.getAttribute('aria-checked') === 'true') {
                return {ok:true, selected:optionText(chosen), options:controls.map(optionText)};
              }
              const chosenRoot = chosen.getRootNode?.() || document;
              const clickable = (chosen.id
                ? chosenRoot.querySelector?.(`label[for="${(window.__eaaEsc||CSS.escape)(chosen.id)}"]`)
                : null) || NS.closestDeep(chosen, 'label') || chosen;
              clickable.click();
              // THE LABEL CAN BE DEAD. Paylocity wraps the group in an outer
              // label that cancels clicks on option text; the setter below then
              // drew a tick React never heard of and Next said "Please select
              // an option" (2026-12-25). The input's own click is heard.
              if (chosen.matches('input[type="radio"]') && !chosen.checked) chosen.click();
              if (chosen.matches('input[type="radio"]') && !chosen.checked) {
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'checked')?.set;
                setter?.call(chosen, true);
                chosen.dispatchEvent(new Event('input', {bubbles:true}));
                chosen.dispatchEvent(new Event('change', {bubbles:true}));
              }
              if (chosen.getAttribute('role') === 'radio' && chosen.getAttribute('aria-checked') !== 'true') {
                chosen.setAttribute('aria-checked', 'true');
                chosen.dispatchEvent(new Event('change', {bubbles:true}));
              }
              const semanticState = ['true','checked','selected','on','active'];
              const state = value => semanticState.includes(norm(value));
              const classState = [...(chosen.classList || [])].some(token =>
                token === 'active' || /(^|[-_])(selected|checked|chosen|pressed)([-_]|$)/i.test(token)
              ) || (() => {
                // GoHire: the state token sits on an indicator inside the option.
                const rx = /(checkbox|radio)[-_]?(un)?(checked|selected)$/i;
                for (const el of chosen.querySelectorAll?.('[class]') || []) {
                  const t = [...el.classList].find(x => rx.test(x));
                  if (t) return !rx.exec(t)[2];
                }
                return false;
              })();
              const checked = chosen.matches('input')
                ? Boolean(chosen.checked)
                : state(chosen.getAttribute('aria-checked'))
                  || state(chosen.getAttribute('aria-pressed'))
                  || state(chosen.getAttribute('data-selected'))
                  || state(chosen.getAttribute('data-checked'))
                  || state(chosen.getAttribute('data-state'))
                  || classState;
              // Custom button libraries do not always expose state in the same
              // event turn. The outer ordered verifier re-extracts live DOM;
              // reaching this point proves the bounded, exact option was
              // clicked and permits that verification pass to run.
              return {ok:checked || customChoice, selected:optionText(chosen), options:controls.map(optionText)};
            }
            """,
            {"key": field.key, "wanted": choice},
            default={},
        )
        if not result.get("ok"):
            # THE GROUP WAS RE-RENDERED, NOT REFUSED. Taleo (City of Edmonton)
            # redraws the prescreening page after a choice; the stamped radio
            # group was gone (options=[]) and "Not eligible to work in Canada"
            # was never clicked, three passes in a row. Find the same question
            # again and pick the row once more.
            if not result.get("options") and not getattr(field, "_radio_relocated", False):
                relocated = None
                try:
                    relocated = self._relocate_field(field)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_radio.relocate")
                if relocated is not None and str(relocated.key) != str(field.key):
                    try:
                        setattr(relocated, "_radio_relocated", True)
                    except Exception:  # noqa: BLE001
                        pass
                    print(f"      [RADIO] grup yeniden çizilmiş; soru yeniden bulundu, tekrar seçiliyor: {str(field.label or '')[:60]}")
                    return self._fill_radio(relocated, answer)
            raise RuntimeError(
                f"Radio seçilemedi: {answer}; seçenekler={result.get('options', [])}"
            )

    def _fill_checkbox_group(self, field: DetectedField, answer: str) -> None:
        requested = [part.strip() for part in answer.split("||") if part.strip()]
        # A BARE "YES" TO A LIST OF CONSENTS TICKS EVERY CONSENT. Aygaz asks
        # for two required boxes (KVKK + "Kabul ediyorum."); the policy said
        # "Yes", nothing matched it, and the model ticked only the first.
        # Marketing opt-ins are never implied by it.
        yes_no_rows = {"yes", "no", "evet", "hayir", "ja", "nein", "oui", "non", "si", "true", "false"}
        # An OPTION that opens with Yes is one answer, not a bare Yes: Qonto's
        # "Yes - I need a visa and I would like to relocate" ticked all five
        # visa rows, "No - I already have a European nationality" among them
        # (2026-11-14).
        is_an_option = any(
            normalize_text(str(o)) == normalize_text(requested[0]) for o in (field.options or [])
        ) if requested else False
        if (
            len(requested) == 1
            and not is_an_option
            and checkbox_intent(requested[0]) is True
            and len(field.options or []) >= 2
            and not any(normalize_text(str(o)) in yes_no_rows for o in field.options)
        ):
            marketing = re.compile(
                r"newsletter|marketing|promotion|job alert|talent (?:pool|community)|"
                r"future (?:job|opportunit|vacanc)|kampanya|b[uü]lten|ticari elektronik|"
                r"werbung|nieuwsbrief|publicit",
                re.I,
            )
            requested = [opt for opt in field.options if opt and not marketing.search(str(opt))]
        matched: list[str] = []
        for part in requested:
            choice = find_option(part, field.options)
            if choice and choice not in matched:
                matched.append(choice)
        if not matched:
            raise RuntimeError(
                f"Checkbox grubu eşleşmedi: {answer}; seçenekler={field.options}"
            )
        result = self._scope.evaluate(
            r"""
            async ({key, wanted}) => {
              const clean = value => String(value || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
              const norm = value => clean(value).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');
              const wantedSet = new Set(wanted.map(norm));
              const stamped = [...document.querySelectorAll(`[data-eaa-checkbox-group="${(window.__eaaEsc||CSS.escape)(key)}"]`)];
              // Radix/shadcn bubble input: the <button role=checkbox> beside
              // the unlabeled hidden input is the option (see _fill_radio).
              const twinOf = control => {
                if (!control.matches?.('input[type="radio"], input[type="checkbox"]')) return null;
                const rx = '[role="radio"],[role="checkbox"],[role="switch"]';
                const prev = control.previousElementSibling;
                if (prev?.matches?.(rx)) return prev;
                const siblings = [...(control.parentElement?.querySelectorAll(rx) || [])];
                if (siblings.length === 1) return siblings[0];
                // A HIDDEN BOX IN A DROPDOWN IS DRAWN AS ITS MENU ROW.
                // Teamtailor's multi-choice keeps native checkboxes and paints
                // role=menuitemcheckbox rows with the same data-value; setting
                // the box left the picker empty and "You must select an
                // option" waiting behind Submit (Dustin, languages).
                const q = control.closest?.('fieldset,.question,[role="group"]');
                const v = control.getAttribute?.('value');
                return (q && v) ? q.querySelector(`[role="menuitemcheckbox"][data-value="${(window.__eaaEsc||CSS.escape)(v)}"],[role="menuitemradio"][data-value="${(window.__eaaEsc||CSS.escape)(v)}"]`) : null;
              };
              const optionText = control => {
                if (control.id) {
                  const label = document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(control.id)}"]`);
                  if (label) return clean(label.innerText);
                }
                // Named elsewhere: Recruitee's agreement box points at its rich-text
                // terms with aria-labelledby; read as its value it became 'true'.
                // The GROUP's own name is not the option's: Workable points each
                // box at "<question> <option>" (VSN, 2026-12-04).
                const groupIds = new Set((control.parentElement?.closest('[role="radiogroup"],[role="group"],fieldset')
                  ?.getAttribute('aria-labelledby') || '').split(' ').filter(Boolean));
                const byIds = (control.getAttribute('aria-labelledby') || '').split(' ').filter(id => id && !groupIds.has(id))
                  .map(id => document.getElementById(id)).filter(Boolean)
                  .map(n => clean(n.innerText || n.textContent)).join(' ');
                if (byIds) return byIds;
                const own = clean(control.getAttribute('aria-label') || control.closest('label')?.innerText);
                if (own) return own;
                const twin = twinOf(control);
                const spoken = twin ? optionText(twin) : '';
                if (spoken && spoken !== clean(twin.getAttribute('value'))) return spoken;
                return window.__EAA?.besideText?.(control) || clean(control.value || control.innerText);
              };
              // GoHire's options carry their state only as a class token on an
              // indicator inside them ("...-checkbox-checked" / "-unchecked").
              const CLASS_STATE_RX = /(checkbox|radio)[-_]?(un)?(checked|selected)$/i;
              const classState = control => {
                const nodes = [control, ...(control.querySelectorAll?.('[class]') || [])];
                for (const el of nodes) {
                  const token = [...(el.classList || [])].find(t => CLASS_STATE_RX.test(t));
                  if (token) return !CLASS_STATE_RX.exec(token)[2];
                }
                return null;
              };
              const isChecked = control => {
                const twin = twinOf(control);
                if (twin) return twin.getAttribute('aria-checked') === 'true';
                if (control.matches('input')) return Boolean(control.checked);
                const byClass = classState(control);
                if (byClass !== null && !control.hasAttribute('aria-checked')) return byClass;
                return control.getAttribute('aria-checked') === 'true';
              };
              let twinClicked = false;
              // ONE OPTION IS ONE ANSWER, NOT ONE NODE.
              //
              // Jobvite draws each checkbox twice: the real <input> and an <i>
              // that carries the tick and its own aria-checked. Both got the
              // group stamp, so a two-option Yes/No question arrived here as
              // four controls -- the loop below toggled the same answer twice
              // (the <i> click flips the <input>, which the next pass then
              // reads as already done or undoes), and the verifier counted one
              // checked "No" as two and rejected a form that was correct.
              // Collapse to one control per option text, preferring the real
              // input, which is the node that actually holds the state.
              const byOption = new Map();
              for (const control of stamped) {
                const optionKey = norm(optionText(control));
                if (!byOption.has(optionKey) || control.matches('input')) {
                  byOption.set(optionKey, control);
                }
              }
              const controls = [...byOption.values()];
              for (const control of controls) {
                const want = wantedSet.has(norm(optionText(control)));
                const checked = isChecked(control);
                if (checked !== want && twinOf(control)) {
                  twinOf(control).click();
                  twinClicked = true;
                  continue;
                }
                if (checked !== want) {
                  // The node that NAMES a 1px box is the one the site listens on:
                  // Recruitee's agreement toggles through its aria-labelledby
                  // div; the box set by hand stayed unticked for React.
                  const namedBy = document.getElementById((control.getAttribute('aria-labelledby') || '').split(' ')[0] || '');
                  let clickable = (control.id ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(control.id)}"]`) : null)
                    || control.closest('label') || namedBy || control;
                  // A label inside a link opens the linked document (Aygaz
                  // KVKK modal); the box's own click() toggles it.
                  const trigger = clickable !== control
                    && clickable.closest?.('a[href],[data-toggle],[data-bs-toggle]');
                  if (trigger && !trigger.contains(control) && control.matches('input')) clickable = control;
                  clickable.click();
                  const after = isChecked(control);
                  if (after !== want && control.matches('input')) {
                    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'checked')?.set;
                    setter?.call(control, want);
                    control.dispatchEvent(new Event('input', {bubbles:true}));
                    control.dispatchEvent(new Event('change', {bubbles:true}));
                  }
                }
              }
              // React commits a button click on its next render.
              if (twinClicked) await new Promise(done => setTimeout(() => requestAnimationFrame(done), 90));
              const selected = controls.filter(isChecked).map(optionText);
              return {ok:selected.length === wantedSet.size && selected.every(item => wantedSet.has(norm(item))), selected};
            }
            """,
            {"key": field.key, "wanted": matched},
        )
        if not result.get("ok"):
            raise RuntimeError(
                f"Checkbox grubu doğrulanamadı: beklenen={matched}, seçilen={result.get('selected', [])}"
            )

    def _close_stray_select_panel(self) -> bool:
        """Close a select panel left open (cdk/MUI backdrop over a listbox).

        Its backdrop swallows clicks and every later read takes the panel's
        rows for the next control's (Sanofi: Degree offered "Field of Study",
        Add Skill offered "Overall Beginner"). True when one was closed.
        """
        try:
            if self.page.locator(".cdk-overlay-backdrop-showing, .MuiBackdrop-invisible").count() and                     self.page.locator('[role="listbox"]:visible').count():
                self._close_open_menu()
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_stray_select_panel")
        return False

    def _close_open_menu(self) -> None:
        """Dismiss an open option list so the control shows its own state."""
        try:
            self._safe_escape()
            self.page.wait_for_timeout(220)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_open_menu")

    def _fill_combobox(self, target: Locator, field: DetectedField, answer: str) -> None:
        # A record row (employer, title, school, major) is written in its own
        # words; every list matcher below reads this.
        self._strict_record_write = self._operation_key(field) in (
            getattr(self, "_history_operation_keys", None) or set()
        )
        try:
            self._fill_combobox_inner(target, field, answer)
        finally:
            self._strict_record_write = False

    def _fill_combobox_inner(self, target: Locator, field: DetectedField, answer: str) -> None:
        # A chip input that already shows this chip is answered; picking the
        # row again adds a duplicate chip (Sanofi skills, six copies).
        if self._chip_input_holds(field, answer):
            return
        # multiselect-react-dropdown (cezanneHR, Broadway Gaming): the search
        # box is DISABLED, the wrapper opens <ul class="optionContainer"> and
        # the chosen row becomes a <span class="chip">. Playwright cannot click
        # a disabled input, so the widget is driven through its wrapper.
        try:
            react_multi = bool(target.evaluate(
                "el => !!el.closest('.multiSelectContainer,.multiselect-container') && !!el.disabled"))
        except Exception:  # noqa: BLE001
            react_multi = False
        if react_multi and "||" not in str(answer):
            box = target.locator("xpath=ancestor::*[contains(@class,'multiSelectContainer') or contains(@class,'multiselect-container')][1]")
            try:
                box.locator(".searchWrapper,.search-wrapper").first.click(timeout=3_000)
                self.page.wait_for_timeout(400)
                rows = box.locator(".optionContainer li")
                wanted = normalize_text(str(answer))
                for i in range(min(rows.count(), 200)):
                    row = rows.nth(i)
                    if normalize_text(row.inner_text(timeout=500) or "") == wanted:
                        row.click(timeout=3_000)
                        self.page.wait_for_timeout(500)
                        chip = box.locator(".chip").first
                        if chip.count() and normalize_text(chip.inner_text(timeout=500) or "") == wanted:
                            return
                        break
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_combobox.react_multi")
            raise RuntimeError(f"multiselect-react-dropdown seçmedi: {answer}")
        # A UI5 VALUE-HELP INPUT TAKES A ROW, NOT TEXT. SuccessFactors' new
        # apply page (Hiab, "How did you hear about this position?"): typed
        # "LinkedIn" stood in the box, its suggestion row stayed open and
        # Next stayed disabled (2026-11-17). The row is clicked.
        try:
            ui5_input = bool(target.evaluate(
                "el => { const h = el.getRootNode && el.getRootNode().host;"
                " return !!h && /^UI5-INPUT/.test(h.tagName); }"))
        except Exception:  # noqa: BLE001
            ui5_input = False
        if ui5_input and "||" not in str(answer):
            wanted = normalize_text(str(answer))
            target.click(timeout=3_000)
            target.fill("")
            target.press_sequentially(str(answer), delay=35)
            self.page.wait_for_timeout(900)
            rows = self.page.locator("li[role=option]")
            pick = None
            for i in range(min(rows.count(), 80)):
                row = rows.nth(i)
                try:
                    if not row.is_visible():
                        continue
                    said = normalize_text(row.inner_text(timeout=500) or "")
                except Exception:  # noqa: BLE001
                    continue
                if said == wanted:
                    pick = row
                    break
                if pick is None and wanted and wanted in said:
                    pick = row
            if pick is None:
                raise RuntimeError(f"UI5 öneri listesinde satır yok: {answer}")
            pick.click(timeout=3_000)
            self.page.wait_for_timeout(600)
            return
        # A WORKDAY PROMPT TAKES A CHIP, NOT TEXT. McKesson's Voluntary
        # Disclosures "Race/Ethnicity" (data-uxi-widget-type=selectinput):
        # "White" was typed, no row was committed, the box emptied and the
        # step stood still. The Workday search path chips the row.
        try:
            prompt = target.evaluate(
                "el => el.getAttribute('data-uxi-widget-type') === 'selectinput' && el.id ? el.id : ''"
            )
        except Exception:  # noqa: BLE001
            prompt = ""
        if prompt and "||" not in str(answer):
            from ..ats import workday_widgets

            # THE CHIP MUST BE THE ANSWER. Workday's search is fuzzy: BCI's
            # Canadian ethnicity list has no "White" row, the search chipped
            # "02 - Asian" and it was accepted as written (2026-11-20). A chip
            # that does not say the answer (or its synonym) is removed.
            spellings = [str(answer), *_PROMPT_SYNONYMS.get(normalize_text(str(answer)), ()),
                         *_own_country_spellings(str(answer))]
            for spelled in spellings:
                chip = workday_widgets.search_prompt_for(self.page, f'[id="{prompt}"]', spelled)
                if not chip:
                    continue
                said = normalize_text(chip)
                if any(normalize_text(s) and re.search(rf"\b{re.escape(normalize_text(s))}\b", said) for s in spellings):
                    self._drop_other_prompt_chips(prompt, spellings)
                    # LEFT OPEN, ITS ROWS BECOME THE NEXT QUESTION'S OPTIONS
                    # (BCI: the 2SLGBTQIA+ list read the ethnicity rows).
                    try:
                        if self.page.locator('[data-automation-id="promptOption"]').first.is_visible():
                            self.page.keyboard.press("Escape")
                            self.page.wait_for_timeout(250)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_fill_combobox.prompt_close")
                    return
                print(f"      [WORKDAY-PROMPT] '{spelled}' araması yanlış satır verdi ({chip[:60]}); kaldırılıyor")
                try:
                    self.page.locator('[data-automation-id="multiSelectContainer"]').filter(
                        has=self.page.locator(f'[id="{prompt}"]')
                    ).locator('[data-automation-id="DELETE_charm"]').last.click(force=True, timeout=2_000)
                    self.page.wait_for_timeout(500)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_combobox.prompt_unchip")
                    raise RuntimeError(f"Workday prompt chipped a wrong row: {chip[:60]}")
            # The tenant's word for Türkiye. Saxo, Magnum, U.S. Bank, Maersk: the
            # row reads "Citizen (Türkiye)", a search for "Turkey" returned nothing
            # and the job stopped on Nationality (2026-10..11).
            from ..country_names import is_home_country

            if is_home_country(str(answer)):
                for spelled in applicant.home().spellings[:4]:
                    if normalize_text(spelled) == normalize_text(str(answer)):
                        continue
                    if workday_widgets.search_prompt_for(self.page, f'[id="{prompt}"]', spelled):
                        return
                # A STATUS LIST WITHOUT TÜRKİYE IS ASKED ABOUT THE JOB'S
                # COUNTRY. Medline's "Citizenship Status" offers "Citizen /
                # Non-citizen (<country>)" and the Türkiye folder is empty; the
                # true row is "Non-citizen (Slovakia)" (2026-11-21).
                if re.search(r"(?i)citizen|nationalit", f"{field.label} {prompt}"):
                    try:
                        from app.country_pay import country_of

                        country = str(country_of(str(getattr(self.job, "location", "") or "")) or "")
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_fill_combobox.prompt_job_country")
                        country = ""
                    if country and country != applicant.home().key:
                        # Centrica's tenant splits it: "Non Citizen EU (Denmark)"
                        # / "Non Citizen Non-EU (Denmark)" (2026-11-25). The EU
                        # row would claim EU citizenship: never taken.
                        c = country.title()
                        for spelled in (f"Non Citizen Non-EU ({c})", f"Non-citizen Non-EU ({c})",
                                        f"Non-EU Citizen ({c})", f"Non-citizen ({c})", f"Non-Citizen ({c})",
                                        f"Non Citizen ({c})"):
                            chip = workday_widgets.search_prompt_for(self.page, f'[id="{prompt}"]', spelled)
                            if chip and re.search(r"(?i)\bnon[- ]?citizen\s+eu\b|\beu\s+citizen\b", chip) \
                                    and not re.search(r"(?i)\bnon[- ]?eu\b", chip):
                                self._drop_other_prompt_chips(prompt, [spelled])
                                continue
                            if chip and re.search(r"(?i)\bnon[- ]?citizen\b|\bnon[- ]?eu\b", chip) \
                                    and normalize_text(country) in normalize_text(chip):
                                print(f"      [WORKDAY-PROMPT] {field.label}: {applicant.home().name} yok; '{chip}'")
                                self._SUBSTITUTED_ROWS[(normalize_text(field.label), normalize_text(str(answer)))] = chip
                                return
                            if chip:
                                self._drop_other_prompt_chips(prompt, [spelled])
            raise RuntimeError(f"Workday prompt did not take the row: {field.label}")
        owned_result = self._select_owned_button_listbox(target, answer)
        if owned_result is not None:
            if owned_result:
                return
            raise RuntimeError(f"Owned listbox did not accept the requested option: {field.label}")
        if self._is_phone_dial_field_runtime(field):
            # ALREADY RIGHT IS ALREADY DONE.
            #
            # A CV parser can set the dial code before this engine ever reaches
            # the control: SmartRecruiters read +90 out of the applicant's own
            # phone number. The writer opened the picker anyway, could not
            # commit a selection that was already committed, and reported the
            # field as unfillable on every pass. Verify first, and write only
            # what is not already there.
            # A picker that SHOWS its value answers for itself. The page-wide
            # evidence is for pickers that keep their state elsewhere: on
            # Exness' Greenhouse form it found +90 in the phone widget beside
            # an EMPTY Country select and the writer returned in 0.2s without
            # touching it (measured with this morning's code too).
            if self._dial_control_shows_home(field) or (
                field.kind not in {"select", "combobox"}
                and self._any_verified_home_phone_country()
            ):
                self._phone_country_ready = True
                return
            # THIS CONTROL, NOT SOME CONTROL.
            #
            # The page-wide check answers "does anything here say +90", and on
            # a Greenhouse form the hidden intl-tel-input country list says it
            # for all 244 countries. Every attempt was therefore accepted while
            # the Country box stayed empty, the outer verifier disagreed, and
            # the run stopped on the last field of a complete application.
            # A picker with no display of its own still falls back to the
            # page-wide evidence.
            def committed() -> bool:
                # A picker writes what was clicked on its own schedule; asking
                # in the same tick is how a good selection was clicked again.
                return bool(self._await_dial_shows_home(field, 600))

            # TYPING COMES FIRST WHEN THE CONTROL IS A SEARCH BOX.
            #
            # Greenhouse's Country is react-select over 244 rows. Opening it
            # and hunting the list reported success against a control that
            # stayed empty; typing "+90" narrows it to one row and commits --
            # verified against the live control, and it is how the applicant
            # answers it by hand.
            # ASK THE CONTROL, NOT ITS WRAPPER.
            #
            # The locator handed to this writer can be the widget's container,
            # and a container advertises no popup: the search-box test said no
            # and the typing path was skipped on the one control that needs it.
            # The field's own marker resolves to the input itself.
            # THE LIST BEFORE THE KEYBOARD.
            #
            # This branch used to type first. Lucca's prefix picker holds all
            # 245 dial codes and answers "+90" with "We couldn't find any
            # results that match your search." -- so five spellings were typed
            # into a control whose own list had the answer visible in it, and
            # the field was reported unanswerable. Read the rows, pick the row.
            if self._select_dial_row_from_list(target, field):
                self._phone_country_ready = True
                return
            # The widget's own search box, driven by real keys: a virtualized
            # list may hold the row without ever rendering it.
            if self._open_dial_and_type(field):
                self._phone_country_ready = True
                return
            search_target = target
            try:
                own = self.field_locator(field.key)
                if own.count():
                    search_target = own
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_combobox.dial_target")
            if self._text_autocomplete_expected(search_target, field):
                for term in dial_search_terms():
                    if not self._commit_text_autocomplete(search_target, field, term):
                        continue
                    # CLOSE THE MENU BEFORE READING THE ANSWER.
                    #
                    # react-select paints its list inside the same container as
                    # the chosen value. Verifying while it is still open cannot
                    # tell the two apart, so the check said "not committed" a
                    # moment after the row was clicked -- and the next attempt
                    # cleared the box to start again. Live symptom: the country
                    # appeared and was wiped, over and over.
                    self._close_open_menu()
                    # _commit_text_autocomplete only reports success once the
                    # widget's own state agrees (_dropdown_choice_committed),
                    # so this IS the verification. Asking a second question
                    # here was worse than useless: the marker had moved with
                    # the rerender, the answer read as missing, and the next
                    # step cleared a control that was already correct.
                    self._phone_country_ready = True
                    self._record_successful_operation(field, applicant.dial_row())
                    print(f"      ✓ Phone dial country: {term} -> {applicant.dial_row()}")
                    return
            self._select_virtualized_dropdown(
                target,
                answer=applicant.dial_row(),
                known_options=field.options,
                phone_dial=True,
            )
            if self._dial_control_shows_home(field):
                self._phone_country_ready = True
                return
            # Secondary structural path for widgets whose click target is a
            # sibling/flag button rather than the extracted combobox itself.
            self._ensure_phone_country_selector()
            if committed():
                self._phone_country_ready = True
                return
            # A DIAL PICKER THAT IS A SEARCH BOX.
            #
            # Greenhouse draws Country as react-select: an <input
            # role="combobox"> whose value never leaves JavaScript and whose
            # 244 rows only narrow once something is typed. Opening it and
            # clicking through the list reported success while the control
            # stayed visibly empty, so the run tried twice more and stopped
            # with "Telefon ülke/alan kodu seçilemedi" on the last unanswered
            # field of a complete application. Typing is how a person answers
            # that control, and it is already implemented for every other
            # search box on this engine.
            # "+90" narrows this list to one row -- confirmed by hand on the
            # live Greenhouse control -- so it is tried first.
            for term in (*dial_search_terms(), applicant.dial_row()):
                if self._commit_text_autocomplete(target, field, term) and committed():
                    self._phone_country_ready = True
                    return
            # THE CONTROL, NOT OUR RECEIPT, IS THE ANSWER.
            #
            # Measured on Lucca: the row was committed by the widget itself
            # (Enter on the highlighted row) while our own commit path had
            # reported failure -- and the writer raised on a control that
            # visibly read "Türkiye +90", so the whole ladder ran again on the
            # next pass. Ask the control one last time before saying no.
            if committed():
                self._phone_country_ready = True
                print(f"      ✓ Phone dial country: kontrolün kendisi {applicant.dial_row()} gösteriyor")
                return
            self._phone_country_ready = False
            raise RuntimeError(f"Phone dial selector could not be verified as {applicant.dial_row()}")

        if field.kind == "combobox" and self._write_filtering_component_select(target, field, answer):
            return

        # EVERY OPTION FIRST, THEN THE DECISION.
        #
        # A combobox that reports options=[] has not said it is empty -- it has
        # said nobody opened it. React/MUI/Angular pickers build their rows on
        # open, and deciding before that is deciding blind: the engine typed
        # spellings at controls whose own list held the answer. Read the rows
        # first; answer from them if they answer the question; type only to
        # REACH a row; and when no row answers it, the question goes to the
        # model with the real list attached.
        if field.kind == "combobox" and not list(field.options or []):
            discovered = self._discover_live_options(field, leave_open=True)
            if discovered:
                field = replace(field, options=list(discovered))
                print(
                    f"      [COMBOBOX] {str(field.label)[:50]}: "
                    f"{len(discovered)} seçenek okundu"
                )

        if self._single_choice_field(field):
            state = self._prepare_single_choice_control(target, answer)
            if state == "already_exact":
                return
            if state == "cleared":
                self.page.wait_for_timeout(70)

        # A NATIVE <select> WITH NOTHING IN IT CANNOT BE TYPED INTO.
        #
        # SuccessFactors builds "Province / State" from the country, so before
        # that resolves the element is a real <select> holding only its
        # placeholder. The pipeline below falls through to its typeahead and
        # editable-value strategies, and on the live form the box ended up
        # reading "undefinedIstanbul" -- a value no option ever offered,
        # sitting in a required field of a real employer's application.
        #
        # This is NOT the "a combobox reports no options until it is opened"
        # case that `_discover_live_options` exists for: those are inputs and
        # buttons, and a Workday prompt is answered by typing. A native select
        # is the one control where typing can never produce a choice, so an
        # empty one is a dependency that has not resolved yet. Say that,
        # instead of writing something into it.
        try:
            empty_select = bool(target.evaluate(_EMPTY_SELECT_JS))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_dependent_select_probe")
            empty_select = False
        if empty_select:
            obs.event(
                "field.select_has_no_options", level="WARNING",
                label=str(field.label or "")[:120], answer=str(answer)[:60],
            )
            raise RuntimeError(
                f"Bu liste henüz boş, başka bir alana bağlı: {field.label}"
            )

        choice = find_option(answer, field.options) if field.options else None
        if choice is None and normalize_text(answer) == "mobile":
            # ADP's phone types are Cell / Home / Work.
            choice = next((str(o) for o in field.options or []
                           if re.fullmatch(r"(?i)\s*cell(?:ular)?(?: phone)?\s*", str(o))), None)
        if choice and self._strict_record_write:
            # A record row is written in its own words: find_option read
            # "System & Network Assistant Specialist" as Revolut's "Assistant".
            want, have = set(normalize_text(answer).split()), set(normalize_text(choice).split())
            if not have or len(want & have) / max(len(want), len(have)) < 0.75:
                choice = None
        if self._select_virtualized_dropdown(
            target,
            answer=choice or answer,
            known_options=field.options,
            phone_dial=False,
        ):
            # SUCCESS FROM THE LIST IS NOT SUCCESS FROM THE CONTROL.
            #
            # The list walker reports that it clicked the right row. On
            # react-select that click can leave the widget on its placeholder,
            # and the caller then believed a control it had not changed --
            # Greenhouse's Country box was reported answered on every pass and
            # was visibly empty every time. Confirm with the widget's own state
            # before believing it; typing is the next thing to try if not.
            if self._dropdown_choice_committed(target, choice or answer):
                return
            # Not committed: typing is worth one try before believing it.
            # If that fails too the old verdict stands, so nothing that used
            # to work can start failing here.
            if self._commit_text_autocomplete(target, field, choice or answer):
                return
            return
        # A COMBOBOX THAT IS REALLY A SEARCH BOX.
        #
        # SmartRecruiters renders City, Title, Company and Office location as
        # role=combobox INPUTS that have no options at all until something is
        # typed into them. `_select_virtualized_dropdown` therefore has nothing
        # to open and nothing to match, and the run gave up on a REQUIRED field
        # with "Dropdown eşleşmedi/seçilemedi: Istanbul; seçenekler=[]" -- twice
        # on one form, and again on Greenhouse's "Location (City)".
        #
        # Typing is the only way to make that list exist. This is the same
        # commit path Lever's location box needs, and it refuses by itself if
        # the control turns out not to advertise a popup.
        # A LIST THAT WAS READ IS NOT A LIST THAT COMMITS.
        #
        # This was gated on the control having NO options, so a widget whose
        # rows the engine could read but not click never got typed into.
        # Greenhouse's Country is exactly that: 244 rows were discovered, the
        # click path reported success, react-select kept its placeholder, and
        # the run stopped on the last field of a complete application. Typing
        # is what the applicant does with it -- "+90" narrows the list to one
        # row -- and `_text_autocomplete_expected` still refuses a plain input.
        if self._commit_text_autocomplete(target, field, answer):
            return

        intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
        # The label alone says it too: inside an education card the context made
        # Lincoln's "* School" another intent and "Other" was never tried.
        if intent in {"EDUCATION_SCHOOL", "EDUCATION_DISCIPLINE"} or re.fullmatch(
                r"(?i)\W*(?:name of )?(?:school|university|college|institution)(?: (?:name|attended))?\W*(?:required)?\W*",
                str(field.label or "")):
            # THE LIST SAYS WHAT TO PICK WHEN THE SCHOOL IS NOT IN IT. Revolut
            # lists ~200 universities, not Anadolu, and asks for "Other – not
            # listed" in the question itself.
            named = re.search(
                r"(?i)if not (?:listed|found|in the list)[,.]?\s*(?:please\s+)?(?:select|choose|pick)\s*[“\"'‘]([^”\"'’]{2,60})",
                f"{field.label} {field.context_text}",
            )
            for term in ([named.group(1).strip()] if named else []) + ["Other"]:
                # A paged list (SuccessFactors draws 100 rows) reaches "Other"
                # only when it is typed.
                if self._select_virtualized_dropdown(
                    target, answer=term, known_options=field.options, phone_dial=False
                ) or self._commit_text_autocomplete(target, field, term):
                    # The receipt holds the row's own words: TEGNA's list says
                    # "No School/Other", the check compared it with "Other" and
                    # 40 s of models were asked for a school already answered.
                    try:
                        shown = str(target.evaluate(
                            "n => { const c = n.closest('[class*=\"value-container\"],[class*=\"control\"]');"
                            " return String((c && c.innerText) || n.value || ''); }") or "").strip()
                    except Exception:  # noqa: BLE001
                        shown = ""
                    if len(shown) <= 40 and re.search(r"(?i)\bother\b", shown):
                        term = shown
                    # Another school in the box is a false record, not "Other".
                    held = str((self._live_control_state(field) or {}).get("value") or "").strip()
                    if held and not self._looks_like_placeholder(normalize_text(held)) and not re.search(
                        rf"(?<!\w){re.escape(normalize_text(term))}(?!\w)", normalize_text(held)
                    ):
                        print(f"      ! [FORM-AGENT] {field.label[:60]}: {term} seçilmedi, kutuda başka satır var: {held[:40]}")
                        continue
                    print(f"      [FORM-AGENT] {field.label[:60]}: listede yok -> {term}")
                    # The verifier expects the school; the row written is "Other".
                    self._SUBSTITUTED_ROWS[(normalize_text(field.label), normalize_text(str(answer)))] = term
                    return
        if intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY"}:
            # The country may be on the control already; "Other" would replace it.
            if self._dropdown_choice_committed(target, answer):
                return
            # A NATIONALITY LIST NAMES PEOPLE, NOT COUNTRIES. Ørsted's
            # SuccessFactors lists "Afghan, Albanian, ... Turkish"; "Turkey"
            # found no row and the page agent looped on it (2026-11-28).
            from ..utils import canonical_country_option

            if intent != "RESIDENCE_COUNTRY" and canonical_country_option(str(answer)) == applicant.citizenship().key:
                for demonym in applicant.citizenship().demonyms[:6]:
                    if self._select_virtualized_dropdown(
                        target, answer=demonym, known_options=field.options, phone_dial=False
                    ):
                        print(f"      [FORM-AGENT] {field.label[:60]}: uyruk listesi -> {demonym}")
                        self._SUBSTITUTED_ROWS[(normalize_text(field.label), normalize_text(str(answer)))] = demonym
                        return
            # "OTHER" ONLY WHEN THE COUNTRY IS REALLY ABSENT. Ørsted's Country
            # held Turkey on the first pass; a later write failed under a
            # "Loading..." overlay and Other replaced it, ending the job.
            own_country = canonical_country_option(str(answer))
            if own_country and any(
                canonical_country_option(str(o)) == own_country for o in (field.options or [])
            ):
                return
            if self._select_virtualized_dropdown(
                target, answer="Other", known_options=field.options, phone_dial=False
            ):
                print(f"      [FORM-AGENT] country not listed -> selected Other for {field.label[:90]}")
                return
        # AN ADDRESS SEARCH BOX TAKES TYPED TEXT. Paylocity's "Address Line 1"
        # suggests US streets only; none named "Istanbul", and the required
        # row stopped the application. Its own words say it is a search the
        # applicant may ignore: a free-typing input, not a closed list.
        if re.search(r"(?i)\b(address|street|strasse|straße|adres|adresse|direccion|indirizzo)\b", str(field.label or "")):
            try:
                free_text = bool(target.evaluate(
                    "el => el.tagName === 'INPUT' && !el.readOnly && !el.disabled"
                ))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_combobox.address_free_text")
                free_text = False
            if free_text:
                try:
                    target.fill(str(answer), timeout=1500)
                    if self._popup_expanded_state(target) == "true":
                        self._safe_escape()
                    print(f"      [AUTOCOMPLETE] {field.label[:60]}: öneri yok; adres yazıldığı gibi bırakıldı")
                    return
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_combobox.address_fill")
        raise RuntimeError(
            f"Dropdown eşleşmedi/seçilemedi: {answer}; "
            f"seçenekler={list(field.options or [])[:12]}"
            + (
                f" ... (+{len(field.options)-12})"
                if len(field.options or []) > 12 else ""
            )
        )

    def _prepare_single_choice_control(self, target: Locator, answer: str) -> str:
        """Deduplicate tag/chip comboboxes before choosing one exact option.

        Some recruitment forms implement a logically single Source/Location
        question with a reusable multi-value component. Re-selecting appends a
        second chip; wrapper text then made old verifiers believe every answer
        succeeded. Remove only explicit chip delete controls inside the nearest
        widget root. Never click arbitrary surrounding buttons.
        """
        try:
            result = target.evaluate(
                r"""
                (node, wanted) => {
                  const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const w=norm(wanted);
                  const text=el=>{
                    const clone=el.cloneNode(true);
                    clone.querySelectorAll('button,svg,[aria-label*="remove" i],[aria-label*="delete" i]').forEach(x=>x.remove());
                    return clean(clone.innerText||clone.textContent||el.getAttribute?.('aria-label')||'');
                  };
                  let owner=node;
                  let chips=[];
                  for(let depth=0;owner&&depth<5;depth++,owner=owner.parentElement){
                    chips=[...owner.querySelectorAll(
                      '[class*="multi-value" i],[class*="multiValue" i],'
                      +'[data-testid*="multi-value" i],[class*="chip" i],'
                      +'[class*="tag" i]'
                    )].filter(el=>el.querySelector(
                      'button,[role="button"],[aria-label*="remove" i],[aria-label*="delete" i]'
                    ));
                    if(chips.length) break;
                  }
                  const values=chips.map(text).filter(Boolean);
                  if(values.length===1){
                    const v=norm(values[0]);
                    if(v===w || (w.length>=4 && (v.includes(w)||w.includes(v)))){
                      return {state:'already_exact',values};
                    }
                  }
                  node.removeAttribute('data-eaa-selection-receipt');
                  node.removeAttribute('data-eaa-option-click-receipt');
                  let removed=0;
                  for(const chip of chips){
                    const remove=chip.querySelector(
                      '[aria-label*="remove" i],[aria-label*="delete" i],button,[role="button"]'
                    );
                    if(remove){ remove.click(); removed++; }
                  }
                  if(removed && node.matches?.('input,textarea')){
                    const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value')?.set;
                    try{ setter?.call(node,''); }catch(_){ node.value=''; }
                    node.dispatchEvent(new Event('input',{bubbles:true}));
                    node.dispatchEvent(new Event('change',{bubbles:true}));
                  }
                  return {state:removed?'cleared':'empty',values,removed};
                }
                """,
                str(answer),
            ) or {}
            return str(result.get("state") or "empty")
        except Exception:
            return "unknown"
