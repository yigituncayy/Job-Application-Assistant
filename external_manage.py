from __future__ import annotations

import argparse
import csv
import getpass
from pathlib import Path

from app.external.database import ExternalDatabase
from app.external.local_engine.credential_vault import CredentialVault


ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "external_apply.db"


def main() -> None:
    parser = argparse.ArgumentParser(description="External Apply DB yönetimi")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("jobs")
    sub.add_parser("pending")
    sub.add_parser("accounts")
    sub.add_parser("set-password")
    reset = sub.add_parser("reset")
    reset.add_argument("linkedin_job_id")
    export = sub.add_parser("export")
    export.add_argument("path", nargs="?", default="external_jobs.csv")
    args = parser.parse_args()

    db = ExternalDatabase(DB_PATH)
    try:
        if args.command in {"jobs", "pending"}:
            if args.command == "pending":
                rows = db.list_by_status("LOCAL_PENDING", "LOCAL_MANUAL_REQUIRED", "LOCAL_FAILED", "MANUAL_REVIEW", "SHORTLIST_QUEUE_FAILED", "SHORTLIST_PREFILL_FAILED", "FAILED")
            else:
                rows = db.list_all()
            for row in rows:
                print(
                    f"{row['linkedin_job_id']} | {row['status']:<25} | {row['ats']:<16} | "
                    f"{str(row['title'])[:45]:<45} | {row['final_url'] or row['linkedin_url']}"
                )
        elif args.command == "accounts":
            vault = CredentialVault(ROOT / "data" / "external_runtime" / "credential_vault.json")
            rows = vault.list_safe()
            if not rows:
                print("Kayıtlı External ATS hesabı yok.")
            for row in rows:
                print(
                    f"{row['host']:<45} | {row['status']:<24} | "
                    f"{row['email']} | {row['updated_at'] or row['created_at']}"
                )
        elif args.command == "set-password":
            vault = CredentialVault(ROOT / "data" / "external_runtime" / "credential_vault.json")
            password = getpass.getpass("External ATS hesapları için sabit şifre: ")
            confirm = getpass.getpass("Tekrar: ")
            if password != confirm:
                raise SystemExit("Şifreler eşleşmedi; değişiklik yapılmadı.")
            vault.set_default_password(password)
            print("Sabit External ATS şifresi Windows DPAPI vault'a kaydedildi.")
        elif args.command == "reset":
            db.reset_job(args.linkedin_job_id)
            print(f"Sıfırlandı: {args.linkedin_job_id}")
        elif args.command == "export":
            rows = db.list_all(limit=100000)
            path = Path(args.path)
            if not path.is_absolute():
                path = ROOT / path
            fields = [
                "linkedin_job_id", "title", "company", "location", "ats", "route", "status",
                "linkedin_url", "final_url", "shortlist_id", "last_error", "discovered_at", "updated_at",
            ]
            with path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                for row in rows:
                    writer.writerow({k: row[k] for k in fields})
            print(f"Export: {path}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
