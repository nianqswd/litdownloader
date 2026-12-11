"""文献下载工具: paste DOIs or titles, download them into a folder and/or Zotero.

A window on top of the engine. It never downloads by itself: it writes a small list file,
starts `litdl run` in the background and shows that task's records, log and prompts. A task
started elsewhere (an agent running the command line) is shown here too while this window is open.
Heavy parts (InstSci, Zotero, Crossref) load in background threads so the window opens at once.
Settings and help live in gui_settings / gui_help (imported when first opened).
"""
from __future__ import annotations

import sys
import time

_T0 = time.perf_counter()

import ctypes
import os
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from . import common, ui
from .ui import FONT, P

TITLE = "文献下载工具"
HINT = ("例：10.1016/j.compstruct.2016.02.084\n"
        "    https://doi.org/10.1007/s00170-024-14533-4\n"
        "    A review of research on robot machining chatter")
STATUS = {  # code: (symbol, label, colour tag)
    "resolving": ("…", "查找 DOI", "busy"), "choose": ("?", "待选择 ←双击", "warn"),
    "notfound": ("✗", "未找到 DOI", "err"), "bad": ("✗", "无法识别", "err"), "ready": ("", "待下载", ""),
    "waiting": ("", "等上个任务结束", "dim"), "queued": ("", "排队中", "dim"),
    "downloading": ("↓", "下载中…", "busy"), "human": ("!", "需要你操作", "warn"),
    "importing": ("↓", "保存中…", "busy"), "completed": ("✓", "完成", "ok"),
    "existing": ("✓", "已有，未重复下载", "ok"), "stored_unrecognized": ("✓", "已入 Zotero，待识别", "warn"),
    "needs_review": ("!", "待确认", "warn"), "auth_pending": ("✗", "验证/登录未完成", "err"),
    "no_access": ("✗", "未获取到 PDF", "err"), "failed": ("✗", "失败", "err"),
    "timeout": ("✗", "超时，已先跳过", "err"), "unsupported": ("–", "不支持的出版社", "dim"),
    "not_subscribed": ("–", "未订阅（跳过）", "dim"), "not_licensed": ("–", "学校未订阅该刊", "dim"),
    "skipped": ("–", "已跳过", "dim"),
}
COLOURS = {"ok": P["ok"], "warn": P["warn"], "err": P["err"], "dim": P["dim"], "busy": P["busy"]}
RETRYABLE = {"auth_pending", "no_access", "failed", "timeout"}
ACTIVE = {"waiting", "queued", "downloading", "human", "importing"}
DONE = {"completed", "existing", "stored_unrecognized", "needs_review", "unsupported", "not_subscribed",
        "not_licensed", "skipped"}
CREATE_NO_WINDOW = 0x08000000
# what 更多 → 导出未下载成功的文献 lists, in this order: everything tried that did not end with a saved PDF
EXPORTED = ("unsupported", "not_subscribed", "not_licensed", "no_access", "auth_pending", "failed", "timeout",
            "needs_review", "skipped", "notfound", "bad")


def label_of(status: str) -> str:
    return STATUS.get(status, ("", status, ""))[1]


def export_text(items: list[dict], stamp: str) -> str:
    """The .txt list of papers the program did not get, so the user can download them by hand."""
    groups = [(code, [item for item in items if item["status"] == code]) for code in EXPORTED]
    groups = [(code, group) for code, group in groups if group]
    lines = [f"文献下载工具：未下载成功的文献，共 {sum(len(g) for _c, g in groups)} 篇（导出于 {stamp}）",
             "把“链接”复制到浏览器里打开，就能手动下载。", ""]
    number = 0
    for code, group in groups:
        lines += [f"== {label_of(code)}（{len(group)} 篇）==", ""]
        for item in group:
            number += 1
            name = item["title"] or item["query"] or item["raw"]
            lines.append(f"{number}. {name or item['doi']}")
            if item["title"] and item["raw"] and not item["doi"]:
                lines.append(f"   你输入的：{item['raw']}")
            if item["doi"]:
                lines += [f"   DOI：{item['doi']}"] if name else []
                lines.append(f"   链接：https://doi.org/{item['doi']}")
            source = "，".join(str(x) for x in (item.get("journal"), item.get("year"), item.get("publisher"))
                              if x and x != "未知")
            if source:
                lines.append(f"   出处：{source}")
            if item.get("message"):
                lines.append(f"   说明：{item['message']}")
            lines.append("")
    return "\n".join(lines)


def elide(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit // 3] + "…" + text[-(limit - limit // 3 - 1):]


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.px = ui.Scale(root)
        self.items: dict[str, dict] = {}
        self.by_doi: dict[str, str] = {}
        self.counter = 0
        self.inbox: queue.Queue = queue.Queue()
        self.closing = False
        self.driver: subprocess.Popen | None = None
        self.driver_log = None
        self.running = False            # a download task (ours or an agent's) holds the driver lock
        self.own_run = False            # …and this window started it
        self.stop_at = 0.0
        self.run_records: list[dict] = []
        self.asking_permission = False  # Zotero is being asked for permission before a download starts
        self.dismissed: set[str] = set()  # DOIs the user removed: the running task must not add them back
        self.last_snapshot: dict = {}
        self.publishers: list[tuple[str, str]] = []
        self.modules: dict = {}
        self.module_lock = threading.Lock()
        self.save_job = None
        self.stripe_job = None
        self.hint_on = False
        self.human_banner = False
        self.auto_start_at = 0.0
        self.settings_window = None
        self.schools: list[str] = []
        self.school_box: ttk.Combobox | None = None
        self.settings = common.load_settings()
        ui.apply_theme(root, self.px)
        self.build()
        self.load_state()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(60, self.pump)
        root.after(150, self.start_background)

    # ------------------------------------------------------------------ layout
    def build(self) -> None:
        root, px = self.root, self.px
        root.title(TITLE)
        try:
            root.iconbitmap(default=str(common.ICON))
        except tk.TclError:
            pass
        area = ui.work_area()
        root.minsize(*ui.fit_size(px(820), px(520), area, share=0.95))
        ui.place_window(root, px(1120), px(720))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)
        pad = px(16)

        top = ttk.Frame(root, padding=(pad, px(14), pad, px(6)))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        heading = ttk.Frame(top)
        heading.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, px(6)))
        ttk.Label(heading, text="添加文献", style="Section.TLabel").pack(side="left")
        ttk.Label(heading, text="DOI、DOI 链接、题目或整条参考文献，一行一篇，可以混着贴（Ctrl+Enter 加入列表）",
                  style="Small.TLabel").pack(side="left", padx=(px(10), 0), pady=(px(2), 0))
        self.input = ui.text_widget(top, px, height=4, undo=True)
        self.input.grid(row=1, column=0, sticky="nsew")
        self.input.bind("<FocusIn>", lambda _e: self.hint(False))
        self.input.bind("<FocusOut>", lambda _e: self.hint(True))
        self.input.bind("<Control-Return>", self.on_add)
        side = ttk.Frame(top)
        side.grid(row=1, column=1, sticky="ns", padx=(px(10), 0))
        ttk.Button(side, text="加入列表", style="Accent.TButton", command=self.on_add, width=12).pack(fill="x")
        paste = ttk.Button(side, text="粘贴并加入", command=self.on_paste, width=12)
        paste.pack(fill="x", pady=px(6))
        ui.Tooltip(paste, "把剪贴板里的内容直接加入列表")
        load = ttk.Button(side, text="导入清单文件…", command=self.on_import, width=12)
        load.pack(fill="x")
        ui.Tooltip(load, "Excel（需要有 DOI 列）、CSV 或 TXT（每行一篇）")

        bar = ttk.Frame(root, padding=(pad, px(8), pad, px(8)))
        bar.grid(row=1, column=0, sticky="ew")
        self.start_button = ttk.Button(bar, text="▶  开始下载", style="Go.TButton", command=self.on_start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(bar, text="■  停止", style="Stop.TButton", command=self.on_stop, state="disabled")
        self.stop_button.pack(side="left", padx=(px(8), 0))
        ui.Tooltip(self.stop_button, "当前这篇中止并保留为“待下载”，下次接着下")
        self.skip_button = ttk.Button(bar, text="跳过当前这篇", command=self.on_skip, state="disabled")
        self.skip_button.pack(side="left", padx=(px(8), 0))
        ui.Tooltip(self.skip_button, "放弃正在下载的这一篇，继续下一篇")
        retry = ttk.Button(bar, text="重试未成功的", command=self.on_retry)
        retry.pack(side="left", padx=(px(8), 0))
        ui.Tooltip(retry, "把“失败”“超时”“未获取到 PDF”“验证/登录未完成”的条目重新下载")
        ttk.Button(bar, text="设置", command=lambda: self.open_settings()).pack(side="right")
        ttk.Button(bar, text="帮助", command=lambda: self.open_help()).pack(side="right", padx=(0, px(8)))
        more = ttk.Menubutton(bar, text="更多")
        more.pack(side="right", padx=(0, px(8)))
        self.more_menu = tk.Menu(more, tearoff=False)
        more.configure(menu=self.more_menu)
        self.more_menu.configure(postcommand=self.fill_more_menu)

        self.banner = tk.Frame(root, background=P["warn_bg"], highlightthickness=1, highlightbackground=P["warn_line"])
        self.banner_icon = tk.Label(self.banner, text="!", font=(FONT, 12, "bold"), background=P["warn_bg"],
                                    foreground=P["warn"], padx=px(10))
        self.banner_icon.pack(side="left", fill="y")
        self.banner_text = tk.Label(self.banner, background=P["warn_bg"], foreground=P["warn_fg"], anchor="w",
                                    justify="left", font=(FONT, 10, "bold"), pady=px(8))
        self.banner_text.pack(side="left", fill="x", expand=True)
        self.banner_button = ttk.Button(self.banner, text="显示浏览器", command=self.on_show_browser)
        self.banner_button.pack(side="right", padx=px(10), pady=px(6))
        self.banner.grid(row=2, column=0, sticky="ew", padx=pad, pady=(0, px(8)))
        self.banner.grid_remove()
        self.banner.bind("<Configure>", lambda event: self.banner_text.configure(
            wraplength=max(px(300), event.width - px(190))))

        middle = tk.Frame(root, background=P["surface"], highlightthickness=1, highlightbackground=P["border"])
        middle.grid(row=3, column=0, sticky="nsew", padx=pad)
        middle.columnconfigure(0, weight=1)
        middle.rowconfigure(0, weight=1)
        columns = ("status", "title", "publisher", "doi", "message")
        self.tree = ttk.Treeview(middle, columns=columns, show="headings", selectmode="extended")
        for name, text, width, stretch in (("status", "状态", 150, False), ("title", "题目", 330, True),
                                           ("publisher", "出版社", 120, False), ("doi", "DOI", 215, False),
                                           ("message", "说明", 260, True)):
            self.tree.heading(name, text=text, anchor="w")
            self.tree.column(name, width=px(width), minwidth=px(60), stretch=stretch, anchor="w")
        for tag, colour in COLOURS.items():
            self.tree.tag_configure(tag, foreground=colour)
        self.tree.tag_configure("odd", background=P["stripe"])
        scroll = ttk.Scrollbar(middle, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Double-1>", self.on_double)
        self.tree.bind("<Button-3>", self.on_menu)
        self.tree.bind("<Delete>", lambda _e: self.on_delete())
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.menu = tk.Menu(root, tearoff=False)
        self.build_empty_state()

        self.log_frame = ttk.Frame(root, padding=(pad, px(8), pad, 0))
        self.log_frame.columnconfigure(0, weight=1)
        holder = tk.Frame(self.log_frame, background=P["surface"], highlightthickness=1, highlightbackground=P["border"])
        holder.grid(row=0, column=0, sticky="ew")
        holder.columnconfigure(0, weight=1)
        self.log = tk.Text(holder, height=9, wrap="none", state="disabled", relief="flat", borderwidth=0,
                           background="#fbfcfd", foreground=P["text"], font=(FONT, 9), padx=px(8), pady=px(6),
                           selectbackground=P["select"], selectforeground=P["select_fg"])
        log_scroll = ttk.Scrollbar(holder, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        self.log.grid(row=0, column=0, sticky="ew")
        log_scroll.grid(row=0, column=1, sticky="ns")
        for tag in ("warn", "ok", "err"):
            self.log.tag_configure(tag, foreground=COLOURS[tag])
        self.log_visible = False

        status = ttk.Frame(root, padding=(pad, px(8), pad, px(10)))
        status.grid(row=5, column=0, sticky="ew")
        status.columnconfigure(0, weight=1)
        self.status_left = ttk.Label(status, text="", anchor="w")
        self.status_left.grid(row=0, column=0, sticky="ew")
        self.progress = ttk.Progressbar(status, orient="horizontal", length=px(150), mode="determinate")
        self.progress_text = ttk.Label(status, text="", style="Muted.TLabel")
        self.status_right = ttk.Label(status, text="", anchor="e", style="Muted.TLabel")
        self.status_right.grid(row=0, column=3, sticky="e", padx=(px(14), 0))
        status.bind("<Configure>", lambda event: self.status_left.configure(wraplength=max(
            px(200), event.width - self.status_right.winfo_reqwidth()
            - (px(260) if self.progress.winfo_ismapped() else px(40)))))
        root.bind("<F1>", lambda _e: self.open_help())
        self.hint(True)

    def build_empty_state(self) -> None:
        px = self.px
        self.empty = tk.Frame(self.tree, background=P["surface"])
        tk.Label(self.empty, text="列表是空的", font=(FONT, 13, "bold"), background=P["surface"],
                 foreground=P["text"]).pack()
        tk.Label(self.empty, text="① 在上面粘贴 DOI 或文献题目　② 点“加入列表”　③ 点“▶ 开始下载”",
                 font=(FONT, 10), background=P["surface"], foreground=P["muted"]).pack(pady=(px(8), px(4)))
        link = tk.Label(self.empty, text="第一次用？看看快速上手", font=(FONT, 10, "underline"),
                        background=P["surface"], foreground=P["accent"], cursor="hand2")
        link.pack(pady=(px(4), 0))
        link.bind("<Button-1>", lambda _e: self.open_help("start"))

    def update_empty(self) -> None:
        if self.tree.get_children():
            self.empty.place_forget()
        else:
            self.empty.place(in_=self.tree, relx=0.5, rely=0.5, anchor="center")

    def fill_more_menu(self) -> None:
        menu = self.more_menu
        menu.delete(0, "end")
        menu.add_command(label="删除所选条目", command=self.on_delete, accelerator="Delete")
        menu.add_command(label="清除已完成的条目", command=self.on_clear_done)
        menu.add_command(label="清空列表…", command=self.on_clear_all)
        menu.add_separator()
        menu.add_command(label="隐藏日志" if self.log_visible else "显示日志", command=self.toggle_log)
        menu.add_command(label="打开最近一次的报告", command=self.on_report)
        menu.add_command(label="导出未下载成功的文献…", command=self.on_export)
        menu.add_command(label="显示下载浏览器", command=self.on_show_browser)
        menu.add_separator()
        menu.add_command(label="文件位置…", command=lambda: self.open_settings("places"))
        menu.add_command(label="让 AI 助手调用…", command=lambda: self.open_help("ai"))

    def hint(self, show: bool) -> None:
        empty = not self.input.get("1.0", "end").strip()
        if show and empty and not self.hint_on:
            self.input.insert("1.0", HINT)
            self.input.configure(foreground=P["faint"])
            self.hint_on = True
        elif not show and self.hint_on:
            self.input.delete("1.0", "end")
            self.input.configure(foreground=P["text"])
            self.hint_on = False

    def toggle_log(self, show: bool | None = None) -> None:
        self.log_visible = (not self.log_visible) if show is None else show
        if self.log_visible:
            self.log_frame.grid(row=4, column=0, sticky="ew")
            self.log.see("end")
        else:
            self.log_frame.grid_remove()
        self.schedule_save()

    def say(self, text: str) -> None:
        self.status_left.configure(text=ui.wrap_text(text))

    def show_banner(self, text: str = "", kind: str = "warn", button: bool = True) -> None:
        if not text:
            self.banner.grid_remove()
            return
        bg, fg, line, icon = ((P["err_bg"], P["err_fg"], P["err_line"], P["err"]) if kind == "err" else
                              (P["warn_bg"], P["warn_fg"], P["warn_line"], P["warn"]))
        self.banner.configure(background=bg, highlightbackground=line)
        self.banner_icon.configure(background=bg, foreground=icon)
        self.banner_text.configure(text=ui.wrap_text(text), background=bg, foreground=fg,
                                   wraplength=max(self.px(300), self.root.winfo_width() - self.px(220)))
        if button:
            self.banner_button.pack(side="right", padx=self.px(10), pady=self.px(6))
        else:
            self.banner_button.pack_forget()
        self.banner.grid()

    # ------------------------------------------------------------------ windows
    def open_settings(self, tab: str = "basic") -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        from . import gui_settings

        if not common.setup_done():
            self.settings_window = gui_settings.FirstRun(self)
        else:
            self.settings_window = gui_settings.SettingsWindow(self, tab)

    def open_help(self, page: str = "start") -> None:
        from . import gui_help

        gui_help.HelpWindow.open(self.root, page)

    def settings_saved(self, saved: dict, institution: str, changed: bool = False, first_run: bool = False) -> None:
        self.settings = saved
        self.work(self.apply_setup_worker, institution)
        self.apply_skip_list()
        self.update_status_bar(self.last_snapshot)
        if first_run:
            self.say("设置已保存。现在可以粘贴 DOI 或题目开始下载；第一次下载时会打开浏览器让你登录学校账号。")
            if not saved.get("guide_shown"):
                saved["guide_shown"] = True
                common.save_settings(saved)
                self.root.after(200, lambda: self.open_help("start"))
        else:
            self.say("设置已保存。" + ("正在下载的这篇不受影响，更改从下一篇开始生效。" if changed and self.busy() else ""))
        self.recheck_existing()

    # ------------------------------------------------------------------ background plumbing
    def post(self, *message) -> None:
        self.inbox.put(message)

    def call(self, function, *args) -> None:
        """Run `function(*args)` on the window's thread (from any background thread)."""
        self.post("call", function, *args)

    def on_call_message(self, function, *args) -> None:
        try:
            function(*args)
        except tk.TclError:
            pass  # the window it was meant for is already closed

    def module(self, name: str):
        """Import an engine module once, from any thread (keeps window start-up instant)."""
        with self.module_lock:
            if name not in self.modules:
                import importlib

                self.modules[name] = importlib.import_module(f"{__package__}.{name}")
            return self.modules[name]

    def work(self, function, *args) -> None:
        threading.Thread(target=self._guard, args=(function, *args), daemon=True).start()

    def _guard(self, function, *args) -> None:
        try:
            function(*args)
        except Exception as exc:  # never let a worker die silently
            self.post("error", f"{type(exc).__name__}: {exc}")

    def start_background(self) -> None:
        self.work(self.warm_up)
        self.work(self.monitor_loop)
        if not common.setup_done():
            self.root.after(400, self.open_settings)
        self.recheck_existing()
        for iid, item in list(self.items.items()):  # lookups interrupted by the last close
            if item["status"] == "resolving":
                self.limited(self.resolve_worker, iid, item["query"])
            elif item["doi"] and not item["title"]:
                self.limited(self.title_worker, iid, item["doi"])

    def warm_up(self) -> None:
        self.module("resolve")
        engine = self.module("engine")
        from instsci.publisher_profiles import get_publisher_profile, list_publisher_profiles

        self.post("publishers", [(key, get_publisher_profile(key).name) for key in list_publisher_profiles()])
        try:
            from instsci.schools import list_schools

            self.post("schools", [school.name for school in list_schools()])
        except Exception:
            pass
        for iid, item in list(self.items.items()):
            if item.get("doi") and item.get("pub_key") is None:
                self.post("publisher", iid, *engine.publisher_of(item["doi"]))

    _slots = threading.Semaphore(4)

    def limited(self, function, *args) -> None:
        def run() -> None:
            with self._slots:
                function(*args)
        self.work(run)

    def pump(self) -> None:
        try:
            while True:
                message = self.inbox.get_nowait()
                handler = getattr(self, "on_" + message[0] + "_message", None)
                if handler:
                    handler(*message[1:])
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(80, self.pump)

    def on_error_message(self, text: str) -> None:
        self.say("后台出错：" + text)

    # ------------------------------------------------------------------ rows
    def new_item(self, **fields) -> str:
        self.counter += 1
        iid = f"r{self.counter}"
        item = {"raw": "", "query": "", "doi": "", "title": "", "journal": "", "year": "", "publisher": "",
                "pub_key": None, "status": "ready", "message": "", "candidates": [], "link": "", "external": False}
        item.update(fields)
        self.items[iid] = item
        if item["doi"]:
            self.by_doi[item["doi"].casefold()] = iid
        self.tree.insert("", "end", iid=iid, values=self.row_values(item), tags=self.row_tags(item))
        self.schedule_stripes()
        self.schedule_save()
        return iid

    def row_values(self, item: dict) -> tuple:
        symbol, label, _tag = STATUS.get(item["status"], ("", item["status"], ""))
        title = item["title"] or (f"“{item['query']}”" if item["query"] else "")
        if item["title"] and item["year"]:
            title = f"{title}（{item['year']}）"
        return (f"{symbol}  {label}" if symbol else label), title, item["publisher"], item["doi"], item["message"]

    def row_tags(self, item: dict, iid: str | None = None) -> tuple:
        tag = STATUS.get(item["status"], ("", "", ""))[2]
        tags = [tag] if tag else []
        if iid is not None and self.tree.exists(iid) and "odd" in self.tree.item(iid, "tags"):
            tags.append("odd")
        return tuple(tags)

    def schedule_stripes(self) -> None:
        if self.stripe_job is None:
            self.stripe_job = self.root.after_idle(self.restripe)

    def restripe(self) -> None:
        self.stripe_job = None
        for index, iid in enumerate(self.tree.get_children()):
            tags = [t for t in self.tree.item(iid, "tags") if t != "odd"] + (["odd"] if index % 2 else [])
            self.tree.item(iid, tags=tags)
        self.update_empty()

    def refresh(self, iid: str) -> None:
        item = self.items.get(iid)
        if item is not None and self.tree.exists(iid):
            self.tree.item(iid, values=self.row_values(item), tags=self.row_tags(item, iid))

    def set_status(self, iid: str, status: str, message: str | None = None) -> None:
        item = self.items.get(iid)
        if item is None:
            return
        if item["status"] == status and (message is None or item["message"] == message):
            return
        item["status"] = status
        if message is not None:
            item["message"] = message
        self.refresh(iid)
        self.schedule_save()

    def add_doi(self, doi: str, title: str = "", raw: str = "", year: str = "") -> str | None:
        key = doi.casefold()
        if key in self.by_doi and self.by_doi[key] in self.items:
            return None
        iid = self.new_item(doi=doi, title=title, raw=raw or doi, year=year)
        self.limited(self.enrich_worker, iid, doi, bool(title))
        return iid

    def add_title(self, query: str, raw: str = "") -> str | None:
        wanted = " ".join(query.casefold().split())
        for item in self.items.values():
            if item["query"] and " ".join(item["query"].casefold().split()) == wanted:
                return None
        iid = self.new_item(query=query, raw=raw or query, status="resolving", message="正在 Crossref 上按题目查找…")
        self.limited(self.resolve_worker, iid, query)
        return iid

    def add_text(self, text: str) -> None:
        resolve = self.module("resolve")
        added = duplicate = bad = 0
        first = None
        for entry in resolve.split_lines(text):
            if entry.kind == "doi":
                iid = self.add_doi(entry.doi, raw=entry.raw)
            elif entry.kind == "title":
                iid = self.add_title(entry.query, raw=entry.raw)
            else:
                iid = self.new_item(raw=entry.raw, query=entry.raw[:120], doi=entry.doi, status="bad", message=entry.note)
                bad += 1
            if iid is None:
                duplicate += 1
            else:
                added += 1
                first = first or iid
        parts = [f"已加入 {added - bad} 条"]
        if duplicate:
            parts.append(f"{duplicate} 条已在列表中")
        if bad:
            parts.append(f"{bad} 条无法识别")
        self.say("，".join(parts) + ("。点“开始下载”即可。" if added - bad > 0 else "。"))
        if first:
            self.tree.see(first)

    # ------------------------------------------------------------------ workers (background threads)
    def resolve_worker(self, iid: str, query: str) -> None:
        resolve = self.module("resolve")
        entry = resolve.resolve_item(resolve.Item(raw=query, kind="title", query=query))
        self.post("resolved", iid, resolve.as_dict(entry))

    def enrich_worker(self, iid: str, doi: str, has_title: bool) -> None:
        engine = self.module("engine")
        try:
            self.post("publisher", iid, *engine.publisher_of(doi))
        except Exception:
            pass
        self.existing_worker(iid, doi)
        if not has_title:
            try:
                meta = self.module("resolve").lookup_doi(doi)
            except Exception:
                meta = None
            if meta:
                self.post("meta", iid, meta)

    def existing_worker(self, iid: str, doi: str) -> None:
        """Already stored everywhere the user wants it? Then there is nothing to download.

        A paper Zotero has may still need the task: its missing PDF filled in, or putting into the chosen
        collection (when those options are on). Such a row stays “待下载”, with a note saying what will happen.
        """
        try:
            mode = common.store_mode()
            filed, matches, zotero = None, [], None
            if mode != "zotero":
                library = self.module("library").Library(common.library_dir())
                filed = library.find(doi)
            if mode != "folder":
                zot = self.module("zotero")
                if zot.ping():
                    zotero = zot.Zotero(common.target_collection())
                    matches = zotero.find_doi(doi)
            if (mode == "zotero" or filed) and (mode == "folder" or matches):
                if matches:
                    note, add = self.zotero_todo(zotero, matches[0])
                    self.post("existing", iid, f"zotero://select/library/items/{matches[0]['key']}",
                              matches[0]["data"].get("title", ""), "Zotero", note, add)
                else:
                    self.post("existing", iid, str(library.root / filed["file"]), filed.get("title", ""), "文件夹")
        except Exception:
            pass

    def zotero_todo(self, zotero, item: dict) -> tuple[str, bool]:
        """What a task would still do to this paper Zotero already has: (note for its row, adds to collection).

        ("", False) when nothing: both options off, Zotero older than 10, or the user said no to Zotero's question.
        """
        zot = self.module("zotero")
        options, state = common.zotero_options(), common.zotero_write_state()
        if (not any(options.values()) or (not state.get("key") and state.get("declined_at"))
                or zot.version() < zot.WRITE_MIN_VERSION):
            return "", False
        try:
            zotero.preflight()  # finds the chosen collection
            label = zotero.collection_label or "我的文库"
        except Exception:  # the task reports what is wrong; until then assume the paper is not in it
            zotero.collection_key, label = "?", zotero.collection_name or "所选分类"
        info = zotero.describe_existing(item)
        fill = options["fill_pdf"] and not info["has_pdf"]
        add = options["add_to_collection"] and not info["in_collection"]
        if fill and add:
            return f"Zotero 里已有，但没有 PDF：开始后下载并补到原有条目下，再加进“{label}”", True
        if fill:
            return "Zotero 里已有，但没有 PDF：开始后下载并补到原有条目下（不新建条目）", False
        if add:
            return f"Zotero 里已有：开始后加进“{label}”（不重新下载）", True
        return "", False

    def recheck_existing(self) -> None:
        """Rows marked 已有 from Zotero may have work again: an option turned on, permission granted, PDF removed."""
        if common.store_mode() == "folder" or not any(common.zotero_options().values()):
            return
        for iid, item in list(self.items.items()):
            if item["status"] == "existing" and item["doi"] and item["link"].startswith("zotero://"):
                self.limited(self.existing_worker, iid, item["doi"])

    def title_worker(self, iid: str, doi: str) -> None:
        meta = self.module("resolve").lookup_doi(doi)
        if meta:
            self.post("meta", iid, meta)

    def on_resolved_message(self, iid: str, entry: dict) -> None:
        item = self.items.get(iid)
        if item is None:
            return
        item["candidates"] = entry.get("candidates") or []
        if entry["status"] == "matched":
            self.adopt(iid, entry["doi"], entry["title"], entry["journal"], entry["year"], entry["note"])
        elif entry["status"] == "choose":
            best = item["candidates"][0]
            self.set_status(iid, "choose", f"最像的是《{best['title'][:40]}》（相似度 {best['score']:.2f}），双击来选")
        elif entry["status"] == "error":
            self.set_status(iid, "notfound", entry["note"] + "；右键可重新查找")
        else:
            self.set_status(iid, "notfound", entry["note"] + "；右键可手动填 DOI")

    def adopt(self, iid: str, doi: str, title: str, journal: str, year: str, note: str) -> None:
        item = self.items[iid]
        key = doi.casefold()
        other = self.by_doi.get(key)
        if other and other != iid and other in self.items:
            self.set_status(iid, "skipped", f"与列表中另一条是同一篇（{doi}）")
            return
        item.update(doi=doi, title=title, journal=journal, year=year)
        self.by_doi[key] = iid
        self.set_status(iid, "ready", note)
        self.refresh(iid)
        self.limited(self.enrich_worker, iid, doi, True)

    def on_publisher_message(self, iid: str, key: str, name: str) -> None:
        item = self.items.get(iid)
        if item is None:
            return
        item["pub_key"], item["publisher"] = key, name or "未知"
        if item["status"] == "ready":
            if not key:
                self.set_status(iid, "unsupported", f"DOI 前缀 {item['doi'].split('/')[0]} 暂无下载配置")
            elif key.casefold() in common.skipped_publishers():
                self.set_status(iid, "not_subscribed", "已设为未订阅（可在“设置 → 出版社”里改）")
        self.refresh(iid)
        self.schedule_save()

    def on_existing_message(self, iid: str, link: str, title: str, where: str, todo: str = "",
                            adds: bool = False) -> None:
        item = self.items.get(iid)
        if item is None or item["status"] not in ("ready", "unsupported", "not_subscribed", "existing"):
            return
        item["link"] = link
        item["title"] = item["title"] or title
        if todo:
            # Left for the task. A publisher we cannot download from still gets the paper into the collection.
            if item["status"] in ("ready", "existing") or adds:
                self.set_status(iid, "ready", todo)
        elif item["status"] != "existing":
            self.set_status(iid, "existing", f"{where}里已经有这篇，不会重复下载（双击可打开）")
        self.refresh(iid)
        self.schedule_save()

    def on_schools_message(self, names: list) -> None:
        self.schools = names
        try:
            if self.school_box is not None and not self.school_box.cget("values"):
                self.school_box.configure(values=names)
        except tk.TclError:
            pass  # settings window already closed

    def open_link(self, link: str) -> None:
        if not link.startswith("zotero://") and not Path(link).exists():
            self.say(f"文件已不在原处：{link}")
            return
        os.startfile(link)

    def on_meta_message(self, iid: str, meta: dict) -> None:
        item = self.items.get(iid)
        if item is None or item["title"]:
            return
        item.update(title=meta.get("title", ""), journal=meta.get("journal", ""), year=meta.get("year", ""))
        self.refresh(iid)
        self.schedule_save()

    def on_publishers_message(self, publishers: list) -> None:
        self.publishers = publishers

    # ------------------------------------------------------------------ input actions
    def on_add(self, _event=None):
        if self.hint_on:
            return "break"
        text = self.input.get("1.0", "end")
        if text.strip():
            self.add_text(text)
            self.input.delete("1.0", "end")
            if self.root.focus_get() is not self.input:
                self.hint(True)
        else:
            self.say("输入框是空的：先粘贴 DOI 或题目。")
        return "break"

    def on_paste(self) -> None:
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        if not text.strip():
            self.say("剪贴板里没有文字。")
            return
        self.add_text(text)

    def on_import(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, title="选择文献清单",
            filetypes=[("文献清单", "*.xlsx *.xlsm *.csv *.tsv *.txt *.md"), ("所有文件", "*.*")])
        if not path:
            return
        self.say("正在读取清单…")
        self.work(self.import_worker, Path(path))

    def import_worker(self, path: Path) -> None:
        if path.suffix.lower() in (".xlsx", ".xlsm", ".csv", ".tsv"):
            try:
                parsed = self.module("inputs").load_records(path)
            except ValueError as exc:
                self.call(lambda: ui.message(self.root, "导入清单", "没能读取这个清单。", detail=str(exc), kind="warning"))
                return
            self.post("imported", [(r.doi, r.title, r.year) for r in parsed.records],
                      [x for x in parsed.no_doi_rows if x.get("title")], parsed.sheet, path.name)
        else:
            self.post("imported_text", path.read_text(encoding="utf-8-sig", errors="replace"))

    def on_imported_text_message(self, text: str) -> None:
        self.add_text(text)

    def on_inbox_message(self, text: str, start: bool) -> None:
        self.add_text(text)
        if start:
            self.auto_start_at = time.monotonic()

    def on_imported_message(self, records: list, untitled: list, sheet: str, name: str) -> None:
        added = sum(1 for doi, title, year in records if self.add_doi(doi, title=title, year=year))
        where = f"{name}" + (f"（工作表“{sheet}”）" if sheet else "")
        self.say(f"从 {where} 加入 {added} 条，{len(records) - added} 条已在列表中。")
        if untitled and ui.ask(
                self.root, "导入清单", f"清单里还有 {len(untitled)} 行没有 DOI（或 DOI 不完整），但有题目。要按题目去查 DOI 吗？",
                detail="网页、专利、中文文献通常查不到，会显示为“未找到 DOI”或“待选择”。", yes="按题目查找", no="不用了"):
            for row in untitled:
                self.add_title(row["title"])

    # ------------------------------------------------------------------ row actions
    def selected(self) -> list[str]:
        return [iid for iid in self.tree.selection() if iid in self.items]

    def on_select(self, _event=None) -> None:
        picked = self.selected()
        if len(picked) == 1:  # columns are narrow: show the whole line at the bottom
            item = self.items[picked[0]]
            detail = item["message"] or item["title"] or item["query"] or item["doi"]
            self.say(f"{label_of(item['status'])}：{detail}"[:260])

    def on_double(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        item = self.items.get(iid)
        if not item:
            return
        if item["status"] == "choose":
            self.choose_dialog(iid)
        elif item["link"]:
            self.open_link(item["link"])

    def on_menu(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid or iid not in self.items:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        item = self.items[iid]
        self.menu.delete(0, "end")
        if item["candidates"] and item["status"] not in ACTIVE:
            self.menu.add_command(label="选择匹配的文献…", command=lambda: self.choose_dialog(iid))
        if item["query"] and item["status"] in ("notfound", "choose"):
            self.menu.add_command(label="重新按题目查找", command=lambda: self.retry_resolve(iid))
        if item["status"] in ("notfound", "choose", "bad"):
            self.menu.add_command(label="手动填写 DOI…", command=lambda: self.manual_doi(iid))
        if item["link"].startswith("zotero://"):
            self.menu.add_command(label="在 Zotero 中显示", command=lambda: self.open_link(item["link"]))
        elif item["link"]:
            self.menu.add_command(label="打开 PDF", command=lambda: self.open_link(item["link"]))
            self.menu.add_command(label="打开所在文件夹", command=lambda: subprocess.Popen(
                ["explorer", "/select,", item["link"]]))
        if item["doi"]:
            self.menu.add_command(label="复制 DOI", command=lambda: self.copy(item["doi"]))
            self.menu.add_command(label="打开文献网页", command=lambda: os.startfile("https://doi.org/" + item["doi"]))
        if item["status"] in RETRYABLE | {"skipped", "not_licensed", "needs_review"} and item["doi"]:
            self.menu.add_command(label="重新下载这篇", command=lambda: self.requeue(self.selected()))
        self.menu.add_separator()
        self.menu.add_command(label="删除", command=self.on_delete)
        self.menu.tk_popup(event.x_root, event.y_root)

    def copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.say(f"已复制：{text}")

    def retry_resolve(self, iid: str) -> None:
        self.set_status(iid, "resolving", "正在 Crossref 上按题目查找…")
        self.limited(self.resolve_worker, iid, self.items[iid]["query"])

    def manual_doi(self, iid: str) -> None:
        value = ui.ask_text(self.root, "手动填写 DOI", "这篇文献的 DOI：",
                            hint="形如 10.1016/j.xxx.2024.01.001，也可以粘贴 https://doi.org/… 链接")
        if not value:
            return
        doi = self.module("inputs").normalize_doi(value)
        if not doi:
            ui.message(self.root, "手动填写 DOI", "没有认出 DOI。", detail="应形如 10.1016/j.xxx.2024.01.001。",
                       kind="warning")
            return
        self.adopt(iid, doi, "", "", "", "手动填写的 DOI")
        self.limited(self.enrich_worker, iid, doi, False)

    def requeue(self, iids: list[str]) -> None:
        for iid in iids:
            item = self.items.get(iid)
            if item and item["doi"] and item["status"] not in ACTIVE:
                self.set_status(iid, "ready", "")
        self.say("已改回“待下载”，点“开始下载”。")

    def remove(self, iid: str) -> None:
        item = self.items.pop(iid)
        if item["doi"]:
            self.dismissed.add(item["doi"].casefold())
            if self.by_doi.get(item["doi"].casefold()) == iid:
                del self.by_doi[item["doi"].casefold()]
        self.tree.delete(iid)

    def on_delete(self) -> None:
        removed = blocked = 0
        for iid in self.selected():
            if self.items[iid]["status"] in ACTIVE - {"waiting"}:
                blocked += 1
                continue
            self.remove(iid)
            removed += 1
        if removed or blocked:
            self.say(f"已删除 {removed} 条" + (f"；{blocked} 条正在下载，不能删除" if blocked else ""))
        elif not self.items:
            self.say("列表是空的。")
        else:
            self.say("先在列表里选中要删除的条目（按住 Ctrl 或 Shift 可多选）。")
        self.schedule_stripes()
        self.schedule_save()

    def on_clear_done(self) -> None:
        done = [i for i, item in self.items.items() if item["status"] in DONE | {"bad"}]
        for iid in done:
            self.remove(iid)
        self.say(f"已清除 {len(done)} 条已完成的条目。" if done else "没有已完成的条目。")
        self.schedule_stripes()
        self.schedule_save()

    def on_clear_all(self) -> None:
        removable = [i for i, item in self.items.items() if item["status"] not in ACTIVE - {"waiting"}]
        if not removable:
            self.say("列表是空的。" if not self.items else "正在下载的条目不能删除。")
            return
        if not ui.ask(self.root, "清空列表", f"从列表里删除 {len(removable)} 条？",
                      detail="只是从列表里删除，已经下载的文献不受影响。正在下载的条目会保留。", yes="清空"):
            return
        for iid in removable:
            self.remove(iid)
        self.say(f"已清空 {len(removable)} 条。")
        self.schedule_stripes()
        self.schedule_save()

    def choose_dialog(self, iid: str) -> None:
        item = self.items[iid]
        dialog = ui.Dialog(self.root, "选择匹配的文献", resizable=True)
        px = dialog.px
        ttk.Label(dialog.body, text="你输入的：", style="Muted.TLabel").pack(anchor="w")
        ttk.Label(dialog.body, text=item["query"] or item["raw"], wraplength=px(820), justify="left",
                  style="Strong.TLabel").pack(anchor="w", pady=(px(2), px(10)))
        ttk.Label(dialog.body, text="Crossref 上最像的几篇（选中正确的一篇，双击或点“就是这篇”）：").pack(anchor="w")
        holder = tk.Frame(dialog.body, background=P["surface"], highlightthickness=1, highlightbackground=P["border"])
        holder.pack(fill="both", expand=True, pady=(px(6), 0))
        tree = ttk.Treeview(holder, columns=("score", "title", "where", "doi"), show="headings", height=6)
        for name, text, width in (("score", "相似度", 70), ("title", "题目", 420), ("where", "作者 / 期刊 / 年", 220),
                                  ("doi", "DOI", 190)):
            tree.heading(name, text=text, anchor="w")
            tree.column(name, width=px(width), anchor="w", stretch=name == "title")
        for index, c in enumerate(item["candidates"]):
            where = "，".join(x for x in (c.get("author"), c.get("journal"), c.get("year")) if x)
            tree.insert("", "end", iid=str(index), values=(f"{c['score']:.2f}", c["title"], where, c["doi"]))
        tree.pack(fill="both", expand=True)
        if item["candidates"]:
            tree.selection_set("0")

        def accept() -> None:
            picked = tree.selection()
            if not picked:
                return
            c = item["candidates"][int(picked[0])]
            dialog.close(True)
            self.adopt(iid, c["doi"], c["title"], c.get("journal", ""), c.get("year", ""), "你选定的匹配")

        def none_of_them() -> None:
            dialog.close(False)
            self.set_status(iid, "notfound", "候选都不是；右键可手动填 DOI")

        dialog.button("取消", None)
        dialog.button("就是这篇", command=accept, default=True)
        dialog.button("都不是", command=none_of_them, side="left")
        tree.bind("<Double-1>", lambda _e: accept())
        dialog.minsize(px(640), px(300))
        dialog.show(px(940), px(420), wait=False)

    # ------------------------------------------------------------------ download control
    def busy(self) -> bool:
        return self.running or (self.driver is not None and self.driver.poll() is None)

    def on_start(self) -> None:
        if not common.setup_done():
            self.open_settings()
            return
        ready = [iid for iid, item in self.items.items() if item["status"] == "ready" and item["doi"]]
        resolving = sum(1 for item in self.items.values() if item["status"] == "resolving")
        choosing = sum(1 for item in self.items.values() if item["status"] == "choose")
        if not ready:
            hints = []
            have = sum(1 for item in self.items.values() if item["status"] == "existing")
            if have:
                hints.append(f"{have} 条已经有了，也没有要补的 PDF 或要加进的分类")
            if resolving:
                hints.append(f"{resolving} 条还在查找 DOI，稍等几秒")
            if choosing:
                hints.append(f"{choosing} 条需要先双击选择匹配的文献")
            self.say("没有“待下载”的条目。" + "；".join(hints) if hints else
                     "没有“待下载”的条目：先在上面粘贴 DOI 或题目并点“加入列表”。")
            return
        notes = [f"{resolving} 条还在查找 DOI"] if resolving else []
        notes += [f"{choosing} 条等你选择"] if choosing else []
        note = "（另有 " + "，".join(notes) + "，之后再点一次开始）" if notes else ""
        if self.busy():
            self.begin(ready, note)
            return
        settings, state = common.load_settings(), common.zotero_write_state()
        if (common.store_mode(settings) == "folder" or not any(common.zotero_options(settings).values())
                or state.get("key") or state.get("declined_at")):
            self.begin(ready, note)
            return
        if not self.asking_permission:  # a second click while Zotero is being asked starts nothing more
            self.asking_permission = True
            self.work(self.permission_first, ready, note)

    def permission_first(self, ready: list[str], note: str) -> None:
        """First download into Zotero with nobody having asked Zotero yet: ask now, while the user is here.

        Zotero's own dialog decides; whatever the answer (or “以后再说”), the download starts afterwards.
        """
        zot = self.module("zotero")
        current = zot.version()
        if not current or current < zot.WRITE_MIN_VERSION:  # not running (the task opens it) or too old
            self.call(self.begin, ready, note)
            return

        def ask() -> None:
            from . import gui_settings

            gui_settings.ZoteroAuthorize(self.root, self, on_done=lambda _granted: self.begin(ready, note),
                                         first_time=True)

        self.call(ask)

    def begin(self, ready: list[str], note: str = "") -> None:
        self.asking_permission = False
        ready = [iid for iid in ready if iid in self.items and self.items[iid]["status"] == "ready"]
        if not ready:
            return
        if self.busy():
            for iid in ready:
                self.set_status(iid, "waiting", "")
            self.say(f"已有任务在下载，这 {len(ready)} 条会在它结束后自动开始。")
            return
        self.start_run(ready)
        self.say(f"开始下载 {len(ready)} 篇。" + note)

    def start_run(self, iids: list[str]) -> None:
        resolve = self.module("resolve")
        path = resolve.write_list([(self.items[i]["doi"], self.items[i]["title"]) for i in iids], "gui")
        if self.driver_log:
            self.driver_log.close()
        self.driver_log = open(common.DRIVER_LOG, "w", encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", LITDL_OUTPUT_ENCODING="utf-8")
        self.driver = subprocess.Popen(
            common.module_command("__main__", "run", "--input", str(path), "--no-window"),
            cwd=str(common.CACHE), stdin=subprocess.DEVNULL, stdout=self.driver_log, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW, env=env)
        self.own_run = True
        self.stop_at = 0.0
        for iid in iids:
            self.set_status(iid, "queued", "")
        self.show_banner()
        self.update_buttons()

    def on_stop(self) -> None:
        if not self.busy():
            return
        if not self.own_run and not ui.ask(
                self.root, "停止下载", "正在运行的任务不是从这个窗口启动的（可能是 AI 助手启动的）。确定要停止它吗？",
                yes="停止", kind="warning"):
            return
        common.STOP_FLAG.write_text(common.now_iso(), encoding="utf-8")
        self.stop_at = time.monotonic()
        for iid, item in self.items.items():
            if item["status"] == "waiting":
                self.set_status(iid, "ready", "")
        self.say("正在停止：当前这篇会中止并保留为“待下载”，通常几秒，最长约一分半…")
        self.stop_button.configure(state="disabled")

    def on_skip(self) -> None:
        self.work(lambda: self.post("skipped", self.module("engine").cancel_current("skip")))

    def on_skipped_message(self, doi: str) -> None:
        self.say(f"已请求跳过 {doi}，几秒内生效。" if doi else "现在没有正在下载的文献。")

    def on_retry(self) -> None:
        again = [iid for iid, item in self.items.items() if item["status"] in RETRYABLE and item["doi"]]
        if not again:
            self.say("没有可重试的条目（失败、超时、未获取到 PDF、验证/登录未完成 这几类可以重试）。")
            return
        for iid in again:
            self.set_status(iid, "ready", "")
        self.on_start()

    def on_show_browser(self) -> None:
        if common.broker_alive():
            common.RAISE_FLAG.write_text(common.now_iso(), encoding="utf-8")
            self.say("已请求把下载浏览器切到最前。")
        else:
            self.say("下载浏览器现在没有运行。")

    def on_report(self) -> None:
        pointer = common.read_json(common.CURRENT_RUN, {}) or {}
        report = Path(pointer.get("run_dir", "")) / "state" / "report.md" if pointer.get("run_dir") else None
        if report and report.exists():
            os.startfile(str(report))
        else:
            self.say("还没有报告：任务结束后才会生成。")

    def on_export(self) -> None:
        items = [item for item in self.items.values() if item["status"] in EXPORTED]
        if not items:
            self.say("列表里没有未下载成功的条目，不用导出。")
            return
        desktop = Path.home() / "Desktop"
        path = filedialog.asksaveasfilename(
            parent=self.root, title="导出未下载成功的文献", defaultextension=".txt",
            filetypes=[("文本文件", "*.txt")], initialdir=str(desktop if desktop.is_dir() else Path.home()),
            initialfile=f"未下载成功的文献-{time.strftime('%Y%m%d')}.txt")
        if not path:
            return
        try:  # UTF-8 with BOM and Windows line ends: opens correctly in Notepad on every Windows version
            Path(path).write_text(export_text(items, time.strftime("%Y-%m-%d %H:%M")), encoding="utf-8-sig")
        except OSError as exc:
            self.say(f"导出失败：{exc}")
            return
        self.say(f"已导出 {len(items)} 篇到 {path}")

    def update_buttons(self) -> None:
        busy = self.busy()
        self.stop_button.configure(state="normal" if busy and not self.stop_at else "disabled")
        self.skip_button.configure(state="normal" if self.running else "disabled")

    # ------------------------------------------------------------------ monitor
    def monitor_loop(self) -> None:
        zot = self.module("zotero")
        token = None
        records_mtime = None
        log_offset = 0
        log_rest = b""
        follow_until = 0.0
        zotero_ok = None
        zotero_checked = 0.0
        while not self.closing:
            snap: dict = {}
            try:
                running = common.FileLock(common.DRIVER_LOCK).held_by_other()
                alive = common.broker_alive()
                snap.update(running=running, broker_alive=alive, component=common.component_activity(),
                            broker=(common.read_json(common.BROKER_STATE, {}) or {}) if alive else {})
                if running:
                    follow_until = time.monotonic() + 8
                pointer = common.followed_run(running)
                if time.monotonic() < follow_until and pointer.get("run_dir"):
                    state_dir = Path(pointer["run_dir"]) / "state"
                    if pointer.get("token") != token:
                        token = pointer.get("token")
                        records_mtime, log_offset, log_rest = None, int(pointer.get("log_offset") or 0), b""
                        snap["new_run"] = Path(pointer["run_dir"]).name
                        snap["input"] = (common.read_json(state_dir / "task.json", {}) or {}).get("input", "")
                    records_path = state_dir / "records.json"
                    if records_path.exists():
                        mtime = records_path.stat().st_mtime_ns
                        if mtime != records_mtime:
                            records_mtime = mtime
                            snap["records"] = common.read_json(records_path, []) or []
                    log_path = state_dir / "run.log"
                    if log_path.exists() and log_path.stat().st_size > log_offset:
                        with log_path.open("rb") as stream:
                            stream.seek(log_offset)
                            chunk = stream.read()
                        log_offset += len(chunk)
                        *lines, log_rest = (log_rest + chunk).split(b"\n")
                        snap["log"] = [line.decode("utf-8", errors="replace").rstrip("\r") for line in lines]
                if common.GUI_INBOX.is_dir():  # items handed over by `litdl gui <DOI 或题目>`
                    for drop in sorted(common.GUI_INBOX.glob("*.txt")):
                        text = drop.read_text(encoding="utf-8-sig", errors="replace")
                        drop.unlink(missing_ok=True)
                        self.post("inbox", text.replace("#start\n", "", 1), text.startswith("#start"))
                if time.monotonic() - zotero_checked > 5:
                    zotero_checked = time.monotonic()
                    zotero_ok = zot.ping()
                snap["zotero"] = zotero_ok
            except Exception as exc:
                snap["error"] = f"{type(exc).__name__}: {exc}"
            self.post("snapshot", snap)
            time.sleep(1.0)

    def record_status(self, rec: dict, snap: dict) -> tuple[str, str]:
        result = rec.get("result", "pending")
        if result != "pending":
            return result, rec.get("message", "")
        if not snap.get("running"):
            return "ready", ""
        broker = snap.get("broker") or {}
        current, human = broker.get("current") or {}, broker.get("human") or {}
        doi = str(rec.get("doi", "")).casefold()
        if str(current.get("doi", "")).casefold() == doi:
            if str(human.get("doi", "")).casefold() == doi and human.get("kind") in ("challenge", "login"):
                return "human", ("请在浏览器里完成人机验证" if human["kind"] == "challenge" else "请在浏览器里登录学校账号")
            return "downloading", f"已用 {int(time.time() - float(current.get('since_ts') or time.time()))} 秒"
        stage = rec.get("stage", "")
        if stage in ("downloaded", "import_submitted", "stored"):
            return "importing", "PDF 已下载，正在保存"
        if stage == "downloading":
            return "downloading", ""
        return "queued", ""

    def on_snapshot_message(self, snap: dict) -> None:
        if "running" not in snap:  # the monitor could not read the state this second
            return
        was_running = self.running
        self.running = bool(snap.get("running"))
        self.last_snapshot = snap
        if snap.get("new_run"):
            self.own_run = str(snap.get("input", "")).startswith(str(common.LIST_DIR / "gui-"))
            self.dismissed.clear()
            self.append_log([f"──────── {snap['new_run']} ────────"])
            if not self.own_run and self.running:
                self.say("有一个不是从这个窗口启动的下载任务在运行（例如 AI 助手启动的），它的进度也显示在列表里。")
        if "records" in snap:
            self.run_records = snap["records"]
        if snap.get("log"):
            self.append_log(snap["log"])
        if self.run_records and (self.running or was_running):
            self.apply_records(snap)
        if was_running and not self.running:
            self.run_finished()
        if not self.busy():
            waiting = [iid for iid, item in self.items.items() if item["status"] == "waiting"]
            if waiting:
                self.start_run(waiting)
        if self.auto_start_at:  # handed over with --start: begin once the title look-ups are done
            resolving = any(item["status"] == "resolving" for item in self.items.values())
            if not resolving or time.monotonic() - self.auto_start_at > 90:
                self.auto_start_at = 0.0
                self.on_start()
        if self.driver is not None and self.driver.poll() is not None and not self.running:
            self.driver_exited()
        if self.stop_at and self.busy() and time.monotonic() - self.stop_at > 110 and self.own_run and self.driver:
            self.driver.terminate()  # the browser was in a step that cannot be interrupted
        self.update_banner(snap)
        self.update_status_bar(snap)
        self.update_buttons()

    def apply_records(self, snap: dict) -> None:
        for rec in self.run_records:
            key = str(rec.get("doi", "")).casefold()
            iid = self.by_doi.get(key)
            if iid is None or iid not in self.items:
                # Rows are added only for a task started elsewhere (an AI assistant). A paper of this window's own
                # task that is not in the list was removed by the user, so it stays removed.
                if not snap.get("running") or self.own_run or key in self.dismissed:
                    continue
                iid = self.new_item(doi=rec.get("doi", ""), title=rec.get("title", ""), year=rec.get("year", ""),
                                    publisher=rec.get("publisher", ""), pub_key=rec.get("publisher_key", ""),
                                    external=True)
                if not rec.get("title") and len(self.run_records) <= 60:  # show what the paper is
                    self.limited(self.title_worker, iid, rec.get("doi", ""))
            item = self.items[iid]
            status, message = self.record_status(rec, snap)
            link = (rec.get("zotero") or {}).get("item_link", "") or (rec.get("library") or {}).get("file", "")
            if link:
                item["link"] = link
            native = (rec.get("zotero") or {}).get("native_title") or (rec.get("zotero") or {}).get("title")
            if native and not item["title"]:
                item["title"] = native
            if rec.get("publisher") and not item["publisher"]:
                item["publisher"], item["pub_key"] = rec["publisher"], rec.get("publisher_key", "")
            if status == "stored_unrecognized":
                message = ("PDF 已存入 Zotero，Zotero 还在识别题录（通常一两分钟，任务结束前会再核对）"
                           if snap.get("running") else
                           "PDF 已存入 Zotero，但题录还没识别出来。双击定位；Zotero 稍后可能自己补上，也可手动补全")
            elif status in DONE | RETRYABLE:
                message = self.shorten(message)
            if item["status"] != status or item["message"] != message:
                item["status"], item["message"] = status, message
                self.refresh(iid)
                self.schedule_save()
                if status == "downloading" and snap.get("running"):
                    self.tree.see(iid)

    @staticmethod
    def shorten(message: str) -> str:
        cut = message.find("zotero://")
        return message[:cut].rstrip(" （(") if cut > 0 else message

    def run_finished(self) -> None:
        counts: dict[str, int] = {}
        for rec in self.run_records:
            counts[rec.get("result", "pending")] = counts.get(rec.get("result", "pending"), 0) + 1
        again = sum(counts.get(code, 0) for code in RETRYABLE)
        left = counts.pop("pending", 0)
        parts = [f"{label_of(code)} {number}" for code, number in
                 sorted(counts.items(), key=lambda kv: (kv[0] != "completed", -kv[1]))]
        text = f"任务结束：共 {len(self.run_records)} 篇，" + "，".join(parts)
        if left:
            text += f"，未处理 {left}（点“开始下载”继续）"
        if again:
            text += f"。其中 {again} 篇可重试（点“重试未成功的”）"
        self.say(text + "。")
        self.run_records = []
        self.stop_at = 0.0
        try:
            flash = ctypes.windll.user32.FlashWindow
            flash(int(self.root.winfo_toplevel().wm_frame(), 16), True)
        except Exception:
            pass
        if self.own_run and (self.settings.get("gui") or {}).get("close_browser_when_done") \
                and not any(item["status"] == "waiting" for item in self.items.values()):
            subprocess.Popen(common.module_command("__main__", "stop-browser"),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=CREATE_NO_WINDOW)

    def driver_exited(self) -> None:
        code = self.driver.returncode
        self.driver = None
        if self.driver_log:
            self.driver_log.close()
            self.driver_log = None
        if code in (0, 6):
            return
        try:
            lines = common.DRIVER_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        reason = next((line for line in reversed(lines) if "[停止]" in line), "")
        for iid, item in self.items.items():
            if item["status"] in ("queued", "downloading", "human", "importing"):
                self.set_status(iid, "ready", "")
        if code == 3:
            reason = reason or "已有另一个下载任务在运行，等它结束后再点“开始下载”。"
        self.show_banner((reason.strip() or f"下载任务意外结束（代码 {code}），在“更多 → 显示日志”里查看。")
                         + "  处理好后再点“开始下载”。", kind="err", button=False)
        self.append_log(lines[-12:])

    def update_banner(self, snap: dict) -> None:
        human = (snap.get("broker") or {}).get("human") or {}
        if snap.get("running") and human:
            publisher = human.get("publisher", "")
            if human.get("kind") == "challenge":
                text = f"需要你操作：{publisher} 要求人机验证。请到浏览器窗口里点验证（已弹出提示框），完成后自动继续。"
            elif human.get("kind") == "login":
                text = f"需要你操作：{publisher} 要求登录学校账号。请到浏览器窗口里登录，完成后自动继续。"
            else:
                window = ((snap.get("broker") or {}).get("window") or {}).get("title", "")
                text = (f"这篇已经处理了比较久，浏览器停在“{window[:50]}”。需要登录或验证就去浏览器里完成；"
                        "如果学校没订阅，点“跳过当前这篇”。")
            self.show_banner(text)
            self.human_banner = True
        elif self.human_banner:
            self.human_banner = False
            self.show_banner()

    def update_status_bar(self, snap: dict) -> None:
        mode = common.store_mode(self.settings)
        zotero = {True: "已连接", False: "未运行（开始下载时会自动打开）", None: "检查中…"}[snap.get("zotero")]
        if mode == "folder":
            where = f"保存到：{elide(str(common.library_dir(self.settings)))}"
        elif mode == "zotero":
            where = f"Zotero：{zotero}"
        else:
            where = f"文件夹 + Zotero（{zotero}）"
        browser = "下载浏览器：运行中" if snap.get("broker_alive") else "下载浏览器：未启动"
        activity = snap.get("component") or {}
        if activity.get("state") == "downloading" and activity.get("total"):
            browser = f"浏览器组件下载中 {int(activity['done']) * 100 // max(1, int(activity['total']))}%"
        elif activity.get("state") in ("downloading", "verifying", "extracting", "importing"):
            browser = "浏览器组件" + {"verifying": "校验中", "extracting": "解压中", "importing": "导入中"}.get(
                activity["state"], "下载中") + "…"
        self.status_right.configure(text=f"{where}　　{browser}")
        if self.busy() and self.run_records:
            finished = sum(1 for rec in self.run_records if rec.get("result", "pending") != "pending")
            self.progress.configure(maximum=max(1, len(self.run_records)), value=finished)
            self.progress_text.configure(text=f"{finished} / {len(self.run_records)}")
            if not self.progress.winfo_ismapped():
                self.progress.grid(row=0, column=1, sticky="e", padx=(self.px(14), 0))
                self.progress_text.grid(row=0, column=2, sticky="e", padx=(self.px(6), 0))
        elif self.progress.winfo_ismapped():
            self.progress.grid_remove()
            self.progress_text.grid_remove()

    def append_log(self, lines: list[str]) -> None:
        self.log.configure(state="normal")
        for line in lines:
            text = line[11:] if len(line) > 19 and line[4] == "-" and line[10] == "T" else line
            tag = ("warn" if any(k in text for k in ("[需要人工]", "[可能卡住]", "[等待人工]", "[超时]")) else
                   "ok" if ("-> 完成" in text or "-> 已存在" in text) else
                   "err" if ("[停止]" in text or "[错误]" in text) else "")
            self.log.insert("end", text + "\n", (tag,) if tag else ())
        excess = int(self.log.index("end-1c").split(".")[0]) - 600
        if excess > 0:
            self.log.delete("1.0", f"{excess}.0")
        self.log.configure(state="disabled")
        self.log.see("end")

    # ------------------------------------------------------------------ settings helpers
    def apply_setup_worker(self, institution: str) -> None:
        common.ensure_instsci_home(lambda *_args: None)
        self.module("engine").apply_institution(institution)

    def apply_skip_list(self) -> None:
        skipped = common.skipped_publishers()
        for iid, item in self.items.items():
            key = (item.get("pub_key") or "").casefold()
            if item["status"] == "ready" and key and key in skipped:
                self.set_status(iid, "not_subscribed", "已设为未订阅（可在“设置 → 出版社”里改）")
            elif item["status"] == "not_subscribed" and key not in skipped:
                self.set_status(iid, "ready", "")

    # ------------------------------------------------------------------ state
    def schedule_save(self) -> None:
        if self.save_job is None and not self.closing:
            self.save_job = self.root.after(1500, self.save_state)

    def save_state(self) -> None:
        self.save_job = None
        keep = ("raw", "query", "doi", "title", "journal", "year", "publisher", "pub_key", "status", "message",
                "candidates", "link", "external")
        zoomed = self.root.state() == "zoomed"
        common.write_json(common.GUI_STATE, {
            "items": [{k: item[k] for k in keep} for item in self.items.values()],
            "geometry": self.saved_geometry if zoomed and getattr(self, "saved_geometry", "") else self.root.geometry(),
            "zoomed": zoomed, "log_visible": self.log_visible})

    def load_state(self) -> None:
        state = common.read_json(common.GUI_STATE, {}) or {}
        geometry = str(state.get("geometry") or "")
        self.root.update_idletasks()
        if ui.geometry_visible(geometry, self.root):
            try:
                self.root.geometry(geometry)
            except tk.TclError:
                pass
        self.saved_geometry = self.root.geometry()
        self.root.bind("<Configure>", self.remember_geometry, add="+")
        if state.get("zoomed"):
            self.root.after(10, lambda: self.root.state("zoomed"))
        for saved in state.get("items", []):
            if saved.get("status") in ACTIVE:  # the monitor corrects this if a task is still running
                saved["status"], saved["message"] = "ready", ""
            self.new_item(**saved)
        self.restripe()
        if state.get("log_visible"):
            self.toggle_log(True)
        count = len(self.items)
        self.say(f"上次的列表有 {count} 条。" if count else "粘贴 DOI 或题目 → 加入列表 → 开始下载。")
        self.update_status_bar({})

    def remember_geometry(self, event) -> None:
        if event.widget is self.root and self.root.state() == "normal":
            self.saved_geometry = self.root.geometry()

    def on_close(self) -> None:
        if self.busy() and self.own_run:
            answer = ui.message(
                self.root, "关闭窗口", "下载还在进行。关闭窗口后怎么办？",
                detail="后台继续：下载不受影响，下次打开窗口能看到结果。\n停止下载：当前这篇中止并保留为“待下载”。",
                kind="question", buttons=[("后台继续下载", "background"), ("停止下载", "stop"), ("取消", None)],
                default="background")
            if answer is None:
                return
            if answer == "stop":
                common.STOP_FLAG.write_text(common.now_iso(), encoding="utf-8")
        self.closing = True
        if self.save_job is not None:
            self.root.after_cancel(self.save_job)
            self.save_job = None
        try:
            self.save_state()
        finally:
            self.root.destroy()


def main() -> int:
    common.isolate_environment()
    lock = common.FileLock(common.GUI_LOCK)
    if not lock.acquire():  # already open: bring that window forward instead of opening a second one
        hwnd = common.user32.FindWindowW(None, TITLE) or common.user32.FindWindowW("TkTopLevel", None)
        if hwnd:
            common.bring_window_to_front(hwnd)
        return 0
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("litdownloader.window")
    except Exception:
        pass
    root = tk.Tk()
    root.withdraw()  # shown once it has its final size and place (no flicker on small screens)
    app = App(root)
    root.deiconify()
    if "--bench" in sys.argv:  # start-up time check: draw once, report, quit
        root.update()
        print(f"window ready in {int((time.perf_counter() - _T0) * 1000)} ms")
        app.closing = True
        root.destroy()
        lock.release()
        return 0
    try:
        root.mainloop()
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
