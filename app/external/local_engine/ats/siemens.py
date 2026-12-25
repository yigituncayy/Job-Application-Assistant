from __future__ import annotations

import re

from .generic import GenericAdapter
from ..account_flow import AccountFlowManager
from ..dom_utils import find_clickable, safe_click
from ..exceptions import ManualCheckpoint
from ..models import SubmissionResult
from .... import obs


class SiemensAdapter(GenericAdapter):
    name = "siemens"
    success_patterns = re.compile(
        r"thank you for applying|application submitted|application received|"
        r"your application has been sent|thank you for your application",
        re.I,
    )

    def run(self) -> SubmissionResult:
        """Handle only Siemens' pre-application gates locally.

        Register/Profile/Global questions/Job-specific questions are a real
        multi-step application.  The former Siemens-only loop filled a page,
        looked for one button and bypassed GenericAdapter's required-field,
        post-click and submission-proof state machine.  That made the first
        profile page look like the whole application.  Enter the Siemens flow
        here, then hand ownership to the shared verified engine.
        """
        for step in range(1, 8):
            self.handle_cookie_banner()
            self.check_security()
            if self.is_success():
                return SubmissionResult("SUBMITTED", "Siemens başarı ekranı doğrulandı.")

            url = self.page.url.casefold()
            print(f"    Siemens adım {step}: {self.page.url}")

            if "jobdetail" in url and "applicationmethods" not in url:
                apply_button = find_clickable(
                    self.page,
                    (r"^apply$", r"^apply now$"),
                    exclude=(r"easy apply", r"how to apply"),
                )
                if apply_button is None:
                    raise ManualCheckpoint(
                        "Siemens Job Detail sayfasındaki Apply butonu bulunamadı.",
                        code="siemens_apply_not_found",
                    )
                self.click_and_wait(apply_button, "Siemens Job Detail Apply")
                continue

            if "applicationmethods" in url:
                # The same Avature chooser ("Upload file / Self-complete")
                # that the shared account flow passes on Slalom; the local
                # upload-then-Continue stopped on siemens_continue_missing.
                print("    Siemens ApplicationMethods ortak hesap/form akışına devredildi.")
                return super().run()

            print("    Siemens kayıt/profil aşaması ortak doğrulanmış forma devredildi.")
            return super().run()

        raise ManualCheckpoint(
            "Siemens başvuru başlangıcı kayıt/profil formuna geçemedi.",
            code="siemens_entry_loop",
        )

    def _start_registration(self) -> None:
        credentials = self.profile.credentials_for(self.page.url)
        login_email = self.page.locator(
            'input[type="email"], input[name*="email" i]'
        ).first
        login_password = self.page.locator('input[type="password"]').first
        if credentials.get("email") and credentials.get("password") and login_email.count() and login_password.count():
            AccountFlowManager._write_secret(login_email, credentials["email"])
            AccountFlowManager._write_secret(login_password, credentials["password"])
            login = find_clickable(self.page, (r"^log in$", r"^sign in$"))
            if login:
                self.click_and_wait(login, "Siemens login")
                return

        inputs = self.page.locator('input[type="file"]')
        uploaded = False
        if inputs.count():
            inputs.last.set_input_files(str(self.files.resume))
            uploaded = True
        else:
            upload_button = find_clickable(
                self.page,
                (r"upload file", r"upload resume", r"upload cv"),
            )
            if upload_button is not None:
                try:
                    with self.page.expect_file_chooser(timeout=4_000) as chooser_info:
                        safe_click(upload_button)
                    chooser_info.value.set_files(str(self.files.resume))
                    uploaded = True
                except Exception:
                    # Some implementations reveal a hidden input instead of
                    # dispatching a Playwright file-chooser event.
                    try:
                        safe_click(upload_button)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_start_registration")
                    inputs = self.page.locator('input[type="file"]')
                    if inputs.count():
                        inputs.last.set_input_files(str(self.files.resume))
                        uploaded = True

        if not uploaded:
            raise ManualCheckpoint(
                "Siemens kayıt ekranında CV dosya alanı bulunamadı.",
                code="siemens_resume_input_missing",
            )
        self.page.wait_for_timeout(500)

        continue_button = find_clickable(
            self.page,
            (r"^continue$", r"^next$"),
            prefer_bottom=True,
        )
        if continue_button is None:
            raise ManualCheckpoint(
                "Siemens CV yüklendi ancak Continue butonu bulunamadı.",
                code="siemens_continue_missing",
            )
        self.click_and_wait(continue_button, "Siemens resume upload continue")
