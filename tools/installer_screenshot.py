"""Open the built setup program, tick "browser elsewhere", capture its window, cancel (installs nothing).

    python tools\\installer_screenshot.py [docs\\images\\installer.png]

Uses dist\\文献下载工具-<version>-安装包.exe and shows C:\\Users\\you\\LitDownloader as the folder.
"""
import ctypes
import subprocess
import sys
import time
import tomllib
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from capture import capture_hwnd  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
EXE = REPO / "dist" / f"文献下载工具-{VERSION}-安装包.exe"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "docs" / "images" / "installer.png"

ctypes.windll.shcore.SetProcessDpiAwareness(2)
user32 = ctypes.windll.user32
process = subprocess.Popen([str(EXE), r"/dir=C:\Users\you\LitDownloader"])
hwnd = 0
for _ in range(100):
    hwnd = user32.FindWindowW(None, f"文献下载工具 {VERSION} 安装")
    if hwnd:
        break
    time.sleep(0.2)
if not hwnd:
    process.kill()
    raise SystemExit("installer window not found")
time.sleep(1.5)
found = []
PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def visit(child, _):
    text = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(child, text, 256)
    if text.value.startswith("把浏览器组件"):
        found.append(child)
    return True


user32.EnumChildWindows(hwnd, PROC(visit), 0)
if found:
    user32.SendMessageW(found[0], 0x00F5, 0, 0)  # BM_CLICK
    time.sleep(0.5)
print("saved", OUT, *capture_hwnd(hwnd, OUT))
user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: cancel, nothing installed
process.wait(timeout=20)
