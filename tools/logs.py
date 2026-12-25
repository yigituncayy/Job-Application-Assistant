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
import html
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


#: Statuses that mean "still on its way somewhere else". Everything else that
#: reaches job.status / job.end is where a job ended up.
#:
#: This is a denylist on purpose. It was written the other way round -- an
#: allowlist of eight terminal names -- and measured against 36 real runs that
#: recognised only SUBMITTED, LOCAL_SUBMITTED and MANUAL. The external engine
#: writes LOCAL_SKIPPED, LOCATION_SKIPPED, EASY_APPLY_SKIPPED, COMPANY_SKIPPED,
#: APPLY_KIND_UNKNOWN_SKIPPED, LOCAL_MANUAL_REQUIRED, LOCAL_UNCONFIRMED,
#: LOCAL_FAILED and ALREADY_APPLIED, and every one of them was dropped: 136
#: jobs collapsed to 53 "terminal" ones and the panel reported an 86.8%
#: submission rate that was really the Easy Apply rate with the whole external
#: engine excluded. The in-flight vocabulary is five words and stable; the
#: outcome vocabulary is forty and grows with every ATS.
_IN_FLIGHT_STATUSES = {
    "DISCOVERED", "IN_PROGRESS", "URL_RESOLVING",
    "LOCAL_PENDING", "LOCAL_IN_PROGRESS",
    "APPLY_STARTED", "SHORTLIST_APPLY_STARTED",
    "SHORTLIST_PREFILLING", "SHORTLIST_QUEUEING", "SHORTLIST_QUEUED",
}
#: Kept explicit: only a proven send counts. LOCAL_UNCONFIRMED is a submit the
#: engine could not verify, and must not be counted as one.
_SUBMITTED_OUTCOMES = {"SUBMITTED", "LOCAL_SUBMITTED", "SHORTLIST_APPLIED"}


def _is_terminal(outcome: str) -> bool:
    return bool(outcome) and outcome not in _IN_FLIGHT_STATUSES


def dashboard_summary(records: Iterator[dict[str, Any]]) -> dict[str, Any]:
    """Return privacy-safe operational totals from one or more JSONL runs."""
    jobs: dict[tuple[str, str], dict[str, str]] = {}
    job_ats: dict[tuple[str, str], str] = {}
    field_failures: Counter[str] = Counter()
    timed: dict[str, list[float]] = defaultdict(list)
    human_blocks = confirmed_submits = records_seen = 0
    for record in records:
        records_seen += 1
        engine = str(record.get("engine") or record.get("_engine") or "unknown")
        job_id = record.get("job_id")
        key = (engine, str(job_id)) if job_id not in (None, "") else None
        if key is not None and record.get("ats"):
            job_ats[key] = str(record["ats"])
        event = str(record.get("event") or "")
        outcome = str(record.get("outcome") or record.get("status") or "")
        if key is not None and event in {"job.end", "job.status"} and outcome:
            job = jobs.setdefault(key, {"engine": engine, "ats": engine, "outcome": ""})
            job["ats"] = job_ats.get(key, job["ats"])
            job["outcome"] = outcome
        if event == "apply.submit_confirmed":
            confirmed_submits += 1
        elif event in {"answer.blocked_on_human", "job.manual_intervention"}:
            human_blocks += 1
        elif event in {"field.attempt_failed", "field.unrecoverable"}:
            field_failures[str(record.get("kind") or "unknown")] += 1
        if record.get("duration_ms") is not None:
            try:
                timed[event or "unknown"].append(float(record["duration_ms"]))
            except (TypeError, ValueError):
                pass
    terminal = [job for job in jobs.values() if _is_terminal(job["outcome"])]
    submitted = [job for job in terminal if job["outcome"] in _SUBMITTED_OUTCOMES]
    outcomes = Counter(job["outcome"] for job in terminal)
    by_ats: dict[str, Counter[str]] = defaultdict(Counter)
    for job in terminal:
        by_ats[job["ats"]][job["outcome"]] += 1
    slow = []
    for event, values in timed.items():
        values.sort()
        slow.append({"event": event, "count": len(values),
                     "average_ms": round(sum(values) / len(values), 1),
                     "p95_ms": round(values[min(len(values) - 1, int(len(values) * .95))], 1)})
    slow.sort(key=lambda item: (item["p95_ms"], item["count"]), reverse=True)
    return {"records": records_seen, "jobs": len(jobs), "terminal_jobs": len(terminal),
            "submitted": len(submitted), "submission_rate": round(100 * len(submitted) / len(terminal), 1) if terminal else None,
            "confirmed_submits": confirmed_submits, "human_blocks": human_blocks,
            "outcomes": outcomes, "by_ats": by_ats, "field_failures": field_failures, "slow": slow}


def _dashboard_html(summary: dict[str, Any]) -> str:
    """Render one standalone, aggregated report without personal data."""
    def table(headers: tuple[str, ...], rows: list[tuple[Any, ...]]) -> str:
        head = "".join(f"<th>{html.escape(str(header))}</th>" for header in headers)
        body = "".join("<tr>" + "".join(f"<td>{html.escape(str(value))}</td>" for value in row) + "</tr>" for row in rows)
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body or f'<tr><td colspan={len(headers)}>Kayıt yok</td></tr>'}</tbody></table>"
    rate = "—" if summary["submission_rate"] is None else f"%{summary['submission_rate']}"
    outcomes = [(count, outcome) for outcome, count in summary["outcomes"].most_common()]
    ats_rows = []
    for ats, counts in sorted(summary["by_ats"].items()):
        total, success = sum(counts.values()), sum(counts[name] for name in _SUBMITTED_OUTCOMES)
        ats_rows.append((ats, total, success, f"%{round(100 * success / total, 1)}" if total else "—"))
    failures = [(count, kind) for kind, count in summary["field_failures"].most_common(12)]
    slow = [(item["event"], item["count"], item["average_ms"], item["p95_ms"]) for item in summary["slow"][:12]]
    cards = [("İş", summary["jobs"]), ("Terminal iş", summary["terminal_jobs"]), ("Gönderilen", summary["submitted"]), ("Gönderim oranı", rate), ("İnsan müdahalesi", summary["human_blocks"]), ("Kanıtlı gönderim", summary["confirmed_submits"])]
    card_html = "".join(f"<div class=card>{html.escape(label)}<strong>{html.escape(str(value))}</strong></div>" for label, value in cards)
    return f"""<!doctype html><html lang=\"tr\"><meta charset=\"utf-8\"><title>Başvuru kalite paneli</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:32px auto;color:#17202a}}.cards{{display:flex;gap:12px;flex-wrap:wrap}}.card{{background:#f4f7fb;border-radius:10px;padding:14px;min-width:150px}}strong{{display:block;font-size:28px}}table{{border-collapse:collapse;width:100%;margin:10px 0 28px}}th,td{{border-bottom:1px solid #dce3ea;text-align:left;padding:8px}}th{{background:#f4f7fb}}</style>
<h1>Başvuru kalite paneli</h1><p>JSONL çalışma loglarından üretilen, kişisel veri içermeyen özet.</p><div class=cards>{card_html}</div>
<h2>Sonuçlar</h2>{table(('adet', 'sonuç'), outcomes)}<h2>ATS / motor performansı</h2>{table(('ATS veya motor', 'terminal iş', 'gönderilen', 'oran'), ats_rows)}<h2>Alan hataları</h2>{table(('adet', 'alan türü'), failures)}<h2>Yavaş ölçülen bloklar</h2>{table(('olay', 'adet', 'ortalama ms', 'p95 ms'), slow)}</html>"""


def cmd_dashboard(args: argparse.Namespace) -> int:
    files = run_files(args.engine, args.runs)
    if not files:
        print("Log bulunamadı. Önce bir başvuru çalıştır.")
        return 1
    summary = dashboard_summary(read_many(files))
    rate = "—" if summary["submission_rate"] is None else f"%{summary['submission_rate']}"
    print(f"\nBaşvuru kalite paneli  ({len(files)} çalışma, {summary['records']} kayıt)\n")
    _table([("iş", summary["jobs"]), ("terminal iş", summary["terminal_jobs"]), ("gönderilen", summary["submitted"]), ("gönderim oranı", rate), ("insan müdahalesi", summary["human_blocks"]), ("kanıtlı gönderim", summary["confirmed_submits"])], ("metrik", "değer"))
    print("\nSonuçlar")
    _table([(count, outcome) for outcome, count in summary["outcomes"].most_common()], ("adet", "sonuç"))
    print("\nATS / motor performansı")
    ats_rows = []
    for ats, counts in sorted(summary["by_ats"].items()):
        total, success = sum(counts.values()), sum(counts[name] for name in _SUBMITTED_OUTCOMES)
        ats_rows.append((ats, total, success, f"%{round(100 * success / total, 1)}" if total else "—"))
    _table(ats_rows, ("ATS veya motor", "terminal", "gönderilen", "oran"))
    print("\nAlan hataları")
    _table([(count, kind) for kind, count in summary["field_failures"].most_common(12)], ("adet", "alan türü"))
    if args.html:
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(_dashboard_html(summary), encoding="utf-8")
        print(f"\nHTML rapor yazıldı: {args.html}")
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


def cmd_fields(args: argparse.Namespace) -> int:
    """Which questions eat the time, and in which phase (field.timing)."""
    files = run_files(args.engine, args.runs)
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_job: dict[str, float] = defaultdict(float)
    for record in read_many(files):
        if record.get("event") != "field.timing":
            continue
        if args.job_id and str(record.get("job_id", "")) != str(args.job_id):
            continue
        by_label[str(record.get("label") or "?")[:60]].append(record)
        by_job[str(record.get("job_id") or "?")] += float(record.get("ms") or 0)
    if not by_label:
        print("field.timing kaydi yok (FieldClock'tan sonraki calismalarda olusur).")
        return 0
    rows = []
    for label, recs in by_label.items():
        total = sum(float(r.get("ms") or 0) for r in recs)
        phases = {p: sum(float(r.get(f"{p}_ms") or 0) for r in recs) for p in ("observe", "decide", "write", "other")}
        top = max(phases, key=phases.get)
        ai = sum(1 for r in recs if r.get("ai"))
        visits = sum(int(r.get("visits") or 1) for r in recs)
        rows.append((round(total / 1000, 1), len(recs), visits, round(total / len(recs) / 1000, 1),
                     f"{top} {round(phases[top] / 1000, 1)}", ai, label))
    rows.sort(reverse=True)
    print(f"\nAlan basina harcanan sure  ({len(files)} calisma)\n")
    _table(rows[: args.top], ("toplam_s", "form", "ziyaret", "ort_s", "baskin_faz", "AI", "alan"))
    print("\nEn uzun doldurulan ilanlar (alanlarin toplami)\n")
    _table([(round(ms / 1000, 1), job) for job, ms in sorted(by_job.items(), key=lambda x: -x[1])[:10]],
           ("toplam_s", "job_id"))
    print()
    return 0


def cmd_ai(args: argparse.Namespace) -> int:
    """Model calls: how long each route takes and how often it fails (ai.call)."""
    files = run_files(args.engine, args.runs)
    stats: dict[str, list[float]] = defaultdict(list)
    fails: Counter[str] = Counter()
    for record in read_many(files):
        if record.get("event") != "ai.call":
            continue
        model = str(record.get("model") or "?")
        stats[model].append(float(record.get("ms") or 0))
        if record.get("outcome") != "ok":
            fails[model] += 1
    if not stats:
        print("ai.call kaydi yok.")
        return 0
    rows = []
    for model, values in stats.items():
        values.sort()
        total = sum(values)
        rows.append((round(total / 1000, 1), len(values), fails[model], round(total / len(values) / 1000, 1),
                     round(values[min(len(values) - 1, int(len(values) * 0.95))] / 1000, 1), model))
    rows.sort(reverse=True)
    print(f"\nAI cagrilari  ({len(files)} calisma)\n")
    _table(rows[: args.top], ("toplam_s", "cagri", "hata", "ort_s", "p95_s", "model"))
    print()
    return 0


def cmd_steps(args: argparse.Namespace) -> int:
    """Where each step's seconds went, by phase and by site (step.timing)."""
    files = run_files(args.engine, args.runs)
    phases: dict[str, list[float]] = defaultdict(list)
    hosts: dict[str, list[float]] = defaultdict(list)
    for record in read_many(files):
        if record.get("event") != "step.timing":
            continue
        hosts[str(record.get("host") or "?")].append(float(record.get("ms") or 0))
        for name, ms in dict(record.get("phases") or {}).items():
            phases[name].append(float(ms))
    if not phases:
        print("step.timing kaydi yok.")
        return 0
    def rows_of(stats):
        out = []
        for name, values in stats.items():
            values.sort()
            total = sum(values)
            out.append((round(total / 1000, 1), len(values), round(total / len(values) / 1000, 2),
                        round(values[min(len(values) - 1, int(len(values) * 0.95))] / 1000, 1), name))
        return sorted(out, reverse=True)
    print(f"\nAdim fazlari  ({len(files)} calisma)\n")
    _table(rows_of(phases)[: args.top], ("toplam_s", "adet", "ort_s", "p95_s", "faz"))
    print("\nSiteye gore adim suresi\n")
    _table(rows_of(hosts)[: args.top], ("toplam_s", "adim", "ort_s", "p95_s", "site"))
    print()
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


#: Lines that say nothing about why one application stopped.
_JOB_NOISE = {"ORDERED-SCROLL", "PERF", "PERF-LI", "FEEDBACK", "AI-CONTEXT", "AI-PAYLOAD", "AI-HEALTH", "SKIP-TITLE", "SKIP-EASY"}


def _job_records(engine: str | None, job_id: str) -> Iterator[dict[str, Any]]:
    """Every record of one job, oldest first, from EVERY run.

    The lines are matched as bytes and only the matches are parsed: 300 MB of
    runs answer in seconds, where reading the last few runs missed the job.
    """
    needle = f'"job_id": "{job_id}"'.encode()
    for path in sorted(run_files(engine, None), key=lambda p: p.stat().st_mtime):
        data = path.read_bytes()
        at = data.find(needle)
        while at >= 0:
            end = data.find(b"\n", at)
            end = len(data) if end < 0 else end
            try:
                yield json.loads(data[data.rfind(b"\n", 0, at) + 1:end])
            except ValueError:
                pass
            at = data.find(needle, end)


def cmd_job(args: argparse.Namespace) -> int:
    found = 0
    run = ""
    for record in _job_records(args.engine, str(args.job_id)):
        found += 1
        if args.brief and (record.get("tag") in _JOB_NOISE or record.get("level") == "DEBUG"
                           or record.get("event") == "form.detected"):
            continue
        if record.get("run_id") != run:
            run = record.get("run_id")
            print(f"--- {run}")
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


def cmd_unattended(args: argparse.Namespace) -> int:
    """Gozetimsiz calisma: son (ya da verilen) klasorun raporu ve hata imzalari."""
    root = Path(__file__).resolve().parents[1] / "data" / "unattended"
    runs = sorted((d for d in root.glob("*") if d.is_dir()), reverse=True) if root.exists() else []
    if args.run:
        runs = [d for d in runs if d.name.startswith(args.run)]
    if not runs:
        print("gozetimsiz calisma yok (data/unattended/)")
        return 1
    run = runs[0]
    rows = []
    jobs = run / "jobs.jsonl"
    if jobs.exists():
        for line in jobs.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    if args.outcome:
        rows = [r for r in rows if str(r.get("outcome")) == args.outcome.upper()]
        _table([(r.get("time"), r.get("company", "")[:28], r.get("title", "")[:36], r.get("seconds"),
                 str(r.get("signature") or "")[:70], r.get("debug", "")) for r in rows],
               ("zaman", "sirket", "rol", "sn", "imza", "debug"))
        return 0
    report = run / "report.md"
    print(report.read_text(encoding="utf-8") if report.exists() else f"{run}: rapor henuz yok ({len(rows)} ilan)")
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

    p = sub.add_parser("dashboard", help="basvuru hunisi ve ATS kalite ozeti")
    p.add_argument("--runs", type=int, default=50)
    p.add_argument("--html", type=Path, help="bagimsiz HTML raporunun yazilacagi yol")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("unconfirmed", help="gonderildi ama dogrulanamadi")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_unconfirmed)

    p = sub.add_parser("form", help="algilanan form yapisi: her alan, tipi, secenekleri")
    p.add_argument("job_id", nargs="?", help="sadece bu ilanin formlari")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_form)

    p = sub.add_parser("fields", help="soru basina sure: hangi alan, hangi fazda zaman yedi")
    p.add_argument("--top", type=int, default=30)
    p.add_argument("--runs", type=int, default=50)
    p.add_argument("--job-id", dest="job_id", default="")
    p.set_defaults(func=cmd_fields)

    p = sub.add_parser("ai", help="AI cagrilari: model basina sure ve hata")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_ai)

    p = sub.add_parser("steps", help="adim basina sure: faz ve site kirilimi")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_steps)

    p = sub.add_parser("questions", help="cevap kaynaklari ve seni bloklayan sorular")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--runs", type=int, default=50)
    p.set_defaults(func=cmd_questions)

    p = sub.add_parser("job", help="tek bir ilanin tum kaydi")
    p.add_argument("--brief", action="store_true", help="olcum/gurultu satirlari olmadan")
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

    p = sub.add_parser("unattended", help="gozetimsiz calismanin raporu (--outcome LOOP ile filtre)")
    p.add_argument("--run", help="klasor adi on eki (orn 20261014)")
    p.add_argument("--outcome", help="SUBMITTED, CAPTCHA_PENDING, LOOP, TIMEOUT, HUNG, INCOMPLETE...")
    p.set_defaults(func=cmd_unattended)

    args = parser.parse_args()
    if not getattr(args, "func", None):
        args.top = 15
        return cmd_runs(args)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
