"""The browser component: signed-manifest check, resumable download, route fallback, import."""
import base64
import hashlib
import http.server
import io
import threading
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from litdownloader import common, component, engine

VERSION = "1.2.3.4.5"
NAME = "cloakbrowser-windows-x64.zip"


def make_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("cloakbrowser-1/chrome.exe", b"MZ" + bytes(range(256)) * 1600)  # ~400 KB, stored
        bundle.writestr("cloakbrowser-1/resources/en-US.pak", b"pak" * 1000)
    return buffer.getvalue()


ARCHIVE = make_archive()
KEY = Ed25519PrivateKey.generate()
PUBLIC = base64.b64encode(KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def manifest(data: bytes = ARCHIVE, version: str = VERSION, key=KEY) -> tuple[bytes, bytes]:
    text = f"version={version}\n{hashlib.sha256(data).hexdigest()}  {NAME}\n".encode()
    return text, base64.b64encode(key.sign(text))


class Server:
    """A local download server with range requests; it can cut the first transfer short."""

    def __init__(self) -> None:
        self.files = {}
        self.ranges: list[str] = []
        self.cut_after = 0  # >0: the next archive response stops after this many bytes
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                name = self.path.rsplit("/", 1)[-1]
                body = outer.files.get(name)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                start = 0
                wanted = self.headers.get("Range")
                if name == NAME:
                    outer.ranges.append(wanted or "")
                if wanted:
                    start = int(wanted.split("=")[1].split("-")[0])
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body) - start))
                self.end_headers()
                payload = body[start:]
                if name == NAME and outer.cut_after:
                    payload, outer.cut_after = payload[:outer.cut_after], 0
                    self.wfile.write(payload)
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(payload)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/chromium-v{VERSION}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def publish(self, data: bytes = ARCHIVE, signed_for: bytes | None = None) -> None:
        sums, sig = manifest(signed_for if signed_for is not None else data)
        self.files = {NAME: data, "SHA256SUMS": sums, "SHA256SUMS.sig": sig}


@pytest.fixture
def server(monkeypatch, tmp_path):
    import cloakbrowser.config

    srv = Server()
    srv.publish()
    monkeypatch.setattr(component, "version", lambda: VERSION)
    monkeypatch.setattr(component, "archive_name", lambda: NAME)
    monkeypatch.setattr(component, "_bases", lambda v: [srv.base])
    monkeypatch.setattr(component, "APPROX_UNPACKED", 0)
    monkeypatch.setattr(component, "_sleep", lambda _s, _stop: None)
    monkeypatch.setattr(cloakbrowser.config, "BINARY_SIGNING_PUBKEYS", [PUBLIC])
    monkeypatch.setattr(common, "system_proxy", lambda: "")
    common.save_settings({"browser_dir": str(tmp_path / "browser")})
    yield srv
    srv.httpd.shutdown()
    common.save_settings({})


def quiet(*_args):
    pass


def test_expected_sha256_checks_signature_and_version(monkeypatch):
    import cloakbrowser.config

    monkeypatch.setattr(component, "archive_name", lambda: NAME)
    monkeypatch.setattr(cloakbrowser.config, "BINARY_SIGNING_PUBKEYS", [PUBLIC])
    sums, sig = manifest()
    assert component.expected_sha256(sums, sig, VERSION) == hashlib.sha256(ARCHIVE).hexdigest()
    with pytest.raises(component.ComponentError, match="需要 9.9.9.9.9"):
        component.expected_sha256(sums, sig, "9.9.9.9.9")
    other_sums, other_sig = manifest(key=Ed25519PrivateKey.generate())
    with pytest.raises(component.ComponentError, match="签名"):
        component.expected_sha256(other_sums, other_sig, VERSION)
    with pytest.raises(component.ComponentError, match="签名"):
        component.expected_sha256(sums + b"\n", sig, VERSION)  # changed after signing


def test_download_unpacks_where_cloakbrowser_looks(server, tmp_path):
    target = component.ensure(log=quiet)
    assert target == tmp_path / "browser" / f"chromium-{VERSION}"
    assert component.installed() and (target / "chrome.exe").read_bytes().startswith(b"MZ")
    assert (target / "resources" / "en-US.pak").exists()  # the archive's top folder was flattened
    assert not list((tmp_path / "browser").glob("*.part")) and not list((tmp_path / "browser").glob("*.partial-*"))
    assert (common.read_json(common.COMPONENT_STATE, {}) or {})["state"] == "done"
    assert component.ensure(log=quiet) == target and server.ranges == [""]  # nothing fetched the second time


def test_interrupted_download_continues_where_it_stopped(server):
    server.cut_after = 200000
    lines = []
    component.ensure(log=lines.append)
    assert component.installed()
    assert server.ranges == ["", "bytes=200000-"]
    assert any("下载中断" in line for line in lines)


def test_stop_keeps_the_part_and_resumes(server, tmp_path):
    calls = {"n": 0}

    def stop_soon():
        calls["n"] += 1
        return calls["n"] > 1

    with pytest.raises(component.Stopped):
        component.ensure(log=quiet, should_stop=stop_soon)
    part = tmp_path / "browser" / f"{NAME}.{VERSION}.part"
    assert part.exists() and 0 < part.stat().st_size < len(ARCHIVE)
    assert (common.read_json(common.COMPONENT_STATE, {}) or {})["state"] == "stopped"
    assert "会从这里继续" not in component.describe()  # a few hundred KB is not worth mentioning
    kept = part.stat().st_size
    component.ensure(log=quiet)
    assert component.installed() and server.ranges[-1] == f"bytes={kept}-"


def test_describe_mentions_a_partial_download(tmp_path):
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    assert component.describe(folder) == "尚未下载"
    component._part_path(folder, component.version()).write_bytes(b"\0" * (3 * component.MiB))
    assert "已下载 3 MB，会从这里继续" in component.describe(folder)


def test_falls_back_to_the_next_route(server, monkeypatch):
    monkeypatch.setattr(common, "system_proxy", lambda: "http://127.0.0.1:9")  # a proxy that is not running
    lines = []
    component.ensure(log=lines.append)
    assert component.installed()
    assert any("经系统代理 http://127.0.0.1:9" in line and "改用下一种方式" in line for line in lines)


def test_corrupt_download_is_refused(server):
    server.publish(data=ARCHIVE[:-10] + b"0123456789", signed_for=ARCHIVE)  # served bytes differ from the signed hash
    with pytest.raises(component.ComponentError, match="两次校验"):
        component.ensure(log=quiet)
    assert not component.installed()


def test_engine_turns_failures_into_a_clear_stop(server):
    server.files = {}  # nothing to download anywhere
    with pytest.raises(engine.StopRun, match="浏览器组件下载失败"):
        engine.ensure_component(quiet)


def test_import_archive_with_signature_files_next_to_it(server, tmp_path):
    server.files = {}  # offline: the check must use the files next to the archive
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / NAME).write_bytes(ARCHIVE)
    sums, sig = manifest()
    (folder / "SHA256SUMS").write_bytes(sums)
    (folder / "SHA256SUMS.sig").write_bytes(sig)
    component.import_from(folder / NAME, log=quiet)
    assert component.installed()


def test_import_archive_checked_online_and_wrong_archive_refused(server, tmp_path):
    wrong = tmp_path / NAME
    wrong.write_bytes(make_archive()[:-1] + b"x")
    with pytest.raises(component.ComponentError, match="不是本程序需要的"):
        component.import_from(wrong, log=quiet)
    good = tmp_path / "good" / NAME
    good.parent.mkdir()
    good.write_bytes(ARCHIVE)
    component.import_from(good, log=quiet)  # SHA256SUMS fetched from the (local) download server
    assert component.installed()


def test_import_folder(server, tmp_path):
    other = tmp_path / "other-pc" / "browser"
    (other / "chromium-0.0.0.0.1").mkdir(parents=True)
    (other / "chromium-0.0.0.0.1" / "chrome.exe").write_bytes(b"MZ")
    with pytest.raises(component.ComponentError, match="本程序需要 1.2.3.4.5"):
        component.import_from(other, log=quiet)
    (other / f"chromium-{VERSION}").mkdir()
    (other / f"chromium-{VERSION}" / "chrome.exe").write_bytes(b"MZ")
    (other / f"chromium-{VERSION}" / "v8_context_snapshot.bin").write_bytes(b"x" * 1000)
    component.import_from(other, log=quiet)
    assert component.installed()
    assert (component.target_dir() / "v8_context_snapshot.bin").exists()
    assert (other / f"chromium-{VERSION}" / "chrome.exe").exists()  # copied, not moved


def test_progress_text():
    data = {"state": "downloading", "done": 190 * component.MiB, "total": 536 * component.MiB,
            "speed": int(2.3 * component.MiB), "eta": 150, "route": "经系统代理 http://127.0.0.1:7890"}
    text = component.progress_text(data)
    assert "190 / 536 MB（35%）" in text and "2.3 MB/s" in text and "约 2 分钟" in text and "经系统代理" in text
    assert "KB/s" in component.progress_text(dict(data, speed=50 * 1024))
    assert component.progress_text({"state": "extracting", "message": "正在解压…"}) == "正在解压…"
