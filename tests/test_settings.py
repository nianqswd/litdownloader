"""Version bookkeeping and the settings added in 0.10: proxy, time limit per paper, browser folder."""
import os
import re
import tomllib
import urllib.request
from pathlib import Path

from litdownloader import common, engine

REPO = Path(__file__).resolve().parents[1]


def test_version_is_the_same_everywhere():
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    notes = (common.ASSETS / "CHANGELOG.md").read_text(encoding="utf-8")
    first = re.search(r"^## ([\d.]+)", notes, re.M)
    assert project["version"] == common.VERSION
    assert first and first.group(1) == common.VERSION, "add a CHANGELOG entry for the new version"
    assert common.skill_file().exists()


def test_normalize_proxy():
    assert common.normalize_proxy("127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert common.normalize_proxy(" socks5://localhost:1080/ ") == "socks5://localhost:1080"
    for bad in ("", "127.0.0.1", "ftp://x:21", "http://:80", "host:notaport"):
        assert common.normalize_proxy(bad) == ""


def test_proxy_setting_defaults_and_custom():
    assert common.proxy_setting({}) == ("direct", "")                    # new installation, not set up yet
    assert common.proxy_setting({"setup_done": True}) == ("system", "")  # set up before 0.10.2
    assert common.proxy_setting({"proxy": "direct"}) == ("direct", "")
    assert common.proxy_setting({"proxy": {"mode": "custom", "server": "127.0.0.1:7890"}}) == (
        "custom", "http://127.0.0.1:7890")
    assert common.proxy_setting({"proxy": {"mode": "custom", "server": "nonsense"}}) == ("system", "")
    assert common.proxy_setting({"proxy": {"mode": "weird"}}) == ("system", "")


def test_new_installs_do_not_use_the_system_proxy(monkeypatch):
    import argparse

    def setup(**values):
        args = dict(data_home="", institution="", store="", library="", collection=None, accept=False, proxy="",
                    component_proxy="", skip_after=None, browser_dir="")
        args.update(values)
        monkeypatch.setattr(common, "ensure_instsci_home", lambda *_a: None)
        return engine.cmd_setup(argparse.Namespace(**args))

    common.save_settings({})
    setup(institution="某大学", accept=True)                  # first-run setup completes
    assert common.proxy_setting() == ("direct", "")
    setup(proxy="system")                                     # the user's later choice is kept
    setup(institution="另一所大学")
    assert common.proxy_setting() == ("system", "")
    common.save_settings({"institution": "某大学", "accepted_terms": True, "setup_done": True})
    setup(institution="某大学")                               # set up before 0.10.2: unchanged
    assert common.proxy_setting() == ("system", "") and "proxy" not in common.load_settings()
    common.save_settings({})
    setup(institution="某大学", accept=True, proxy="127.0.0.1:7890")  # an explicit choice wins
    assert common.proxy_setting() == ("custom", "http://127.0.0.1:7890")
    common.save_settings({})


def test_apply_proxy_env_sets_and_restores(monkeypatch):
    monkeypatch.setitem(common._ORIGINAL_PROXY_ENV, "HTTP_PROXY", "http://user-set:1")
    try:
        common.apply_proxy_env({"proxy": {"mode": "direct"}})
        assert os.environ["NO_PROXY"] == "*" and "HTTP_PROXY" not in os.environ
        common.apply_proxy_env({"proxy": {"mode": "custom", "server": "10.0.0.2:3128"}})
        assert os.environ["HTTPS_PROXY"] == "http://10.0.0.2:3128"
        common.apply_proxy_env({"setup_done": True})  # set up before 0.10.2: follows the system proxy
        assert os.environ["HTTP_PROXY"] == "http://user-set:1"
        assert os.environ.get("NO_PROXY") == common._ORIGINAL_PROXY_ENV["NO_PROXY"]
    finally:
        monkeypatch.setitem(common._ORIGINAL_PROXY_ENV, "HTTP_PROXY", None)
        common.apply_proxy_env({"setup_done": True})


def _proxies(opener) -> dict:
    # urllib drops a ProxyHandler({}) (it handles nothing) and then adds no default one either
    handler = next((h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)), None)
    return handler.proxies if handler else {}


def test_url_opener_follows_the_choice(monkeypatch):
    assert _proxies(common.url_opener({"proxy": {"mode": "direct"}})) == {}
    custom = _proxies(common.url_opener({"proxy": {"mode": "custom", "server": "127.0.0.1:9"}}))
    assert custom == {"http": "http://127.0.0.1:9", "https": "http://127.0.0.1:9"}
    # "system" means Windows' proxy even in a process whose own environment says direct (NO_PROXY=*)
    monkeypatch.setattr(common, "system_proxy", lambda: "http://127.0.0.1:7890")
    common.apply_proxy_env({"proxy": {"mode": "direct"}})
    try:
        assert _proxies(common.url_opener({"proxy": {"mode": "system"}}))["https"] == "http://127.0.0.1:7890"
    finally:
        common.apply_proxy_env({"setup_done": True})


def test_system_proxy_from_environment_or_windows(monkeypatch):
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: {"https": "http://10.1.1.1:8080"})
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setitem(common._ORIGINAL_PROXY_ENV, name, None)
    assert common.system_proxy() == "http://10.1.1.1:8080"
    monkeypatch.setitem(common._ORIGINAL_PROXY_ENV, "HTTPS_PROXY", "127.0.0.1:3128")  # started with a proxy variable
    assert common.system_proxy() == "http://127.0.0.1:3128"
    monkeypatch.setitem(common._ORIGINAL_PROXY_ENV, "HTTPS_PROXY", None)
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: {"https": "socks4://10.1.1.1:1080"})
    assert common.system_proxy() == ""  # SOCKS4 cannot be used: as if there were none
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: {})
    assert common.system_proxy() == ""


def test_data_routes(monkeypatch):
    """The program's own downloads: auto = Windows proxy, then the browser's proxy, then direct."""
    def kinds(settings, choice=None):
        return [(kind, proxy) for kind, _label, proxy in common.data_routes(settings, choice)]

    monkeypatch.setattr(common, "system_proxy", lambda: "http://127.0.0.1:7890")
    assert common.data_proxy_setting({}) == ("auto", "")
    assert kinds({}) == [("system", "http://127.0.0.1:7890"), ("direct", "")]
    browsing = {"proxy": {"mode": "custom", "server": "10.0.0.2:3128"}}
    assert kinds(browsing) == [("system", "http://127.0.0.1:7890"), ("custom", "http://10.0.0.2:3128"), ("direct", "")]
    assert kinds({}, {"mode": "direct"}) == [("direct", "")]
    assert kinds({"component_proxy": {"mode": "system"}}) == [("system", "http://127.0.0.1:7890")]
    assert kinds({"component_proxy": {"mode": "custom", "server": "127.0.0.1:1080"}}) == [
        ("custom", "http://127.0.0.1:1080")]
    assert common.data_proxy_setting({"component_proxy": {"mode": "custom", "server": "bad"}}) == ("auto", "")
    assert "经系统代理" in common.data_proxy_label({}) and "不行再直连" in common.data_proxy_label({})
    monkeypatch.setattr(common, "system_proxy", lambda: "")
    assert kinds({}) == [("direct", "")] and "没有设置代理" in common.data_routes({})[0][1]
    assert kinds({"component_proxy": {"mode": "system"}}) == [("direct", "")]
    assert len(common.data_openers({})) == 1


def test_parse_data_proxy():
    assert common.parse_data_proxy("AUTO") == {"mode": "auto"}
    assert common.parse_data_proxy("system") == {"mode": "system"}
    assert common.parse_data_proxy("127.0.0.1:7890") == {"mode": "custom", "server": "http://127.0.0.1:7890"}
    assert common.parse_data_proxy("nonsense") is None


def test_crossref_tries_the_next_route(monkeypatch):
    from litdownloader import resolve

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return b'{"ok": true}'

    class Opener:
        def __init__(self, works):
            self.works, self.used = works, 0

        def open(self, _request, timeout=0):
            self.used += 1
            if not self.works:
                raise OSError("proxy refused")
            return Response()

    dead, alive = Opener(False), Opener(True)
    monkeypatch.setattr(common, "data_openers", lambda: [dead, alive])
    monkeypatch.setattr(resolve.time, "sleep", lambda _s: None)
    assert resolve._http_json("https://api.crossref.org/works?rows=0") == {"ok": True}
    assert dead.used == 1 and alive.used == 1


def test_skip_after():
    assert common.skip_after({}) == common.DEFAULT_SKIP_AFTER == 300
    assert common.skip_after({"skip_after": 0}) == 0
    assert common.skip_after({"skip_after": "bad"}) == 300


def test_active_seconds_leave_out_waiting_for_the_user():
    # 400 s on the paper, of which 250 s waiting for a login that ended and 30 s for one still open
    assert engine.active_seconds(0, 400, human_total=250, human_since=370) == 120
    assert engine.active_seconds(0, 400, human_total=0, human_since=0) == 400


def test_broker_restarts_for_changed_settings(monkeypatch):
    state = {"version": common.VERSION, "proxy": common.proxy_label(), "browser_dir": str(common.browser_dir())}
    assert engine.broker_outdated(state) == ""
    assert "旧版本" in engine.broker_outdated(dict(state, version="0.1"))
    assert "代理" in engine.broker_outdated(dict(state, proxy="使用指定的代理 http://10.0.0.9:3128"))
    assert "位置" in engine.broker_outdated(dict(state, browser_dir="X:\\elsewhere"))
    assert engine.broker_outdated(dict(state, version="0.1", current={"doi": "10.1/x"})) == ""  # busy: later


def test_browser_dir_problem(tmp_path):
    assert common.browser_dir_problem(Path(r"C:\LitDownloader-test\browser")) == ""
    assert "AppData" in common.browser_dir_problem(Path(r"C:\Users\u\AppData\Roaming\b"))
    assert common.browser_dir_problem(Path(tmp_path.anchor))
    assert "太长" in common.browser_dir_problem(Path("C:\\" + "x" * 130))


def test_change_browser_dir_moves_the_component(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "browser_dir_problem", lambda _p: "")  # pytest's tmp_path is under AppData
    common.save_settings({})
    old = common.browser_dir()
    (old / "chromium-1" ).mkdir(parents=True)
    (old / "chromium-1" / "chrome.exe").write_bytes(b"x")
    target = tmp_path / "elsewhere"
    assert engine.change_browser_dir(target, log=lambda *_a: None) == ""
    assert common.browser_dir() == target.resolve() and common.browser_installed()
    assert (target / "chromium-1" / "chrome.exe").exists() and not old.exists()
    assert engine.change_browser_dir(None, log=lambda *_a: None) == ""  # and back to the default place
    assert common.browser_dir() == common.DEFAULT_BROWSER_DIR and "browser_dir" not in common.load_settings()
    assert (common.DEFAULT_BROWSER_DIR / "chromium-1" / "chrome.exe").exists()
    common.save_settings({})


def test_locations_list_every_place():
    names = [name for name, _path, _what in common.locations({})]
    for wanted in ("数据文件夹", "下载的文献", "任务记录和报告", "程序日志", "浏览器组件", "登录状态", "设置文件"):
        assert wanted in names
