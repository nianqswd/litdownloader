"""Progress window on the user's desktop: follows the running task's run.log. Display only.

Opened by `run` / `get` when their own output is not visible (agent shells, sandboxes). Closing it
never affects the download. One window at a time; a new run continues in the same window.
"""
from __future__ import annotations

import sys
import argparse
import ctypes
import re
import time
from pathlib import Path

from . import common

TITLE = "文献下载进度（只显示进度，关闭不影响下载）"
IDLE_EXIT_SEC = 6 * 3600
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}:\d{2}) ?(.*)$")
_YELLOW, _GREEN, _RED, _DIM, _RESET = "\x1b[93m", "\x1b[92m", "\x1b[91m", "\x1b[90m", "\x1b[0m"


def prepare_console() -> None:
    kernel32 = ctypes.windll.kernel32
    kernel32.SetConsoleTitleW(TITLE)
    kernel32.SetConsoleOutputCP(65001)
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    mode = ctypes.c_uint()
    stdin = ctypes.c_void_p(kernel32.GetStdHandle(-10))
    if kernel32.GetConsoleMode(stdin, ctypes.byref(mode)):  # no QuickEdit: a click must not freeze output
        kernel32.SetConsoleMode(stdin, (mode.value & ~0x0040) | 0x0080)
    stdout = ctypes.c_void_p(kernel32.GetStdHandle(-11))
    if kernel32.GetConsoleMode(stdout, ctypes.byref(mode)):  # ANSI colours
        kernel32.SetConsoleMode(stdout, mode.value | 0x0004)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass


def show(line: str) -> None:
    match = _STAMP.match(line)
    stamp, text = (match.group(1), match.group(2)) if match else ("", line)
    colour = ""
    if any(key in text for key in ("[需要人工]", "[可能卡住]", "[等待人工]")):
        colour = _YELLOW
    elif "-> 完成" in text or "-> 已存在" in text or "[继续]" in text:
        colour = _GREEN
    elif text.lstrip().startswith("-> ") or "[停止]" in text or "[错误]" in text:
        colour = _RED
    elif text.lstrip().startswith("[..]"):
        colour = _DIM
    prefix = f"{_DIM}{stamp}{_RESET}  " if stamp else ""
    print(f"{prefix}{colour}{text}{_RESET if colour else ''}", flush=True)


def follow() -> None:
    current_token = None
    log_path: Path | None = None
    offset = 0
    pending = b""
    ended_shown = True
    idle_since = time.monotonic()
    print(f"{_DIM}等待下载任务开始…（这个窗口只显示进度，关闭它不会影响下载）{_RESET}", flush=True)
    while True:
        pointer = common.followed_run(common.FileLock(common.DRIVER_LOCK).held_by_other())
        if pointer.get("token") and pointer.get("token") != current_token:
            current_token = pointer["token"]
            log_path = Path(pointer["run_dir"]) / "state" / "run.log"
            offset, pending, ended_shown = int(pointer.get("log_offset") or 0), b"", False
            print(f"\n{_DIM}{'=' * 20} {Path(pointer['run_dir']).name} {'=' * 20}{_RESET}", flush=True)
        if log_path is not None and log_path.exists():
            try:
                with log_path.open("rb") as stream:
                    stream.seek(offset)
                    chunk = stream.read()
            except OSError:
                chunk = b""
            if chunk:
                offset += len(chunk)
                pending += chunk
                *lines, pending = pending.split(b"\n")
                for raw in lines:
                    show(raw.decode("utf-8", errors="replace").rstrip("\r"))
                idle_since = time.monotonic()
        running = common.FileLock(common.DRIVER_LOCK).held_by_other()
        if current_token and not running and not ended_shown:
            time.sleep(1)  # let the last lines land
            ended_shown = True
            print(f"\n{_GREEN}—— 本次任务已结束。可以关闭这个窗口；下次运行会继续在这里显示。{_RESET}", flush=True)
            idle_since = time.monotonic()
        if not running and time.monotonic() - idle_since > IDLE_EXIT_SEC:
            return
        time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spawn", action="store_true",
                        help="trampoline: open the window and exit, so it is not in the caller's process tree")
    args = parser.parse_args(common.cli_args())
    common.isolate_environment()
    if args.spawn:
        common.launch_with("CreateProcess", common.module_command("watch"), common.CACHE, console=True)
        return 0
    lock = common.FileLock(common.VIEWER_LOCK)
    if not lock.acquire():
        return 0
    try:
        prepare_console()
        follow()
    except KeyboardInterrupt:
        pass
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
