"""Usage: python tools/db_backup.py backup|restore SOURCE NEW_DESTINATION."""
from pathlib import Path
import argparse
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.sqlite_backup import backup, restore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    result = (backup if args.action == "backup" else restore)(args.source, args.destination)
    print(result)


if __name__ == "__main__":
    main()
