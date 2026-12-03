"""The notice shown when a download needs the user: verification, school login, or a paper that
takes long. Started by the broker as its own small process (Tk must not share the broker's
threads), it sits topmost in the corner of the screen that shows the browser, so it never covers
the verification box in the middle of the page, and closes itself once the broker reports the
episode is over. Buttons: show the browser, skip this paper, later.

    python -m litdownloader.alert --kind challenge|login|stuck --publisher P --doi D --number N --broker PID
"""
from __future__ import annotations

import argparse
import ctypes
import sys
import time
from ctypes import wintypes
from datetime import datetime

from . import common

TITLE = "文献下载 · 需要你操作"
TEXTS = {
    "challenge": ("需要你完成人机验证", "{publisher} 要求验证你是真人", [
        "浏览器已经切到最前面：在页面上点一下验证框，或按页面提示完成验证。",
        "完成后会自动继续下载。不用点这里的按钮，也不要关闭浏览器。"]),
    "login": ("需要你登录学校账号", "{publisher} 需要学校的统一身份认证", [
        "在浏览器里的学校登录页面，用你自己的账号登录。",
        "登录后会自动继续，登录状态会保存下来，之后一般不用再登。"]),
    "stuck": ("这一篇处理得比较久", "{publisher} 已经处理了几分钟，还没有下载到 PDF", [
        "如果页面要求登录或验证，请在浏览器里完成，之后会自动继续。",
        "学校没有订阅这篇的话，点左下角的“跳过这一篇”。"]),
}


def parse_since(value: str) -> float:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return time.time()


class Card:
    def __init__(self, args) -> None:
        import tkinter as tk
        from tkinter import ttk

        from . import ui

        self.args, self.tk = args, tk
        self.root = root = tk.Tk()
        root.withdraw()
        root.title(TITLE)
        try:
            root.iconbitmap(default=str(common.ICON))
        except tk.TclError:
            pass
        px = self.px = ui.Scale(root)
        ui.apply_theme(root, px)
        P, FONT = ui.P, ui.FONT
        colour = {"challenge": P["accent"], "login": "#7c3aed", "stuck": "#d97706"}.get(args.kind, P["accent"])
        heading, sub, steps = TEXTS.get(args.kind, TEXTS["challenge"])
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(background=colour)  # 1-pixel coloured outline around the white card

        card = tk.Frame(root, background=P["surface"])
        card.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Frame(card, background=colour, height=px(4)).pack(fill="x")
        body = tk.Frame(card, background=P["surface"], padx=px(18), pady=px(14))
        body.pack(fill="both", expand=True)

        top = tk.Frame(body, background=P["surface"])
        top.pack(fill="x")
        self.icon(top, args.kind, colour).pack(side="left", anchor="n")
        words = tk.Frame(top, background=P["surface"])
        words.pack(side="left", fill="x", expand=True, padx=(px(12), 0))
        tk.Label(words, text=heading, font=(FONT, 13, "bold"), background=P["surface"], foreground=P["text"],
                 anchor="w").pack(fill="x")
        tk.Label(words, text=ui.wrap_text(sub.format(publisher=args.publisher or "出版社")), font=(FONT, 10),
                 background=P["surface"], foreground=P["muted"], anchor="w", justify="left",
                 wraplength=px(300)).pack(fill="x", pady=(px(2), 0))
        close = tk.Label(top, text="×", font=(FONT, 14), background=P["surface"], foreground=P["faint"],
                         cursor="hand2", padx=px(4))
        close.pack(side="right", anchor="n")
        close.bind("<Button-1>", lambda _e: self.later())
        close.bind("<Enter>", lambda _e: close.configure(foreground=P["text"]))
        close.bind("<Leave>", lambda _e: close.configure(foreground=P["faint"]))

        listing = tk.Frame(body, background=P["surface"])
        listing.pack(fill="x", pady=(px(14), 0))
        for number, step in enumerate(steps, 1):
            row = tk.Frame(listing, background=P["surface"])
            row.pack(fill="x", pady=(0, px(6)))
            badge = tk.Canvas(row, width=px(20), height=px(20), background=P["surface"], highlightthickness=0)
            badge.create_oval(1, 1, px(20) - 1, px(20) - 1, fill=P["accent_soft"], outline="")
            badge.create_text(px(10), px(10), text=str(number), fill=colour, font=(FONT, 9, "bold"))
            badge.pack(side="left", anchor="n", pady=(px(1), 0))
            tk.Label(row, text=ui.wrap_text(step), font=(FONT, 10), background=P["surface"], foreground=P["text"],
                     anchor="w", justify="left", wraplength=px(340)).pack(side="left", fill="x", padx=(px(8), 0))

        info = tk.Frame(body, background=P["code_bg"], padx=px(10), pady=px(6))
        info.pack(fill="x", pady=(px(6), 0))
        paper = args.paper or ""
        if paper:
            tk.Label(info, text=ui.wrap_text(paper if len(paper) <= 90 else paper[:89] + "…"), font=(FONT, 9, "bold"),
                     background=P["code_bg"], foreground=P["text"], anchor="w", justify="left",
                     wraplength=px(340)).pack(fill="x")
        tk.Label(info, text=f"DOI {args.doi}", font=(FONT, 9), background=P["code_bg"], foreground=P["muted"],
                 anchor="w").pack(fill="x")
        self.clock = tk.Label(info, text="", font=(FONT, 9), background=P["code_bg"], foreground=P["muted"], anchor="w")
        self.clock.pack(fill="x")

        buttons = tk.Frame(body, background=P["surface"])
        buttons.pack(fill="x", pady=(px(14), 0))
        ttk.Button(buttons, text="显示浏览器", style="Accent.TButton", command=self.show_browser).pack(side="right")
        ttk.Button(buttons, text="稍后", command=self.later).pack(side="right", padx=(0, px(8)))
        skip = tk.Label(buttons, text="跳过这一篇", font=(FONT, 10), background=P["surface"], foreground=P["muted"],
                        cursor="hand2")
        skip.pack(side="left")
        skip.bind("<Button-1>", lambda _e: self.skip())
        skip.bind("<Enter>", lambda _e: skip.configure(foreground=P["accent"], font=(FONT, 10, "underline")))
        skip.bind("<Leave>", lambda _e: skip.configure(foreground=P["muted"], font=(FONT, 10)))
        self.note = tk.Label(body, text="", font=(FONT, 9), background=P["surface"], foreground=P["ok"], anchor="w")
        self.note.pack(fill="x", pady=(px(6), 0))

        self.since = parse_since(args.since) if args.since else time.time()
        self.place()
        root.after(200, self.tick)

    # ------------------------------------------------------------------ drawing
    def icon(self, parent, kind: str, colour: str):
        size = self.px(40)
        canvas = self.tk.Canvas(parent, width=size, height=size, background="#ffffff", highlightthickness=0)
        canvas.create_oval(0, 0, size, size, fill=colour, outline="")

        def at(x: float, y: float) -> tuple[float, float]:
            return x * size, y * size

        width = max(2, self.px(2.4))
        if kind == "login":  # padlock
            canvas.create_arc(*at(0.34, 0.2), *at(0.66, 0.52), start=0, extent=180, style="arc", outline="#ffffff",
                              width=width)
            canvas.create_line(*at(0.34, 0.36), *at(0.34, 0.46), fill="#ffffff", width=width)
            canvas.create_line(*at(0.66, 0.36), *at(0.66, 0.46), fill="#ffffff", width=width)
            canvas.create_rectangle(*at(0.27, 0.45), *at(0.73, 0.78), fill="#ffffff", outline="")
            canvas.create_oval(*at(0.46, 0.55), *at(0.54, 0.63), fill=colour, outline="")
        elif kind == "stuck":  # clock
            canvas.create_oval(*at(0.24, 0.24), *at(0.76, 0.76), outline="#ffffff", width=width)
            canvas.create_line(*at(0.5, 0.5), *at(0.5, 0.33), fill="#ffffff", width=width, capstyle="round")
            canvas.create_line(*at(0.5, 0.5), *at(0.63, 0.58), fill="#ffffff", width=width, capstyle="round")
        else:  # shield with a tick
            canvas.create_polygon(*at(0.5, 0.2), *at(0.74, 0.29), *at(0.72, 0.53), *at(0.5, 0.8), *at(0.28, 0.53),
                                  *at(0.26, 0.29), fill="#ffffff", outline="")
            canvas.create_line(*at(0.39, 0.5), *at(0.47, 0.58), *at(0.62, 0.41), fill=colour, width=width,
                               capstyle="round", joinstyle="round")
        return canvas

    def place(self) -> None:
        """Bottom right of the screen that shows the browser (or the one under the mouse)."""
        from . import ui

        root, px = self.root, self.px
        root.update_idletasks()
        point, windows = None, []
        try:
            windows = common.browser_windows(self.args.broker)
            if windows:
                rect = wintypes.RECT()
                common.user32.GetWindowRect(windows[0]["hwnd"], ctypes.byref(rect))
                point = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
        except Exception:
            pass
        left, top, right, bottom = ui.work_area(point=point)
        width, height = root.winfo_reqwidth(), root.winfo_reqheight()
        root.geometry(f"{width}x{height}+{right - width - px(18)}+{bottom - height - px(18)}")
        root.deiconify()
        root.lift()
        try:  # do not keep the keyboard: the user types into the browser (login), not into this card
            hwnd = int(root.wm_frame(), 16)
            style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
            ctypes.windll.user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)  # NOACTIVATE|TOOLWINDOW
            if windows:
                ctypes.windll.user32.SetForegroundWindow(windows[0]["hwnd"])
        except Exception:
            pass
        try:
            import winsound

            winsound.MessageBeep(0x30)
        except Exception:
            pass

    # ------------------------------------------------------------------ behaviour
    def episode(self) -> dict | None:
        state = common.read_json(common.BROKER_STATE, {}) or {}
        human = state.get("human") or {}
        if not common.pid_running(self.args.broker) or str(human.get("number")) != str(self.args.number):
            return None
        return human

    def tick(self) -> None:
        human = self.episode()
        if human is None:  # resolved, skipped or the browser is gone
            self.root.destroy()
            return
        waited = int(time.time() - (parse_since(human.get("since")) if human.get("since") else self.since))
        limit = "" if self.args.kind == "stuck" else "　·　最长等待 15 分钟"
        self.clock.configure(text=f"已等待 {waited // 60}:{waited % 60:02d}{limit}")
        self.root.after(1000, self.tick)

    def show_browser(self) -> None:
        try:
            common.raise_browser(self.args.broker)
        except Exception:
            common.RAISE_FLAG.write_text(common.now_iso(), encoding="utf-8")

    def skip(self) -> None:
        state = common.read_json(common.BROKER_STATE, {}) or {}
        job_id = (state.get("current") or {}).get("job_id", "")
        if job_id:
            common.write_json(common.cancel_path(job_id), {"reason": "skip", "at": common.now_iso()})
            self.note.configure(text="已跳过这一篇，几秒后继续下一篇。")
            self.root.after(1500, self.root.destroy)
        else:
            self.root.destroy()

    def later(self) -> None:
        self.root.destroy()  # the broker reminds again after a few minutes if still needed

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", default="challenge", choices=sorted(TEXTS))
    parser.add_argument("--publisher", default="")
    parser.add_argument("--doi", default="")
    parser.add_argument("--paper", default="")
    parser.add_argument("--number", default="0")
    parser.add_argument("--since", default="")
    parser.add_argument("--broker", type=int, default=0)
    args = parser.parse_args(common.cli_args())
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    Card(args).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
