"""Render the skills-gap analysis as a single self-contained HTML page.

The page is opened from the GUI and from the apply run itself, so it has to
work with no server, no network and no build step: one file, inline CSS, a few
lines of inline script for filtering and sorting.

``build_report`` writes the HTML.  ``export_json`` and ``export_csv`` write the
same numbers in machine-readable form, for anyone who would rather look at
them in a spreadsheet.
"""

from __future__ import annotations

import csv
import datetime as _dt
import html
import json
from collections import Counter
from pathlib import Path

from app.tech_analysis import (
    Analysis,
    AdvertFit,
    CategoryScore,
    Demand,
    category_label,
    collect,
)
from . import obs

_ROOT = Path(__file__).resolve().parents[1]
OUTPUT = _ROOT / "data" / "tech_report.html"
JSON_OUTPUT = _ROOT / "data" / "tech_report.json"
CSV_OUTPUT = _ROOT / "data" / "tech_report.csv"

_CSS = """
:root{--bg:#0f1115;--panel:#171a21;--line:#262b36;--txt:#e6e9ef;--dim:#9aa4b5;
      --gap:#e5534b;--mid:#d9a441;--ok:#3fb950;--bar:#2f81f7;--soft:#0b0d12}
*{box-sizing:border-box}
body{margin:0;padding:32px 32px 64px;background:var(--bg);color:var(--txt);
     font:15px/1.55 "Segoe UI",system-ui,sans-serif}
h1{margin:0 0 4px;font-size:24px}
h2{margin:38px 0 12px;font-size:17px;color:var(--dim);font-weight:600;
   text-transform:uppercase;letter-spacing:.06em}
.sub{color:var(--dim);margin-bottom:24px;font-size:13px}
nav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:26px}
nav a{color:var(--dim);text-decoration:none;font-size:12.5px;padding:4px 10px;
      border:1px solid var(--line);border-radius:20px;background:var(--panel)}
nav a:hover{color:var(--txt);border-color:var(--bar)}
.cards{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;
      padding:14px 18px;min-width:136px}
.card b{display:block;font-size:26px;line-height:1.2}
.card span{color:var(--dim);font-size:12px}
table{width:100%;border-collapse:collapse;background:var(--panel);
      border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:9px 12px;text-align:left;border-bottom:1px solid var(--line);
      font-size:14px;vertical-align:middle}
th{color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.05em;
   cursor:pointer;user-select:none;white-space:nowrap}
th:hover{color:var(--txt)}
tr:last-child td{border-bottom:none}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.small{color:var(--dim);font-size:12.5px}
a.job{color:var(--txt);text-decoration:none;border-bottom:1px dotted var(--line)}
a.job:hover{color:var(--bar)}
.track{background:var(--soft);border-radius:4px;height:9px;min-width:80px;overflow:hidden}
.fill{height:100%;border-radius:4px}
.tag{display:inline-block;padding:1px 8px;border-radius:20px;font-size:11px;
     font-weight:600;white-space:nowrap}
.t-gap{background:rgba(229,83,75,.16);color:var(--gap)}
.t-mid{background:rgba(217,164,65,.16);color:var(--mid)}
.t-ok{background:rgba(63,185,80,.16);color:var(--ok)}
.t-dim{background:rgba(154,164,181,.14);color:var(--dim)}
.wrap{overflow-x:auto}
.note{color:var(--dim);font-size:12.5px;margin:10px 0 0}
.filter{background:var(--panel);border:1px solid var(--line);border-radius:8px;
        color:var(--txt);padding:7px 11px;font-size:13px;margin-bottom:10px;
        width:260px;max-width:100%;font-family:inherit}
.filter:focus{outline:none;border-color:var(--bar)}
code{background:var(--soft);border:1px solid var(--line);border-radius:6px;
     padding:1px 6px;font-size:12.5px;color:var(--txt)}
pre{background:var(--soft);border:1px solid var(--line);border-radius:10px;
    padding:14px;overflow-x:auto;font-size:12.5px;color:var(--dim);margin:12px 0 0}
@media(max-width:640px){body{padding:16px 16px 48px}}
"""

_JS = """
document.querySelectorAll('table').forEach(function(table){
  table.querySelectorAll('th').forEach(function(head, column){
    head.addEventListener('click', function(){
      var rows = Array.from(table.tBodies[0].rows);
      var down = head.dataset.desc !== '1';
      head.dataset.desc = down ? '1' : '0';
      rows.sort(function(a, b){
        var x = a.cells[column], y = b.cells[column];
        var nx = parseFloat((x.dataset.sort || x.textContent).replace(',', '.'));
        var ny = parseFloat((y.dataset.sort || y.textContent).replace(',', '.'));
        if (!isNaN(nx) && !isNaN(ny)) return down ? ny - nx : nx - ny;
        var sx = (x.dataset.sort || x.textContent).trim();
        var sy = (y.dataset.sort || y.textContent).trim();
        return down ? sy.localeCompare(sx, 'tr') : sx.localeCompare(sy, 'tr');
      });
      rows.forEach(function(row){ table.tBodies[0].appendChild(row); });
    });
  });
});
document.querySelectorAll('.filter').forEach(function(box){
  box.addEventListener('input', function(){
    var needle = box.value.toLocaleLowerCase('tr');
    var table = document.getElementById(box.dataset.target);
    if (!table) return;
    Array.from(table.tBodies[0].rows).forEach(function(row){
      row.style.display =
        row.textContent.toLocaleLowerCase('tr').indexOf(needle) === -1 ? 'none' : '';
    });
  });
});
"""


def _esc(value) -> str:
    return html.escape(str(value or ""))


def _bar(value: float, top: float, colour: str) -> str:
    width = 0 if top <= 0 else max(3, round(value / top * 100))
    return (
        f'<div class="track"><div class="fill" '
        f'style="width:{width}%;background:{colour}"></div></div>'
    )


def _table(table_id: str, head: str, body: str, *, filterable: bool = False) -> str:
    if not body:
        return '<p class="note">Henüz yeterli veri yok.</p>'
    box = (
        f'<input class="filter" data-target="{table_id}" placeholder="Filtrele…">'
        if filterable else ""
    )
    return (
        f'{box}<div class="wrap"><table id="{table_id}"><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def _level(entry: Demand) -> tuple[str, str]:
    years = entry.my_years or 0.0
    if years and entry.shortfall == 0:
        return "t-ok", f"{years:g} yıl"
    if years > 0:
        return "t-mid", f"{years:g} yıl"
    # Nothing found is not the same as nothing known: it means no profile
    # entry, no work description, no cover letter and no past answer ever
    # mentioned it. That is often a CV gap rather than a skills gap.
    return "t-gap", "kayıtsız"


def _gap_table(rows: list[Demand]) -> str:
    if not rows:
        return '<p class="note">Şu an kapatılacak belirgin bir açık görünmüyor.</p>'
    top = max(entry.gap for entry in rows)
    body = []
    for entry in rows:
        cls, label = _level(entry)
        colour = {"t-ok": "var(--ok)", "t-mid": "var(--mid)"}.get(cls, "var(--gap)")
        partners = ", ".join(name for name, _ in entry.partners.most_common(3))
        need = f"{entry.need_years:g} yıl" if entry.need_years else "—"
        must = f"{round(entry.must_share * 100)}%" if entry.adverts else "—"
        body.append(
            f"<tr><td>{_esc(entry.name)}</td>"
            f'<td><span class="tag {cls}">{label}</span></td>'
            f'<td class="num">{entry.demand:g}</td>'
            f'<td class="num">{must}</td>'
            f'<td class="num">{need}</td>'
            f'<td class="num">{entry.gap:g}</td>'
            f'<td data-sort="{entry.gap}">{_bar(entry.gap, top, colour)}</td>'
            f'<td class="small">{_esc(partners) or "—"}</td>'
            f'<td class="small">{_esc(category_label(entry.category))}</td></tr>'
        )
    head = (
        "<th>Teknoloji</th><th>Sende</th><th>Talep</th><th>Zorunlu</th>"
        "<th>İstenen</th><th>Açık</th><th></th><th>Yanında istenenler</th><th>Alan</th>"
    )
    return _table("gaps", head, "".join(body), filterable=True)


def _strength_table(rows: list[Demand]) -> str:
    if not rows:
        return '<p class="note">Henüz yeterli veri yok.</p>'
    top = max(entry.demand for entry in rows)
    body = "".join(
        f"<tr><td>{_esc(entry.name)}</td>"
        f'<td class="num">{(entry.my_years or 0):g} yıl</td>'
        f'<td class="num">{entry.demand:g}</td>'
        f'<td class="num">{entry.adverts}</td>'
        f'<td class="num">{entry.questions}</td>'
        f'<td data-sort="{entry.demand}">{_bar(entry.demand, top, "var(--ok)")}</td></tr>'
        for entry in rows
    )
    head = ("<th>Teknoloji</th><th>Deneyimin</th><th>Talep</th><th>İlan</th>"
            "<th>Soru</th><th></th>")
    return _table("strengths", head, body)


def _must_table(rows: list[Demand]) -> str:
    if not rows:
        return (
            '<p class="note">Zorunlu/artı ayrımı ilan metinleri biriktikçe '
            "anlamlanır; her başvuruda bir ilan yakalanıyor.</p>"
        )
    body = []
    for entry in rows:
        share = round(entry.must_share * 100)
        cls = "t-gap" if share >= 70 else ("t-mid" if share >= 40 else "t-dim")
        body.append(
            f"<tr><td>{_esc(entry.name)}</td>"
            f'<td class="num">{entry.adverts}</td>'
            f'<td class="num">{entry.required_in}</td>'
            f'<td class="num">{entry.optional_in}</td>'
            f'<td class="num" data-sort="{share}">'
            f'<span class="tag {cls}">{share}%</span></td>'
            f'<td data-sort="{share}">{_bar(share, 100, "var(--bar)")}</td></tr>'
        )
    head = ("<th>Teknoloji</th><th>İlan</th><th>Zorunlu</th><th>Artı</th>"
            "<th>Zorunluluk</th><th></th>")
    return _table("must", head, "".join(body), filterable=True)


def _fit_table(fits: list[AdvertFit]) -> str:
    if not fits:
        return '<p class="note">Henüz ilan metni yakalanmadı.</p>'
    body = []
    for item in fits:
        if item.scored:
            cls = "t-ok" if item.fit >= 75 else ("t-mid" if item.fit >= 50 else "t-gap")
            score = f'<span class="tag {cls}">{item.fit}%</span>'
            order = item.fit
        else:
            score = '<span class="tag t-dim">az veri</span>'
            order = -1
        title = _esc(item.title) or f"İlan {_esc(item.job_id)}"
        link = (
            f'<a class="job" target="_blank" rel="noopener" '
            f'href="https://www.linkedin.com/jobs/view/{_esc(item.job_id)}/">{title}</a>'
        )
        missing = ", ".join(item.missing[:6]) or "—"
        where = " · ".join(part for part in (item.country, item.mode) if part) or "—"
        body.append(
            f"<tr><td>{link}</td>"
            f'<td class="small">{_esc(item.company) or "—"}</td>'
            f'<td class="small">{_esc(where)}</td>'
            f'<td class="small">{_esc(item.family)}</td>'
            f'<td class="small">{_esc(item.level)}</td>'
            f'<td class="num" data-sort="{order}">{score}</td>'
            f'<td class="num">{len(item.have)}/{len(item.wanted)}</td>'
            f'<td class="small">{_esc(missing)}</td></tr>'
        )
    head = ("<th>İlan</th><th>Şirket</th><th>Yer</th><th>Alan</th><th>Kıdem</th>"
            "<th>Uyum</th><th>Eşleşen</th><th>Sende olmayanlar</th>")
    return _table("fits", head, "".join(body), filterable=True)


def _learning_table(analysis: Analysis) -> str:
    """What each missing technology is worth in adverts, not in demand score."""
    steps = analysis.learning_path()
    scored = [item for item in analysis.fits if item.scored]
    if not steps or not scored:
        return ('<p class="note">Teknolojinin kaç ilan açtığını ölçmek için '
                "henüz yeterli sayıda puanlanmış ilan yok.</p>")
    start = round(sum(item.fit for item in scored) / len(scored), 1)
    above = sum(1 for item in scored if item.fit >= 80)
    top = max(step.gain for step in steps) or 1
    body = []
    for index, step in enumerate(steps, 1):
        cls = "t-ok" if step.unlocked >= 10 else ("t-mid" if step.unlocked else "t-dim")
        body.append(
            f'<tr><td class="num">{index}</td><td>{_esc(step.name)}</td>'
            f'<td class="small">{_esc(category_label(step.category))}</td>'
            f'<td class="num">{step.adverts}</td>'
            f'<td class="num">{round(step.must_share * 100)}%</td>'
            f'<td class="num">+{step.gain:g}</td>'
            f'<td data-sort="{step.gain}">{_bar(step.gain, top, "var(--bar)")}</td>'
            f'<td class="num">{step.average_fit:g}%</td>'
            f'<td class="num"><span class="tag {cls}">'
            f'{("+" + str(step.unlocked)) if step.unlocked else "—"}</span></td>'
            f'<td class="num">{step.total_unlocked}</td></tr>'
        )
    head = ("<th>#</th><th>Teknoloji</th><th>Alan</th><th>İlan</th><th>Zorunlu</th>"
            "<th>Katkı</th><th></th><th>Ortalama uyum</th><th>%80'i geçen</th>"
            "<th>Toplam</th>")
    return (
        _table("learning", head, "".join(body))
        + f'<p class="note">{len(scored)} puanlanan ilan, ortalama uyum '
        f"<b>%{start}</b>, bunların <b>{above}</b> tanesi zaten %80 ve üzeri. "
        f"Listedeki {len(steps)} teknolojinin hepsi öğrenilirse ortalama uyum "
        f"<b>%{steps[-1].average_fit:g}</b>, %80'i geçen ilan sayısı "
        f"<b>{steps[-1].total_unlocked}</b> olur.<br>"
        "Bu tablo talep skorunu değil, <b>yakalanan ilanların kendisini</b> "
        "ölçer: her ilan, o teknoloji sendeymiş gibi yeniden puanlanır. "
        "<b>Katkı</b> ortalama uyuma eklediği puandır ve sıradan bağımsızdır. "
        "<b>%80'i geçen</b> ise kümülatiftir — bir ilanın eşiği aşması için "
        "eksiklerinin tamamının kapanması gerekir, o yüzden üstündeki "
        "satırlara bağlıdır. Zaten bildiğin ama hiçbir yere yazmadığın bir "
        "satır burada bilmediğin biri gibi görünür; öyleyse ucuz çözüm CV.</p>"
    )


def _category_table(rows: list[CategoryScore]) -> str:
    """Where whole areas of work stand, not one technology at a time."""
    if not rows:
        return '<p class="note">Henüz yeterli veri yok.</p>'
    top = max(row.demand for row in rows) or 1
    body = []
    for row in rows:
        share = round(row.coverage * 100)
        cls = "t-ok" if share >= 70 else ("t-mid" if share >= 35 else "t-gap")
        body.append(
            f"<tr><td>{_esc(row.label)}</td>"
            f'<td class="num">{row.demand:g}</td>'
            f'<td data-sort="{row.demand}">{_bar(row.demand, top, "var(--bar)")}</td>'
            f'<td class="num">{row.covered}/{row.total}</td>'
            f'<td class="num" data-sort="{share}">'
            f'<span class="tag {cls}">{share}%</span></td>'
            f'<td class="num">{row.gap:g}</td></tr>'
        )
    head = ("<th>Alan</th><th>Talep</th><th></th><th>Sende</th>"
            "<th>Kapsam</th><th>Toplam açık</th>")
    return _table("categories", head, "".join(body))


def _off_target_note(analysis: Analysis) -> str:
    """A blunt count of adverts the dictionary barely recognised anything in."""
    stray = analysis.off_target()
    if not stray or not analysis.adverts:
        return ""
    share = round(len(stray) / analysis.adverts * 100)
    examples = ", ".join(
        html.escape(item.title or item.job_id) for item in stray[:4]
    )
    return (
        f'<p class="note"><b>{len(stray)} ilan (%{share})</b> tanınan neredeyse '
        f"hiç teknoloji içermiyor: {examples}. Bunlar ya başka bir disiplinden "
        "(gömülü, mekanik, satış) ya da sözlüğün bilmediği bir dilde yazılmış. "
        "Oran yüksekse arama filtresi başvuru hakkını boşa harcıyor demektir.</p>"
    )


def _counter_table(table_id: str, label: str, counter: Counter, colour: str) -> str:
    rows = [item for item in counter.most_common() if item[1]]
    if not rows:
        return '<p class="note">Henüz yeterli veri yok.</p>'
    top = rows[0][1]
    body = "".join(
        f"<tr><td>{_esc(name)}</td><td class=\"num\">{count}</td>"
        f'<td data-sort="{count}">{_bar(count, top, colour)}</td></tr>'
        for name, count in rows
    )
    return _table(table_id, f"<th>{label}</th><th>İlan</th><th></th>", body)


def _by_country(analysis: Analysis) -> str:
    countries: dict[str, Counter] = {}
    for entry in analysis.demand.values():
        for country, count in entry.countries.items():
            countries.setdefault(country, Counter())[entry.name] += count
    if not countries:
        return (
            '<p class="note">Ülke kırılımı ilan metinleri biriktikçe dolacak '
            "(her başvuruda bir ilan yakalanıyor).</p>"
        )
    body = []
    order = sorted(
        countries.items(),
        key=lambda kv: (-analysis.countries.get(kv[0], 0), -sum(kv[1].values())),
    )
    for country, counter in order:
        top = ", ".join(f"{name} ({count})" for name, count in counter.most_common(8))
        body.append(
            f"<tr><td>{_esc(country)}</td>"
            f'<td class="num">{analysis.countries.get(country, 0)}</td>'
            f'<td class="small">{_esc(top)}</td></tr>'
        )
    head = "<th>Ülke</th><th>İlan</th><th>En çok istenen teknolojiler</th>"
    return _table("countries", head, "".join(body), filterable=True)


def _unknown_table(rows: list) -> str:
    if not rows:
        return (
            '<p class="note">Sözlüğün kaçırdığı sık terim bulunamadı. Liste ilan '
            "sayısı arttıkça dolar.</p>"
        )
    body = "".join(
        f"<tr><td><code>{_esc(item.term)}</code></td>"
        f'<td class="num">{item.adverts}</td>'
        f'<td class="small">{_esc(item.example) or "—"}</td>'
        f'<td class="small">{_esc(item.context) or "—"}</td></tr>'
        for item in rows
    )
    return (
        _table("unknown",
               "<th>Terim</th><th>İlan</th><th>Örnek ilan</th><th>Geçtiği satır</th>",
               body, filterable=True)
        + '<p class="note">Bunlar sözlükte karşılığı olmayan, ilanların kendi '
        "kullandığı terimler. <b>Teknoloji Analizi penceresindeki Sözlük "
        "sekmesinden</b> tek tıkla ekleyebilir veya bir daha görünmemek üzere "
        "gizleyebilirsin; eklediklerin <code>data/tech_dictionary.json</code> "
        "dosyasına yazılır ve yerleşik tablonun üstüne biner.</p>"
    )


def _summary(analysis: Analysis) -> str:
    scored = [item for item in analysis.fits if item.scored]
    average = round(sum(item.fit for item in scored) / len(scored)) if scored else 0
    asked = len([entry for entry in analysis.demand.values() if entry.demand])
    covered = len([
        entry for entry in analysis.demand.values()
        if entry.demand and (entry.my_years or 0) > 0
    ])
    cards = [
        (analysis.adverts, "yakalanan ilan metni"),
        (analysis.questions, "işveren sorusu"),
        (asked, "talep edilen teknoloji"),
        (f"{covered}/{asked}", "sende olan"),
        (f"%{average}" if scored else "—", "ortalama ilan uyumun"),
    ]
    return '<div class="cards">' + "".join(
        f'<div class="card"><b>{_esc(value)}</b><span>{_esc(label)}</span></div>'
        for value, label in cards
    ) + "</div>"


def _payload(analysis: Analysis) -> dict:
    """The report as plain data, for JSON/CSV export."""
    return {
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "adverts": analysis.adverts,
        "questions": analysis.questions,
        "categories": [
            {
                "key": row.key,
                "label": row.label,
                "demand": row.demand,
                "gap": row.gap,
                "covered": row.covered,
                "total": row.total,
                "coverage": round(row.coverage, 3),
            }
            for row in analysis.categories()
        ],
        "technologies": [
            {
                "name": entry.name,
                "category": entry.category,
                "category_label": category_label(entry.category),
                "demand": entry.demand,
                "gap": entry.gap,
                "adverts": entry.adverts,
                "required_in": entry.required_in,
                "optional_in": entry.optional_in,
                "must_share": round(entry.must_share, 3),
                "questions": entry.questions,
                "need_years": entry.need_years,
                "my_years": entry.my_years,
                "partners": dict(entry.partners.most_common(5)),
                "countries": dict(entry.countries),
            }
            for entry in sorted(analysis.demand.values(), key=lambda e: -e.demand)
            if entry.demand
        ],
        "adverts_detail": [
            {
                "job_id": item.job_id,
                "title": item.title,
                "company": item.company,
                "country": item.country,
                "mode": item.mode,
                "family": item.family,
                "level": item.level,
                "fit": item.fit if item.scored else None,
                "off_target": item.off_target,
                "wanted": item.wanted,
                "missing": item.missing,
                "years_asked": item.years_asked,
                "captured_at": item.captured_at,
            }
            for item in analysis.fits
        ],
        "countries": dict(analysis.countries),
        "modes": dict(analysis.modes),
        "languages": dict(analysis.languages),
        "levels": dict(analysis.levels),
        "advert_families": dict(analysis.advert_families),
        "families": dict(analysis.families),
        "learning_path": [
            {
                "name": step.name,
                "category": step.category,
                "adverts": step.adverts,
                "must_share": round(step.must_share, 3),
                "gain": step.gain,
                "average_fit": step.average_fit,
                "unlocked": step.unlocked,
                "total_unlocked": step.total_unlocked,
            }
            for step in analysis.learning_path()
        ],
        "unknown_terms": [
            {"term": item.term, "adverts": item.adverts,
             "example": item.example, "context": item.context}
            for item in analysis.unknown
        ],
    }


def export_json(analysis: Analysis | None = None, output: Path | None = None) -> Path:
    """Write the whole analysis as JSON."""
    target = output or JSON_OUTPUT
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(_payload(analysis or collect()), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def export_csv(analysis: Analysis | None = None, output: Path | None = None) -> Path:
    """Write one row per technology, for a spreadsheet."""
    data = _payload(analysis or collect())
    target = output or CSV_OUTPUT
    target.parent.mkdir(parents=True, exist_ok=True)
    columns = ["name", "category", "demand", "gap", "adverts", "required_in",
               "optional_in", "must_share", "questions", "need_years", "my_years"]
    # Excel opens a UTF-8 CSV correctly only when it starts with a BOM.
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in data["technologies"]:
            writer.writerow(row)
    return target


def build_report(
    output: Path | None = None,
    analysis: Analysis | None = None,
    *,
    repair: bool = True,
) -> Path:
    """Regenerate the HTML report and return its path.

    ``repair`` fills in metadata missing from adverts captured before it was
    recorded.  It writes to the same database an apply run is using, so the
    run itself asks for it to be skipped and the report falls back to reading
    the metadata through a join.
    """
    if repair and analysis is None:
        try:
            from app.job_corpus import backfill_metadata

            backfill_metadata()
        except Exception as _obs_exc:  # noqa: BLE001 - the join covers it either way
            obs.swallowed(_obs_exc, "build_report")
    analysis = analysis or collect()
    target = output or OUTPUT
    target.parent.mkdir(parents=True, exist_ok=True)

    # One advert is an anecdote: a 100% requirement rate off a single sighting
    # would sit at the top of the table and mean nothing.
    must_rows = sorted(
        (entry for entry in analysis.demand.values() if entry.adverts >= 2),
        key=lambda entry: (-entry.must_share, -entry.adverts),
    )
    stamp = _dt.datetime.now().strftime("%d.%m.%Y %H:%M")

    page = f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Teknoloji ve Beceri Açığı Analizi</title><style>{_CSS}</style></head><body>
<h1>Teknoloji ve Beceri Açığı Analizi</h1>
<div class="sub">Başvurduğun ilanların metinlerinden ve işverenlerin sorduğu
sorulardan üretildi &middot; {stamp} &middot; başlıklara tıklayarak sıralayabilirsin</div>

<nav>
  <a href="#sira">Öğrenme sırası</a>
  <a href="#alanlar">Alan kırılımı</a>
  <a href="#plan">Açık listesi</a>
  <a href="#guclu">Güçlü yönlerin</a>
  <a href="#zorunlu">Zorunlu mu, artı mı</a>
  <a href="#uyum">İlan uyumu</a>
  <a href="#pazar">Pazar kırılımı</a>
  <a href="#yeni">Sözlükte olmayanlar</a>
</nav>

{_summary(analysis)}

<h2 id="sira">Hangi sırayla öğrenmeli</h2>
{_learning_table(analysis)}

<h2 id="alanlar">Alan alan nerede duruyorsun</h2>
{_category_table(analysis.categories())}
<p class="note">Tek tek teknoloji &ldquo;bu hafta ne öğreneyim&rdquo; sorusunu
cevaplar; alan kırılımı &ldquo;piyasanın hangi köşesinde zayıfım&rdquo; sorusunu.
Kapsamı düşük ve talebi yüksek bir alan, tek bir eksik araçtan daha pahalıdır.</p>

<h2 id="plan">Nerede kendini geliştirmelisin</h2>
{_gap_table(analysis.ranked_gaps(20))}
<p class="note"><b>&ldquo;Kayıtsız&rdquo; bilmiyorsun demek değil</b> &mdash; profilinde,
iş açıklamalarında, ön yazılarında ve bugüne kadar verdiğin cevaplarda hiç
geçmiyor demek. Bunlar çoğu zaman CV açığıdır, bilgi açığı değil: biliyorsan
profile ekle, bir sonraki raporda düşer.
<b>Talep</b> 0-100 arası bir skor: ilan metinlerindeki ağırlıklı geçiş (%65) ile
işveren sorularındaki geçiş (%35) birleştirilir; zorunlu bölümde geçmek iki kat,
&ldquo;artı olur&rdquo; bölümünde geçmek yarım sayılır.
<b>Zorunlu</b> o teknolojiyi isteyen ilanların yüzde kaçının onu zorunlu tuttuğu.
<b>İstenen</b> ilanların tipik olarak kaç yıl deneyim istediği.
<b>Açık</b> = talep &times; eksik kaldığın kadar.</p>

<h2 id="guclu">Güçlü olduğun ve talep gören alanlar</h2>
{_strength_table(analysis.strengths(20))}

<h2 id="zorunlu">Zorunlu mu, artı mı</h2>
{_must_table(must_rows)}
<p class="note">En az iki ilanda geçen teknolojiler listelenir. Yüksek zorunluluk
oranı olanlar eleme kriteridir; düşük olanlar CV'ni zenginleştirir ama kapıda
durdurmaz.</p>

<h2 id="uyum">Başvurduğun ilanlarla uyumun</h2>
{_fit_table(analysis.fits)}
<p class="note">Uyum = ilanın istediği teknolojilerin kaçının sende kayıtlı
olduğu. Dört teknolojiden az tanınan ilanlar puanlanmaz.</p>
{_off_target_note(analysis)}

<h2 id="pazar">Ülkeye göre talep</h2>
{_by_country(analysis)}

<h2>Çalışma şekli</h2>
{_counter_table("modes", "Şekil", analysis.modes, "var(--bar)")}

<h2>İstenen diller</h2>
{_counter_table("langs", "Dil", analysis.languages, "var(--mid)")}
<p class="note">Yalnızca seviye belirtilerek istenen diller sayılır
(&ldquo;fluent&rdquo;, &ldquo;C1&rdquo;, &ldquo;anyanyelvi&rdquo; gibi).</p>

<h2>Yakalanan ilanların kıdemi</h2>
{_counter_table("levels", "Kıdem", analysis.levels, "var(--mid)")}
<p class="note">İlan başlığından okunur. Başvurularının çoğu senin
seviyenin altındaysa veya çok üstündeyse arama sorgusu ayar istiyor.</p>

<h2>Yakalanan ilanların alanı</h2>
{_counter_table("advfam", "İş ailesi", analysis.advert_families, "var(--bar)")}

<h2>Başvurduğun tüm ilanların iş aileleri</h2>
{_counter_table("families", "İş ailesi", analysis.families, "var(--bar)")}
<p class="note">Üstteki tablo metni yakalanan ilanları, alttaki bugüne kadar
kuyruğa giren her ilanı sayar.</p>

<h2 id="yeni">Sözlükte olmayan sık terimler</h2>
{_unknown_table(analysis.unknown)}

<script>{_JS}</script>
</body></html>
"""
    target.write_text(page, encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - manual run
    import argparse
    import os
    import subprocess

    parser = argparse.ArgumentParser(
        description="Yakalanan ilan metinlerinden teknoloji/beceri açığı raporu üretir."
    )
    parser.add_argument("--json", action="store_true", help="JSON olarak da yaz")
    parser.add_argument("--csv", action="store_true", help="CSV olarak da yaz")
    parser.add_argument("--open", action="store_true", help="raporu tarayıcıda aç")
    parser.add_argument("--quiet", action="store_true", help="özet yazdırma")
    args = parser.parse_args(argv)

    analysis = collect()
    written = [build_report(analysis=analysis)]
    if args.json:
        written.append(export_json(analysis))
    if args.csv:
        written.append(export_csv(analysis))

    if not args.quiet:
        gaps = analysis.ranked_gaps(5)
        print(f"{analysis.adverts} ilan metni, {analysis.questions} işveren sorusu")
        if gaps:
            print("En büyük açıklar: " + ", ".join(
                f"{entry.name} ({entry.gap:g})" for entry in gaps
            ))
    for path in written:
        print(path)
    if args.open:
        if os.name == "nt":
            os.startfile(str(written[0]))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(written[0])])
    return 0


if __name__ == "__main__":  # pragma: no cover - manual run
    raise SystemExit(main())
