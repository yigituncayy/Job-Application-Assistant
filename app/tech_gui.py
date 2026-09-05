"""The skills-gap analysis as a window, not a report.

The HTML report is good for reading and for keeping.  It is not good for the
one thing this analysis constantly needs, which is correcting itself: seeing a
term the dictionary missed, deciding what it is, and putting it in - then
running the whole thing again.  That loop belongs in the application.

The window opens from the dashboard, runs the analysis on a worker thread so
the interface never freezes, and writes the dictionary the analysis reads.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk
from . import obs

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app import tech_analysis  # noqa: E402
from app.tech_analysis import Analysis  # noqa: E402
from app.tech_dictionary import (  # noqa: E402
    CATEGORIES,
    add_term,
    ignore_term,
    remove_term,
    suggest_category,
    unignore_term,
    user_entries,
)

BG = "#0f172a"
PANEL = "#172033"
LINE = "#25334d"
TEXT = "#e2e8f0"
DIM = "#94a3b8"
OK = "#4ade80"
MID = "#fbbf24"
BAD = "#f87171"
ACCENT = "#38bdf8"


def _open(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


class TechWindow(tk.Toplevel):
    """Everything the analysis knows, in one window that can also edit it."""

    def __init__(self, master: tk.Misc | None = None) -> None:
        super().__init__(master)
        self.title("Technology & Skill Gap Analysis")
        self.geometry("1180x760")
        self.minsize(980, 620)
        self.configure(bg=BG)

        self.analysis: Analysis | None = None
        self._results: queue.Queue = queue.Queue()
        self._busy = False
        self._dictionary_dirty = False
        #: Rows kept as they were loaded, so a filter can be undone.
        self._rows: dict[str, list[tuple]] = {}

        self._style()
        self._build()
        self.after(120, self.refresh)

    # -- chrome ------------------------------------------------------------ #

    def _style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception as _obs_exc:  # noqa: BLE001 - the default theme still works
            obs.swallowed(_obs_exc, "_style")
        style.configure("T.TFrame", background=BG)
        style.configure("Card.TFrame", background=PANEL)
        style.configure("T.TLabel", background=BG, foreground=TEXT,
                        font=("Segoe UI", 10))
        style.configure("Dim.TLabel", background=BG, foreground=DIM,
                        font=("Segoe UI", 9))
        style.configure("CardDim.TLabel", background=PANEL, foreground=DIM,
                        font=("Segoe UI", 9))
        style.configure("Stat.TLabel", background=PANEL, foreground=TEXT,
                        font=("Segoe UI", 20, "bold"))
        style.configure("H1.TLabel", background=BG, foreground=TEXT,
                        font=("Segoe UI", 17, "bold"))
        style.configure("H2.TLabel", background=BG, foreground=DIM,
                        font=("Segoe UI", 10, "bold"))
        style.configure("T.TButton", padding=(11, 6), font=("Segoe UI", 9))
        style.configure("Go.TButton", padding=(13, 7), font=("Segoe UI", 9, "bold"))
        # clam draws a light 3D frame around notebooks and tables; on a dark
        # panel that reads as a stray white box, so every edge colour is
        # flattened onto the background.
        style.configure("T.TNotebook", background=BG, borderwidth=0,
                        bordercolor=BG, lightcolor=BG, darkcolor=BG)
        style.configure("T.TNotebook.Tab", padding=(16, 8),
                        bordercolor=BG, lightcolor=PANEL, darkcolor=BG,
                        font=("Segoe UI", 9, "bold"))
        style.map("T.TNotebook.Tab",
                  background=[("selected", PANEL), ("!selected", BG)],
                  foreground=[("selected", TEXT), ("!selected", DIM)],
                  lightcolor=[("selected", PANEL), ("!selected", BG)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, borderwidth=0, rowheight=25,
                        bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL,
                        font=("Segoe UI", 9))
        style.configure("Treeview.Heading", background=BG, foreground=DIM,
                        relief="flat", borderwidth=0, bordercolor=BG,
                        lightcolor=BG, darkcolor=BG,
                        font=("Segoe UI", 9, "bold"))
        style.map("Treeview.Heading", background=[("active", LINE)])
        style.map("Treeview", background=[("selected", "#1e3a5f")],
                  foreground=[("selected", TEXT)])
        style.configure("Vertical.TScrollbar", background=LINE, troughcolor=BG,
                        bordercolor=BG, arrowcolor=DIM, lightcolor=LINE,
                        darkcolor=LINE, borderwidth=0)
        style.map("Vertical.TScrollbar", background=[("active", DIM)])
        style.configure("T.TEntry", padding=5, fieldbackground=PANEL,
                        foreground=TEXT, insertcolor=TEXT, bordercolor=LINE,
                        lightcolor=LINE, darkcolor=LINE)
        style.configure("T.TCombobox", padding=4, fieldbackground=PANEL,
                        background=PANEL, foreground=TEXT, arrowcolor=DIM,
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                        selectbackground=PANEL, selectforeground=TEXT)
        style.map("T.TCombobox", fieldbackground=[("readonly", PANEL)],
                  foreground=[("readonly", TEXT)])
        # The dropdown of a Combobox is a plain Tk listbox, styled separately.
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", "#1e3a5f")
        self.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    def _build(self) -> None:
        head = ttk.Frame(self, style="T.TFrame", padding=(18, 16, 18, 10))
        head.pack(fill="x")
        ttk.Label(head, text="Technology & Skill Gap Analysis",
                  style="H1.TLabel").pack(side="left")

        buttons = ttk.Frame(head, style="T.TFrame")
        buttons.pack(side="right")
        self.refresh_button = ttk.Button(buttons, text="Refresh", style="Go.TButton",
                                         command=self.refresh)
        self.refresh_button.pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="HTML report", style="T.TButton",
                   command=self._open_html).pack(side="left", padx=3)
        ttk.Button(buttons, text="JSON", style="T.TButton",
                   command=lambda: self._export("json")).pack(side="left", padx=3)
        ttk.Button(buttons, text="CSV", style="T.TButton",
                   command=lambda: self._export("csv")).pack(side="left", padx=3)

        self.cards = ttk.Frame(self, style="T.TFrame", padding=(18, 0, 18, 12))
        self.cards.pack(fill="x")

        book = ttk.Notebook(self, style="T.TNotebook")
        book.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        self.book = book

        self.tab_summary = self._tab(book, "Summary")
        self.tab_plan = self._tab(book, "Plan")
        self.tab_roles = self._tab(book, "Roles")
        self.tab_gaps = self._tab(book, "Gaps")
        self.tab_strong = self._tab(book, "Strengths")
        self.tab_jobs = self._tab(book, "Adverts")
        self.tab_dict = self._tab(book, "Dictionary")

        self._build_summary()
        self._build_plan()
        self._build_roles()
        self._build_gaps()
        self._build_strong()
        self._build_jobs()
        self._build_dictionary()

        self.status = ttk.Label(self, text="", style="Dim.TLabel")
        self.status.pack(fill="x", padx=20, pady=(0, 12), anchor="w")

    def _tab(self, book: ttk.Notebook, label: str) -> ttk.Frame:
        frame = ttk.Frame(book, style="T.TFrame", padding=14)
        book.add(frame, text=label)
        return frame

    def _tree(
        self,
        parent: tk.Misc,
        columns: tuple[tuple[str, str, int, str], ...],
        *,
        height: int = 12,
    ) -> ttk.Treeview:
        """A sortable table. ``columns`` is (key, heading, width, anchor)."""
        holder = ttk.Frame(parent, style="T.TFrame")
        holder.pack(fill="both", expand=True)
        tree = ttk.Treeview(
            holder, columns=[key for key, _, _, _ in columns],
            show="headings", height=height, selectmode="browse",
        )
        for key, heading, width, anchor in columns:
            tree.heading(key, text=heading, anchor=anchor,
                         command=lambda k=key, t=tree: self._sort(t, k))
            tree.column(key, width=width, anchor=anchor, stretch=(anchor == "w"))
        bar = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        tree.tag_configure("ok", foreground=OK)
        tree.tag_configure("mid", foreground=MID)
        tree.tag_configure("bad", foreground=BAD)
        tree.tag_configure("dim", foreground=DIM)
        return tree

    @staticmethod
    def _sort(tree: ttk.Treeview, column: str) -> None:
        rows = [(tree.set(item, column), item) for item in tree.get_children("")]
        descending = getattr(tree, f"_desc_{column}", False)

        def key(pair: tuple[str, str]):
            text = pair[0].replace("%", "").replace(",", ".").strip()
            try:
                return (0, float(text))
            except ValueError:
                return (1, pair[0].casefold())

        rows.sort(key=key, reverse=not descending)
        setattr(tree, f"_desc_{column}", not descending)
        for index, (_, item) in enumerate(rows):
            tree.move(item, "", index)

    # -- tabs --------------------------------------------------------------- #

    def _build_summary(self) -> None:
        top = ttk.Frame(self.tab_summary, style="T.TFrame")
        top.pack(fill="both", expand=True)
        ttk.Label(top, text="ALAN ALAN NEREDE DURUYORSUN",
                  style="H2.TLabel").pack(anchor="w", pady=(0, 6))
        self.tree_categories = self._tree(top, (
            ("label", "Area", 210, "w"),
            ("demand", "Demand", 90, "e"),
            ("covered", "You have", 90, "e"),
            ("coverage", "Kapsam", 90, "e"),
            ("gap", "Total gap", 110, "e"),
        ), height=10)

        bottom = ttk.Frame(self.tab_summary, style="T.TFrame", padding=(0, 14, 0, 0))
        bottom.pack(fill="both", expand=True)
        self.mini: dict[str, ttk.Treeview] = {}
        for index, (key, label) in enumerate(
            (("countries", "Country"), ("levels", "Seniority"),
             ("languages", "Language asked"), ("modes", "Work mode"))
        ):
            column = ttk.Frame(bottom, style="T.TFrame")
            column.grid(row=0, column=index, sticky="nsew", padx=(0 if not index else 10, 0))
            ttk.Label(column, text=label.upper(), style="H2.TLabel").pack(
                anchor="w", pady=(0, 6))
            self.mini[key] = self._tree(column, (
                ("name", label, 150, "w"),
                ("count", "Adverts", 60, "e"),
            ), height=7)
        bottom.columnconfigure((0, 1, 2, 3), weight=1)

    def _build_plan(self) -> None:
        """What each missing technology is worth, measured against the corpus.

        The Gaps table ranks by how loudly the market asks. This one answers
        the question that actually decides what to do on a Saturday: if I
        learn this, how many of the adverts I am already applying to would I
        clear?
        """
        head = ttk.Frame(self.tab_plan, style="T.TFrame")
        head.pack(fill="x", pady=(0, 8))
        self.plan_headline = ttk.Label(head, text="", style="T.TLabel")
        self.plan_headline.pack(anchor="w")
        ttk.Label(
            head,
            text="Measured by re-scoring every captured advert as if the "
                 "technology had been added. \"Adds\" is exact and order-free; "
                 "\"clears 80%\" is cumulative, so it depends on the rows above it.",
            style="Dim.TLabel", wraplength=900, justify="left",
        ).pack(anchor="w", pady=(4, 0))

        self.tree_plan = self._tree(self.tab_plan, (
            ("step", "#", 40, "e"),
            ("name", "Technology", 210, "w"),
            ("category", "Area", 150, "w"),
            ("adverts", "Adverts", 80, "e"),
            ("must", "Required in", 95, "e"),
            ("gain", "Adds", 70, "e"),
            ("average", "Average fit", 95, "e"),
            ("unlocked", "Clears 80%", 95, "e"),
            ("total", "Running", 90, "e"),
        ), height=14)

        self.plan_footer = ttk.Label(self.tab_plan, text="", style="Dim.TLabel",
                                     wraplength=900, justify="left")
        self.plan_footer.pack(anchor="w", pady=(10, 0))

    def _fill_plan(self, analysis: Analysis) -> None:
        self._clear(self.tree_plan)
        steps = analysis.learning_path()
        scored = [item for item in analysis.fits if item.scored]
        if not steps or not scored:
            self.plan_headline.configure(
                text="Not enough scored adverts yet to price a technology."
            )
            self.plan_footer.configure(text="")
            return
        start = round(sum(item.fit for item in scored) / len(scored), 1)
        above = sum(1 for item in scored if item.fit >= 80)
        self.plan_headline.configure(
            text=f"{len(scored)} scored adverts · average fit {start}% · "
                 f"{above} of them already at 80% or better"
        )
        for index, step in enumerate(steps, 1):
            tag = "ok" if step.unlocked >= 10 else ("mid" if step.unlocked else "dim")
            self.tree_plan.insert("", "end", values=(
                index,
                step.name,
                tech_analysis.category_label(step.category),
                step.adverts,
                f"{round(step.must_share * 100)}%",
                f"+{step.gain}",
                f"{step.average_fit}%",
                f"+{step.unlocked}" if step.unlocked else "-",
                step.total_unlocked,
            ), tags=(tag,))
        last = steps[-1]
        self.plan_footer.configure(
            text=f"All {len(steps)} together: average fit {start}% -> "
                 f"{last.average_fit}%, and adverts at 80% or better "
                 f"{above} -> {last.total_unlocked}. A row you already know but "
                 "never wrote down counts here exactly like one you do not know "
                 "- if it is the former, the cheaper fix is the CV."
        )

    def _build_roles(self) -> None:
        """What each kind of role asks for.

        The gap table ranks the whole market at once, which blurs the thing
        that decides where to apply: a Network Engineer advert and a Support
        advert want different stacks, and a technology that looks like a minor
        gap overall can be in nearly every advert of one family.
        """
        ttk.Label(
            self.tab_roles,
            text="What each kind of role actually asks for. Percentages are the "
                 "share of that role's adverts naming the technology, counted "
                 "once per advert. Expand a role to see it.",
            style="Dim.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        holder = ttk.Frame(self.tab_roles, style="T.TFrame")
        holder.pack(fill="both", expand=True)
        tree = ttk.Treeview(
            holder,
            columns=("share", "adverts", "mine", "detail"),
            show="tree headings",
            height=22,
            selectmode="browse",
        )
        tree.heading("#0", text="Role / technology", anchor="w")
        tree.column("#0", width=290, anchor="w", stretch=True)
        for key, heading, width, anchor in (
            ("share", "Share", 80, "e"),
            ("adverts", "Adverts", 80, "e"),
            ("mine", "You have", 90, "e"),
            ("detail", "Notes", 380, "w"),
        ):
            tree.heading(key, text=heading, anchor=anchor)
            tree.column(key, width=width, anchor=anchor, stretch=(anchor == "w"))
        bar = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        for tag, colour in (("ok", OK), ("mid", MID), ("bad", BAD), ("dim", DIM)):
            tree.tag_configure(tag, foreground=colour)
        tree.tag_configure("role", foreground=ACCENT, font=("Segoe UI", 9, "bold"))
        self.tree_roles = tree

    def _fill_roles(self, analysis: Analysis) -> None:
        tree = self.tree_roles
        self._clear(tree)
        for role in analysis.roles():
            titles = ", ".join(name for name, _ in role.titles.most_common(3) if name)
            parent = tree.insert(
                "", "end",
                text=f"{role.family}  ({role.adverts})",
                values=("", role.adverts, "", titles[:110]),
                tags=("role",),
                open=(role.adverts >= 10),
            )
            for name, count, share in role.top:
                years = role.have_years.get(name)
                # Red is not "you are bad at this" -- it is "this role asks for
                # it and you have nothing recorded", which is the only row here
                # that should pull the eye.
                if years:
                    tag = "ok" if years >= 3 else "mid"
                    mine = f"{years:g}y"
                    note = ""
                else:
                    tag = "bad"
                    mine = "-"
                    note = "not in your records"
                tree.insert(
                    parent, "end",
                    text=f"    {name}",
                    values=(f"{share}%", f"{count}/{role.adverts}", mine, note),
                    tags=(tag,),
                )

    def _build_gaps(self) -> None:
        bar = ttk.Frame(self.tab_gaps, style="T.TFrame")
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="Filter:", style="T.TLabel").pack(side="left")
        self.gap_filter = ttk.Entry(bar, style="T.TEntry", width=28)
        self.gap_filter.pack(side="left", padx=8)
        self.gap_filter.bind("<KeyRelease>", lambda _event: self._apply_gap_filter())
        ttk.Label(
            bar,
            text="Gap = demand x how far short you are - \"none recorded\" means it "
                 "appears in none of your records, not that you cannot do it",
            style="Dim.TLabel",
        ).pack(side="left", padx=(14, 0))

        self.tree_gaps = self._tree(self.tab_gaps, (
            ("name", "Technology", 190, "w"),
            ("mine", "You have", 90, "e"),
            ("demand", "Demand", 75, "e"),
            ("must", "Required in", 80, "e"),
            ("need", "Asked", 80, "e"),
            ("gap", "Gap", 75, "e"),
            ("partners", "Asked alongside", 250, "w"),
            ("category", "Area", 150, "w"),
        ), height=20)

    def _build_strong(self) -> None:
        ttk.Label(
            self.tab_strong,
            text="What the market asks for and you already cover - these are the "
                 "things to lead with on the CV.",
            style="Dim.TLabel",
        ).pack(anchor="w", pady=(0, 8))
        self.tree_strong = self._tree(self.tab_strong, (
            ("name", "Technology", 220, "w"),
            ("mine", "Deneyimin", 110, "e"),
            ("demand", "Demand", 90, "e"),
            ("adverts", "Adverts", 70, "e"),
            ("questions", "Soru", 70, "e"),
            ("category", "Area", 180, "w"),
        ), height=20)

    #: The views worth one click at four hundred adverts. Each is a predicate
    #: over an AdvertFit; "Poor fit" and "Off target" are the two that answer
    #: a real question, and both are buried at the bottom of a list sorted by
    #: fit, which is where a text box cannot reach them.
    JOB_VIEWS: tuple[tuple[str, str], ...] = (
        ("All", "all"),
        ("Poor fit (<60%)", "poor"),
        ("Off target", "stray"),
        ("Remote", "remote"),
        ("Senior", "senior"),
    )

    def _build_jobs(self) -> None:
        bar = ttk.Frame(self.tab_jobs, style="T.TFrame")
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="Filter:", style="T.TLabel").pack(side="left")
        self.job_filter = ttk.Entry(bar, style="T.TEntry", width=24)
        self.job_filter.pack(side="left", padx=8)
        self.job_filter.bind("<KeyRelease>", lambda _event: self._apply_job_filter())

        ttk.Label(bar, text="View:", style="T.TLabel").pack(side="left", padx=(14, 0))
        self.job_view = tk.StringVar(value="All")
        view = ttk.Combobox(
            bar, textvariable=self.job_view, state="readonly", width=16,
            style="T.TCombobox", values=[label for label, _ in self.JOB_VIEWS],
        )
        view.pack(side="left", padx=8)
        view.bind("<<ComboboxSelected>>", lambda _event: self._apply_job_filter())

        self.job_count = ttk.Label(bar, text="", style="Dim.TLabel")
        self.job_count.pack(side="left", padx=(14, 0))
        ttk.Label(bar, text="Double-click opens the advert on LinkedIn",
                  style="Dim.TLabel").pack(side="right")

        self.tree_jobs = self._tree(self.tab_jobs, (
            ("title", "Advert", 260, "w"),
            ("company", "Company", 150, "w"),
            ("where", "Location", 130, "w"),
            ("family", "Area", 130, "w"),
            ("level", "Seniority", 100, "w"),
            ("fit", "Fit", 70, "e"),
            ("matched", "Matched", 80, "e"),
            ("missing", "You are missing", 260, "w"),
        ), height=20)
        self.tree_jobs.bind("<Double-1>", self._open_job)

    def _build_dictionary(self) -> None:
        panes = ttk.Frame(self.tab_dict, style="T.TFrame")
        panes.pack(fill="both", expand=True)
        panes.columnconfigure(0, weight=3)
        panes.columnconfigure(1, weight=2)
        panes.rowconfigure(0, weight=1)

        # -- left: what the miner found ------------------------------------ #
        left = ttk.Frame(panes, style="T.TFrame")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(left, text="FREQUENT TERMS NOT IN THE DICTIONARY",
                  style="H2.TLabel").pack(anchor="w", pady=(0, 4))
        ttk.Label(
            left,
            text="Terms the adverts use that the dictionary does not know. Pick a "
                 "category and add one; the next analysis counts it like any "
                 "other technology.",
            style="Dim.TLabel", wraplength=520, justify="left",
        ).pack(anchor="w", pady=(0, 8))

        self.tree_unknown = self._tree(left, (
            ("term", "Terim", 150, "w"),
            ("count", "Adverts", 55, "e"),
            ("example", "Example advert", 210, "w"),
            ("context", "Line it appeared in", 330, "w"),
        ), height=13)
        self.tree_unknown.bind("<<TreeviewSelect>>", self._on_unknown_select)

        actions = ttk.Frame(left, style="T.TFrame", padding=(0, 10, 0, 0))
        actions.pack(fill="x")
        ttk.Label(actions, text="Category:", style="T.TLabel").pack(side="left")
        self.category_choice = tk.StringVar(value=dict(CATEGORIES)["Other"])
        self.category_box = ttk.Combobox(
            actions, textvariable=self.category_choice, state="readonly",
            width=22, style="T.TCombobox",
            values=[label for _, label in CATEGORIES],
        )
        self.category_box.pack(side="left", padx=(8, 12))
        ttk.Button(actions, text="Add to dictionary", style="Go.TButton",
                   command=self._add_selected).pack(side="left")
        ttk.Button(actions, text="Never show again", style="T.TButton",
                   command=self._ignore_selected).pack(side="left", padx=8)

        # -- right: what the user has added -------------------------------- #
        right = ttk.Frame(panes, style="T.TFrame")
        right.grid(row=0, column=1, sticky="nsew")
        ttk.Label(right, text="YOUR OWN ENTRIES", style="H2.TLabel").pack(
            anchor="w", pady=(0, 4))
        ttk.Label(
            right,
            text="These live in data/tech_dictionary.json and take precedence over "
                 "the built-in table.",
            style="Dim.TLabel", wraplength=380, justify="left",
        ).pack(anchor="w", pady=(0, 8))

        self.tree_user = self._tree(right, (
            ("name", "Terim", 140, "w"),
            ("category", "Area", 130, "w"),
            ("aliases", "Takma adlar", 200, "w"),
        ), height=10)

        manual = ttk.Frame(right, style="T.TFrame", padding=(0, 10, 0, 0))
        manual.pack(fill="x")
        ttk.Button(manual, text="Remove selected", style="T.TButton",
                   command=self._remove_selected).pack(side="left")
        ttk.Button(manual, text="Gizlenenleri geri al", style="T.TButton",
                   command=self._restore_ignored).pack(side="left", padx=8)

        add = ttk.Frame(right, style="T.TFrame", padding=(0, 12, 0, 0))
        add.pack(fill="x")
        ttk.Label(add, text="Add manually - name, aliases (comma separated), category on the left:",
                  style="Dim.TLabel").pack(anchor="w")
        row = ttk.Frame(add, style="T.TFrame", padding=(0, 6, 0, 0))
        row.pack(fill="x")
        self.manual_name = ttk.Entry(row, style="T.TEntry", width=16)
        self.manual_name.pack(side="left")
        self.manual_aliases = ttk.Entry(row, style="T.TEntry", width=20)
        self.manual_aliases.pack(side="left", padx=6)
        ttk.Button(row, text="Add", style="T.TButton",
                   command=self._add_manual).pack(side="left")

    # -- loading ------------------------------------------------------------ #

    def refresh(self) -> None:
        """Re-read every database on a worker thread."""
        if self._busy:
            return
        self._busy = True
        self._say("Analysis ediliyor…")
        threading.Thread(target=self._work, daemon=True).start()
        self.after(80, self._poll)

    def _work(self) -> None:
        """Runs off the main thread, so it touches nothing but the queue.

        Tk is not thread-safe and ``after`` from a worker is only accidentally
        so; the result is handed over through a queue that the main thread
        polls instead.
        """
        try:
            tech_analysis.reload_dictionary()
            self._results.put(("ok", tech_analysis.collect()))
        except Exception as exc:  # noqa: BLE001 - report it in the window
            self._results.put(("error", exc))

    def _poll(self) -> None:
        try:
            kind, payload = self._results.get_nowait()
        except queue.Empty:
            self.after(120, self._poll)
            return
        if kind == "ok":
            self._loaded(payload)
        else:
            self._failed(payload)

    def _failed(self, exc: Exception) -> None:
        self._busy = False
        self._say(f"Analysis failed: {type(exc).__name__}: {exc}")
        messagebox.showerror("Analysis", f"{type(exc).__name__}: {exc}", parent=self)

    def _loaded(self, analysis: Analysis) -> None:
        self._busy = False
        self._dictionary_dirty = False
        self.refresh_button.configure(text="Refresh")
        self.analysis = analysis
        self._fill_cards(analysis)
        self._fill_categories(analysis)
        self._fill_plan(analysis)
        self._fill_roles(analysis)
        self._fill_gaps(analysis)
        self._fill_strong(analysis)
        self._fill_jobs(analysis)
        self._fill_dictionary(analysis)
        stray = len(analysis.off_target())
        note = f" - {stray} adverts off target" if stray else ""
        self._say(
            f"{analysis.adverts} advert bodies, {analysis.questions} employer questions, "
            f"{len(tech_analysis.TECHNOLOGIES)} dictionary entries{note}"
        )

    def _say(self, text: str) -> None:
        self.status.configure(text=text)

    # -- filling ------------------------------------------------------------ #

    def _fill_cards(self, analysis: Analysis) -> None:
        for child in self.cards.winfo_children():
            child.destroy()
        scored = [item for item in analysis.fits if item.scored]
        average = round(sum(item.fit for item in scored) / len(scored)) if scored else 0
        asked = len([e for e in analysis.demand.values() if e.demand])
        covered = len([e for e in analysis.demand.values()
                       if e.demand and (e.my_years or 0) > 0])
        cards = (
            (str(analysis.adverts), "advert bodies"),
            (str(analysis.questions), "employer questions"),
            (str(asked), "technologies asked for"),
            (f"{covered}/{asked}", "you have on record"),
            (f"{average}%" if scored else "—", "average fit"),
            (str(len(analysis.unknown)), "dictionary candidates"),
        )
        for index, (value, label) in enumerate(cards):
            card = ttk.Frame(self.cards, style="Card.TFrame", padding=(16, 10))
            card.grid(row=0, column=index, sticky="ew", padx=(0 if not index else 8, 0))
            ttk.Label(card, text=value, style="Stat.TLabel").pack(anchor="w")
            ttk.Label(card, text=label, style="CardDim.TLabel").pack(anchor="w")
        self.cards.columnconfigure(tuple(range(len(cards))), weight=1)

    @staticmethod
    def _clear(tree: ttk.Treeview) -> None:
        tree.delete(*tree.get_children(""))

    def _fill_categories(self, analysis: Analysis) -> None:
        self._clear(self.tree_categories)
        for row in analysis.categories():
            share = round(row.coverage * 100)
            tag = "ok" if share >= 70 else ("mid" if share >= 35 else "bad")
            self.tree_categories.insert(
                "", "end",
                values=(row.label, f"{row.demand:g}", f"{row.covered}/{row.total}",
                        f"{share}%", f"{row.gap:g}"),
                tags=(tag,),
            )
        for key, counter in (
            ("countries", analysis.countries),
            ("levels", analysis.levels),
            ("languages", analysis.languages),
            ("modes", analysis.modes),
        ):
            tree = self.mini[key]
            self._clear(tree)
            for name, count in counter.most_common(12):
                tree.insert("", "end", values=(name, count))

    def _gap_rows(self, analysis: Analysis) -> list[tuple]:
        rows = []
        for entry in analysis.ranked_gaps(200):
            years = entry.my_years or 0
            mine = f"{years:g}y" if years else "none recorded"
            rows.append((
                entry.name,
                mine,
                f"{entry.demand:g}",
                f"{round(entry.must_share * 100)}%" if entry.adverts else "—",
                f"{entry.need_years:g}y" if entry.need_years else "-",
                f"{entry.gap:g}",
                ", ".join(name for name, _ in entry.partners.most_common(4)) or "—",
                tech_analysis.category_label(entry.category),
            ))
        return rows

    def _fill_gaps(self, analysis: Analysis) -> None:
        self._rows["gaps"] = self._gap_rows(analysis)
        self._apply_gap_filter()

    def _apply_gap_filter(self) -> None:
        needle = self.gap_filter.get().strip().casefold()
        self._clear(self.tree_gaps)
        for row in self._rows.get("gaps", []):
            if needle and needle not in " ".join(str(cell) for cell in row).casefold():
                continue
            tag = "bad" if row[1] == "none recorded" else "mid"
            self.tree_gaps.insert("", "end", values=row, tags=(tag,))

    def _fill_strong(self, analysis: Analysis) -> None:
        self._clear(self.tree_strong)
        for entry in analysis.strengths(60):
            self.tree_strong.insert("", "end", values=(
                entry.name,
                f"{(entry.my_years or 0):g}y",
                f"{entry.demand:g}",
                entry.adverts,
                entry.questions,
                tech_analysis.category_label(entry.category),
            ), tags=("ok",))

    def _fill_jobs(self, analysis: Analysis) -> None:
        rows = []
        for item in analysis.fits:
            where = " · ".join(part for part in (item.country, item.mode) if part) or "—"
            rows.append((
                item.title or f"Advert {item.job_id}",
                item.company or "—",
                where,
                item.family,
                item.level,
                f"{item.fit}%" if item.scored else "too thin",
                f"{len(item.have)}/{len(item.wanted)}",
                ", ".join(item.missing[:6]) or "—",
                item.job_id,
                item,  # kept out of the visible columns, for the view filters
            ))
        self._rows["jobs"] = rows
        self._apply_job_filter()

    def _job_in_view(self, item) -> bool:
        view = dict(self.JOB_VIEWS).get(self.job_view.get(), "all")
        if view == "poor":
            return item.scored and item.fit < 60
        if view == "stray":
            return item.off_target
        if view == "remote":
            return item.mode == "Remote"
        if view == "senior":
            return item.level in ("Senior", "Lead / Principal", "Manager")
        return True

    def _apply_job_filter(self) -> None:
        needle = self.job_filter.get().strip().casefold()
        self._clear(self.tree_jobs)
        shown = 0
        rows = self._rows.get("jobs", [])
        for row in rows:
            if not self._job_in_view(row[-1]):
                continue
            if needle and needle not in " ".join(
                str(cell) for cell in row[:-1]
            ).casefold():
                continue
            score = row[5]
            if not score.endswith("%"):
                tag = "dim"
            else:
                value = int(score.rstrip("%") or 0)
                tag = "ok" if value >= 75 else ("mid" if value >= 50 else "bad")
            # The job id rides along as the item id, so a double-click can use it.
            self.tree_jobs.insert("", "end", iid=row[-2] or None,
                                  values=row[:-2], tags=(tag,))
            shown += 1
        self.job_count.configure(text=f"{shown} of {len(rows)}")

    def _fill_dictionary(self, analysis: Analysis) -> None:
        self._clear(self.tree_unknown)
        for item in analysis.unknown:
            self.tree_unknown.insert("", "end", iid=item.term, values=(
                item.term, item.adverts, item.example or "—", item.context or "—"
            ))
        self._fill_user_entries()

    def _fill_user_entries(self) -> None:
        self._clear(self.tree_user)
        labels = dict(CATEGORIES)
        for name, (category, aliases) in sorted(user_entries().items()):
            self.tree_user.insert("", "end", iid=name, values=(
                name, labels.get(category, category), ", ".join(aliases)
            ))

    # -- actions ------------------------------------------------------------ #

    def _selected_term(self) -> tuple[str, str] | None:
        """The highlighted mined term, with the line it was found on."""
        selection = self.tree_unknown.selection()
        if not selection:
            messagebox.showinfo("Dictionary", "Select a term from the list first.", parent=self)
            return None
        values = self.tree_unknown.item(selection[0], "values")
        context = " ".join(str(value) for value in values[2:])
        return str(values[0]), context

    def _on_unknown_select(self, _event: object = None) -> None:
        """Pre-select the category the term most likely belongs to."""
        selection = self.tree_unknown.selection()
        if not selection:
            return
        values = self.tree_unknown.item(selection[0], "values")
        guess = suggest_category(
            str(values[0]), " ".join(str(value) for value in values[2:])
        )
        self.category_choice.set(dict(CATEGORIES).get(guess, "Other"))

    def _category_key(self) -> str:
        wanted = self.category_choice.get()
        for key, label in CATEGORIES:
            if label == wanted:
                return key
        return "Other"

    def _add_selected(self) -> None:
        picked = self._selected_term()
        if picked is None:
            return
        term, _ = picked
        if add_term(term, self._category_key(), (term.casefold(),)):
            self.tree_unknown.delete(term) if self.tree_unknown.exists(term) else None
            self._after_dictionary_change(f"{term} added to the dictionary")

    def _ignore_selected(self) -> None:
        picked = self._selected_term()
        if picked is None:
            return
        term, _ = picked
        if ignore_term(term):
            if self.tree_unknown.exists(term):
                self.tree_unknown.delete(term)
            self._after_dictionary_change(f"{term} will not be suggested again")

    def _remove_selected(self) -> None:
        selection = self.tree_user.selection()
        if not selection:
            messagebox.showinfo("Dictionary", "Select one of your own entries first.",
                                parent=self)
            return
        name = selection[0]
        if remove_term(name):
            self._after_dictionary_change(f"{name} removed")

    def _restore_ignored(self) -> None:
        from app.tech_dictionary import ignored_terms

        terms = sorted(ignored_terms())
        if not terms:
            messagebox.showinfo("Dictionary", "No hidden terms.", parent=self)
            return
        for term in terms:
            unignore_term(term)
        self._after_dictionary_change(f"{len(terms)} hidden terms restored")

    def _add_manual(self) -> None:
        name = self.manual_name.get().strip()
        if not name:
            messagebox.showinfo("Dictionary", "Type a term name.", parent=self)
            return
        raw = self.manual_aliases.get().strip()
        aliases = tuple(part.strip() for part in raw.split(",") if part.strip())
        if add_term(name, self._category_key(), aliases or (name.casefold(),)):
            self.manual_name.delete(0, "end")
            self.manual_aliases.delete(0, "end")
            self._after_dictionary_change(f"{name} added to the dictionary")

    def _after_dictionary_change(self, message: str) -> None:
        # The numbers on screen were produced by the old dictionary, so mark
        # the refresh button until they have been recomputed.
        self._dictionary_dirty = True
        self.refresh_button.configure(text="Yenile ●")
        self._fill_user_entries()
        self._say(f"{message} - press Refresh to update the numbers.")

    def _open_job(self, _event: object = None) -> None:
        selection = self.tree_jobs.selection()
        if not selection or not selection[0].isdigit():
            return
        webbrowser.open(f"https://www.linkedin.com/jobs/view/{selection[0]}/")

    def _open_html(self) -> None:
        try:
            from app.tech_report import build_report

            _open(build_report(analysis=self.analysis))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Rapor", f"{type(exc).__name__}: {exc}", parent=self)

    def _export(self, kind: str) -> None:
        try:
            from app.tech_report import export_csv, export_json

            writer = export_json if kind == "json" else export_csv
            path = writer(self.analysis)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Export", f"{type(exc).__name__}: {exc}",
                                 parent=self)
            return
        self._say(f"Written: {path}")


def open_window(master: tk.Misc | None = None) -> TechWindow:
    window = TechWindow(master)
    window.transient(master) if master is not None else None
    window.focus_set()
    return window


def main() -> int:  # pragma: no cover - manual run
    root = tk.Tk()
    root.withdraw()
    window = TechWindow(root)
    window.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover - manual run
    raise SystemExit(main())
