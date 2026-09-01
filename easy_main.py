from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from app.answer_engine import AnswerEngine
from app.browser import launch_browser
from app.database import Database
from app.linkedin import LinkedInApplyBot
from app import obs


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DB_PATH = ROOT / "data" / "linkedin_apply.db"



def migrate_previous_database() -> None:
    if DB_PATH.exists():
        return
    candidates = []
    for folder in ROOT.parent.glob("linkedin_apply_assistant_v*"):
        if folder.resolve() == ROOT.resolve() or not folder.is_dir():
            continue
        old_db = folder / "data" / "linkedin_apply.db"
        if old_db.exists():
            candidates.append(old_db)
    if not candidates:
        return
    candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(candidates[0], DB_PATH)
    print(f"Önceki soru/başvuru veritabanı aktarıldı: {candidates[0]}")


def main() -> int:
    obs.setup("easy")
    version = (ROOT / "VERSION.txt").read_text(encoding="utf-8").strip()
    print(f"LinkedIn Apply Assistant v{version}")
    print(f"Çalışan klasör: {ROOT}")
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    migrate_previous_database()
    db = Database(DB_PATH)
    session = None
    try:
        with sync_playwright() as playwright:
            session = launch_browser(playwright, config, ROOT)
            page = session.context.pages[-1] if session.context.pages else session.context.new_page()
            engine = AnswerEngine(db, config)
            bot = LinkedInApplyBot(page, db, engine, config, ROOT)
            bot.open_start_page()
            bot.wait_for_user_setup()
            bot.run()
            print("\nÇalışma tamamlandı.")
            input("Brave penceresini kapatmak için ENTER'a bas: ")
    except KeyboardInterrupt:
        print("\nKullanıcı durdurdu.")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"\nPROGRAM HATASI: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if session is not None:
            session.close()
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
