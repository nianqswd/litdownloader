"""Settings window (tabs: 基本 / 保存位置 / 网络 / 浏览器组件 / 出版社 / 文件位置 / 关于) and the first-run setup.

Both edit settings.json through the same field groups, so the wizard and the settings never
disagree. Background work (Zotero, Crossref, moving the browser) goes through app.work() and
comes back with app.call().
"""
from __future__ import annotations

import os
import platform
import subprocess
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from . import common, ui

CURRENT_SELECTION = "（Zotero 里当前选中的位置）"
PACE_PRESETS = [
    ("标准：每篇间隔 5–15 秒，每 30 篇休息 3–5 分钟", {"gap": [5, 15], "batch": 30, "rest": [180, 300]}),
    ("保守：每篇间隔 20–40 秒，每 15 篇休息 8–12 分钟", {"gap": [20, 40], "batch": 15, "rest": [480, 720]}),
    ("不间隔（不建议：容易被出版社限制访问）", {"gap": [0, 0], "batch": 0, "rest": [0, 0]}),
]
SKIP_CHOICES = [("3 分钟", 180), ("5 分钟（推荐）", 300), ("10 分钟", 600), ("20 分钟", 1200), ("不自动跳过", 0)]
TERMS = ("1. 只用于下载你所在机构有权访问的文献，登录时用你自己的账号。\n"
         "2. 多数出版社的协议禁止系统性批量下载。请控制数量、保留下载间隔；使用不当造成的后果"
         "（例如学校的 IP 被出版社限制）由使用者自己承担。\n"
         "3. 本工具不会绕过验证码或访问限制，遇到时由你本人在浏览器里完成。")


def open_path(path: Path) -> None:
    """Open a folder in Explorer (a file: show it selected in its folder)."""
    path = Path(path)
    if path.is_file():
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif path.is_dir():
        os.startfile(str(path))
    elif path.parent.is_dir():
        os.startfile(str(path.parent))


def hint(parent: tk.Misc, text: str, px: ui.Scale, wrap: int = 600) -> ttk.Label:
    return ttk.Label(parent, text=ui.wrap_text(text), style="Small.TLabel", wraplength=px(wrap), justify="left")


def section(parent: tk.Misc, title: str, px: ui.Scale, first: bool = False) -> ttk.Label:
    label = ttk.Label(parent, text=title, style="Section.TLabel")
    label.pack(anchor="w", pady=(0 if first else px(16), px(6)))
    return label


# =========================================================================== field groups

class InstitutionField:
    def __init__(self, parent: tk.Misc, app, settings: dict, px: ui.Scale) -> None:
        self.app = app
        section(parent, "学校 / 机构", px, first=True)
        self.value = tk.StringVar(value=str(settings.get("institution") or ""))
        self.box = ttk.Combobox(parent, textvariable=self.value, width=44, values=app.schools)
        self.box.pack(anchor="w", fill="x")
        hint(parent, "填全称，要和出版社登录页上选学校时显示的名字一致（例如“某某大学”）。可以输入几个字再从下拉列表里选。",
             px).pack(anchor="w", pady=(px(4), 0))
        self.box.bind("<KeyRelease>", self.filter)
        app.school_box = self.box  # the list of known schools may arrive after this window opens

    def filter(self, _event=None) -> None:
        typed = self.value.get().strip().casefold()
        self.box.configure(values=[n for n in self.app.schools if typed in n.casefold()] if typed else self.app.schools)

    def get(self) -> str:
        return self.value.get().strip()


class StorageFields:
    MODES = (("folder", "只存到文件夹", "PDF 命名为“作者_年份_题目.pdf”，同时生成 references.bib / .ris / index.csv，"
                                     "EndNote、NoteExpress 等都能导入"),
             ("zotero", "存入 Zotero", "由 Zotero 识别生成条目，不需要账号或密钥；Zotero 要开着"),
             ("both", "两者都要", "文件夹里一份，Zotero 里一份"))

    def __init__(self, parent: tk.Misc, app, settings: dict, px: ui.Scale, owner: tk.Misc, first: bool = False,
                 existing: bool = True) -> None:
        self.app, self.px, self.owner, self.existing = app, px, owner, existing
        section(parent, "下载的文献保存到哪里", px, first=first)
        self.mode = tk.StringVar(value=common.store_mode(settings))
        for value, text, detail in self.MODES:
            ttk.Radiobutton(parent, text=text, value=value, variable=self.mode, command=self.refresh).pack(anchor="w")
            hint(parent, detail, px).pack(anchor="w", padx=(px(22), 0), pady=(0, px(4)))

        self.folder_box = ttk.Frame(parent)
        self.folder_box.pack(anchor="w", fill="x", pady=(px(8), 0))
        ttk.Label(self.folder_box, text="文件夹", style="Strong.TLabel").grid(row=0, column=0, sticky="w")
        self.folder = tk.StringVar(value=str(common.library_dir(settings)))
        self.folder_entry = ttk.Entry(self.folder_box, textvariable=self.folder)
        self.folder_entry.grid(row=1, column=0, sticky="ew", pady=(px(4), 0))
        self.pick = ttk.Button(self.folder_box, text="选择…", command=self.pick_folder)
        self.pick.grid(row=1, column=1, padx=(px(6), 0), pady=(px(4), 0))
        self.open = ttk.Button(self.folder_box, text="打开", command=lambda: open_path(Path(self.folder.get())))
        self.open.grid(row=1, column=2, padx=(px(6), 0), pady=(px(4), 0))
        self.folder_box.columnconfigure(0, weight=1)

        self.zotero_box = ttk.Frame(parent)
        self.zotero_box.pack(anchor="w", fill="x", pady=(px(12), 0))
        ttk.Label(self.zotero_box, text="Zotero 分类", style="Strong.TLabel").grid(row=0, column=0, sticky="w")
        self.collection = tk.StringVar(value=str(settings.get("collection") or "").strip() or CURRENT_SELECTION)
        self.collection_box = ttk.Combobox(self.zotero_box, textvariable=self.collection, values=[CURRENT_SELECTION])
        self.collection_box.grid(row=1, column=0, sticky="ew", pady=(px(4), 0))
        self.check = ttk.Button(self.zotero_box, text="检查 Zotero 连接", command=self.zotero_check)
        self.check.grid(row=1, column=1, padx=(px(6), 0), pady=(px(4), 0))
        self.zotero_box.columnconfigure(0, weight=1)
        hint(self.zotero_box, "默认存到 Zotero 里当前选中的分类；也可以从下拉列表选一个固定的分类，或输入新分类的名字。",
             px).grid(row=2, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        if existing:  # the first-run wizard leaves these at their defaults
            self.build_existing(settings)
        app.work(self.load_collections)
        self.refresh()

    def build_existing(self, settings: dict) -> None:
        """Papers Zotero already has: fill in a missing PDF, put them into the collection; and the permission."""
        px, box = self.px, self.zotero_box
        options = common.zotero_options(settings)
        ttk.Label(box, text="Zotero 里已经有的文献", style="Strong.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(px(14), 0))
        self.fill_pdf = tk.BooleanVar(value=options["fill_pdf"])
        self.add_existing = tk.BooleanVar(value=options["add_to_collection"])
        self.fill_check = ttk.Checkbutton(box, text="条目下没有 PDF 的：下载后把 PDF 补到原有条目下（不新建条目）",
                                          variable=self.fill_pdf)
        self.fill_check.grid(row=4, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        self.add_check = ttk.Checkbutton(box, text="也加进上面的分类（原来所在的分类不变）", variable=self.add_existing)
        self.add_check.grid(row=5, column=0, columnspan=2, sticky="w", pady=(px(2), 0))
        row = ttk.Frame(box)
        row.grid(row=6, column=0, columnspan=2, sticky="w", pady=(px(6), 0))
        self.permission = ttk.Label(row, text="Zotero 修改授权：正在检查…")
        self.permission.pack(side="left")
        self.authorize = ttk.Button(row, text="授权…", command=self.ask_permission)
        self.authorize.pack(side="left", padx=(px(8), 0))
        hint(box, "这两项要 Zotero 10 或更新的版本，并且要 Zotero 允许本工具修改文库：点“授权…”，再在 Zotero 弹出的"
                  "“本地 API 授权”窗口里点“始终允许”（只需一次）。收回授权：Zotero 的“设置 → 高级 → 清除写入授权”。",
             px).grid(row=7, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        self.app.work(self.check_permission)

    def check_permission(self) -> None:
        status, text = self.app.module("engine").zotero_permission()
        self.app.call(self.show_permission, status, text)

    def show_permission(self, status: str, text: str) -> None:
        if not self.permission.winfo_exists():
            return
        colour = {"ok": ui.P["ok"], "none": ui.P["warn"], "old": ui.P["err"]}.get(status, ui.P["muted"])
        self.permission.configure(text=f"Zotero 修改授权：{'✓ ' if status == 'ok' else ''}{text}", foreground=colour)
        self.authorize.configure(text="重新授权…" if status == "ok" else "授权…",
                                 state="disabled" if status == "old" else "normal")

    def ask_permission(self) -> None:
        ZoteroAuthorize(self.owner, self.app, on_done=lambda _granted: self.app.work(self.check_permission))

    def refresh(self) -> None:
        use_folder, use_zotero = self.mode.get() != "zotero", self.mode.get() != "folder"
        for widget in (self.folder_entry, self.pick):
            widget.configure(state="normal" if use_folder else "disabled")
        self.collection_box.configure(state="normal" if use_zotero else "disabled")
        self.check.configure(state="normal" if use_zotero else "disabled")
        if self.existing:
            for widget in (self.fill_check, self.add_check):
                widget.configure(state="normal" if use_zotero else "disabled")

    def pick_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self.owner, title="选择保存 PDF 的文件夹",
                                         initialdir=self.folder.get() or None)
        if chosen:
            self.folder.set(str(Path(chosen)))

    def load_collections(self) -> None:
        zot = self.app.module("zotero")
        if not zot.ping():
            return
        names = sorted({c["data"].get("name", "") for c in zot.Zotero("")._all("/api/users/0/collections?format=json")})
        self.app.call(lambda: self.collection_box.configure(values=[CURRENT_SELECTION] + [n for n in names if n]))

    def collection_value(self) -> str:
        value = self.collection.get().strip()
        return "" if value == CURRENT_SELECTION else value

    def zotero_check(self) -> None:
        ZoteroCheck(self.owner, self.app, self.collection_value())

    def validate(self) -> str:
        if self.mode.get() != "zotero":
            folder = self.folder.get().strip()
            if not folder:
                return "请选择保存 PDF 的文件夹。"
            try:
                Path(folder).expanduser().mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return f"无法使用这个文件夹：{exc}"
        return ""

    def apply(self, settings: dict) -> None:
        settings["store"] = self.mode.get()
        settings["collection"] = self.collection_value()
        if self.existing:
            settings["zotero_fill_pdf"] = bool(self.fill_pdf.get())
            settings["zotero_add_to_collection"] = bool(self.add_existing.get())
        if self.mode.get() != "zotero":
            settings["library_dir"] = str(Path(self.folder.get().strip() or common.DEFAULT_LIBRARY).expanduser())


class ZoteroCheck(ui.Dialog):
    """Connection check: each requirement with a tick, or the exact thing to do."""

    def __init__(self, parent: tk.Misc, app, collection: str) -> None:
        super().__init__(parent, "检查 Zotero 连接")
        self.app, self.collection = app, collection
        px = self.px
        ttk.Label(self.body, text="连接 Zotero 不需要账号或密钥，只要下面几项都通过：").pack(anchor="w")
        holder = tk.Frame(self.body, background=ui.P["surface"], highlightthickness=1,
                          highlightbackground=ui.P["border"])
        holder.pack(fill="both", expand=True, pady=(px(8), 0))
        self.result = ui.text_widget(holder, px, width=60, height=11, highlightthickness=0, cursor="arrow")
        self.result.pack(fill="both", expand=True)
        self.result.tag_configure("ok", foreground=ui.P["ok"], font=(ui.FONT, 10, "bold"))
        self.result.tag_configure("bad", foreground=ui.P["err"], font=(ui.FONT, 10, "bold"))
        self.result.tag_configure("detail", lmargin1=px(22), lmargin2=px(22), spacing3=px(4))
        self.result.tag_configure("dim", foreground=ui.P["muted"], lmargin1=px(22), lmargin2=px(22), spacing3=px(4))
        self.button("关闭", None)
        self.button("打开 Zotero", command=self.open_zotero, side="left")
        self.button("重新检测", command=self.check, default=True)
        self.check()
        self.show(wait=False)

    def render(self, steps) -> None:
        if not self.winfo_exists():
            return
        text = self.result
        text.configure(state="normal")
        text.delete("1.0", "end")
        if steps is None:
            text.insert("end", "正在检测…", ("dim",))
        for step in steps or []:
            text.insert("end", ("✓  " if step["ok"] else "✗  ") + step["name"] + "\n", ("ok" if step["ok"] else "bad",))
            if step["detail"]:
                text.insert("end", step["detail"] + "\n", ("dim",) if step["ok"] else ("detail",))
        if steps and all(step["ok"] for step in steps):
            text.insert("end", "\n都通过了，可以把文献存入 Zotero。", ("ok",))
        text.configure(state="disabled")

    def check(self) -> None:
        self.render(None)
        self.app.work(lambda: self.app.call(self.render, self.app.module("zotero").diagnose(self.collection)))

    def open_zotero(self) -> None:
        exe = self.app.module("zotero").find_zotero_exe()
        if exe is None:
            ui.message(self, "检查 Zotero 连接", "没有找到 Zotero 的安装位置，请手动打开它。", kind="warning")
            return
        common.launch_on_user_desktop([str(exe)], exe.parent)
        self.after(6000, self.check)


class ZoteroAuthorize(ui.Dialog):
    """Ask Zotero to let us change the library. Zotero shows its own dialog and the user answers there;
    this program never answers it. on_done(granted) runs when this window closes."""

    def __init__(self, parent: tk.Misc, app, on_done=None, first_time: bool = False) -> None:
        super().__init__(parent, "允许本工具修改 Zotero 文库")
        self.app, self.on_done, self.first_time, self.granted = app, on_done, first_time, False
        px = self.px
        lead = ("要下载的文献 Zotero 里已经有了、但没有 PDF 时，本工具会把 PDF 补到原有条目下"
                + ("。" if first_time else "；也可以把已有的文献加进你选的分类。")
                + "这需要 Zotero 允许本工具修改文库（Zotero 10 起才有这个功能）。")
        ttk.Label(self.body, text=ui.wrap_text(lead), wraplength=px(470), justify="left").pack(anchor="w")
        ttk.Label(self.body, text=ui.wrap_text("点“授权”后，Zotero 会弹出“本地 API 授权”窗口，请在那里点“始终允许”，"
                                               "只需要一次。这个窗口可能被挡在 Zotero 主窗口后面。"),
                  style="Strong.TLabel", wraplength=px(470), justify="left").pack(anchor="w", pady=(px(8), 0))
        hint(self.body, "以后想收回：Zotero 的“设置 → 高级 → 清除写入授权”。不想用这个功能：本工具的“设置 → 保存位置”里"
                        "取消勾选。", px, wrap=470).pack(anchor="w", pady=(px(8), 0))
        self.status = ttk.Label(self.body, text="", wraplength=px(470), justify="left")
        self.status.pack(anchor="w", pady=(px(10), 0))
        self.later = self.button("以后再说" if first_time else "关闭", command=self.finish)
        self.go = self.button("授权", command=self.ask, default=True)
        self.show(wait=False)

    def ask(self) -> None:
        self.go.configure(state="disabled")
        self.status.configure(text="请切换到 Zotero，在“本地 API 授权”窗口里点“始终允许”…", foreground=ui.P["accent"])
        self.app.work(self.wait_for_answer)

    def wait_for_answer(self) -> None:
        granted, message = self.app.module("engine").request_zotero_permission()  # keeps the key itself
        self.app.call(self.answered, granted, message)

    def answered(self, granted: bool, message: str) -> None:
        if not self.winfo_exists():
            return
        self.granted = granted
        self.status.configure(text=("✓ " if granted else "") + message, foreground=ui.P["ok" if granted else "err"])
        if granted:
            self.later.configure(text="完成")
            self.after(1500, self.finish)
        else:
            self.go.configure(state="normal", text="再试一次")

    def cancel(self) -> None:
        self.finish()

    def finish(self) -> None:
        if not self.winfo_exists():
            return
        if self.first_time and not self.granted and not common.zotero_write_state():
            common.save_zotero_write_state({"declined_at": common.now_iso()})  # “以后再说”: not at every start
        callback = self.on_done
        self.close(self.granted)
        if callback is not None:
            callback(self.granted)


# =========================================================================== settings window

class SettingsWindow(ui.Dialog):
    TABS = (("basic", "基本"), ("storage", "保存位置"), ("network", "网络"), ("component", "浏览器组件"),
            ("publishers", "出版社"), ("places", "文件位置"), ("about", "关于"))

    def __init__(self, app, tab: str = "basic") -> None:
        super().__init__(app.root, "设置", resizable=True)
        self.app = app
        px = self.px
        self.settings = settings = common.load_settings()
        self.body.configure(padding=(px(14), px(12), px(14), 0))
        self.notebook = ttk.Notebook(self.body)
        self.notebook.pack(fill="both", expand=True)
        self.pages: dict[str, ttk.Frame] = {}
        for key, title in self.TABS:
            scroller = ui.Scrollable(self.notebook, padding=(px(18), px(16), px(18), px(16)))
            self.notebook.add(scroller, text=title)
            self.pages[key] = scroller.inner
        self.institution = InstitutionField(self.pages["basic"], app, settings, px)
        self.build_basic(self.pages["basic"], settings)
        self.storage = StorageFields(self.pages["storage"], app, settings, px, owner=self, first=True)
        self.build_network(self.pages["network"], settings)
        self.build_component(self.pages["component"])
        self.build_publishers(self.pages["publishers"], settings)
        self.build_places(self.pages["places"], settings)
        self.build_about(self.pages["about"])
        keys = [key for key, _ in self.TABS]
        self.notebook.select(keys.index(tab) if tab in keys else 0)
        self.button("取消", None)
        self.button("保存", command=self.save, default=True)
        ttk.Label(self.buttons, text="更改在点“保存”后生效；“浏览器组件”页里的操作会立即进行。",
                  style="Small.TLabel").pack(side="left")
        self.bind("<Return>", lambda e: None)  # Enter inside fields must not save by accident
        self.minsize(px(600), px(440))
        self.show(px(760), px(640), wait=False)

    def close(self, value=None) -> None:
        self.app.school_box = None
        self.app.settings_window = None
        super().close(value)

    # ------------------------------------------------------------------ pages
    def build_basic(self, page: ttk.Frame, settings: dict) -> None:
        px = self.px
        section(page, "下载节奏", px)
        current = common.pace()
        self.pace = tk.StringVar(value=next((t for t, v in PACE_PRESETS if v == current), PACE_PRESETS[0][0]))
        ttk.Combobox(page, textvariable=self.pace, state="readonly", width=50,
                     values=[t for t, _ in PACE_PRESETS]).pack(anchor="w")
        hint(page, "间隔越长，越不容易被出版社限制访问。", px).pack(anchor="w", pady=(px(4), 0))

        section(page, "一篇下载太久时", px)
        seconds = common.skip_after(settings)
        label = next((t for t, v in SKIP_CHOICES if v == seconds), f"{seconds // 60} 分钟")
        self.skip = tk.StringVar(value=label)
        row = ttk.Frame(page)
        row.pack(anchor="w")
        ttk.Label(row, text="超过").pack(side="left")
        ttk.Combobox(row, textvariable=self.skip, state="readonly", width=14,
                     values=[t for t, _ in SKIP_CHOICES]).pack(side="left", padx=px(6))
        ttk.Label(row, text="仍未下载成功，就先跳过、继续下一篇").pack(side="left")
        hint(page, "跳过的显示为“超时，已先跳过”，之后可以点“重试未成功的”。等你做人机验证或登录学校账号的时间不算在内。",
             px).pack(anchor="w", pady=(px(4), 0))

        section(page, "下载浏览器", px)
        self.close_browser = tk.BooleanVar(value=bool((settings.get("gui") or {}).get("close_browser_when_done")))
        ttk.Checkbutton(page, text="全部下载完成后自动关闭下载浏览器", variable=self.close_browser).pack(anchor="w")
        hint(page, "不勾选时，浏览器空闲 60 分钟后自动关闭；开着可以保留登录状态，下次下载更快。", px).pack(
            anchor="w", padx=(px(22), 0))

    def build_network(self, page: ttk.Frame, settings: dict) -> None:
        px = self.px
        section(page, "下载浏览器怎样联网（打开出版社和学校的网页）", px, first=True)
        mode, server = common.proxy_setting(settings)
        self.proxy_mode = tk.StringVar(value=mode)
        raw = (settings.get("proxy") or {}) if isinstance(settings.get("proxy"), dict) else {}
        self.proxy_server = tk.StringVar(value=server or str(raw.get("server") or ""))
        details = {
            "system": "和其他软件一样，用 Windows 里设置的代理（开着代理软件时走代理）。直连时出版社页面打不开，可以改成这个。",
            "direct": "不经过任何代理，直接连接出版社和学校。用学校的网络和权限下载时一般选这个：经代理访问出版社"
                      "容易遇到验证过不去、学校登录失败。",
            "custom": "只让下载浏览器走这个代理，例如学校提供的代理或本机代理软件的端口。",
        }
        for value in ("direct", "system", "custom"):
            ttk.Radiobutton(page, text=common.PROXY_LABELS[value] + ("（默认）" if value == "direct" else ""),
                            value=value, variable=self.proxy_mode, command=self.refresh_proxy).pack(anchor="w")
            hint(page, details[value], px).pack(anchor="w", padx=(px(22), 0), pady=(0, px(4)))
        self.proxy_entry = self.server_row(page, self.proxy_server)
        hint(page, "更改后从下一篇开始生效，下载浏览器会自动重启。", px).pack(anchor="w", pady=(px(6), 0))

        section(page, "下载浏览器组件、按题目查 DOI 时怎样联网", px)
        hint(page, "这两件事只下载程序文件、查询文献信息，不访问出版社和学校，走代理通常更快，也不影响学校的权限。",
             px).pack(anchor="w", pady=(0, px(6)))
        data_mode, data_server = common.data_proxy_setting(settings)
        raw = (settings.get("component_proxy") or {}) if isinstance(settings.get("component_proxy"), dict) else {}
        self.data_mode = tk.StringVar(value=data_mode)
        self.data_server = tk.StringVar(value=data_server or str(raw.get("server") or ""))
        data_details = {
            "auto": "Windows 设置了代理就走代理，连不上再直连（上面给下载浏览器指定了代理时也会试它）。",
            "system": "只用 Windows 里设置的代理。",
            "direct": "不经过任何代理。",
            "custom": "用这个代理，例如本机代理软件的端口。",
        }
        for value in ("auto", "system", "direct", "custom"):
            ttk.Radiobutton(page, text=common.DATA_PROXY_LABELS[value] + ("（默认）" if value == "auto" else ""),
                            value=value, variable=self.data_mode, command=self.refresh_proxy).pack(anchor="w")
            hint(page, data_details[value], px).pack(anchor="w", padx=(px(22), 0), pady=(0, px(4)))
        self.data_entry = self.server_row(page, self.data_server)
        self.data_now = hint(page, "", px)
        self.data_now.pack(anchor="w", pady=(px(6), 0))
        self.data_server.trace_add("write", lambda *_a: self.refresh_proxy())
        hint(page, f"Windows 当前的代理设置：{system_proxy_text()}", px).pack(anchor="w", pady=(px(2), 0))

        section(page, "测试连接", px)
        row = ttk.Frame(page)
        row.pack(anchor="w", fill="x")
        ttk.Button(row, text="测试", command=self.test_network).pack(side="left", anchor="n")
        self.network_result = ttk.Label(row, text="按上面选的方式访问 Crossref、doi.org 和浏览器组件的下载站，并测下载速度",
                                        style="Muted.TLabel", wraplength=px(500), justify="left")
        self.network_result.pack(side="left", padx=(px(10), 0))
        self.refresh_proxy()

    def server_row(self, page: ttk.Frame, variable: tk.StringVar) -> ttk.Entry:
        px = self.px
        row = ttk.Frame(page)
        row.pack(anchor="w", fill="x", padx=(px(22), 0))
        ttk.Label(row, text="代理地址").pack(side="left")
        entry = ttk.Entry(row, textvariable=variable, width=34)
        entry.pack(side="left", padx=(px(8), 0))
        ttk.Label(row, text="例如 127.0.0.1:7890", style="Small.TLabel").pack(side="left", padx=(px(8), 0))
        return entry

    def refresh_proxy(self) -> None:
        self.proxy_entry.configure(state="normal" if self.proxy_mode.get() == "custom" else "disabled")
        self.data_entry.configure(state="normal" if self.data_mode.get() == "custom" else "disabled")
        choice = self.chosen_data_proxy()
        if choice["mode"] == "custom" and not choice["server"]:
            text = "现在：代理地址还没填对"
        else:
            routes = common.data_routes({"proxy": self.chosen_proxy()}, choice)
            text = "现在会：" + "，不行再".join(label for _kind, label, _proxy in routes)
        self.data_now.configure(text=ui.wrap_text(text))
        if getattr(self, "component_network", None) is not None:
            self.component_network.configure(text=ui.wrap_text(
                f"下载时的联网方式：{text.removeprefix('现在会：')}（在“网络”页里改）"))

    def chosen_proxy(self) -> dict:
        mode = self.proxy_mode.get()
        if mode == "custom":
            return {"mode": "custom", "server": common.normalize_proxy(self.proxy_server.get())}
        return {"mode": mode}

    def chosen_data_proxy(self) -> dict:
        mode = self.data_mode.get()
        if mode == "custom":
            return {"mode": "custom", "server": common.normalize_proxy(self.data_server.get())}
        return {"mode": mode}

    def data_proxy_arg(self) -> str:
        """The network choice on the 网络 page (saved or not) as a `browser --proxy` value."""
        choice = self.chosen_data_proxy()
        return choice["server"] if choice["mode"] == "custom" else choice["mode"]

    def test_network(self) -> None:
        proxy, choice = self.chosen_proxy(), self.chosen_data_proxy()
        if (proxy["mode"] == "custom" and not proxy["server"]) or (choice["mode"] == "custom" and not choice["server"]):
            self.network_result.configure(text="代理地址无效，应形如 127.0.0.1:7890", style="Err.TLabel")
            return
        self.network_result.configure(text="正在测试…（最多约半分钟）", style="Muted.TLabel")

        def browsing() -> tuple[bool, str]:
            import urllib.request

            opener = common.url_opener({"proxy": proxy})
            results = []
            for name, url in (("Crossref", "https://api.crossref.org/works?rows=0"),
                              ("doi.org", "https://doi.org/10.1038/s41586-020-2649-2")):
                started = time.monotonic()
                try:
                    request = urllib.request.Request(url, method="HEAD" if "doi.org" in url else "GET",
                                                     headers={"User-Agent": "LitDownloader network test"})
                    with opener.open(request, timeout=15):
                        pass
                    results.append((True, f"{name} 正常（{time.monotonic() - started:.1f} 秒）"))
                except Exception as exc:
                    code = getattr(exc, "code", None)
                    if code and int(code) < 500:  # the server answered: the network path works
                        results.append((True, f"{name} 正常（{time.monotonic() - started:.1f} 秒）"))
                    else:
                        reason = getattr(exc, "reason", exc)
                        results.append((False, f"{name} 连不上：{str(reason)[:80]}"))
            return all(r[0] for r in results), "；".join(r[1] for r in results)

        def run() -> None:
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(browsing)
                second = pool.submit(self.app.module("component").probe, choice)
                ok1, text1 = first.result()
                try:
                    probes = second.result()
                except Exception as exc:
                    probes = [(False, f"{type(exc).__name__}: {exc}")]
            lines = [("✓ " if ok1 else "✗ ") + f"下载浏览器（{common.PROXY_LABELS[proxy['mode']]}）：{text1}"]
            lines += [("✓ " if ok else "✗ ") + f"组件和查 DOI，{text}" for ok, text in probes]
            ok = ok1 and any(ok for ok, _text in probes)
            self.app.call(lambda: self.winfo_exists() and self.network_result.configure(
                text=ui.wrap_text("\n".join(lines)), style="Ok.TLabel" if ok else "Err.TLabel"))

        self.app.work(run)

    def build_publishers(self, page: ttk.Frame, settings: dict) -> None:
        px = self.px
        section(page, "学校没有订阅的出版社", px, first=True)
        hint(page, "勾选后，这些出版社的文献会直接标记为“未订阅（跳过）”，不再打开浏览器尝试。以后订阅了取消勾选即可。",
             px).pack(anchor="w", pady=(0, px(10)))
        grid = ttk.Frame(page)
        grid.pack(anchor="w", fill="x")
        self.checks: dict[str, tk.BooleanVar] = {}
        skipped = {str(v).casefold() for v in settings.get("skip_publishers", [])}
        if not self.app.publishers:
            ttk.Label(grid, text="出版社列表还在加载，请稍后重新打开设置。", style="Muted.TLabel").grid(row=0, column=0)
        columns = 3
        for index, (key, name) in enumerate(self.app.publishers):
            self.checks[key] = tk.BooleanVar(value=key.casefold() in skipped)
            ttk.Checkbutton(grid, text=name, variable=self.checks[key]).grid(
                row=index // columns, column=index % columns, sticky="w", padx=(0, px(24)), pady=px(2))

    def build_places(self, page: ttk.Frame, settings: dict) -> None:
        px = self.px
        section(page, "程序把东西放在哪里", px, first=True)
        hint(page, "点“打开”在资源管理器里查看。路径可以选中复制。", px).pack(anchor="w", pady=(0, px(8)))
        self.place_values: list[tk.StringVar] = []  # Tk forgets a variable once Python drops it
        for name, path, what in common.locations(settings):
            box = ttk.Frame(page)
            box.pack(fill="x", pady=(px(6), px(6)))
            box.columnconfigure(0, weight=1)
            ttk.Label(box, text=name, style="Strong.TLabel").grid(row=0, column=0, sticky="w")
            value = tk.StringVar(value=str(path))
            self.place_values.append(value)
            entry = ttk.Entry(box, textvariable=value, state="readonly")
            entry.grid(row=1, column=0, sticky="ew", pady=(px(3), 0))
            ttk.Button(box, text="打开", command=lambda p=path: open_path(p)).grid(
                row=1, column=1, padx=(px(6), 0), pady=(px(3), 0))
            if name == "浏览器组件":
                self.places_browser_value = value
                what += "。下载、导入、更改位置在“浏览器组件”页"
            hint(box, what, px).grid(row=2, column=0, columnspan=3, sticky="w", pady=(px(2), 0))

    # ------------------------------------------------------------------ browser component page
    def build_component(self, page: ttk.Frame) -> None:
        px = self.px
        section(page, "浏览器组件", px, first=True)
        hint(page, "下载文献用的浏览器（CloakBrowser，基于 Chromium，约 540 MB）。第一次下载文献时会自动下载，"
                   "也可以现在就下载；中断了下次会从中断处继续。", px).pack(anchor="w", pady=(0, px(8)))
        self.component_state = ttk.Label(page, text="正在检查…", style="Strong.TLabel", wraplength=px(600), justify="left")
        self.component_state.pack(anchor="w")
        self.component_bar = ttk.Progressbar(page, orient="horizontal", mode="determinate", maximum=1000)
        self.component_detail = ttk.Label(page, text="", style="Muted.TLabel", wraplength=px(600), justify="left")
        self.component_detail.pack(anchor="w", pady=(px(2), 0))
        row = ttk.Frame(page)
        row.pack(anchor="w", pady=(px(8), 0))
        self.component_row = row
        self.component_download = ttk.Button(row, text="现在下载", command=self.component_start_download)
        self.component_download.pack(side="left")
        self.component_stop = ttk.Button(row, text="停止", command=self.component_stop_download, style="Stop.TButton")
        self.component_stop.pack(side="left", padx=(px(8), 0))
        self.component_import = ttk.Button(row, text="导入…", command=self.component_start_import)
        self.component_import.pack(side="left", padx=(px(8), 0))
        self.component_network = hint(page, "", px)
        self.component_network.pack(anchor="w", pady=(px(8), 0))

        section(page, "位置", px)
        box = ttk.Frame(page)
        box.pack(fill="x")
        box.columnconfigure(0, weight=1)
        self.browser_value = tk.StringVar(value=str(common.browser_dir()))
        ttk.Entry(box, textvariable=self.browser_value, state="readonly").grid(row=0, column=0, sticky="ew")
        ttk.Button(box, text="更改…", command=self.change_browser).grid(row=0, column=1, padx=(px(6), 0))
        ttk.Button(box, text="打开", command=lambda: open_path(Path(self.browser_value.get()))).grid(
            row=0, column=2, padx=(px(6), 0))
        self.browser_status = hint(page, "想放到空间更大的磁盘上，点“更改…”；已下载的会一起移过去。", px)
        self.browser_status.pack(anchor="w", pady=(px(3), 0))

        section(page, "网络不好时：在别处下载好再导入", px)
        self.import_steps = hint(page, "", px)
        self.import_steps.pack(anchor="w")
        links = ttk.Frame(page)
        links.pack(anchor="w", pady=(px(6), 0))
        self.release_url = ""
        ttk.Button(links, text="打开下载页", command=lambda: self.release_url and os.startfile(self.release_url)).pack(
            side="left")
        copied = ttk.Label(links, text="", style="Ok.TLabel")

        def copy_url() -> None:
            if self.release_url:
                self.clipboard_clear()
                self.clipboard_append(self.release_url)
                copied.configure(text="已复制")

        ttk.Button(links, text="复制下载页地址", command=copy_url).pack(side="left", padx=(px(8), 0))
        copied.pack(side="left", padx=(px(10), 0))
        self.component_was_active = False
        self.component_info = {"installed": None}
        self.refresh_proxy()
        self.app.work(self.measure_component)
        self.after(300, self.poll_component)

    def measure_component(self) -> None:
        component = self.app.module("component")
        folder = common.browser_dir()
        info = {"installed": component.installed(folder), "describe": component.describe(folder),
                "version": component.version(), "archive": component.archive_name(),
                "page": component.release_page(), "size": 0}
        if info["installed"]:
            info["size"] = common.dir_size(component.target_dir(folder))
        self.app.call(self.show_component, info)

    def show_component(self, info: dict) -> None:
        if not self.winfo_exists():
            return
        self.component_info = info
        self.release_url = info["page"]
        self.import_steps.configure(text=ui.wrap_text(
            f"1. 在网络好的地方（另一台电脑、换个网络）打开下载页，下载 {info['archive']}，约 540 MB。"
            "这台电脑完全不能上网时，把同一页上的 SHA256SUMS 和 SHA256SUMS.sig 两个小文件也下载下来，"
            "和压缩包放在同一个文件夹里，用来确认文件是官方的、没有损坏。\n"
            "2. 点上面的“导入…”，选这个压缩包。\n"
            f"也可以导入另一台电脑上本程序已经下载好的浏览器组件文件夹（chromium-{info['version']}）。"))
        self.browser_value.set(str(common.browser_dir()))
        self.update_component(common.component_activity())

    def update_component(self, activity: dict) -> None:
        component = self.app.module("component")
        active = activity.get("state") in component.ACTIVE
        info = self.component_info
        if active:
            action = "导入" if activity.get("action") == "import" else "下载"
            state = activity.get("state")
            self.component_state.configure(text=f"正在{action}浏览器组件…", style="Strong.TLabel")
            self.component_detail.configure(text=ui.wrap_text(component.progress_text(activity)),
                                            style="Err.TLabel" if activity.get("slow") else "Muted.TLabel")
            if not self.component_bar.winfo_ismapped():
                self.component_bar.pack(anchor="w", fill="x", pady=(self.px(6), 0), before=self.component_detail)
            if state == "downloading" and activity.get("total"):
                self.component_bar.configure(mode="determinate",
                                             value=1000 * int(activity["done"]) // max(1, int(activity["total"])))
            else:
                self.component_bar.configure(mode="indeterminate")
                self.component_bar.step(25)
        else:
            if self.component_bar.winfo_ismapped():
                self.component_bar.pack_forget()
            if info.get("installed"):
                size = info.get("size") or 0
                self.component_state.configure(text=f"✓ 已就绪：版本 {info['version']}" +
                                               (f"，占用 {size / 1048576:.0f} MB" if size else ""), style="Ok.TLabel")
            elif info.get("installed") is False:
                self.component_state.configure(text=info["describe"], style="Strong.TLabel")
            last = common.read_json(common.COMPONENT_STATE, {}) or {}
            if last.get("state") in ("failed", "stopped") and not info.get("installed"):
                self.component_detail.configure(text=ui.wrap_text(str(last.get("message") or "")),
                                                style="Err.TLabel" if last["state"] == "failed" else "Muted.TLabel")
            elif info.get("installed") is False:
                self.component_detail.configure(text="第一次下载文献时会自动下载，也可以点“现在下载”。", style="Muted.TLabel")
            else:
                self.component_detail.configure(text="")
        ready = info.get("installed") is False and not active
        self.component_download.configure(state="normal" if ready else "disabled")
        self.component_import.configure(state="normal" if ready else "disabled")
        self.component_stop.configure(state="normal" if active and activity.get("state") == "downloading" else "disabled")

    def poll_component(self) -> None:
        if not self.winfo_exists():
            return
        activity = common.component_activity()
        active = activity.get("state") in ("downloading", "verifying", "extracting", "importing")
        if active or self.component_was_active:
            self.update_component(activity)
        if self.component_was_active and not active:
            self.app.work(self.measure_component)  # finished, failed or stopped: show the new state
        self.component_was_active = active
        self.after(700, self.poll_component)

    def component_start_download(self) -> None:
        choice = self.chosen_data_proxy()
        if choice["mode"] == "custom" and not choice["server"]:
            self.notebook.select(2)
            ui.message(self, "浏览器组件", "“网络”页里给浏览器组件填的代理地址无效。", kind="warning")
            return
        start_component_task("download", "--proxy", self.data_proxy_arg())
        self.component_state.configure(text="正在开始下载…", style="Strong.TLabel")
        self.component_was_active = True

    def component_stop_download(self) -> None:
        common.COMPONENT_STOP.write_text(common.now_iso(), encoding="utf-8")
        self.component_stop.configure(state="disabled")
        self.component_detail.configure(text="正在停止…", style="Muted.TLabel")

    def component_start_import(self) -> None:
        archive = self.component_info.get("archive") or "cloakbrowser-windows-x64.zip"
        kind = ui.message(self, "导入浏览器组件", "要导入哪一种？",
                          detail=f"压缩包：从下载页下载的 {archive}，导入时会校验它是官方的文件。\n"
                                 "文件夹：另一台电脑上本程序已经下载好的浏览器组件（chromium-…）。",
                          buttons=[("选择压缩包…", "zip"), ("选择文件夹…", "dir"), ("取消", None)], default="zip",
                          kind="question")
        if kind == "zip":
            chosen = filedialog.askopenfilename(parent=self, title=f"选择 {archive}",
                                                filetypes=[("浏览器组件压缩包", "*.zip"), ("所有文件", "*.*")])
        elif kind == "dir":
            chosen = filedialog.askdirectory(parent=self, title="选择浏览器组件文件夹（chromium-… 或包含它的文件夹）")
            if chosen and not ui.ask(self, "导入浏览器组件", "文件夹里的程序没办法校验是不是官方的。",
                                     detail="请只导入你信任的来源，例如你自己另一台电脑上本程序下载好的浏览器组件。",
                                     yes="导入", kind="warning"):
                return
        else:
            return
        if not chosen:
            return
        start_component_task("import", str(Path(chosen)), "--proxy", self.data_proxy_arg())
        self.component_state.configure(text="正在开始导入…", style="Strong.TLabel")
        self.component_was_active = True

    def change_browser(self) -> None:
        if common.component_activity():
            ui.message(self, "浏览器组件位置", "浏览器组件正在下载或导入，请等它结束（或停止它）后再更改。", kind="warning")
            return
        chosen = filedialog.askdirectory(parent=self, title="选择存放浏览器组件的文件夹（约 540 MB）",
                                         initialdir=str(common.browser_dir().parent))
        if not chosen:
            return
        target = Path(chosen)
        if target.name.casefold() != "browser" and any(target.iterdir()):
            target = target / "LitDownloader-browser"  # never mix the component into a folder with other files
        problem = common.browser_dir_problem(target)
        if problem:
            ui.message(self, "浏览器组件位置", "不能放在这里。", detail=problem, kind="warning")
            return
        moving = common.browser_installed()
        if not ui.ask(self, "浏览器组件位置", f"把浏览器组件放到：\n{target}",
                      detail=("已下载的浏览器组件（约 540 MB）会移动过去，需要一点时间；下载浏览器如果开着会先关闭。"
                              if moving else "以后会下载到这里。"), yes="更改"):
            return
        self.browser_status.configure(text="正在更改…（移动约 540 MB，请稍候）", style="Small.TLabel")

        def run() -> None:
            problem = self.app.module("engine").change_browser_dir(target, log=lambda *_a: None)
            self.app.call(self.browser_changed, problem)

        self.app.work(run)

    def browser_changed(self, problem: str) -> None:
        if not self.winfo_exists():
            return
        if problem:
            ui.message(self, "浏览器组件位置", "没有更改。", detail=problem, kind="warning")
        self.browser_value.set(str(common.browser_dir()))
        self.places_browser_value.set(str(common.browser_dir()))
        self.browser_status.configure(text=ui.wrap_text("想放到空间更大的磁盘上，点“更改…”；已下载的会一起移过去。"))
        self.app.work(self.measure_component)

    def build_about(self, page: ttk.Frame) -> None:
        px = self.px
        ttk.Label(page, text="文献下载工具  LitDownloader", style="Title.TLabel").pack(anchor="w")
        ttk.Label(page, text=f"版本 {common.VERSION}", style="Section.TLabel").pack(anchor="w", pady=(px(2), 0))
        hint(page, "用你所在机构的订阅权限下载文献，保存到文件夹或 Zotero。本工具以 MIT 许可证发布；"
                   "下载核心来自 InstSci（MIT），浏览器由 CloakBrowser 提供，第三方组件的许可证见程序文件夹里的 licenses。",
             px, wrap=600).pack(anchor="w", pady=(px(6), px(8)))
        row = ttk.Frame(page)
        row.pack(anchor="w", pady=(0, px(6)))
        copied = ttk.Label(row, text="", style="Ok.TLabel")

        def copy_info() -> None:
            self.clipboard_clear()
            self.clipboard_append(version_info())
            copied.configure(text="已复制，反馈问题时一起发给开发者")

        ttk.Button(row, text="复制版本信息", command=copy_info).pack(side="left")
        ttk.Button(row, text="帮助", command=lambda: self.app.open_help("start")).pack(side="left", padx=(px(8), 0))
        copied.pack(side="left", padx=(px(10), 0))
        section(page, "更新记录", px)
        holder = tk.Frame(page, background=ui.P["surface"], highlightthickness=1, highlightbackground=ui.P["border"])
        holder.pack(fill="both", expand=True)
        text = ui.text_widget(holder, px, height=16, highlightthickness=0, padx=px(14), pady=px(10), cursor="arrow")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        ui.setup_markdown_tags(text, px)
        try:
            notes = (common.ASSETS / "CHANGELOG.md").read_text(encoding="utf-8")
        except OSError:
            notes = "（没有找到更新记录）"
        lines = notes.splitlines()
        if lines and lines[0].startswith("# "):  # the window already has a title
            lines = lines[1:]
        ui.render_markdown(text, "\n".join(lines).strip())

    # ------------------------------------------------------------------ save
    def save(self) -> None:
        institution = self.institution.get()
        if not institution:
            self.notebook.select(0)
            ui.message(self, "设置", "请先填写学校 / 机构名称。", kind="warning")
            return
        problem = self.storage.validate()
        if problem:
            self.notebook.select(1)
            ui.message(self, "设置", problem, kind="warning")
            return
        proxy, data_proxy = self.chosen_proxy(), self.chosen_data_proxy()
        if (proxy["mode"] == "custom" and not proxy["server"]) or (data_proxy["mode"] == "custom"
                                                                   and not data_proxy["server"]):
            self.notebook.select(2)
            ui.message(self, "设置", "代理地址无效。", detail="应形如 127.0.0.1:7890 或 http://127.0.0.1:7890。",
                       kind="warning")
            return
        saved = common.load_settings()
        before = (common.proxy_label(saved), common.store_mode(saved), str(common.library_dir(saved)))
        saved["institution"] = institution
        self.storage.apply(saved)
        saved["pace"] = dict(next((v for t, v in PACE_PRESETS if t == self.pace.get()), common.DEFAULT_PACE))
        saved["skip_after"] = next((v for t, v in SKIP_CHOICES if t == self.skip.get()), common.skip_after(saved))
        saved["proxy"] = proxy
        saved["component_proxy"] = data_proxy
        if self.checks:
            saved["skip_publishers"] = [key for key, var in self.checks.items() if var.get()]
        saved.setdefault("gui", {})["close_browser_when_done"] = self.close_browser.get()
        saved["setup_done"] = bool(saved.get("accepted_terms"))
        common.save_settings(saved)
        common.apply_proxy_env(saved)
        self.close(True)
        after = (common.proxy_label(saved), common.store_mode(saved), str(common.library_dir(saved)))
        self.app.settings_saved(saved, institution, changed=before != after)


def start_component_task(*args: str) -> None:
    """Run `litdl browser <args>` in the background (download / import); it keeps going when the
    window closes. Progress comes back through common.COMPONENT_STATE, output goes to COMPONENT_LOG."""
    common.COMPONENT_STATE.unlink(missing_ok=True)  # the window must not show the last attempt's end
    with open(common.COMPONENT_LOG, "w", encoding="utf-8") as log:
        subprocess.Popen(common.module_command("__main__", "browser", *args), cwd=str(common.CACHE),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         env=dict(os.environ, PYTHONUTF8="1", LITDL_OUTPUT_ENCODING="utf-8"))


def system_proxy_text() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            def value(name: str, default=None):
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except OSError:
                    return default

            parts = []
            if value("AutoConfigURL"):
                parts.append("使用自动配置脚本")
            if value("ProxyEnable", 0) and value("ProxyServer"):
                parts.append(f"代理服务器 {value('ProxyServer')}（已开启）")
            return "，".join(parts) or "没有设置代理（直连）"
    except OSError:
        return "无法读取"


def version_info() -> str:
    settings = common.load_settings()
    return "\n".join([
        f"文献下载工具 LitDownloader {common.VERSION}",
        f"Windows {platform.release()}（{platform.version()}），Python {platform.python_version()}",
        f"安装方式：{'安装包' if common.program_dir() else 'pip'}",
        f"保存方式：{common.store_mode(settings)}；网络：{common.proxy_label(settings)}；"
        f"组件和查 DOI：{common.data_proxy_label(settings)}；超时跳过：{common.skip_after(settings) // 60} 分钟",
        f"浏览器组件：{'已下载' if common.browser_installed() else '未下载'}；"
        f"会话 {common.session_id()}，桌面 {common.current_desktop()}",
    ])


# =========================================================================== first-run setup

class FirstRun(ui.Dialog):
    def __init__(self, app) -> None:
        super().__init__(app.root, "欢迎使用文献下载工具", resizable=True)
        self.app = app
        px = self.px
        settings = common.load_settings()
        self.body.configure(padding=0)
        scroller = ui.Scrollable(self.body, padding=(px(26), px(20), px(26), px(8)))
        scroller.pack(fill="both", expand=True)
        page = scroller.inner
        ttk.Label(page, text="欢迎使用文献下载工具", style="Title.TLabel").pack(anchor="w")
        hint(page, "先做下面几项设置（以后都可以在“设置”里改），然后就可以粘贴 DOI 或题目开始下载了。", px).pack(
            anchor="w", pady=(px(4), px(14)))
        self.institution = InstitutionField(page, app, settings, px)
        self.storage = StorageFields(page, app, settings, px, owner=self, existing=False)
        section(page, "浏览器组件", px)
        hint(page, "下载文献要用一个专门的浏览器组件（约 540 MB，只下载一次）。现在就在后台下载，第一次下载文献时就不用等了；"
                   "Windows 设置了代理时它会走代理，通常更快。", px).pack(anchor="w")
        self.download_now = tk.BooleanVar(value=True)
        ttk.Checkbutton(page, text="完成设置后在后台下载浏览器组件", variable=self.download_now).pack(
            anchor="w", pady=(px(4), 0))
        hint(page, "网络：下载浏览器默认直接连接出版社和学校，不走系统代理。这些都可以在“设置 → 网络”和“设置 → 浏览器组件”里改。",
             px).pack(anchor="w", pady=(px(8), 0))
        section(page, "使用须知", px)
        box = tk.Frame(page, background=ui.P["info_bg"], highlightthickness=1, highlightbackground=ui.P["info_line"])
        box.pack(fill="x")
        tk.Label(box, text=ui.wrap_text(TERMS), background=ui.P["info_bg"], foreground=ui.P["info_fg"], justify="left",
                 wraplength=px(560), font=(ui.FONT, 10), padx=px(12), pady=px(10)).pack(anchor="w")
        self.accepted = tk.BooleanVar(value=bool(settings.get("accepted_terms")))
        ttk.Checkbutton(page, text="我已了解并同意以上须知", variable=self.accepted).pack(anchor="w", pady=(px(8), 0))
        self.button("以后再说", None)
        self.button("完成", command=self.save, default=True)
        self.bind("<Return>", lambda e: None)
        self.minsize(px(560), px(420))
        self.show(px(680), px(810), wait=False)

    def close(self, value=None) -> None:
        self.app.school_box = None
        self.app.settings_window = None
        super().close(value)

    def save(self) -> None:
        institution = self.institution.get()
        if not institution:
            ui.message(self, "首次设置", "请先填写学校 / 机构名称。", kind="warning")
            return
        problem = self.storage.validate()
        if problem:
            ui.message(self, "首次设置", problem, kind="warning")
            return
        if not self.accepted.get():
            ui.message(self, "首次设置", "请先阅读使用须知并勾选同意。", kind="warning")
            return
        saved = common.load_settings()
        saved["institution"] = institution
        self.storage.apply(saved)
        saved["accepted_terms"] = True
        saved["setup_done"] = True
        common.apply_new_install_defaults(saved)
        common.apply_proxy_env(saved)
        common.save_settings(saved)
        if self.download_now.get():
            component = self.app.module("component")
            self.app.work(lambda: component.installed() or common.component_activity()
                          or start_component_task("download"))
        self.close(True)
        self.app.settings_saved(saved, institution, changed=True, first_run=True)
