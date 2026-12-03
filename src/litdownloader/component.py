r"""The browser component: CloakBrowser's Chromium (a ~540 MB archive), downloaded once.

CloakBrowser would fetch it by itself on the first launch, through whatever proxy the download
browser uses, in one go. We fetch it before the browser starts instead, so that
- it has its own network choice (settings "component_proxy", see common.data_routes): by default
  the Windows proxy when one is set, then a direct connection, while the download browser itself may
  stay direct for the school and the publishers;
- an interrupted download continues where it stopped (HTTP range requests), with retries, progress,
  speed and time left, and can be stopped and resumed later;
- people with a poor connection can import an archive or a folder they got elsewhere.

The archive is checked the way CloakBrowser checks it: the release's SHA256SUMS must carry a valid
Ed25519 signature from CloakBrowser's pinned keys, declare the version we need, and list the archive's
SHA-256. It is unpacked to <browser folder>\chromium-<version>, exactly where CloakBrowser looks.

Progress goes to common.COMPONENT_STATE (read by the window) and to the `log` callback.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import time
import uuid
import zipfile
from collections import deque
from pathlib import Path

from . import common

MiB = 1024 * 1024
APPROX_ARCHIVE = 540 * MiB
APPROX_UNPACKED = 600 * MiB  # measured with 146.0.7680.177.5: 536 MB archive, 536 MB unpacked
SLOW = 300 * 1024             # bytes per second below which the download counts as slow
SLOW_AFTER = 60               # seconds of a route's download before slowness is pointed out
CHUNK = 64 * 1024
ACTIVE = ("downloading", "verifying", "extracting", "importing")
SLOW_HINT = ("下载很慢。可以在“设置 → 网络”里改“下载浏览器组件”的联网方式（例如跟随系统代理或指定代理），"
             "或在别处下载好后在“设置 → 浏览器组件”里导入；停止后再开始会从中断处继续。")


class ComponentError(RuntimeError):
    """The component could not be downloaded or imported; the text says why and what to do."""


class Stopped(Exception):
    """Stopped on request; a partial download is kept and continues next time."""


class _Interrupted(Exception):
    """A network failure during the archive download (progressed: some bytes arrived first)."""

    def __init__(self, message: str, progressed: bool) -> None:
        super().__init__(message)
        self.progressed = progressed


# --------------------------------------------------------------------------- what is needed

def version() -> str:
    """The Chromium build this CloakBrowser wrapper uses on this platform."""
    from cloakbrowser.config import get_chromium_version

    return get_chromium_version()


def archive_name() -> str:
    from cloakbrowser.config import get_archive_name

    return get_archive_name()


def release_page(v: str | None = None) -> str:
    return f"https://github.com/CloakHQ/cloakbrowser/releases/tag/chromium-v{v or version()}"


def _bases(v: str) -> list[str]:
    return [f"https://cloakbrowser.dev/chromium-v{v}", f"https://github.com/CloakHQ/cloakbrowser/releases/download/chromium-v{v}"]


def target_dir(folder: Path | None = None, v: str | None = None) -> Path:
    return Path(folder or common.browser_dir()) / f"chromium-{v or version()}"


def installed(folder: Path | None = None) -> bool:
    """Whether the build this program needs is ready in the browser folder."""
    return (target_dir(folder) / "chrome.exe").is_file()


def describe(folder: Path | None = None) -> str:
    folder = Path(folder or common.browser_dir())
    if installed(folder):
        return f"已就绪（版本 {version()}）"
    others = sorted(p.parent.name for p in folder.glob("chromium-*/chrome.exe"))
    part = _part_path(folder, version())
    text = "尚未下载"
    if others:
        text = f"需要新版本 {version()}（现有 {others[-1].removeprefix('chromium-')}）"
    if part.exists() and part.stat().st_size >= MiB:
        text += f"，已下载 {part.stat().st_size / MiB:.0f} MB，会从这里继续"
    return text


def _part_path(folder: Path, v: str) -> Path:
    return Path(folder) / f"{archive_name()}.{v}.part"


# --------------------------------------------------------------------------- progress

class Progress:
    """Writes COMPONENT_STATE about once a second and a log line every 15 s (or at stage changes)."""

    def __init__(self, log, action: str, v: str, folder: Path) -> None:
        self.log, self.v, self.folder = log, v, folder
        self.data = {"pid": os.getpid(), "action": action, "state": "", "version": v, "folder": str(folder),
                     "route": "", "done": 0, "total": 0, "speed": 0, "eta": 0, "slow": False, "message": ""}
        self.samples: deque = deque()
        self.written = 0.0
        self.logged = time.monotonic()  # the first progress line after 15 s, when there is a speed to tell
        self.route_started = time.monotonic()
        self.slow_told = False

    def stage(self, state: str, message: str = "", log: bool = True) -> None:
        self.data.update(state=state, message=message)
        if state not in ("downloading",):
            self.data.update(speed=0, eta=0)
        self.write()
        if message and log:
            self.log(f"[浏览器组件] {message}")

    def route(self, label: str) -> None:
        self.data["route"] = label
        self.samples.clear()
        self.route_started = self.logged = time.monotonic()
        self.slow_told = False

    def update(self, done: int, total: int) -> None:
        now = time.monotonic()
        if not self.samples:
            self.logged = now  # first data of this route: the first progress line 15 s from here
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > 20:
            self.samples.popleft()
        first_t, first_done = self.samples[0]
        speed = (done - first_done) / (now - first_t) if now - first_t >= 2 else 0
        self.data.update(state="downloading", done=done, total=total, speed=int(speed),
                         eta=int((total - done) / speed) if speed and total > done else 0)
        if now - self.route_started > SLOW_AFTER and len(self.samples) > 2 and now - first_t >= 15:
            self.data["slow"] = speed < SLOW
            if self.data["slow"] and not self.slow_told:
                self.slow_told = True
                self.log(f"[浏览器组件] {SLOW_HINT}")
        if now - self.written >= 1:
            self.write()
        if now - self.logged >= 15:
            self.logged = now
            self.log(f"[浏览器组件] {progress_text(self.data)}")

    def write(self) -> None:
        self.written = time.monotonic()
        self.data["updated"] = common.now_iso()
        try:
            common.write_json(common.COMPONENT_STATE, self.data)
        except OSError:
            pass


def _duration(seconds: int) -> str:
    if seconds >= 3600:
        return f"{seconds // 3600} 小时 {seconds % 3600 // 60} 分钟"
    if seconds >= 90:
        return f"{round(seconds / 60)} 分钟"
    return f"{max(seconds, 1)} 秒"


def progress_text(data: dict) -> str:
    """'已下载 190 / 536 MB（35%），2.3 MB/s，还要约 3 分钟 · 经系统代理 …' for logs and the window."""
    state = data.get("state")
    if state != "downloading":
        return str(data.get("message") or "")
    done, total = int(data.get("done") or 0), int(data.get("total") or 0)
    text = f"已下载 {done / MiB:.0f}" + (f" / {total / MiB:.0f} MB（{done * 100 // total}%）" if total else " MB")
    speed = int(data.get("speed") or 0)
    if speed:
        text += f"，{speed / MiB:.1f} MB/s" if speed >= MiB / 10 else f"，{speed / 1024:.0f} KB/s"
        if data.get("eta"):
            text += f"，还要约 {_duration(int(data['eta']))}"
    if data.get("route"):
        text += f" · {data['route']}"
    return text


# --------------------------------------------------------------------------- network

class _Route:
    def __init__(self, kind: str, label: str, proxy: str) -> None:
        self.kind, self.label, self.proxy = kind, label, proxy


def routes(choice: dict | None = None) -> list[_Route]:
    return [_Route(*route) for route in common.data_routes(choice=choice)]


def _client(route: _Route):
    import httpx

    if route.proxy.lower().startswith("socks"):
        try:
            import socksio  # noqa: F401
        except ImportError:
            raise ComponentError("下载浏览器组件不支持 socks 代理，请改填 http 代理地址（代理软件一般也提供 http 端口）")
    return httpx.Client(proxy=route.proxy or None, trust_env=False, follow_redirects=True,
                        timeout=httpx.Timeout(connect=20.0, read=60.0, write=20.0, pool=20.0),
                        headers={"User-Agent": f"{common.APP_NAME}/{common.VERSION}"})


def _reason(exc: BaseException) -> str:
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return f"服务器返回 {exc.response.status_code}"
    if isinstance(exc, httpx.ProxyError):
        return f"代理出错（{exc}）"
    if isinstance(exc, httpx.ConnectTimeout):
        return "连接超时"
    if isinstance(exc, httpx.ReadTimeout):
        return "60 秒没有收到数据"
    if isinstance(exc, httpx.ConnectError):
        return f"连不上（{str(exc)[:80]}）"
    return f"{type(exc).__name__}: {str(exc)[:100]}"


def fetch_manifest(client, v: str) -> tuple[bytes, bytes]:
    """(SHA256SUMS, SHA256SUMS.sig) of release v, both from the same server."""
    last: BaseException | None = None
    for base in _bases(v):
        try:
            sums = client.get(f"{base}/SHA256SUMS")
            sums.raise_for_status()
            sig = client.get(f"{base}/SHA256SUMS.sig")
            sig.raise_for_status()
            return sums.content, sig.content
        except Exception as exc:  # next server
            last = exc
    raise last or RuntimeError("no server")


def expected_sha256(manifest: bytes, signature: bytes, v: str) -> str:
    """The archive's SHA-256 from a signed manifest; ComponentError unless it is CloakBrowser's own for v."""
    from cloakbrowser.config import BINARY_SIGNING_PUBKEYS
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        raw = base64.b64decode(signature.strip(), validate=True)
    except Exception:
        raise ComponentError("校验文件 SHA256SUMS.sig 的格式不对")
    for key in BINARY_SIGNING_PUBKEYS:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(raw, manifest)
            break
        except Exception:
            continue
    else:
        raise ComponentError("SHA256SUMS 的签名不对：它不是 CloakBrowser 官方发布的文件")
    text = manifest.decode("utf-8", errors="replace")
    declared = next((line.strip()[len("version="):].strip() for line in text.splitlines()
                     if line.strip().startswith("version=")), "")
    if declared != v:
        raise ComponentError(f"这是 {declared or '未知版本'} 的校验文件，本程序需要 {v} 版")
    name = archive_name()
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].strip().lstrip("*") == name and len(parts[0]) == 64:
            return parts[0].lower()
    raise ComponentError(f"校验文件里没有 {name}")


def sha256_of(path: Path, progress: Progress | None = None) -> str:
    digest = hashlib.sha256()
    total = max(1, path.stat().st_size)
    done = 0
    last = time.monotonic()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(4 * MiB), b""):
            digest.update(block)
            done += len(block)
            if progress is not None and time.monotonic() - last >= 1:
                last = time.monotonic()
                progress.stage("verifying", f"正在校验…{done * 100 // total}%", log=False)
    return digest.hexdigest().lower()


def _fetch_archive(client, part: Path, v: str, progress: Progress, should_stop) -> None:
    """Fetch the archive into `part`, continuing what is already there. Raises _Interrupted."""
    import httpx

    have = part.stat().st_size if part.exists() else 0
    start_have = have
    last: BaseException | None = None
    for base in _bases(v):
        url = f"{base}/{archive_name()}"
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 416 and have:  # nothing after `have`: complete or stale
                    total = int((response.headers.get("content-range") or "*/0").rsplit("/", 1)[-1] or 0)
                    if total and have == total:
                        return
                    part.unlink(missing_ok=True)
                    raise _Interrupted("已下载的部分和服务器上的文件对不上，重新下载", progressed=True)
                response.raise_for_status()
                if response.status_code == 206:
                    span = (response.headers.get("content-range") or "").replace("bytes", "").strip()
                    first, _, total_text = span.partition("/")
                    if int(first.split("-")[0] or -1) != have:
                        part.unlink(missing_ok=True)
                        raise _Interrupted("服务器没有从中断处继续，重新下载", progressed=True)
                    total, mode = int(total_text or 0), "ab"
                else:  # 200: the whole file again
                    total, mode, have = int(response.headers.get("content-length") or 0), "wb", 0
                free = shutil.disk_usage(part.parent).free
                if free < (total - have) + APPROX_UNPACKED + 100 * MiB:
                    raise ComponentError(
                        f"磁盘空间不够：{part.parent} 所在的磁盘只剩 {free / 1e9:.1f} GB，下载并解压浏览器组件需要约 "
                        f"{((total - have) + APPROX_UNPACKED) / 1e9:.1f} GB。可以在“设置 → 浏览器组件”里把它放到别的磁盘。")
                with open(part, mode) as stream:
                    for chunk in response.iter_bytes():  # as it arrives: nothing held back when the line drops
                        stream.write(chunk)
                        have += len(chunk)
                        progress.update(have, total)
                        if should_stop():
                            raise Stopped()
                if total and have < total:
                    raise _Interrupted(f"连接提前断开（{have / MiB:.0f} / {total / MiB:.0f} MB）", progressed=True)
                progress.update(have, total or have)
                return
        except (Stopped, ComponentError, _Interrupted):
            raise
        except (httpx.HTTPError, OSError) as exc:
            last = exc
            now = part.stat().st_size if part.exists() else 0
            if now > start_have:  # it was working: retry the same way rather than another server
                raise _Interrupted(_reason(exc), progressed=True) from exc
    raise _Interrupted(_reason(last) if last else "下载失败", progressed=False)


def _sleep(seconds: float, should_stop) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if should_stop():
            raise Stopped()
        time.sleep(0.5)


def _download(folder: Path, choice: dict | None, log, should_stop, progress: Progress) -> None:
    v = version()
    part = _part_path(folder, v)
    plan = routes(choice)
    errors: list[str] = []
    verified_once = False
    index = 0
    while index < len(plan):
        route = plan[index]
        last_route = index == len(plan) - 1
        progress.route(route.label)
        try:
            client = _client(route)
        except ComponentError as exc:
            errors.append(f"{route.label}：{exc}")
            index += 1
            continue
        with client:
            try:
                expected = expected_sha256(*fetch_manifest(client, v), v)
            except ComponentError:
                raise
            except Exception as exc:
                errors.append(f"{route.label}：{_reason(exc)}")
                log(f"[浏览器组件] {route.label}：{_reason(exc)}" + ("，改用下一种方式…" if not last_route else ""))
                index += 1
                continue
            have = part.stat().st_size if part.exists() else 0
            progress.stage("downloading", f"开始下载（{route.label}）" if have < MiB else
                           f"从 {have / MiB:.0f} MB 处继续下载（{route.label}）")
            failures = 0
            while True:
                try:
                    _fetch_archive(client, part, v, progress, should_stop)
                    break
                except _Interrupted as exc:
                    failures = 0 if exc.progressed else failures + 1
                    if failures >= (6 if last_route else 2):
                        errors.append(f"{route.label}：{exc}")
                        break
                    wait = min(30, 3 * 2 ** failures)
                    have = part.stat().st_size if part.exists() else 0
                    log(f"[浏览器组件] 下载中断：{exc}。{wait} 秒后" + (f"从 {have / MiB:.0f} MB 处继续…" if have else "重试…"))
                    _sleep(wait, should_stop)
            if not part.exists() or failures >= (6 if last_route else 2):
                if not last_route:
                    log(f"[浏览器组件] {route.label} 下载不下来，改用下一种方式…")
                index += 1
                continue
            progress.stage("verifying", "下载完成，正在校验…")
            if sha256_of(part, progress) != expected:
                part.unlink(missing_ok=True)
                if verified_once:
                    raise ComponentError("下载的文件两次校验都没有通过，已删除。请稍后再试，或在别处下载后导入。")
                verified_once = True
                log("[浏览器组件] 校验没有通过（文件在传输中损坏），重新下载一次…")
                continue
            extract(part, folder, v, progress)
            part.unlink(missing_ok=True)
            return
    raise ComponentError("浏览器组件下载失败：" + "；".join(errors or ["没有可用的联网方式"]) + "。"
                         "可以在“设置 → 网络”里换一种联网方式后重试（已下载的部分会保留），"
                         f"或在别处下载 {archive_name()} 后在“设置 → 浏览器组件”里导入。")


# --------------------------------------------------------------------------- unpack / place

def _replace(staging: Path, target: Path) -> None:
    """Rename a finished staging folder to `target`, moving an incomplete leftover out of the way."""
    if target.exists():
        stale = target.with_name(f"{target.name}.stale-{uuid.uuid4().hex[:8]}")
        target.rename(stale)
        shutil.rmtree(stale, ignore_errors=True)
    for attempt in range(20):
        try:
            staging.rename(target)
            return
        except PermissionError:  # antivirus still reading the new files
            if attempt == 19:
                raise
            time.sleep(0.5)


def _clean_leftovers(folder: Path) -> None:
    for leftover in list(folder.glob("chromium-*.partial-*")) + list(folder.glob("chromium-*.stale-*")):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)


def extract(archive: Path, folder: Path, v: str, progress: Progress) -> Path:
    """Unpack a verified archive into <folder>\\chromium-<v>."""
    target = target_dir(folder, v)
    folder.mkdir(parents=True, exist_ok=True)
    _clean_leftovers(folder)
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        need = sum(member.file_size for member in members)
        free = shutil.disk_usage(folder).free
        if free < need + 50 * MiB:
            raise ComponentError(f"磁盘空间不够：解压需要 {need / 1e9:.1f} GB，{folder} 所在的磁盘只剩 {free / 1e9:.1f} GB。")
        staging = folder / f"chromium-{v}.partial-{uuid.uuid4().hex[:8]}"
        staging.mkdir()
        try:
            done = 0
            last = 0.0
            progress.stage("extracting", "正在解压…")
            for member in members:
                bundle.extract(member, staging)  # zipfile drops absolute paths and ".." itself
                done += member.file_size
                if time.monotonic() - last >= 1:
                    last = time.monotonic()
                    progress.stage("extracting", f"正在解压…{done * 100 // max(need, 1)}%", log=False)
            entries = list(staging.iterdir())
            if len(entries) == 1 and entries[0].is_dir():  # archive with one top folder: use its contents
                inner = entries[0]
                for item in list(inner.iterdir()):
                    shutil.move(str(item), str(staging / item.name))
                inner.rmdir()
            if not (staging / "chrome.exe").is_file():
                raise ComponentError("压缩包里没有 chrome.exe：它不是 Windows 版的浏览器组件")
            _replace(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return target


def exe_version(path: Path) -> str:
    """File version of an .exe, e.g. '146.0.7680.177' ('' when unknown)."""
    try:
        import win32api

        info = win32api.GetFileVersionInfo(str(path), "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return ""


def _copy_folder(source: Path, folder: Path, v: str, progress: Progress) -> Path:
    target = target_dir(folder, v)
    folder.mkdir(parents=True, exist_ok=True)
    _clean_leftovers(folder)
    need = common.dir_size(source)
    free = shutil.disk_usage(folder).free
    if free < need + 50 * MiB:
        raise ComponentError(f"磁盘空间不够：需要 {need / 1e9:.1f} GB，{folder} 所在的磁盘只剩 {free / 1e9:.1f} GB。")
    staging = folder / f"chromium-{v}.partial-{uuid.uuid4().hex[:8]}"
    copied = [0, 0.0]

    def copy(src, dst):
        shutil.copy2(src, dst)
        copied[0] += os.path.getsize(dst)
        if time.monotonic() - copied[1] >= 1:
            copied[1] = time.monotonic()
            progress.stage("importing", f"正在复制…{copied[0] * 100 // max(need, 1)}%", log=False)

    try:
        progress.stage("importing", "正在复制浏览器组件…")
        shutil.copytree(source, staging, copy_function=copy)
        _replace(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def _import(source: Path, folder: Path, choice: dict | None, log, progress: Progress) -> Path:
    v = version()
    if source.is_file():
        if source.suffix.lower() != ".zip":
            raise ComponentError(f"请选择压缩包 {archive_name()}，或解压后的浏览器文件夹")
        sums, sig = source.with_name("SHA256SUMS"), source.with_name("SHA256SUMS.sig")
        if sums.is_file() and sig.is_file():
            expected = expected_sha256(sums.read_bytes(), sig.read_bytes(), v)
            log("[浏览器组件] 用压缩包旁边的 SHA256SUMS 和 SHA256SUMS.sig 校验")
        else:
            expected, errors = "", []
            for route in routes(choice):
                try:
                    with _client(route) as client:
                        expected = expected_sha256(*fetch_manifest(client, v), v)
                    break
                except ComponentError:
                    raise
                except Exception as exc:
                    errors.append(f"{route.label}：{_reason(exc)}")
            if not expected:
                raise ComponentError("无法校验这个压缩包：取不到官方的校验文件（" + "；".join(errors) + "）。"
                                     f"请从 {release_page(v)} 把 SHA256SUMS 和 SHA256SUMS.sig 两个小文件下载到压缩包旁边，再导入一次。")
        progress.stage("verifying", "正在校验压缩包…")
        if sha256_of(source, progress) != expected:
            raise ComponentError(f"这个压缩包不是本程序需要的 {v} 版，或者文件不完整。"
                                 f"请从 {release_page(v)} 下载 {archive_name()}。")
        return extract(source, folder, v, progress)
    if source.is_dir():
        candidates = ([source] if (source / "chrome.exe").is_file() else []) + sorted(
            (p.parent for p in source.glob("chromium-*/chrome.exe")), reverse=True)
        if not candidates:
            raise ComponentError("这个文件夹里没有浏览器组件（找不到 chrome.exe）")
        wanted = ".".join(v.split(".")[:4])
        found = []
        for candidate in candidates:
            named = candidate.name.removeprefix("chromium-") if candidate.name.startswith("chromium-") else ""
            actual = exe_version(candidate / "chrome.exe")
            found.append(named or actual or "未知版本")
            if named == v or (not named and actual == wanted):
                if candidate.resolve() == target_dir(folder, v).resolve():
                    return candidate
                return _copy_folder(candidate, folder, v, progress)
        raise ComponentError(f"这里的浏览器组件是 {'、'.join(found)}，本程序需要 {v} 版。")
    raise ComponentError(f"找不到：{source}")


# --------------------------------------------------------------------------- entry points

def _locked(action: str, work, log, should_stop, wait: bool, folder: Path | None):
    """Run `work(progress)` while holding the component lock. wait=True: when another process holds
    it, follow its progress and return once it is done (or take over when it gives up)."""
    folder = Path(folder or common.browser_dir())
    lock = common.FileLock(common.COMPONENT_LOCK)
    noted = 0.0
    waited = False
    while not lock.acquire():
        if not wait:
            raise ComponentError("另一个窗口正在下载或导入浏览器组件，请等它结束")
        waited = True
        if action == "download" and installed(folder):
            return target_dir(folder)
        if should_stop():
            raise Stopped()
        if time.monotonic() - noted >= 15:
            noted = time.monotonic()
            state = common.read_json(common.COMPONENT_STATE, {}) or {}
            log(f"[浏览器组件] 另一个窗口正在{'导入' if state.get('action') == 'import' else '下载'}："
                f"{progress_text(state) or '…'}")
        time.sleep(1)
    # The stop request stays until the next download starts, so whoever waited for the stopped one
    # stops as well instead of carrying on with it.
    if waited and should_stop():
        lock.release()
        raise Stopped()
    try:
        common.COMPONENT_STOP.unlink(missing_ok=True)  # an old request must not stop this one
        progress = Progress(log, action, version(), folder)
        try:
            result = work(progress)
        except Stopped:
            progress.stage("stopped", "已停止。已下载的部分保留着，下次开始时从中断处继续。", log=False)
            raise
        except ComponentError as exc:
            progress.stage("failed", str(exc), log=False)
            raise
        except Exception as exc:
            progress.stage("failed", f"{type(exc).__name__}: {exc}", log=False)
            raise ComponentError(f"浏览器组件{'导入' if action == 'import' else '下载'}出错：{type(exc).__name__}: {exc}") from exc
        progress.stage("done", f"浏览器组件已就绪（版本 {version()}，位置 {target_dir(folder)}）")
        return result
    finally:
        lock.release()


def _stopper(should_stop):
    return lambda: common.COMPONENT_STOP.exists() or bool(should_stop and should_stop())


def ensure(log=print, should_stop=None, choice: dict | None = None, folder: Path | None = None,
           wait: bool = True) -> Path:
    """Download the component unless it is already there. Raises ComponentError or Stopped."""
    folder = Path(folder or common.browser_dir())
    if installed(folder):
        return target_dir(folder)
    stop = _stopper(should_stop)

    def work(progress: Progress) -> Path:
        if installed(folder):
            return target_dir(folder)
        folder.mkdir(parents=True, exist_ok=True)
        log(f"[浏览器组件] 需要先下载浏览器组件（约 540 MB，只下载这一次），位置 {folder}；"
            f"联网方式：{common.data_proxy_label(choice=choice)}")
        _download(folder, choice, log, stop, progress)
        return target_dir(folder)

    return _locked("download", work, log, stop, wait, folder)


def import_from(source: Path | str, log=print, choice: dict | None = None, folder: Path | None = None) -> Path:
    """Put the component in place from an archive or a folder the user already has."""
    folder = Path(folder or common.browser_dir())
    source = Path(source).expanduser()
    if installed(folder):
        log(f"[浏览器组件] 已经有 {version()} 版，不需要导入。")
        return target_dir(folder)
    stop = _stopper(None)

    def work(progress: Progress) -> Path:
        log(f"[浏览器组件] 导入 {source}")
        return _import(source, folder, choice, log, progress)

    return _locked("import", work, log, stop, False, folder)


def request_stop() -> bool:
    """Ask a running download (any process) to stop; True when one was running."""
    if not common.component_activity():
        return False
    common.COMPONENT_STOP.write_text(common.now_iso(), encoding="utf-8")
    return True


def probe(choice: dict | None = None, seconds: float = 8.0) -> list[tuple[bool, str]]:
    """Network test for the settings window: per route, Crossref and the component's download speed."""
    import concurrent.futures
    import httpx

    v = version()

    def one(route: _Route) -> tuple[bool, str]:
        parts, ok = [], True
        try:
            client = _client(route)
        except ComponentError as exc:
            return False, f"{route.label}：{exc}"
        with client:
            started = time.monotonic()
            try:
                response = client.get("https://api.crossref.org/works?rows=0", timeout=15)
                response.raise_for_status()
                parts.append(f"Crossref 正常（{time.monotonic() - started:.1f} 秒）")
            except Exception as exc:
                ok = False
                parts.append(f"Crossref {_reason(exc)}")
            try:
                got, began = 0, 0.0
                with client.stream("GET", f"{_bases(v)[1]}/{archive_name()}",
                                   headers={"Range": f"bytes=0-{32 * MiB - 1}"}) as response:
                    response.raise_for_status()
                    began = time.monotonic()
                    for chunk in response.iter_bytes(CHUNK):
                        got += len(chunk)
                        if time.monotonic() - began >= seconds:
                            break
                rate = got / max(time.monotonic() - began, 0.001)
                parts.append("组件下载站 " + (f"{rate / MiB:.1f} MB/s" if rate >= MiB / 10 else f"{rate / 1024:.0f} KB/s")
                             + ("（很慢）" if rate < SLOW else ""))
                ok = ok and rate >= SLOW
            except (httpx.HTTPError, OSError) as exc:
                ok = False
                parts.append(f"组件下载站 {_reason(exc)}")
        return ok, f"{route.label}：" + "，".join(parts)

    plan = routes(choice)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(plan)) as pool:
        return list(pool.map(one, plan))
