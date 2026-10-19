"""The triage as a window, not a wall of console text.

The console report is a good morning summary and a bad working surface. It
answers "what should I look at" and then stops: it cannot show why a mail was
ranked where it was, it cannot filter, and it cannot take you to the mail
itself. Reading 400 mails scroll past is not the same as working through the
dozen that matter.

So this window is built around the one thing the report cannot do -- select a
mail and act on it. The table is the ranking; the panel underneath it is the
evidence, down to the individual rules that fired; and *Gmail'de ac* opens the
real message by its RFC 822 id, which is the only identifier that survives a
mailbox being re-indexed.

It opens on what the database already knows, with no network at all, and goes
to Gmail only when asked. Fetching runs on a worker thread with its progress
on the status line, because the first live run taught that a window with
nothing moving in it is indistinguishable from a frozen one.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app import obs  # noqa: E402
from app.mailbox import applications as applications_module  # noqa: E402
from app.mailbox import report as report_module  # noqa: E402
from app.mailbox.database import MailDatabase, row_to_item  # noqa: E402
from app.mailbox.imap_client import MailboxError, credentials  # noqa: E402
from app.mailbox.models import (  # noqa: E402
    CATEGORY_LABEL_TR,
    CATEGORY_ORDER,
    TriagedMail,
)
from app.mailbox.triage import MailTriage, load_config  # noqa: E402

BG = "#0f172a"
PANEL = "#172033"
LINE = "#25334d"
TEXT = "#e2e8f0"
DIM = "#94a3b8"
OK = "#4ade80"
MID = "#fbbf24"
BAD = "#f87171"
ACCENT = "#38bdf8"

CONFIG_PATH = _ROOT / "mail_config.json"
DB_PATH = _ROOT / "data" / "mail_triage.db"

#: Filter entries: (label, predicate over a TriagedMail).
#: The sidebar, top to bottom. "Onemli" is the morning view; "Basvurular"
#: folds the thousands of receipts and rejections into one row per employer;
#: every category then has its own shelf, so nothing is hidden and nothing is
#: in the way.
VIEWS: tuple[tuple[str, str], ...] = (
    ("important", "ONEMLI"),
    ("applications", "BASVURULAR (sirket)"),
    *((key, CATEGORY_LABEL_TR[key]) for key in CATEGORY_ORDER if key != "OTHER"),
    ("OTHER", CATEGORY_LABEL_TR["OTHER"]),
    ("unread", "OKUNMAMIS"),
    ("done", "HALLEDILDI"),
    ("all", "HEPSI"),
)

MAIL_COLUMNS = (
    ("score", "Skor", 50, "center"),
    ("category", "Kategori", 130, "w"),
    ("company", "Sirket", 170, "w"),
    ("subject", "Konu", 420, "w"),
    ("when", "Geldi", 90, "center"),
    ("meeting", "Gorusme", 110, "w"),
)

APP_COLUMNS = (
    ("stage", "Durum", 110, "w"),
    ("company", "Sirket", 240, "w"),
    ("count", "Mail", 50, "center"),
    ("roles", "Rol", 360, "w"),
    ("last", "Son", 90, "center"),
    ("unread", "Okunmamis", 80, "center"),
)


def _open_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


def gmail_url(message_id: str) -> str:
    """A link that opens this exact message in the Gmail web client.

    Gmail has no stable per-message URL that survives being handed around,
    but it does support searching by the RFC 822 Message-ID, which is the
    identifier the mail carries itself. Angle brackets have to go: Gmail's
    search parser treats them as operators and returns nothing.
    """
    ident = (message_id or "").strip().strip("<>")
    if not ident:
        return ""
    from urllib.parse import quote

    return f"https://mail.google.com/mail/u/0/#search/rfc822msgid:{quote(ident, safe='')}"


class MailWindow(tk.Toplevel):
    """The triaged mailbox, rankable, filterable and openable."""

    def __init__(self, master: tk.Misc | None = None) -> None:
        super().__init__(master)
        self.title("Gelen Kutusu Triyaji")
        self.geometry("1180x760")
        self.minsize(940, 600)
        self.configure(bg=BG)

        self.config_data = load_config(CONFIG_PATH)
        self.min_score = int(self.config_data.get("report", {}).get("min_score", 55))
        self.items: list[TriagedMail] = []
        self.rows: dict[str, TriagedMail] = {}
        self.app_rows: dict[str, applications_module.Application] = {}
        self.applications: list[applications_module.Application] = []
        self._results: queue.Queue = queue.Queue()
        self._progress: queue.Queue = queue.Queue()
        self._busy = False

        self._style()
        self._build()
        self.load_from_db()

    # -- chrome ------------------------------------------------------------- #

    def _style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception as _obs_exc:  # noqa: BLE001 - the default theme still works
            obs.swallowed(_obs_exc, "mail_gui_style")
        style.configure("T.TFrame", background=BG)
        style.configure("Card.TFrame", background=PANEL)
        style.configure("T.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Dim.TLabel", background=BG, foreground=DIM, font=("Segoe UI", 9))
        style.configure("CardDim.TLabel", background=PANEL, foreground=DIM,
                        font=("Segoe UI", 9))
        style.configure("Stat.TLabel", background=PANEL, foreground=TEXT,
                        font=("Segoe UI", 20, "bold"))
        style.configure("H1.TLabel", background=BG, foreground=TEXT,
                        font=("Segoe UI", 17, "bold"))
        style.configure("T.TButton", padding=(11, 6), font=("Segoe UI", 9))
        style.configure("Go.TButton", padding=(13, 7), font=("Segoe UI", 9, "bold"))
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, borderwidth=0, rowheight=26,
                        bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL,
                        font=("Segoe UI", 9))
        style.configure("Treeview.Heading", background=BG, foreground=DIM,
                        relief="flat", borderwidth=0, bordercolor=BG,
                        lightcolor=BG, darkcolor=BG, font=("Segoe UI", 9, "bold"))
        style.map("Treeview.Heading", background=[("active", LINE)])
        style.map("Treeview", background=[("selected", "#1e3a5f")],
                  foreground=[("selected", TEXT)])
        style.configure("Vertical.TScrollbar", background=LINE, troughcolor=BG,
                        bordercolor=BG, arrowcolor=DIM, lightcolor=LINE,
                        darkcolor=LINE, borderwidth=0)
        style.map("Vertical.TScrollbar", background=[("active", DIM)])
        style.configure("T.TEntry", padding=5, fieldbackground=PANEL, foreground=TEXT,
                        insertcolor=TEXT, bordercolor=LINE, lightcolor=LINE,
                        darkcolor=LINE)
        style.configure("T.TCombobox", padding=4, fieldbackground=PANEL,
                        background=PANEL, foreground=TEXT, arrowcolor=DIM,
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                        selectbackground=PANEL, selectforeground=TEXT)
        style.map("T.TCombobox", fieldbackground=[("readonly", PANEL)],
                  foreground=[("readonly", TEXT)])
        style.configure("T.TCheckbutton", background=BG, foreground=DIM,
                        font=("Segoe UI", 9))
        style.map("T.TCheckbutton", background=[("active", BG)],
                  foreground=[("active", TEXT)])
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", "#1e3a5f")
        self.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    def _build(self) -> None:
        head = ttk.Frame(self, style="T.TFrame", padding=(18, 16, 18, 8))
        head.pack(fill="x")
        ttk.Label(head, text="Gelen Kutusu Triyaji", style="H1.TLabel").pack(side="left")
        address, _password = credentials()
        ttk.Label(head, text=f"   {address or 'hesap tanimsiz'}",
                  style="Dim.TLabel").pack(side="left", padx=(8, 0))

        buttons = ttk.Frame(head, style="T.TFrame")
        buttons.pack(side="right")
        self.fetch_button = ttk.Button(buttons, text="Yeni postalari al",
                                       style="Go.TButton", command=self.fetch)
        self.fetch_button.pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Tumunu yeniden tara", style="T.TButton",
                   command=lambda: self.fetch(refresh=True)).pack(side="left", padx=3)
        ttk.Button(buttons, text="HTML rapor", style="T.TButton",
                   command=self._open_html).pack(side="left", padx=3)

        self.cards = ttk.Frame(self, style="T.TFrame", padding=(18, 0, 18, 10))
        self.cards.pack(fill="x")

        main = ttk.Frame(self, style="T.TFrame", padding=(18, 0, 18, 0))
        main.pack(fill="both", expand=True)

        side = ttk.Frame(main, style="T.TFrame")
        side.pack(side="left", fill="y", padx=(0, 12))
        self.view = "important"
        self.sidebar = tk.Listbox(
            side, width=26, bg=PANEL, fg=TEXT, bd=0, highlightthickness=0,
            selectbackground="#1e3a5f", selectforeground=TEXT, activestyle="none",
            font=("Segoe UI", 10), exportselection=False,
        )
        self.sidebar.pack(fill="y", expand=True)
        self.sidebar.bind("<<ListboxSelect>>", self._on_view)

        body = ttk.Frame(main, style="T.TFrame")
        body.pack(side="left", fill="both", expand=True)

        bar = ttk.Frame(body, style="T.TFrame", padding=(0, 0, 0, 8))
        bar.pack(fill="x")
        ttk.Label(bar, text="Ara:", style="Dim.TLabel").pack(side="left")
        self.search_var = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.search_var, width=36, style="T.TEntry")
        entry.pack(side="left", padx=(6, 14))
        entry.bind("<KeyRelease>", lambda _e: self._fill_table())
        self.count_label = ttk.Label(bar, text="", style="Dim.TLabel")
        self.count_label.pack(side="right")

        self.tree = self._tree(body, MAIL_COLUMNS)
        self._columns = MAIL_COLUMNS
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _e: self._open_in_gmail())
        self.tree.bind("<Delete>", self._toggle_done)

        self.detail = self._build_detail(body)

        self.status = ttk.Label(self, text="", style="Dim.TLabel")
        self.status.pack(fill="x", padx=20, pady=(6, 12), anchor="w")

    def _tree(self, parent: tk.Misc,
              columns: tuple[tuple[str, str, int, str], ...]) -> ttk.Treeview:
        holder = ttk.Frame(parent, style="T.TFrame")
        holder.pack(fill="both", expand=True)
        tree = ttk.Treeview(holder, columns=[key for key, _, _, _ in columns],
                            show="headings", height=16, selectmode="browse")
        for key, heading, width, anchor in columns:
            tree.heading(key, text=heading, anchor=anchor,
                         command=lambda k=key, t=tree: self._sort(t, k))
            tree.column(key, width=width, anchor=anchor, stretch=(anchor == "w"))
        scroll = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        tree.tag_configure("hot", foreground=BAD)
        tree.tag_configure("warm", foreground=MID)
        tree.tag_configure("cool", foreground=OK)
        tree.tag_configure("dim", foreground=DIM)
        return tree

    @staticmethod
    def _sort(tree: ttk.Treeview, column: str) -> None:
        rows = [(tree.set(item, column), item) for item in tree.get_children("")]
        descending = getattr(tree, f"_desc_{column}", False)

        def key(pair: tuple[str, str]):
            try:
                return (0, float(pair[0].strip()))
            except ValueError:
                return (1, pair[0].casefold())

        rows.sort(key=key, reverse=not descending)
        setattr(tree, f"_desc_{column}", not descending)
        for index, (_, item) in enumerate(rows):
            tree.move(item, "", index)

    def _set_columns(self, columns: tuple[tuple[str, str, int, str], ...]) -> None:
        if columns is self._columns:
            return
        self._columns = columns
        self.tree.configure(columns=[key for key, _, _, _ in columns])
        for key, heading, width, anchor in columns:
            self.tree.heading(key, text=heading, anchor=anchor,
                              command=lambda k=key, t=self.tree: self._sort(t, k))
            self.tree.column(key, width=width, anchor=anchor, stretch=(anchor == "w"))

    def _build_detail(self, parent: tk.Misc) -> tk.Text:
        holder = ttk.Frame(parent, style="T.TFrame", padding=(0, 10, 0, 0))
        holder.pack(fill="x")

        actions = ttk.Frame(holder, style="T.TFrame")
        actions.pack(fill="x", pady=(0, 6))
        ttk.Button(actions, text="Gmail'de ac", style="Go.TButton",
                   command=self._open_in_gmail).pack(side="left")
        self.link_button = ttk.Button(actions, text="Baglantiyi ac", style="T.TButton",
                                      command=self._open_link, state="disabled")
        self.link_button.pack(side="left", padx=6)
        self.done_button = ttk.Button(actions, text="Hallettim", style="Go.TButton",
                                      command=self._toggle_done)
        self.done_button.pack(side="left", padx=6)
        ttk.Label(actions, text="(cift tik: Gmail'de ac  |  Del: hallettim)",
                  style="Dim.TLabel").pack(side="left", padx=10)

        text = tk.Text(holder, height=14, bg=PANEL, fg=TEXT, bd=0,
                       insertbackground=TEXT, font=("Segoe UI", 9),
                       wrap="word", padx=12, pady=10, state="disabled")
        text.pack(fill="x")
        text.tag_configure("h", foreground=ACCENT, font=("Segoe UI", 9, "bold"))
        text.tag_configure("dim", foreground=DIM)
        text.tag_configure("body", foreground=TEXT, lmargin1=10, lmargin2=10)
        text.tag_configure("hot", foreground=BAD, font=("Segoe UI", 9, "bold"))
        return text

    # -- data --------------------------------------------------------------- #

    def load_from_db(self) -> None:
        """Read the store. No network, so the window is usable immediately."""
        days = int(self.config_data.get("mailbox", {}).get("lookback_days", 14))
        try:
            db = MailDatabase(DB_PATH)
        except Exception as exc:  # noqa: BLE001
            self._say(f"Veritabani acilamadi: {type(exc).__name__}: {exc}")
            return
        try:
            self.items = [row_to_item(row) for row in db.recent(days=days)]
        finally:
            db.close()
        self.items.sort(key=lambda item: item.sort_key)
        self.applications = applications_module.build(self.items)
        self._fill_cards()
        self._fill_sidebar()
        self._fill_table()
        if not self.items:
            self._say(
                "Kayit yok. 'Yeni postalari al' ile ilk taramayi baslat "
                "(once tools/setup_gmail.ps1 calistirilmis olmali)."
            )
        else:
            self._say(f"{len(self.items)} e-posta son {days} gunden okundu.")

    def _matches(self, item: TriagedMail, needle: str) -> bool:
        if not needle:
            return True
        mail, triage = item.mail, item.triage
        hay = f"{mail.subject} {mail.from_name} {mail.from_email} {triage.summary} {triage.company}"
        return needle in hay.casefold()

    def _visible(self) -> list[TriagedMail]:
        view = self.view
        needle = self.search_var.get().strip().casefold()
        out: list[TriagedMail] = []
        for item in self.items:
            triage, mail = item.triage, item.mail
            if view == "done":
                if not triage.done:
                    continue
            elif triage.done and view in ("important", "unread"):
                # Handled is off the to-do lists; it stays on its shelf.
                continue
            if view == "done":
                pass
            elif view == "OTHER":
                if not triage.off_topic and triage.category != "OTHER":
                    continue
            elif triage.off_topic:
                # Not about a job: only on its own shelf.
                continue
            elif view == "important":
                if triage.score < self.min_score and not triage.missed:
                    continue
            elif view == "unread":
                if mail.seen:
                    continue
            elif view in CATEGORY_LABEL_TR and triage.category != view:
                continue
            if self._matches(item, needle):
                out.append(item)
        return out

    def _counts(self) -> dict[str, int]:
        counts = {key: 0 for key, _ in VIEWS}
        for item in self.items:
            triage = item.triage
            if triage.off_topic or triage.category == "OTHER":
                counts["OTHER"] += 1
                continue
            counts["all"] += 1
            counts[triage.category] = counts.get(triage.category, 0) + 1
            if triage.done:
                counts["done"] += 1
                continue
            if triage.score >= self.min_score or triage.missed:
                counts["important"] += 1
            if not item.mail.seen:
                counts["unread"] += 1
        counts["applications"] = len(self.applications)
        return counts

    def _fill_sidebar(self) -> None:
        counts = self._counts()
        self.sidebar.delete(0, "end")
        for index, (key, label) in enumerate(VIEWS):
            count = counts.get(key, 0)
            self.sidebar.insert("end", f"  {label}   ({count})")
            if count == 0 and key not in ("important", "applications", "all"):
                self.sidebar.itemconfigure(index, foreground=DIM)
            if key in ("MEETING", "OFFER", "INTERVIEW", "ASSESSMENT") and count:
                self.sidebar.itemconfigure(index, foreground=BAD)
        keys = [key for key, _ in VIEWS]
        position = keys.index(self.view) if self.view in keys else 0
        self.sidebar.selection_clear(0, "end")
        self.sidebar.selection_set(position)

    def _on_view(self, _event: object = None) -> None:
        selection = self.sidebar.curselection()
        if not selection:
            return
        self.view = VIEWS[selection[0]][0]
        self._fill_table()

    def _fill_table(self) -> None:
        for row in self.tree.get_children(""):
            self.tree.delete(row)
        self.rows.clear()
        self.app_rows.clear()
        if self.view == "applications":
            self._fill_applications()
            return
        self._set_columns(MAIL_COLUMNS)
        folded = report_module.collapse_duplicates(self._visible())
        for item, repeats in folded:
            triage, mail = item.triage, item.mail
            subject = mail.subject or "(konu yok)"
            if repeats:
                subject += f"   (+{repeats})"
            if not mail.seen:
                subject = "* " + subject
            label = "KACIRILDI" if triage.missed else CATEGORY_LABEL_TR.get(
                triage.category, triage.category)
            meeting = ""
            if triage.meeting_at is not None:
                meeting = triage.meeting_at.strftime("%d.%m %H:%M")
            elif triage.deadline is not None:
                meeting = "son: " + triage.deadline.strftime("%d.%m")
            row_id = self.tree.insert("", "end", values=(
                triage.score,
                label,
                (triage.company or mail.from_name or mail.from_email)[:34],
                subject[:110],
                mail.date.strftime("%d.%m %H:%M") if mail.date else "",
                meeting,
            ), tags=(self._tone(item),))
            self.rows[row_id] = item
        self.count_label.configure(text=f"{len(folded)} satir")

    def _fill_applications(self) -> None:
        self._set_columns(APP_COLUMNS)
        needle = self.search_var.get().strip().casefold()
        shown = 0
        for app in self.applications:
            if needle and needle not in f"{app.company} {' '.join(app.roles)}".casefold():
                continue
            tone = {"OFFER": "hot", "MEETING": "hot", "INTERVIEW": "hot", "ASSESSMENT": "warm",
                    "ACTION": "warm", "RECRUITER": "warm", "REJECTION": "dim"}.get(app.stage, "cool")
            row_id = self.tree.insert("", "end", values=(
                app.stage_label,
                app.company[:40],
                len(app.mails),
                ", ".join(app.roles)[:90],
                app.last_at.strftime("%d.%m %H:%M") if app.last_at else "",
                app.unread or "",
            ), tags=(tone,))
            self.app_rows[row_id] = app
            shown += 1
        self.count_label.configure(text=f"{shown} sirket")

    def _toggle_done(self, _event: object = None) -> None:
        """Mark the selected row handled, or bring it back when it already is.

        A folded row ("+3 ayni konuda daha") stands for its whole thread and
        an employer row for all of its mails, so all of them move together.
        """
        selection = self.tree.selection()
        if not selection:
            return
        app = self.app_rows.get(selection[0])
        if app is not None:
            members = list(app.mails)
        else:
            item = self.rows.get(selection[0])
            if item is None:
                return
            key = report_module._thread_key(item)
            members = [other for other in self.items
                       if other is item or report_module._thread_key(other) == key]
        done = not all(member.triage.done for member in members)
        try:
            db = MailDatabase(DB_PATH)
            try:
                db.set_done([member.mail.message_id for member in members], done)
            finally:
                db.close()
        except Exception as exc:  # noqa: BLE001
            self._say(f"Kaydedilemedi: {type(exc).__name__}: {exc}")
            return
        for member in members:
            member.triage.done = done
        index = self.tree.index(selection[0])
        self._fill_cards()
        self._fill_sidebar()
        self._fill_table()
        children = self.tree.get_children("")
        if children:
            self.tree.selection_set(children[min(index, len(children) - 1)])
            self.tree.see(children[min(index, len(children) - 1)])
        self._say(f"{len(members)} e-posta {'halledildi' if done else 'geri alindi'}")

    @staticmethod
    def _tone(item: TriagedMail) -> str:
        if item.triage.done:
            return "dim"
        score = item.triage.score
        if item.triage.missed or score >= 85:
            return "hot"
        if score >= 70:
            return "warm"
        if score >= 55:
            return "cool"
        return "dim"

    def _fill_cards(self) -> None:
        for child in self.cards.winfo_children():
            child.destroy()
        important = [i for i in self.items
                     if i.triage.score >= self.min_score and not i.triage.done]
        missed = [i for i in self.items if i.triage.missed]
        now = datetime.now()
        soon = [
            i for i in self.items
            if i.triage.meeting_at is not None
            and not i.triage.missed
            and i.triage.meeting_at.replace(tzinfo=None) >= now
        ]
        unread = [i for i in important if not i.mail.seen]
        pending = [i for i in self.items if i.triage.source == "rules"
                   and i.triage.score >= self.min_score]
        cards = (
            ("Bakmaya deger", len(important), ACCENT),
            ("Kacirilmis gorusme", len(missed), BAD if missed else DIM),
            ("Yaklasan gorusme", len(soon), OK if soon else DIM),
            ("Okunmamis", len(unread), MID if unread else DIM),
            ("AI ozeti bekleyen", len(pending), DIM),
        )
        for index, (label, value, colour) in enumerate(cards):
            card = ttk.Frame(self.cards, style="Card.TFrame", padding=(16, 10))
            card.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 8, 0))
            self.cards.columnconfigure(index, weight=1)
            tk.Label(card, text=str(value), bg=PANEL, fg=colour,
                     font=("Segoe UI", 20, "bold")).pack(anchor="w")
            ttk.Label(card, text=label, style="CardDim.TLabel").pack(anchor="w")

    # -- selection ---------------------------------------------------------- #

    def _selected(self) -> TriagedMail | None:
        selection = self.tree.selection()
        if not selection:
            return None
        app = self.app_rows.get(selection[0])
        if app is not None:
            return app.latest
        return self.rows.get(selection[0])

    def _show_application(self, app: "applications_module.Application") -> None:
        text = self.detail
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", f"{app.company}\n", "h")
        text.insert("end", f"Durum: {app.stage_label}   |   {len(app.mails)} e-posta\n", "dim")
        if app.roles:
            text.insert("end", "Rol: ", "h")
            text.insert("end", ", ".join(app.roles) + "\n")
        text.insert("end", "\nZAMAN CIZELGESI (yeniden eskiye)\n", "h")
        for item in app.mails:
            mail, triage = item.mail, item.triage
            when = mail.date.strftime("%d.%m %H:%M") if mail.date else "?"
            label = CATEGORY_LABEL_TR.get(triage.category, triage.category)
            unread = "" if mail.seen else " *"
            text.insert("end", f"  {when}  {label:<16} {mail.subject[:90]}{unread}\n", "body")
        text.insert("end", "\n(Gmail'de ac: en son e-postayi acar)", "dim")
        text.configure(state="disabled")

    def _on_select(self, _event: object = None) -> None:
        selection = self.tree.selection()
        app = self.app_rows.get(selection[0]) if selection else None
        row = self.rows.get(selection[0]) if selection else None
        handled = all(i.triage.done for i in app.mails) if app else bool(row and row.triage.done)
        self.done_button.configure(text="Geri al" if handled else "Hallettim")
        if app is not None:
            self.link_button.configure(state="disabled")
            self._show_application(app)
            return
        item = self._selected()
        self.link_button.configure(
            state="normal" if item and item.triage.meeting_link else "disabled"
        )
        if item is None:
            return
        triage, mail = item.triage, item.mail
        text = self.detail
        text.configure(state="normal")
        text.delete("1.0", "end")

        if triage.missed:
            text.insert("end", "KACIRILMIS GORUSME\n", "hot")
        text.insert("end", f"{mail.subject}\n", "h")
        text.insert("end", f"{mail.from_name} <{mail.from_email}>\n", "dim")
        if triage.summary:
            text.insert("end", f"\n{triage.summary}\n")
        if triage.action:
            text.insert("end", "\nYapilacak: ", "h")
            text.insert("end", f"{triage.action}\n")
        if triage.meeting_at is not None:
            text.insert("end", "Gorusme: ", "h")
            text.insert("end", report_module._when(triage.meeting_at) + "\n")
        if triage.deadline is not None:
            text.insert("end", "Son tarih: ", "h")
            text.insert("end", report_module._when(triage.deadline) + "\n")
        if triage.company or triage.role:
            text.insert("end", "Sirket / rol: ", "h")
            text.insert("end", f"{triage.company} {triage.role}\n".strip() + "\n")
        if triage.meeting_link:
            text.insert("end", f"{triage.meeting_link}\n", "dim")

        # The mail's own words. Without them the panel explained the verdict
        # but not the message, so checking whether a verdict was right meant
        # opening Gmail every single time -- which is the trip this window
        # exists to save.
        body = " ".join((mail.snippet or "").split())
        if body:
            text.insert("end", "\nMESAJ: ", "h")
            text.insert("end", body + "\n", "body")

        # The evidence. A ranking nobody can interrogate is a ranking nobody
        # can correct, and these names map straight onto the rules.
        source = {"rules": "sadece kural motoru", "rules+ai": "kural + AI"}.get(
            triage.source, triage.source)
        text.insert("end", f"\nSkor {triage.score} - {source}", "dim")
        if triage.ai_confidence:
            text.insert("end", f" (guven {triage.ai_confidence:.2f})", "dim")
        text.insert("end", "\nSinyaller: ", "dim")
        text.insert("end", ", ".join(triage.signals) or "-", "dim")
        text.configure(state="disabled")

    def _open_in_gmail(self) -> None:
        item = self._selected()
        if item is None:
            return
        url = gmail_url(item.mail.message_id)
        if not url:
            messagebox.showinfo("Gmail", "Bu e-postanin Message-ID'si yok.", parent=self)
            return
        webbrowser.open(url)

    def _open_link(self) -> None:
        item = self._selected()
        if item is not None and item.triage.meeting_link:
            webbrowser.open(item.triage.meeting_link)

    def _open_html(self) -> None:
        directory = _ROOT / str(
            self.config_data.get("report", {}).get("html_dir", "data/mail_reports"))
        if not self.items:
            messagebox.showinfo("Rapor", "Once bir tarama calistir.", parent=self)
            return
        try:
            path = report_module.write_html(
                self.items, directory, min_score=self.min_score,
                account=credentials()[0],
            )
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Rapor", f"{type(exc).__name__}: {exc}", parent=self)
            return
        _open_path(path)

    # -- fetching ----------------------------------------------------------- #

    def fetch(self, *, refresh: bool = False) -> None:
        if self._busy:
            return
        address, password = credentials()
        if not address or not password:
            messagebox.showwarning(
                "Kurulum",
                "Gmail adresi veya uygulama sifresi tanimli degil.\n\n"
                "Once su komutu calistir:\n"
                "powershell -ExecutionPolicy Bypass -File tools/setup_gmail.ps1\n\n"
                "Sonra bu pencereyi kapatip yeniden ac.",
                parent=self,
            )
            return
        self._busy = True
        self.fetch_button.configure(text="Aliniyor...")
        self._say("Gmail'e baglaniliyor...")
        threading.Thread(target=self._work, args=(refresh,), daemon=True).start()
        self.after(80, self._poll)

    def _work(self, refresh: bool) -> None:
        """Off the main thread. Tk is not thread-safe, so nothing here touches
        a widget -- progress and the result both go through queues."""
        db = None
        try:
            db = MailDatabase(DB_PATH)
            engine = MailTriage(db, self.config_data, _ROOT,
                                progress=self._progress.put)
            result = engine.run(refresh=refresh)
            self._results.put(("ok", result))
        except MailboxError as exc:
            self._results.put(("mailbox", exc))
        except Exception as exc:  # noqa: BLE001 - reported in the window
            self._results.put(("error", exc))
        finally:
            if db is not None:
                db.close()

    def _poll(self) -> None:
        while True:
            try:
                self._say(self._progress.get_nowait())
            except queue.Empty:
                break
        try:
            kind, payload = self._results.get_nowait()
        except queue.Empty:
            self.after(120, self._poll)
            return
        self._busy = False
        self.fetch_button.configure(text="Yeni postalari al")
        if kind == "ok":
            self.load_from_db()
            note = (f"{payload.fetched} yeni e-posta, "
                    f"{payload.ai_calls} AI cagrisi")
            if payload.missed:
                note += f"  |  {len(payload.missed)} KACIRILMIS GORUSME"
            if payload.ai_note:
                note += f"  |  {payload.ai_note}"
            self._say(note)
        elif kind == "mailbox":
            self._say(str(payload))
            messagebox.showerror("Gmail", str(payload), parent=self)
        else:
            self._say(f"{type(payload).__name__}: {payload}")
            messagebox.showerror("Hata", f"{type(payload).__name__}: {payload}",
                                 parent=self)

    def _say(self, text: str) -> None:
        self.status.configure(text=text)


def open_window(master: tk.Misc | None = None) -> MailWindow:
    window = MailWindow(master)
    if master is not None:
        window.transient(master)
    window.focus_set()
    return window


def main() -> int:  # pragma: no cover - manual run
    obs.setup("mail")
    root = tk.Tk()
    root.withdraw()
    window = MailWindow(root)
    window.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover - manual run
    raise SystemExit(main())
