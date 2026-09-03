from __future__ import annotations

"""Gelen kutusu triyaji: hangi e-postaya bakmaya deger.

    python mail_main.py                 son 14 gunun yeni postalarini tara
    python mail_main.py --days 30        pencereyi genislet
    python mail_main.py --all            elenenler dahil hepsini goster
    python mail_main.py --refresh        daha once bakilanlari da yeniden degerlendir
    python mail_main.py --no-ai          sadece kural motoru (bedava, cevrimdisi)
    python mail_main.py --watch          arka planda bekle, yeni gelenleri bildir
    python mail_main.py --check          baglantiyi ve yapilandirmayi dogrula

Gmail'e salt okunur baglanir: hicbir e-postayi okundu isaretlemez, tasimaz
veya silmez.
"""

import argparse
import ctypes
import sys
import threading
import time
import webbrowser
from pathlib import Path

from app import obs
from app.mailbox import report as report_module
from app.mailbox.database import MailDatabase
from app.mailbox.imap_client import GmailReader, MailboxError, credentials
from app.mailbox.triage import MailTriage, load_config

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "mail_config.json"
DB_PATH = ROOT / "data" / "mail_triage.db"

SETUP_HELP = """
Gmail baglantisi icin tek seferlik kurulum
------------------------------------------
1) Google hesabinda 2 Adimli Dogrulama acik olmali.
2) https://myaccount.google.com/apppasswords adresinden 16 haneli bir
   "uygulama sifresi" olustur (normal hesap sifresi IMAP'te calismaz).
3) Bu klasorde su komutu calistir ve sifreyi yapistir:

   powershell -ExecutionPolicy Bypass -File tools/setup_gmail.ps1

4) Acik terminali kapatip yeniden ac, sonra:  python mail_main.py --check
"""


def _popup(title: str, text: str) -> None:
    """Windows uyarisi. Ayri bir is parcaciginda, izleme dongusu durmasin."""
    if sys.platform != "win32":
        return

    def show() -> None:
        try:
            # MB_OK | MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x30 | 0x10000 | 0x40000)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "mail_popup")

    threading.Thread(target=show, daemon=True).start()


def check(config: dict) -> int:
    address, password = credentials()
    print("Yapilandirma kontrolu")
    print("-" * 40)
    print(f"Gmail adresi        : {address or 'TANIMSIZ'}")
    print(f"Uygulama sifresi    : {'tanimli (' + str(len(password)) + ' hane)' if password else 'TANIMSIZ'}")
    if password and len(password) != 16:
        print("  UYARI: Google uygulama sifreleri 16 hanedir. Yanlis deger girilmis olabilir.")
    if not address or not password:
        print(SETUP_HELP)
        return 2

    db = MailDatabase(DB_PATH)
    try:
        triage = MailTriage(db, config, ROOT)
        print(f"AI degerlendirici   : {triage.reviewer.describe()}")
    finally:
        db.close()

    print("\nGmail'e baglaniliyor...")
    try:
        with GmailReader() as reader:
            folders = reader.folders()
            count = reader.select("INBOX")
            uids = reader.search_since(7)
            print(f"Baglanti tamam. {len(folders)} klasor gorunuyor.")
            print(f"INBOX acildi (UIDVALIDITY={count}), son 7 gunde {len(uids)} e-posta var.")
    except MailboxError as exc:
        print(f"\nBAGLANTI HATASI: {exc}")
        return 1
    print("\nHer sey hazir:  python mail_main.py")
    return 0


def run_once(config: dict, args: argparse.Namespace, *, quiet_when_empty: bool = False) -> int:
    db = MailDatabase(DB_PATH)
    try:
        def progress(text: str) -> None:
            # flush: a chunked run is slow enough that a buffered stdout would
            # deliver every line at the end, which is the silence this exists
            # to remove.
            print(text, flush=True)

        engine = MailTriage(db, config, ROOT, progress=progress)
        result = engine.run(days=args.days, use_ai=not args.no_ai, refresh=args.refresh)

        items = list(result.items)
        # A meeting that went past unopened is not "new mail", so it would not
        # otherwise appear on a second run -- and that is exactly the mail the
        # user asked not to miss again.
        known_ids = {item.mail.message_id for item in items}
        for item in result.missed:
            if item.mail.message_id not in known_ids:
                items.append(item)
        items.sort(key=lambda item: item.sort_key)

        report_config = config.get("report", {})
        min_score = int(report_config.get("min_score", 55))
        stats = {
            "fetched": result.fetched,
            "skipped_known": result.skipped_known,
            "ai_calls": result.ai_calls,
            "ai_failures": result.ai_failures,
        }

        if quiet_when_empty and not items:
            return 0

        print(
            report_module.console(
                items,
                min_score=min_score,
                account=result.account,
                stats=stats,
                show_all=args.all,
            )
        )
        if result.ai_note:
            print(f"NOT: {result.ai_note}")
        for problem in result.errors:
            print(f"UYARI: {problem}")

        if items and report_config.get("html", True):
            path = report_module.write_html(
                items,
                ROOT / str(report_config.get("html_dir", "data/mail_reports")),
                min_score=min_score,
                account=result.account,
                stats=stats,
            )
            print(f"HTML rapor: {path}")
            if args.open:
                webbrowser.open(path.as_uri())

        alert_floor = int(report_config.get("popup_alert_score", 95))
        hottest = [item for item in items if item.triage.score >= alert_floor]
        if hottest and (args.watch or args.popup):
            first = hottest[0]
            _popup(
                "Gelen kutusu: acil",
                f"{first.triage.summary or first.mail.subject}\n\n"
                f"{first.mail.from_name}\n{first.triage.action}",
            )
            print("\a", end="")

        db.mark_reported(item.mail.message_id for item in items)
        return 0
    finally:
        db.close()


def watch(config: dict, args: argparse.Namespace) -> int:
    interval = max(60, int(config.get("watch", {}).get("interval_minutes", 10)) * 60)
    print(f"Izleme modu: her {interval // 60} dakikada bir kontrol. Durdurmak icin Ctrl+C.\n")
    first = True
    while True:
        try:
            run_once(config, args, quiet_when_empty=not first)
        except MailboxError as exc:
            print(f"Baglanti hatasi, {interval // 60} dk sonra tekrar denenecek: {exc}")
        except Exception as exc:  # noqa: BLE001
            obs.error("mail.watch_iteration_failed", exc=exc)
            print(f"Hata: {type(exc).__name__}: {exc}")
        first = False
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nIzleme durduruldu.")
            return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Gmail gelen kutusunu tarar, bakmaya deger olanlari siralar."
    )
    parser.add_argument("--days", type=int, default=None, help="Kac gun geriye bakilsin")
    parser.add_argument("--all", action="store_true", help="Elenen e-postalari da listele")
    parser.add_argument("--refresh", action="store_true", help="Daha once bakilanlari yeniden degerlendir")
    parser.add_argument("--no-ai", action="store_true", help="Sadece kural motoru")
    parser.add_argument("--watch", action="store_true", help="Surekli izle")
    parser.add_argument("--check", action="store_true", help="Yapilandirma ve baglanti testi")
    parser.add_argument("--setup", action="store_true", help="Kurulum adimlarini goster")
    parser.add_argument("--open", action="store_true", help="HTML raporu tarayicida ac")
    parser.add_argument("--popup", action="store_true", help="Acil bir sey varsa pencere uyarisi ver")
    return parser


def main() -> int:
    obs.setup("mail")
    args = build_parser().parse_args()

    if args.setup:
        print(SETUP_HELP)
        return 0

    config = load_config(CONFIG_PATH)

    if args.check:
        return check(config)

    try:
        if args.watch:
            return watch(config, args)
        return run_once(config, args)
    except MailboxError as exc:
        print(f"\nHATA: {exc}")
        return 1
    except KeyboardInterrupt:
        print("\nDurduruldu.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
