from __future__ import annotations

"""Read the JSONL run logs written by ``app/obs``.

This is the half that turns accumulated data into decisions.  The commands map
onto the three questions the refactor actually needs answered:

* ``swallows`` -- which of the 731 ``except Exception`` blocks fire against
  real ATS pages?  Anything with a zero count after a few weeks of running is
  a candidate for deletion, and anything at the top is a real bug wearing a
  guard as a disguise.
* ``tags``     -- which ``[SEMANTIC-GUARD]`` / ``[PROFILE-BARRIER]`` style
  rescue passes actually engage, and how often.
* ``slow``     -- where the wall-clock goes, so the DOM rescan cost recorded
  in the ``form_engine`` comments can be measured instead of guessed.

Examples::

    python tools/logs.py                      # son calismalarin ozeti
    python tools/logs.py swallows             # yutulan istisnalar, siralanmis
    python tools/logs.py tags --engine easy
    python tools/logs.py job 4461072404
    python tools/logs.py slow --top 20
    python tools/logs.py tail --level ERROR
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[1]
LOG_ROOT = ROOT / "data" / "logs"


def _force_utf8() -> None:
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def run_files(engine: str | None = None, limit: int | None = None) -> list[Path]:
    root = LOG_ROOT / engine if engine else LOG_ROOT
    if not root.exists():
        return []
    files = sorted(root.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:limit] if limit else files


def read(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except Exception:
                    continue
    except Exception:
        return


def read_many(files: list[Path]) -> Iterator[dict[str, Any]]:
    for path in files:
        yield from read(path)


def _table(rows: list[tuple[Any, ...]], headers: tuple[str, ...]) -> None:
    if not rows:
        print("  (kayit yok)")
        return
    widths = [len(h) for h in headers]
    text_rows = [tuple(str(c) for c in row) for row in rows]
    for row in text_rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print("  " + line)
    print("  " + "  ".join("-" * w for w in widths))
    for row in text_rows:
        print("  " + "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_runs(args: argparse.Namespace) -> int:
    files = run_files(args.engine, args.top)
    if not files:
        print(f"Log bulunamadi: {LOG_ROOT}")
        print("Bot henuz obs.setup ile calistirilmadi.")
        return 1
    rows = []
    for path in files:
        start: dict[str, Any] = {}
        end: dict[str, Any] = {}
        errors = 0
        for record in read(path):
            if record.get("event") == "process.start":
                start = record
            elif record.get("event") == "process.end":
                end = record
            if record.get("level") == "ERROR":
                errors += 1
        levels = end.get("levels") or {}
        rows.append(
            (
                start.get("engine", path.parent.name),
                start.get("time", "?"),
                f"{end.get('duration_s', '?')}s" if end else "KESINTI",
                sum(levels.values()) if levels else "?",
                errors,
                end.get("swallowed_total", "?"),
                path.name,
            )
        )
    print(f"\nSon {len(rows)} calisma  ({LOG_ROOT})\n")
    _table(rows, ("engine", "baslangic", "sure", "kayit", "hata", "yutulan", "dosya"))
    print()
    return 0


def cmd_swallows(args: argparse.Namespace) -> int:
    files = run_files(args.engine, args.runs)
    if not files:
        print("Log bulunamadi.")
        return 1

    # process.end carries the authoritative totals (samples are capped at 20).
    totals: Counter[tuple[str, str, str]] = Counter()
    runs_seen = 0
    for path in files:
        for record in read(path):
            if record.get("event") != "process.end":
                continue
            runs_seen += 1
            for item in record.get("top_swallows") or []:
                key = (item.get("site", "?"), item.get("error_type", "?"), item.get("where", ""))
                totals[key] += int(item.get("count", 0))

    if not totals:
        print("Henuz yutulan istisna kaydi yok.")
        print("obs.swallowed(...) cagrilari henuz kurulmamis olabilir.")
        return 0

    rows = [
        (count, site, error_type, where or "-")
        for (site, error_type, where), count in totals.most_common(args.top)
    ]
    print(f"\nYutulan istisnalar  ({runs_seen} calisma, {len(totals)} farkli nokta)\n")
    _table(rows, ("adet", "konum", "istisna", "etiket"))
    print("\n  Yuksek adet = gizlenmis gercek bir hata.")
    print("  Hic gorunmeyen except blogu = silinebilir aday.\n")
    return 0


def cmd_tags(args: argparse.Namespace) -> int:
    files = run_files(args.engine, args.runs)
    counts: Counter[str] = Counter()
    samples: dict[str, str] = {}
    for record in read_many(files):
        if record.get("event") != "console":
            continue
        tag = record.get("tag")
        if not tag:
            continue
        counts[tag] += 1
        samples.setdefault(tag, str(record.get("msg", ""))[:70])
    if not counts:
        print("Etiketli konsol satiri yok.")
        return 0
    rows = [(n, tag, samples.get(tag, "")) for tag, n in counts.most_common(args.top)]
    print(f"\nTetiklenen guard/rescue etiketleri  ({len(files)} calisma)\n")
    _table(rows, ("adet", "etiket", "ornek"))
    print()
    return 0


def cmd_slow(args: argparse.Namespace) -> int:
    files = run_files(args.engine, args.runs)
    stats: dict[str, list[float]] = defaultdict(list)
    for record in read_many(files):
        duration = record.get("duration_ms")
        if duration is None:
            continue
        stats[str(record.get("event"))].append(float(duration))
    if not stats:
        print("Sureli olcum yok. obs.timed(...) henuz kurulmamis.")
        return 0
    rows = []
    for name, values in stats.items():
        values.sort()
        total = sum(values)
        p95 = values[min(len(values) - 1, int(len(values) * 0.95))]
        rows.append((round(total / 1000, 1), len(values), round(total / len(values), 1), round(p95, 1), name))
    rows.sort(reverse=True)
    print(f"\nToplam sureye gore en pahali bloklar  ({len(files)} calisma)\n")
    _table(rows[: args.top], ("toplam_s", "adet", "ort_ms", "p95_ms", "blok"))
    print()
    return 0


def cmd_unconfirmed(args: argparse.Namespace) -> int:
    """Submits the engine made but could not prove.

    The most expensive outcome there is. LOCAL_UNCONFIRMED is not terminal, so
    the job is retried on a later run: if the submit actually worked the
    employer gets a second application, and if it did not the job looks
    handled. Ranking the reasons is how the scorer gets tuned against real
    pages rather than guesses.
    """
    files = run_files(args.engine, args.runs)
    rows = []
    reason_counts: Counter[str] = Counter()
    for record in read_many(files):
        if record.get("event") != "apply.submit_unconfirmed":
            continue
        reasons = record.get("reasons") or []
        if isinstance(reasons, str):
            reasons = [reasons]
        for reason in reasons or [record.get("status") or "?"]:
            reason_counts[str(reason)] += 1
        rows.append(
            (
                str(record.get("time", "?"))[5:16],
                record.get("job_id", "?"),
                record.get("score", "-"),
                " ".join(str(r) for r in reasons) or (record.get("reason") or "")[:40],
                str(record.get("url", ""))[:52],
            )
        )
    if not rows:
        print("Dogrulanamayan gonderim kaydi yok.")
        return 0
    print(f"\nDogrulanamayan gonderimler  (esik=85)\n")
    _table(rows[-args.top :], ("zaman", "ilan", "skor", "gerekce", "url"))
    print("\n  Gerekce dagilimi:")
    for reason, count in reason_counts.most_common(12):
        print(f"    {count:>3}  {reason}")
    print("\n  Her birinin .html kanitini `data/external_debug/local/` altinda bul;")
    print("  dosya adi *_submit_unconfirmed.* ile biter.\n")
    return 0


def cmd_form(args: argparse.Namespace) -> int:
    """Print the detected form structure: every control, kind and option list."""
    files = run_files(args.engine, args.runs)
    shown = 0
    for record in read_many(files):
        if record.get("event") != "form.detected":
            continue
        if args.job_id and str(record.get("job_id", "")) != str(args.job_id):
            continue
        shown += 1
        job = record.get("job_id", "?")
        print(
            f"\n{record.get('time','?')}  job={job}  "
            f"alan={record.get('field_count')} zorunlu={record.get('required_count')} "
            f"bos={record.get('unanswered_count')}"
        )
        if record.get("url"):
            print(f"  {record['url']}")
        for item in record.get("fields") or []:
            flag = "*" if item.get("required") else " "
            count = item.get("option_count") or 0
            state = "dolu" if item.get("answered") else "BOS"
            print(
                f"  {flag} {str(item.get('kind','')):<14} {state:<4} "
                f"{str(item.get('label',''))[:58]}"
            )
            options = item.get("options") or []
            if options:
                rendered = " | ".join(str(o) for o in options[:12])
                more = f"  (+{count - 12})" if count > 12 else ""
                print(f"      secenekler: {rendered}{more}")
            if item.get("value"):
                print(f"      mevcut deger: {str(item['value'])[:70]}")
            if item.get("error"):
                print(f"      HATA: {str(item['error'])[:90]}")
        if shown >= args.top:
            break
    if not shown:
        print("form.detected kaydi yok. Once bir basvuru calistir.")
        return 1
    print(f"\n{shown} form.")
    return 0


def cmd_questions(args: argparse.Namespace) -> int:
    """Which questions cost the most, and where each answer came from."""
    files = run_files(args.engine, args.runs)
    sources: Counter[str] = Counter()
    blocked: Counter[str] = Counter()
    rejected: Counter[str] = Counter()
    unanswered: Counter[str] = Counter()

    for record in read_many(files):
        name = record.get("event")
        label = str(record.get("label") or "")[:60]
        if name == "answer.resolved":
            sources[str(record.get("source") or "?")] += 1
        elif name == "answer.blocked_on_human":
            blocked[label] += 1
        elif name == "answer.rejected_stored":
            rejected[label] += 1
        elif name == "question.unanswered":
            unanswered[label] += 1

    if not (sources or blocked or rejected or unanswered):
        print("Henuz soru/cevap kaydi yok. Once birkac basvuru calistir.")
        return 0

    print(f"\nCevap kaynaklari  ({len(files)} calisma)\n")
    _table([(n, s) for s, n in sources.most_common()], ("adet", "kaynak"))

    print("\nAI cevaplayamadi, terminalde SANA soruldu  (en pahali durum)\n")
    _table([(n, q) for q, n in blocked.most_common(args.top)], ("adet", "soru"))

    if rejected:
        print("\nDB'deki kayitli cevap soruya uymadi, atildi\n")
        _table([(n, q) for q, n in rejected.most_common(args.top)], ("adet", "soru"))

    if unanswered:
        print("\nHic cevap uretilemedi\n")
        _table([(n, q) for q, n in unanswered.most_common(args.top)], ("adet", "soru"))
    print()
    return 0


def cmd_job(args: argparse.Namespace) -> int:
    files = run_files(args.engine, args.runs)
    found = 0
    for record in read_many(files):
        if str(record.get("job_id", "")) != str(args.job_id):
            continue
        found += 1
        level = record.get("level", "")
        name = record.get("event", "")

        # Render the lifecycle events with the fields that actually explain
        # them, rather than falling back to the raw console line.
        bits = []
        for key in (
            "title", "company", "location", "stage", "progress", "action",
            "stage_after", "outcome", "reason", "resume", "detected_country",
            "label", "answer", "source", "confirmed_by", "bundle",
            "duration_s", "duration_ms",
        ):
            if record.get(key) is not None:
                bits.append(f"{key}={record[key]}")
        detail = " ".join(bits) or record.get("msg") or record.get("error") or ""
        tag = record.get("tag")
        prefix = f"[{tag}] " if tag else ""
        step = record.get("step")
        step_part = f" s{step}" if step else "   "
        print(f"{record.get('time','?')}{step_part}  {level:<7} {name:<26} {prefix}{detail}")
    if not found:
        print(f"{args.job_id} icin kayit yok.")
        return 1
    print(f"\n{found} kayit.")
    return 0


def _render(record: dict[str, Any], *, with_step: bool = True) -> str:
    level = record.get("level", "")
    name = record.get("event", "")
    bits = []
    for key in (
        "title", "company", "stage", "progress", "action", "stage_after",
        "outcome", "reason", "resume", "detected_country", "label", "answer",
        "source", "confirmed_by", "field_count", "kind", "attempt", "bundle",
        "duration_s", "amount", "asked_currency",
    ):
        if record.get(key) is not None:
            bits.append(f"{key}={record[key]}")
    detail = " ".join(bits) or record.get("msg") or record.get("error") or ""
    tag = record.get("tag")
    prefix = f"[{tag}] " if tag else ""
    step = record.get("step")
    step_part = f" s{step}" if (with_step and step) else "   "
    job = record.get("job_id")
    job_part = f" {job}" if job else ""
    return f"{str(record.get('time','?'))[11:]}{step_part}{job_part}  {level:<7} {name:<24} {prefix}{detail}"


def cmd_watch(args: argparse.Namespace) -> int:
    """Follow the newest run file as it is written, like `tail -f`.

    The sink already flushes every line, so a run killed with Ctrl+C mid
    application has everything up to that point on disk. This is the reader
    that lets you watch it arrive instead of waiting for the run to end.

    It also rolls over: when the bot starts a new run (a new file appears in
    the directory), this switches to it rather than sitting on a finished one.
    """
    import time as _time

    engine = args.engine
    current: Path | None = None
    handle = None
    print(f"Izleniyor: data/logs/{engine or '*'}  (durdurmak icin Ctrl+C)\n")
    try:
        while True:
            newest = (run_files(engine, 1) or [None])[0]
            if newest is not None and newest != current:
                if handle is not None:
                    handle.close()
                current = newest
                print(f"--- {current.parent.name}/{current.name} ---")
                handle = current.open("r", encoding="utf-8", errors="replace")
                if not args.all:
                    handle.seek(0, 2)  # only what arrives from now on
            if handle is None:
                _time.sleep(1.0)
                continue
            line = handle.readline()
            if not line:
                _time.sleep(0.25)
                continue
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except Exception:
                continue
            if args.level and record.get("level") != args.level.upper():
                continue
            if args.events and record.get("event") not in args.events.split(","):
                continue
            print(_render(record))
    except KeyboardInterrupt:
        print("\nIzleme durduruldu.")
        return 0
    finally:
        if handle is not None:
            handle.close()


def cmd_tail(args: argparse.Namespace) -> int:
    files = run_files(args.engine, 1)
    if not files:
        print("Log bulunamadi.")
        return 1
    path = files[0]
    print(f"# {path}\n")
    records = list(read(path))
    if args.level:
        wanted = args.level.upper()
        records = [r for r in records if r.get("level") == wanted]
    for record in records[-args.top :]:
        detail = record.get("msg") or record.get("error") or ""
        job = record.get("job_id")
        job_part = f" job={job}" if job else ""
        print(f"{record.get('time','?')}  {record.get('level',''):<7} {record.get('event',''):<24}{job_part} {detail}")
    return 0


def main() -> int:
    _force_utf8()
    parser = argparse.ArgumentParser(description="obs JSONL log okuyucu")
    parser.add_argument("--engine", help="easy | external | shortlist_autopilot | shortlist_center")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("runs", help="son calismalarin ozeti")
    p.add_argument("--top", type=int, default=15)
    p.set_defaults(func=cmd_runs)

    p = sub.add_parser("swallows", help="yutulan istisnalar, adede gore")
    p.add_argument("--top", type=int, default=40)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_swallows)

    p = sub.add_parser("tags", help="tetiklenen guard etiketleri")
    p.add_argument("--top", type=int, default=40)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_tags)

    p = sub.add_parser("slow", help="en pahali olculen bloklar")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_slow)

    p = sub.add_parser("unconfirmed", help="gonderildi ama dogrulanamadi")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_unconfirmed)

    p = sub.add_parser("form", help="algilanan form yapisi: her alan, tipi, secenekleri")
    p.add_argument("job_id", nargs="?", help="sadece bu ilanin formlari")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_form)

    p = sub.add_parser("questions", help="cevap kaynaklari ve seni bloklayan sorular")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_questions)

    p = sub.add_parser("job", help="tek bir ilanin tum kaydi")
    p.add_argument("job_id")
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_job)

    p = sub.add_parser("watch", help="CANLI izle; yeni calismaya kendi gecer")
    p.add_argument("--all", action="store_true", help="bastan basla, sadece yenileri degil")
    p.add_argument("--level", help="sadece bu seviye (ERROR, WARNING...)")
    p.add_argument("--events", help="virgulle ayrilmis olay adlari")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("tail", help="son calismanin sonu")
    p.add_argument("--top", type=int, default=60)
    p.add_argument("--level", help="sadece bu seviye (ERROR, WARNING...)")
    p.set_defaults(func=cmd_tail)

    args = parser.parse_args()
    if not getattr(args, "func", None):
        args.top = 15
        return cmd_runs(args)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
