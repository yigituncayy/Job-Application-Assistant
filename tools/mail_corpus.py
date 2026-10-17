"""The real mailbox as a test bench for the mail classifier.

    python tools/mail_corpus.py fetch [days]       read-only copy -> data/mail_corpus/corpus.pkl
    python tools/mail_corpus.py                    category counts
    python tools/mail_corpus.py CATEGORY [N] [--li]  that category, grouped by sender + subject

The classifier was rebuilt against 4236 real mails (60 days), and every rule
in ``app/mailbox/rules.py`` came out of reading one of these groups. A fixture
cannot be surprising; this can. Fetching never modifies the mailbox
(``GmailReader`` selects read-only and peeks).
"""

from __future__ import annotations

import collections
import pickle
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CORPUS = ROOT / "data" / "mail_corpus" / "corpus.pkl"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def fetch(days: int) -> None:
    from app.mailbox.imap_client import GmailReader

    reader = GmailReader()
    reader.connect()
    mails = {}
    try:
        for folder in reader.every_folder():
            reader.select(folder)
            uids = sorted(reader.search_since(days), reverse=True)
            print(folder, len(uids), flush=True)
            for start in range(0, len(uids), 50):
                for mail in reader.fetch(uids[start:start + 50], batch=50):
                    mails.setdefault(mail.message_id or f"{folder}:{mail.uid}", mail)
    finally:
        reader.close()
    CORPUS.parent.mkdir(parents=True, exist_ok=True)
    with CORPUS.open("wb") as handle:
        pickle.dump(list(mails.values()), handle)
    print("saved", len(mails))


def show(argv: list[str]) -> None:
    from app.mailbox.rules import analyze

    with CORPUS.open("rb") as handle:
        mails = pickle.load(handle)
    now = datetime.now()
    own = {m.to.rpartition("<")[2].strip(">").casefold() for m in mails[:50] if m.to}
    out = [(m, analyze(m, now=now)) for m in mails if m.from_email not in own]
    if not argv:
        for name, count in collections.Counter(t.category for _, t in out).most_common():
            print(f"{count:5} {name}")
        return
    category = argv[0]
    limit = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 400
    linkedin = "--li" in argv
    groups: dict[tuple[str, str], list] = collections.defaultdict(list)
    for mail, triage in out:
        if triage.category != category:
            continue
        if not linkedin and mail.sender_domain.endswith("linkedin.com"):
            continue
        subject = re.sub(r"\d+", "#", " ".join(mail.subject.split()))[:70]
        groups[(mail.sender_domain, subject)].append((mail, triage))
    print(len(groups), "groups")
    for (domain, subject), rows in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:limit]:
        mail, triage = rows[0]
        signals = ",".join(s for s in triage.signals if not s.startswith(("unread", "job_word", "ats:")))[:70]
        print(f"{len(rows):3} {domain[:30]:30}|{subject}|{triage.score}|{signals}|"
              f"{triage.company[:20]}|{triage.summary[:90]}")


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "fetch":
        fetch(int(sys.argv[2]) if len(sys.argv) > 2 else 60)
    else:
        show(sys.argv[1:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
