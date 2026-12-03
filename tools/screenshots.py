"""Screenshots of the window, settings, help and dialogs for README / docs/manual.html.

    <workspace>\\_dev\\venv\\Scripts\\python.exe tools\\screenshots.py <out dir> [first]

Uses a throw-away data home (<workspace>\\_dev\\shot-home) and shows the example path
C:\\Users\\you\\LitDownloader instead of real folders. `first` captures the first-run setup instead.
Windows appear on the screen (and on the monitor under the mouse) for a moment.
Copy the images you need into docs\\images (main, wizard, choose, settings = settings-storage,
zotero-check, help-ai).
"""
import ctypes
import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]).resolve()
FIRST = "first" in sys.argv[2:]
HOME = REPO.parent / "_dev" / ("shot-home-first" if FIRST else "shot-home")
shutil.rmtree(HOME, ignore_errors=True)
HOME.mkdir(parents=True)
if not FIRST:
    (HOME / "settings.json").write_text(json.dumps({
        "institution": "示例大学", "store": "folder", "accepted_terms": True, "setup_done": True,
        "guide_shown": True, "proxy": {"mode": "direct"}}, ensure_ascii=False), encoding="utf-8")
os.environ["LITDL_HOME"] = str(HOME)
os.environ["LITDL_NO_IMPORT"] = "1"
sys.path.insert(0, str(Path(__file__).parent))
ctypes.windll.shcore.SetProcessDpiAwareness(1)
import tkinter as tk  # noqa: E402

from capture import capture as _capture  # noqa: E402
from litdownloader import common, gui  # noqa: E402

common.isolate_environment()
SHOWN = r"C:\Users\you\LitDownloader"  # never show the real folders of this machine
_locations = common.locations
common.locations = lambda settings=None: [(n, Path(str(p).replace(str(HOME), SHOWN)), w) for n, p, w in _locations(settings)]
common.library_dir = lambda settings=None: Path(SHOWN) / "library"
common.browser_dir = lambda settings=None: Path(SHOWN) / "data" / "browser"
common.skill_file = lambda: Path(SHOWN) / "app" / "SKILL.md"
common.command_path = lambda: str(Path(SHOWN) / "app" / "litdl.cmd")
common.system_proxy = lambda: "http://127.0.0.1:7890"  # an example, not this machine's proxy
from litdownloader import gui_settings  # noqa: E402

gui_settings.system_proxy_text = lambda: "代理服务器 127.0.0.1:7890（已开启）"
# the 浏览器组件 page shows a download in progress
SAMPLE_DOWNLOAD = {"pid": 1, "action": "download", "state": "downloading", "done": 190 * 1048576,
                   "total": 536 * 1048576, "speed": int(2.3 * 1048576), "eta": 150, "slow": False,
                   "route": "经系统代理 http://127.0.0.1:7890"}


def capture(widget, name: str) -> None:
    _capture(widget, OUT / f"{name}.png")


root = tk.Tk()
root.withdraw()
app = gui.App(root)
root.deiconify()
steps = []


def step(function):
    steps.append(function)
    return function


def run_steps(index=0):
    if index >= len(steps):
        app.closing = True
        root.after(300, root.destroy)
        return
    try:
        steps[index]()
    except Exception:
        import traceback

        traceback.print_exc()
    root.after(1600, run_steps, index + 1)


if FIRST:
    @step
    def first_run():
        capture(app.settings_window, "wizard")
        app.settings_window.close()
else:
    @step
    def main_empty():
        capture(root, "main-empty")

    @step
    def main_items():
        samples = [
            dict(doi="10.1016/j.compstruct.2016.02.084", title="Machinability of CFRP composites: a review", year="2016",
                 publisher="Elsevier", pub_key="elsevier", status="completed", message="12 页，已保存为 Liu_2016_Machinability.pdf"),
            dict(doi="10.1038/s41467-026-79994-5", title="Self-powered membrane-driven tensegrity robot built from edible materials",
                 year="2026", publisher="Springer Nature", pub_key="springer", status="downloading", message="已用 8 秒"),
            dict(doi="10.1002/adma.202400001", title="A flexible sensor for structural health monitoring", year="2024",
                 publisher="Wiley", pub_key="wiley", status="human", message="请在浏览器里完成人机验证"),
            dict(doi="10.1021/acsnano.3c01234", title="Graphene oxide membranes for water purification", year="2023",
                 publisher="ACS", pub_key="acs", status="queued"),
            dict(doi="10.1109/TIE.2022.3141234", title="Chatter suppression in robotic milling", year="2022",
                 publisher="IEEE", pub_key="ieee", status="timeout", message="处理超过 5 分钟仍未下载成功，已先跳过（可以稍后重试）"),
            dict(doi="10.1080/00207543.2021.1234567", title="Scheduling with machine learning", year="2021",
                 publisher="Taylor & Francis", pub_key="", status="unsupported", message="DOI 前缀 10.1080 暂无下载配置"),
            dict(query="A review of research on robot machining chatter", status="choose",
                 message="最像的是《A review of research on robot machining chatter》（相似度 0.93），双击来选"),
        ]
        for sample in samples:
            app.new_item(**sample)
        app.on_snapshot_message = lambda snap: None  # keep the simulated state on screen
        app.running = True
        app.run_records = [{"result": "completed"}, {"result": "pending"}, {"result": "pending"},
                           {"result": "pending"}, {"result": "timeout"}]
        app.update_status_bar({"running": True, "broker_alive": True})
        app.show_banner("需要你操作：Wiley 要求人机验证。请到浏览器窗口里点验证（已弹出提示框），完成后自动继续。")
        app.say("开始下载 5 篇。")
        app.update_buttons()

    @step
    def main_items_shot():
        capture(root, "main")
        iid = next(i for i, item in app.items.items() if item["status"] == "choose")
        app.items[iid]["candidates"] = [
            {"score": 0.93, "title": "A review of research on robot machining chatter", "author": "Yuan 等",
             "journal": "Journal of Manufacturing Processes", "year": "2023", "doi": "10.1016/j.jmapro.2023.01.012"},
            {"score": 0.71, "title": "Chatter in robotic machining: a review", "author": "Wang 等",
             "journal": "Robotics and Computer-Integrated Manufacturing", "year": "2021", "doi": "10.1016/j.rcim.2021.102214"},
            {"score": 0.64, "title": "Research on chatter stability of robotic milling", "author": "Li 等",
             "journal": "The International Journal of Advanced Manufacturing Technology", "year": "2020",
             "doi": "10.1007/s00170-020-05467-7"},
        ]
        app.choose_dialog(iid)

    @step
    def choose_shot():
        dialog = root.winfo_children()[-1]
        capture(dialog, "choose")
        dialog.close(None)

    @step
    def zotero_check():
        from litdownloader import gui_settings

        app.open_settings("storage")
        app.zotero_check = gui_settings.ZoteroCheck(app.settings_window, app, "")

    steps.append(lambda: None)  # give the Zotero check a moment

    @step
    def zotero_shot():
        capture(app.zotero_check, "zotero-check")
        app.zotero_check.close(None)
        app.settings_window.close()

    for tab in ("basic", "storage", "network", "component", "publishers", "places", "about"):
        def open_tab(tab=tab):
            if app.settings_window is not None:
                app.settings_window.close()
            common.component_activity = (lambda: dict(SAMPLE_DOWNLOAD)) if tab == "component" else (lambda: {})
            app.open_settings(tab)

        def shot_tab(tab=tab):
            capture(app.settings_window, f"settings-{tab}")

        steps.append(open_tab)
        steps.append(shot_tab)

    @step
    def help_open():
        app.settings_window.close()
        app.open_help("ai")

    @step
    def help_ai():
        from litdownloader import gui_help

        capture(gui_help.HelpWindow.current.window, "help-ai")
        gui_help.HelpWindow.current.select("faq")

    @step
    def help_faq():
        from litdownloader import gui_help

        capture(gui_help.HelpWindow.current.window, "help-faq")
        gui_help.HelpWindow.current.window.destroy()

root.after(2500, run_steps)
root.mainloop()
shutil.rmtree(HOME, ignore_errors=True)
print("done")
