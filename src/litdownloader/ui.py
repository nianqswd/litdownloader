"""Look and feel shared by every window: colours, ttk styles, dialogs, tooltips, simple Markdown.

Sizes are given in 96-dpi pixels and multiplied by `scale` (the display's DPI / 96), so the
windows look the same at 100 %, 150 % or 200 % scaling. Fonts are in points and scale by themselves.
"""
from __future__ import annotations

import ctypes
import math
import re
import tkinter as tk
from ctypes import wintypes
from tkinter import ttk

FONT = "Microsoft YaHei UI"
MONO = "Consolas"
P = {
    "bg": "#f5f6f8", "surface": "#ffffff", "border": "#d8dde4", "border_strong": "#b9c1cc",
    "text": "#1f2937", "muted": "#6b7280", "faint": "#9ca3af",
    "accent": "#2563eb", "accent_hover": "#1d4ed8", "accent_pressed": "#1e40af", "accent_soft": "#e8f0fe",
    "accent_disabled": "#a9c1f3",
    "hover": "#eef1f5", "pressed": "#e3e8ef", "heading": "#f0f2f5", "stripe": "#fafbfc",
    "select": "#dbe7fd", "select_fg": "#1e3a8a",
    "ok": "#15803d", "warn": "#b45309", "err": "#b91c1c", "dim": "#6b7280", "busy": "#1d4ed8",
    "warn_bg": "#fff7e0", "warn_fg": "#8a4b0b", "warn_line": "#f5c451",
    "err_bg": "#fdecec", "err_fg": "#9b1c1c", "err_line": "#f2a3a3",
    "info_bg": "#eaf1ff", "info_fg": "#1e3a8a", "info_line": "#b6cdfa",
    "code_bg": "#f1f3f6",
}


def _mix(a: str, b: str, amount: float) -> str:
    """Colour `a` moved towards `b` by `amount` (0…1)."""
    ca, cb = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (a, b))
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * amount) for x, y in zip(ca, cb))


def _to_segment(x: float, y: float, a: tuple, b: tuple) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - a[0] - t * dx, y - a[1] - t * dy)


def checkbox_image(root: tk.Misc, size: int, fill: str, border: str, tick: str = "") -> tk.PhotoImage:
    """A rounded square with an optional tick, smoothed by hand and laid onto the window background."""
    radius, line, stroke = max(2.0, size * 0.2), max(1.0, size / 14), max(1.6, size * 0.13)
    corner = [(size * x, size * y) for x, y in ((0.25, 0.52), (0.43, 0.70), (0.76, 0.33))]
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            cx, cy = x + 0.5, y + 0.5
            qx, qy = abs(cx - size / 2) - (size / 2 - radius), abs(cy - size / 2) - (size / 2 - radius)
            edge = math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius  # < 0 inside
            inside = min(1.0, max(0.0, 0.5 - edge - line))
            colour = _mix(border, fill, inside)
            if tick:
                near = min(_to_segment(cx, cy, corner[0], corner[1]), _to_segment(cx, cy, corner[1], corner[2]))
                colour = _mix(colour, tick, min(1.0, max(0.0, stroke / 2 + 0.5 - near)) * inside)
            row.append(_mix(P["bg"], colour, min(1.0, max(0.0, 0.5 - edge))))
        rows.append("{" + " ".join(row) + "}")
    image = tk.PhotoImage(master=root, width=size, height=size)
    image.put(" ".join(rows))
    return image


def tick_checkboxes(root: tk.Misc, style: ttk.Style, px) -> None:
    """Checkbuttons show a tick (✓) when chosen: clam draws a cross, which reads as “not chosen”."""
    if "Tick.Checkbutton.indicator" in style.element_names():  # set up before in this process
        return
    size = px(15)
    images = {
        "off": checkbox_image(root, size, P["surface"], P["border_strong"]),
        "off_active": checkbox_image(root, size, P["surface"], P["accent"]),
        "off_pressed": checkbox_image(root, size, P["accent_soft"], P["accent"]),
        "off_disabled": checkbox_image(root, size, P["bg"], P["border"]),
        "on": checkbox_image(root, size, P["accent"], P["accent"], "#ffffff"),
        "on_pressed": checkbox_image(root, size, P["accent_pressed"], P["accent_pressed"], "#ffffff"),
        "on_disabled": checkbox_image(root, size, P["accent_disabled"], P["accent_disabled"], "#ffffff"),
    }
    root._checkbox_images = images  # Tk forgets images that Python no longer references
    style.element_create("Tick.Checkbutton.indicator", "image", images["off"],
                         ("disabled", "selected", images["on_disabled"]), ("disabled", images["off_disabled"]),
                         ("pressed", "selected", images["on_pressed"]), ("selected", images["on"]),
                         ("pressed", images["off_pressed"]), ("active", images["off_active"]),
                         width=size + px(7), sticky="w")
    style.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        ("Tick.Checkbutton.indicator", {"side": "left", "sticky": ""}),
        ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [("Checkbutton.label", {"sticky": "nswe"})]})]})])


class Scale:
    def __init__(self, widget: tk.Misc) -> None:
        self.factor = widget.winfo_fpixels("1i") / 96.0

    def __call__(self, value: float) -> int:
        return int(round(value * self.factor))


def apply_theme(root: tk.Tk, px: Scale) -> None:
    style = ttk.Style(root)
    style.theme_use("clam")
    root.configure(background=P["bg"])
    # No "*Font": ttk widgets read the option database too, and a widget -font beats the style's font
    # (headings would lose their size). Entry fields have no style font, so they get it here.
    for pattern, value in (("*Text.font", (FONT, 10)), ("*TEntry.font", (FONT, 10)),
                           ("*TCombobox.font", (FONT, 10)), ("*TCombobox*Listbox.font", (FONT, 10)),
                           ("*TCombobox*Listbox.selectBackground", P["select"]),
                           ("*TCombobox*Listbox.selectForeground", P["select_fg"]),
                           ("*Menu.font", (FONT, 10)), ("*Menu.activeBackground", P["accent_soft"]),
                           ("*Menu.activeForeground", P["text"]), ("*Menu.background", P["surface"]),
                           ("*Menu.relief", "flat")):
        root.option_add(pattern, value)
    flat = {"lightcolor": P["surface"], "darkcolor": P["surface"]}
    style.configure(".", background=P["bg"], foreground=P["text"], font=(FONT, 10), bordercolor=P["border"],
                    troughcolor=P["hover"], focuscolor=P["accent"], selectbackground=P["select"],
                    selectforeground=P["select_fg"], fieldbackground=P["surface"], insertcolor=P["text"],
                    lightcolor=P["bg"], darkcolor=P["bg"])
    style.configure("TFrame", background=P["bg"])
    style.configure("TLabel", background=P["bg"], foreground=P["text"])
    style.configure("Muted.TLabel", foreground=P["muted"])
    style.configure("Small.TLabel", foreground=P["muted"], font=(FONT, 9))
    style.configure("Title.TLabel", font=(FONT, 15, "bold"))
    style.configure("Section.TLabel", font=(FONT, 11, "bold"))
    style.configure("Strong.TLabel", font=(FONT, 10, "bold"))
    style.configure("Ok.TLabel", foreground=P["ok"])
    style.configure("Err.TLabel", foreground=P["err"])

    def button(name: str, bg: str, fg: str, hover: str, pressed: str, border: str, disabled_bg: str,
               disabled_fg: str, font=(FONT, 10), padding=(14, 6)) -> None:
        style.configure(name, background=bg, foreground=fg, bordercolor=border, lightcolor=bg, darkcolor=bg,
                        focusthickness=0, focuscolor=bg, padding=(px(padding[0]), px(padding[1])), font=font,
                        anchor="center")
        states = [("disabled", disabled_bg), ("pressed", pressed), ("active", hover)]
        style.map(name, background=states, lightcolor=states, darkcolor=states,
                  foreground=[("disabled", disabled_fg)],
                  bordercolor=[("disabled", P["border"]), ("focus", P["accent"]), ("active", border)])

    button("TButton", P["surface"], P["text"], P["hover"], P["pressed"], P["border_strong"], P["bg"], P["faint"])
    button("Accent.TButton", P["accent"], "#ffffff", P["accent_hover"], P["accent_pressed"], P["accent"],
           P["accent_disabled"], "#f3f6ff", font=(FONT, 10, "bold"))
    button("Go.TButton", P["accent"], "#ffffff", P["accent_hover"], P["accent_pressed"], P["accent"],
           P["accent_disabled"], "#f3f6ff", font=(FONT, 11, "bold"), padding=(18, 7))
    button("Stop.TButton", P["surface"], P["err"], "#fff1f1", "#fde3e3", P["border_strong"], P["bg"], P["faint"])
    button("Link.TButton", P["bg"], P["accent"], P["accent_soft"], P["select"], P["bg"], P["bg"], P["faint"],
           padding=(6, 2))
    style.configure("TMenubutton", background=P["surface"], foreground=P["text"], bordercolor=P["border_strong"],
                    arrowcolor=P["muted"], padding=(px(12), px(6)), **flat)
    style.map("TMenubutton", background=[("pressed", P["pressed"]), ("active", P["hover"])],
              lightcolor=[("active", P["hover"])], darkcolor=[("active", P["hover"])])

    field = {"fieldbackground": P["surface"], "bordercolor": P["border_strong"], **flat}
    focus = [("focus", P["accent"])]
    style.configure("TEntry", padding=(px(6), px(5)), **field)
    style.map("TEntry", bordercolor=focus, lightcolor=focus, darkcolor=[("focus", P["accent"])],
              fieldbackground=[("readonly", P["bg"]), ("disabled", P["bg"])], foreground=[("disabled", P["faint"])])
    style.configure("TCombobox", padding=(px(6), px(4)), background=P["surface"], arrowcolor=P["muted"],
                    arrowsize=px(12), **field)
    style.map("TCombobox", bordercolor=focus, lightcolor=focus, darkcolor=focus,
              fieldbackground=[("readonly", P["surface"]), ("disabled", P["bg"])],
              background=[("active", P["hover"])], foreground=[("disabled", P["faint"])],
              selectbackground=[("readonly", P["surface"])], selectforeground=[("readonly", P["text"])])

    for kind in ("TCheckbutton", "TRadiobutton"):
        style.configure(kind, background=P["bg"], foreground=P["text"], indicatorbackground=P["surface"],
                        indicatorforeground=P["accent"], upperbordercolor=P["border_strong"],
                        lowerbordercolor=P["border_strong"], indicatormargin=(0, 0, px(6), 0),
                        indicatorsize=px(13), padding=(0, px(2)), focuscolor=P["bg"])
        style.map(kind, background=[("active", P["bg"])], foreground=[("disabled", P["faint"])],
                  indicatorbackground=[("disabled", P["bg"]), ("pressed", P["accent_soft"])],
                  upperbordercolor=[("selected", P["accent"]), ("active", P["accent"])],
                  lowerbordercolor=[("selected", P["accent"]), ("active", P["accent"])])
    tick_checkboxes(root, style, px)

    style.configure("Treeview", background=P["surface"], fieldbackground=P["surface"], foreground=P["text"],
                    rowheight=px(30), borderwidth=0, bordercolor=P["border"], **flat)
    style.map("Treeview", background=[("selected", P["select"])], foreground=[("selected", P["select_fg"])])
    style.configure("Treeview.Heading", background=P["heading"], foreground=P["muted"], font=(FONT, 9, "bold"),
                    relief="flat", padding=(px(8), px(6)), bordercolor=P["border"], lightcolor=P["heading"],
                    darkcolor=P["heading"])
    style.map("Treeview.Heading", background=[("active", P["hover"])], lightcolor=[("active", P["hover"])],
              darkcolor=[("active", P["hover"])])

    style.configure("TNotebook", background=P["bg"], borderwidth=0, bordercolor=P["border"],
                    tabmargins=(0, 0, 0, 0), lightcolor=P["bg"], darkcolor=P["bg"])
    tab_padding = (px(16), px(7))
    style.configure("TNotebook.Tab", padding=tab_padding, background="#e8ebef", foreground=P["muted"],
                    bordercolor=P["border"], lightcolor="#e8ebef", darkcolor="#e8ebef", font=(FONT, 10))
    # clam shrinks the selected tab's padding by default; keep every tab the same size
    style.map("TNotebook.Tab", padding=[("selected", tab_padding)], expand=[("selected", (0, 0, 0, 0))],
              background=[("selected", P["bg"]), ("active", P["hover"])],
              lightcolor=[("selected", P["bg"]), ("active", P["hover"])],
              darkcolor=[("selected", P["bg"]), ("active", P["hover"])],
              foreground=[("selected", P["accent"]), ("active", P["text"])])

    bar = {"troughcolor": P["bg"], "bordercolor": P["bg"], "background": "#c9cfd8", "arrowcolor": P["muted"],
           "lightcolor": "#c9cfd8", "darkcolor": "#c9cfd8", "gripcount": 0, "arrowsize": px(12)}
    for orient in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(orient, **bar)
        style.map(orient, background=[("active", "#aeb6c2"), ("pressed", "#98a1af")],
                  lightcolor=[("active", "#aeb6c2")], darkcolor=[("active", "#aeb6c2")])
    style.configure("Horizontal.TProgressbar", troughcolor="#e3e7ed", background=P["accent"], bordercolor="#e3e7ed",
                    lightcolor=P["accent"], darkcolor=P["accent"], thickness=px(8))
    style.configure("TSeparator", background=P["border"])
    style.configure("TLabelframe", background=P["bg"], bordercolor=P["border"], lightcolor=P["bg"], darkcolor=P["bg"])
    style.configure("TLabelframe.Label", background=P["bg"], foreground=P["text"], font=(FONT, 10, "bold"))


def wrap_text(text: str) -> str:
    """Tk wraps label text only at spaces when it can, so 'Chinese words, then a short English word'
    breaks far too early. With no-break spaces it fills each line and breaks between characters."""
    return text.replace(" ", " ")


def text_widget(parent: tk.Misc, px: Scale, **options) -> tk.Text:
    """A white text area with a thin border that turns blue while it has the focus."""
    settings = dict(relief="flat", borderwidth=0, highlightthickness=1, highlightbackground=P["border_strong"],
                    highlightcolor=P["accent"], background=P["surface"], foreground=P["text"],
                    insertbackground=P["text"], selectbackground=P["select"], selectforeground=P["select_fg"],
                    padx=px(8), pady=px(6), font=(FONT, 10), wrap="word")
    settings.update(options)
    return tk.Text(parent, **settings)


# --------------------------------------------------------------------------- screens

class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]


def work_area(widget: tk.Misc | None = None, point: tuple[int, int] | None = None) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of the usable part (without the taskbar) of the monitor that shows
    `widget`, or that contains `point`, or the one under the mouse."""
    try:
        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        if widget is not None and point is None and widget.winfo_ismapped():
            monitor = user32.MonitorFromWindow(int(widget.winfo_toplevel().wm_frame(), 16), 2)
        else:
            if point is None:
                cursor = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(cursor))
                point = (cursor.x, cursor.y)
            monitor = user32.MonitorFromPoint(wintypes.POINT(*point), 2)  # MONITOR_DEFAULTTONEAREST
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            r = info.rcWork
            return r.left, r.top, r.right, r.bottom
    except Exception:
        pass
    probe = widget or tk._default_root
    return 0, 0, probe.winfo_screenwidth(), probe.winfo_screenheight()


def fit_size(width: int, height: int, area: tuple[int, int, int, int], share: float = 0.92) -> tuple[int, int]:
    left, top, right, bottom = area
    return min(width, int((right - left) * share)), min(height, int((bottom - top) * share))


def place_window(window: tk.Toplevel | tk.Tk, width: int, height: int, over: tk.Misc | None = None) -> None:
    """Size the window to fit the screen it opens on, centred on `over` (or on that screen)."""
    area = work_area(over) if over is not None else work_area()
    width, height = fit_size(width, height, area)
    left, top, right, bottom = area
    if over is not None and over.winfo_ismapped():
        x = over.winfo_rootx() + (over.winfo_width() - width) // 2
        y = over.winfo_rooty() + (over.winfo_height() - height) // 3
    else:
        x, y = left + (right - left - width) // 2, top + (bottom - top - height) // 3
    x = max(left, min(x, right - width))
    y = max(top, min(y, bottom - height))
    window.geometry(f"{width}x{height}+{x}+{y}")


def geometry_visible(geometry: str, widget: tk.Misc) -> bool:
    """Whether a saved 'WxH+X+Y' still lies mostly on a connected screen (monitors change)."""
    match = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geometry or "")
    if not match:
        return False
    width, height, x, y = map(int, match.groups())
    left, top, right, bottom = work_area(widget, point=(x + width // 2, y + min(40, height // 2)))
    return (width <= (right - left) and height <= (bottom - top) + 40
            and left - 40 <= x <= right - 120 and top - 10 <= y <= bottom - 80)


# --------------------------------------------------------------------------- dialogs

class Dialog(tk.Toplevel):
    """Modal window with the app's look: body on top, buttons bottom right, Enter / Esc."""

    def __init__(self, parent: tk.Misc, title: str, *, resizable: bool = False) -> None:
        super().__init__(parent)
        self.withdraw()
        self.parent = parent
        self.px = Scale(self)
        self.title(title)
        self.transient(parent.winfo_toplevel())
        self.configure(background=P["bg"])
        self.resizable(resizable, resizable)
        self.result = None
        self.buttons = ttk.Frame(self, padding=(self.px(20), self.px(4), self.px(20), self.px(18)))
        self.buttons.pack(side="bottom", fill="x")
        self.body = ttk.Frame(self, padding=(self.px(22), self.px(20), self.px(22), self.px(10)))
        self.body.pack(side="top", fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _e: self.cancel())
        self._default = None

    def button(self, text: str, value=None, *, default: bool = False, command=None, side: str = "right",
               style: str | None = None) -> ttk.Button:
        def press() -> None:
            if command is not None:
                command()
            else:
                self.close(value)

        widget = ttk.Button(self.buttons, text=text, command=press,
                            style=style or ("Accent.TButton" if default else "TButton"))
        widget.pack(side=side, padx=(self.px(8), 0) if side == "right" else (0, self.px(8)))
        if default:
            self._default = press
            self.bind("<Return>", lambda e: None if isinstance(e.widget, tk.Text) else press())
        return widget

    def close(self, value=None) -> None:
        self.result = value
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
        owner = self.parent
        if isinstance(owner, Dialog) and owner.winfo_exists():  # a dialog opened from a dialog: give it back
            try:
                owner.grab_set()
                owner.focus_set()
            except tk.TclError:
                pass

    def cancel(self) -> None:
        self.close(None)

    def show(self, width: int | None = None, height: int | None = None, wait: bool = True):
        self.update_idletasks()
        width = width or self.winfo_reqwidth()
        height = height or self.winfo_reqheight()
        place_window(self, width, height, over=self.parent.winfo_toplevel())
        self.deiconify()
        self.lift()
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.focus_set()
        if wait:
            self.wait_window()
        return self.result


ICONS = {"question": ("?", P["accent"]), "info": ("i", P["accent"]), "warning": ("!", "#d97706"),
         "error": ("×", P["err"]), "ok": ("✓", P["ok"])}


def _icon(parent: tk.Misc, kind: str, px: Scale) -> tk.Canvas:
    glyph, colour = ICONS.get(kind, ICONS["info"])
    size = px(34)
    canvas = tk.Canvas(parent, width=size, height=size, background=P["bg"], highlightthickness=0, borderwidth=0)
    canvas.create_oval(1, 1, size - 1, size - 1, fill=colour, outline=colour)
    canvas.create_text(size / 2, size / 2, text=glyph, fill="#ffffff", font=(FONT, 13, "bold"))
    return canvas


def message(parent: tk.Misc, title: str, text: str, *, kind: str = "info", detail: str = "",
            buttons: list[tuple[str, object]] | None = None, default: object = True, width: int = 430):
    """Message box in the app's style. `buttons` = [(label, value), ...] from right to left order of
    importance (first = default, drawn in blue). Returns the value of the pressed button (None: closed)."""
    dialog = Dialog(parent, title)
    px = dialog.px
    _icon(dialog.body, kind, px).grid(row=0, column=0, rowspan=2, sticky="n", padx=(0, px(14)))
    ttk.Label(dialog.body, text=wrap_text(text), wraplength=px(width), justify="left",
              style="Strong.TLabel" if detail else "TLabel").grid(row=0, column=1, sticky="w")
    if detail:
        ttk.Label(dialog.body, text=wrap_text(detail), wraplength=px(width), justify="left",
                  style="Muted.TLabel").grid(row=1, column=1, sticky="w", pady=(px(6), 0))
    for label, value in reversed(buttons or [("确定", True)]):
        dialog.button(label, value, default=(value == default))
    return dialog.show()


def ask(parent: tk.Misc, title: str, text: str, *, detail: str = "", yes: str = "确定", no: str = "取消",
        kind: str = "question") -> bool:
    return message(parent, title, text, detail=detail, kind=kind, buttons=[(yes, True), (no, False)]) is True


def ask_text(parent: tk.Misc, title: str, prompt: str, initial: str = "", hint: str = "") -> str | None:
    dialog = Dialog(parent, title)
    px = dialog.px
    ttk.Label(dialog.body, text=wrap_text(prompt), wraplength=px(420), justify="left").pack(anchor="w")
    value = tk.StringVar(value=initial)
    entry = ttk.Entry(dialog.body, textvariable=value, width=48)
    entry.pack(fill="x", pady=(px(8), px(4)))
    if hint:
        ttk.Label(dialog.body, text=wrap_text(hint), style="Small.TLabel", wraplength=px(420)).pack(anchor="w")
    dialog.button("取消", None)
    dialog.button("确定", None, default=True, command=lambda: dialog.close(value.get().strip()))
    entry.focus_set()
    entry.after(50, entry.focus_set)
    return dialog.show()


class Tooltip:
    """Short explanation shown when the mouse rests on a widget."""

    def __init__(self, widget: tk.Misc, text: str, delay: int = 500) -> None:
        self.widget, self.text, self.delay = widget, text, delay
        self.tip: tk.Toplevel | None = None
        self.job = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._hide()
        self.job = self.widget.after(self.delay, self._show)

    def _show(self) -> None:
        if self.tip is not None or not self.text:
            return
        px = Scale(self.widget)
        self.tip = tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(background=P["border_strong"])
        tk.Label(tip, text=wrap_text(self.text), background="#ffffff", foreground=P["text"], font=(FONT, 9), justify="left",
                 wraplength=px(320), padx=px(8), pady=px(5)).pack(padx=1, pady=1)
        tip.update_idletasks()
        x = self.widget.winfo_rootx() + px(4)
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + px(4)
        left, top, right, bottom = work_area(self.widget)
        x = max(left, min(x, right - tip.winfo_reqwidth() - 4))
        if y + tip.winfo_reqheight() > bottom:
            y = self.widget.winfo_rooty() - tip.winfo_reqheight() - px(4)
        tip.geometry(f"+{x}+{y}")
        tip.attributes("-topmost", True)

    def _hide(self, _event=None) -> None:
        if self.job is not None:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class Scrollable(ttk.Frame):
    """Frame whose content scrolls vertically when the window is too small for it (small screens)."""

    def __init__(self, parent: tk.Misc, padding=0) -> None:
        super().__init__(parent)
        self.canvas = tk.Canvas(self, background=P["bg"], highlightthickness=0, borderwidth=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, padding=padding)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", lambda _e: self._update())
        self.canvas.bind("<Configure>", self._resize)
        # Every widget's bindtags include its toplevel, so this sees wheel turns over any child.
        self.winfo_toplevel().bind("<MouseWheel>", self._wheel, add="+")

    def _resize(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)
        self._update()

    def _update(self) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        needed = self.inner.winfo_reqheight() > self.canvas.winfo_height() + 2
        if needed and not self.bar.winfo_ismapped():
            self.bar.pack(side="right", fill="y")
        elif not needed and self.bar.winfo_ismapped():
            self.bar.pack_forget()
            self.canvas.yview_moveto(0)

    def _wheel(self, event) -> None:
        try:
            if not self.winfo_exists() or not self.bar.winfo_ismapped():
                return
            if isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Treeview, ttk.Combobox)):
                return  # these scroll themselves
            under = self.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            return
        while under is not None and under is not self.canvas:
            under = under.master
        if under is self.canvas:
            self.canvas.yview_scroll(int(-event.delta / 120), "units")


# --------------------------------------------------------------------------- markdown

_INLINE = re.compile(r"(`[^`]+`|\*\*[^*]+\*\*)")


def setup_markdown_tags(widget: tk.Text, px: Scale) -> None:
    widget.tag_configure("h1", font=(FONT, 14, "bold"), spacing1=px(4), spacing3=px(8))
    widget.tag_configure("h2", font=(FONT, 12, "bold"), spacing1=px(14), spacing3=px(6), foreground=P["text"])
    widget.tag_configure("h3", font=(FONT, 10, "bold"), spacing1=px(10), spacing3=px(4))
    widget.tag_configure("p", spacing1=px(4), spacing3=px(6), lmargin1=0, lmargin2=0)
    widget.tag_configure("li", lmargin1=px(6), lmargin2=px(22), spacing1=px(2), spacing3=px(3))
    widget.tag_configure("li2", lmargin1=px(26), lmargin2=px(42), spacing1=px(1), spacing3=px(2))
    widget.tag_configure("num", lmargin1=px(6), lmargin2=px(26), spacing1=px(3), spacing3=px(4))
    widget.tag_configure("code", font=(MONO, 10), background=P["code_bg"])
    widget.tag_configure("bold", font=(FONT, 10, "bold"))
    widget.tag_configure("muted", foreground=P["muted"])
    widget.tag_configure("note", background=P["info_bg"], foreground=P["info_fg"], lmargin1=px(8), lmargin2=px(8),
                         rmargin=px(8), spacing1=px(6), spacing3=px(6))


def render_markdown(widget: tk.Text, text: str) -> None:
    """Headings (#), bullets (- , nested by two spaces), numbered lists (1. ), notes (> ),
    `code` and **bold**: enough for the help pages and the update notes."""
    widget.configure(state="normal", wrap="char")  # CJK text: see wrap_text
    widget.delete("1.0", "end")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue  # paragraphs are spaced by their tags
        heading = re.match(r"^(#{1,3}) (.*)$", stripped)
        bullet = re.match(r"^(\s*)[-*] (.*)$", line)
        number = re.match(r"^(\d+)\. (.*)$", stripped)
        if heading:
            tags, prefix, body = (f"h{len(heading.group(1))}",), "", heading.group(2)
        elif bullet:
            nested = len(bullet.group(1)) >= 2
            tags, prefix, body = ("li2" if nested else "li",), ("◦ " if nested else "• "), bullet.group(2)
        elif number:
            tags, prefix, body = ("num",), f"{number.group(1)}. ", number.group(2)
        elif stripped.startswith(">"):
            tags, prefix, body = ("note",), "", stripped.lstrip("> ")
        else:
            tags, prefix, body = ("p",), "", stripped
        if prefix:
            widget.insert("end", prefix, tags)
        for part in _INLINE.split(body):
            if not part:
                continue
            if part.startswith("`") and part.endswith("`"):
                widget.insert("end", part[1:-1], tags + ("code",))
            elif part.startswith("**") and part.endswith("**"):
                widget.insert("end", part[2:-2], tags + ("bold",))
            else:
                widget.insert("end", part, tags)
        widget.insert("end", "\n", tags)
    widget.configure(state="disabled")
