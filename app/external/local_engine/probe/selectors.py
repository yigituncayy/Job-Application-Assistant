"""The selector strings every structural probe shares.

They were copied into eight scripts across three modules and had drifted: one
counted ``[role=radiogroup]`` and another did not, so the same page produced
two different field counts depending on which probe asked.  One definition, one
answer.
"""

from __future__ import annotations

#: Anything an applicant can type into, choose from or tick.
CONTROL_SELECTOR = (
    'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),'
    "textarea,select,"
    '[role="combobox"],[role="listbox"],[role="radiogroup"],'
    '[role="radio"],[role="checkbox"],[role="textbox"],'
    "[contenteditable=\"true\"]"
)

#: Anything that can be pressed.
ACTION_SELECTOR = (
    # An href-less <a class="btn"> is a button wired by script: wherewework.bg's
    # "Apply" (data-get-apply-form) was invisible to every scan. sapo.pt spells
    # it out: <a class="ink-button main-action">Candidate-se</a>, no href
    # (Noesis, application_entry_not_found; the supervisor chose "Autenticar").
    'button,a[href],a[class*="btn" i],a[class*="button" i],[role="button"],[onclick],'
    # Net-Connect (Vue): <a aria-disabled="false" class="... cursor-pointer">
    # Submit Application</a>, no href, no role, no "btn" (2026-12-20).
    # GoHire (Angular): <div class="btn primary-btn"><p>Submit</p></div>, no
    # role, no onclick; a finished form was left unsent (Phaistos, 2026-12-22).
    'div[class~="btn" i],span[class~="btn" i],'
    'a[aria-disabled]:not([href]),a[class*="cursor-pointer" i]:not([href]),'
    'input[type="button"],input[type="submit"],'
    # hibob's "Overview | Application" are href-less <a role="tab">; the
    # Application tab is the form. Only its label can make it a way in.
    '[role="tab"],'
    # UKG (UltiPro) "Apply now" is <ukg-button>: no role, no tabindex.
    'ukg-button,'
    # emply's "Apply with E-mail" card is <apply-with-email tabindex="0"
    # class="csa_jobapplyWith">: focusable, clickable, neither link nor button.
    '[tabindex="0"][class*="apply" i]'
)

#: Controls whose presence means "this is a real application", not a mailing
#: list box or a site search.  Kept as a JavaScript source fragment because it
#: is evaluated inside the page against ``__EAA.semantic(el)``.
STRONG_MARKER_RX = (
    r"/first.?name|last.?name|given.?name|fore.?name|family.?name|sur.?name|e.?mail"
    r"|phone|mobile|resume|curriculum|(?:^|[^a-z])cv(?:[^a-z]|$)"
    r"|cover.?letter|linkedin/"
)

#: Weaker but still application-shaped semantics.
MARKER_RX = (
    r"/first.?name|last.?name|given.?name|fore.?name|family.?name|sur.?name|e.?mail"
    r"|phone|mobile|city|postal|zip|address|resume|curriculum"
    r"|(?:^|[^a-z])cv(?:[^a-z]|$)|cover.?letter|linkedin|nationality|country"
    r"|sponsor|authorization|authorisation|salary|current.?company"
    r"|start.?date|notice.?period|referral|how did you hear/"
)
