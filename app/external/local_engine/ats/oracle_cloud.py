from __future__ import annotations

import re

from .... import obs
from .generic import GenericAdapter


class OracleCloudAdapter(GenericAdapter):
    """Oracle Recruiting Cloud / Candidate Experience adapter.

    Oracle renders one long application as independently re-rendering sections
    (contact, address, history, questions and e-signature).  The generic
    verified state machine is intentionally retained; a distinct ATS identity
    keeps host-scoped receipts/learning and future section rules isolated from
    unrelated generic career sites.
    """

    name = "oracle_cloud"
    success_patterns = re.compile(
        r"thank you for applying|application (?:has been )?submitted|"
        r"application received|we received your application|"
        r"your application is complete",
        re.I,
    )

    _EMAIL_INSTEAD_RX = re.compile(
        r"(?:communicate|continue|sign in|use|verify)\s+(?:by|with|using)?\s*e-?mail\s+instead"
        r"|use\s+(?:your\s+)?e-?mail\s+(?:address\s+)?instead", re.I,
    )

    def before_step(self) -> None:
        super().before_step()
        self._back_to_own_job()
        self._prefer_email_identity()
        return None

    _JOB_ID_RX = re.compile(r"/job/(\d+)(?:/|$|\?)")

    def _back_to_own_job(self) -> bool:
        """ANOTHER JOB'S DRAFT IS NOT THIS APPLICATION.

        After the e-mail code Oracle resumed the candidate's unfinished draft
        for "Principal Network Developer" (job 347475) while the run was for
        349010, and filled that one (2026-11-10). The tab goes back to this
        job's own apply page, once per job.
        """
        own_url = str(getattr(getattr(self, "job", None), "external_url", "") or "")
        own = self._JOB_ID_RX.search(own_url)
        here = self._JOB_ID_RX.search(str(self.page.url or ""))
        if not own or not here or own.group(1) == here.group(1):
            return False
        if getattr(self, "_returned_to_own_job", 0) >= 2:
            return False
        self._returned_to_own_job = getattr(self, "_returned_to_own_job", 0) + 1
        current = str(self.page.url or "")
        target = re.sub(r"/job/\d+.*$", f"/job/{own.group(1)}/apply/section/1", current.split("?")[0])
        print(f"      [ORACLE] başka ilanın taslağı açıldı ({here.group(1)}); kendi ilanına dönülüyor ({own.group(1)})")
        obs.event("oracle.foreign_draft", here=here.group(1), own=own.group(1))
        try:
            self.page.goto(target, wait_until="domcontentloaded", timeout=45_000)
            self.page.wait_for_timeout(2_500)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "oracle.back_to_own_job")
        return True

    def _prefer_email_identity(self) -> bool:
        """THE CODE MUST COME BY MAIL, NOT SMS.

        Oracle Health's "You don't need to have an account" step offers Phone
        Number first ("SMS is how we'll communicate with you") and a link "Do
        you want to communicate by email instead?". The phone path mails no
        code: the run waited for one that went to an SMS inbox nobody reads
        and looped four times (2026-11-10). The e-mail path's code is read
        from the mailbox like every other one.
        """
        done = getattr(self, "_email_identity_pages", None)
        if not isinstance(done, set):
            done = self._email_identity_pages = set()
        url = str(self.page.url or "").split("?")[0]
        if url in done or "/apply/email" not in url:
            return False
        try:
            link = self.page.get_by_text(self._EMAIL_INSTEAD_RX).first
            if not link.count() or not link.is_visible():
                return False
            done.add(url)
            link.click(timeout=5_000)
            self.page.wait_for_timeout(1_500)
            print("      [ORACLE] telefon (SMS) yerine e-posta ile devam seçildi")
            obs.event("oracle.email_identity", url=url[:200])
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "oracle.email_identity")
            return False
