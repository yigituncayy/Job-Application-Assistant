from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

ROOT = Path(__file__).resolve().parent


class ApplyGUI(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("LinkedIn Apply Assistant")
        self.geometry("980x620")
        self.minsize(900, 560)
        self.configure(bg="#0f172a")
        self.processes: dict[str, subprocess.Popen] = {}

        self._style()
        self._build()
        self.after(1000, self._refresh_status)

    def _style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure("Root.TFrame", background="#0f172a")
        style.configure("Card.TFrame", background="#172033")
        style.configure(
            "Title.TLabel",
            background="#0f172a",
            foreground="#f8fafc",
            font=("Segoe UI", 22, "bold"),
        )
        style.configure(
            "Sub.TLabel",
            background="#0f172a",
            foreground="#94a3b8",
            font=("Segoe UI", 10),
        )
        style.configure(
            "CardTitle.TLabel",
            background="#172033",
            foreground="#f8fafc",
            font=("Segoe UI", 13, "bold"),
        )
        style.configure(
            "CardText.TLabel",
            background="#172033",
            foreground="#94a3b8",
            font=("Segoe UI", 9),
        )
        style.configure(
            "State.TLabel",
            background="#172033",
            foreground="#cbd5e1",
            font=("Consolas", 9, "bold"),
        )
        style.configure(
            "Action.TButton",
            font=("Segoe UI", 10, "bold"),
            padding=(14, 9),
        )
        style.configure("Secondary.TButton", padding=(10, 7))

    def _build(self) -> None:
        root = ttk.Frame(self, style="Root.TFrame", padding=24)
        root.pack(fill="both", expand=True)

        ttk.Label(root, text="LinkedIn Apply Assistant", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            root,
            text="Easy Apply, LinkedIn External ve Shortlist Center — ayrı prosesler, tek kontrol paneli",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(4, 20))

        cards = ttk.Frame(root, style="Root.TFrame")
        cards.pack(fill="x")

        self._card(
            cards,
            key="easy",
            title="1  Easy Apply",
            desc="Mevcut çalışan LinkedIn Easy Apply motoru.",
            entry="easy_main.py",
            column=0,
        )
        self._card(
            cards,
            key="external",
            title="2  LinkedIn External",
            desc="External URL → Shortlist veya Local ATS.",
            entry="external_main.py",
            column=1,
        )
        self._card(
            cards,
            key="shortlist",
            title="3  Shortlist Autopilot",
            desc="Kendi hedeflerinden otomatik bulur, filtreler, queue/prefill/approve/submit yapar.",
            entry="shortlist_auto_main.py",
            column=2,
        )

        cards.columnconfigure((0, 1, 2), weight=1)

        controls = ttk.Frame(root, style="Card.TFrame", padding=18)
        controls.pack(fill="x", pady=(18, 0))

        ttk.Label(controls, text="Hızlı Başlat", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 10)
        )
        ttk.Button(
            controls,
            text="Easy + External",
            style="Action.TButton",
            command=lambda: self._start_many(("easy", "external")),
        ).grid(row=1, column=0, padx=(0, 8), sticky="ew")
        ttk.Button(
            controls,
            text="Tüm 3 Kolu Başlat",
            style="Action.TButton",
            command=lambda: self._start_many(("easy", "external", "shortlist")),
        ).grid(row=1, column=1, padx=8, sticky="ew")
        ttk.Button(
            controls,
            text="Hepsini Durdur",
            style="Secondary.TButton",
            command=self._stop_all,
        ).grid(row=1, column=2, padx=8, sticky="ew")
        ttk.Button(
            controls,
            text="Manual Shortlist Center",
            style="Secondary.TButton",
            command=self._start_manual_shortlist,
        ).grid(row=1, column=3, padx=(8, 0), sticky="ew")

        ttk.Button(
            controls,
            text="Teknoloji Analizi",
            style="Action.TButton",
            command=self._open_tech_window,
        ).grid(row=2, column=0, padx=(0, 8), pady=(8, 0), sticky="ew")

        ttk.Button(
            controls,
            text="Analiz → HTML Rapor",
            style="Secondary.TButton",
            command=self._open_tech_report,
        ).grid(row=2, column=1, padx=8, pady=(8, 0), sticky="ew")

        ttk.Button(
            controls,
            text="Sözlük Dosyası",
            style="Secondary.TButton",
            command=self._open_dictionary,
        ).grid(row=2, column=2, padx=8, pady=(8, 0), sticky="ew")

        ttk.Button(
            controls,
            text="Data Klasörü",
            style="Secondary.TButton",
            command=lambda: self._open_path(ROOT / "data"),
        ).grid(row=2, column=3, padx=(8, 0), pady=(8, 0), sticky="ew")

        ttk.Button(
            controls,
            text="Gelen Kutusu Triyajı",
            style="Action.TButton",
            command=self._open_mail_window,
        ).grid(row=3, column=0, padx=(0, 8), pady=(8, 0), sticky="ew")
        for col in range(4):
            controls.columnconfigure(col, weight=1)

        info = ttk.Frame(root, style="Card.TFrame", padding=18)
        info.pack(fill="both", expand=True, pady=(18, 0))
        ttk.Label(info, text="Not", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(
            info,
            text=(
                "GUI sadece kontrol panelidir. Her motor kendi ayrı CMD penceresinde çalışır; "
                "terminal soruları ve manuel müdahaleler orada devam eder. Bu sayede GUI, "
                "çalışan Easy Apply/External/Shortlist kodlarına karışmaz."
            ),
            style="CardText.TLabel",
            wraplength=850,
            justify="left",
        ).pack(anchor="w", pady=(8, 0))

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _card(
        self,
        parent: ttk.Frame,
        *,
        key: str,
        title: str,
        desc: str,
        entry: str,
        column: int,
    ) -> None:
        frame = ttk.Frame(parent, style="Card.TFrame", padding=16)
        frame.grid(row=0, column=column, padx=(0 if column == 0 else 7, 0), sticky="nsew")

        ttk.Label(frame, text=title, style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(
            frame,
            text=desc,
            style="CardText.TLabel",
            wraplength=250,
            justify="left",
        ).pack(anchor="w", pady=(6, 16))

        state = ttk.Label(frame, text="● DURDU", style="State.TLabel")
        state.pack(anchor="w", pady=(0, 12))
        setattr(self, f"{key}_state", state)
        setattr(self, f"{key}_entry", entry)

        row = ttk.Frame(frame, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Button(
            row,
            text="Başlat",
            style="Action.TButton",
            command=lambda k=key: self._start(k),
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            row,
            text="Durdur",
            style="Secondary.TButton",
            command=lambda k=key: self._stop(k),
        ).pack(side="left", padx=(8, 0))

    def _start_manual_shortlist(self) -> None:
        entry = ROOT / "shortlist_main.py"
        flags = 0
        if os.name == "nt":
            flags = int(getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        try:
            subprocess.Popen([self._python(), str(entry)], cwd=str(ROOT), creationflags=flags)
        except Exception as exc:
            messagebox.showerror("Başlatma hatası", f"{type(exc).__name__}: {exc}")

    def _python(self) -> str:
        candidate = ROOT / ".venv" / "Scripts" / "python.exe"
        return str(candidate if candidate.exists() else Path(sys.executable))

    def _start(self, key: str) -> None:
        current = self.processes.get(key)
        if current is not None and current.poll() is None:
            return

        entry = ROOT / str(getattr(self, f"{key}_entry"))
        if not entry.exists():
            messagebox.showerror("Dosya yok", f"{entry} bulunamadı.")
            return

        flags = 0
        if os.name == "nt":
            flags = int(getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

        try:
            proc = subprocess.Popen(
                [self._python(), str(entry)],
                cwd=str(ROOT),
                creationflags=flags,
            )
            self.processes[key] = proc
            self._refresh_status()
        except Exception as exc:
            messagebox.showerror("Başlatma hatası", f"{type(exc).__name__}: {exc}")

    def _start_many(self, keys: tuple[str, ...]) -> None:
        for key in keys:
            self._start(key)

    def _stop(self, key: str) -> None:
        proc = self.processes.get(key)
        if proc is None or proc.poll() is not None:
            self._refresh_status()
            return
        try:
            proc.terminate()
        except Exception:
            pass
        self._refresh_status()

    def _stop_all(self) -> None:
        for key in tuple(self.processes):
            self._stop(key)

    def _refresh_status(self) -> None:
        for key in ("easy", "external", "shortlist"):
            proc = self.processes.get(key)
            label: ttk.Label = getattr(self, f"{key}_state")
            if proc is not None and proc.poll() is None:
                label.configure(text=f"● ÇALIŞIYOR   PID {proc.pid}", foreground="#4ade80")
            else:
                code = None if proc is None else proc.poll()
                suffix = "" if code in (None, 0) else f"   exit={code}"
                label.configure(text=f"● DURDU{suffix}", foreground="#94a3b8")
        self.after(1000, self._refresh_status)

    @staticmethod
    def _open_path(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])

    def _open_tech_window(self) -> None:
        """Open the analysis in-app, where the dictionary can also be edited."""
        existing = getattr(self, "_tech_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_set()
            return
        try:
            sys.path.insert(0, str(ROOT))
            from app.tech_gui import TechWindow

            self._tech_window = TechWindow(self)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "Teknoloji Analizi", f"Pencere açılamadı:\n{type(exc).__name__}: {exc}"
            )

    def _open_mail_window(self) -> None:
        """The Gmail triage window. Reused if it is already open."""
        existing = getattr(self, "_mail_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_set()
            return
        try:
            sys.path.insert(0, str(ROOT))
            from app.mailbox.gui import MailWindow

            self._mail_window = MailWindow(self)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "Gelen Kutusu", f"Pencere açılamadı:\n{type(exc).__name__}: {exc}"
            )

    def _open_tech_report(self) -> None:
        """Rebuild the skills-gap report from the latest data and open it."""
        try:
            sys.path.insert(0, str(ROOT))
            from app.tech_report import build_report

            report = build_report()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "Teknoloji Analizi", f"Rapor üretilemedi:\n{exc}"
            )
            return
        if os.name == "nt":
            os.startfile(str(report))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(report)])

    def _open_dictionary(self) -> None:
        """Show the file the GUI writes accepted and dismissed terms into."""
        path = ROOT / "data" / "tech_dictionary.json"
        if not path.exists():
            messagebox.showinfo(
                "Sözlük",
                "Henüz kendi sözlük kaydın yok.\n\nTeknoloji Analizi → Sözlük "
                "sekmesinden terim ekleyince bu dosya oluşur:\n"
                f"{path}",
            )
            return
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])

    def _on_close(self) -> None:
        # Do not kill application workers when the cosmetic dashboard closes.
        self.destroy()


if __name__ == "__main__":
    ApplyGUI().mainloop()
