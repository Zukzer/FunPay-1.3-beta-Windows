# -*- coding: utf-8 -*-
"""Тёмная неоновая тема Zukzer для ttk-интерфейса."""
import tkinter as tk
from tkinter import ttk

BG = "#0b1020"
HEADER_BG = "#0f172a"
SURFACE = "#121b30"
SURFACE_ALT = "#1c2945"
INPUT_BG = "#0d1628"
BORDER = "#2a3a5c"
TEXT = "#e8eefc"
MUTED = "#94a3b8"
ACCENT = "#22d3ee"
ACCENT_DARK = "#0e7490"
DANGER = "#b91c1c"
FONT = "Segoe UI"


def apply(root) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    root.configure(bg=BG)
    style.configure("TFrame", background=BG)
    style.configure("Header.TFrame", background=HEADER_BG)
    style.configure("TLabel", background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=(FONT, 9))
    style.configure("MutedHeader.TLabel", background=HEADER_BG, foreground=MUTED, font=(FONT, 9))
    style.configure("Brand.TLabel", background=HEADER_BG, foreground=TEXT, font=(FONT, 16, "bold"))
    style.configure("BrandAccent.TLabel", background=HEADER_BG, foreground=ACCENT,
                    font=(FONT, 16, "bold"))
    style.configure("Status.TLabel", background=HEADER_BG, foreground=ACCENT,
                    font=(FONT, 10, "bold"))
    style.configure("TLabelframe", background=BG, bordercolor=BORDER, lightcolor=BORDER,
                    darkcolor=BORDER, relief="solid", borderwidth=1, padding=8)
    style.configure("TLabelframe.Label", background=BG, foreground=ACCENT,
                    font=(FONT, 10, "bold"))
    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=[0, 0, 0, 0])
    style.configure("TNotebook.Tab", background=SURFACE, foreground=MUTED,
                    padding=[16, 8], font=(FONT, 10, "bold"), borderwidth=0)
    style.map("TNotebook.Tab",
              background=[("selected", ACCENT_DARK), ("active", SURFACE_ALT)],
              foreground=[("selected", "#ffffff"), ("active", TEXT)])
    style.configure("TButton", background=SURFACE_ALT, foreground=TEXT, borderwidth=0,
                    focusthickness=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("TButton",
              background=[("active", "#2b3a5e"), ("disabled", "#182238")],
              foreground=[("disabled", MUTED)])
    style.configure("Accent.TButton", background=ACCENT, foreground="#04121d",
                    borderwidth=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("Accent.TButton",
              background=[("active", "#67e8f9"), ("disabled", "#182238")],
              foreground=[("disabled", MUTED)])
    style.configure("Danger.TButton", background=DANGER, foreground="#ffffff",
                    borderwidth=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("Danger.TButton",
              background=[("active", "#dc2626"), ("disabled", "#182238")],
              foreground=[("disabled", MUTED)])
    style.configure("Ghost.TButton", background=HEADER_BG, foreground=ACCENT,
                    borderwidth=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("Ghost.TButton", background=[("active", SURFACE_ALT)])
    style.configure("TEntry", fieldbackground=INPUT_BG, foreground=TEXT,
                    insertcolor=ACCENT, bordercolor=BORDER, lightcolor=BORDER,
                    darkcolor=BORDER, padding=5)
    style.map("TEntry", fieldbackground=[("disabled", SURFACE)],
              foreground=[("disabled", MUTED)])
    style.configure("TCombobox", fieldbackground=INPUT_BG, background=SURFACE_ALT,
                    foreground=TEXT, arrowcolor=ACCENT, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, padding=5)
    style.map("TCombobox",
              fieldbackground=[("readonly", INPUT_BG), ("disabled", SURFACE)],
              foreground=[("readonly", TEXT), ("disabled", MUTED)],
              selectbackground=[("readonly", INPUT_BG)],
              selectforeground=[("readonly", TEXT)])
    style.configure("TCheckbutton", background=BG, foreground=TEXT, font=(FONT, 10))
    style.map("TCheckbutton", background=[("active", BG)], foreground=[("active", TEXT)])
    style.configure("TRadiobutton", background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE,
                    foreground=TEXT, bordercolor=BORDER, borderwidth=0,
                    rowheight=28, font=(FONT, 10))
    style.map("Treeview", background=[("selected", "#1d4ed8")],
              foreground=[("selected", "#ffffff")])
    style.configure("Treeview.Heading", background=SURFACE_ALT, foreground=ACCENT,
                    font=(FONT, 10, "bold"), relief="flat", padding=[8, 6], borderwidth=0)
    style.map("Treeview.Heading", background=[("active", "#263a63")])
    style.configure("TScrollbar", background=SURFACE_ALT, troughcolor=BG,
                    bordercolor=BG, arrowcolor=MUTED, borderwidth=0)
    style.map("TScrollbar", background=[("active", "#2b3a5e")])
    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=INPUT_BG,
                    bordercolor=BORDER, lightcolor=ACCENT, darkcolor=ACCENT)
    root.option_add("*TCombobox*Listbox.background", INPUT_BG)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", "#1d4ed8")
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")


def style_text_widgets(widget) -> None:
    for child in widget.winfo_children():
        if isinstance(child, tk.Text):
            try:
                child.configure(bg=INPUT_BG, fg=TEXT, insertbackground=ACCENT,
                                selectbackground="#1d4ed8", selectforeground="#ffffff",
                                relief="flat", highlightthickness=1,
                                highlightbackground=BORDER, highlightcolor=ACCENT)
            except Exception:  # noqa: BLE001
                pass
        style_text_widgets(child)
