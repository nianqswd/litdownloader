r"""Shared paths, settings, environment isolation and Windows helpers.

Everything the tool writes lives under one data home (see `data_home`):
  settings.json        the user's choices (institution, where to store, pacing ...)
  data\instsci         InstSci config, browser profile, cookies
  data\browser         the CloakBrowser binary, downloaded on first use (settings "browser_dir" moves it)
  data\broker          long-lived browser broker: state, queue, log
  data\tmp             TEMP/TMP for the browser, Playwright and Python
  data\lists           small paper lists written by `get` and by the window
  runs\<run>           per-run state (kept) and work (deleted once a paper is stored)
  library              default folder for PDFs when papers are not (only) sent to Zotero
"""
from __future__ import annotations

import sys
import base64
import ctypes
import json
import os
import shutil
import subprocess
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

APP_NAME = "LitDownloader"
COMMAND = "litdl"
# Bump with every release, together with pyproject.toml and a new entry at the top of
# assets/CHANGELOG.md (tests/test_version.py checks that the three agree).
VERSION = "0.10.6"
HOME_ENV = "LITDL_HOME"


def home_pointer() -> Path:
    """Small file that remembers a data home chosen in the first-run wizard."""
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_NAME / "home.txt"


def _argv_home() -> str:
    for index, arg in enumerate(sys.argv):
        if arg == "--home" and index + 1 < len(sys.argv):
            return sys.argv[index + 1]
        if arg.startswith("--home="):
            return arg.split("=", 1)[1]
    return ""


def data_home() -> Path:
    """--home on the command line, else %LITDL_HOME%, else the folder named in home.txt,
    else %USERPROFILE%\\LitDownloader. (--home exists because helper processes started through
    WMI do not inherit our environment.)

    Not under AppData on purpose: programs started from an MSIX-packaged app (the Claude desktop
    app, for example) have their AppData writes redirected into that app's private folder, so an
    agent there and the user's own window would each see a different copy of the data."""
    override = _argv_home().strip() or os.environ.get(HOME_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    try:
        chosen = home_pointer().read_text(encoding="utf-8-sig").strip()
    except OSError:
        chosen = ""
    if chosen:
        return Path(chosen).expanduser().resolve()
    return (Path.home() / APP_NAME).resolve()


def redirected_home(path: Path | None = None) -> bool:
    """True when the data home resolves into an MSIX app's private storage (writes redirected)."""
    parts = [part.casefold() for part in Path(path or BASE).parts]
    return any(a == "packages" and b == "localcache" for a, b in zip(parts, parts[2:]))


BASE = data_home()
CACHE = BASE / "data"
INSTSCI_HOME = CACHE / "instsci"
PROFILE_DIR = INSTSCI_HOME / "chrome-profile"
DEFAULT_BROWSER_DIR = CACHE / "browser"
BROKER_DIR = CACHE / "broker"
QUEUE_DIR = BROKER_DIR / "queue"
TMP_DIR = CACHE / "tmp"
RUNS_DIR = BASE / "runs"
DEFAULT_LIBRARY = BASE / "library"
OLD_INSTSCI_HOME = Path.home() / ".instsci"
PACKAGE_DIR = Path(__file__).resolve().parent
ICON = PACKAGE_DIR / "assets" / "app.ico"
BROKER_LOCK = BROKER_DIR / "broker.lock"
BROKER_STATE = BROKER_DIR / "state.json"
BROKER_STOP = BROKER_DIR / "stop"
DRIVER_LOCK = CACHE / "driver.lock"
SETTINGS = BASE / "settings.json"
VIEWER_LOCK = CACHE / "viewer.lock"
CURRENT_RUN = CACHE / "current_run.json"  # which run the progress window should follow
GUI_LOCK = CACHE / "gui.lock"            # held while the main window is open
GUI_STATE = CACHE / "gui_state.json"
GUI_INBOX = CACHE / "gui_inbox"          # text files dropped here are added to the open window's list
LIST_DIR = CACHE / "lists"               # paper lists written by `get` and by the window
STOP_FLAG = CACHE / "stop.flag"          # `stop` / the window's 停止: the running task stops after saving
RAISE_FLAG = BROKER_DIR / "raise.flag"   # ask the broker to bring the browser window to the front
RESOLVE_CACHE = CACHE / "resolve_cache.json"
DRIVER_LOG = CACHE / "gui_driver.log"    # output of the last download task started from the window
BROKER_LOG = BROKER_DIR / "broker.log"
ASSETS = PACKAGE_DIR / "assets"
STORE_MODES = ("folder", "zotero", "both")
DEFAULT_PACE = {"gap": [5, 15], "batch": 30, "rest": [180, 300]}  # seconds between papers; rest after a batch
# A paper still not downloaded after this many seconds is skipped for now ("timeout", can be retried).
# Time spent waiting for the user (verification, school login) does not count. 0 = never.
DEFAULT_SKIP_AFTER = 300
PROXY_MODES = ("system", "direct", "custom")
PROXY_LABELS = {"system": "跟随系统代理", "direct": "不使用代理（直连）", "custom": "使用指定的代理"}
# The program's own downloads (the browser component, Crossref look-ups) have their own choice
# (settings "component_proxy"): they never touch publishers or the school, so a proxy is harmless
# there and often much faster. "auto" tries the Windows proxy, then the download browser's own
# proxy, then a direct connection.
DATA_PROXY_MODES = ("auto", "direct", "system", "custom")
DATA_PROXY_LABELS = {"auto": "自动", "direct": "不使用代理（直连）", "system": "跟随系统代理",
                     "custom": "使用指定的代理"}
COMPONENT_STATE = CACHE / "component.json"  # progress of a browser-component download or import
COMPONENT_LOCK = CACHE / "component.lock"   # held by the process that downloads or imports it
COMPONENT_STOP = CACHE / "component.stop"   # the settings window's 停止: the download stops, kept for later
COMPONENT_LOG = CACHE / "component.log"     # output of a download / import started from the window
ZOTERO_WRITE = CACHE / "zotero_write.json"   # Zotero's permission to change the library: {"key"} or {"declined_at"}
# A new installation starts with these, written when its first-run setup completes. Settings files
# from before 0.10.2 have no "proxy" key and keep the old behaviour (follow the system proxy).
NEW_INSTALL_DEFAULTS = {"proxy": {"mode": "direct"}}


def apply_new_install_defaults(settings: dict) -> dict:
    for key, value in NEW_INSTALL_DEFAULTS.items():
        settings.setdefault(key, json.loads(json.dumps(value)))
    return settings


def browser_dir(settings: dict | None = None) -> Path:
    """Where the browser component (~540 MB) is kept; settings "browser_dir", default data\\browser."""
    value = str((load_settings() if settings is None else settings).get("browser_dir") or "").strip()
    return Path(value).expanduser() if value else DEFAULT_BROWSER_DIR


def skip_after(settings: dict | None = None) -> int:
    value = (load_settings() if settings is None else settings).get("skip_after", DEFAULT_SKIP_AFTER)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_SKIP_AFTER


def normalize_proxy(text: str) -> str:
    """'127.0.0.1:7890' -> 'http://127.0.0.1:7890'; '' when it is not host:port with a known scheme."""
    from urllib.parse import urlparse

    value = str(text or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    parsed = urlparse(value)
    try:
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https", "socks5", "socks5h") or not parsed.hostname or not port:
        return ""
    return value.rstrip("/")


def proxy_setting(settings: dict | None = None) -> tuple[str, str]:
    """(mode, server): how the download browser and the program's own requests reach the internet.

    direct: no proxy at all (new installations); system: whatever Windows is set to; custom: this server.
    Without a "proxy" entry: direct until the first-run setup is done (it then writes "direct"),
    system for installations set up before 0.10.2 (their behaviour does not change).
    """
    settings = load_settings() if settings is None else settings
    value = settings.get("proxy") or {}
    if isinstance(value, str):
        value = {"mode": value}
    if not value:
        value = {"mode": "system" if settings.get("setup_done") else "direct"}
    mode = str(value.get("mode") or "system").lower()
    server = normalize_proxy(value.get("server", ""))
    if mode not in PROXY_MODES or (mode == "custom" and not server):
        return "system", ""
    return mode, server if mode == "custom" else ""


def proxy_label(settings: dict | None = None) -> str:
    mode, server = proxy_setting(settings)
    return PROXY_LABELS[mode] + (f" {server}" if server else "")


_PROXY_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")  # Windows: names ignore letter case
_ORIGINAL_PROXY_ENV = {name: os.environ.get(name) for name in _PROXY_ENV}


def apply_proxy_env(settings: dict | None = None) -> None:
    """Make requests the download core makes besides the browser (they go to publishers too) follow
    the download browser's choice. The program's own downloads do not read these variables: they
    take their route from data_routes()."""
    for name, value in _ORIGINAL_PROXY_ENV.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    mode, server = proxy_setting(settings)
    if mode == "system":
        return
    for name in _PROXY_ENV:
        os.environ.pop(name, None)
    if mode == "direct":
        os.environ["NO_PROXY"] = "*"
    else:
        os.environ["HTTP_PROXY"] = os.environ["HTTPS_PROXY"] = server
        os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"


def system_proxy() -> str:
    """The proxy this computer is set to use for HTTPS ('' for none): the proxy variables this program
    was started with, else Windows' own setting. An automatic configuration script (PAC) or a SOCKS4
    proxy cannot be used here and counts as none."""
    import urllib.request

    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        value = normalize_proxy(_ORIGINAL_PROXY_ENV.get(name) or "")
        if value:
            return value
    try:
        proxies = urllib.request.getproxies_registry()
    except Exception:
        return ""
    return normalize_proxy(proxies.get("https") or proxies.get("http") or "")


def _opener(proxy: str):
    import urllib.request

    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))


def url_opener(settings: dict | None = None):
    """urllib opener that goes the way the download browser goes (direct / system / custom)."""
    mode, server = proxy_setting(settings)
    return _opener(server if mode == "custom" else system_proxy() if mode == "system" else "")


def data_proxy_setting(settings: dict | None = None) -> tuple[str, str]:
    """(mode, server) for the program's own downloads; "auto" unless the user chose otherwise."""
    settings = load_settings() if settings is None else settings
    value = settings.get("component_proxy") or {}
    if isinstance(value, str):
        value = {"mode": value}
    mode = str(value.get("mode") or "auto").lower()
    server = normalize_proxy(value.get("server", ""))
    if mode not in DATA_PROXY_MODES or (mode == "custom" and not server):
        return "auto", ""
    return mode, server if mode == "custom" else ""


def parse_data_proxy(text: str) -> dict | None:
    """auto / direct / system / a proxy address (command line) -> settings value; None when invalid."""
    value = str(text or "").strip()
    if value.lower() in ("auto", "direct", "system"):
        return {"mode": value.lower()}
    server = normalize_proxy(value)
    return {"mode": "custom", "server": server} if server else None


def data_routes(settings: dict | None = None, choice: dict | None = None) -> list[tuple[str, str, str]]:
    """(kind, label, proxy URL or '') to try in this order for the program's own downloads.
    `choice` (a "component_proxy" value) overrides the saved one."""
    settings = load_settings() if settings is None else settings
    mode, server = data_proxy_setting({"component_proxy": choice} if choice else settings)
    if mode == "custom":
        return [("custom", f"经代理 {server}", server)]
    if mode == "direct":
        return [("direct", "直连", "")]
    system = system_proxy()
    if mode == "system":
        return [("system", f"经系统代理 {system}", system)] if system else [("direct", "直连（Windows 没有设置代理）", "")]
    routes = [("system", f"经系统代理 {system}", system)] if system else []
    browsing, browsing_server = proxy_setting(settings)
    if browsing == "custom" and browsing_server != system:
        routes.append(("custom", f"经下载浏览器的代理 {browsing_server}", browsing_server))
    routes.append(("direct", "直连" if routes else "直连（Windows 没有设置代理）", ""))
    return routes


def data_proxy_label(settings: dict | None = None, choice: dict | None = None) -> str:
    """e.g. '自动（经系统代理 http://127.0.0.1:7890，不行再直连）'."""
    settings = load_settings() if settings is None else settings
    mode, server = data_proxy_setting({"component_proxy": choice} if choice else settings)
    routes = data_routes(settings, choice)
    if mode == "auto":
        return "自动（" + "，不行再".join(label for _kind, label, _proxy in routes) + "）"
    return DATA_PROXY_LABELS[mode] + (f" {server}" if server else "") + (
        "（Windows 没有设置代理，实际直连）" if mode == "system" and routes[0][0] == "direct" else "")


def data_openers(settings: dict | None = None) -> list:
    """urllib openers for the program's own requests (Crossref), one per route, in the order to try."""
    return [_opener(proxy) for _kind, _label, proxy in data_routes(settings)]


def component_activity() -> dict:
    """What a running browser-component download or import reports ({} when none is running)."""
    if not FileLock(COMPONENT_LOCK).held_by_other():
        return {}
    return read_json(COMPONENT_STATE, {}) or {"state": "downloading"}


def program_dir() -> Path | None:
    """The installed program folder (<data home>\\app, holding litdl.cmd); None for a pip install."""
    for parent in PACKAGE_DIR.parents:
        if (parent / "litdl.cmd").exists() and (parent / "python").is_dir():
            return parent
    return None


def skill_file() -> Path:
    """Instructions for AI agents (also app\\SKILL.md of an installed copy)."""
    installed = program_dir()
    if installed is not None and (installed / "SKILL.md").exists():
        return installed / "SKILL.md"
    return ASSETS / "SKILL.md"


def command_path() -> str:
    """How to call the command line from outside: litdl.cmd of the installed copy, else `litdl`."""
    installed = program_dir()
    if installed is not None:
        return str(installed / "litdl.cmd")
    scripts = Path(sys.executable).parent
    for candidate in (scripts / "litdl.exe", scripts / "Scripts" / "litdl.exe"):
        if candidate.exists():
            return str(candidate)
    return COMMAND


def locations(settings: dict | None = None) -> list[tuple[str, Path, str]]:
    """(name, path, what is there) for every place the program keeps something."""
    settings = load_settings() if settings is None else settings
    places = [
        ("数据文件夹", BASE, "本程序的全部数据：设置、任务记录、登录状态等。换电脑时可整个复制过去"),
        ("下载的文献", library_dir(settings), "PDF 和题录文件 references.bib / .ris / index.csv（保存到文件夹时）"),
        ("任务记录和报告", RUNS_DIR, "每次下载一个文件夹：state\\run.log 是日志，state\\report.md 是报告"),
        ("程序日志", BROKER_DIR, "broker.log：下载浏览器的日志；反馈问题时可以附上"),
        ("浏览器组件", browser_dir(settings), "约 540 MB，只下载一次（第一次下载文献时，或在“浏览器组件”页里）"),
        ("登录状态", PROFILE_DIR, "学校登录和出版社的会话，请不要发给别人"),
        ("设置文件", SETTINGS, "settings.json"),
    ]
    installed = program_dir()
    if installed is not None:
        places.append(("程序", installed, "升级时只替换这个文件夹；SKILL.md 是写给 AI 助手的说明"))
    return places


def store_mode(settings: dict | None = None) -> str:
    """Where finished papers go: a folder, Zotero, or both."""
    value = str((load_settings() if settings is None else settings).get("store") or "folder").lower()
    return value if value in STORE_MODES else "folder"


def library_dir(settings: dict | None = None) -> Path:
    value = str((load_settings() if settings is None else settings).get("library_dir") or "").strip()
    return Path(value).expanduser() if value else DEFAULT_LIBRARY


def zotero_options(settings: dict | None = None) -> dict:
    """What to do with papers Zotero already has: fill in a missing PDF (on unless turned off), put them into
    the chosen collection (off unless turned on). Both need Zotero 10+ and the user's permission (zotero.py)."""
    settings = load_settings() if settings is None else settings
    return {"fill_pdf": bool(settings.get("zotero_fill_pdf", True)),
            "add_to_collection": bool(settings.get("zotero_add_to_collection", False))}


def zotero_write_state() -> dict:
    return read_json(ZOTERO_WRITE, {}) or {}


def save_zotero_write_state(state: dict) -> None:
    write_json(ZOTERO_WRITE, state)


def target_collection(override: str = "") -> str:
    """Zotero collection name; "" means whatever is selected in Zotero when the paper is saved."""
    return (override or "").strip() or str(load_settings().get("collection") or "").strip()


def configured_institution() -> str:
    return str(load_settings().get("institution") or "").strip()


def setup_done() -> bool:
    settings = load_settings()
    return bool(settings.get("setup_done")) and bool(str(settings.get("institution") or "").strip())


def pace() -> dict:
    value = load_settings().get("pace")
    merged = dict(DEFAULT_PACE)
    if isinstance(value, dict):
        merged.update({k: v for k, v in value.items() if k in DEFAULT_PACE})
    return merged


def module_command(module: str, *args: str, windowed: bool = False) -> list[str]:
    """Command line that runs one of our modules with the interpreter we are running under.

    -X utf8 on the command line because the bundled runtime of the Windows installer runs isolated
    (python3XX._pth) and so ignores PYTHONUTF8 and every other PYTHON* environment variable.
    """
    exe = Path(sys.executable)
    wanted = exe.with_name("pythonw.exe" if windowed else "python.exe")
    return [str(wanted if wanted.exists() else exe), "-X", "utf8", "-m", f"{__package__}.{module}", *args,
            "--home", str(BASE)]


def cli_args() -> list[str]:
    """sys.argv without the --home option (already used by data_home), ready for argparse."""
    out: list[str] = []
    skip = False
    for arg in sys.argv[1:]:
        if skip:
            skip = False
        elif arg == "--home":
            skip = True
        elif not arg.startswith("--home="):
            out.append(arg)
    return out


def remember_home(path: Path | None) -> None:
    """Make `path` the data home for future starts (None: back to the default location)."""
    pointer = home_pointer()
    if path is None:
        pointer.unlink(missing_ok=True)
        return
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(str(Path(path).expanduser().resolve()), encoding="utf-8")


def browser_installed(folder: Path | None = None) -> bool:
    """Whether the CloakBrowser binary is already on disk (otherwise the first start downloads it)."""
    return any((folder or browser_dir()).glob("chromium-*/chrome.exe"))


def browser_dir_problem(folder: Path) -> str:
    """Why `folder` cannot hold the browser component ('' when it can)."""
    try:
        resolved = Path(folder).expanduser().resolve()
    except OSError as exc:
        return f"无法使用这个文件夹：{exc}"
    installed = program_dir()
    if installed is not None and (resolved == installed or resolved.is_relative_to(installed)):
        return "不能放在程序文件夹里（升级时会被替换）"
    if resolved.parent == resolved:
        return "请选择一个文件夹，不能是整个磁盘"
    if redirected_home(resolved) or "appdata" in (part.casefold() for part in resolved.parts):
        return "请不要放在 AppData 下（在某些应用里运行时会被系统重定向）"
    if len(str(resolved)) > 120:
        return "路径太长，请选短一些的文件夹（浏览器组件里的文件路径很深）"
    return ""

def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def isolate_environment() -> None:
    """Keep temp files, the browser binary and browser updates inside the data home."""
    for directory in (CACHE, INSTSCI_HOME, BROKER_DIR, QUEUE_DIR, TMP_DIR, RUNS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    os.environ[HOME_ENV] = str(BASE)  # child processes must agree on the data home
    # Forced, not setdefault: InstSci points it at its own package folder when imported first (helper
    # processes started through WMI get no inherited environment), and the installer replaces that folder.
    os.environ["CLOAKBROWSER_CACHE_DIR"] = str(browser_dir())
    apply_proxy_env()
    os.environ["TEMP"] = os.environ["TMP"] = str(TMP_DIR)
    import tempfile

    tempfile.tempdir = str(TMP_DIR)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["CLOAKBROWSER_AUTO_UPDATE"] = "false"
    os.environ["INSTSCI_DISABLE_DESKTOP_ALERTS"] = "1"
    os.environ.pop("INSTSCI_DEBUG_ARTIFACTS", None)
    os.environ.setdefault("PYTHONUTF8", "1")


def setup_console() -> None:
    """Match the parent console's code page so Chinese output is readable when piped."""
    encoding = "utf-8"
    try:
        code_page = ctypes.windll.kernel32.GetConsoleOutputCP()
        if code_page and code_page != 65001 and not os.environ.get("LITDL_OUTPUT_ENCODING"):
            encoding = f"cp{code_page}"  # set by the window, which reads our output as UTF-8
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace", line_buffering=True)
            else:
                stream.reconfigure(encoding=encoding, errors="replace", line_buffering=True)
        except Exception:
            pass


# --------------------------------------------------------------------------- json

def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(40):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    os.replace(temp, path)


def read_json(path: Path, default=None):
    for attempt in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (PermissionError, json.JSONDecodeError, UnicodeDecodeError):
            time.sleep(0.05 * (attempt + 1))
    return default


def load_settings() -> dict:
    return read_json(SETTINGS, {}) or {}


def save_settings(data: dict) -> None:
    write_json(SETTINGS, data)


def skipped_publishers() -> set[str]:
    return {str(value).casefold() for value in load_settings().get("skip_publishers", [])}


def cancel_path(job_id: str) -> Path:
    return QUEUE_DIR / f"{job_id}.cancel.json"


# --------------------------------------------------------------------------- locks

_LOCK_OFFSET = 1 << 16


class FileLock:
    """Process-lifetime lock that works across desktops and sandboxes (plain file)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = None

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
        return os.fdopen(fd, "r+b")

    def acquire(self) -> bool:
        import msvcrt

        handle = self._open()
        try:
            handle.seek(_LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return False
        handle.seek(0)
        handle.write(f"{os.getpid():<12}".encode("ascii"))
        handle.flush()
        self._file = handle
        return True

    def release(self) -> None:
        import msvcrt

        if self._file is None:
            return
        try:
            self._file.seek(_LOCK_OFFSET)
            msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self._file.close()
        self._file = None

    def held_by_other(self) -> bool:
        import msvcrt

        if not self.path.exists():
            return False
        try:
            handle = self._open()
        except OSError:
            return True
        try:
            handle.seek(_LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return True
        handle.seek(_LOCK_OFFSET)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        handle.close()
        return False

    def owner_pid(self) -> int:
        try:
            with open(self.path, "rb") as handle:
                return int(handle.read(12).decode("ascii").strip() or 0)
        except (OSError, ValueError):
            return 0


def broker_alive() -> bool:
    return FileLock(BROKER_LOCK).held_by_other()


def followed_run(running: bool) -> dict:
    """CURRENT_RUN: the run the progress displays follow. A new run takes the driver lock first and writes its own
    pointer only after loading the settings and the list, so for a few seconds the file still names the previous
    run; while a run is going, a pointer from another process is therefore ignored ({}). Otherwise the list window
    would show the previous run's papers again, even ones the user had removed."""
    pointer = read_json(CURRENT_RUN, {}) or {}
    if running and pointer.get("pid") != FileLock(DRIVER_LOCK).owner_pid():
        return {}
    return pointer


# --------------------------------------------------------------------------- win32

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetProcessWindowStation.restype = wintypes.HANDLE
user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
user32.GetThreadDesktop.restype = wintypes.HANDLE
user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.CloseDesktop.argtypes = [wintypes.HANDLE]
user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]


def _object_name(handle) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD()
    if not handle or not user32.GetUserObjectInformationW(handle, 2, buffer, ctypes.sizeof(buffer),
                                                          ctypes.byref(needed)):
        return "?"
    return buffer.value


def current_desktop() -> str:
    """Window station and desktop of the calling thread, e.g. WinSta0\\Default."""
    station = _object_name(user32.GetProcessWindowStation())
    desktop = _object_name(user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))
    return f"{station}\\{desktop}"


def input_desktop() -> str:
    """Name of the desktop the user is looking at, or '' when not accessible."""
    handle = user32.OpenInputDesktop(0, False, 0x0001)
    if not handle:
        return ""
    try:
        return _object_name(handle)
    finally:
        user32.CloseDesktop(handle)


def desktop_is_user_visible() -> bool:
    station, _, desktop = current_desktop().partition("\\")
    return station.lower() == "winsta0" and desktop.lower() == "default" and not in_service_session()


def session_id(pid: int | None = None) -> int | None:
    """Windows session of a process (0 = the services' session, never shown on any screen)."""
    session = wintypes.DWORD()
    if kernel32.ProcessIdToSessionId(pid or os.getpid(), ctypes.byref(session)):
        return int(session.value)
    return None


def in_service_session() -> bool:
    """True in session 0: services and whatever they start (an SSH server, a remote agent ...).

    Nothing started from here with CreateProcess or WMI reaches the user's screen, whatever
    desktop name it asks for; only Task Scheduler can start a program in the user's own session."""
    return session_id() == 0


class _WTS_SESSION_INFOW(ctypes.Structure):
    _fields_ = [("SessionId", wintypes.DWORD), ("pWinStationName", wintypes.LPWSTR), ("State", ctypes.c_int)]


def _own_account() -> tuple[str, str]:
    size = wintypes.DWORD(256)
    name = ctypes.create_unicode_buffer(size.value)
    ctypes.WinDLL("advapi32").GetUserNameW(name, ctypes.byref(size))
    return os.environ.get("USERDOMAIN", ""), name.value


def own_desktop_sessions() -> list[dict] | None:
    """Sessions in which this Windows account is signed in to a desktop (local or Remote Desktop),
    as [{'id', 'active'}]; None when Windows does not tell us."""
    try:
        wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
        wts.WTSEnumerateSessionsW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                              ctypes.POINTER(ctypes.POINTER(_WTS_SESSION_INFOW)),
                                              ctypes.POINTER(wintypes.DWORD)]
        wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                                    ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.DWORD)]
        wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        sessions = ctypes.POINTER(_WTS_SESSION_INFOW)()
        count = wintypes.DWORD()
        if not wts.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(sessions), ctypes.byref(count)):
            return None
        domain, user = _own_account()
        found: list[dict] = []
        try:
            for index in range(count.value):
                info = sessions[index]
                if info.SessionId == 0 or info.State not in (0, 1, 4):  # active, connected, disconnected
                    continue
                values = []
                for kind in (5, 7):  # WTSUserName, WTSDomainName
                    buffer = wintypes.LPWSTR()
                    size = wintypes.DWORD()
                    if wts.WTSQuerySessionInformationW(None, info.SessionId, kind, ctypes.byref(buffer),
                                                       ctypes.byref(size)):
                        values.append(buffer.value or "")
                        wts.WTSFreeMemory(buffer)
                    else:
                        values.append("")
                if values[0].casefold() == user.casefold() and (
                        not domain or not values[1] or values[1].casefold() == domain.casefold()):
                    found.append({"id": int(info.SessionId), "active": info.State == 0})
        finally:
            wts.WTSFreeMemory(sessions)
        return found
    except (AttributeError, OSError):
        return None


def own_console_visible() -> bool:
    """True when this process prints into a console window the user can see (double-click, a
    terminal tab, the overnight script). Agents' shells have no window or sit on a hidden desktop."""
    if not desktop_is_user_visible():
        return False
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    hwnd = kernel32.GetConsoleWindow()
    if not hwnd:
        return False
    class_name = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, class_name, 128)
    if class_name.value == "PseudoConsoleWindow":  # ConPTY: visible only if a terminal window owns it
        owner = user32.GetWindow(hwnd, 4)  # GW_OWNER
        return bool(owner) and bool(user32.IsWindowVisible(owner))
    return bool(user32.IsWindowVisible(hwnd))


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


def process_table() -> dict[int, tuple[int, str]]:
    """pid -> (parent pid, exe name)."""
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    table: dict[int, tuple[int, str]] = {}
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return table
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def descendant_pids(root: int) -> set[int]:
    table = process_table()
    children: dict[int, list[int]] = {}
    for pid, (parent, _name) in table.items():
        children.setdefault(parent, []).append(pid)
    found: set[int] = set()
    stack = [root]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in found and child != root:
                found.add(child)
                stack.append(child)
    return found


def pid_running(pid: int) -> bool:
    return bool(pid) and pid in process_table()


_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def browser_windows(owner_pid: int | None = None) -> list[dict]:
    """Visible Chromium top-level windows started by this process tree (same desktop only)."""
    pids = descendant_pids(owner_pid or os.getpid())
    windows: list[dict] = []

    def callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            class_name = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, class_name, 128)
            title = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title, 512)
            if class_name.value == "Chrome_WidgetWin_1" and title.value:
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                windows.append({"hwnd": int(hwnd), "pid": pid.value, "title": title.value,
                                "iconic": bool(user32.IsIconic(hwnd)),
                                "area": max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)})
        return True

    user32.EnumWindows(_WNDENUMPROC(callback), 0)
    # Main browser windows first ("<page> - Chromium"), then by size; bubbles/popups last.
    windows.sort(key=lambda w: (not w["title"].endswith("Chromium"), -w["area"]))
    return windows


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]


def bring_window_to_front(hwnd: int) -> bool:
    """Restore, raise above other windows, try to take focus and flash the taskbar button."""
    handle = wintypes.HWND(hwnd)
    user32.ShowWindow(handle, 9 if user32.IsIconic(handle) else 5)  # SW_RESTORE / SW_SHOW
    flags = 0x0001 | 0x0002 | 0x0040  # NOSIZE | NOMOVE | SHOWWINDOW
    user32.SetWindowPos(handle, wintypes.HWND(-1), 0, 0, 0, 0, flags)  # TOPMOST
    user32.SetWindowPos(handle, wintypes.HWND(-2), 0, 0, 0, 0, flags)  # back to normal z-band, still on top
    foreground = user32.GetForegroundWindow()
    own_thread = kernel32.GetCurrentThreadId()
    foreground_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    attached = False
    if foreground_thread and foreground_thread != own_thread:
        attached = bool(user32.AttachThreadInput(own_thread, foreground_thread, True))
    try:
        user32.BringWindowToTop(handle)
        focused = bool(user32.SetForegroundWindow(handle))
    finally:
        if attached:
            user32.AttachThreadInput(own_thread, foreground_thread, False)
    info = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), handle, 0x3 | 0xC, 0, 0)  # ALL | TIMERNOFG
    user32.FlashWindowEx(ctypes.byref(info))
    return focused


def raise_browser(owner_pid: int | None = None) -> dict:
    windows = browser_windows(owner_pid)
    if not windows:
        return {"found": False}
    target = windows[0]
    focused = bring_window_to_front(target["hwnd"])
    return {"found": True, "focused": focused, "title": target["title"]}


class AlertBox:
    """One topmost, non-blocking message box at a time; closed automatically when resolved."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._title = ""
        self._auto_closing = False

    def is_open(self) -> bool:
        with self._lock:
            return bool(self._title)

    def show(self, title: str, text: str, on_ok=None) -> bool:
        with self._lock:
            if self._title:
                return False
            self._title = title
            self._auto_closing = False

        def run() -> None:
            # MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST
            user32.MessageBoxW(None, text, title, 0x30 | 0x10000 | 0x40000)
            with self._lock:
                auto = self._auto_closing
                self._title = ""
            if on_ok and not auto:
                try:
                    on_ok()
                except Exception:
                    pass

        threading.Thread(target=run, name="litdl-alert", daemon=True).start()
        return True

    def close(self) -> None:
        with self._lock:
            title = self._title
            self._auto_closing = bool(title)
        if not title:
            return
        for _ in range(20):
            hwnd = user32.FindWindowW("#32770", title)
            if hwnd:
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                return
            time.sleep(0.1)


# --------------------------------------------------------------------------- resource guard

class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


_ntdll = ctypes.WinDLL("ntdll")
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
kernel32.GetPriorityClass.restype = wintypes.DWORD
kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
_ntdll.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong]
_ntdll.NtSetInformationProcess.restype = ctypes.c_long

BELOW_NORMAL_PRIORITY_CLASS = 0x4000
_LOWER_THAN_BELOW_NORMAL = (0x40, BELOW_NORMAL_PRIORITY_CLASS)  # IDLE, BELOW_NORMAL: leave alone


def available_memory_mb() -> int:
    status = _MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return -1
    return int(status.ullAvailPhys // (1024 * 1024))


def lower_own_priority() -> None:
    """Below-normal CPU class; node and Chromium started afterwards inherit it."""
    kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)


def _make_background(handle) -> None:
    kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS)
    memory = wintypes.ULONG(2)  # MEMORY_PRIORITY_LOW: Windows trims these pages before the user's apps
    kernel32.SetProcessInformation(handle, 0, ctypes.byref(memory), ctypes.sizeof(memory))  # ProcessMemoryPriority
    io = wintypes.ULONG(1)  # IoPriorityLow
    _ntdll.NtSetInformationProcess(handle, 33, ctypes.byref(io), ctypes.sizeof(io))  # ProcessIoPriority


class ProcessGuard:
    """Keeps the download browser (all descendants of `root`) below the user's own programs.

    Playwright starts Chromium with renderer backgrounding disabled, so its pages run at full
    foreground priority even when the window sits behind the user's work. Below-normal CPU, low
    I/O and low memory priority change nothing while the PC is idle, but let the user's programs
    go first when they compete. Chromium may reset a renderer to normal, so every tick re-checks.
    tick() also measures the tree (CPU in % of one logical CPU, private memory) for the log.
    """

    def __init__(self, root: int) -> None:
        self.root = root
        self._handles: dict[int, int] = {}
        self._cpu: dict[int, int] = {}
        self._at = time.monotonic()

    def tick(self) -> dict:
        alive = descendant_pids(self.root)
        for pid in [p for p in self._handles if p not in alive]:
            kernel32.CloseHandle(self._handles.pop(pid))
            self._cpu.pop(pid, None)
        now = time.monotonic()
        elapsed, self._at = max(now - self._at, 0.001), now
        busy = private = lowered = 0
        for pid in alive:
            handle = self._handles.get(pid)
            if handle is None:
                # QUERY_LIMITED_INFORMATION | SET_INFORMATION | VM_READ
                handle = kernel32.OpenProcess(0x1000 | 0x0200 | 0x0010, False, pid)
                if not handle:
                    continue
                self._handles[pid] = handle
            if kernel32.GetPriorityClass(handle) not in (0, *_LOWER_THAN_BELOW_NORMAL):
                _make_background(handle)
                lowered += 1
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                used = times[2].value + times[3].value  # kernel + user, 100 ns units
                if pid in self._cpu:
                    busy += used - self._cpu[pid]
                self._cpu[pid] = used
            counters = _PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(counters)
            if kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                private += counters.PrivateUsage
        return {"processes": len(self._handles), "cpu_pct": round(busy / 1e5 / elapsed),
                "private_mb": private // (1024 * 1024), "available_mb": available_memory_mb(),
                "lowered": lowered}

    def close(self) -> None:
        for handle in self._handles.values():
            kernel32.CloseHandle(handle)
        self._handles.clear()


# --------------------------------------------------------------------------- process launch

class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


def _in_job() -> bool:
    result = wintypes.BOOL()
    if not kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), None, ctypes.byref(result)):
        return False
    return bool(result.value)


def _create_on_user_desktop(command_line: str, cwd: str, console: bool = False) -> int:
    startup = _STARTUPINFOW()
    startup.cb = ctypes.sizeof(startup)
    desktop = ctypes.create_unicode_buffer("WinSta0\\Default")
    startup.lpDesktop = ctypes.cast(desktop, wintypes.LPWSTR)
    info = _PROCESS_INFORMATION()
    # CREATE_NEW_PROCESS_GROUP | (CREATE_NEW_CONSOLE or DETACHED_PROCESS) | CREATE_UNICODE_ENVIRONMENT
    flags = 0x00000200 | (0x00000010 if console else 0x00000008) | 0x00000400
    attempts = [flags]
    if _in_job():
        # CREATE_BREAKAWAY_FROM_JOB: survive when the agent's command ends. A job that does not allow
        # it refuses with ERROR_ACCESS_DENIED (seen for the trampoline of the installer's bundled
        # runtime, which is already outside the agent's tree): then start it inside that job.
        attempts.insert(0, flags | 0x01000000)
    for index, attempt in enumerate(attempts):
        buffer = ctypes.create_unicode_buffer(command_line)
        ok = kernel32.CreateProcessW(None, buffer, None, None, False, attempt, None, cwd,
                                     ctypes.byref(startup), ctypes.byref(info))
        if ok:
            break
        error = ctypes.get_last_error()
        if error != 5 or index == len(attempts) - 1:
            raise ctypes.WinError(error)
    kernel32.CloseHandle(info.hThread)
    kernel32.CloseHandle(info.hProcess)
    return int(info.dwProcessId)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def run_powershell(script: str, timeout: int = 60) -> subprocess.CompletedProcess:
    script = "$ProgressPreference = 'SilentlyContinue'; " + script
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _create_with_wmi(command_line: str, cwd: str) -> int:
    script = (
        "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
        f"@{{CommandLine={_ps_quote(command_line)}; CurrentDirectory={_ps_quote(cwd)}}}; "
        "if ($r.ReturnValue -ne 0) { Write-Output ('ERR ' + $r.ReturnValue); exit 1 }; "
        "Write-Output $r.ProcessId"
    )
    completed = run_powershell(script)
    text = (completed.stdout or "").strip().splitlines()
    if completed.returncode != 0 or not text or not text[-1].strip().isdigit():
        raise RuntimeError(f"WMI create failed: {(completed.stdout or '') + (completed.stderr or '')}"[:300])
    return int(text[-1].strip())


_TASK_NOT_STARTED = {0x41303, 0x41301, 0x41325}  # has not run yet / running / queued


def _create_with_task(argv: list[str], cwd: str) -> int:
    """Let Task Scheduler start the program in the session where this account is signed in.

    The way out of session 0 without admin rights: a task whose principal is the interactive token
    of this same account runs on that account's desktop (local or Remote Desktop). The task is a
    one-off with a random name and is deleted again right away; deleting it does not end the program.
    """
    import pythoncom
    import uuid
    import win32com.client

    try:
        pythoncom.CoInitialize()
    except pythoncom.com_error:
        pass  # this thread already has COM in another mode, which works as well
    service = win32com.client.Dispatch("Schedule.Service")
    service.Connect()
    folder = service.GetFolder("\\")
    definition = service.NewTask(0)
    definition.RegistrationInfo.Description = f"{APP_NAME}: opens the download browser on your desktop (one-off, deleted at once)"
    domain, user = _own_account()
    account = f"{domain}\\{user}" if domain else user
    definition.Principal.UserId = account
    definition.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN: only when signed in, on that desktop
    settings = definition.Settings
    settings.Hidden = True
    settings.DisallowStartIfOnBatteries = False
    settings.StopIfGoingOnBatteries = False
    settings.ExecutionTimeLimit = "PT0S"  # the default (72 h) would end a long download session
    settings.MultipleInstances = 0  # parallel
    settings.Priority = 4  # the default 7 means below-normal CPU, low I/O and low memory priority
    action = definition.Actions.Create(0)  # TASK_ACTION_EXEC
    action.Path = str(argv[0])
    action.Arguments = subprocess.list2cmdline([str(part) for part in argv[1:]])
    action.WorkingDirectory = cwd
    name = f"{APP_NAME}-start-{uuid.uuid4().hex[:12]}"
    task = folder.RegisterTaskDefinition(name, definition, 6, account, None, 3)  # create or update
    try:
        running = task.Run(None)
        deadline = time.monotonic() + 20
        seen_running = 0
        while time.monotonic() < deadline:
            try:
                running.Refresh()
                pid = int(running.EnginePID or 0)
            except Exception:  # this instance has already ended
                pid = 0
            if pid:
                return pid
            result = task.LastTaskResult & 0xFFFFFFFF
            if result == 0x41301:  # running, but Windows did not tell the process id
                seen_running += 1
                if seen_running >= 5:
                    return 0
            elif result not in _TASK_NOT_STARTED:
                if result == 0:
                    return 0  # started and already finished (a trampoline)
                raise RuntimeError(f"任务计划程序没有启动它（结果 0x{result:08X}）")
            time.sleep(0.3)
        raise RuntimeError("任务计划程序 20 秒内没有启动它")
    finally:
        try:
            folder.DeleteTask(name, 0)
        except Exception:
            pass


LAUNCH_METHODS = ("CreateProcess", "WMI")


def launch_methods() -> tuple[str, ...]:
    """Routes to the user's screen, best first. LITDL_LAUNCH=CreateProcess|WMI|Task forces one."""
    forced = os.environ.get("LITDL_LAUNCH", "").strip()
    if forced in ("CreateProcess", "WMI", "Task"):
        return (forced,)
    if in_service_session():
        return ("Task",)
    if desktop_is_user_visible():
        return LAUNCH_METHODS
    # Agent sandboxes (hidden "exebox" desktops) also reap processes that escaped their tree, so
    # there let the WMI service create the process.
    return tuple(reversed(LAUNCH_METHODS))


def launch_with(method: str, argv: list[str], cwd: Path, console: bool = False) -> int:
    """Start a detached process on the interactive desktop (never on an agent's hidden desktop).

    CreateProcess names WinSta0\\Default explicitly and breaks away from the caller's job object;
    WMI creates the process from the WMI service, which is outside any agent sandbox tree;
    Task asks Task Scheduler to start it in the session where the user is signed in (from session 0).
    """
    command_line = subprocess.list2cmdline([str(part) for part in argv])
    if method == "CreateProcess":
        return _create_on_user_desktop(command_line, str(cwd), console=console)
    if method == "WMI":
        return _create_with_wmi(command_line, str(cwd))
    if method == "Task":
        return _create_with_task([str(part) for part in argv], str(cwd))
    raise ValueError(method)


def launch_on_user_desktop(argv: list[str], cwd: Path) -> tuple[int, str]:
    errors: list[str] = []
    for method in ("Task",) if in_service_session() else LAUNCH_METHODS:
        try:
            return launch_with(method, argv, cwd), method
        except Exception as exc:  # try the next route
            errors.append(f"{method}: {exc}")
    raise RuntimeError("; ".join(errors))


# --------------------------------------------------------------------------- instsci config

_PROFILE_SKIP = {
    "SingletonCookie", "SingletonLock", "SingletonSocket", "lockfile", "BrowserMetrics", "Cache",
    "Code Cache", "Crashpad", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "GPUCache",
    "GrShaderCache", "GraphiteDawnCache", "ShaderCache", "component_crx_cache", "extensions_crx_cache",
}


def chrome_pids_using(profile: Path) -> list[int]:
    """chrome.exe processes whose command line names this profile directory."""
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -and $_.CommandLine.ToLower().Contains({_ps_quote(str(profile).lower())}) }} | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        completed = run_powershell(script, timeout=60)
    except Exception:
        return []
    return [int(line) for line in (completed.stdout or "").split() if line.strip().isdigit()]


def kill_pids(pids: list[int]) -> None:
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _forced_paths() -> dict:
    return {
        "output_dir": str(INSTSCI_HOME / "papers"),
        "cache_dir": str(INSTSCI_HOME / "cache"),
        "cookie_path": str(INSTSCI_HOME / "cookies.json"),
        "chrome_profile_dir": str(PROFILE_DIR),
        "carsi_cookie_dir": str(INSTSCI_HOME / "carsi_cookies"),
        "keep_debug_artifacts": False,
    }


class MigrationBlocked(RuntimeError):
    pass


def ensure_instsci_home(log=print) -> None:
    """First run: set up the download core's own folder inside the data home.

    People who already use InstSci keep their settings and logins: config, login profile and
    cookies are copied from ~/.instsci once (read only there). LITDL_NO_IMPORT=1 skips that.
    """
    INSTSCI_HOME.mkdir(parents=True, exist_ok=True)
    config_path = INSTSCI_HOME / "config.json"
    if os.environ.get("LITDL_NO_IMPORT"):
        if not config_path.exists():
            write_json(config_path, _forced_paths())
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        return
    if not config_path.exists():
        data = read_json(OLD_INSTSCI_HOME / "config.json", {}) or {}
        data.update(_forced_paths())
        write_json(config_path, data)
        log("[准备] 已建立下载核心（InstSci）的配置" + ("（沿用本机已有的 InstSci 配置）" if len(data) > 6 else ""))
    old_profile = OLD_INSTSCI_HOME / "chrome-profile"
    if not PROFILE_DIR.exists() and old_profile.is_dir():
        if chrome_pids_using(old_profile):
            raise MigrationBlocked(
                "旧的 InstSci 浏览器仍在使用 ~/.instsci 的登录资料，无法安全复制。"
                "请关闭所有 InstSci/CloakBrowser 浏览器窗口后重新运行同一命令。")
        log("[准备] 首次运行：发现本机已有 InstSci 的登录资料，复制一份过来（只读取，不改动原目录）…")
        shutil.copytree(old_profile, PROFILE_DIR,
                        ignore=lambda _d, names: {n for n in names if n in _PROFILE_SKIP})
    old_cookies = OLD_INSTSCI_HOME / "carsi_cookies"
    new_cookies = INSTSCI_HOME / "carsi_cookies"
    if not new_cookies.exists() and old_cookies.is_dir():
        shutil.copytree(old_cookies, new_cookies)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)


def load_instsci_config():
    """InstSci Config pointed entirely at the cache directory. Never saved to ~/.instsci."""
    import instsci.config as instsci_config

    instsci_config.DEFAULT_BASE_DIR = INSTSCI_HOME
    config = instsci_config.Config.load(INSTSCI_HOME / "config.json")
    for key, value in _forced_paths().items():
        setattr(config, key, value)
    return config


def institution_of(config) -> str:
    for value in (config.carsi_idp_name, config.institution_name_zh, config.institution_name_en, config.school):
        if str(value or "").strip():
            return str(value).strip()
    return ""


def institution_aliases(config, primary: str = "") -> tuple[str, ...]:
    values = [primary, config.carsi_idp_name, config.institution_name_en, config.institution_name_zh, config.school]
    return tuple(dict.fromkeys(str(v).strip() for v in values if str(v or "").strip()))


def path_has_reparse_point(path: Path, stop_at: Path) -> bool:
    """True when path or any parent up to stop_at is a symlink/junction."""
    import stat

    current = path
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return True
        if current == stop_at or current.parent == current:
            return False
        current = current.parent


def safe_rmtree(target: Path, boundary: Path) -> list[str]:
    """Delete a directory owned by this tool; returns residual paths (empty on success)."""
    target = target.resolve()
    boundary = boundary.resolve()
    if target == boundary or not target.is_relative_to(boundary):
        raise ValueError(f"拒绝删除边界外的目录: {target}")
    if not target.exists():
        return []
    if path_has_reparse_point(target, boundary):
        raise ValueError(f"目录含链接/重解析点，停止清理: {target}")
    import stat

    for path in target.rglob("*"):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"目录含链接/重解析点，停止清理: {path}")
    for attempt in range(5):
        shutil.rmtree(target, ignore_errors=True)
        if not target.exists():
            return []
        time.sleep(1 + attempt)
    return [str(p) for p in target.rglob("*")][:20] or [str(target)]


def dir_size(path: Path) -> int:
    total = 0
    if path.exists():
        for item in path.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                pass
    return total
