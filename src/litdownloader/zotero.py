"""Local Zotero access: preflight, DOI dedupe, native-recognition import and verification.

Import path (verified 2026-10-11/12): connector saveStandaloneAttachment -> updateSession to the
target collection -> getRecognizedItem -> locate the new stored attachment by SHA-256.
"""
from __future__ import annotations

import sys
import hashlib
import json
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
        pdfs = [c for c in children or [] if c["data"].get("contentType") == "application/pdf"
                and c["data"].get("linkMode") in ("imported_file", "imported_url")]
        return {"key": key, "title": item["data"].get("title", ""),
                "has_stored_pdf": bool(pdfs),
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
        _, value, _ = request(f"/api/users/0/items/{key}/file/view/url")
        parsed = urllib.parse.urlsplit(str(value).strip())
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise ZoteroError("附件不指向本机文件")
        return Path(urllib.request.url2pathname(parsed.path)).resolve()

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