from __future__ import annotations

"""Turning verdicts into something a person reads in ten seconds.

The console output is the product; the HTML file is for opening links.  Both
answer the same question in the same order -- *what will cost me something if
I do not open it today* -- so the top of the list is never a rejection mail
and never a job alert, no matter how many of those arrived.
"""

import html
import re
from datetime import datetime, timedelta
from pathlib import Path

from .models import CATEGORY_LABEL_TR, OUTCOME_LABEL_TR, TriagedMail
from .timezones import local_now

BAR = "=" * 78
THIN = "-" * 78

_SUBJECT_PREFIX = re.compile(r"^\s*(re|fw|fwd|aw|antw|yan|ynt|vs)\s*:\s*", re.I)
_SUBJECT_NOISE = re.compile(r"[\W\d_]+", re.UNICODE)


def _thread_key(item: TriagedMail) -> tuple[str, ...]:
    """What makes two mails 'the same nagging thread'.

    micro1.ai sent "Still interested in moving forward?" four times and
    "Final reminder to complete your job application" four more, and the real
    report gave each its own block: eight of the top twenty entries were two
    messages. Reply prefixes, punctuation and digits are stripped so a
    reminder series collapses even when it is numbered.
    """
    subject = _SUBJECT_PREFIX.sub("", item.mail.subject or "")
    return (item.mail.from_email, _SUBJECT_NOISE.sub("", subject).casefold()[:70],
            item.triage.category, str(item.triage.meeting_at), str(item.triage.deadline),
            " ".join((item.mail.body or item.mail.snippet).split()))


def collapse_duplicates(items: list[TriagedMail]) -> list[tuple[TriagedMail, int]]:
    """(representative, how many were folded into it), original order kept.

    The representative is the one already ranked highest, because the list is
    sorted before this runs -- so a thread is shown at its most urgent, with
    the repeats counted rather than printed.
    """
    seen: dict[tuple[str, ...], int] = {}
    out: list[list] = []
    for item in items:
        key = _thread_key(item)
        if not key[1]:
            out.append([item, 0])
            continue
        index = seen.get(key)
        if index is None:
            seen[key] = len(out)
            out.append([item, 0])
        else:
            out[index][1] += 1
    return [(entry[0], entry[1]) for entry in out]


def _when(moment: datetime | None, *, now: datetime | None = None) -> str:
    if moment is None:
        return ""
    now = now or datetime.now()
    if moment.tzinfo is not None:
        moment = moment.replace(tzinfo=None)
    delta = moment - now
    stamp = moment.strftime("%d.%m %H:%M")
    days = delta.days
    if delta < timedelta(0):
        past = -delta
        if past < timedelta(hours=1):
            return f"{stamp} ({int(past.total_seconds() // 60)} dk once)"
        if past < timedelta(days=1):
            return f"{stamp} ({int(past.total_seconds() // 3600)} saat once)"
        return f"{stamp} ({past.days} gun once)"
    if delta < timedelta(hours=1):
        return f"{stamp} ({int(delta.total_seconds() // 60)} dk sonra)"
    if delta < timedelta(hours=24):
        return f"{stamp} (BUGUN, {int(delta.total_seconds() // 3600)} saat sonra)"
    if days <= 1:
        return f"{stamp} (YARIN)"
    return f"{stamp} ({days} gun sonra)"


def _sender(item: TriagedMail) -> str:
    mail = item.mail
    name = mail.from_name or mail.from_email
    company = item.triage.company
    if company and company.casefold() not in name.casefold():
        return f"{name} - {company}"
    return name


def _headline(item: TriagedMail) -> str:
    triage = item.triage
    if triage.missed:
        return "KACIRILMIS GORUSME"
    return CATEGORY_LABEL_TR.get(triage.category, triage.category)


def console(
    items: list[TriagedMail],
    *,
    min_score: int = 55,
    account: str = "",
    stats: dict | None = None,
    show_all: bool = False,
) -> str:
    """The report as printable text."""
    now = local_now().replace(tzinfo=None)
    lines: list[str] = []
    lines.append(BAR)
    header = f"GELEN KUTUSU TRIYAJI  -  {now.strftime('%d.%m.%Y %H:%M')}"
    if account:
        header += f"  ({account})"
    lines.append(header)
    lines.append(BAR)

    if not items:
        lines.append("")
        lines.append("Yeni e-posta yok.")
        lines.append("")
        return "\n".join(lines)

    skipped = [item for item in items if item.triage.off_topic]
    items = [item for item in items if not item.triage.off_topic]
    if not items:
        lines.append("")
        lines.append("Ise dair yeni e-posta yok.")
        if skipped:
            lines.append(f"({len(skipped)} is disi e-posta hic degerlendirilmedi.)")
        lines.append("")
        return "\n".join(lines)

    folded = collapse_duplicates(items)
    repeats = {id(item): count for item, count in folded}
    items = [item for item, _ in folded]

    important = [item for item in items if item.triage.score >= min_score]
    rest = [item for item in items if item.triage.score < min_score]

    missed = [item for item in important if item.triage.missed]
    urgent = [
        item for item in important
        if not item.triage.missed and item.triage.score >= 85
    ]
    normal = [item for item in important if item.triage.score < 85 and not item.triage.missed]

    if missed:
        lines.append("")
        lines.append("!!! KACIRILMIS / GECMIS GORUSME " + "!" * 44)
        for item in missed:
            lines.extend(_block(item, now, marker="!!", repeats=repeats.get(id(item), 0)))

    if urgent:
        lines.append("")
        lines.append(">>> ONCE BUNLARA BAK " + ">" * 54)
        for item in urgent:
            lines.extend(_block(item, now, marker=">>", repeats=repeats.get(id(item), 0)))

    if normal:
        lines.append("")
        lines.append("--- BAKMAYA DEGER " + "-" * 58)
        for item in normal:
            lines.extend(_block(item, now, marker="  ", repeats=repeats.get(id(item), 0)))

    if show_all and rest:
        lines.append("")
        lines.append("... GERISI " + "." * 65)
        for item in rest:
            lines.extend(_block(item, now, marker="  ", compact=True, repeats=repeats.get(id(item), 0)))
    elif rest:
        lines.append("")
        counts: dict[str, int] = {}
        for item in rest:
            key = CATEGORY_LABEL_TR.get(item.triage.category, item.triage.category)
            counts[key] = counts.get(key, 0) + 1
        summary = ", ".join(f"{count} {name.lower()}" for name, count in sorted(counts.items(), key=lambda kv: -kv[1]))
        lines.append(f"Bakmaya degmeyen {len(rest)} e-posta gizlendi: {summary}")
        lines.append("Hepsini gormek icin: python mail_main.py --all")

    tally: dict[str, int] = {}
    for item in items:
        label = OUTCOME_LABEL_TR.get(item.triage.outcome, "")
        if label:
            tally[label] = tally.get(label, 0) + 1
    if tally:
        lines.append("")
        lines.append(THIN)
        order = ("ILERLEDI", "SENDE", "BEKLEMEDE", "RED")
        lines.append("SONUC: " + "  |  ".join(
            f"{name} {tally[name]}" for name in order if name in tally))

    if stats:
        lines.append("")
        lines.append(THIN)
        parts = [f"{stats.get('fetched', 0)} yeni e-posta incelendi"]
        if stats.get("skipped_known"):
            parts.append(f"{stats['skipped_known']} tanesi daha once bakilmisti")
        if skipped:
            parts.append(f"{len(skipped)} is disi e-posta atlandi")
        if stats.get("ai_calls"):
            failed = stats.get("ai_failures", 0)
            note = f"{stats['ai_calls']} AI cagrisi"
            if failed:
                note += f" ({failed} basarisiz)"
            parts.append(note)
        lines.append(" | ".join(parts))

    lines.append("")
    return "\n".join(lines)


def _block(item: TriagedMail, now: datetime, *, marker: str = "  ",
           compact: bool = False, repeats: int = 0) -> list[str]:
    mail, triage = item.mail, item.triage
    lines: list[str] = [""]
    received = mail.date.strftime("%d.%m %H:%M") if mail.date else "?"
    unread = "" if mail.seen else " [OKUNMADI]"
    outcome = OUTCOME_LABEL_TR.get(triage.outcome, "")
    tag = f"{outcome} | " if outcome else ""
    lines.append(f"{marker} [{triage.score:3d}] {tag}{_headline(item)}{unread}   {received}")
    lines.append(f"      {_sender(item)}")
    again = f"   (+{repeats} ayni konuda daha)" if repeats else ""
    lines.append(f"      Konu: {mail.subject[:90]}{again}")

    if compact:
        return lines

    if triage.summary:
        lines.append(f"      -> {triage.summary[:150]}")
    if triage.meeting_at is not None:
        label = "GORUSME" if not triage.missed else "GECMIS GORUSME"
        lines.append(f"      {label}: {_when(triage.meeting_at, now=now)}")
    if triage.deadline is not None:
        lines.append(f"      SON TARIH: {_when(triage.deadline, now=now)}")
    if triage.meeting_link:
        lines.append(f"      Baglanti: {triage.meeting_link[:100]}")
    if triage.action:
        lines.append(f"      YAPILACAK: {triage.action}")
    return lines


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

_CSS = """
:root { color-scheme: light dark; --bg:#f7f7f5; --card:#fff; --ink:#1d1d1f;
        --muted:#6b6b70; --line:#e3e3e0; --hot:#c0392b; --warm:#c47f17;
        --cool:#2f6f4f; --dim:#8a8a8f; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#16161a; --card:#1e1e24; --ink:#ececf1; --muted:#a0a0aa;
          --line:#2e2e36; --hot:#ff6b5e; --warm:#e0a944; --cool:#5fbd8c;
          --dim:#75757e; } }
* { box-sizing:border-box; }
body { margin:0; padding:28px 20px 60px; background:var(--bg); color:var(--ink);
       font:15px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif; }
.wrap { max-width:860px; margin:0 auto; }
h1 { font-size:20px; margin:0 0 4px; }
.sub { color:var(--muted); font-size:13px; margin-bottom:26px; }
h2 { font-size:13px; letter-spacing:.08em; text-transform:uppercase;
     color:var(--muted); margin:30px 0 10px; font-weight:600; }
.card { background:var(--card); border:1px solid var(--line); border-left-width:4px;
        border-radius:10px; padding:14px 16px; margin-bottom:10px; }
.card.hot { border-left-color:var(--hot); }
.card.warm { border-left-color:var(--warm); }
.card.cool { border-left-color:var(--cool); }
.card.dim { border-left-color:var(--line); opacity:.72; }
.top { display:flex; gap:10px; align-items:baseline; flex-wrap:wrap; }
.tag { font-size:11px; font-weight:700; letter-spacing:.05em; padding:2px 7px;
       border-radius:5px; background:var(--line); color:var(--ink); }
.tag.hot { background:var(--hot); color:#fff; }
.score { font-variant-numeric:tabular-nums; color:var(--muted); font-size:12px; }
.when { margin-left:auto; color:var(--muted); font-size:12px; }
.subject { font-weight:600; margin:6px 0 2px; }
.from { color:var(--muted); font-size:13px; }
.summary { margin:8px 0 0; }
.meta { margin-top:8px; font-size:13px; }
.meta div { margin-top:3px; }
.meta b { font-weight:600; }
.unread { color:var(--hot); font-weight:700; font-size:11px; }
a { color:inherit; }
.foot { margin-top:34px; color:var(--dim); font-size:12px; }
"""


def _tone(item: TriagedMail) -> str:
    score = item.triage.score
    if item.triage.missed or score >= 85:
        return "hot"
    if score >= 70:
        return "warm"
    if score >= 55:
        return "cool"
    return "dim"


def html_report(
    items: list[TriagedMail],
    *,
    min_score: int = 55,
    account: str = "",
    stats: dict | None = None,
) -> str:
    now = local_now().replace(tzinfo=None)
    esc = html.escape

    def card(item: TriagedMail) -> str:
        mail, triage = item.mail, item.triage
        received = mail.date.strftime("%d.%m %H:%M") if mail.date else ""
        bits = [f'<div class="card {_tone(item)}">']
        tag_class = "tag hot" if triage.missed or triage.score >= 85 else "tag"
        bits.append('<div class="top">')
        bits.append(f'<span class="{tag_class}">{esc(_headline(item))}</span>')
        bits.append(f'<span class="score">{triage.score}</span>')
        if not mail.seen:
            bits.append('<span class="unread">OKUNMADI</span>')
        bits.append(f'<span class="when">{esc(received)}</span>')
        bits.append("</div>")
        again = repeats.get(id(item), 0)
        tail = f' <span class="score">+{again} tekrar</span>' if again else ""
        bits.append(f'<div class="subject">{esc(mail.subject[:160])}{tail}</div>')
        bits.append(f'<div class="from">{esc(_sender(item))} &lt;{esc(mail.from_email)}&gt;</div>')
        if triage.summary:
            bits.append(f'<p class="summary">{esc(triage.summary[:240])}</p>')
        meta: list[str] = []
        if triage.meeting_at is not None:
            label = "Gecmis gorusme" if triage.missed else "Gorusme"
            meta.append(f"<div><b>{label}:</b> {esc(_when(triage.meeting_at, now=now))}</div>")
        if triage.deadline is not None:
            meta.append(f"<div><b>Son tarih:</b> {esc(_when(triage.deadline, now=now))}</div>")
        if triage.action:
            meta.append(f"<div><b>Yapilacak:</b> {esc(triage.action)}</div>")
        if triage.meeting_link:
            link = esc(triage.meeting_link)
            meta.append(f'<div><b>Baglanti:</b> <a href="{link}">{link[:80]}</a></div>')
        if meta:
            bits.append('<div class="meta">' + "".join(meta) + "</div>")
        bits.append("</div>")
        return "".join(bits)

    items = [item for item in items if not item.triage.off_topic]

    folded = collapse_duplicates(items)
    repeats = {id(item): count for item, count in folded}
    items = [item for item, _ in folded]

    important = [item for item in items if item.triage.score >= min_score]
    rest = [item for item in items if item.triage.score < min_score]
    groups = (
        ("Kacirilmis gorusme", [i for i in important if i.triage.missed]),
        ("Once bunlara bak", [i for i in important if not i.triage.missed and i.triage.score >= 85]),
        ("Bakmaya deger", [i for i in important if not i.triage.missed and i.triage.score < 85]),
        ("Gerisi", rest),
    )

    body = [
        "<!doctype html><html lang='tr'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>Gelen kutusu triyaji {now.strftime('%d.%m.%Y')}</title>",
        f"<style>{_CSS}</style></head><body><div class='wrap'>",
        f"<h1>Gelen kutusu triyaji</h1>",
        f"<div class='sub'>{esc(account)} &middot; {now.strftime('%d.%m.%Y %H:%M')}</div>",
    ]
    for title, group in groups:
        if not group:
            continue
        body.append(f"<h2>{esc(title)} ({len(group)})</h2>")
        body.extend(card(item) for item in group)
    if stats:
        body.append(
            f"<div class='foot'>{stats.get('fetched', 0)} yeni e-posta incelendi, "
            f"{stats.get('ai_calls', 0)} AI cagrisi.</div>"
        )
    body.append("</div></body></html>")
    return "".join(body)


def write_html(
    items: list[TriagedMail],
    directory: Path,
    *,
    min_score: int = 55,
    account: str = "",
    stats: dict | None = None,
) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"triage_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
    path.write_text(
        html_report(items, min_score=min_score, account=account, stats=stats),
        encoding="utf-8",
    )
    latest = directory / "latest.html"
    try:
        latest.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    except Exception:
        pass
    return path
