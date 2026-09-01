from __future__ import annotations

import argparse
from pathlib import Path

from app.answer_engine import normalize_skill
from app.database import Database


ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "linkedin_apply.db"


def print_table(headers: list[str], rows: list[list[object]]) -> None:
    if not rows:
        print("Kayıt yok.")
        return
    widths = [len(header) for header in headers]
    for row in rows:
        for index, value in enumerate(row):
            widths[index] = max(widths[index], len(str(value)))
    line = " | ".join(header.ljust(widths[i]) for i, header in enumerate(headers))
    print(line)
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(str(value).ljust(widths[i]) for i, value in enumerate(row)))


def main() -> None:
    parser = argparse.ArgumentParser(description="LinkedIn Apply DB yönetimi")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("jobs", help="Başvuru listesini göster")
    sub.add_parser("questions", help="Öğrenilmiş soruları göster")
    sub.add_parser("skills", help="Tecrübe kayıtlarını göster")

    set_skill = sub.add_parser("set-skill", help="Tecrübe yılını ekle veya güncelle")
    set_skill.add_argument("name")
    set_skill.add_argument("years", type=float)

    delete_question = sub.add_parser("delete-question", help="Öğrenilmiş cevabı sil")
    delete_question.add_argument("id", type=int)

    reset_job = sub.add_parser("reset-job", help="İlanı tekrar işlenebilir yap")
    reset_job.add_argument("job_id")

    args = parser.parse_args()
    db = Database(DB)
    try:
        if args.command == "jobs":
            rows = db.list_jobs()
            print_table(
                ["Job ID", "Durum", "Ülke", "CV", "Pozisyon", "Şirket", "Hata"],
                [
                    [
                        row["job_id"],
                        row["status"],
                        str(row["detected_country"] or "")[:18],
                        str(row["resume_name"] or "")[:34],
                        str(row["title"])[:34],
                        str(row["company"])[:24],
                        str(row["last_error"] or "")[:38],
                    ]
                    for row in rows
                ],
            )
        elif args.command == "questions":
            rows = db.list_questions()
            print_table(
                ["ID", "Tür", "Soru", "Cevap", "Kullanım"],
                [
                    [
                        row["id"],
                        row["field_type"],
                        str(row["raw_question"])[:65],
                        str(row["answer"])[:25],
                        row["times_used"],
                    ]
                    for row in rows
                ],
            )
        elif args.command == "skills":
            rows = db.list_skills()
            print_table(
                ["Beceri", "Yıl", "Güncellendi"],
                [[row["display_name"], row["years"], row["updated_at"]] for row in rows],
            )
        elif args.command == "set-skill":
            key = normalize_skill(args.name)
            db.set_skill(key, args.name, args.years)
            print(f"Güncellendi: {args.name} = {args.years} yıl")
        elif args.command == "delete-question":
            db.delete_question(args.id)
            print(f"Soru cevabı silindi: {args.id}")
        elif args.command == "reset-job":
            db.reset_job(args.job_id)
            print(f"İlan sıfırlandı: {args.job_id}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
