"""Every application that only waits for a CAPTCHA click, on one page.

    python tools/captcha_panel.py            write data/captcha_panel.html and open it
    python tools/captcha_panel.py --no-open  only write it
    python tools/captcha_panel.py --done ID [ID ...]   mark sent by hand

The form behind each link is complete; the run left it at the CAPTCHA
(captcha_policy=leave_open). Open, tick, send, then mark it --done so it leaves
the list. Newest first.
"""
from __future__ import annotations

import argparse
import html
import sqlite3
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "external_apply.db"
OUT = ROOT / "data" / "captcha_panel.html"


def rows(con: sqlite3.Connection) -> list[sqlite3.Row]:
    con.row_factory = sqlite3.Row
    return con.execute(
        "select linkedin_job_id, company, title, location, coalesce(final_url, external_url) as url, "
        "linkedin_url, updated_at from external_jobs where status = 'CAPTCHA_PENDING' "
        "order by updated_at desc"
    ).fetchall()


def write_panel(path: Path = OUT) -> tuple[Path, int]:
    con = sqlite3.connect(DB)
    items = rows(con)
    con.close()
    body = []
    for r in items:
        when = str(r["updated_at"] or "")[:16]
        url = html.escape(str(r["url"] or r["linkedin_url"] or ""))
        body.append(
            "<tr>"
            f"<td>{html.escape(when)}</td>"
            f"<td>{html.escape(str(r['company'] or ''))}</td>"
            f"<td><a href=\"{url}\" target=\"_blank\" rel=\"noopener\">{html.escape(str(r['title'] or 'ilan'))}</a></td>"
            f"<td>{html.escape(str(r['location'] or ''))}</td>"
            f"<td><code>{html.escape(str(r['linkedin_job_id']))}</code></td>"
            "</tr>"
        )
    page = f"""<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>CAPTCHA bekleyenler</title>
<style>
body{{font:14px/1.45 system-ui,sans-serif;margin:16px;background:#fafafa;color:#222}}
h1{{font-size:18px;margin:0 0 4px}} p{{margin:0 0 12px;color:#555}}
table{{border-collapse:collapse;width:100%;background:#fff}}
th,td{{border-bottom:1px solid #e5e5e5;padding:6px 8px;text-align:left;vertical-align:top}}
th{{background:#f0f0f0;position:sticky;top:0}} a{{color:#0a58ca}} tr:hover{{background:#f6f9ff}}
code{{font-size:12px;color:#666}}
</style></head><body>
<h1>CAPTCHA bekleyen başvurular: {len(items)}</h1>
<p>Form dolu; aç, CAPTCHA'yı işaretle, gönder. Gönderdiklerini listeden çıkarmak için:
<code>python tools/captcha_panel.py --done &lt;ID&gt; ...</code> · Güncellendi {time.strftime('%Y-%m-%d %H:%M')}</p>
<table><tr><th>Tarih</th><th>Şirket</th><th>İlan</th><th>Konum</th><th>ID</th></tr>
{''.join(body)}
</table></body></html>"""
    path.write_text(page, encoding="utf-8")
    return path, len(items)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--done", nargs="*", default=[])
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    if args.done:
        con = sqlite3.connect(DB)
        con.executemany(
            "update external_jobs set status='LOCAL_SUBMITTED', last_error='captcha sent by hand' "
            "where linkedin_job_id=? and status='CAPTCHA_PENDING'",
            [(str(i),) for i in args.done],
        )
        con.commit()
        con.close()
    path, count = write_panel()
    print(f"{count} ilan CAPTCHA bekliyor: {path}")
    if not args.no_open and not args.done:
        webbrowser.open(path.as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
