"""Local Zotero access: preflight, DOI dedupe, native-recognition import and verification.

Import path (verified 2026-10-11/12): connector saveStandaloneAttachment -> updateSession to the
target collection -> getRecognizedItem -> locate the new stored attachment by SHA-256.

Papers Zotero already has (Zotero 10+, only with the user's permission): Writer puts the item into the
chosen collection, or attaches the PDF to it when it has none, through the local API's write methods.
"""
from __future__ import annotations

import sys
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "http://127.0.0.1:23119"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ZOTERO_EXE_CANDIDATES = (
    Path(r"C:\Program Files\Zotero\zotero.exe"),
    Path(r"C:\Program Files (x86)\Zotero\zotero.exe"),
    Path.home() / "AppData" / "Local" / "Zotero" / "zotero.exe",
)


class ZoteroError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def request(path: str, body=None, headers=None, timeout: float = 20):
    request_headers = {"X-Zotero-Connector-API-Version": "3"}
    request_headers.update(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(API + path, data=body, headers=request_headers)
    with _OPENER.open(req, timeout=timeout) as response:
        raw = response.read()
        if "application/json" in response.headers.get("Content-Type", "") and raw:
            data = json.loads(raw)
        else:
            data = raw.decode("utf-8", errors="replace") if raw else None
        return response.status, data, response.headers


def ping() -> bool:
    try:
        status, _, _ = request("/connector/ping", timeout=5)
        return status == 200
    except Exception:
        return False


def _body(response) -> object:
    raw = response.read()
    if "application/json" in (response.headers.get("Content-Type", "") or "") and raw:
        try:
            return json.loads(raw)
        except ValueError:
            pass
    return raw.decode("utf-8", errors="replace") if raw else None


def send(method: str, path: str, body=None, headers=None, timeout: float = 60):
    """Like request() for writes: any method, and an HTTP error comes back as its status instead of an exception."""
    request_headers = dict(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(API + path, data=body, headers=request_headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as response:
            return response.status, _body(response), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, _body(exc), exc.headers


WRITE_MIN_VERSION = (10,)  # the local API accepts changes from Zotero 10 on
APP_LABEL = "文献下载工具"    # how Zotero's permission dialog names us


def version() -> tuple[int, ...]:
    """Zotero's version, e.g. (10, 0, 10); () when it is not running."""
    try:
        _, _, headers = request("/connector/ping", timeout=5)
    except Exception:
        return ()
    return tuple(int(n) for n in re.findall(r"\d+", headers.get("X-Zotero-Version", "") or "")[:3])


def server_id() -> str:
    _, _, headers = request("/api/", timeout=10)
    return headers.get("Zotero-Server-ID", "")


class WriteRefused(RuntimeError):
    """Zotero no longer accepts our key (the user cleared the permission in Zotero)."""


def authorize(timeout: float = 600) -> dict:
    """Ask for permission to change the library: Zotero shows its own dialog, and the user answers there.

    The buttons are 允许 (one change only), 始终允许 and 拒绝; only 始终允许 gives a key that lasts.
    Returns {"key", "remember", "server_id"}, {"denied": True} or {"busy": seconds} (Zotero allows five
    dialogs a minute). Raises ZoteroError when Zotero cannot be asked (not running, older than 10).
    """
    current = version()
    if not current:
        raise ZoteroError("Zotero 没有运行，请先打开 Zotero。")
    if current < WRITE_MIN_VERSION:
        raise ZoteroError(f"Zotero {'.'.join(map(str, current))} 还不能让其他程序修改文库，需要 Zotero 10 或更新的版本。")
    instance = server_id()
    status, data, headers = send("POST", "/api/local/authorize", {"appName": APP_LABEL},
                                 {"Zotero-Server-ID": instance}, timeout=timeout)
    if status == 200 and isinstance(data, dict) and data.get("key"):
        return {"key": str(data["key"]), "remember": bool(data.get("remember")), "server_id": instance}
    if status == 403 and isinstance(data, dict) and data.get("denied"):
        return {"denied": True}
    if status == 429:
        return {"busy": int(headers.get("Retry-After", "60") or 60)}
    raise ZoteroError(f"Zotero 没有给出授权（HTTP {status}：{str(data)[:120]}）")


def stored_path(key: str) -> Path:
    _, value, _ = request(f"/api/users/0/items/{key}/file/view/url")
    parsed = urllib.parse.urlsplit(str(value).strip())
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        raise ZoteroError("附件不指向本机文件")
    return Path(urllib.request.url2pathname(parsed.path)).resolve()


def attachment_name(parent: dict) -> str:
    """File name in Zotero's own style, "Author et al. - 2020 - Title.pdf" (safe on Windows, not too long)."""
    data, meta = parent.get("data", {}), parent.get("meta", {})
    year = re.search(r"\b(1[5-9]|20)\d\d\b", str(meta.get("parsedDate") or data.get("date") or ""))
    parts = [str(meta.get("creatorSummary") or "").strip(), year.group(0) if year else "",
             str(data.get("title") or "").strip()[:100]]
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", " - ".join(p for p in parts if p))
    name = re.sub(r"\s+", " ", name).strip(" .")
    return (name[:150].rstrip(" .") or "PDF") + ".pdf"


class Writer:
    """Changes to "我的文库" through the local API (Zotero 10+), with the key the user granted (始终允许)."""

    def __init__(self, key: str, instance: str) -> None:
        self.key, self.instance = key, instance

    def send(self, method: str, path: str, body=None, headers=None, timeout: float = 60):
        merged = {"Zotero-API-Key": self.key, "Zotero-Server-ID": self.instance}
        merged.update(headers or {})
        status, data, response_headers = send(method, path, body, merged, timeout)
        if status == 401:
            raise WriteRefused("Zotero 不再接受本工具的修改（可能在 Zotero 设置里清除了写入授权），需要重新授权")
        return status, data, response_headers

    def works(self) -> bool:
        """Is the key still accepted? An empty list passes the key check and then changes nothing (400)."""
        try:
            status, _, _ = self.send("POST", "/api/users/0/items", [])
        except WriteRefused:
            return False
        return status == 400

    def add_to_collection(self, item_key: str, collection_key: str) -> bool:
        """Put the item into the collection as well; the collections it is in stay. False: it already was there."""
        for _ in range(3):
            _, item, _ = request(f"/api/users/0/items/{item_key}?format=json")
            collections = list(item["data"].get("collections") or [])
            if collection_key in collections:
                return False
            version = item.get("version", item["data"].get("version", 0))
            status, data, _ = self.send("PATCH", f"/api/users/0/items/{item_key}",
                                        {"collections": collections + [collection_key]},
                                        {"If-Unmodified-Since-Version": str(version)})
            if status in (200, 204):
                return True
            if status != 412:  # 412: changed meanwhile, read it again
                raise ZoteroError(f"Zotero 没有接受修改（HTTP {status}：{str(data)[:120]}）")
        raise ZoteroError("这个条目一直在被修改，没能加进分类")

    def attach_pdf(self, parent_key: str, pdf: Path, filename: str) -> dict:
        """Store the PDF as a new attachment of an existing item, as Zotero's "添加附件 → 文件" would."""
        content = pdf.read_bytes()
        status, data, _ = self.send("POST", "/api/users/0/items", [{
            "itemType": "attachment", "parentItem": parent_key, "linkMode": "imported_file", "title": "PDF",
            "contentType": "application/pdf", "filename": filename, "tags": [], "relations": {}}])
        created = ((data.get("successful") or {}).get("0") or {}) if isinstance(data, dict) else {}
        if status != 200 or not created.get("key"):
            failed = ((data.get("failed") or {}).get("0") or {}) if isinstance(data, dict) else {}
            raise ZoteroError(f"Zotero 没有建立附件（HTTP {status}：{failed.get('message') or str(data)[:120]}）")
        key = created["key"]
        try:
            form = {"Content-Type": "application/x-www-form-urlencoded", "If-None-Match": "*"}
            fields = {"md5": hashlib.md5(content).hexdigest(), "filename": filename, "filesize": str(len(content)),
                      "mtime": str(int(pdf.stat().st_mtime * 1000))}
            status, upload, _ = self.send("POST", f"/api/users/0/items/{key}/file",
                                          urllib.parse.urlencode(fields).encode("ascii"), form)
            if status != 200 or not isinstance(upload, dict):
                raise ZoteroError(f"Zotero 没有接收文件（HTTP {status}：{str(upload)[:120]}）")
            if not upload.get("exists"):
                target = urllib.parse.urlsplit(str(upload["url"]))
                body = str(upload.get("prefix") or "").encode("utf-8") + content + str(upload.get("suffix") or "").encode("utf-8")
                status, data, _ = send("POST", target.path + (f"?{target.query}" if target.query else ""), body,
                                       {"Content-Type": str(upload.get("contentType") or "application/pdf")}, timeout=300)
                if status != 201:
                    raise ZoteroError(f"上传文件到 Zotero 失败（HTTP {status}：{str(data)[:120]}）")
                status, data, _ = self.send("POST", f"/api/users/0/items/{key}/file",
                                            urllib.parse.urlencode({"upload": upload["uploadKey"]}).encode("ascii"), form)
                if status != 204:
                    raise ZoteroError(f"Zotero 没有登记上传的文件（HTTP {status}：{str(data)[:120]}）")
            path = stored_path(key)
            if not path.is_file() or sha256_file(path) != hashlib.sha256(content).hexdigest():
                raise ZoteroError("Zotero 里保存的文件和下载的文件不一致")
        except Exception:
            self.delete(key)  # leave no empty attachment behind
            raise
        return {"attachment_key": key, "stored_path": str(path)}

    def delete(self, key: str) -> None:
        try:
            _, item, _ = request(f"/api/users/0/items/{key}?format=json")
            self.send("DELETE", f"/api/users/0/items/{key}",
                      headers={"If-Unmodified-Since-Version": str(item.get("version", item["data"].get("version", 0)))})
        except Exception:
            pass


def find_zotero_exe() -> Path | None:
    for candidate in ZOTERO_EXE_CANDIDATES:
        if candidate.exists():
            return candidate
    try:  # installed somewhere else: ask the registry
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\zotero.exe") as key:
                    path = Path(str(winreg.QueryValue(key, None)).strip('"'))
                    if path.exists():
                        return path
            except OSError:
                pass
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Zotero\Zotero") as root:
                    version = winreg.EnumKey(root, 0)
                    with winreg.OpenKey(root, version + r"\Main") as main:
                        path = Path(str(winreg.QueryValueEx(main, "PathToExe")[0]))
                        if path.exists():
                            return path
            except OSError:
                pass
    except ImportError:
        pass
    return None


def wait_until_ready(seconds: int = 90) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ping():
            try:
                request("/api/", timeout=5)
                return True
            except Exception:
                pass
        time.sleep(2)
    return False


class Zotero:
    def __init__(self, collection_name: str = "") -> None:
        self.collection_name = collection_name  # "" = whatever is selected in Zotero when the run starts
        self.collection_label = collection_name
        self.server_id = ""
        self.collection_key = ""
        self.connector_target = ""

    def preflight(self) -> None:
        try:
            _, _, headers = request("/api/")
        except urllib.error.HTTPError as exc:
            raise ZoteroError("Zotero 本地 API 未启用：请在 Zotero 设置 → 高级 中勾选"
                              "“允许此计算机上的其他应用程序与 Zotero 通信”。") from exc
        self.server_id = headers.get("Zotero-Server-ID", "")
        collections = self._all("/api/users/0/collections?format=json")
        _, selected, _ = request("/connector/getSelectedCollection", {})
        if selected.get("libraryID") != 1:
            raise ZoteroError("Zotero 当前选中的是群组文库。请在 Zotero 左侧点一下“我的文库”"
                              "（或其中的某个分类），然后重新开始。")
        if not selected.get("libraryEditable") or not selected.get("filesEditable"):
            raise ZoteroError("Zotero 当前文库不可编辑或不允许保存文件。")
        if not self.collection_name:  # follow the user's current selection
            if selected.get("id"):
                self.collection_label = str(selected.get("name") or "")
                self.connector_target = f"C{selected['id']}"
                same = [c for c in collections if c["data"].get("name") == self.collection_label]
                self.collection_key = same[0]["key"] if len(same) == 1 else ""
            else:
                self.collection_label = str(selected.get("libraryName") or "我的文库")
                self.connector_target, self.collection_key = "L1", ""
            return
        matches = [c for c in collections if c["data"].get("name") == self.collection_name]
        if not matches:
            raise ZoteroError(f"“我的文库”中没有名为“{self.collection_name}”的分类，请先在 Zotero 中新建它。")
        if len(matches) > 1:
            raise ZoteroError(f"“我的文库”中有 {len(matches)} 个同名分类“{self.collection_name}”，请改名使其唯一。")
        self.collection_key = matches[0]["key"]
        targets = [t for t in selected.get("targets", []) if t.get("name") == self.collection_name
                   and str(t.get("id", "")).startswith("C")]
        if len(targets) != 1:
            raise ZoteroError(f"无法唯一定位分类“{self.collection_name}”的保存目标。")
        self.connector_target = targets[0]["id"]

    def _all(self, path: str) -> list:
        items: list = []
        start = 0
        joiner = "&" if "?" in path else "?"
        while True:
            _, batch, headers = request(f"{path}{joiner}limit=100&start={start}")
            items.extend(batch or [])
            total = int(headers.get("Total-Results", len(items)) or len(items))
            start += 100
            if not batch or start >= total:
                return items

    def instance_unchanged(self) -> bool:
        _, _, headers = request("/api/")
        return headers.get("Zotero-Server-ID", "") == self.server_id

    # ------------------------------------------------------------------ dedupe
    def find_doi(self, doi: str) -> list[dict]:
        quoted = urllib.parse.quote(doi, safe="")
        _, items, _ = request(f"/api/users/0/items?format=json&qmode=everything&limit=100&q={quoted}")
        wanted = doi.casefold()
        found = []
        for item in items or []:
            data = item.get("data", {})
            if data.get("itemType") in ("attachment", "note", "annotation"):
                continue
            extra_dois = [line.split(":", 1)[1].strip().casefold()
                          for line in str(data.get("extra", "")).splitlines()
                          if line.lower().startswith("doi:")]
            if data.get("DOI", "").strip().casefold() == wanted or wanted in extra_dois:
                found.append(item)
        return found

    def describe_existing(self, item: dict) -> dict:
        key = item["key"]
        _, children, _ = request(f"/api/users/0/items/{key}/children?format=json")
        pdfs = [c for c in children or [] if c["data"].get("contentType") == "application/pdf"]
        stored = [c for c in pdfs if c["data"].get("linkMode") in ("imported_file", "imported_url")]
        return {"key": key, "title": item["data"].get("title", ""),
                "has_stored_pdf": bool(stored),
                "has_pdf": any(c["data"].get("linkMode") in ("imported_file", "imported_url", "linked_file") for c in pdfs),
                "in_collection": not self.collection_key or self.collection_key in item["data"].get("collections", []),
                "item_link": f"zotero://select/library/items/{key}"}

    # ------------------------------------------------------------------ import
    def snapshot_keys(self) -> list[str]:
        status, data, _ = request("/api/users/0/items?format=versions", timeout=60)
        if status != 200 or not isinstance(data, dict):
            raise ZoteroError("无法读取 Zotero 条目快照")
        return sorted(data)

    def import_pdf(self, pdf: Path, doi: str, session_id: str, log) -> dict:
        _, selected, _ = request("/connector/getSelectedCollection", {})
        if selected.get("libraryID") != 1 or not selected.get("filesEditable"):
            raise ZoteroError("Zotero 当前选中的不是“我的文库”，请点一下“我的文库”后重新开始。")
        metadata = {"sessionID": session_id, "title": pdf.name, "url": "https://doi.org/" + doi}
        status, result, _ = request("/connector/saveStandaloneAttachment", pdf.read_bytes(),
                                    {"Content-Type": "application/pdf",
                                     "X-Metadata": json.dumps(metadata, ensure_ascii=True)}, timeout=180)
        if status != 201:
            raise ZoteroError(f"Zotero 未创建附件（HTTP {status}）")
        session = {"sessionID": session_id, "target": self.connector_target}
        request("/connector/updateSession", session, timeout=30)
        recognition: dict
        try:
            status, value, _ = request("/connector/getRecognizedItem", {"sessionID": session_id}, timeout=200)
            recognition = {"status": status, "result": value}
        except Exception as exc:
            recognition = {"status": "timeout", "error": type(exc).__name__}
        request("/connector/updateSession", session, timeout=30)
        return {"can_recognize": (result or {}).get("canRecognize") if isinstance(result, dict) else None,
                "recognition": recognition}

    def stored_path(self, key: str) -> Path:
        return stored_path(key)

    def reconcile(self, keys_before: list[str], sha256: str, doi: str, temp_root: Path,
                  wait_seconds: int = 30) -> dict:
        """Find the stored copy of this PDF among items created since the snapshot."""
        before = set(keys_before)
        deadline = time.monotonic() + wait_seconds
        last_error = ""
        while True:
            try:
                return self._reconcile_once(before, sha256, doi, temp_root)
            except Exception as exc:  # recognition may still be moving the file
                last_error = str(exc) if isinstance(exc, ZoteroError) else f"{type(exc).__name__}: {exc}"
            if time.monotonic() >= deadline:
                raise ZoteroError(last_error)
            time.sleep(3)

    def _reconcile_once(self, before: set[str], sha256: str, doi: str, temp_root: Path) -> dict:
        new_keys = sorted(set(self.snapshot_keys()) - before)
        items = []
        for start in range(0, len(new_keys), 50):
            _, batch, _ = request("/api/users/0/items?format=json&itemKey=" + ",".join(new_keys[start:start + 50]))
            items.extend(batch or [])
        candidates = []
        for item in items:
            data = item["data"]
            if data.get("itemType") != "attachment" or data.get("contentType") != "application/pdf":
                continue
            if data.get("linkMode") not in ("imported_file", "imported_url"):
                continue
            path = self.stored_path(item["key"])
            if path.is_relative_to(temp_root.resolve()):
                continue
            if path.is_file() and sha256_file(path) == sha256:
                candidates.append((item, path))
        if len(candidates) != 1:
            raise ZoteroError(f"未能唯一定位新保存的 PDF（找到 {len(candidates)} 个）")
        attachment, path = candidates[0]
        parent_key = attachment["data"].get("parentItem", "")
        parent = None
        if parent_key:
            _, parent, _ = request(f"/api/users/0/items/{parent_key}?format=json")
        holder = parent or attachment
        parent_doi = (parent or {}).get("data", {}).get("DOI", "").strip()
        return {
            "attachment_key": attachment["key"],
            "parent_key": parent_key,
            "stored_path": str(path),
            "link_mode": attachment["data"].get("linkMode"),
            "collection_ok": not self.collection_key or self.collection_key in holder["data"].get("collections", []),
            "native_title": (parent or {}).get("data", {}).get("title", ""),
            "native_doi": parent_doi,
            "doi_match": bool(parent) and parent_doi.casefold() == doi.casefold(),
            "item_link": "zotero://select/library/items/" + (parent_key or attachment["key"]),
        }


def diagnose(collection_name: str = "") -> list[dict]:
    """Step-by-step connection check: [{"name", "ok", "detail"}], stopping at the first failure."""
    exe = find_zotero_exe()
    running = ping()
    steps = [{"name": "电脑上装了 Zotero", "ok": bool(exe) or running,
              "detail": str(exe or "") if (exe or running) else "没有找到 Zotero。请到 zotero.org 下载安装 Zotero 7 或更新的版本。"}]
    if not (exe or running):
        return steps
    steps.append({"name": "Zotero 正在运行", "ok": running,
                  "detail": "" if running else "请打开 Zotero。（开始下载时程序也会自动打开它。）"})
    if not running:
        return steps
    try:
        request("/api/")
        allowed = True
    except Exception:
        allowed = False
    steps.append({"name": "Zotero 允许本机程序访问", "ok": allowed,
                  "detail": "" if allowed else "在 Zotero 里打开“编辑 → 设置 → 高级”，勾选"
                                               "“允许此计算机上的其他应用程序与 Zotero 通信”，然后点“重新检测”。"})
    if not allowed:
        return steps
    try:
        zotero = Zotero(collection_name)
        zotero.preflight()
        steps.append({"name": "保存位置", "ok": True,
                      "detail": f"文献会保存到“{zotero.collection_label}”" + ("" if collection_name else "（Zotero 里当前选中的位置）")})
    except ZoteroError as exc:
        steps.append({"name": "保存位置", "ok": False, "detail": str(exc)})
    except Exception as exc:
        steps.append({"name": "保存位置", "ok": False, "detail": f"{type(exc).__name__}: {exc}"})
    return steps