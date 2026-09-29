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
from app.mailbox import report as report_module  # noqa: E402
from app.mailbox.database import MailDatabase, row_to_item  # noqa: E402
from app.mailbox.imap_client import MailboxError, credentials  # noqa: E402
from app.mailbox.models import (  # noqa: E402
    CATEGORY_LABEL_TR,
    OUTCOME_LABEL_TR,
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
FILTERS: tuple[tuple[str, str], ...] = (
    ("Bakmaya deger", "important"),
    ("Reddedilenler", "rejected"),
    ("Ilerleyenler", "advanced"),
    ("Kontrol gerekiyor", "review"),
    ("Hepsi", "all"),
    ("Gorusmeler", "meetings"),
    ("Islem gerekenler", "todo"),
    ("Okunmamislar", "unread"),
    ("Gizlenenler", "hidden"),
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

        bar = ttk.Frame(self, style="T.TFrame", padding=(18, 0, 18, 8))
        bar.pack(fill="x")
        ttk.Label(bar, text="Goster:", style="Dim.TLabel").pack(side="left")
        self.filter_var = tk.StringVar(value=FILTERS[0][0])
        picker = ttk.Combobox(bar, textvariable=self.filter_var, state="readonly",
                              width=18, style="T.TCombobox",
                              values=[label for label, _ in FILTERS])
        picker.pack(side="left", padx=(6, 14))
        picker.bind("<<ComboboxSelected>>", lambda _e: self._fill_table())

        ttk.Label(bar, text="Ara:", style="Dim.TLabel").pack(side="left")
        self.search_var = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.search_var, width=32, style="T.TEntry")
        entry.pack(side="left", padx=(6, 14))
        entry.bind("<KeyRelease>", lambda _e: self._fill_table())

        self.count_label = ttk.Label(bar, text="", style="Dim.TLabel")
        self.count_label.pack(side="right")

        body = ttk.Frame(self, style="T.TFrame", padding=(18, 0, 18, 0))
        body.pack(fill="both", expand=True)

        self.tree = self._tree(body, (
            ("score", "Skor", 55, "center"),
            ("outcome", "Sonuc", 90, "w"),
            ("category", "Kategori", 130, "w"),
            ("sender", "Gonderen", 200, "w"),
            ("subject", "Konu", 420, "w"),
            ("when", "Geldi", 95, "center"),
            ("meeting", "Gorusme", 120, "w"),
        ))
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _e: self._open_in_gmail())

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
        ttk.Label(actions, text="(satira cift tiklamak da Gmail'de acar)",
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
        self._fill_cards()
        self._fill_table()
        if not self.items:
            self._say(
                "Kayit yok. 'Yeni postalari al' ile ilk taramayi baslat "
                "(once tools/setup_gmail.ps1 calistirilmis olmali)."
            )
        else:
            self._say(f"{len(self.items)} e-posta son {days} gunden okundu.")

    def _visible(self) -> list[TriagedMail]:
        mode = dict((label, key) for label, key in FILTERS).get(
            self.filter_var.get(), "important"
        )
        needle = self.search_var.get().strip().casefold()
        out: list[TriagedMail] = []
        for item in self.items:
            triage, mail = item.triage, item.mail
            # Not about a job: never ranked, never shown, not even under
            # "Hepsi". The user asked for these not to be considered at all.
            if triage.off_topic:
                continue
            if mode == "rejected" and triage.outcome != "RED":
                continue
            if mode == "advanced" and triage.outcome != "ILERI":
                continue
            if mode == "important" and triage.score < self.min_score:
                continue
            if mode == "review" and triage.category != "REVIEW" and "needs_human_review" not in triage.signals:
                continue
            if mode == "hidden" and triage.score >= self.min_score:
                continue
            if mode == "meetings" and triage.meeting_at is None and not triage.missed:
                continue
            if mode == "todo" and triage.category not in ("ACTION", "INTERVIEW", "OFFER", "RECRUITER", "REVIEW"):
                continue
            if mode == "unread" and mail.seen:
                continue
            if needle:
                hay = f"{mail.subject} {mail.from_name} {mail.from_email} {triage.summary}"
                if needle not in hay.casefold():
                    continue
            out.append(item)
        return out

    def _fill_table(self) -> None:
        for row in self.tree.get_children(""):
            self.tree.delete(row)
        self.rows.clear()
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
                OUTCOME_LABEL_TR.get(triage.outcome, ""),
                label,
                (mail.from_name or mail.from_email)[:34],
                subject[:110],
                mail.date.strftime("%d.%m %H:%M") if mail.date else "",
                meeting,
            ), tags=(self._tone(item),))
            self.rows[row_id] = item
        self.count_label.configure(text=f"{len(folded)} satir")

    @staticmethod
    def _tone(item: TriagedMail) -> str:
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
        important = [i for i in self.items if i.triage.score >= self.min_score]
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
        return self.rows.get(selection[0]) if selection else None

    def _on_select(self, _event: object = None) -> None:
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
