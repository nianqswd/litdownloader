"""Help window: quick start (opened by itself after the first-run setup), how to let an AI
assistant use the tool, and common questions. Non-modal, one at a time, F1 opens it."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from . import common, ui

QUICK_START = """# 快速上手

三步就能下载：

1. **粘贴**：把 DOI、DOI 链接、文献题目或整条参考文献粘贴到窗口上方的输入框，一行一篇，可以混着贴。也可以点“导入清单文件…”读 Excel / CSV / TXT 清单。
2. **加入列表**：点“加入列表”（复制后也可以直接点“粘贴并加入”）。题目会自动在 Crossref 上找 DOI；状态是“待选择”的，双击选出正确的那一篇。
3. **开始下载**：点“▶ 开始下载”。

## 下载过程中

- 第一次下载前要先有浏览器组件（约 540 MB，只下载这一次）：首次设置时勾选了就已经在后台下载，否则开始下载时自动下载。进度在日志、状态栏和“设置 → 浏览器组件”里；中断了会从中断处继续。
- 第一次访问某个出版社时，浏览器会打开学校的登录页，请**你本人**登录。登录状态会保存下来，之后一般不用再登。
- 出版社要求人机验证时，浏览器会切到最前并弹出提示，窗口上方也会出现黄色提示条。在浏览器里完成后自动继续。
- 一篇处理太久（默认 5 分钟）会先跳过、继续下一篇，之后可以点“重试未成功的”。等你验证或登录的时间不算在内。
- 关闭窗口时可以选择让下载在后台继续。

## 看结果

- 列表的“状态”列显示每篇的结果。双击“完成”的条目打开 PDF（存入 Zotero 的会在 Zotero 中显示）。
- 右键条目可以复制 DOI、打开文献网页、重新下载等。
- 没下载成功的（失败、超时、不支持的出版社等），点“更多 → 导出未下载成功的文献…”存成 txt 清单，里面有题目、DOI 和链接，可以照着手动下载。
- 文献存到哪里在“设置 → 保存位置”里改；程序所有文件的位置见“设置 → 文件位置”。
- Zotero 里已经有的文献不会重复下载；条目下没有 PDF 的会下载后补上（默认打开），也可以让它加进你选的分类（默认关闭），都在“设置 → 保存位置”里。要 Zotero 10 或更新版本，第一次用时在 Zotero 弹出的窗口里点“始终允许”。

## 小提示

- 保留默认的下载间隔，降低被出版社限制的风险。
- 学校没有订阅的出版社，可以在“设置 → 出版社”里勾选，以后自动跳过。
- 下载浏览器默认直接连接出版社，不走系统代理。你的网络必须经代理才能上外网时，在“设置 → 网络”里改成“跟随系统代理”。
- 下载浏览器组件、按题目查 DOI 默认是“自动”：Windows 设置了代理就走代理（通常更快），连不上再直连。
- 也可以让 AI 助手替你下载，见“让 AI 助手调用”。按 F1 随时打开本帮助。
"""

FAQ = """# 常见问题

### 浏览器一直停在“请稍候…”或 “Are you a robot?”
这是出版社的人机验证，在浏览器里点一下验证即可。浏览器刚启动后的头一两篇比较容易遇到。

### 结果是“学校未订阅该刊”
学校登录成功了，但出版社仍然不给全文，说明这本期刊不在学校的订阅范围内。

### 结果是“超时，已先跳过”
这篇处理了太久仍没下载成功（页面加载慢、登录没有完成，或学校没有权限）。可以点“重试未成功的”再试，或右键“打开文献网页”看看能否在浏览器里打开 PDF。时长在“设置 → 基本”里改。

### 整个出版社学校都没买
在“设置 → 出版社”里勾选它，以后自动跳过。

### Zotero 里显示“待识别”
PDF 已经存进 Zotero，但 Zotero 还没识别出题录。可以在 Zotero 里右键该 PDF →“重新抓取元数据”，或手动补充。

### Zotero 里已有的文献没有补上 PDF / 没有加进分类
看这一行的说明。写着“本工具未获 Zotero 授权”或“授权已被清除”的，到“设置 → 保存位置”点“授权…”，再在 Zotero 弹出的“本地 API 授权”窗口里点“始终允许”。这两项要 Zotero 10 或更新的版本。
加入列表时还要补 PDF 或加进分类的，显示为“待下载”，说明里写着开始后要做什么；点“开始下载”才会去做。

### 中文文献按题目搜不到
题目检索用的是 Crossref，中文期刊大多不在其中，请直接提供 DOI。

### 出版社页面打不开
下载浏览器默认直接连接，不走系统代理。如果你的网络必须经代理（VPN、加速器）才能访问这些网站，在“设置 → 网络”里改成“跟随系统代理”，或选“使用指定的代理”并填地址。改完后下一篇开始生效。

### 浏览器组件下载很慢或下载失败
浏览器组件只下载一次，和打开出版社网页的联网方式是分开的：默认“自动”，Windows 设置了代理就走代理，连不上再直连。
- 在“设置 → 网络”最下面点“测试”，能看到每种方式的下载速度；慢的话把“下载浏览器组件、按题目查 DOI 时怎样联网”改成更快的那种（例如“使用指定的代理”并填代理软件的端口）。
- 在“设置 → 浏览器组件”里可以随时“停止”，再点“现在下载”会从中断处继续。
- 网络实在不好：在别的电脑或别的网络下载好压缩包，再在“设置 → 浏览器组件”里点“导入…”。页面上写了下载地址和步骤；也可以导入另一台电脑上本程序已下载好的组件文件夹。

### 开着代理时验证过不去、学校登录失败
确认“设置 → 网络”里是“不使用代理（直连）”：经代理访问出版社，容易被当成异常访问。

### 下载的文件、日志在哪里
“设置 → 文件位置”列出了所有位置，每一项都可以直接打开。

### 想反馈问题
在“设置 → 关于”里点“复制版本信息”，连同问题描述、出问题的 DOI 一起发给开发者。需要时再附上“设置 → 文件位置”里任务记录中的 run.log 和程序日志 broker.log。**不要**发送“登录状态”文件夹。
"""


def ai_prompt() -> str:
    return (f"请先阅读 {common.skill_file()} ，了解“文献下载工具”（命令 {common.command_path()}）的用法，"
            "然后用它帮我下载下面这些文献（只用我自己学校的权限；需要人机验证或学校登录时提醒我在浏览器里完成）：\n")


def ai_page() -> str:
    command = common.command_path()
    short = "litdl" if command == common.COMMAND else f"\"{command}\""
    return f"""# 让 AI 助手帮你下载

除了在这个窗口里操作，也可以交给 Claude Code、Codex 等能在电脑上运行命令的 AI 助手：你告诉它要下载哪些文献，它运行本工具的命令去下载，进度同样显示在这个窗口里。

## 最简单的用法

1. 点下面的“复制给 AI 的话”，粘贴到 AI 助手的对话框里。
2. 在后面写上要下载的 DOI 或题目（一行一篇），发送。

AI 会先读说明文件，再用命令行下载。需要人机验证或学校登录时，浏览器照样会弹到最前面，由你本人完成。

## 给 AI 的说明文件和命令

- 说明文件：`{common.skill_file()}`
- 命令：`{command}`
- AI 也可以运行 `{short} skill` 自己读这份说明。
- 想让 Claude Code 以后都会用：把说明文件复制到 `%USERPROFILE%\\.claude\\skills\\litdownloader\\SKILL.md`。

## 常用命令

- `{short} get <DOI 或题目>`：直接下载，题目要加引号
- `{short} run --input 清单.xlsx`：按清单下载；中断后重新运行同一命令会接着下载
- `{short} status`：看进度；`{short} stop`：停止；`{short} skip`：跳过正在下载的这篇
- `{short} doctor`：检查环境，并列出各个文件的位置

> AI 助手用的是你自己学校的权限，验证码和学校登录仍然需要你本人完成；它不会、也不应该替你输入密码。
"""


class HelpWindow:
    PAGES = (("start", "快速上手"), ("ai", "让 AI 助手调用"), ("faq", "常见问题"))
    current: "HelpWindow | None" = None

    @classmethod
    def open(cls, root: tk.Misc, page: str = "start") -> None:
        if cls.current is not None and cls.current.window.winfo_exists():
            cls.current.select(page)
            cls.current.window.deiconify()
            cls.current.window.lift()
            cls.current.window.focus_force()
            return
        cls.current = cls(root, page)

    def __init__(self, root: tk.Misc, page: str) -> None:
        self.root = root
        self.window = window = tk.Toplevel(root)
        window.withdraw()
        window.title("帮助 · 文献下载工具")
        window.configure(background=ui.P["bg"])
        px = self.px = ui.Scale(window)
        window.minsize(px(520), px(380))
        self.notebook = ttk.Notebook(window)
        self.notebook.pack(fill="both", expand=True, padx=px(14), pady=(px(12), 0))
        self.frames: dict[str, ttk.Frame] = {}
        for key, title in self.PAGES:
            frame = ttk.Frame(self.notebook, padding=(px(4), px(8), px(4), 0))
            self.notebook.add(frame, text=title)
            self.frames[key] = frame
        self.text_page(self.frames["start"], QUICK_START)
        self.text_page(self.frames["ai"], ai_page(), buttons=self.ai_buttons)
        self.text_page(self.frames["faq"], FAQ)
        bottom = ttk.Frame(window, padding=(px(14), px(10), px(14), px(14)))
        bottom.pack(fill="x")
        ttk.Button(bottom, text="关闭", command=window.destroy).pack(side="right")
        ttk.Label(bottom, text=f"文献下载工具 {common.VERSION}　·　F1 打开帮助", style="Small.TLabel").pack(side="left")
        window.bind("<Escape>", lambda _e: window.destroy())
        self.select(page)
        ui.place_window(window, px(760), px(640), over=root.winfo_toplevel())
        window.deiconify()

    def select(self, page: str) -> None:
        keys = [key for key, _ in self.PAGES]
        self.notebook.select(keys.index(page) if page in keys else 0)

    def text_page(self, frame: ttk.Frame, content: str, buttons=None) -> None:
        px = self.px
        if buttons is not None:
            row = ttk.Frame(frame, padding=(0, px(8), 0, 0))
            row.pack(side="bottom", fill="x")
            buttons(row)
        holder = tk.Frame(frame, background=ui.P["surface"], highlightthickness=1,
                          highlightbackground=ui.P["border"])
        holder.pack(fill="both", expand=True)
        text = ui.text_widget(holder, px, highlightthickness=0, padx=px(18), pady=px(14), cursor="arrow")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        ui.setup_markdown_tags(text, px)
        ui.render_markdown(text, content)

    def ai_buttons(self, row: ttk.Frame) -> None:
        px = self.px
        status = ttk.Label(row, text="", style="Ok.TLabel")

        def copy(text: str, note: str) -> None:
            self.window.clipboard_clear()
            self.window.clipboard_append(text)
            status.configure(text=note)
            self.window.after(4000, lambda: status.winfo_exists() and status.configure(text=""))

        ttk.Button(row, text="复制给 AI 的话", style="Accent.TButton",
                   command=lambda: copy(ai_prompt(), "已复制，粘贴到 AI 助手里，再写上要下载的文献")).pack(side="left")
        ttk.Button(row, text="打开说明文件", command=lambda: os.startfile(str(common.skill_file()))).pack(
            side="left", padx=(px(8), 0))
        ttk.Button(row, text="复制命令路径", command=lambda: copy(common.command_path(), "命令路径已复制")).pack(
            side="left", padx=(px(8), 0))
        status.pack(side="left", padx=(px(12), 0))
