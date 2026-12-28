"""Document slots, accepted formats and upload receipts.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations
from ..probe.vendor_frames import app_frames

from .... import obs
from ..probe import eval_deep
from ..action_words import forward_alternation
from ..models import DetectedField
from ..pdf_writer import pdf_rendition
from ..utils import normalize_text
from pathlib import Path
from playwright.sync_api import Locator
from urllib.parse import urlsplit
import re
import time
from .common import (
    Scope,
)
from .constants import FormEngineConstants


#: Words an upload control uses when it says nothing about the document it
#: wants: verbs ("upload", "hinzufügen", "ekle"), the word for "file" itself
#: and the filler around them. A label made of these alone is a button, not a
#: document name, and its section is what says which slot it is.
_GENERIC_UPLOAD_WORDS = frozenset("""
    upload uploads uploaded uploading add adding attach attaching attachment
    attachments choose select pick browse drop drag here click new another
    more your my our the a an of file files document documents doc docs
    datei dateien dokument dokumente anhang anhange hochladen hochzuladen
    hinzufugen auswahlen durchsuchen ziehen ablegen
    dosya belge belgeler yukle yukleyin yukleme ekle ekleyin sec secin gozat
    fichier fichiers ajouter parcourir telecharger choisir votre
    archivo archivos documento documentos subir anadir seleccionar examinar
    bestand bestanden toevoegen bladeren uploaden kiezen
    carica caricare scegli sfoglia allega allegato
    plik pliki dodaj wybierz przegladaj zalacznik
""".split())

#: What a dropzone says about ITSELF instead of about the document: the
#: formats it takes, the size cap, and the words holding them together.
#: Rippling labels both of its dropzones "Drop or select (.doc / .docx /
#: .pdf)", and three of those words ("or", "docx", "pdf") were enough to make
#: the label look meaningful, so the heading above it -- "Résumé*" -- was
#: never read and the CV was never attached.
_UPLOAD_LABEL_NOISE = frozenset("""
    or and to up max maximum size mb kb bis pdf doc docx rtf odt txt pages key
    png jpg jpeg gif webp heic zip csv xls xlsx ppt pptx format formats only
    accepted supported allowed each per here from computer device dropzone
    veya ile ya bzw und oder ou y o e
""".split())


def _is_generic_upload_label(label: str) -> bool:
    """Does the label name an action and a file type, but no document?"""
    words = [word for word in str(label or "").split() if not word.isdigit()]
    if not words:
        return True
    return all(
        word in _GENERIC_UPLOAD_WORDS or word in _UPLOAD_LABEL_NOISE
        for word in words
    )


#: The text of the smallest box around a file input that holds no other
#: file input: the input's own card ("Upload Cover Letter", "Apply with resume").
_FILE_CARD_TEXT_JS = r"""
el => {
  let text = '';
  for (let a = el.parentElement, d = 0; a && d < 6; d += 1, a = a.parentElement) {
    if (a.querySelectorAll('input[type="file"]').length > 1) break;
    text = String(a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim();
    if (text.length > 400) break;
  }
  return text.slice(0, 400);
}
"""


_SLOT_FILES_JS = r"""
() => {
  const DOC = /[^\s\/]{1,200}\.(pdf|docx?|odt|rtf|txt|png|jpe?g)\b/ig;
  const DEL = /(delete|remove|entfernen|l(o|ö)schen|verwijder|supprimer|eliminar|rimuovi|sil\b|kald(ı|i)r)/i;
  const out = [];
  [...document.querySelectorAll('input[type="file"]')].forEach((input, i) => {
    let name = '';
    const by = input.getAttribute('aria-labelledby');
    if (by) name = by.split(/\s+/).map(id => (document.getElementById(id) || {}).textContent || '').join(' ');
    if (!name && input.id) {
      const l = document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(input.id)}"]`);
      if (l) name = l.textContent || '';
    }
    let box = input;
    for (let d = 0; d < 8 && box.parentElement; d += 1) {
      const up = box.parentElement;
      if (up.querySelectorAll('input[type="file"]').length > 1) break;
      box = up;
    }
    const shown = new Set();
    for (const el of box.querySelectorAll('span,a,div,li,p')) {
      if (el.children.length) continue;
      for (const m of (el.textContent || '').matchAll(DOC)) shown.add(m[0]);
    }
    const del = [...box.querySelectorAll('a,button,[role="button"]')].find(el => {
      const said = [el.getAttribute('title'), el.getAttribute('aria-label'), el.textContent, el.className, el.id]
        .filter(Boolean).join(' ');
      return DEL.test(said);
    });
    input.setAttribute('data-eaa-slot-input', String(i));
    if (del) del.setAttribute('data-eaa-slot-delete', String(i));
    out.push({index: i, name: name.replace(/\s+/g, ' ').trim(), files: [...shown], del: !!del});
  });
  return out;
}
"""


#: (job id, page URL) where the CV was rescued. Per process, not per engine:
#: every recovery round builds a new engine, and Microsoft's parser wiped
#: the filled form on each re-upload.
_RESUME_RESCUED: set[tuple[str, str]] = set()

class FileUploadMixin(FormEngineConstants):
    """Document slots, accepted formats and upload receipts."""

    _IMPORT_PROVIDER_RX = re.compile(
        r"(?i)\b(indeed|dropbox|google ?drive|one ?drive|box\.com|icloud|linked ?in|seek|xing|stepstone)\b"
    )

    def _import_provider_control(self, control) -> bool:
        """An "import from Indeed/Dropbox/Drive/LinkedIn" item is not a file button.

        Genmab (Phenom): the upload card's Indeed item was clicked inside
        expect_file_chooser; the tab went to Indeed's OAuth screen, the form
        engine pressed its "Allow" and the filled application was lost.
        """
        try:
            said = control.evaluate(
                "el => [el.innerText, el.getAttribute('aria-label'), el.getAttribute('title'), "
                "el.getAttribute('data-provider'), el.className, el.querySelector('img')?.alt].join(' ')",
                timeout=800,
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_import_provider_control")
            return False
        return bool(self._IMPORT_PROVIDER_RX.search(str(said or "")))

    def _finish_image_crop(self) -> None:
        """Accept an upload's default crop, only inside its active crop modal."""
        for _ in range(4):
            self._check_cancelled()
            self.page.wait_for_timeout(150)
            marked = eval_deep(self._scope, r"""() => {
              const ns=window.__EAA, root=ns.surface();
              if(!root || !ns.deepQueryWithin(root,'.jcrop-holder,.cropper-container').length) return false;
              const candidates=ns.deepQueryWithin(root,'button,a,[role="button"],input[type="button"]')
                .filter(el=>{
                  const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                  const text=String(el.innerText||el.value||'').trim();
                  return r.width>0&&r.height>0&&s.visibility!=='hidden'&&!el.disabled
                    // Workable's "Crop your photo" confirms with "Upload"; left
                    // open, the photo was never attached while its input
                    // already held the file.
                    && /^(?:save|salva|speichern|enregistrer|guardar|kaydet|crop|apply|upload|done|ok|confirm|use photo|hochladen|übernehmen|fertig|zuschneiden|valider|terminer|recadrer|confirmar|recortar|subir|conferma|carica|ritaglia|yükle|tamam|kırp|opslaan|uploaden)$/i.test(text);
                });
              if(candidates.length!==1) return false;
              candidates[0].setAttribute('data-eaa-crop-confirm','1');
              return true;
            }""", default=False)
            if not marked:
                continue
            confirm = self._scope.locator('[data-eaa-crop-confirm="1"]')
            confirm.click(timeout=2000, no_wait_after=True)
            self.page.wait_for_timeout(120)
            self._scope.evaluate("()=>new Promise(r=>{requestAnimationFrame(r);setTimeout(r,100)})")
            confirm.wait_for(state="hidden", timeout=2000)
            return

    def _finish_upload_dialog(self, names: list[str] | None = None, wait_rounds: int = 1) -> bool:
        """Confirm an open dialog that only previews the file just attached.

        Hibob's "Add file" opens "Add document" with the PDF and a "Done";
        left open, the whole form sat inert behind it and the contact rescue
        typed into the wrong box. The dialog must show one of our files (or
        hold a file input) and no other typing control, and offer exactly one
        confirming button.
        """
        if not names:
            # A card upload writes no receipt; our own documents name it too.
            names = list(getattr(self, "_file_upload_receipts", {}).values())
            files = getattr(self, "files", None)
            for document in (getattr(files, "resume", None), getattr(files, "cover_letter_file", None)):
                if document:
                    names.append(Path(str(document)).name)
        stems = [
            re.sub(r"[^a-z0-9]", "", normalize_text(Path(str(n)).stem))[:20]
            for n in names
            if n
        ]
        if not stems:
            return False
        if any(self._save_upload_window(Path(str(n)).name) for n in dict.fromkeys(names) if n):
            return True
        try:
            for _stage in range(3):
                marked = ""
                # The preview mounts a moment after the file lands.
                for _ in range(wait_rounds):
                    marked = self._mark_upload_confirm(stems)
                    if marked:
                        break
                    self.page.wait_for_timeout(250)
                if not marked:
                    return False
                if marked != "upload":
                    return self._press_upload_confirm()
                # The dialog's own Upload takes the file and stays open; its
                # closing confirm (Attach) comes next.
                button = self.page.locator('[data-eaa-upload-confirm="1"]').first
                button.click(timeout=2_000)
                button.evaluate("el => el.removeAttribute('data-eaa-upload-confirm')")
                print("      [UPLOAD-DIALOG] dosya pencereye yüklendi")
                self.page.wait_for_timeout(1_500)
                wait_rounds = max(wait_rounds, 8)
            return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_finish_upload_dialog")
            return False

    def _mark_upload_confirm(self, stems: list[str]) -> str:
        """"upload" / "final" for the button marked, "" when none is."""
        return str(eval_deep(self.page, r"""(stems) => {
              const ns=window.__EAA;
              let root=ns.surface();
              // A WINDOW WITHOUT A BACKDROP IS STILL THE UPLOADER'S WINDOW.
              // SuccessFactors' older "Upload CV" dialog dims nothing, so it
              // is no surface; its Upload was never pressed, the CV stayed off
              // file and the cover letter went into the same window (Terma).
              if(!root){
                const held=ns.deepQueryAll('input[type=file]').find(el=>el.files && el.files.length && ns.visible(el));
                root=held && held.closest('[role=dialog],[role=alertdialog],dialog,[class*="dialogBox" i],[class*="fd-dialog--active" i]');
              }
              if(!root) return false;
              const compact=v=>String(v||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9]/g,'');
              const text=compact(root.innerText||root.textContent);
              const shows=stems.some(s=>s && text.includes(s));
              // A chosen file the dialog has not taken yet (SuccessFactors
              // "Documents": Choose File -> Upload -> Attach).
              const pending=ns.deepQueryWithin(root,'input[type=file]').some(el=>el.files && el.files.length);
              if(!shows && !pending) return false;
              const typing=ns.deepQueryWithin(root,'input:not([type=hidden]):not([type=file]):not([type=checkbox]):not([type=radio]),textarea,select,[role=combobox]')
                // A box that filters the picker's own file list asks nothing
                // (Filestack at Zifo: the CV waited behind "Filter").
                .filter(el=>ns.visible(el) && !(el.type==='search'
                  || /^(?:filter|search|suchen?|buscar|rechercher|cerca|zoeken|ara)\b/i.test(String(el.placeholder||el.getAttribute('aria-label')||'').trim())));
              if(typing.length) return false;
              const confirm=/^(?:done|save|ok|okay|confirm|upload|attach|add|apply|continue|finish|use (?:this )?file|fertig|speichern|ubernehmen|hochladen|valider|terminer|enregistrer|guardar|listo|aceptar|confirmar|subir|conferma|salva|fatto|klaar|opslaan|tamam|kaydet|yukle|gotowe|zapisz)$/i;
              const buttons=ns.deepQueryWithin(root,'button,[role="button"],input[type="button"],input[type="submit"]')
                .filter(el=>ns.visible(el) && !el.disabled
                  && confirm.test(String(el.innerText||el.value||el.getAttribute('aria-label')||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').trim()));
              const label=el=>String(el.innerText||el.value||el.getAttribute('aria-label')||'').trim();
              const uploadRx=/^(?:upload|hochladen|subir|yukle|yükle|téléverser|caricare|uploaden)$/i;
              const upload=buttons.find(el=>uploadRx.test(label(el)));
              let pick=null, step='final';
              if(pending && upload && !shows){ pick=upload; step='upload'; }
              else {
                const rest=buttons.filter(el=>el!==upload);
                pick = rest.length===1 ? rest[0] : (buttons.length===1 ? buttons[0] : null);
              }
              if(!pick) return false;
              pick.setAttribute('data-eaa-upload-confirm','1');
              return step;
            }""", stems, default=False) or "")

    def _press_upload_confirm(self) -> bool:
        try:
            confirm = self.page.locator('[data-eaa-upload-confirm="1"]').first
            label = str(confirm.inner_text(timeout=800) or "").strip()[:30]
            confirm.click(timeout=2_000)
            try:
                confirm.wait_for(state="hidden", timeout=2_500)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_finish_upload_dialog.hidden")
            print(f"      [UPLOAD-DIALOG] dosya penceresi onaylandi: {label}")
            obs.event("file.upload_dialog_confirmed", label=label)
            self._invalidate_dom_generation("upload dialog confirmed")
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_finish_upload_dialog")
            return False

    @staticmethod
    def _file_error_is_blocking(field: DetectedField) -> bool:
        error = normalize_text(str(field.error or ""))
        return bool(error) and any(token in error for token in (
            "required", "upload", "file", "resume", "cv", "attachment",
            "unsupported", "invalid type", "file type", "too large", "size",
            "document", "dosya", "belge",
        ))

    def _file_receipt_accepted(
        self,
        field: DetectedField,
        expected: str | Path | None = None,
    ) -> bool:
        if field.kind != "file":
            return False
        slot = self._file_slot(field)
        receipt = self._file_upload_receipts.get(slot)
        if not receipt:
            return False
        if self._file_error_is_blocking(field):
            self._file_upload_receipts.pop(slot, None)
            return False
        # A session receipt is never allowed to overrule live server/UI
        # validation. Custom uploaders may clear/reset the native input and
        # leave a visible "Resume is required" message after a failed upload.
        if slot == "resume" and self._resume_required_error_visible():
            self._file_upload_receipts.pop(slot, None)
            return False
        if slot == "resume":
            # A slot-level receipt cannot prove that THIS required upload control
            # is populated.  RecruitCRM/BambooHR can expose multiple Resume-like
            # controls; one successful upload previously suppressed another blank
            # "Job Application Resume" field.  Trust the receipt only when this
            # field has live filename evidence or the page does not explicitly say
            # that its chooser is empty.
            #
            # A DRAWN, EMPTY FILE BOX IS ITS OWN WITNESS. Taleo (Arup): the CV
            # went into the hidden input, ticking "I want to upload a resume"
            # posted the page back with a new empty box, and "No file chosen"
            # is painted by the browser, not page text. Fed twice and empty
            # again, the site keeps the file elsewhere: the receipt stands.
            try:
                target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                identity = self._upload_control_identity(target)
                if (identity and identity not in self._consumed_upload_controls
                        and getattr(self, "_upload_feeds", {}).get(identity, 0) < 2
                        and target.evaluate(
                            """el => { if (!el.matches('input[type=file]') || el.files.length) return false;
                              const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                              return r.width > 60 && r.height > 8 && s.visibility !== 'hidden' && Number(s.opacity) > 0.1; }""",
                            timeout=800)):
                    return False
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_file_receipt_accepted.drawn_box")
            try:
                if bool(self._scope.evaluate(r"""
                    ({key}) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const node=document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`);
                      if(!node) return false;
                      let cur=node;
                      for(let d=0;cur&&d<5;d++,cur=cur.parentElement){
                        const t=clean(cur.innerText||cur.textContent||'');
                        if(/no file selected|no file chosen|choose file\*?|resume is required|cv is required/.test(t)) return true;
                      }
                      return false;
                    }
                """, {"key": field.key})):
                    return False
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_file_receipt_accepted")
        if expected:
            expected_name = Path(str(expected)).name.casefold()
            if expected_name and receipt.casefold() != expected_name:
                return False
        return True

    def _resume_upload_persisted_anywhere(self, filename: str) -> bool:
        """Verify resume persistence from live DOM, never from a stale receipt."""
        wanted = Path(str(filename)).name.strip()
        if not wanted:
            return False
        # Playwright CSS locators pierce open shadow roots.  Keep the older JS
        # verification below for ordinary DOMs, but inspect native inputs this
        # way first so web-component ATSs are verified from their real FileList.
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in app_frames(self.page) if frame is not self.page.main_frame)
        seen_scope_ids: set[int] = set()
        for scope in scopes:
            if id(scope) in seen_scope_ids:
                continue
            seen_scope_ids.add(id(scope))
            try:
                inputs = scope.locator('input[type="file"]')
                names = inputs.evaluate_all(
                    "els => els.slice(0, 40).flatMap(el => [...(el.files || [])].map(file => String(file.name || '')))"
                ) or []
                if any(Path(str(name)).name.casefold() == wanted.casefold() for name in names):
                    return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_resume_upload_persisted_anywhere")
            try:
                if bool(scope.evaluate(
                    r"""
                    filename => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const wanted=clean(filename);
                      for(const inp of document.querySelectorAll('input[type="file"]')){
                        if(inp.files?.length && [...inp.files].some(f=>clean(f.name)===wanted)) return true;
                      }
                      let body=clean(document.body?.innerText||'');
                      // A row with its own "Use" only offers an old upload.
                      for(const offer of document.querySelectorAll('a,button,[role=button]')){
                        if(!/^(?:use|use this(?: file)?|select|choose|verwenden|auswählen|utiliser|choisir|usar|seleccionar|selecionar|usa|seleziona|gebruik(?:en)?|kullan|seç)$/i.test(clean(offer.innerText||''))) continue;
                        const row=clean(offer.parentElement?.innerText||'');
                        if(row && row.length<200) body=body.replace(row,' ');
                      }
                      if(!/cover|letter|anschreiben|motivation/i.test(wanted)){
                        for(const bin of document.querySelectorAll('button,a,[role=button]')){
                          if(!/\b(?:remove|delete|entfernen|löschen|supprimer|eliminar|rimuovi|verwijder\w*)\b.*\b(?:cover|letter|motivation\w*)\b|\banschreiben\b.*\b(?:entfernen|löschen)\b/i.test(clean(bin.innerText||bin.getAttribute('aria-label')||''))) continue;
                          const row=clean(bin.parentElement?.innerText||'');
                          if(row && row.length<300) body=body.replace(row,' ');
                        }
                      }
                      if(body.includes(wanted)) return true;
                      const dot=wanted.lastIndexOf('.');
                      const stem=dot>0 ? wanted.slice(0,dot) : wanted;
                      const ext=dot>0 ? wanted.slice(dot) : '';
                      // A TRUNCATED NAME IS ONE TOKEN ("zoe_samp...ucture.pdf"),
                      // not a head and a tail anywhere on the page: the CV's
                      // "zoe_" and the advert's "Infrastructure" read as the
                      // cover letter already uploaded, so it never was (KUKA).
                      if(stem.length>=10){
                        const esc=v=>v.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
                        const prefix=stem.slice(0,6), suffix=stem.slice(-6);
                        if(new RegExp(esc(prefix)+'[^\\s]{0,60}?'+esc(suffix)+esc(ext)).test(body)) return true;
                      }
                      return false;
                    }
                    """,
                    wanted,
                )):
                    return True
            except Exception:
                continue
        return False

    def _attachment_review_step_visible(self, filename: str = "") -> bool:
        """Recognize a file-confirmation step after an upload changed the DOM.

        Some multi-step ATSs navigate immediately after ``set_input_files``.
        The native input then vanishes before the normal verifier can see its
        FileList, even though the next page shows a document preview, a
        file-specific Remove action and a forward action.  Those three live UI
        facts are stronger evidence than the stale missing input.

        This deliberately uses interaction semantics and multilingual action
        labels, not a hostname or JOIN-specific selector.
        """
        wanted = Path(str(filename)).name.strip()
        scopes: list[Scope] = [self.page]
        scopes.extend(
            frame for frame in app_frames(self.page)
            if frame is not self.page.main_frame
        )
        seen_scope_ids: set[int] = set()
        for scope in scopes:
            if id(scope) in seen_scope_ids:
                continue
            seen_scope_ids.add(id(scope))
            try:
                if bool(scope.evaluate(
                    r"""
                    ({filename, FORWARD_WORDS}) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                        return r.width>1 && r.height>1 && s.display!=='none'
                          && s.visibility!=='hidden' && s.opacity!=='0';
                      };
                      const text=el=>clean([
                        el.innerText, el.textContent, el.value,
                        el.getAttribute?.('aria-label'), el.getAttribute?.('title')
                      ].filter(Boolean).join(' '));
                      const interactive=[...document.querySelectorAll(
                        'button,a,[role="button"],input[type="button"],input[type="submit"]'
                      )].filter(visible);
                      const removeRx=/(remove|delete|discard|clear|detach|entfernen|löschen|loeschen|verwijderen|supprimer|retirer|rimuovi|elimina|eliminar|quitar|kaldır|kaldir|sil).{0,30}(file|document|datei|bestand|fichier|allegato|archivo|dosya)|(file|document|datei|bestand|fichier|allegato|archivo|dosya).{0,30}(remove|delete|entfernen|löschen|loeschen|verwijderen|supprimer|rimuovi|elimina|eliminar|quitar|kaldır|kaldir|sil)/i;
                      const forwardRx=new RegExp('^(?:' + FORWARD_WORDS + ')$', 'i');
                      const hasRemove=interactive.some(el=>removeRx.test(text(el)));
                      const hasForward=interactive.some(el=>forwardRx.test(text(el)));
                      if(!hasRemove || !hasForward) return false;

                      const wanted=clean(filename);
                      const body=clean(document.body?.innerText||'');
                      const filenameVisible=Boolean(wanted && body.includes(wanted));
                      const preview=[...document.querySelectorAll(
                        'iframe,embed,object,canvas,img,[aria-label],[title]'
                      )].some(el=>{
                        if(!visible(el)) return false;
                        const r=el.getBoundingClientRect();
                        if((el.tagName==='CANVAS'||el.tagName==='IFRAME'||
                            el.tagName==='EMBED'||el.tagName==='OBJECT') &&
                           r.width>120 && r.height>120) return true;
                        return /(pdf|document|file|resume|curriculum|cv|anschreiben|preview)/i.test(text(el));
                      });
                      return filenameVisible || preview;
                    }
                    """,
                    {"filename": wanted, "FORWARD_WORDS": forward_alternation()},
                )):
                    return True
            except Exception:
                continue
        return False

    def _file_step_transition_accepted(
        self,
        field: DetectedField,
        answer: str | Path,
    ) -> bool:
        """Accept an upload only when the old control left a proven next step."""
        if field.kind != "file" or self._file_error_is_blocking(field):
            return False
        slot = self._file_slot(field)
        if slot == "resume" and self._resume_required_error_visible():
            return False
        name = Path(str(answer)).name.strip()
        if not name:
            return False
        if self._resume_upload_persisted_anywhere(name):
            return True
        try:
            current_fields = self.extract_fields()
            if self._match_field(current_fields, field) is not None:
                return False
        except Exception as _obs_exc:
            # The review-page evidence below still has to pass; extraction
            # failure alone is never treated as upload success.
            obs.swallowed(_obs_exc, "_file_step_transition_accepted")
        return self._attachment_review_step_visible(name)

    def _rescue_shadow_resume_upload(self) -> int:
        """Upload CV through native or lazy controls inside open Shadow DOM."""
        resume = Path(str(self.files.resume))
        if not resume.exists() or not resume.is_file():
            return 0
        # A single unlabelled file input scores 50 below and would be filled
        # with the CV. On a step asking for another document that input is that
        # document's dropzone, not a CV slot the page forgot to label.
        if self._page_document_slot() not in ("", "resume"):
            return 0
        if self._resume_upload_persisted_anywhere(resume.name):
            self._file_upload_receipts["resume"] = resume.name
            return 0
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in app_frames(self.page) if frame is not self.page.main_frame)

        def native_upload() -> bool:
            candidates: list[tuple[int, Locator]] = []
            for scope in scopes:
                try:
                    inputs = scope.locator('input[type="file"]')
                    count = min(inputs.count(), 40)
                except Exception:
                    continue
                for index in range(count):
                    inp = inputs.nth(index)
                    info = self._shadow_control_info(inp)
                    hint = normalize_text(str(info.get("hint") or ""))
                    if re.search(r"\b(cover letter|photo|certificate|diploma|transcript)\b", hint):
                        continue
                    score = 200 if re.search(r"\b(resume|curriculum vitae|cv|lebenslauf)\b", hint) else 0
                    if count == 1:
                        score += 50
                    candidates.append((score, inp))
            for score, inp in sorted(candidates, key=lambda item: item[0], reverse=True):
                if score <= 0 and len(candidates) > 1:
                    continue
                try:
                    accept = str(inp.get_attribute("accept") or "")
                    if accept and not self._file_allowed_by_accept(resume, accept):
                        continue
                    inp.set_input_files(str(resume), timeout=1_800)
                    self.page.wait_for_timeout(180)
                    if self._resume_upload_persisted_anywhere(resume.name):
                        return True
                except Exception:
                    continue
            return False

        if native_upload():
            self._file_upload_receipts["resume"] = resume.name
            print("      [SHADOW-RESCUE] resume: native upload verified")
            return 1

        for scope in scopes:
            try:
                controls = scope.locator(
                    'button,[role="button"],label,[role="combobox"],input:not([type="hidden"])'
                )
                count = min(controls.count(), 250)
            except Exception:
                continue
            for index in range(count):
                control = controls.nth(index)
                try:
                    if not control.is_visible(timeout=100) or not control.is_enabled(timeout=100):
                        continue
                except Exception:
                    continue
                info = self._shadow_control_info(control)
                hint = normalize_text(str(info.get("hint") or ""))
                if re.search(r"\b(cover letter|photo|certificate|diploma|transcript)\b", hint):
                    continue
                if not re.search(r"\b(resume|curriculum vitae|cv|lebenslauf)\b", hint):
                    continue
                if not re.search(r"\b(upload|choose|attach|attachment|browse|select the attachment|drag|drop)\b", hint):
                    continue
                chooser = None
                try:
                    if self._import_provider_control(control):
                        raise RuntimeError('import provider, not a file button')
                    with self.page.expect_file_chooser(timeout=850) as info_event:
                        control.click(force=True, timeout=850)
                    chooser = info_event.value
                except Exception:
                    try:
                        control.click(force=True, timeout=850)
                    except Exception:
                        continue
                try:
                    if chooser is not None:
                        chooser.set_files(str(resume))
                    else:
                        self.page.wait_for_timeout(120)
                        if not native_upload():
                            continue
                    self.page.wait_for_timeout(180)
                    if self._resume_upload_persisted_anywhere(resume.name):
                        self._save_upload_window(resume.name)
                        self._file_upload_receipts["resume"] = resume.name
                        self._resume_rescued_url = str(self.page.url or ""); _RESUME_RESCUED.add((str(getattr(getattr(self, "job", None), "job_id", "") or ""), self._resume_rescued_url))
                        print("      [SHADOW-RESCUE] resume: custom upload verified")
                        return 1
                except Exception:
                    continue
        return 0

    def _resume_required_error_visible(self) -> bool:
        """Detect custom upload validation even without a native file input."""
        try:
            return bool(self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden';
                  };
                  const rx=/(resume|curriculum vitae|\bcv\b).{0,50}(is )?(required|mandatory|wymagane|erforderlich|obligatoire)|(?:required|mandatory).{0,40}(resume|\bcv\b)/i;
                  return [...document.querySelectorAll('span,p,small,div,label')]
                    .some(el=>visible(el) && clean(el.innerText||el.textContent||'').length<180
                      && rx.test(clean(el.innerText||el.textContent||'')));
                }
                """
            ))
        except Exception:
            return False

    #: What a card is FOR, by the words printed on it.
    _ATTACHMENT_SLOT_RX = {
        "resume": r"(resume|curriculum vitae|lebenslauf|ozgecmis|ozgecmis|\bcv\b)",
        "cover": r"(cover letter|covering letter|motivation letter|anschreiben|motivationsschreiben|bewerbungsschreiben|sollicitatiebrief|"
                 r"lettre de motivation|on yaz|(upload|attach|add) (your |a )?motivation\b)",
        # The cover letter's home on a form that has no slot named for it:
        # Karwendel's SuccessFactors page offers "Lebenslauf hochladen" and
        # "Zusätzliche Dokumente anhängen", nothing else.
        "attachment": r"((additional|supporting|other|further|weitere|zus(ä|a)tzliche|sonstige|autres|"
                      r"otros|altri|overige|aanvullende) (documents?|files?|attachments?|dokumente|"
                      r"unterlagen|anh(ä|a)nge|dateien|pi(è|e)ces|documentos|documenti|documenten))",
    }

    #: A card is an upload control when it says so, in the page's language.
    #: The German SuccessFactors card reads "Lebenslauf hochladen · Öffnet ein
    #: Dialogfeld" and matched none of the English verbs, so neither document
    #: was attached and the form was filled with an empty CV slot at the top.
    _ATTACH_VERB_RX = (
        r"(upload|attach|choose|browse|add file|select|drag|drop|opens a dialog"
        r"|hochladen|anh(ä|a)ngen|hinzuf(ü|u)gen|ausw(ä|a)hlen|durchsuchen|dialogfeld"
        r"|t(é|e)l(é|e)(charger|verser)|joindre|ajouter|parcourir|importer"
        r"|subir|adjuntar|cargar|caricare|allegare|sfoglia|uploaden|toevoegen|bijvoegen"
        r"|y(ü|u)kle|dosya se(ç|c))"
    )

    def _upload_through_attachment_card(self, slot: str, path: Path) -> bool:
        """Open an upload card that has no file input until it is clicked.

        SuccessFactors prints "Upload a Resume" on a DIV and puts the action on
        the "+" beside it: ``<span role="button" id="..._attachIcon"
        class="glyphicon-plus-sign addAttachments">`` -- an EMPTY span whose
        name lives in another element via ``aria-labelledby``. Measured on the
        live page: the label was clicked, nothing happened, and the form's only
        two documents were never attached. Clicking the "+" opens the source
        popup AND mounts ``input#..._file``; the file goes straight into that
        input, no dialog involved.

        The trigger is the control that OPENS the dialog, never the text that
        describes it.
        """
        wanted = self._ATTACHMENT_SLOT_RX.get(slot)
        if not wanted or not path.exists():
            return False
        other = {
            "resume": self._ATTACHMENT_SLOT_RX["cover"],
            "cover": self._ATTACHMENT_SLOT_RX["resume"],
        }.get(slot) or (
            self._ATTACHMENT_SLOT_RX["resume"] + "|" + self._ATTACHMENT_SLOT_RX["cover"]
        )
        try:
            triggers = self._scope.evaluate(
                r"""
                (cfg) => {
                  // Accents are not meaning: Google's "Browse for résumé" never
                  // matched /resume/ and its CV was never attached (9 jobs).
                  const clean=v=>String(v||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>4 && r.height>4 && s.display!=='none'
                      && s.visibility!=='hidden' && s.pointerEvents!=='none';
                  };
                  const wanted=new RegExp(cfg.wanted,'i');
                  const other=new RegExp(cfg.other,'i');
                  const verb=new RegExp(cfg.verb,'i');
                  // The accessible name of an icon lives somewhere else.
                  const named=el=>{
                    const ids=(el.getAttribute('aria-labelledby')||'').split(/\s+/).filter(Boolean);
                    const parts=[el.getAttribute('aria-label'),el.getAttribute('title'),
                                 clean(el.innerText||el.textContent)];
                    for(const id of ids){
                      const src=document.getElementById(id);
                      if(src) parts.push(clean(src.innerText||src.textContent));
                    }
                    return clean(parts.filter(Boolean).join(' '));
                  };
                  document.querySelectorAll('[data-eaa-attach-trigger]')
                    .forEach(el=>el.removeAttribute('data-eaa-attach-trigger'));
                  const out=[]; let seq=0;
                  for(const el of [...document.querySelectorAll(
                      'button,[role="button"],[onclick],[tabindex]')].filter(visible)){
                    // A DISABLED button opens nothing of its own: Paylocity's
                    // "Select Cover Letter" is disabled until a CV exists, and
                    // the chooser that did open belonged to the CV.
                    if(el.disabled || el.getAttribute('aria-disabled')==='true') continue;
                    // A link that navigates away opens a document, not an
                    // upload dialog (SmartRecruiters' footer "Privacy Notice").
                    const href=clean(el.closest('a[href]')?.getAttribute('href'));
                    if(href && !/^(#|javascript:)/i.test(href)) continue;
                    // A trigger is one control, not a region: Oracle's whole
                    // form section carries tabindex=-1, its text says "resume"
                    // and "select", and the click on its centre answered the
                    // education question ("Some college, but no degree").
                    if(el.querySelector('input,select,textarea,button,[role="button"],[role="radio"],[role="checkbox"],[role="combobox"]')) continue;
                    // A real input (rexx gives its file inputs tabindex=0) or
                    // its label is a slot, not a card: clicking it opens the
                    // OS file dialog, and the file went into the page's FIRST
                    // input instead of this one.
                    if(el.matches('input,select,textarea,label')) continue;
                    const own=named(el);
                    if(own.length>160) continue;
                    // A NAMELESS ICON THAT CLOSES IS NOT THE "+". Eneco's form
                    // panel has <div class="close-form" onclick="toggleForm()">:
                    // taken for the CV card's icon, it folded the whole form
                    // away before the real button was tried (2026-12-12).
                    if((!own || /^[x×✕✖]$/i.test(own)) && /(^|[^a-z])(close|dismiss|cancel|collapse|schlie(ss|ß)en|sluiten|fermer|cerrar|kapat)([^a-z]|$)/i.test(
                        [el.getAttribute('class'),el.id,el.getAttribute('data-testid'),el.getAttribute('data-action'),el.getAttribute('onclick')].filter(Boolean).join(' '))) continue;
                    // THE CARD ALREADY HOLDS THIS FILE. "Resume Edit document
                    // Candidate_CV.pdf" was uploaded again on every pass;
                    // SuccessFactors parsed it again and emptied the whole
                    // form each time (EY, 10 minutes, LOOP, 2026-12-12).
                    if(cfg.file && own.toLowerCase().includes(cfg.file.toLowerCase())) continue;
                    // A control that DELETES or DOWNLOADS a document is never
                    // an upload: SuccessFactors names it "Delete document X.pdf
                    // Opens a dialog", "opens a dialog" read as the upload verb,
                    // and the saved cover letter's delete confirmation sat over
                    // the whole form.
                    if(/(^|\s)(delete|remove|download|view|preview|l(o|ö)schen|entfernen|herunterladen|supprimer|t(e|é)l(e|é)charger le|eliminar|descargar|rimuovi|elimina|scarica|verwijder|downloaden|sil|kald(ı|i)r|indir)(\s|$)/i.test(own)) continue;
                    // A named control says what it does. "+ Add Another Link"
                    // under the CV card is not the CV's trigger; SuccessFactors'
                    // "+" is named "Upload a Resume" through aria-labelledby.
                    if(own && !/^[+＋]$/.test(own) && !wanted.test(own) && !verb.test(own)) continue;
                    let card=own, cur=el.parentElement;
                    for(let d=0;cur&&d<4;d++,cur=cur.parentElement){
                      const t=clean(cur.innerText||cur.textContent);
                      if(t && t.length<400){ card+=' '+t; if(wanted.test(t)) break; }
                      const label=cur.getAttribute?.('aria-label');
                      if(label) card+=' '+label;
                    }
                    if(!wanted.test(card) || !verb.test(card)) continue;
                    // A card names ONE document. The "Cover Letter" card next
                    // to the CV card is a different slot, and uploading into it
                    // is how a CV once became somebody's cover letter.
                    if(other.test(card) && !wanted.test(own)){
                      const ownCard=el.closest('[class*="attach" i],[class*="upload" i],[class*="file" i]');
                      const scoped=ownCard?clean(ownCard.innerText||ownCard.textContent):'';
                      if(!scoped || other.test(scoped) || !wanted.test(scoped)) continue;
                    }
                    // A STEP LINK IS NOT AN ATTACH CARD. Taleo's progress bar
                    // reads "Go to page: Cover Letter and Resume Upload";
                    // clicking it from the eligibility step sent the flow back
                    // to step 3 four times (City of Edmonton, 2026-11-19).
                    if(/^(go to (?:page|step)|step \d|gehe zu|aller [àa])\b/i.test(own)
                       || el.closest('nav,[role=navigation],[class*="progress" i],[class*="stepper" i],[class*="breadcrumb" i],[id*="flowHeader" i],[id*="navigation" i]')) continue;
                    // The control that ACTS, not the text that describes it.
                    const acts = el.tagName==='BUTTON'
                      || el.getAttribute('role')==='button'
                      || !!el.getAttribute('onclick') || !!el.onclick;
                    const key='t'+(seq++);
                    el.setAttribute('data-eaa-attach-trigger',key);
                    out.push({key, acts, name:own.slice(0,80)});
                    if(out.length>=6) break;
                  }
                  return out.sort((a,b)=>Number(b.acts)-Number(a.acts));
                }
                """,
                {"wanted": wanted, "other": other, "verb": self._ATTACH_VERB_RX, "file": path.name},
            ) or []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_through_attachment_card.scan")
            return False

        for item in triggers[:3]:
            control = self._scope.locator(
                '[data-eaa-attach-trigger="' + str(item.get("key")) + '"]'
            ).first
            chooser = None
            try:
                if not control.count():
                    continue
                # Never leave an OS file dialog open over the browser: a card
                # that opens the chooser itself gets the file through it.
                try:
                    if self._import_provider_control(control):
                        raise RuntimeError('import provider, not a file button')
                    with self.page.expect_file_chooser(timeout=700) as info:
                        control.click(timeout=2_000)
                    chooser = info.value
                except Exception:  # noqa: BLE001 - no chooser: the card mounts an input
                    chooser = None
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_upload_through_attachment_card.click")
                continue
            if chooser is not None:
                try:
                    chooser.set_files(str(path))
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_upload_through_attachment_card.chooser")
                    continue
                for _ in range(8):
                    self.page.wait_for_timeout(250)
                    if self._resume_upload_persisted_anywhere(path.name):
                        obs.event("file.attachment_card_upload", slot=slot)
                        self._finish_upload_dialog([path.name], wait_rounds=8)
                        return True
                continue
            self.page.wait_for_timeout(500)
            # The click mounts the real input; some cards want the "Upload from
            # Device" item of the popup it opened before they do.
            for attempt in range(2):
                if self._set_files_on_mounted_input(path, slot):
                    for _ in range(8):
                        self.page.wait_for_timeout(250)
                        if self._resume_upload_persisted_anywhere(path.name):
                            print(
                                "      [ATTACH-CARD] " + slot + ": "
                                + (str(item.get("name") or "+")[:40])
                                + " -> " + path.name
                            )
                            obs.event("file.attachment_card_upload", slot=slot)
                            self._finish_upload_dialog([path.name], wait_rounds=8)
                            return True
                if attempt or not self._open_upload_menu():
                    break
                self.page.wait_for_timeout(400)
        return False

    def _set_files_on_mounted_input(self, path: Path, slot: str = "") -> bool:
        """Put ``path`` into the file input the page just created for this slot.

        "Whatever input accepts a PDF" was the CV's: Paylocity's "Apply with
        resume" input took the cover letter, parsed it as a CV and rewrote
        the work history with the advert's title. An input whose own card
        names another document is never used.
        """
        try:
            inputs = self._scope.locator('input[type="file"]')
            count = min(inputs.count(), 12)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_set_files_on_mounted_input")
            return False
        for index in range(count):
            control = inputs.nth(index)
            if slot:
                try:
                    card = str(control.evaluate(_FILE_CARD_TEXT_JS) or "")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_set_files_on_mounted_input.card")
                    card = ""
                owner = self._document_slot_in(card) if card else ""
                if owner and owner != slot and "resume" in {owner, slot}:
                    continue
            try:
                accept = str(control.get_attribute("accept") or "")
                if accept and not self._file_allowed_by_accept(path, accept):
                    continue
                control.set_input_files(str(path), timeout=2_500)
                return True
            except Exception:
                continue
        return False

    _UPLOAD_TRIGGER_JS = r"""el => {
      if (getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 2) return false;
      document.querySelectorAll('[data-eaa-upload-trigger]').forEach(n => n.removeAttribute('data-eaa-upload-trigger'));
      for (let box = el.parentElement, d = 0; box && d < 4; d++, box = box.parentElement) {
        if (box.querySelectorAll('input[type=file]').length > 1) break;
        const t = [...box.querySelectorAll('a,button,[role=button],label')].find(n =>
          n.getBoundingClientRect().width > 4 && /upload|choose|browse|attach|select file|add file/i.test(n.innerText || ''));
        if (t) { t.setAttribute('data-eaa-upload-trigger', '1'); return true; }
      }
      return false;
    }"""

    def _set_files_through_trigger(self, target, path) -> None:
        """Set a file the way the page listens for it.

        A HIDDEN INPUT WITH ITS OWN TRIGGER LISTENS THROUGH THE TRIGGER. HR4
        (CanadaOne): input.upload-input.hide beside "Upload Resume"; a file
        set on the input stayed in its FileList (read as "verified") and was
        never posted. The OS chooser opened by the trigger is what the page
        handles -- inside expect_file_chooser, so no window is left open.
        """
        try:
            marked = bool(target.evaluate(self._UPLOAD_TRIGGER_JS))
        except Exception:  # noqa: BLE001
            marked = False
        if marked:
            trigger = self._scope.locator('[data-eaa-upload-trigger="1"]').first
            try:
                if self._import_provider_control(trigger):
                    raise RuntimeError('import provider, not a file button')
                with self.page.expect_file_chooser(timeout=5_000) as chooser:
                    trigger.click(timeout=3_000)
                chooser.value.set_files(str(path))
                self._await_named_file(path)
                return
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_set_files_through_trigger")
            # THE TRIGGER MAY OPEN A MENU, NOT THE CHOOSER. Michael Page
            # (Drupal managed_file): "Upload CV" unfolds "Browse"; a file set
            # on the input stayed in its FileList, fids stayed empty and Next
            # answered "Upload CV" three times (2026-12-20). The menu's own
            # Browse row opens the chooser the page handles.
            try:
                if target.evaluate(self._BROWSE_ROW_JS):
                    browse = self._scope.locator('[data-eaa-browse-row="1"]').first
                    with self.page.expect_file_chooser(timeout=5_000) as chooser:
                        browse.click(timeout=3_000)
                    chooser.value.set_files(str(path))
                    self._await_named_file(path)
                    print("      [UPLOAD] menünün Browse satırı ile yüklendi")
                    return
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_set_files_through_trigger.browse")
        target.set_input_files(str(path), timeout=2200)

    _BROWSE_ROW_JS = r"""
    el => {
      document.querySelectorAll('[data-eaa-browse-row]').forEach(n => n.removeAttribute('data-eaa-browse-row'));
      const rx = /^(browse|browse files?|choose (a )?file|select (a )?file|from (my )?(computer|device)|my (computer|device)|upload from (computer|device))$/i;
      let box = el.parentElement;
      for (let d = 0; box && d < 5; d++, box = box.parentElement) {
        if (box.querySelectorAll('input[type=file]').length > 1) break;
        const row = [...box.querySelectorAll('a,button,[role=button],[role=menuitem],li')].find(b => {
          const r = b.getBoundingClientRect();
          return r.width > 0 && r.height > 0 && rx.test(String(b.innerText || b.getAttribute('aria-label') || '').trim());
        });
        if (row) { row.setAttribute('data-eaa-browse-row', '1'); return true; }
      }
      return false;
    }
    """

    def _await_named_file(self, path, budget_s: float = 2.5) -> None:
        """Until the page names the file it was handed (a flat 2.5 s before)."""
        name = normalize_text(Path(str(path)).stem)
        deadline = time.monotonic() + budget_s
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(150)
            try:
                text = str(eval_deep(self.page, "() => window.__EAA.deepText ? window.__EAA.deepText(60000)"
                                     " : (document.body.innerText || '')", default="") or "")
            except Exception:  # noqa: BLE001
                text = ""
            if name and name in normalize_text(text):
                self.page.wait_for_timeout(250)
                return

    def _upload_taleo_cws_resume(self) -> int:
        """Taleo CWS v2: "Add Resume" opens an editor; the file goes in, Save commits.

        Canadian Nuclear Laboratories: the resume input sits in a collapsed
        editor (height 0) behind "Add Resume", with Browse and its own Save.
        Without the editor the step answered "Required field" to every Next.
        """
        trigger = self.page.locator("a.oracletaleocwsv2-add-resume-trigger:visible").first
        if not trigger.count():
            return 0
        resume = getattr(getattr(self, "files", None), "resume", None)
        if not resume or not Path(str(resume)).exists():
            return 0
        trigger.click(timeout=4_000)
        self.page.wait_for_timeout(700)
        box = self.page.locator('input[type="file"][name="resume"]').first
        if not box.count():
            return 0
        box.set_input_files(str(resume), timeout=8_000)
        self.page.wait_for_timeout(1_200)
        save = self.page.locator("a.oracletaleocwsv2-save-edit-trigger:visible").first
        if save.count():
            save.click(timeout=4_000)
            self.page.wait_for_timeout(1_500)
        print(f"      [DOCUMENTS-FIRST] Taleo özgeçmiş eklendi: {Path(str(resume)).name}")
        obs.event("upload.taleo_cws_resume", file=Path(str(resume)).name)
        return 1

    def select_profile_attachments(self) -> int:
        """Tick the CV in a list of files ALREADY ON THE PROFILE.

        Taleo's attachments step lists the files the candidate record holds
        ("Relevant Files" / "Resume" columns) and refuses Next with "select at
        least one relevant file" until the CV row's two boxes are ticked. They
        carry no question, so no answer path ever ticked them; the page agent
        did, seven steps later (City of Edmonton, 2026-11-19). The row is
        recognised by its own file name: the CV the engine uploads.
        """
        resume = str(getattr(getattr(self, "files", None), "resume", "") or "")
        name = Path(resume).name if resume else ""
        try:
            ids = self.page.evaluate(
                r"""(name) => {
                  const out = [];
                  const boxes = [...document.querySelectorAll('input[type=checkbox]')];
                  for (const box of boxes) {
                    if (box.checked || box.disabled) continue;
                    const lab = ((box.labels && box.labels[0] && box.labels[0].innerText) || box.title || box.getAttribute('aria-label') || '').trim();
                    const id = box.id || '';
                    const pick = /:selectionid$/i.test(id) || /^select the file\b/i.test(lab);
                    const resumeBox = /:resumeselectionid$/i.test(id) || /^document is a (?:resume|cv)\b/i.test(lab);
                    if (!pick && !resumeBox) continue;
                    const row = box.closest('tr') || box.parentElement;
                    const text = ((row && row.innerText) || '') + ' ' + lab;
                    const ours = name ? text.includes(name) : /\b(?:cv|resume|lebenslauf)\b/i.test(text);
                    if (ours && id) out.push(id);
                  }
                  return out;
                }""",
                name,
            ) or []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "select_profile_attachments.read")
            return 0
        ticked = 0
        for box_id in ids:
            try:
                self.page.locator(f'[id="{box_id}"]').first.check(timeout=4_000)
                ticked += 1
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "select_profile_attachments.check")
        if ticked:
            print(f"      [UPLOAD] profildeki CV dosyası bu başvuru için işaretlendi ({ticked} kutu)")
            obs.event("upload.profile_attachment_selected", boxes=ticked)
        return ticked

    def documents_first_pass(
        self, fields: list[DetectedField] | None = None
    ) -> int:
        """The CV and the cover letter, before any other field on this form.

        THE FIRST THING A PERSON DOES with an application is attach their CV,
        and the reason is not tidiness: SuccessFactors, SmartRecruiters and
        Workday PARSE it and fill half the form from it, so a CV attached last
        arrives after every question it could have answered. It also happens to
        be the field most likely to fail -- and failing it at the end wastes a
        completed form. Observed on a live SuccessFactors page: "Upload a
        Resume" and "Attach a Cover Letter" sat empty at the top of the screen
        while the engine worked its way down through the name, password and
        address fields below them.

        Runs once per form, is safe to call twice, and never raises: a slot
        that will not take the file here is still tried by the ordered pass and
        by the upload rescue below.
        """
        try:
            self._watch_network()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.watch_network")
        # ONCE PER PAGE, not once per job. Rohde & Schwarz asks for the CV on
        # its second page ("Application folder"); the pass had already run on
        # the method chooser before it, and the CV was never attached.
        page_key = str(getattr(self.page, "url", "") or "").split("#")[0]
        # ...and once per SET OF UPLOAD CONTROLS: a wizard's "Uploads" step
        # keeps the first step's URL (Frisius MC, BWI), so a URL-only key
        # skipped the only step that asked for the CV.
        try:
            page_key += "|" + str(self.page.evaluate(
                "() => [...document.querySelectorAll('input[type=file]')]"
                ".map(e => e.name || e.id || '?').join(',')"
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.key")
        done = getattr(self, "_documents_first_done", None)
        if not isinstance(done, set):
            done = self._documents_first_done = set()
        if page_key in done:
            return 0
        done.add(page_key)
        # THE PAGE'S OWN UPLOADER HAS TO EXIST FIRST. Jobylon's file box calls
        # JBL.aws.s3_upload on change; set while its script was still loading,
        # the call threw, the box showed the CV and Submit said "This value is
        # required" (2026-12-28, reproduced with the script held back 4 s).
        if page_key.split("|", 1)[-1]:
            try:
                self.page.wait_for_load_state("load", timeout=6_000)
            except Exception as _obs_exc:  # noqa: BLE001 - a slow tracker is no reason to stop
                obs.swallowed(_obs_exc, "documents_first_pass.load")
        # THE CV ALREADY LISTED ON THIS PAGE IS NOT UPLOADED AGAIN. Taleo keeps
        # the candidate's files: a second upload asks "This file has already
        # been attached. Are you sure that you want to overwrite it?", the
        # answer reverts, and the step looped four times (City of Edmonton,
        # 2026-11-19). The listed file is selected instead.
        try:
            resume_name = Path(str(getattr(self.files, "resume", "") or "")).name
            if resume_name and self.page.evaluate(
                "(n) => { const t = document.body ? document.body.innerText : '';"
                " return t.includes(n) && /relevant files|attached files|attachments|my documents/i.test(t); }",
                resume_name,
            ):
                print(f"      [UPLOAD] CV ({resume_name}) bu sayfada zaten ekli; yeniden yüklenmiyor")
                return int(self.select_profile_attachments() or 0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.already_listed")
        uploaded = 0
        # A SHUT SECTION HIDES ITS UPLOAD CARD. SuccessFactors (Lincoln
        # Electric) showed "My Documents" closed: this pass found no slot, the
        # ordered pass answered 16 questions, "Expand all" then revealed the
        # card, the CV went in mid-form and its parse emptied every answer --
        # each was written again (250 s). Open the sections first.
        try:
            if int(self._expand_collapsed_sections().get("clicked") or 0):
                self.page.wait_for_timeout(320)
                self._invalidate_dom_generation("collapsed section expanded")
                fields = None
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.expand")
        try:
            uploaded += int(self._upload_through_frame_inputs() or 0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.frames")
        try:
            uploaded += int(self._upload_taleo_cws_resume() or 0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.taleo")
        # THE CARD BEFORE THE CRAWL. SuccessFactors (KUKA) paid 5.7 s in the
        # hydration crawl and 7.5 s in the widget rescue -- both failing --
        # before this structured path attached CV and cover letter in 1.5 s.
        # A CARD WITH NO INPUT IS STILL AN UPLOAD SLOT. SuccessFactors mounts
        # its input only after the "+" is clicked, so neither the extractor nor
        # the native scan can see the two documents the page is asking for --
        # measured live: zero input[type=file] on a page whose first two
        # controls are "Upload a Resume" and "Attach a Cover Letter".
        # Only on a page with no native file input: elsewhere a card "trigger"
        # may be the button that opens the OS file chooser.
        cards_first = not self._native_file_input_present()
        if cards_first:
            uploaded += self._upload_documents_through_cards()
        try:
            uploaded += int(self._rescue_resume_upload_widgets() or 0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.resume")
        try:
            rows = list(fields) if fields is not None else self.extract_fields()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.extract")
            return uploaded
        for field in rows:
            if field.kind != "file":
                continue
            # The documents every application asks for, and the photo: the
            # applicant wants it on every form that has a slot for one,
            # optional or not. A diploma or portfolio slot keeps its place in
            # the ordered pass, where the question that owns it is read.
            if self._file_slot(field) not in {"resume", "cover", "photo"}:
                continue
            answer = self._file_answer(field)
            if not answer:
                continue
            # ONE COPY OF A DOCUMENT. Vodafone (Eightfold) offers "Additional
            # Documents 1/2/3"; each read as the letter's slot and the same
            # cover letter went in three times. An optional slot does not take
            # a file this pass already put somewhere else.
            sent = self.__dict__.setdefault("_documents_first_sent", set())
            if not field.required and str(answer) in sent:
                continue
            try:
                if self._file_evidence_present(field, answer):
                    continue
                self.fill_field(field, str(answer))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "documents_first_pass.fill")
                continue
            uploaded += 1
            self.__dict__.setdefault("_documents_first_sent", set()).add(str(answer))
            # A parser answers late: the next document goes in after its
            # result, or the parse lands on top of it (rexx put the CV over
            # the cover letter already uploaded).
            identity = self._upload_control_identity(
                self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            )
            if identity and identity in self._consumed_upload_controls:
                self._await_parsed_upload()
                self._invalidate_dom_generation("parsed upload")
            print(
                f"      [DOCUMENTS-FIRST] {str(field.label)[:50]}: "
                f"{Path(str(answer)).name}"
            )
            obs.event(
                "file.documents_first",
                slot=self._file_slot(field),
                label=str(field.label or "")[:120],
            )

        if not cards_first:
            uploaded += self._upload_documents_through_cards()
        try:
            uploaded += int(self._typed_document_list() or 0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "documents_first_pass.typed_list")
        uploaded += self._free_cover_slot_holding_resume()
        uploaded += self._letter_through_category_input(self.extract_fields())
        if uploaded:
            self._await_resume_parse_settle()
            self._close_parse_notice()
        return uploaded

    def _close_parse_notice(self) -> None:
        """Close the text-only dialog a CV parse opens over the form.

        Schwarz (SAP UI5) answers the CV upload with "Please also fill in the
        fields First name and ..." and a lone Close button; the open dialog
        made the whole form inert and the ordered pass filled nothing (LOOP x2,
        2026-12-21).
        """
        try:
            closed = self.page.evaluate(r"""() => {
              const NS = window.__EAA;
              const box = NS && NS.surface ? NS.surface() : null;
              if (!box) return '';
              if (box.querySelector('input:not([type=hidden]),select,textarea,[contenteditable=true]')) return '';
              const said = el => String(el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
              const buttons = [...box.querySelectorAll('button,[role=button],input[type=button]')]
                .filter(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
              // Icon-only buttons (UI5's header "?") do not count as choices.
              const worded = buttons.filter(el => String(el.innerText || el.value || '').trim());
              if (worded.length !== 1 || !/^(close|ok|okay|schlie(ß|ss)en|fermer|cerrar|chiudi|sluiten|kapat|tamam)$/i.test(said(worded[0]))) return '';
              worded[0].setAttribute('data-eaa-parse-close', '1');
              return said(box).slice(0, 80);
            }""")
            if closed:
                # A real pointer click: UI5 buttons answer "tap", not el.click().
                self.page.locator('[data-eaa-parse-close="1"]').first.click(timeout=3_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_parse_notice")
            return
        if closed:
            print(f"      [DOCUMENTS-FIRST] ayrıştırma bildirimi kapatıldı: {closed[:70]}")
            self.page.wait_for_timeout(500)
            self._invalidate_dom_generation("parse notice closed")

    def _watch_network(self) -> None:
        """Follow the page's own XHR/fetch calls from now on."""
        if getattr(self, "_net_page", None) is self.page:
            return
        self._net_page, self._net_open, self._net_last = self.page, set(), time.monotonic()

        def started(request) -> None:
            if request.resource_type in {"xhr", "fetch"} and not re.search(
                    r"analytics|tracking|telemetry|/collect|pixel|doubleclick|px\.ads", request.url):
                self._net_open.add(request)
                self._net_last = time.monotonic()

        def ended(request) -> None:
            if request in self._net_open:
                self._net_open.discard(request)
                self._net_last = time.monotonic()

        self.page.on("request", started)
        self.page.on("requestfinished", ended)
        self.page.on("requestfailed", ended)

    def _await_resume_parse_settle(self, budget_s: float = 12.0) -> None:
        """Let a CV parser finish writing the form before the engine does.

        Ashby's "Autofill from resume" answers seconds after the upload and
        writes ITS reading of the CV over the boxes -- "Sample" over the
        engine's "Zoe Sample", twice, until the engine gave the name up.
        Wait for the network to go quiet, then for the boxes' values to stop
        changing, before the ordered pass writes anything.
        """
        # The page's own data calls, not "networkidle": that fires once per
        # navigation, and a tracker pinging every 2 s held it for 7 s.
        self._watch_network()
        quiet_by = time.monotonic() + budget_s * 0.6
        while time.monotonic() < quiet_by and (self._net_open or time.monotonic() - self._net_last < 0.8):
            self.page.wait_for_timeout(100)
        snapshot_js = (
            "() => [...document.querySelectorAll('input:not([type=hidden]):not([type=file]),textarea,select')]"
            ".map(e => e.value).join('\\u0001')"
        )
        deadline = time.monotonic() + budget_s * 0.4
        last, stable = None, 0
        while time.monotonic() < deadline and stable < 2:
            try:
                now = str(self.page.evaluate(snapshot_js))
            except Exception:  # noqa: BLE001
                now = None
            stable = stable + 1 if now is not None and now == last else 0
            last = now
            self.page.wait_for_timeout(500)

    def _upload_documents_through_cards(self) -> int:
        """CV and cover letter into input-less upload cards (SuccessFactors "+")."""
        uploaded = 0
        for slot, document in (
            ("resume", self.files.resume),
            ("cover", getattr(self.files, "cover_letter_file", None)),
        ):
            if not document:
                continue
            document = self._pdf_twin(document)
            if not document.exists():
                continue
            if self._resume_upload_persisted_anywhere(document.name):
                self._file_upload_receipts[slot] = document.name
                continue
            if self._upload_through_attachment_card(slot, document) or (
                slot == "cover"
                and self._upload_through_attachment_card("attachment", document)
            ) or (
                slot == "cover" and self._upload_into_shared_dropzone(document)
            ):
                self._file_upload_receipts[slot] = document.name
                uploaded += 1
        return uploaded

    def _native_file_input_present(self) -> bool:
        try:
            return bool(self._scope.evaluate(
                "() => !!(window.__EAA && window.__EAA.deepQueryAll"
                " ? window.__EAA.deepQueryAll('input[type=file]').length"
                " : document.querySelectorAll('input[type=file]').length)"
            ))
        except Exception as _obs_exc:  # noqa: BLE001 - unknown: keep the old order
            obs.swallowed(_obs_exc, "_native_file_input_present")
            return True

    _DOC_TYPE_RX = {
        "resume": r"lebenslauf|resume|r(?:é|e)sum(?:é|e)|\bcv\b|curriculum|ozgecmis",
        "cover": r"anschreiben|cover letter|motivation|lettre de motivation|carta de presentaci|sollicitatiebrief|on yaz",
        "reference": r"^(?:arbeits)?zeugnis(?:se)?$|^nachweis|reference|referenz|certificate of employment",
    }

    def _typed_document_list(self) -> int:
        """One drop zone, a TYPE select per uploaded file (concludis / BWI).

        "Folgende Dokumente sind erforderlich: Anschreiben, Lebenslauf,
        Zeugnis". The CV went in, its type was set, and Weiter answered with
        the same list three times. Every required type gets its own file --
        cover letter, CV, the profile's reference document for Zeugnis -- and
        every row's type select is set.
        """
        try:
            info = self._scope.evaluate(
                r"""
                (rx) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const cv=new RegExp(rx.resume,'i'), cover=new RegExp(rx.cover,'i');
                  const selects=[...document.querySelectorAll('select')].filter(s=>{
                    const t=[...s.options].map(o=>clean(o.text));
                    return t.some(x=>cv.test(x)) && t.some(x=>cover.test(x));
                  });
                  const input=document.querySelector('input[type="file"][multiple]');
                  if(!selects.length || !input) return null;
                  selects.forEach((s,i)=>s.setAttribute('data-eaa-doctype', String(i)));
                  input.setAttribute('data-eaa-doctype-input','1');
                  const options=[...selects[0].options].filter(o=>o.value).map(o=>clean(o.text));
                  // The page's own list of what it requires.
                  const required=[...document.querySelectorAll('li')]
                    .map(li=>clean(li.innerText)).filter(t=>options.includes(t));
                  const rows=selects.map(s=>{
                    const row=s.closest('[class*="file-row" i],[class*="filerow" i],[class*="file-item" i],tr,li') || s.parentElement?.parentElement?.parentElement;
                    return {chosen: s.value ? clean(s.options[s.selectedIndex].text) : '',
                            file: clean((row||s.parentElement).innerText).split('(')[0].trim()};
                  });
                  return {options, required, rows};
                }
                """,
                self._DOC_TYPE_RX,
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_typed_document_list.scan")
            return 0
        if not info:
            return 0
        options = [str(o) for o in info.get("options") or []]

        def type_of(kind: str) -> str:
            rx = re.compile(self._DOC_TYPE_RX[kind], re.I)
            return next((o for o in options if rx.search(o)), "")

        def kind_of(type_name: str) -> str:
            for kind in ("resume", "cover", "reference"):
                if re.search(self._DOC_TYPE_RX[kind], type_name, re.I):
                    return kind
            return ""

        wanted = [t for t in (info.get("required") or []) if kind_of(t)] or [
            t for t in (type_of("resume"), type_of("cover")) if t
        ]
        files = {
            "resume": Path(str(self.files.resume)),
            "cover": self._pdf_twin(Path(str(getattr(self.files, "cover_letter_file", "") or ""))) if getattr(self.files, "cover_letter_file", None) else None,
            "reference": self._profile_file("reference_file"),
        }
        done = 0
        rows = list(info.get("rows") or [])
        # A row whose type is empty takes the type its file name says. The
        # page shortens long names ("Candidate_Arbeitszeugn[...].pdf").
        for index, row in enumerate(rows):
            if row.get("chosen"):
                continue
            name = str(row.get("file") or "")
            for kind, path in files.items():
                if path and Path(str(path)).stem[:18] in name and type_of(kind):
                    self._scope.locator(f'[data-eaa-doctype="{index}"]').first.select_option(label=type_of(kind))
                    row["chosen"] = type_of(kind)
                    done += 1
                    break
        have = {str(r.get("chosen") or "") for r in rows}
        for type_name in wanted:
            if type_name in have:
                continue
            kind = kind_of(type_name)
            path = files.get(kind)
            if not path or not Path(str(path)).exists():
                print(f"      [DOC-TYPES] {type_name}: dosya yok, eklenmedi")
                continue
            before = len(rows)
            try:
                # The drop zone re-renders after each file: mark it again.
                self._scope.evaluate("""() => { const i=document.querySelector('input[type="file"][multiple]');
                  if(i) i.setAttribute('data-eaa-doctype-input','1'); }""")
                self._scope.locator('[data-eaa-doctype-input="1"]').first.set_input_files(str(path), timeout=5_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_typed_document_list.upload")
                continue
            new_index = None
            # A 2 MB scan takes its time to arrive as a row.
            for _ in range(50):
                self.page.wait_for_timeout(400)
                count = int(self._scope.evaluate(
                    """(rx) => { const cv=new RegExp(rx.resume,'i'), cover=new RegExp(rx.cover,'i');
                      const s=[...document.querySelectorAll('select')].filter(s=>{const t=[...s.options].map(o=>o.text);
                        return t.some(x=>cv.test(x)) && t.some(x=>cover.test(x));});
                      s.forEach((x,i)=>x.setAttribute('data-eaa-doctype', String(i))); return s.length; }""",
                    self._DOC_TYPE_RX,
                ) or 0)
                if count > before:
                    new_index = count - 1
                    break
            if new_index is None:
                print(f"      [DOC-TYPES] {type_name}: {Path(str(path)).name} yüklendi ama satır görünmedi")
                continue
            self._scope.locator(f'[data-eaa-doctype="{new_index}"]').first.select_option(label=type_name)
            rows.append({"chosen": type_name, "file": Path(str(path)).name})
            have.add(type_name)
            done += 1
            print(f"      [DOC-TYPES] {type_name}: {Path(str(path)).name}")
        return done

    def _upload_into_shared_dropzone(self, document: Path) -> bool:
        """The cover letter into the one box that takes every document.

        helixjobs has a single multi-file dropzone: "Lade hier deine
        Bewerbungsunterlagen hoch, z. B. Anschreiben, Lebenslauf, Zeugnisse".
        A card naming two documents is refused as a cover slot (that rule keeps
        a CV out of a neighbouring cover card), so the CV went in and the cover
        letter never did. A box that takes several files AND names both
        documents is both slots; it gets the cover letter once the CV is there.
        """
        resume = Path(str(self.files.resume))
        if not self._resume_upload_persisted_anywhere(resume.name):
            return False
        try:
            found = self._scope.evaluate(
                r"""
                (cfg) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const resume=new RegExp(cfg.resume,'i'), cover=new RegExp(cfg.cover,'i');
                  document.querySelectorAll('[data-eaa-shared-dropzone]')
                    .forEach(el=>el.removeAttribute('data-eaa-shared-dropzone'));
                  for(const input of document.querySelectorAll('input[type="file"][multiple]')){
                    let box=input.parentElement, text='';
                    for(let d=0; box && d<6; d++, box=box.parentElement){
                      const r=box.getBoundingClientRect();
                      if(r.width<40 || r.height<20) continue;
                      if(getComputedStyle(box).visibility==='hidden') break;
                      // A box holding another question is past the slot: Keywork's
                      // "Cover letter" TEXTAREA above "CV / Resume*" made the CV
                      // box read as shared, and the letter replaced the CV.
                      if(box.querySelector('textarea,select,input:not([type="file"]):not([type="hidden"])')){ text=''; break; }
                      text=clean(box.innerText||'');
                      if(text.length>900){ text=''; break; }
                      if(resume.test(text) && cover.test(text)) break;
                    }
                    if(!text || !resume.test(text) || !cover.test(text)) continue;
                    input.setAttribute('data-eaa-shared-dropzone','1');
                    return true;
                  }
                  return false;
                }
                """,
                {"resume": self._ATTACHMENT_SLOT_RX["resume"], "cover": self._ATTACHMENT_SLOT_RX["cover"]},
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_into_shared_dropzone.scan")
            return False
        if not found:
            return False
        try:
            self._scope.locator('[data-eaa-shared-dropzone="1"]').first.set_input_files(
                str(document), timeout=4_000
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_into_shared_dropzone.set")
            return False
        for _ in range(16):
            self.page.wait_for_timeout(250)
            if self._resume_upload_persisted_anywhere(document.name):
                # A box that takes one file at a time swaps the CV out.
                if not self._resume_upload_persisted_anywhere(resume.name):
                    print("      [DOCUMENTS-FIRST] ortak alan CV'yi değiştirdi; CV geri yükleniyor")
                    try:
                        self._scope.locator('[data-eaa-shared-dropzone="1"]').first.set_input_files(
                            str(resume), timeout=4_000
                        )
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_upload_into_shared_dropzone.restore")
                    return False
                print(f"      [DOCUMENTS-FIRST] ortak belge alanı: {document.name}")
                obs.event("file.shared_dropzone_upload", slot="cover", document=document.name)
                self._invalidate_dom_generation("shared dropzone upload")
                return True
        return False

    def _upload_through_frame_inputs(self) -> int:
        """Upload slots that live in an iframe of their own.

        FERCHAU (Salesforce cxsForm) lays one cross-origin iframe over each
        "Jetzt CV hier hochladen" button; the file input is inside it and the
        page has none. The CV is parsed to prefill the form, and "Persönliche
        Daten" stays disabled until it arrives -- so the engine typed into
        disabled boxes and stalled on a page whose first instruction is to
        upload the CV. The slot is named by the iframe's host text on the page.
        """
        cover = getattr(self.files, "cover_letter_file", None)
        documents = {
            "resume": self.files.resume,
            "cover": self._pdf_twin(cover) if cover else None,
        }
        uploaded = 0
        # The parsed CV mounts the remaining slots (FERCHAU's
        # "Motivationsschreiben hochladen" exists only afterwards), so a pass
        # that uploaded something earns one more look.
        for _pass in range(2):
            before = uploaded
            uploaded += self._frame_upload_pass(documents)
            if uploaded == before:
                break
        return uploaded

    def _frame_upload_pass(self, documents: dict) -> int:
        uploaded = 0
        for frame in list(app_frames(self.page)):
            if frame is self.page.main_frame:
                continue
            try:
                inputs = frame.locator('input[type="file"]')
                if inputs.count() != 1:
                    continue
                # The nearest text can be the button's own caption ("Bestand
                # kiezen", Dunea); climb to the text that names the document,
                # and read the frame's own label= parameter first (cxsForm).
                host_text = str(frame.frame_element().evaluate(
                    "el => { const rx = /(lebenslauf|resume|curriculum|\\bcv\\b|anschreiben|motivat|cover|letter|brief|ozgecmis)/i;"
                    " let label = ''; try { label = new URL(el.src, location.href).searchParams.get('label') || ''; } catch (e) {}"
                    " let first = '';"
                    " for (let n = el.parentElement, i = 0; n && i < 6; n = n.parentElement, i++) {"
                    " const t = (n.innerText || '').replace(/\\s+/g, ' ').trim();"
                    " if (t && !first) first = t;"
                    " if (t && rx.test(t)) return (label + ' ' + t).trim().slice(0, 300);"
                    # The page behind an open window names every slot it has.
                    " if (n.matches('[role=dialog],[role=alertdialog],dialog,[aria-modal=true]')) break;"
                    " if (n.querySelectorAll('iframe').length > 1) break; }"
                    " return (label + ' ' + first).trim().slice(0, 300); }"
                ) or "")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_upload_through_frame_inputs.probe")
                continue
            text = normalize_text(host_text)
            if re.search(r"\b(anschreiben|bewerbungsschreiben|sollicitatiebrief|motivation\w*|motivatie\w*|cover(?:ing)? letter|lettre de motivation)\b", text):
                slot = "cover"
            elif re.search(r"\b(lebenslauf|resume|curriculum|cv|ozgecmis)\b", text):
                slot = "resume"
            else:
                continue
            document = documents.get(slot)
            if not document or not Path(str(document)).exists():
                continue
            name = Path(str(document)).name
            # ONE RECEIPT PER FRAME, not per slot. Dunea (cxsForm) has a
            # "fill the form from your CV" frame AND the required "CV *"
            # frame; the parse upload's receipt blocked the required one.
            try:
                frame_id = str(frame.frame_element().get_attribute("id") or frame.url)
            except Exception:  # noqa: BLE001
                frame_id = str(frame.url)
            receipt = f"{slot}@{frame_id}"
            if self._file_upload_receipts.get(receipt) == name:
                continue
            compact = lambda value: re.sub(r"[^a-z0-9]", "", normalize_text(value))
            if compact(Path(name).stem)[:20] and compact(Path(name).stem)[:20] in compact(host_text):
                self._file_upload_receipts[receipt] = name
                continue
            try:
                inputs.set_input_files(str(document), timeout=8_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_upload_through_frame_inputs.set")
                continue
            # An upload window still wants its own "Upload" and "Done"
            # (PeopleSoft): the file stood in it unsent and Next was refused.
            self._upload_in_window(Path(str(document)), chosen=True)
            # Evidence, not hope: the page names the attached file. HR-ON
            # names it in the frame that HOLDS the upload frame, not in the
            # top document, and strips the separators ("ZoeSampleCV.pdf"):
            # both uploads were attached while this waited 16 s each.
            stem = compact(Path(name).stem)[:20]
            holders = [self.page.main_frame]
            try:
                parent = frame.parent_frame
                if parent is not None and parent is not self.page.main_frame:
                    holders.insert(0, parent)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_upload_through_frame_inputs.parent")
            seen = False
            for _ in range(40):
                self.page.wait_for_timeout(400)
                for holder in holders:
                    try:
                        # textContent: the receipt can sit on a later, hidden
                        # step of the same form (HR-ON's "Application and CV").
                        body = compact(holder.evaluate("() => document.body ? document.body.textContent : ''"))
                    except Exception:  # noqa: BLE001
                        body = ""
                    if stem and stem in body:
                        seen = True
                        break
                if seen:
                    break
            if not seen:
                print(f"      ! [DOCUMENTS-FIRST] iframe upload not confirmed: {host_text[:50]}")
                continue
            self._file_upload_receipts[slot] = name
            self._file_upload_receipts[receipt] = name
            uploaded += 1
            print(f"      [DOCUMENTS-FIRST] iframe {host_text[:40]}: {name}")
            obs.event("file.documents_first", slot=slot, label=host_text[:120], via="iframe")
            self._invalidate_dom_generation("iframe upload")
        return uploaded

    def _rescue_resume_upload_widgets(self) -> int:
        """Upload the primary CV through native OR custom/lazy upload widgets.

        Success is recorded only after persisted DOM evidence exists.  This
        prevents the previous "session receipt" false-positive where a failed
        set_files/click was remembered forever and the final form still showed
        "Resume is required".
        """
        resume = Path(str(self.files.resume))
        if not resume.exists() or not resume.is_file():
            return 0
        # ONE CV PER PAGE. Paylocity empties its input after an upload, and its
        # "Apply with resume" input re-parses the CV into the form: a second
        # rescue at the end of the pass wiped the address the pass had just
        # written, and the gate stopped on Address / Postal Code.
        try:
            here = str(self.page.url or "")
        except Exception:  # noqa: BLE001
            here = ""
        job_key = str(getattr(getattr(self, "job", None), "job_id", "") or "")
        if here and (getattr(self, "_resume_rescued_url", None) == here or (job_key, here) in _RESUME_RESCUED):
            return 0
        self._scope = self._select_scope()
        # ``inputs.length===1 && required`` below accepts an unlabelled input as
        # the CV slot. That inference only holds on a page that is not itself
        # dedicated to a different document.
        if self._page_document_slot() not in ("", "resume"):
            return 0
        resume_name = resume.name
        if self._resume_upload_persisted_anywhere(resume_name):
            self._file_upload_receipts["resume"] = resume_name
            return 0
        if self._resume_widget_rescue_attempts >= 3:
            return 0

        # First: native file inputs, even when visually hidden by a custom dropzone.
        try:
            tagged = self._scope.evaluate(
                r"""
                (cfg) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).toLowerCase();
                  const resumeRx=/(resume|curriculum vitae|lebenslauf|özgeçmiş|ozgecmis|\bcv\b)/i;
                  const blockedRx=new RegExp('(cover letter|motivation|photo|foto|certificate|diploma|transcript|portfolio sample)|'+cfg.cover,'i');
                  const labelled=el=>clean(clean(el.getAttribute('aria-labelledby')).split(' ').filter(Boolean)
                    .map(id=>document.getElementById(id)?.innerText||'').join(' '));
                  document.querySelectorAll('[data-eaa-v62-resume-input]').forEach(el=>el.removeAttribute('data-eaa-v62-resume-input'));
                  const inputs=[...document.querySelectorAll('input[type="file"]')];
                  let seq=0;
                  const out=[];
                  for(const el of inputs){
                    const parts=[el.name,el.id,el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('accept'),labelled(el)];
                    if(el.id){
                      const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
                      if(lab) parts.push(lab.innerText||lab.textContent||'');
                    }
                    let cur=el.parentElement;
                    for(let d=0;cur && d<4;d++,cur=cur.parentElement){
                      // A box holding another upload slot names that slot too.
                      if(cur.querySelectorAll('input[type="file"]').length>1) break;
                      const text=clean(cur.innerText||cur.textContent||'');
                      if(text && text.length<900) parts.push(text);
                    }
                    const hint=clean(parts.join(' '));
                    if(blockedRx.test(hint)) continue;
                    const required=!!el.required || el.getAttribute('aria-required')==='true' || /\*/.test(hint);
                    const strong=resumeRx.test(hint);
                    if(!strong && !(inputs.length===1 && required)) continue;
                    const key=`n${seq++}`;
                    el.setAttribute('data-eaa-v62-resume-input',key);
                    out.push({key,accept:clean(el.getAttribute('accept')||''),hint:hint.slice(0,220)});
                  }
                  return out;
                }
                """,
                {"cover": self._ATTACHMENT_SLOT_RX["cover"]},
            ) or []
        except Exception:
            tagged = []

        # A page with no uploader is not an attempt: a wizard that never changes
        # its address spent all three on Terms and Yes/No steps, and its own
        # "Upload a new resume" was never pressed (PeopleSoft, 2026-12-25).
        if tagged:
            self._resume_widget_rescue_attempts += 1
        for item in tagged:
            try:
                accept = str(item.get("accept") or "")
                if accept and not self._file_allowed_by_accept(resume, accept):
                    continue
                loc = self._scope.locator(
                    f'[data-eaa-v62-resume-input="{item.get("key")}"]'
                ).first
                if not loc.count():
                    continue
                self._begin_upload_watch()
                self._set_files_through_trigger(loc, resume)
                self._note_consumed_upload(loc, resume)
                if self._upload_watch:
                    # A parser: its answer lands seconds later, over whatever
                    # the next upload would have put in place.
                    self._await_parsed_upload()
                for _ in range(5):
                    self.page.wait_for_timeout(220)
                    if self._resume_upload_persisted_anywhere(resume_name):
                        self._file_upload_receipts["resume"] = resume_name
                        self._resume_rescued_url = str(self.page.url or ""); _RESUME_RESCUED.add((str(getattr(getattr(self, "job", None), "job_id", "") or ""), self._resume_rescued_url))
                        print("      [PROFILE-RESCUE] resume: native upload verified")
                        return 1
            except Exception:
                continue

        # Second: custom dropzones/buttons.  The clickable text itself may only
        # say "Click to upload" while the parent carries "Upload your resume".
        try:
            buttons = self._scope.evaluate(
                r"""
                (cfg) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>8 && r.height>8 && s.display!=='none' && s.visibility!=='hidden';
                  };
                  const resumeRx=/(resume|curriculum vitae|lebenslauf|özgeçmiş|ozgecmis|\bcv\b)/i;
                  const uploadRx=/(upload|choose|attach|attachment|select the attachment|add file|browse|drag\s*&?\s*drop|click to upload)/i;
                  const blockedRx=new RegExp('(cover letter|motivation|photo|foto|certificate|diploma|transcript)|'+cfg.cover,'i');
                  const labelled=el=>clean([el,...el.querySelectorAll('[aria-labelledby]')]
                    .flatMap(node=>clean(node.getAttribute('aria-labelledby')).split(' ').filter(Boolean))
                    .map(id=>document.getElementById(id)?.innerText||'').join(' '));
                  document.querySelectorAll('[data-eaa-v62-resume-button]').forEach(el=>el.removeAttribute('data-eaa-v62-resume-button'));
                  // A CERTIFYING SENTENCE IS NOT AN UPLOAD SLOT. "I certify that all
                  // information ... or any attached document such as my resume, is true"
                  // named a CV and an attachment; every list and Back beside it was
                  // clicked and the site asked to discard the form (2026-12-27).
                  const said=t=>t.replace(/[^.?!*]*\b(?:certify|declare|acknowledge|understand|true and (?:correct|complete)|misrepresentation|false statement)\b[^.?!*]*/gi,' ');
                  const candidates=[...document.querySelectorAll('button,[role="button"],label,[tabindex]')].filter(visible)
                    .filter(el=>el.getAttribute('aria-haspopup')!=='listbox');
                  const out=[]; let seq=0;
                  for(const el of candidates){
                    // A STEP OF THE WIZARD IS NOT AN UPLOADER. PeopleSoft's sidebar
                    // ("3 Resume", "4 Additional Attachment(s)") was clicked and its
                    // "You may not proceed" window locked Next (2026-12-25).
                    if(el.hasAttribute('aria-current') || el.closest('[stepnumber],[role=tab],[role=tablist],nav,[class*="step-button" i],[class*="step-link" i]')) continue;
                    const own=clean([el.innerText,el.textContent,el.getAttribute('aria-label'),el.getAttribute('title')].filter(Boolean).join(' '));
                    // THE CONTROL'S OWN NAME DECIDES ITS SLOT. Celonic's
                    // paperclip box is named "Anschreiben" by aria-labelledby;
                    // climbing its row read "Dokumentenupload ... Lebenslauf"
                    // from the neighbours and the CV went into the cover slot.
                    const name=labelled(el);
                    if(name){
                      if(blockedRx.test(name) || !resumeRx.test(name)) continue;
                    }
                    let context=clean(own+' '+name), cur=name ? null : el.parentElement;
                    for(let d=0;cur && d<4;d++,cur=cur.parentElement){
                      if(cur.querySelectorAll('input[type="file"]').length>1) break;
                      const t=said(clean(cur.innerText||cur.textContent||''));
                      if(t && t.length<900){ context += ' ' + t; if(resumeRx.test(t)) break; }
                    }
                    if(blockedRx.test(context)) continue;
                    if(!resumeRx.test(context) || !(name || uploadRx.test(context))) continue;
                    const key=`b${seq++}`;
                    el.setAttribute('data-eaa-v62-resume-button',key);
                    out.push({key,text:own.slice(0,180),context:context.slice(0,300)});
                    if(out.length>=4) break;
                  }
                  return out;
                }
                """,
                {"cover": self._ATTACHMENT_SLOT_RX["cover"]},
            ) or []
        except Exception:
            buttons = []

        if buttons and not tagged:
            self._resume_widget_rescue_attempts += 1
        for item in buttons:
            loc = self._scope.locator(
                f'[data-eaa-v62-resume-button="{item.get("key")}"]'
            ).first
            try:
                if not loc.count() or not loc.is_visible(timeout=300):
                    continue
                chooser = None
                try:
                    if self._import_provider_control(loc):
                        raise RuntimeError('import provider, not a file button')
                    with self.page.expect_file_chooser(timeout=750) as info:
                        loc.click(force=True, timeout=750)
                    chooser = info.value
                except Exception as _obs_exc:
                    # No second click outside the chooser guard: the first one
                    # already happened, and a late chooser from a repeat opens
                    # the OS file dialog over the browser (rexx label -> input).
                    obs.swallowed(_obs_exc, "_rescue_resume_upload_widgets")
                if chooser is not None:
                    chooser.set_files(str(resume))
                else:
                    self.page.wait_for_timeout(160)
                    # A lazy uploader may create the native input only after click.
                    # Its own input first: the page's first input is another
                    # slot's whenever the form has more than one.
                    inputs = loc.locator('input[type="file"]')
                    if not inputs.count():
                        inputs = self._scope.locator('input[type="file"]')
                        if not inputs.count() and self._upload_in_window(resume):
                            inputs = self._scope.locator('[data-eaa-none]')
                        elif inputs.count() > 1:
                            continue
                    for j in range(min(inputs.count(), 30)):
                        inp = inputs.nth(j)
                        try:
                            accept = str(inp.get_attribute("accept") or "")
                            if accept and not self._file_allowed_by_accept(resume, accept):
                                continue
                            inp.set_input_files(str(resume), timeout=1500)
                            break
                        except Exception:
                            continue
                for _ in range(4):
                    self.page.wait_for_timeout(180)
                    if self._resume_upload_persisted_anywhere(resume_name):
                        self._save_upload_window(resume_name)
                        self._file_upload_receipts["resume"] = resume_name
                        # One CV per page on this branch too: Microsoft's
                        # parser re-ran on a second rescue at the end of the
                        # pass and wiped address, phone and postal code.
                        self._resume_rescued_url = str(self.page.url or ""); _RESUME_RESCUED.add((str(getattr(getattr(self, "job", None), "job_id", "") or ""), self._resume_rescued_url))
                        print("      [PROFILE-RESCUE] resume: custom upload verified")
                        return 1
            except Exception:
                continue
        return 0

    def _save_upload_window(self, file_name: str) -> bool:
        """Press Save in the open window that already lists our file.

        ADP's "Resume Upload" keeps the chosen CV in the window until Save;
        its name counted as uploaded, the form behind still said "Resume is
        required" (ECS, 2026-12-27).
        """
        try:
            boxes = self.page.locator("sdf-focus-pane:visible")
            for i in range(min(boxes.count(), 6)):
                box = boxes.nth(i)
                if not box.get_by_text(file_name).count():
                    continue
                save = box.get_by_role("button", name=re.compile(r"^\s*(?:save|speichern|enregistrer|guardar|kaydet)\s*$", re.I))
                for j in range(min(save.count(), 4)):
                    if not save.nth(j).is_visible():
                        continue
                    save.nth(j).click(timeout=5_000)
                    for _ in range(60):
                        self.page.wait_for_timeout(250)
                        if not save.count() or not save.first.is_visible():
                            break
                    self.page.wait_for_timeout(800)
                    print("      [UPLOAD] yükleme penceresi: Save basıldı")
                    obs.event("upload.window_saved")
                    return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_save_upload_window")
        return False

    def _upload_in_window(self, resume: Path, wait_s: float = 4.0, *, chosen: bool = False) -> bool:
        """Work an upload window: choose from this computer, Upload, Done.

        PeopleSoft's "Upload a new resume" opens "File Attachment" -- often an
        iframe over the page -- whose "My Device" raises the file chooser, then
        "Upload" sends it and "Done" returns. Only controls inside an open
        dialog of this same site are pressed. ``chosen``: the file is already
        in the window's own input, only Upload and Done are left.
        """
        from urllib.parse import urlsplit

        device = re.compile(r"^\W*(?:my (?:device|computer)|(?:from |upload from )(?:my |your )?(?:device|computer)|choose files?|select files?|browse(?: files?)?)\W*$", re.I)
        dialog = "[role=dialog],[role=alertdialog],dialog[open],[aria-modal=true]"
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()

        def scopes():
            found = []
            for frame in self.page.frames:
                try:
                    if frame is self.page.main_frame or (urlsplit(str(frame.url or "")).hostname or "").casefold() != host:
                        continue
                    holder = frame.frame_element()
                    if holder.is_visible() and holder.evaluate("(el, q) => !!el.closest(q)", dialog):
                        found.append(frame.locator("body"))
                except Exception as _obs_exc:  # noqa: BLE001 - a frame going away
                    obs.swallowed(_obs_exc, "_upload_in_window.frame")
            boxes = self.page.locator(dialog)
            for i in range(min(boxes.count(), 6)):
                if boxes.nth(i).is_visible():
                    found.append(boxes.nth(i))
            return found

        def press(name, budget_s: float, chooser: bool = False) -> bool:
            deadline = time.monotonic() + budget_s
            while time.monotonic() < deadline:
                for box in scopes():
                    button = box.get_by_role("button", name=name)
                    for i in range(min(button.count(), 4)):
                        one = button.nth(i)
                        if not one.is_visible() or not one.is_enabled():
                            continue
                        if not chooser:
                            one.click(timeout=2_500)
                            return True
                        with self.page.expect_file_chooser(timeout=4_000) as info:
                            one.click(timeout=2_500)
                        info.value.set_files(str(resume))
                        return True
                self.page.wait_for_timeout(250)
            return False

        try:
            if chosen and not scopes():
                return False
            if not chosen and not press(device, wait_s, chooser=True):
                return False
            sent = press(re.compile(r"^\W*upload\W*$", re.I), 8.0)
            done = press(re.compile(r"^\W*(?:done|finish(?:ed)?|ok)\W*$", re.I), 25.0)
            print(f"      [UPLOAD] yükleme penceresi: dosya seçildi; Upload={'evet' if sent else 'yok'}, Done={'evet' if done else 'yok'}")
            obs.event("upload.window", sent=sent, done=done)
            self.page.wait_for_timeout(1_200)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_in_window")
            return False

    def _recover_file_input(self, field: DetectedField, answer: str = ""):
        """Find a usable file input after the tagged one disappeared.

        Observed three times in one run against SuccessFactors::

            kind=file label='CV / Resume'  RuntimeError: Alan DOM'dan kayboldu.

        The "+" tile under "Upload a Resume" is not the input. Clicking it opens
        a menu ("Upload from Device") and the real ``input[type=file]`` is
        mounted only afterwards, so the element the extractor tagged is detached
        by the time the fill runs. Retrying by the same key can never succeed,
        which is why all three attempts failed identically.

        Recovery looks for any file input the answer is actually allowed into,
        rather than the one key that vanished. Hidden inputs are fine and are
        the normal case: ``set_input_files`` does not require visibility, and
        most ATS uploaders keep the real input off-screen behind a styled tile.
        """
        try:
            inputs = self._scope.locator('input[type="file"]')
            count = min(int(inputs.count()), 12)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_recover_file_input")
            return None
        if not count:
            return None

        wanted = Path(str(answer)) if answer else None
        # THE SLOT IS READ FROM THE INPUT'S OWN CARD. Databricks (Greenhouse)
        # has "Resume/CV" and "Cover Letter", each with an "Attach" input; the
        # first one that accepted a PDF was taken and the CV went into Cover
        # Letter, leaving "Resume/CV is required" (Submit x3, 2026-11-07).
        try:
            slot = str(self._file_slot_from_label(field) or "")
        except Exception:  # noqa: BLE001
            slot = ""
        stem = normalize_text(re.sub(r"[_\-.]+", " ", wanted.stem)) if wanted is not None else ""
        # A label that names no document ("Attach") says nothing; the file does.
        if slot not in {"resume", "cover"} or not re.search(
                r"\b(cv|resume|curriculum|lebenslauf|cover|motivation|anschreiben|letter)\b",
                normalize_text(str(field.label or ""))):
            slot = "cover" if re.search(r"\b(cover|motivation|anschreiben)\b", stem) else (
                "resume" if re.search(r"\b(cv|resume|lebenslauf)\b", stem) else slot)
        card_js = r"""el => {
          let n = el.parentElement, text = '';
          for (let d = 0; n && d < 6; d++, n = n.parentElement) {
            if (n.querySelectorAll('input[type="file"]').length > 1) break;
            text = (n.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase();
          }
          return {text: text.slice(0, 300), full: !!(el.files && el.files.length)};
        }"""
        preferred = None
        first_ok = None
        fallback = None
        for index in range(count):
            candidate = inputs.nth(index)
            try:
                if not candidate.count():
                    continue
                accept = str(candidate.get_attribute("accept") or "").casefold().strip()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_recover_file_input")
                continue
            if slot in {"resume", "cover"}:
                try:
                    card = dict(candidate.evaluate(card_js) or {})
                except Exception:  # noqa: BLE001
                    card = {}
                said = str(card.get("text") or "")
                is_cover = bool(re.search(r"\b(cover letter|motivation|anschreiben|lettre)\b", said))
                is_resume = bool(re.search(r"\b(resume|cv|curriculum|lebenslauf)\b", said)) and not is_cover
                if card.get("full"):
                    continue
                if (slot == "resume" and is_cover) or (slot == "cover" and is_resume):
                    continue
                if preferred is None and ((slot == "resume" and is_resume) or (slot == "cover" and is_cover)):
                    if wanted is None or not accept or self._file_allowed_by_accept(wanted, accept):
                        preferred = candidate
                        continue
            if fallback is None:
                fallback = candidate
            # An uploader that declares `accept` is telling us which slot this
            # file belongs in. A CV must not land in the cover-letter input just
            # because that one came first in the DOM.
            if wanted is not None and accept:
                if self._file_allowed_by_accept(wanted, accept) and first_ok is None:
                    first_ok = candidate
                continue
            if first_ok is None:
                first_ok = candidate
        return preferred or first_ok or fallback

    def _open_upload_menu(self) -> bool:
        """Click an "Upload from Device"-style menu item to mount a file input.

        Only used when no file input exists at all. The text filter is
        deliberately narrow and refuses anything that reads as submit/apply/
        delete: a stray click here would send a half-filled application.
        """
        try:
            result = self._scope.evaluate(
                r"""
                (wanted) => {
                  const NEVER = /(submit|apply|save|send|delete|remove|withdraw|cancel|sign\s*out|log\s*out)/i;
                  const vis = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                    return r.width > 4 && r.height > 4 && s.display !== 'none' &&
                           s.visibility !== 'hidden' && s.pointerEvents !== 'none';
                  };
                  const norm = s => (s || '').toLowerCase()
                      .normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
                      .replace(/\s+/g, ' ').trim();
                  const nodes = [...document.querySelectorAll(
                    'button,a,[role="button"],[role="menuitem"],li,span,div')].filter(vis);
                  for (const el of nodes) {
                    const t = norm(el.innerText || el.textContent || el.getAttribute('aria-label'));
                    if (!t || t.length > 40 || NEVER.test(t)) continue;
                    if (wanted.some(w => t === w || t.includes(w))) {
                      el.click();
                      return {clicked: true, text: t.slice(0, 50)};
                    }
                  }
                  return {clicked: false};
                }
                """,
                list(self._UPLOAD_MENU_TEXT),
            ) or {}
            if bool(result.get("clicked")):
                obs.event("file.upload_menu_opened", text=str(result.get("text") or ""))
                print(f"      [FILE-MENU] açıldı: {result.get('text')}")
                self.page.wait_for_timeout(280)
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_upload_menu")
        return False

    @staticmethod
    def _file_allowed_by_accept(path: Path, accept: str) -> bool:
        if not accept:
            return True
        suffix = path.suffix.casefold()
        # A token that names no type ("." on Levi9's "Additional files")
        # restricts nothing (2026-11-17).
        tokens = [token.strip().casefold() for token in accept.split(",")
                  if re.search(r"[a-z0-9*]", token.strip().casefold())]
        if not tokens:
            return True
        # Dayforce writes accept="doc,docx,pdf,rtf", without the dots.
        tokens = [f".{token}" if re.fullmatch(r"[a-z0-9]{2,5}", token) else token for token in tokens]
        # A bare "*" or "*.*" means any file (InnoTech key.work: accept="*"
        # was read as "not PDF" and the CV was never sent).
        if any(token in {"*", "*.*", "*/*", "application/*"} for token in tokens):
            return True
        ext_map = {
            ".pdf": {".pdf", "application/pdf"},
            ".doc": {".doc", "application/msword"},
            ".docx": {
                ".docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/msword",
            },
            ".jpg": {".jpg", ".jpeg", "image/jpeg", "image/*"},
            ".jpeg": {".jpg", ".jpeg", "image/jpeg", "image/*"},
            ".png": {".png", "image/png", "image/*"},
        }
        allowed = ext_map.get(suffix, {suffix})
        return any(token in allowed for token in tokens)

    @classmethod
    def _document_slots_in(cls, text: str) -> set[str]:
        """Every document type a piece of text names."""
        blob = normalize_text(text)
        if not blob:
            return set()
        # A DOCUMENT SLOT NAMED ONLY "APPLICATION" IS THE LETTER. Nordic
        # forms (hr-on, Nitor Energy: "Resumé / CV*", "Application*",
        # "Academic results*") call the cover letter the application
        # (ansøgning / ansökan / søknad / hakemus); nothing went into it and
        # the submit was refused.
        if blob.strip(" *:") in {
            "letter",  # an input named just "letter" beside "resume"
            "application", "application letter", "your application", "ansogning", "ansøgning",
            "ansokan", "ansökan", "soknad", "søknad", "hakemus", "hakemuskirje",
        }:
            return {"cover"}
        found: set[str] = set()
        for slot, tokens in cls.DOCUMENT_SLOT_TOKENS:
            for token in tokens:
                if " " in token:
                    hit = token in blob
                else:
                    # "cv" must not match "cvent"; "photo" must not match
                    # "photos of the team". The boundary is a letter or digit,
                    # not a space: this normalizer keeps punctuation, and
                    # "Resume/CV" -- the heading Lever and Greenhouse put over
                    # their first dropzone -- named no document at all.
                    hit = re.search(
                        rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", blob
                    ) is not None
                if hit:
                    found.add(slot)
                    break
        return found

    @classmethod
    def _document_slot_in(cls, text: str) -> str:
        """The single document a text names; "" when it names none or several.

        Ambiguity is evidence, not a tie to break: a step page that mentions
        both the CV and the cover letter has told us nothing.
        """
        found = cls._document_slots_in(text)
        return next(iter(found)) if len(found) == 1 else ""

    @classmethod
    def _document_slot_requested_in(cls, text: str) -> str:
        """The document a heading is ASKING for, as opposed to mentioning."""
        blob = normalize_text(text)
        if not any(word.strip() in blob for word in cls._DOCUMENT_REQUEST_WORDS):
            return ""
        return cls._document_slot_in(blob)

    def _page_document_slot(self) -> str:
        """Which single document this application STEP is asking for.

        "" for an ordinary form. Only two signals are trusted: the step's own
        URL tail and its main heading. Body text is deliberately ignored --
        a step page keeps the finished steps drawn in its progress bar, and on
        join.com that is exactly the wording ("CV / Resume") that reached the
        bare dropzone on ``/apply/coverLetter`` as its label and got the
        applicant's CV uploaded as their cover letter.

        The heading has to ask for a document rather than merely name one, so
        the job title an ATS renders as its h1 decides nothing. The read is
        cached against the URL plus the last DOM signature taken by
        ``extract_fields``, so a step transition that does not change the URL
        still invalidates it.
        """
        try:
            url = str(getattr(self._scope, "url", "") or self.page.url or "")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_page_document_slot")
            return ""

        # The URL tail is free to read and survives any DOM churn.
        tail = " ".join(urlsplit(url).path.split("/")[-2:])
        tail = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", tail)
        tail = re.sub(r"[_\-.+]+", " ", tail)
        # ".../application" is the address of the form, not an application
        # LETTER: Apex's "Upload Your Resume" got the cover letter (2026-12-27).
        tail = re.sub(r"(?i)\b(?:job )?(?:applications?|bewerbung(?:en)?|candidatures?)\b(?!\s*(?:letter|note|sschreiben|schreiben))", " ", tail)
        slot = self._document_slot_in(tail)
        if slot:
            return slot

        key = (url, self._last_dom_signature)
        cached = self._page_document_slot_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            heading = str(self._scope.evaluate(self._PAGE_HEADING_JS) or "")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_page_document_slot")
            return ""
        slot = self._document_slot_requested_in(heading)
        self._page_document_slot_cache = (key, slot)
        return slot

    def _control_own_document_slot(self, field: DetectedField) -> str:
        """The document THIS control names through its own accessible name.

        Deliberately narrower than every other label read in this file: only an
        associated ``<label for>``, an ``aria-label`` or an ``aria-labelledby``
        counts. Surrounding text is excluded on purpose -- it is precisely the
        wording a step page leaves on screen for the steps already finished, so
        admitting it here would let the bug defeat its own fix.

        "" for a bare dropzone, which is the point: a control that states no
        name of its own is described by the step it is on.
        """
        if not field.key:
            return ""
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return ""
            own = target.evaluate(
                r"""
                node => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const words=v=>clean(String(v||'').replace(/[_\-.]+/g,' '));
                  const bits=[clean(node.getAttribute('aria-label'))];
                  // AN INPUT'S OWN NAME IS THE NAME OF ITS SLOT.
                  //
                  // Trustteam's two dropzones are input#_curriculum_vitae and
                  // input#_motivation_letter, and both are labelled "Bladeren"
                  // (Browse) with one shared block of section text around them.
                  // Reading only the visible label left both as "generic", so
                  // the cover letter had no slot to go into and was never
                  // uploaded. The id/name says exactly which document it is.
                  bits.push(words(node.id), words(node.getAttribute('name')));
                  bits.push(clean(node.getAttribute('title')));
                  if(node.id){
                    const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`);
                    if(l) bits.push(clean(l.innerText||l.textContent));
                  }
                  clean(node.getAttribute('aria-labelledby')).split(' ')
                    .filter(Boolean)
                    .forEach(id=>{
                      const el=document.getElementById(id);
                      if(el) bits.push(clean(el.innerText||el.textContent));
                    });
                  // OTYS paints the slot's name INSIDE a text box beside the
                  // input (data-placeholder "CV upload"): unread, i4m's only
                  // slot got the cover letter and no CV (2026-12-27).
                  for(let n=node.parentElement, d=0; n && d<3; n=n.parentElement, d++){
                    if(n.querySelectorAll('input[type="file"]').length>1) break;
                    const face=[...n.querySelectorAll('input[data-placeholder]:not([type="file"])')];
                    if(face.length>1) break;
                    if(face.length){ bits.push(clean(face[0].getAttribute('data-placeholder'))); break; }
                  }
                  // Still nameless: the CARD it sits in, and only while that
                  // card is small enough to be one control's own heading. The
                  // section text around several dropzones is excluded on
                  // purpose -- it names every document at once.
                  if(!bits.filter(Boolean).length){
                    for(let n=node.parentElement, d=0; n && d<4; n=n.parentElement, d++){
                      const text=clean(n.innerText||n.textContent);
                      if(text && text.length<=160){ bits.push(text); break; }
                    }
                  }
                  return clean(bits.filter(Boolean).join(' ')).slice(0,200);
                }
                """
            ) or ""
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_control_own_document_slot")
            return ""
        return self._document_slot_in(str(own))

    def _control_section_slot(self, field: DetectedField) -> str:
        """The heading standing over THIS control, nearest text first.

        retarus (Cornerstone) draws both slots inside one card: "Upload
        Resume*", whose hint asks for the cover letter too, and below it
        "Upload Cover Letter" with a button labelled "Upload Document". The
        card names both documents, so the flat context read is ambiguous by
        design -- and the letter, optional but explicitly asked for, was never
        attached. The text BEFORE the control belongs to the control: read
        nearest first, never across another upload control, and the first line
        that names exactly one document wins.
        """
        if not field.key:
            return ""
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return ""
            texts = target.evaluate(
                r"""
                node => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const holdsUpload=el=>{
                    if(!el || el.nodeType!==1) return false;
                    if(el.matches('input[type="file"]')) return true;
                    return !!el.querySelector('input[type="file"]');
                  };
                  const out=[];
                  let cur=node, stop=false;
                  for(let depth=0; cur && depth<6 && !stop && out.length<6; depth++){
                    for(let sib=cur.previousElementSibling; sib; sib=sib.previousElementSibling){
                      // The neighbouring slot's own territory starts here.
                      if(holdsUpload(sib)){ stop=true; break; }
                      const text=clean(sib.innerText||sib.textContent);
                      if(text && text.length<=160) out.push(text);
                      if(out.length>=6) break;
                    }
                    cur=cur.parentElement || ((cur.getRootNode && cur.getRootNode().host) || null);  // across the shadow host (SmartRecruiters spl-dropzone)
                    // The section itself, when heading, hint and button are
                    // wrapped together instead of laid out as siblings. Short
                    // enough to be one slot's own block; the card around
                    // several slots is far longer and is skipped.
                    if(cur && !stop){
                      const own=clean(cur.innerText||cur.textContent);
                      if(own && own.length<=160) out.push(own);
                    }
                  }
                  return out;
                }
                """
            ) or []
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_control_section_slot")
            return ""
        for text in texts:
            slot = self._document_slot_in(str(text))
            if slot:
                return slot
        return ""

    def _file_slot(self, field: DetectedField) -> str:
        """The slot, read once per control and step.

        A Phenom page draws ten empty "additional file" inputs; each was asked
        a dozen browser questions after every single answer, four seconds a
        field, and the job ran out of its time (2026-12-25).
        """
        if not field.dom_id:
            return self._read_file_slot(field)
        key = (str(getattr(self.page, "url", "") or ""), field.frame_url, field.dom_id, field.label,
               field.context_text, bool(field.required), field.accept)
        memo = getattr(self, "_file_slot_memo", None)
        if not isinstance(memo, dict):
            memo = self._file_slot_memo = {}
        kept = memo.get(key)
        if kept and time.monotonic() - kept[0] < 25:
            return kept[1]
        slot = self._read_file_slot(field)
        memo[key] = (time.monotonic(), slot)
        return slot

    def _read_file_slot(self, field: DetectedField) -> str:
        """Which document an upload control is asking for.

        The label-derived answer is then checked against the step the control
        lives on, so the receipt, the operation key and the file actually
        uploaded can never disagree about what this control is.
        """
        slot = self._file_slot_from_label(field)

        # A step page dedicated to one document owns every control on it that
        # does not speak for itself. Observed on join.com: /apply/coverLetter
        # still draws the finished "CV / Resume" step in its progress bar, that
        # wording reached the bare dropzone as its label, and the CV was
        # uploaded as the applicant's cover letter. Only a non-CV step
        # overrides -- the CV is already the fallback for an ambiguous control,
        # so a CV step needs no help and must never pull another document into
        # its place.
        # THE SECTION THE CONTROL SITS IN, WHEN IT SAYS NOTHING ITSELF.
        #
        # Greenhouse labels both of its dropzones "Attach" and tells them apart
        # only by the heading above each: "Resume/CV" and "Cover Letter". With
        # nothing on the control and both documents on the page, the slot came
        # back generic and the cover letter was never attached at all.
        #
        # This reads the field's OWN bounded context, and only to choose a
        # document that is not the CV -- the same limit the step-title rule
        # already has, and for the same reason: an ambiguous control already
        # falls back to the CV, so nothing here can displace it.
        if slot in ("", "generic"):
            # THE CONTROL'S OWN NAME, BEFORE ANY SURROUNDING TEXT.
            #
            # Asked only when the visible label says nothing: Trustteam labels
            # both dropzones "Bladeren" (Browse) and names them
            # input#_curriculum_vitae and input#_motivation_letter. Without
            # this the cover letter had no slot, no answer, and was never
            # uploaded -- on a page whose own markup says which is which.
            own = self._control_own_document_slot(field)
            if own and own != "generic":
                obs.event("file.slot_from_control", label=field.label, used=own)
                slot = own
        if slot in ("", "generic"):
            # THE HEADING THE CONTROL SITS UNDER, before the flat blob below:
            # a card holding two sections names two documents at once, and
            # only the nearest heading above the control names this one.
            #
            # A "resume" heading counts too. The CV used to be treated as the
            # fallback for any ambiguous control, but that fallback only fires
            # for a REQUIRED or single control: Rippling marks its heading
            # "Résumé*" while the input itself carries no required flag, and
            # with a second upload on the page the CV was never attached at
            # all -- the cover letter went up alone.
            section = self._control_section_slot(field)
            if section and section != "generic":
                obs.event("file.slot_from_heading", label=field.label, used=section)
                slot = section
        if slot in ("", "generic"):
            nearby = self._document_slot_in(str(field.context_text or "")[:160])
            if nearby and nearby not in ("resume", "generic"):
                obs.event(
                    "file.slot_from_section",
                    label=field.label, used=nearby,
                )
                slot = nearby

        if slot in ("", "generic") and self._document_category_list_offers_cv(field):
            # ONE INPUT, A LIST OF DOCUMENT KINDS BESIDE IT: the CV goes first.
            # hr-manager's only real upload is "Select File" next to a
            # <select> of CV / Cover letter / Picture / Other documents; read
            # as generic, the CV was never attached.
            slot = "resume"

        page_slot = self._page_document_slot()
        if page_slot in ("", "resume") or page_slot == slot:
            return slot
        resolved = self._control_own_document_slot(field) or page_slot
        if resolved != slot:
            obs.event(
                "file.slot_overridden",
                label=field.label,
                detected=slot,
                page=page_slot,
                used=resolved,
            )
        return resolved

    def _document_row_category(self, field: DetectedField) -> str | None:
        """The document kind of the uploaded file named in this select's row."""
        options = [str(o) for o in list(field.options or []) if str(o).strip()]
        norm = {o: normalize_text(o) for o in options}
        cv_rows = [o for o, n in norm.items() if re.search(r"\b(lebenslauf|resume|cv|curriculum|ozgecmis)\b", n)]
        letter_rows = [o for o, n in norm.items() if re.search(r"\b(anschreiben|cover letter|motivation\w*|lettre)\b", n)]
        if not cv_rows or not letter_rows or not field.key:
            return None
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            row_text = str(target.evaluate(
                """el => { const row = el.closest('tr,[role="row"],li');
                  return row && !row.querySelector('input[type=file]') ? (row.innerText || '') : ''; }"""
            ) or "") if target.count() else ""
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_document_row_category")
            return None
        if not row_text:
            return None
        compact = lambda value: re.sub(r"[^a-z0-9]", "", normalize_text(value))
        row = compact(row_text)
        resume = Path(str(self.files.resume)).stem if getattr(self.files, "resume", None) else ""
        cover = getattr(self.files, "cover_letter_file", None)
        cover_stem = Path(str(cover)).stem if cover else ""
        if cover_stem and compact(cover_stem)[:18] and compact(cover_stem)[:18] in row:
            return letter_rows[0]
        if resume and compact(resume)[:18] and compact(resume)[:18] in row:
            return cv_rows[0]
        return None

    def _is_document_category_select(self, field: DetectedField) -> bool:
        """A <select> of document kinds sitting beside an upload input."""
        options = [normalize_text(str(o)) for o in list(field.options or [])]
        kinds = [o for o in options if re.search(
            r"\b(cv|resume|cover letter|letter|documents?|picture|photo|diploma|certificates?)\b", o
        )]
        if len(kinds) < 2 or not field.key:
            return False
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            return bool(target.count() and target.evaluate(
                """el => { let box = el.parentElement;
                  for (let d = 0; box && d < 3; d += 1, box = box.parentElement) {
                    if (box.querySelector('input[type="file"]')) return true;
                  }
                  return false; }"""
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_is_document_category_select")
            return False

    def _upload_cover_by_category(self) -> bool:
        """File the cover letter through the input whose type list offers it.

        hr-manager posts the page back on every upload, so the input and its
        list are found again after the CV, the list is set to "Cover letter"
        and the letter is chosen; the page's own document table is the proof.
        """
        cover = getattr(self.files, "cover_letter_file", None)
        if not cover:
            return False
        document = self._pdf_twin(cover)
        if not document.exists():
            return False
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=15_000)
            self.page.wait_for_timeout(800)
            if document.name in str(self.page.evaluate("() => document.body.innerText") or ""):
                return True
            chosen = self.page.evaluate(
                r"""
                () => {
                  const norm = v => String(v || '').toLowerCase().replace(/\s+/g, ' ').trim();
                  for (const input of document.querySelectorAll('input[type="file"]')) {
                    let box = input.parentElement, select = null;
                    for (let d = 0; box && d < 3 && !select; d += 1, box = box.parentElement) {
                      const lists = [...box.querySelectorAll('select')];
                      if (lists.length === 1) select = lists[0];
                    }
                    if (!select) continue;
                    const hit = [...select.options].find(o => /^(cover letter|covering letter|motivation letter|application letter|ans(o|ø)gning|anschreiben|motivatiebrief|sollicitatiebrief|lettre de motivation)\b/.test(norm(o.text)));
                    if (!hit) continue;
                    select.value = hit.value;
                    select.dispatchEvent(new Event('change', {bubbles: true}));
                    input.setAttribute('data-eaa-cover-category', '1');
                    return hit.text;
                  }
                  return '';
                }
                """
            )
            if not chosen:
                return False
            self._scope.locator('[data-eaa-cover-category="1"]').first.set_input_files(str(document))
            self.page.wait_for_load_state("domcontentloaded", timeout=15_000)
            self.page.wait_for_timeout(1_500)
            filed = document.name in str(self.page.evaluate("() => document.body.innerText") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_cover_by_category")
            return False
        print(f"      [DOCUMENTS-FIRST] belge türü '{chosen}' ile ön yazı: {document.name} ({'listede' if filed else 'liste doğrulanamadı'})")
        obs.event("file.cover_by_category", filed=bool(filed), name=document.name)
        if filed:
            self._file_upload_receipts["cover"] = document.name
        self._invalidate_dom_generation("cover letter by category")
        return bool(filed)

    def _document_category_list_offers_cv(self, field: DetectedField) -> bool:
        """Does a document-type <select> next to this input list the CV?"""
        if not field.key:
            return False
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return False
            return bool(target.evaluate(
                r"""
                el => {
                  const norm = v => String(v || '').toLowerCase().replace(/\s+/g, ' ').trim();
                  let box = el.parentElement, select = null;
                  for (let d = 0; box && d < 3 && !select; d += 1, box = box.parentElement) {
                    const lists = [...box.querySelectorAll('select')];
                    if (lists.length === 1) select = lists[0];
                  }
                  if (!select) return false;
                  const rows = [...select.options].map(o => norm(o.text));
                  const kinds = rows.filter(t => /\b(cv|resume|cover|letter|document|picture|photo|diploma|certificate)\b/.test(t));
                  return kinds.length >= 2 && rows.some(t => /^(cv|resume|curriculum vitae|lebenslauf)\b/.test(t));
                }
                """
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_document_category_list_offers_cv")
            return False

    @staticmethod
    def _file_slot_from_label(field: DetectedField) -> str:
        """Classify upload controls without conflating Photo/CV ``Add File``.

        Strong own-label semantics still win. If the control label is generic,
        use the nearest extracted context so two identical ``Add File`` buttons
        in Photo and CV sections receive different application-session receipts.
        """
        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:600])
        def contains(text: str, tokens: tuple[str, ...]) -> bool:
            for token in tokens:
                if token == "cv":
                    if re.search(r"(^|\s)cv($|\s)", text):
                        return True
                elif token in text:
                    return True
            return False

        resume_tokens = (
            "resume", "curriculum vitae", "lebenslauf", "upload cv", "upload your cv",
            "upload resume", "upload your resume", "resume/cv", "cv upload", "cv",
            # The dossier slot (Rohde & Schwarz "Application folder" beside
            # "Other documents"): the CV is what goes in it.
            "application folder", "bewerbungsmappe",
        )
        cover_tokens = (
            "cover letter", "motivation letter", "anschreiben", "motivationsschreiben", "bewerbungsschreiben", "sollicitatiebrief", "covering letter",
            "lettre de motivation", "lettera di presentazione", "carta de presentacion",
            "motivatiebrief", "personligt brev",
        )
        attachment_tokens = (
            "additional file", "additional files", "attachment", "attachments",
            # Kuehne+Nagel (Phenom): "Additional Documents" over a bare
            # "Select File to Upload"; the letter was never attached.
            "additional document", "additional documents",
            "supporting document", "supporting documents", "other document",
            "other documents", "optional document", "application document",
            "application documents",
        )
        # SmartRecruiters labels its avatar control "Upload profile image",
        # which contains none of the words this list used to know, so the
        # control fell through to generic, was optional, and the photo was
        # never uploaded. "image" and "picture" are only trusted next to a
        # profile word: "upload an image of your certificate" is a certificate.
        photo_tokens = (
            "photo", "foto", "fotograf", "fotoğraf", "profile picture",
            "profile photo", "profile image", "profilbild", "profile pic",
            "headshot", "portrait", "passport photo", "candidate photo",
            "avatar", "vesikalik", "vesikalık", "photo de profil",
            "foto de perfil", "foto del perfil", "profielfoto",
        )
        # A WORK REFERENCE IS ANSWERED WITH THE APPLICANT'S OWN STATEMENT.
        #
        # Personio (Recipharm) makes "Arbeitszeugnis*" mandatory. Turkish
        # employers issue no German-style Zeugnis, so the profile carries a
        # signed note listing the positions and offering proof on request
        # (personal.reference_file). Diplomas and transcripts stay blocked:
        # "Hochschulzeugnis" is a record, which is why bare "zeugnis" is not
        # here and "zeugnisse" only counts as a whole word.
        reference_tokens = (
            "arbeitszeugnis", "dienstzeugnis", "zwischenzeugnis",
            "praktikumszeugnis", "referenzschreiben", "empfehlungsschreiben",
            "reference letter", "letter of reference", "letters of reference",
            "work reference", "employment reference", "employment certificate",
            "certificate of employment", "work certificate",
            "employment verification", "recommendation letter",
            "letter of recommendation", "referans mektubu", "calisma belgesi",
            "çalışma belgesi",
        )
        reference_words = re.compile(r"\b(zeugnisse|referenzen|references)\b")

        def references(text: str) -> bool:
            return contains(text, reference_tokens) or bool(reference_words.search(text))

        blocked_tokens = (
            "certificate", "certificat", "reference", "referenz", "diploma",
            "transcript", "portfolio sample", "zeugnis",
            # A work sample, not the CV (Webbing/Comeet "Portfolio" got the CV).
            "portfolio", "work sample", "work samples", "arbeitsprobe",
        )

        # A video recorder's input is not a document slot. hr-manager's
        # recorder hides three nameless file inputs (accept=video/*); named
        # "CV / Resume" by the fallback they took 61 refused CV uploads.
        if re.search(r"(^|\s)(video|videos|recording|camcorder|webcam)(\s|$)", label):
            return "blocked"
        # BOTH WORDS: THE SLOT'S NAME COMES FIRST. SuccessFactors (Hiab):
        # "Cover Letter -- Complement your resume with a cover letter ..." took
        # the CV because "resume" was checked first (2026-11-17).
        # ONE SLOT FOR BOTH ("Upload a cover letter and resume/CV", UCalgary
        # Talemetry) takes the CV: it is the document the slot cannot lack;
        # the letter went in alone (2026-12-21).
        if re.search(r"(cover(?:ing)? letter|motivation letter|anschreiben)\s*(?:and|&|/|\+|und|ve)\s*(?:your\s+)?(resume|cv|curriculum vitae|lebenslauf)"
                     r"|(resume|cv|curriculum vitae|lebenslauf)\s*(?:and|&|/|\+|und|ve)\s*(?:your\s+|a\s+)?(cover(?:ing)? letter|motivation letter|anschreiben)", label):
            return "resume"
        if contains(label, resume_tokens) and contains(label, cover_tokens):
            def first(tokens: tuple[str, ...]) -> int:
                spots = [m.start() for t in tokens for m in re.finditer(
                    r"(?:^|(?<=\s))cv(?=\s|$)" if t == "cv" else re.escape(t), label)]
                return min(spots) if spots else 10**6
            return "cover" if first(cover_tokens) < first(resume_tokens) else "resume"
        if contains(label, resume_tokens):
            return "resume"
        if contains(label, cover_tokens):
            return "cover"
        if contains(label, attachment_tokens):
            # "Supporting Documents (Education Certificate)" (emply, Blue
            # Water) names the document it wants; the cover letter went in.
            if re.search(r"\b(certificates?|diplomas?|transcripts?|degree certificate|zeugnis)\b", label) \
                    and not references(label):
                return "blocked"
            return "attachment"
        if contains(label, photo_tokens):
            return "photo"
        if references(label):
            return "reference"
        if contains(label, blocked_tokens):
            return "blocked"

        # A LABEL THAT ONLY SAYS "UPLOAD" NAMES NO DOCUMENT.
        #
        # This was a list of exact phrases, so a button missed it by one word
        # and its section was never read: retarus (Cornerstone) labels the
        # optional "Upload Cover Letter" button "Upload Document" and the
        # letter was never attached, and Personio's "Datei hinzufügen" has the
        # same shape. Generic is a SHAPE -- every word is an upload verb or a
        # word for "file" -- not a phrase somebody remembered to add.
        generic_label = _is_generic_upload_label(label)
        if generic_label:
            # Broad containers can contain Photo + Resume + Cover controls at
            # once. Multiple semantic hits are ambiguity evidence, not a reason
            # to pick whichever keyword happens to be checked first.
            # THE NEAREST BLOCK FIRST. Context joins the blocks above the
            # control with " | ", nearest last. Skeeled's three "Add File"
            # buttons sit under Photo, CV and Cover letter; the CV's context
            # still held "Photo", two slots matched, and neither the CV nor
            # the letter was ever uploaded.
            blocks = [b for b in str(field.context_text or "").split(" | ") if b.strip()]
            readings = ([normalize_text(blocks[-1])] if len(blocks) > 1 else []) + [context]
            for text in readings:
                hits = {
                    slot for slot, tokens in (
                        ("resume", resume_tokens), ("cover", cover_tokens),
                        ("attachment", attachment_tokens), ("photo", photo_tokens),
                        ("blocked", blocked_tokens),
                    ) if contains(text, tokens)
                }
                if references(text):
                    hits.add("reference")
                    hits.discard("blocked")
                if len(hits) == 1:
                    return next(iter(hits))
        return "generic"

    #: One browser trip for every upload slot on the page. Asked one slot at
    #: a time, persisted-file evidence cost a round trip per file input on
    #: EVERY extraction -- eight inputs on an Umantis form, re-read after each
    #: of its 22 answers -- and read the whole page text again for each.
    _FILE_EVIDENCE_JS = r"""
                (items) => {
                    const NS=window.__EAA;
                    const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                    let cachedBody=null;
                    const bodyText=()=> cachedBody===null
                        ? (cachedBody=clean(NS.deepTextOf(document.body, 120000))) : cachedBody;
                    const one=({key, filename}) => {
                    // THE RECEIPT IS RENDERED IN A SHADOW ROOT.
                    //
                    // This read used document.querySelector, parentElement and
                    // document.body.innerText -- none of which cross a shadow
                    // boundary. On SmartRecruiters the CV was attached and its
                    // name was on screen under Resume, while this answered
                    // "no file", so the required upload counted as unanswered
                    // and blocked Next on a finished application.
                    const NS=window.__EAA;
                    const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                    const wanted=clean(filename);
                    const node=NS.deepQueryAll(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`)[0] || null;
                    if(node?.files?.length){
                        return [...node.files].some(file=>clean(file.name)===wanted);
                    }
                    // A long name is shown shortened, as ONE token:
                    // rexx prints "Candidate_CL_Sy...re.pdf" in the slot.
                    const dotAt=wanted.lastIndexOf('.');
                    const stemOf=dotAt>0 ? wanted.slice(0,dotAt) : wanted;
                    const extOf=dotAt>0 ? wanted.slice(dotAt) : '';
                    const esc=v=>v.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
                    const shortened=stemOf.length>=12
                        ? new RegExp(esc(stemOf.slice(0,8))+'[^\\s]{0,60}?'+esc(stemOf.slice(-2))+esc(extOf))
                        : null;
                    let current=node;
                    // Nine boxes up: Phenom lists the attached file beside the
                    // picker, seven levels above the input (Roche).
                    for(let depth=0; current && depth<9; depth++){
                        // A box holding another slot's input shows THAT
                        // slot's file: rexx's "Other attachments" cover
                        // letter read as the empty cover slot's upload.
                        if(depth && node && current.querySelectorAll
                           && [...current.querySelectorAll('input[type="file"]')].some(other=>other!==node)) break;
                        const own=clean(NS.deepTextOf(current, 4000));
                        if(own.includes(wanted)) return true;
                        if(shortened && /\.\.\.|…/.test(own) && shortened.test(own)) return true;
                        const root=current.getRootNode?.();
                        current=current.parentElement
                            || ((root && root.nodeType===11) ? root.host : null);
                    }
                    // Global filename evidence is only safe when the page has a
                    // single file input. With several Resume/Cover/Additional
                    // controls, a filename rendered for one slot must not mark
                    // every other blank control as answered.
                    const fileControls=NS.deepQueryAll('input[type="file"]');
                    if(fileControls.length > 1 && node) return false;
                    const body=bodyText();
                    if(body.includes(wanted)) return true;
                    const dot=wanted.lastIndexOf('.');
                    const stem=dot>0 ? wanted.slice(0,dot) : wanted;
                    const ext=dot>0 ? wanted.slice(dot) : '';
                    if(stem.length>=12){
                        const prefix=stem.slice(0,7);
                        const suffix=stem.slice(-7);
                        if(body.includes(prefix) && body.includes(suffix)
                           && (!ext || body.includes(ext))) return true;
                    }
                    return false;
                };
                    return items.map(item => { try { return one(item); } catch (e) { return false; } });
                }
                """

    def _file_evidence_present_many(
        self, pairs: list[tuple[DetectedField, str | Path]],
    ) -> list[bool]:
        """Persisted-upload evidence for several slots in one evaluation."""
        items = [
            {"key": str(field.key or ""), "filename": Path(str(answer)).name.strip()}
            for field, answer in pairs
        ]
        if not items:
            return []
        try:
            found = eval_deep(self._scope, self._FILE_EVIDENCE_JS, items, default=None)
        except Exception:
            found = None
        if not isinstance(found, list) or len(found) != len(items):
            return [False] * len(items)
        result = [bool(value) and bool(item["filename"]) for value, item in zip(found, items)]
        consumed = getattr(self, "_consumed_upload_controls", {})
        for index, ((field, _answer), ok) in enumerate(zip(pairs, result)):
            name = items[index]["filename"]
            if ok or not name or name not in consumed.values():
                continue
            identity = self._upload_control_identity(
                self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            )
            if identity and consumed.get(identity) == name and (
                self._resume_upload_persisted_anywhere(name)
            ):
                result[index] = True
        return result

    @staticmethod
    def _upload_control_identity(target: Locator) -> str:
        try:
            return str(target.evaluate(
                "el => el.getAttribute('name') || el.id || ''", timeout=800
            ) or "") if target.count() else ""
        except Exception:  # noqa: BLE001 - a vanished control has no identity
            return ""

    def _note_consumed_upload(self, target: Locator, path: Path) -> None:
        # A CV PARSER TAKES THE FILE AND KEEPS NOTHING. rexx's "CV-Upload"
        # empties its input at once, parses for ~5 s, then fills the names
        # and drops the CV into the first attachment slot. Its own control
        # never shows a file, so it read as not uploaded and every pass
        # uploaded again -- re-parsing over the answers each time. The
        # control the engine fed and the page emptied is remembered; it
        # counts as answered once the file is on the page.
        fed = self._upload_control_identity(target)
        if fed:
            if not isinstance(getattr(self, "_upload_feeds", None), dict):
                self._upload_feeds = {}
            self._upload_feeds[fed] = self._upload_feeds.get(fed, 0) + 1
        try:
            self.page.wait_for_timeout(150)
            if not target.count():
                return  # the widget replaced its input (Greenhouse); 3 timeouts were spent on it
            kept = int(target.evaluate("el => (el.files || []).length", timeout=800) or 0)
        except Exception:  # noqa: BLE001
            return
        if kept:
            self._end_upload_watch()
            self._press_upload_commit(target)
            return
        identity = self._upload_control_identity(target)
        if identity:
            self._consumed_upload_controls[identity] = path.name

    def _press_upload_commit(self, target: Locator) -> None:
        """Press the file control's own "Add" when choosing a file is not enough.

        Talentsoft (ASP.NET): file input + "Lägg till" submit in one block;
        the file is attached only by that postback. "Fortsätt" was pressed
        with the file merely chosen, the postback dropped it, three times.
        Only a button inside the block that holds this one file input.
        """
        try:
            marked = target.evaluate(r"""el => {
              const add = /^(add|attach|upload|add file|attach file|upload file|lägg till|ladda upp|bifoga|hinzufügen|hochladen|anhängen|ajouter|joindre|télécharger|toevoegen|uploaden|aggiungi|allega|carica|añadir|adjuntar|subir|adicionar|anexar|dodaj|załącz|ekle|yükle|tilføj|vedhæft|legg til|last opp|lisää)$/i;
              document.querySelectorAll('[data-eaa-upload-commit]').forEach(n => n.removeAttribute('data-eaa-upload-commit'));
              let box = el.parentElement;
              for (let d = 0; box && d < 5; d++, box = box.parentElement) {
                if (box.querySelectorAll('input[type=file]').length > 1) return false;
                const hits = [...box.querySelectorAll('button,input[type=submit],input[type=button],a[onclick],a[role=button],[role=button]')].filter(b => {
                  const r = b.getBoundingClientRect();
                  const t = String(b.innerText || b.value || '').replace(/\s+/g, ' ').trim();
                  return !b.disabled && r.width > 2 && r.height > 2 && add.test(t);
                });
                if (hits.length === 1) { hits[0].setAttribute('data-eaa-upload-commit', '1'); return true; }
                if (hits.length > 1) return false;
              }
              return false;
            }""", timeout=1_500)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_press_upload_commit.scan")
            return
        if not marked:
            return
        print("      [UPLOAD] dosya kontrolünün kendi 'ekle' düğmesine basılıyor")
        try:
            self.page.locator('[data-eaa-upload-commit="1"]').first.click(timeout=5_000)
            self.page.wait_for_load_state("domcontentloaded", timeout=15_000)
            self.page.wait_for_timeout(1_200)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_press_upload_commit.click")
        self._invalidate_dom_generation("upload commit")

    def _begin_upload_watch(self) -> None:
        """Count the page's XHR/fetch from the moment a file is handed over."""
        self._end_upload_watch()
        watch = {"inflight": set(), "n": 0}

        def started(request) -> None:
            if request.resource_type in {"xhr", "fetch"}:
                watch["inflight"].add(request)
                watch["n"] += 1

        def ended(request) -> None:
            watch["inflight"].discard(request)

        watch["handlers"] = (("request", started), ("requestfinished", ended), ("requestfailed", ended))
        for event, handler in watch["handlers"]:
            self.page.on(event, handler)
        self._upload_watch = watch

    def _end_upload_watch(self) -> None:
        watch = getattr(self, "_upload_watch", None)
        self._upload_watch = None
        for event, handler in (watch or {}).get("handlers", ()):
            try:
                self.page.remove_listener(event, handler)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_end_upload_watch")

    def _await_parsed_upload(self, timeout_ms: int = 12_000) -> None:
        """Wait for the page's own requests about a consumed upload to end.

        The parse is silent on the page for ~5 s (rexx), so DOM quiet proves
        nothing; the XHR carrying the file is still open.
        """
        watch = getattr(self, "_upload_watch", None)
        if not watch:
            return
        try:
            waited, quiet = 0, 0
            while waited < timeout_ms:
                self.page.wait_for_timeout(200)
                waited += 200
                quiet = quiet + 200 if not watch["inflight"] else 0
                # Nothing started within 1.5 s: the upload was synchronous.
                if not watch["n"] and waited >= 1_500:
                    break
                if watch["n"] and quiet >= 600:
                    break
        finally:
            self._end_upload_watch()

    def _file_evidence_present(self, field: DetectedField, answer: str | Path) -> bool:
        """Detect a persisted upload even when the native file input is cleared."""
        if not Path(str(answer)).name.strip():
            return False
        return self._file_evidence_present_many([(field, answer)])[0]

    def _apply_persisted_file_evidence(
        self,
        fields: list[DetectedField],
    ) -> list[DetectedField]:
        """Treat an upload slot as answered when its intended filename is visible."""
        pairs: list[tuple[DetectedField, str]] = []
        for field in fields:
            if field.kind != "file" or field.answered:
                continue
            try:
                answer = self._file_answer(field)
            except Exception:
                answer = None
            if answer:
                pairs.append((field, str(answer)))
        for (field, answer), present in zip(pairs, self._file_evidence_present_many(pairs)):
            if present or self._file_receipt_accepted(field, answer):
                field.value = Path(str(answer)).name
                field.valid = True
                field.error = ""
        return fields

    def _profile_photo_path(self) -> Path | None:
        return self._profile_file("photo_file")

    def _profile_file(self, key: str) -> Path | None:
        raw = str(self.answer_engine.profile.personal.get(key) or "").strip()
        if not raw:
            return None
        path = Path(raw)
        if not path.is_absolute():
            path = self.answer_engine.profile.config.project_root / path
        return path if path.exists() else None

    def _only_upload_on_page(self) -> bool:
        """Exactly one file input in the composed tree of the current scope."""
        count = eval_deep(
            self._scope, "() => window.__EAA.deepQueryAll('input[type=\"file\"]').length",
            default=0,
        )
        try:
            return int(count or 0) == 1
        except (TypeError, ValueError):
            return False

    def _letter_through_category_input(self, fields: list[DetectedField]) -> int:
        """One file box, a "document type" list: the letter goes in second.

        hr-manager (Weibel) takes every document through one input whose
        category <select> says what the file is. The CV went in as "CV"; the
        page listed "Cover letter" as required, nothing ever uploaded it, and
        "Send application" answered "Please upload all required documents"
        three times.
        """
        letter_path = getattr(self.files, "cover_letter_file", None)
        if not letter_path:
            return 0
        letter = self._pdf_twin(Path(str(letter_path)))
        names = {letter.name.casefold(), Path(str(letter_path)).name.casefold()}
        for field in fields:
            if field.kind != "file":
                continue
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            try:
                state = target.evaluate(
                    r"""(el) => {
                      let box = el.parentElement, select = null;
                      for (let d = 0; box && d < 3 && !select; d += 1, box = box.parentElement) {
                        const lists = [...box.querySelectorAll('select')];
                        if (lists.length === 1) select = lists[0];
                      }
                      if (!select) return null;
                      const norm = v => String(v || '').toLowerCase().trim();
                      const row = [...select.options].find(o => /cover|motivation|anschreiben|application letter|s.knadsbrev|ans.gning/.test(norm(o.text)));
                      const cv = [...select.options].some(o => /\b(cv|resume|curriculum)\b/.test(norm(o.text)));
                      return row && cv ? {value: row.value, text: row.text, page: document.body.innerText.toLowerCase()} : null;
                    }"""
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_letter_through_category_input.probe")
                continue
            if not state or any(name in str(state.get("page") or "") for name in names):
                continue
            try:
                target.evaluate(
                    r"""(el, value) => {
                      let box = el.parentElement, select = null;
                      for (let d = 0; box && d < 3 && !select; d += 1, box = box.parentElement) {
                        const lists = [...box.querySelectorAll('select')];
                        if (lists.length === 1) select = lists[0];
                      }
                      select.value = value;
                      select.dispatchEvent(new Event('input', {bubbles: true}));
                      select.dispatchEvent(new Event('change', {bubbles: true}));
                    }""",
                    state.get("value"),
                )
                target.set_input_files(str(letter), timeout=5_000)
                for _ in range(40):
                    self.page.wait_for_timeout(250)
                    shown = str(self._scope.evaluate("() => document.body.innerText.toLowerCase()") or "")
                    if any(name in shown for name in names):
                        break
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_letter_through_category_input.upload")
                continue
            self._invalidate_dom_generation("letter uploaded through category input")
            print(f"      [DOCUMENTS-FIRST] {state.get('text')}: {letter.name}")
            obs.event("file.letter_through_category", category=str(state.get("text") or "")[:60])
            return 1
        return 0

    def _free_cover_slot_holding_resume(self) -> int:
        """The cover-letter slot shows the CV: delete it there, attach the letter.

        A CV parser writes the CV into the first attachment slot it finds
        (rexx: "Covering Letter or Complete File" got Candidate_CV.pdf, the
        letter went to "Other attachments", and the employer received the CV
        twice and no letter where it was asked for). Once a file sits in a
        slot its input is hidden, so no field pass ever reaches it again. The
        slot's own delete control frees it; nothing outside the slot is
        touched.
        """
        letter_path = getattr(self.files, "cover_letter_file", None)
        resume_path = getattr(self.files, "resume", None)
        if not letter_path or not resume_path:
            return 0
        letter, resume = Path(str(letter_path)), Path(str(resume_path))
        resume_names = {resume.name.casefold(), resume.with_suffix(".pdf").name.casefold()}
        letter_names = {letter.name.casefold(), letter.with_suffix(".pdf").name.casefold()}
        try:
            slots = list(self._scope.evaluate(_SLOT_FILES_JS) or [])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_free_cover_slot_holding_resume.scan")
            return 0
        freed = 0
        for slot in slots:
            shown = {str(name).casefold() for name in slot.get("files") or []}
            if (
                not slot.get("del")
                or self._document_slot_in(str(slot.get("name") or "")) != "cover"
                or not shown & resume_names
                or shown & letter_names
            ):
                continue
            index = str(slot.get("index"))
            try:
                self.page.once("dialog", lambda dialog: dialog.accept())
                self._scope.locator(f'[data-eaa-slot-delete="{index}"]').first.click(timeout=3_000)
                control = self._scope.locator(f'[data-eaa-slot-input="{index}"]').first
                for _ in range(20):
                    self.page.wait_for_timeout(250)
                    now = [s for s in (self._scope.evaluate(_SLOT_FILES_JS) or [])
                           if str(s.get("name") or "") == str(slot.get("name") or "")]
                    if now and not {str(n).casefold() for n in now[0].get("files") or []} & resume_names:
                        index = str(now[0].get("index"))
                        control = self._scope.locator(f'[data-eaa-slot-input="{index}"]').first
                        break
                accept = str(control.get_attribute("accept") or "")
                # The PDF when there is one: the same letter went into the
                # other slot as PDF, and a recruiter opens a PDF anywhere.
                twin = self._pdf_twin(letter)
                document = twin if twin.exists() else letter
                if accept and not self._file_allowed_by_accept(document, accept):
                    document = twin
                control.set_input_files(str(document), timeout=3_000)
                for _ in range(40):
                    self.page.wait_for_timeout(250)
                    now = [s for s in (self._scope.evaluate(_SLOT_FILES_JS) or [])
                           if str(s.get("name") or "") == str(slot.get("name") or "")]
                    if now and {str(n).casefold() for n in now[0].get("files") or []} & letter_names:
                        break
                freed += 1
                self._invalidate_dom_generation("cover slot freed from CV")
                print(f"      [DOCUMENTS-FIRST] {str(slot.get('name'))[:50]}: CV kaldırıldı, {document.name} yüklendi")
                obs.event("file.cover_slot_freed", label=str(slot.get("name") or "")[:120])
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_free_cover_slot_holding_resume")
        return freed

    def _file_answer(self, field: DetectedField) -> str | None:
        """Choose the correct artifact for one upload control.

        The field's OWN label wins over surrounding section text.  Several ATS
        pages place Resume, Additional files and Cover letter in the same large
        container; concatenating that context previously caused an explicit
        "Upload CV" control to receive a cover-letter document.
        """
        if field.kind != "file":
            return None

        slot = self._file_slot(field)

        # Slot classification is conflict-aware: a generic Browse button inside
        # a large Photo+Resume wrapper remains generic instead of inheriting CV.
        chosen: Path | None = None
        if slot == "resume":
            chosen = Path(str(self.files.resume))
        elif slot == "cover":
            chosen = Path(str(self.files.cover_letter_file)) if self.files.cover_letter_file else None
        elif slot == "photo":
            photo = self._profile_photo_path()
            chosen = Path(str(photo)) if photo else None
        elif slot == "reference":
            # Only where the form insists: an optional Zeugnis slot is left
            # empty rather than filled with a note saying there is none.
            reference = self._profile_file("reference_file") if field.required else None
            chosen = Path(str(reference)) if reference else None
        elif slot == "blocked":
            chosen = None
        elif slot == "attachment":
            letter = Path(str(self.files.cover_letter_file)) if self.files.cover_letter_file else None
            # The letter already sits in its own slot (Paylocity: "Upload
            # Cover Letter" above "Upload Additional Files"): a second copy in
            # the optional extras slot is noise to the recruiter.
            if letter and not field.required and (
                self._resume_upload_persisted_anywhere(letter.name)
                or self._resume_upload_persisted_anywhere(letter.with_suffix(".pdf").name)
            ):
                letter = None
            if letter:
                chosen = letter
            elif field.required:
                chosen = Path(str(self.files.resume))
        elif field.required or self._only_upload_on_page():
            # A completely generic required file input is most likely the
            # primary application document. Optional generic controls are left
            # alone rather than spraying files into arbitrary attachment slots
            # -- unless it is the page's ONLY upload: Amadeus Fire's single
            # "Datei hochladen" (no required mark; "Bitte laden Sie Ihren
            # Lebenslauf hoch" beside it) got nothing, and the form sat unsent.
            resume = Path(str(self.files.resume))
            if field.required or not self._resume_upload_persisted_anywhere(resume.name):
                chosen = resume

        # A REQUIRED SLOT THE PROFILE HAS NO DOCUMENT FOR TAKES THE CV.
        # Surecomp's required "Website / Portfolio" upload stopped the whole
        # application; the CV is the applicant's portfolio of record.
        if chosen is None and field.required and slot not in {"photo", "blocked"}:
            chosen = Path(str(self.files.resume))
        if chosen is None:
            return None
        acceptable = self._document_in_accepted_format(chosen, field)
        return str(acceptable) if acceptable else None

    @staticmethod
    def _pdf_twin(document) -> Path:
        """The PDF saved beside a Word letter, when there is one.

        Some sites take a cover letter only as PDF without saying so in
        ``accept``; the upload is refused after the fact. The letters are kept
        in assets/cover_letters as both .docx (text for pasting) and a
        Word-exported .pdf, and the PDF is what gets uploaded.
        """
        path = Path(str(document))
        if path.suffix.casefold() in {".docx", ".doc", ".odt", ".rtf"}:
            twin = path.with_suffix(".pdf")
            if twin.is_file():
                return twin
        return path

    def _document_in_accepted_format(
        self, document: Path, field: DetectedField
    ) -> Path | None:
        """The same document in a shape this upload control will take.

        join.com's cover-letter dropzone declares ``accept=".pdf"`` and the
        applicant's letters ship as ``.docx``, so the upload was refused, the
        operation deferred, and two applications went to two employers with no
        cover letter at all. The letter's text is readable without any
        dependency, and a PDF carrying that text is the same document -- so
        render one rather than sending nothing.

        The decision happens HERE, while the answer is being chosen, so the
        upload receipt, the operation key and the file actually sent all name
        the same file. Deciding it at the point of upload would leave the
        verification pass hunting the page for a filename it never sent.
        """
        document = self._pdf_twin(document)
        accept = str(field.accept or "").casefold().strip()
        # An accept list that names no type ("." on Levi9's required
        # "Additional files") restricts nothing; read literally it refused every
        # document and the required slot stopped the application (2026-11-17).
        if not re.search(r"[a-z0-9*]", accept):
            accept = ""
        if not accept or self._file_allowed_by_accept(document, accept):
            return document
        # Only PDF is worth synthesising: it is the one format every ATS takes
        # and the one this renderer can produce faithfully.
        if not self._file_allowed_by_accept(Path("letter.pdf"), accept):
            refused = getattr(self, "_upload_format_refused", None)
            if not isinstance(refused, set):
                refused = set()
                self._upload_format_refused = refused
            refusal = (str(field.key or ""), accept)
            if refusal in refused:
                return None
            refused.add(refusal)
            print(
                f"      [UPLOAD-FORMAT] {str(field.label)[:40]}: accept={accept} "
                f"kabul etmiyor, PDF de kabul edilmiyor -> dosya gonderilmedi"
            )
            obs.event(
                "file.format_unsupported",
                field=str(field.key or ""),
                label=str(field.label or "")[:120],
                accept=accept[:160],
                document=document.name,
                level="WARNING",
            )
            return None
        rendered = pdf_rendition(document)
        if rendered is None:
            return None
        print(
            f"      [UPLOAD-FORMAT] {document.name} -> {rendered.name} "
            f"(accept={accept})"
        )
        obs.event(
            "file.rendered_as_pdf",
            field=str(field.key or ""),
            label=str(field.label or "")[:120],
            accept=accept[:160],
            source=document.name,
            rendered=rendered.name,
        )
        return rendered

    def try_resume_upload_via_button(self) -> bool:
        """Handle lazy/custom Resume/CV upload widgets without unbounded crawling.

        V65 root fix: the previous implementation inspected up to 300 clickable
        nodes through Playwright and, for EACH one, read up to four ancestors with
        300ms calls. A busy career page could therefore spend minutes here after
        Page Supervisor had already said "application_form", making the process
        look frozen before [ORDERED] ever appeared.

        Candidate discovery now happens in ONE browser-side DOM pass per scope.
        Only a small tagged shortlist is crossed back into Playwright, and every
        chooser/click/upload wait is explicitly bounded.
        """
        self._check_cancelled()
        # Never go looking for a CV slot on a step that is asking for another
        # document. The scoring below reads up to six ancestors, and on a
        # dedicated cover-letter step those ancestors contain the finished
        # "CV / Resume" step from the progress bar.
        if self._page_document_slot() not in ("", "resume"):
            return False
        resume_name = Path(str(self.files.resume)).name
        if self._file_upload_receipts.get("resume", "").casefold() == resume_name.casefold():
            if "file:resume" not in self._logged_suppressed_operations:
                print(
                    "      ✓ Resume/CV: proactive upload already completed; "
                    "duplicate upload suppressed"
                )
                self._logged_suppressed_operations.add("file:resume")
            return True

        # THE SITE ALREADY HOLDS IT. isolved lists the saved draft's CV under
        # "Submitted Documents"; chosen again it turned Next into an "Upload
        # Files" that never ended (2026-12-27).
        if self._resume_upload_persisted_anywhere(self._pdf_twin(Path(str(self.files.resume))).name):
            self._save_upload_window(self._pdf_twin(Path(str(self.files.resume))).name)
            print("      ✓ Resume/CV: sayfada zaten kayıtlı; yeniden yüklenmiyor")
            self._file_upload_receipts["resume"] = resume_name
            return True

        # An input-less "+" card (SuccessFactors) is answered structurally in
        # about a second; the crawl below spent 5.7 s there and found nothing.
        if not self._native_file_input_present():
            resume = self._pdf_twin(Path(str(self.files.resume)))
            if resume.exists() and self._upload_through_attachment_card("resume", resume):
                self._file_upload_receipts["resume"] = resume.name
                return True

        scopes = [self.page, *[f for f in app_frames(self.page) if f is not self.page.main_frame]]
        for scope_index, scope in enumerate(scopes):
            self._check_cancelled()
            marker = f"data-eaa-resume-upload-v65-{scope_index}"
            root_marker = f"data-eaa-resume-root-v72-{scope_index}"
            try:
                count = int(scope.evaluate(
                    r"""
                    ({marker, rootMarker}) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden'
                          && r.width>18 && r.height>14
                          && !el.disabled && el.getAttribute('aria-disabled')!=='true';
                      };
                      const ownText=el=>clean([
                        el.innerText, el.textContent, el.value,
                        el.getAttribute('aria-label'), el.getAttribute('title')
                      ].filter(Boolean).join(' '));
                      const resumeRx=/\b(resume|cv|curriculum vitae)\b/i;
                      const actionRx=/\b(upload|choose|attach|add|browse|select|drop|drag)\b/i;
                      // A NAME.pdf, not "Allowed file types: .pdf,.docx" (QCS:
                      // the accept list read as an upload already done).
                      const fileRx=/[\w)\]-]\.(pdf|docx?|rtf)\b/i;
                      const foreignSlotRx=/\b(photo|foto|profile picture|profile photo|headshot|portrait|passport photo|cover letter|motivation letter|additional files?|supporting documents?|certificate|diploma|transcript)\b/i;
                      // AN UPLOAD CONTROL NEVER LEAVES THE PAGE. SmartRecruiters'
                      // only light-DOM link is the footer "Privacy Notice"
                      // (target=_blank); six ancestors up is the whole form,
                      // which says "Resume" and "Choose", so it scored as the CV
                      // button and was force-clicked -- a privacy tab opened
                      // instead of an upload, twice per attempt.
                      const legalRx=/(privacy|datenschutz|terms|cookie|policy|legal|imprint|impressum|disclaimer)/i;
                      // Taleo's progress bar: "Go to page: Attach Your Resume" with
                      // href="#" submits the flow and blanked the survey page
                      // (Raymond James, 2026-12-25).
                      const stepRx=/\b(go|return|back|jump) to (the )?(page|step|section)\b/i;
                      const leavesPage=el=>{
                        if(stepRx.test(ownText(el))) return true;
                        const href=clean(el.closest('a[href]')?.getAttribute('href'));
                        return !!href && !/^(#|javascript:)/i.test(href);
                      };
                      // The step names of that bar are no evidence for a control beside
                      // it: on a short page every button had "Attach Your Resume" above it.
                      // A CERTIFYING SENTENCE IS NOT AN UPLOAD SLOT. "I certify that all
                      // information ... or any attached document such as my resume, is true"
                      // named a CV and an attachment; every list and Back beside it was
                      // clicked and the site asked to discard the form (2026-12-27).
                      const said=t=>t.replace(/[^.?!*]*\b(?:certify|declare|acknowledge|understand|true and (?:correct|complete)|misrepresentation|false statement)\b[^.?!*]*/gi,' ');
                      const stepNames=[...document.querySelectorAll('a[title],a[aria-label],button[title],button[aria-label]')]
                        .filter(a=>stepRx.test(`${a.title||''} ${a.getAttribute('aria-label')||''}`))
                        .map(a=>clean(a.innerText)).filter(Boolean);
                      const withoutSteps=t=>stepNames.reduce((s,n)=>s.split(n).join(' '),t);
                      document.querySelectorAll(`[${marker}]`).forEach(el=>el.removeAttribute(marker));
                      document.querySelectorAll(`[${rootMarker}]`).forEach(el=>el.removeAttribute(rootMarker));
                      const nodes=[...document.querySelectorAll(
                        'button,[role="button"],a,label,[tabindex],input[type="button"]'
                      )].filter(visible);
                      const scored=[];
                      for(const el of nodes){
                        const own=ownText(el);
                        if(leavesPage(el) || legalRx.test(own) || el.getAttribute('aria-haspopup')==='listbox') continue;
                        let semanticRoot=null;
                        let semanticText='';
                        let cur=el;
                        for(let depth=0; cur && depth<6; depth++, cur=cur.parentElement){
                          const t=said(withoutSteps(clean(cur.innerText || cur.textContent || '')));
                          if(!t || t.length>=1000 || !resumeRx.test(t)) continue;
                          // The nearest bounded ancestor carrying Resume/CV is
                          // the only admissible semantic slot. If it also names
                          // Photo/Cover/another attachment, ownership is
                          // ambiguous and proactive upload must fail closed.
                          if(foreignSlotRx.test(t) && !resumeRx.test(own)) break;
                          semanticRoot=cur;
                          semanticText=t;
                          break;
                        }
                        if(!semanticRoot && resumeRx.test(own)){
                          semanticRoot=el.parentElement || el;
                          semanticText=own;
                        }
                        if(!semanticRoot) continue;
                        const combined=clean(own+' '+semanticText);
                        if(!resumeRx.test(combined)) continue;
                        if(!(actionRx.test(combined) || /^attach$/i.test(own))) continue;
                        // Already-rendered filename means this widget is done.
                        if(fileRx.test(semanticText)) continue;
                        let score=0;
                        if(resumeRx.test(own)) score+=80;
                        if(actionRx.test(own) || /^attach$/i.test(own)) score+=50;
                        if(resumeRx.test(semanticText)) score+=35;
                        if(/resume\s*\/\s*cv/i.test(semanticText)) score+=20;
                        const r=el.getBoundingClientRect();
                        score += Math.max(0, 20-Math.floor(Math.abs(r.top-innerHeight/2)/100));
                        scored.push({el,root:semanticRoot,score});
                      }
                      scored.sort((a,b)=>b.score-a.score);
                      scored.slice(0,8).forEach((item,i)=>{
                        item.el.setAttribute(marker,String(i));
                        item.root.setAttribute(rootMarker,String(i));
                      });
                      return Math.min(8, scored.length);
                    }
                    """,
                    {"marker": marker, "rootMarker": root_marker},
                ) or 0)
            except Exception:
                count = 0

            if count <= 0:
                continue

            candidates = scope.locator(f'[{marker}]')
            for index in range(min(count, 8)):
                self._check_cancelled()
                loc = candidates.nth(index)
                try:
                    if not loc.is_visible(timeout=180) or not loc.is_enabled(timeout=180):
                        continue
                except Exception:
                    continue

                # Primary path: clicking opens a native file chooser.
                try:
                    if self._import_provider_control(loc):
                        raise RuntimeError('import provider, not a file button')
                    # A FORCED CLICK DOES NOT SCROLL. Form.io's "browse" link sat
                    # 938 px above the viewport (QCS Staffing): "Element is outside
                    # of the viewport", no chooser, required CV never sent.
                    try:
                        loc.scroll_into_view_if_needed(timeout=1_500)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "try_resume_upload_via_button.scroll")
                    with self.page.expect_file_chooser(timeout=1_200) as info:
                        loc.click(force=True, timeout=900)
                    info.value.set_files(str(self.files.resume))
                    for _ in range(5):
                        self._check_cancelled()
                        self.page.wait_for_timeout(180)
                        if self._resume_upload_persisted_anywhere(resume_name):
                            self._file_upload_receipts["resume"] = resume_name
                            return True
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "try_resume_upload_via_button")

                # Secondary path: click reveals/activates a native file input.
                try:
                    loc.click(force=True, timeout=900)
                except Exception:
                    continue
                self.page.wait_for_timeout(120)
                try:
                    # Bind the revealed native input to THIS resume slot. The
                    # v65 fallback iterated every file input on the page, which
                    # could inject the CV into an earlier Photo control.
                    bound_attr = f"data-eaa-resume-input-v72-{scope_index}-{index}"
                    loc.evaluate(
                        r"""
                        (node, payload) => {
                          const root=node.closest(`[${payload.rootMarker}]`);
                          const input=root?.querySelector?.('input[type="file"]');
                          if(input) input.setAttribute(payload.boundAttr,'1');
                        }
                        """,
                        {"rootMarker": root_marker, "boundAttr": bound_attr},
                    )
                    inputs = scope.locator(f'input[type="file"][{bound_attr}]')
                    input_count = min(inputs.count(), 1)
                except Exception:
                    input_count = 0
                for j in range(input_count):
                    self._check_cancelled()
                    inp = inputs.nth(j)
                    try:
                        accept = str(inp.get_attribute("accept") or "")
                        if accept and not self._file_allowed_by_accept(self.files.resume, accept):
                            continue
                        inp.set_input_files(str(self.files.resume), timeout=1_000)
                        for _ in range(5):
                            self._check_cancelled()
                            self.page.wait_for_timeout(180)
                            if self._resume_upload_persisted_anywhere(resume_name):
                                self._file_upload_receipts["resume"] = resume_name
                                return True
                    except Exception:
                        continue
        return False
