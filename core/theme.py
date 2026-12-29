# -*- coding: utf-8 -*-
"""Темы оформления: светлая (стандартная), тёмная Zukzer и кастомные палитры."""
import tkinter as tk
from tkinter import ttk

FONT = "Segoe UI"

THEME_ORDER = ["light", "dark", "neon", "midnight", "emerald", "sunset", "graphite"]

THEMES = {
    "light": {
        "name": "Светлая",
        "family": "light",
        "bg": "#f4f7fb",
        "header_bg": "#ffffff",
        "surface": "#ffffff",
        "surface_alt": "#e5edf7",
        "input_bg": "#ffffff",
        "border": "#cbd5e1",
        "text": "#0f172a",
        "muted": "#64748b",
        "accent": "#0e7490",
        "accent_dark": "#0b5f78",
        "accent_hover": "#0891b2",
        "danger": "#dc2626",
        "danger_hover": "#b91c1c",
        "on_accent": "#ffffff",
        "disabled_bg": "#e2e8f0",
        "disabled_fg": "#94a3b8",
        "select_bg": "#0e7490",
        "select_fg": "#ffffff",
        "hover_bg": "#dbe7f5",
        "heading_hover": "#d7e5f5",
    },
    "dark": {
        "name": "Тёмная Zukzer",
        "family": "dark",
        "bg": "#0b1020",
        "header_bg": "#0f172a",
        "surface": "#121b30",
        "surface_alt": "#1c2945",
        "input_bg": "#0d1628",
        "border": "#2a3a5c",
        "text": "#e8eefc",
        "muted": "#94a3b8",
        "accent": "#22d3ee",
        "accent_dark": "#0e7490",
        "accent_hover": "#67e8f9",
        "danger": "#b91c1c",
        "danger_hover": "#dc2626",
        "on_accent": "#04121d",
        "disabled_bg": "#182238",
        "disabled_fg": "#94a3b8",
        "select_bg": "#1d4ed8",
        "select_fg": "#ffffff",
        "hover_bg": "#2b3a5e",
        "heading_hover": "#263a63",
    },
    "neon": {
        "name": "Неоновая бирюза",
        "family": "custom",
        "bg": "#05161a",
        "header_bg": "#082328",
        "surface": "#0b242b",
        "surface_alt": "#12343d",
        "input_bg": "#071c21",
        "border": "#1e4d57",
        "text": "#e6fffb",
        "muted": "#7fb7b8",
        "accent": "#2dd4bf",
        "accent_dark": "#0f766e",
        "accent_hover": "#5eead4",
        "danger": "#b91c1c",
        "danger_hover": "#dc2626",
        "on_accent": "#042f2e",
        "disabled_bg": "#0c2a30",
        "disabled_fg": "#6b8f92",
        "select_bg": "#0f766e",
        "select_fg": "#ffffff",
        "hover_bg": "#1a4753",
        "heading_hover": "#16414b",
    },
    "midnight": {
        "name": "Полночная синяя",
        "family": "custom",
        "bg": "#070b1f",
        "header_bg": "#0b1230",
        "surface": "#0e173d",
        "surface_alt": "#172455",
        "input_bg": "#0a1130",
        "border": "#2a3a7a",
        "text": "#e8edff",
        "muted": "#95a4d4",
        "accent": "#818cf8",
        "accent_dark": "#4338ca",
        "accent_hover": "#a5b4fc",
        "danger": "#be123c",
        "danger_hover": "#e11d48",
        "on_accent": "#ffffff",
        "disabled_bg": "#121a3a",
        "disabled_fg": "#7180aa",
        "select_bg": "#4338ca",
        "select_fg": "#ffffff",
        "hover_bg": "#223474",
        "heading_hover": "#1c2a5e",
    },
    "emerald": {
        "name": "Изумруд",
        "family": "custom",
        "bg": "#05150f",
        "header_bg": "#082118",
        "surface": "#0b2a1e",
        "surface_alt": "#123d2d",
        "input_bg": "#071c14",
        "border": "#1e5a42",
        "text": "#e7fff4",
        "muted": "#88b8a2",
        "accent": "#34d399",
        "accent_dark": "#047857",
        "accent_hover": "#6ee7b7",
        "danger": "#b91c1c",
        "danger_hover": "#dc2626",
        "on_accent": "#022c22",
        "disabled_bg": "#0c2b20",
        "disabled_fg": "#6d9987",
        "select_bg": "#047857",
        "select_fg": "#ffffff",
        "hover_bg": "#1a4e3a",
        "heading_hover": "#14503a",
    },
    "sunset": {
        "name": "Закат",
        "family": "custom",
        "bg": "#1a0f1e",
        "header_bg": "#261323",
        "surface": "#2b1928",
        "surface_alt": "#3d2538",
        "input_bg": "#22131f",
        "border": "#5b3a52",
        "text": "#fdf0fb",
        "muted": "#c4a2bb",
        "accent": "#fb923c",
        "accent_dark": "#c2410c",
        "accent_hover": "#fdba74",
        "danger": "#dc2626",
        "danger_hover": "#ef4444",
        "on_accent": "#2a1006",
        "disabled_bg": "#2c1b29",
        "disabled_fg": "#9a7a91",
        "select_bg": "#c2410c",
        "select_fg": "#ffffff",
        "hover_bg": "#4b2e43",
        "heading_hover": "#4a2c3f",
    },
    "graphite": {
        "name": "Графит",
        "family": "custom",
        "bg": "#101113",
        "header_bg": "#17181c",
        "surface": "#1b1d21",
        "surface_alt": "#282b31",
        "input_bg": "#14161a",
        "border": "#3a3f48",
        "text": "#f2f4f7",
        "muted": "#9ca3af",
        "accent": "#fbbf24",
        "accent_dark": "#b45309",
        "accent_hover": "#fcd34d",
        "danger": "#b91c1c",
        "danger_hover": "#dc2626",
        "on_accent": "#1c1204",
        "disabled_bg": "#22252b",
        "disabled_fg": "#7b828d",
        "select_bg": "#b45309",
        "select_fg": "#ffffff",
        "hover_bg": "#333740",
        "heading_hover": "#30343c",
    },
}

_CURRENT_ID = "light"
_APPLIED_ID = None
_ACTIVE = THEMES["light"]

# Цвета для виджетов, создаваемых до/во время построения интерфейса.
BG = "#f4f7fb"
HEADER_BG = "#ffffff"
SURFACE = "#ffffff"
SURFACE_ALT = "#e5edf7"
INPUT_BG = "#ffffff"
BORDER = "#cbd5e1"
TEXT = "#0f172a"
MUTED = "#64748b"
ACCENT = "#0e7490"
ACCENT_DARK = "#0b5f78"
ACCENT_HOVER = "#0891b2"
DANGER = "#dc2626"
DANGER_HOVER = "#b91c1c"
ON_ACCENT = "#ffffff"


def theme_ids() -> list:
    return list(THEME_ORDER)


def theme_names() -> list:
    return [THEMES[tid]["name"] for tid in THEME_ORDER]


def normalize_theme_id(value) -> str:
    value = str(value or "").strip()
    if value in THEMES:
        return value
    matched = theme_id_for_label(value)
    return matched or "light"


def theme_label(theme_id) -> str:
    return THEMES[normalize_theme_id(theme_id)]["name"]


def theme_id_for_label(label):
    value = str(label or "").strip()
    for tid in THEME_ORDER:
        if THEMES[tid]["name"] == value:
            return tid
    if value in THEMES:
        return value
    return None


def current_theme_id() -> str:
    return _CURRENT_ID


def _set_globals(palette: dict) -> None:
    global BG, HEADER_BG, SURFACE, SURFACE_ALT, INPUT_BG, BORDER, TEXT, MUTED
    global ACCENT, ACCENT_DARK, ACCENT_HOVER, DANGER, DANGER_HOVER, ON_ACCENT
    BG = palette["bg"]
    HEADER_BG = palette["header_bg"]
    SURFACE = palette["surface"]
    SURFACE_ALT = palette["surface_alt"]
    INPUT_BG = palette["input_bg"]
    BORDER = palette["border"]
    TEXT = palette["text"]
    MUTED = palette["muted"]
    ACCENT = palette["accent"]
    ACCENT_DARK = palette["accent_dark"]
    ACCENT_HOVER = palette["accent_hover"]
    DANGER = palette["danger"]
    DANGER_HOVER = palette["danger_hover"]
    ON_ACCENT = palette["on_accent"]


def _configure_styles(style: ttk.Style, root, p: dict) -> None:
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    root.configure(bg=p["bg"])
    style.configure("TFrame", background=p["bg"])
    style.configure("Header.TFrame", background=p["header_bg"])
    style.configure("TLabel", background=p["bg"], foreground=p["text"], font=(FONT, 10))
    style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"], font=(FONT, 9))
    style.configure("MutedHeader.TLabel", background=p["header_bg"], foreground=p["muted"],
                    font=(FONT, 9))
    style.configure("Brand.TLabel", background=p["header_bg"], foreground=p["text"],
                    font=(FONT, 16, "bold"))
    style.configure("BrandAccent.TLabel", background=p["header_bg"], foreground=p["accent"],
                    font=(FONT, 16, "bold"))
    style.configure("Status.TLabel", background=p["header_bg"], foreground=p["accent"],
                    font=(FONT, 10, "bold"))
    style.configure("TLabelframe", background=p["bg"], bordercolor=p["border"],
                    lightcolor=p["border"], darkcolor=p["border"], relief="solid",
                    borderwidth=1, padding=8)
    style.configure("TLabelframe.Label", background=p["bg"], foreground=p["accent"],
                    font=(FONT, 10, "bold"))
    style.configure("TNotebook", background=p["bg"], borderwidth=0, tabmargins=[0, 0, 0, 0])
    style.configure("TNotebook.Tab", background=p["surface"], foreground=p["muted"],
                    padding=[16, 8], font=(FONT, 10, "bold"), borderwidth=0)
    style.map("TNotebook.Tab",
              background=[("selected", p["accent_dark"]), ("active", p["surface_alt"])],
              foreground=[("selected", p["select_fg"]), ("active", p["text"])])
    style.configure("TButton", background=p["surface_alt"], foreground=p["text"], borderwidth=0,
                    focusthickness=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("TButton",
              background=[("active", p["hover_bg"]), ("disabled", p["disabled_bg"])],
              foreground=[("disabled", p["disabled_fg"])])
    style.configure("Accent.TButton", background=p["accent"], foreground=p["on_accent"],
                    borderwidth=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("Accent.TButton",
              background=[("active", p["accent_hover"]), ("disabled", p["disabled_bg"])],
              foreground=[("disabled", p["disabled_fg"])])
    style.configure("Danger.TButton", background=p["danger"], foreground="#ffffff",
                    borderwidth=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("Danger.TButton",
              background=[("active", p["danger_hover"]), ("disabled", p["disabled_bg"])],
              foreground=[("disabled", p["disabled_fg"])])
    style.configure("Ghost.TButton", background=p["header_bg"], foreground=p["accent"],
                    borderwidth=0, padding=[12, 6], font=(FONT, 10, "bold"))
    style.map("Ghost.TButton",
              background=[("active", p["hover_bg"]), ("disabled", p["disabled_bg"])],
              foreground=[("disabled", p["disabled_fg"])])
    style.configure("TEntry", fieldbackground=p["input_bg"], foreground=p["text"],
                    insertcolor=p["accent"], bordercolor=p["border"], lightcolor=p["border"],
                    darkcolor=p["border"], padding=5)
    style.map("TEntry", fieldbackground=[("disabled", p["disabled_bg"])],
              foreground=[("disabled", p["disabled_fg"])])
    style.configure("TCombobox", fieldbackground=p["input_bg"], background=p["surface_alt"],
                    foreground=p["text"], arrowcolor=p["accent"], bordercolor=p["border"],
                    lightcolor=p["border"], darkcolor=p["border"], padding=5)
    style.map("TCombobox",
              fieldbackground=[("readonly", p["input_bg"]), ("disabled", p["disabled_bg"])],
              foreground=[("readonly", p["text"]), ("disabled", p["disabled_fg"])],
              selectbackground=[("readonly", p["input_bg"])],
              selectforeground=[("readonly", p["text"])])
    style.configure("TCheckbutton", background=p["bg"], foreground=p["text"], font=(FONT, 10))
    style.map("TCheckbutton", background=[("active", p["bg"])], foreground=[("active", p["text"])])
    style.configure("TRadiobutton", background=p["bg"], foreground=p["text"], font=(FONT, 10))
    style.map("TRadiobutton", background=[("active", p["bg"])], foreground=[("active", p["text"])])
    style.configure("Treeview", background=p["surface"], fieldbackground=p["surface"],
                    foreground=p["text"], bordercolor=p["border"], borderwidth=0,
                    rowheight=28, font=(FONT, 10))
    style.map("Treeview", background=[("selected", p["select_bg"])],
              foreground=[("selected", p["select_fg"])])
    style.configure("Treeview.Heading", background=p["surface_alt"], foreground=p["accent"],
                    font=(FONT, 10, "bold"), relief="flat", padding=[8, 6], borderwidth=0)
    style.map("Treeview.Heading", background=[("active", p["heading_hover"])])
    style.configure("TScrollbar", background=p["surface_alt"], troughcolor=p["bg"],
                    bordercolor=p["bg"], arrowcolor=p["muted"], borderwidth=0)
    style.map("TScrollbar", background=[("active", p["hover_bg"])])
    style.configure("Horizontal.TProgressbar", background=p["accent"], troughcolor=p["input_bg"],
                    bordercolor=p["border"], lightcolor=p["accent"], darkcolor=p["accent"])
    root.option_add("*TCombobox*Listbox.background", p["input_bg"])
    root.option_add("*TCombobox*Listbox.foreground", p["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["select_bg"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["select_fg"])


def _recolor_widgets(widget, old: dict, new: dict) -> None:
    keys = ("bg", "header_bg", "surface", "surface_alt", "input_bg", "border", "text",
            "muted", "accent", "accent_dark", "accent_hover", "danger", "danger_hover",
            "on_accent", "disabled_bg", "disabled_fg", "select_bg", "select_fg", "hover_bg")
    color_map = {str(old[k]).lower(): new[k] for k in keys}
    try:
        children = widget.winfo_children()
    except Exception:  # noqa: BLE001
        return
    for child in children:
        try:
            if isinstance(child, tk.Canvas):
                if getattr(child, "_theme_role", "") == "brand_badge":
                    child.configure(bg=new["header_bg"])
                    for item in child.find_all():
                        kind = child.type(item)
                        if kind == "rectangle":
                            child.itemconfigure(item, fill=new["accent"])
                        elif kind == "text":
                            child.itemconfigure(item, fill=new["on_accent"])
                else:
                    color = str(child.cget("bg") or "").lower()
                    if color in color_map:
                        child.configure(bg=color_map[color])
            elif isinstance(child, tk.Text):
                child.configure(bg=new["input_bg"], fg=new["text"],
                                insertbackground=new["accent"],
                                selectbackground=new["select_bg"],
                                selectforeground=new["select_fg"],
                                relief="flat", highlightthickness=1,
                                highlightbackground=new["border"],
                                highlightcolor=new["accent"])
            elif isinstance(child, tk.Toplevel):
                child.configure(bg=new["bg"])
            elif isinstance(child, ttk.Label):
                try:
                    fg = str(child.cget("foreground") or "").strip().lower()
                    if fg in color_map:
                        child.configure(foreground=color_map[fg])
                except Exception:  # noqa: BLE001
                    pass
            elif isinstance(child, (tk.Label, tk.Frame, tk.Button, tk.Entry, tk.Listbox)):
                for opt in ("bg", "fg", "highlightbackground", "highlightcolor"):
                    try:
                        color = str(child.cget(opt) or "").strip().lower()
                        if color in color_map:
                            child.configure(**{opt: color_map[color]})
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass
        _recolor_widgets(child, old, new)


def apply(root, theme_id=None) -> str:
    """Применяет тему к уже созданным виджетам или подготавливает цвета для новых."""
    global _CURRENT_ID, _APPLIED_ID, _ACTIVE
    requested = normalize_theme_id(theme_id if theme_id is not None else _CURRENT_ID)
    palette = THEMES[requested]
    old = _ACTIVE if _APPLIED_ID is not None else None
    _set_globals(palette)
    _CURRENT_ID = requested
    _APPLIED_ID = requested
    _ACTIVE = palette

    style = ttk.Style(root)
    _configure_styles(style, root, palette)
    if old is not None and old is not palette:
        _recolor_widgets(root, old, palette)
    return requested


def style_text_widgets(widget) -> None:
    p = THEMES[_CURRENT_ID]
    for child in widget.winfo_children():
        if isinstance(child, tk.Text):
            try:
                child.configure(bg=p["input_bg"], fg=p["text"],
                                insertbackground=p["accent"],
                                selectbackground=p["select_bg"],
                                selectforeground=p["select_fg"],
                                relief="flat", highlightthickness=1,
                                highlightbackground=p["border"],
                                highlightcolor=p["accent"])
            except Exception:  # noqa: BLE001
                pass
        style_text_widgets(child)
