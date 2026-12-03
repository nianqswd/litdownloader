"""Show the verification notice (alert.py) for each kind with a fake broker state, optionally capture it,
and check that it closes itself when the episode ends.

    python tools\\alert_check.py [<out dir for screenshots>]

Without an out dir no screenshots are taken (capturing can freeze the card's event loop, which
would make the auto-close check fail for reasons that do not happen in real use).
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from capture import capture_hwnd  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
HOME = REPO.parent / "_dev" / "alert-home"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
PYW = str(Path(sys.executable).with_name("pythonw.exe"))
ctypes.windll.shcore.SetProcessDpiAwareness(1)
shutil.rmtree(HOME, ignore_errors=True)
(HOME / "data" / "broker").mkdir(parents=True)
STATE = HOME / "data" / "broker" / "state.json"
user32 = ctypes.windll.user32
samples = [
    ("challenge", "Wiley", "10.1002/adma.202400001", "A flexible sensor for structural health monitoring"),
    ("login", "Springer Nature", "10.1007/s00170-024-14533-4", "Chatter suppression in robotic milling of CFRP"),
    ("stuck", "IEEE", "10.1109/TIE.2022.3141234", ""),
]
failures = 0
for number, (kind, publisher, doi, paper) in enumerate(samples, 1):
    since = (datetime.now() - timedelta(seconds=42)).isoformat(timespec="seconds")
    STATE.write_text(json.dumps({"human": {"kind": kind, "doi": doi, "publisher": publisher, "number": number,
                                           "since": since}, "current": {"job_id": "test-job", "doi": doi}}), encoding="utf-8")
    process = subprocess.Popen([PYW, "-X", "utf8", "-m", "litdownloader.alert", "--kind", kind, "--publisher", publisher,
                                "--doi", doi, "--paper", paper, "--number", str(number), "--since", since,
                                "--broker", str(os.getpid()), "--home", str(HOME)])
    hwnd = 0
    for _ in range(50):
        hwnd = user32.FindWindowW(None, "文献下载 · 需要你操作")
        if hwnd:
            break
        time.sleep(0.2)
    time.sleep(1.5)
    if not hwnd:
        print("no window for", kind)
        failures += 1
        process.kill()
        continue
    if OUT is not None:
        print("saved", kind, *capture_hwnd(hwnd, OUT / f"alert-{kind}.png", trim_frame=False))
    STATE.write_text(json.dumps({"human": None}), encoding="utf-8")  # the episode is over
    started = time.monotonic()
    try:
        process.wait(timeout=10)
        print(f"{kind}: closed itself {time.monotonic() - started:.1f} s after the episode ended")
    except subprocess.TimeoutExpired:
        print(f"{kind}: did NOT close itself")
        failures += 1
        process.kill()
shutil.rmtree(HOME, ignore_errors=True)
sys.exit(1 if failures else 0)
