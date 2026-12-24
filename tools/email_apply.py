"""E-postayla başvuru: yalnız e-posta kabul eden ilanlar için taslak, onaylı gönderim.

    .venv/Scripts/python.exe tools/email_apply.py            taslakları hazırla + listele (gönderim YOK)
    .venv/Scripts/python.exe tools/email_apply.py --send     her taslağı göster; 'e' yazdığın gönderilir
    .venv/Scripts/python.exe tools/email_apply.py --skip ID  ilanı listeden çıkar

Kaynak: external DB'de "Email application only: <adres>" kaydı olan ilanlar
(motorun EMAIL-APPLY tespiti, gözetimsiz raporda EMAIL_ONLY). Her ilan için
``data/email_applications/<job_id>/`` altına mesaj metni ve açılınca taslak
olarak gelen ``message.eml`` yazılır; ekler: CV + o ilana yazılmış ön yazı (PDF).

Gönderim yalnız ``--send`` ile ve HER mail için konsolda açık onayla yapılır
(Gmail SMTP, ``GMAIL_ADDRESS`` / ``GMAIL_APP_PASSWORD`` ortam değişkenleri; parola
hiçbir yere yazılmaz). Gönderilen ilan EMAIL_SENT olur ve bir daha önerilmez.
"""
from __future__ import annotations

import argparse
import json
import smtplib
import sys
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import applicant, settings  # noqa: E402
from app.external.database import ExternalDatabase  # noqa: E402

OUT = ROOT / "data" / "email_applications"
PREFIX = "Email application only:"


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _profile() -> dict:
    return dict(applicant.profile().get("personal") or {})


def _resume(turkish: bool) -> Path | None:
    resumes = dict((settings.load(ROOT / "config.json").get("linkedin") or {}).get("resumes") or {})
    names = [str(resumes.get(key) or "") for key in ((("turkish_filename",) if turkish else ()) + ("default_filename",))]
    for name in names:
        for folder in (Path.home() / "Desktop", ROOT / "assets"):
            if name and (folder / name).is_file():
                return folder / name
    return None


def _description(job_id: str) -> str:
    try:
        from app import job_corpus
        return str(job_corpus.description_for(job_id) or "")
    except Exception:  # noqa: BLE001 - the letter is still written without it
        return ""


def _is_turkish(text: str) -> bool:
    try:
        from app.lang_detect import is_turkish
        return bool(text) and bool(is_turkish(text))
    except Exception:  # noqa: BLE001
        return False


def _body(person: dict, title: str, company: str, turkish: bool) -> str:
    name = str(person.get("full_name") or "").strip()
    phone = f"{person.get('phone_country_code') or ''} {person.get('phone') or ''}".strip()
    contact = "\n".join(x for x in (name, phone, str(person.get("email") or ""),
                                    str(person.get("linkedin_url") or "")) if x)
    if turkish:
        return (
            "Merhaba,\n\n"
            f"{company} bünyesindeki {title} pozisyonu için başvurumu iletmek istiyorum. "
            "Özgeçmişim ve ön yazım ektedir.\n\n"
            "Sistem yönetimi, ağ altyapısı, sanallaştırma ve Microsoft 365/Azure alanlarında "
            "uygulamalı deneyimim var. Değerlendirmeniz için teşekkür eder, görüşme fırsatı için "
            "uygun olduğumu belirtmek isterim.\n\n"
            f"Saygılarımla,\n{contact}\n"
        )
    return (
        "Dear Hiring Team,\n\n"
        f"I would like to apply for the {title} position at {company}. "
        "Please find my CV and cover letter attached.\n\n"
        "I am a Computer Engineer with hands-on experience in systems administration, network "
        "infrastructure, virtualization and Microsoft 365/Azure. I am willing to relocate and "
        "available to start immediately.\n\n"
        "Thank you for your time and consideration; I would welcome the chance to discuss the role.\n\n"
        f"Kind regards,\n{contact}\n"
    )


def _jobs(db: ExternalDatabase) -> list:
    rows = db.conn.execute(
        "SELECT * FROM external_jobs WHERE last_error LIKE ? AND status NOT IN ('EMAIL_SENT') "
        "ORDER BY updated_at DESC", (PREFIX + "%",),
    ).fetchall()
    return [r for r in rows if str(r["status"] or "") != "EMAIL_SKIPPED"]


def build(row) -> dict:
    """Write the draft of one job; return its summary."""
    from app.job_cover_letter import prepare_letter

    job_id = str(row["linkedin_job_id"])
    title, company = str(row["title"] or "").strip(), str(row["company"] or "").strip()
    address = str(row["last_error"] or "")[len(PREFIX):].strip()
    location = str(row["location"] or "").strip()
    # The card's company and location can arrive swapped ("Turin" /
    # "EnginSoft Italy"): the address's own domain says which one is the firm.
    domain = address.rsplit("@", 1)[-1].split(".")[0].casefold()
    if domain and domain in location.casefold().replace(" ", "") and domain not in company.casefold().replace(" ", ""):
        company, location = location, company
    if title.isupper():
        title = " ".join(w if len(w) <= 3 and w.isalpha() and w in {"IT", "HR", "QA", "SAP", "AWS"} else w.capitalize()
                         for w in title.split())
    description = _description(job_id)
    turkish = _is_turkish(description)
    person = _profile()
    folder = OUT / job_id
    folder.mkdir(parents=True, exist_ok=True)
    letter = prepare_letter(root=ROOT, company=company, title=title, description=description,
                            location=location)
    attachments = [p for p in (_resume(turkish), letter.pdf if letter else None) if p and Path(p).is_file()]
    subject = (f"Başvuru: {title} – {person.get('full_name')}" if turkish
               else f"Application: {title} – {person.get('full_name')}")
    body = _body(person, title, company, turkish)
    msg = EmailMessage()
    msg["From"] = str(person.get("email") or "")
    msg["To"] = address
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg["X-Unsent"] = "1"  # opens as a draft in Outlook / Windows Mail
    msg.set_content(body)
    for path in attachments:
        msg.add_attachment(Path(path).read_bytes(), maintype="application", subtype="pdf",
                           filename=Path(path).name)
    (folder / "message.eml").write_bytes(bytes(msg))
    (folder / "body.txt").write_text(f"To: {address}\nSubject: {subject}\n\n{body}", encoding="utf-8")
    return {"job_id": job_id, "to": address, "subject": subject, "body": body, "message": msg,
            "attachments": [Path(p).name for p in attachments], "url": str(row["final_url"] or ""),
            "company": company, "title": title, "folder": folder}


def send(draft: dict) -> None:
    from app.mailbox.imap_client import credentials

    address, password = credentials()
    if not address or not password:
        raise RuntimeError("GMAIL_ADDRESS / GMAIL_APP_PASSWORD ortam değişkenleri yok (setup.bat)")
    msg = draft["message"]
    del msg["X-Unsent"]
    msg.replace_header("From", address)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(address, password)
        smtp.send_message(msg)


def main() -> int:
    _force_utf8()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--send", action="store_true", help="taslakları tek tek onaylayarak gönder")
    parser.add_argument("--skip", metavar="JOB_ID", help="bu ilanı e-posta listesinden çıkar")
    args = parser.parse_args()
    db = ExternalDatabase(ROOT / "data" / "external_apply.db")
    try:
        if args.skip:
            db.set_status(args.skip, "EMAIL_SKIPPED", "e-posta başvurusu istenmedi")
            print(f"{args.skip}: listeden çıkarıldı")
            return 0
        rows = _jobs(db)
        if not rows:
            print("E-postayla başvurulacak ilan yok.")
            return 0
        print(f"{len(rows)} ilan yalnız e-postayla başvuru kabul ediyor. Taslaklar: {OUT}\n")
        for row in rows:
            draft = build(row)
            print("=" * 72)
            print(f"[{draft['job_id']}] {draft['company']} — {draft['title']}")
            print(f"İlan : {draft['url']}")
            print(f"Kime : {draft['to']}\nKonu : {draft['subject']}\nEkler: {', '.join(draft['attachments']) or 'YOK'}")
            print(f"Taslak: {draft['folder'] / 'message.eml'}")
            if not args.send:
                continue
            print("-" * 72 + "\n" + draft["body"] + "-" * 72)
            if len(draft["attachments"]) < 2:
                print("! CV ya da ön yazı eksik; bu mail gönderilmiyor.")
                continue
            answer = input("Bu maili gönder? [e = gönder / s = listeden çıkar / ENTER = geç]: ").strip().casefold()
            if answer in {"s", "skip"}:
                db.set_status(draft["job_id"], "EMAIL_SKIPPED", "e-posta başvurusu istenmedi")
                print("listeden çıkarıldı")
                continue
            if answer not in {"e", "evet", "y", "yes"}:
                print("geçildi (gönderilmedi)")
                continue
            try:
                send(draft)
            except Exception as exc:  # noqa: BLE001
                print(f"GÖNDERİLEMEDİ: {type(exc).__name__}: {str(exc)[:200]}")
                continue
            db.set_status(draft["job_id"], "EMAIL_SENT", f"sent to {draft['to']} {time.strftime('%Y-%m-%d %H:%M')}")
            db.log_event("email_application_sent", f"to={draft['to']}", linkedin_job_id=draft["job_id"])
            print("GÖNDERİLDİ ✓")
        if not args.send:
            print("\nGöndermek için: .venv\\Scripts\\python.exe tools\\email_apply.py --send")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
