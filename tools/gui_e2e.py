"""Drive the real window end to end: add a DOI, start, wait until it finishes, print the result.

    python tools\\gui_e2e.py --institution "<学校全称>" [--browser-dir <folder with chromium-*>] [--doi <DOI>]

Uses a throw-away data home (<workspace>\\_dev\\e2e-home) and saves to a folder. Without
--browser-dir the browser component (~540 MB) is downloaded first. The default DOI is open access.
At the end it prints the log lines about the browser component, the browser and the result.
"""
import argparse
import ctypes
import json
import os
import shutil
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--institution", required=True)
parser.add_argument("--browser-dir", default="")
parser.add_argument("--doi", default="10.3390/polym13132136")
args = parser.parse_args()
REPO = Path(__file__).resolve().parents[1]
HOME = REPO.parent / "_dev" / "e2e-home"
shutil.rmtree(HOME, ignore_errors=True)
HOME.mkdir(parents=True)
settings = {"institution": args.institution, "store": "folder", "accepted_terms": True, "setup_done": True,
            "guide_shown": True, "pace": {"gap": [0, 0], "batch": 0, "rest": [0, 0]}, "proxy": {"mode": "direct"}}
if args.browser_dir:
    settings["browser_dir"] = str(Path(args.browser_dir).resolve())
(HOME / "settings.json").write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
os.environ["LITDL_HOME"] = str(HOME)
os.environ["LITDL_NO_IMPORT"] = "1"
ctypes.windll.shcore.SetProcessDpiAwareness(1)
import tkinter as tk  # noqa: E402

from litdownloader import common, gui  # noqa: E402

common.isolate_environment()
root = tk.Tk()
root.withdraw()
app = gui.App(root)
root.deiconify()
started = time.monotonic()
phase = {"name": "add", "ok": False}


def tick():
    elapsed = time.monotonic() - started
    statuses = [(item["doi"], item["status"], item["message"][:80]) for item in app.items.values()]
    if phase["name"] == "add" and elapsed > 3:
        app.add_text(args.doi + "\n")
        phase["name"] = "start"
    elif phase["name"] == "start" and statuses and statuses[0][1] == "ready" and app.items[next(iter(app.items))]["pub_key"]:
        app.on_start()
        phase["name"] = "running"
        print("started at", int(elapsed), "s", flush=True)
    elif phase["name"] == "running" and statuses and statuses[0][1] in gui.DONE | gui.RETRYABLE and not app.busy():
        print("finished at", int(elapsed), "s:", statuses, flush=True)
        phase["ok"] = statuses[0][1] in ("completed", "existing")
        root.after(500, finish)
        return
    elif elapsed > 900:
        print("TIMEOUT", statuses, flush=True)
        root.after(0, finish)
        return
    root.after(1000, tick)


def finish():
    app.closing = True
    root.destroy()


root.after(1000, tick)
root.mainloop()
import subprocess  # noqa: E402

subprocess.run(common.module_command("__main__", "stop-browser"), capture_output=True)
time.sleep(2)
for log in sorted(common.RUNS_DIR.glob("*/state/run.log")):  # what the window's log showed, in short
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(key in line for key in ("[浏览器组件]", "[浏览器]", "-> ", "[停止]", "[错误]")):
            print("  log:", line[11:] if len(line) > 19 and line[10] == "T" else line)
shutil.rmtree(HOME, ignore_errors=True)
sys.exit(0 if phase["ok"] else 1)
