"""Long-lived browser broker for all publishers (one CloakBrowser, one profile, one queue).

Started by the engine on the interactive desktop (WinSta0\\Default) and detached from the caller's
process tree, so the browser stays visible and verified sessions survive between papers.
Do not run it by hand; the engine manages it.
"""
from __future__ import annotations

import sys
import argparse
import json
import os
import subprocess
import threading
import time
import traceback
from pathlib import Path

from instsci.session_broker import BrokerJobCancelled as JobCancelled  # BaseException: InstSci's own
#   `except Exception` blocks cannot swallow it, so `skip` / `stop` take effect at the next check

from . import common

CHALLENGE_GRACE_SEC = 12   # CloakBrowser often passes non-interactive checks by itself
LOGIN_GRACE_SEC = 6        # IdP may auto-complete with an existing SSO ticket
HUMAN_POLL_SEC = 6
REMIND_SEC = 240
EPISODE_STALE_SEC = 45
STUCK_SEC = 300            # a record this old with no human prompt gets a "stuck" notice
HEAVY_CPU_PCT = 400        # browser busy on 4+ logical CPUs: normal pages peak at ~150
HEAVY_PRIVATE_MB = 3000    # normal: ~1 GB
LOW_AVAILABLE_MB = 1500    # free RAM of the whole PC while a paper is being fetched
LOAD_LOG_GAP_SEC = 60



class NotEntitled(RuntimeError):
    """Institution login worked, but the publisher keeps sending us back to choose an institution."""


BACK_AFTER_LOGIN_SEC = 20  # back on the institution chooser this long after leaving the IdP
CHOOSER_AFTER_LOGIN_SEC = 60  # parked on a publisher login/chooser page this long after the IdP
CHOOSER_AFTER_ROUNDTRIP_SEC = 30  # …or this long after an IdP hop already brought us back
NAVIGATIONS: list[tuple[float, str]] = []  # main-frame URLs of the current record (event-driven)
MAX_INSTITUTION_SELECTIONS = 5
CHOOSER_TITLE_MARKERS = ("access through your institution", "find your institution", "institutional login",
                         "institutional sign in", "openathens", "select your institution", "choose your institution")
SESSION_JAR = common.INSTSCI_HOME / "carsi_cookies" / "_browser_session.json"
TRACE_FLAG = common.BROKER_DIR / "trace.flag"  # present: log every download step as it happens
_COOKIE_FIELDS = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")


def restore_cookies(context) -> int:
    """Put back cookies a previous browser had, including session cookies (school SSO tickets).

    Chrome drops session cookies on exit, so without this every browser restart meant logging
    in to the school again. Newer jars win; cookies the live profile already has are kept.
    """
    jars = sorted((common.INSTSCI_HOME / "carsi_cookies").glob("*.json"), key=lambda p: p.stat().st_mtime)
    merged: dict[tuple, dict] = {}
    for jar in jars:
        for cookie in common.read_json(jar, []) or []:
            if isinstance(cookie, dict) and cookie.get("name") and cookie.get("domain"):
                merged[(cookie["name"], cookie["domain"], cookie.get("path", "/"))] = cookie
    existing = {(c["name"], c["domain"], c.get("path", "/")) for c in context.cookies()}
    now = time.time()
    missing = []
    for key, cookie in merged.items():
        expires = cookie.get("expires") or -1
        if key in existing or (expires > 0 and expires < now):
            continue
        cleaned = {k: cookie[k] for k in _COOKIE_FIELDS if k in cookie}
        if cleaned.get("sameSite") not in ("Strict", "Lax", "None"):
            cleaned.pop("sameSite", None)
        if expires <= 0:
            cleaned.pop("expires", None)  # session cookie
        missing.append(cleaned)
    added = 0
    for start in range(0, len(missing), 50):
        batch = missing[start:start + 50]
        try:
            context.add_cookies(batch)
            added += len(batch)
        except Exception:
            for cookie in batch:  # one malformed cookie must not drop the rest
                try:
                    context.add_cookies([cookie])
                    added += 1
                except Exception:
                    pass
    return added


def save_session(context) -> None:
    try:
        common.write_json(SESSION_JAR, context.cookies())
    except Exception as exc:
        log(f"session save skipped: {type(exc).__name__}")


CURRENT_JOB = {"id": "", "skip_after": 0}


def cancel_requested() -> bool:
    job_id = CURRENT_JOB["id"]
    return bool(job_id) and common.cancel_path(job_id).exists()


class Status:
    def __init__(self, launch_method: str) -> None:
        self._lock = threading.Lock()
        self.data = {
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "version": common.VERSION,
            "desktop": common.current_desktop(),
            "session": common.session_id(),
            "input_desktop": common.input_desktop(),
            "launch_method": launch_method,
            "proxy": common.proxy_label(),       # the engine restarts the browser when these settings change
            "browser_dir": str(common.browser_dir()),
            "started_at": common.now_iso(),
            "status": "starting",
            "browser_ready": False,
            "window": {"found": False},
            "current": None,
            "human": None,
            "human_episodes": 0,
            "jobs_done": 0,
            "last_error": "",
        }
        self.write()

    def update(self, **values) -> None:
        with self._lock:
            self.data.update(values)
            self._write_locked()

    def write(self) -> None:
        with self._lock:
            self._write_locked()

    def _write_locked(self) -> None:
        self.data["heartbeat_at"] = common.now_iso()
        self.data["heartbeat_ts"] = time.time()
        common.write_json(common.BROKER_STATE, self.data)


STATUS: Status


def log(message: str) -> None:
    print(f"{common.now_iso()} {message}", flush=True)


class AlertCard:
    """The notice for the user: alert.py in its own process (a styled card in the corner of the
    screen that closes itself when the episode ends). A plain Windows message box if it cannot start."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._fallback = common.AlertBox()

    def show(self, kind: str, publisher: str, doi: str, number: int, title: str, text: str) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return  # still on screen
            human = STATUS.data.get("human") or {}
            argv = common.module_command("alert", "--kind", kind, "--publisher", publisher, "--doi", doi,
                                         "--number", str(number), "--since", str(human.get("since") or ""),
                                         "--paper", CURRENT_JOB.get("title", "") if CURRENT_JOB.get("doi") == doi else "",
                                         "--broker", str(os.getpid()), windowed=True)
            try:
                self._process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL)
                return
            except Exception as exc:
                log(f"alert card failed ({type(exc).__name__}: {exc}); using a message box")
                self._process = None
        self._fallback.show(title, text, on_ok=common.raise_browser)

    def close(self) -> None:
        with self._lock:
            process, self._process = self._process, None
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except Exception:
                pass
        self._fallback.close()


class HumanMonitor:
    """Tracks a person-needed episode, raises the browser and shows one notice per episode."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.episode: dict | None = None
        self.box = AlertCard()
        self.counter = 0

    def seen(self, kind: str, publisher: str, doi: str, url: str) -> None:
        now = time.monotonic()
        alert = remind = False
        with self._lock:
            episode = self.episode
            if (episode is None or episode["kind"] != kind or episode["doi"] != doi
                    or now - episode["last_seen"] > 30):
                if episode is not None:
                    self._finish_locked("replaced")
                episode = self.episode = {"kind": kind, "doi": doi, "publisher": publisher, "since": now,
                                          "last_seen": now, "alerted": False, "last_alert": 0.0}
            episode["last_seen"] = now
            grace = {"challenge": CHALLENGE_GRACE_SEC, "login": LOGIN_GRACE_SEC}.get(kind, 0)
            if not episode["alerted"] and now - episode["since"] >= grace:
                episode["alerted"] = alert = True
                episode["last_alert"] = now
                self.counter += 1
                episode["number"] = self.counter
            elif episode["alerted"] and now - episode["last_alert"] >= REMIND_SEC:
                episode["last_alert"] = now
                remind = True
        if alert:
            log(f"HUMAN needed: {kind} {publisher} {doi} {url[:120]}")
            STATUS.update(status="waiting_human", human={
                "kind": kind, "doi": doi, "publisher": publisher, "url": url[:200],
                "since": common.now_iso(), "number": self.counter},
                human_episodes=self.counter)
        if alert or remind:
            self._attract(kind, publisher, doi)

    def _attract(self, kind: str, publisher: str, doi: str) -> None:
        raised = common.raise_browser()
        log(f"raise browser: {raised}")
        if kind == "stuck":
            title = (STATUS.data.get("window") or {}).get("title", "")
            text = (f"{publisher} 这篇已处理 {STUCK_SEC // 60} 分钟仍未完成，浏览器停在：\n{title}\n\nDOI：{doi}\n\n"
                    "• 如果页面要求登录或验证：请在浏览器里完成，程序会自动继续。\n"
                    "• 如果学校没有订阅这个出版社：告诉 Agent “跳过这个出版社”，"
                    f"或运行 {common.COMMAND} skip-publisher <出版社>。\n• 只跳过这一篇：{common.COMMAND} skip")
        else:
            what = "人机验证（Cloudflare / CAPTCHA）" if kind == "challenge" else "机构登录（学校统一身份认证）"
            action = "完成验证" if kind == "challenge" else "登录"
            text = (f"{publisher} 需要{what}。\n\nDOI：{doi}\n\n"
                    f"浏览器窗口已切到最前，请在浏览器里{action}。\n"
                    "完成后程序会自动继续：不用点任何按钮，也不要关闭浏览器。\n\n"
                    "（点“确定”可再次把浏览器切到最前；验证完成后本提示会自动关闭）")
        number = (self.episode or {}).get("number", self.counter)
        self.box.show(kind, publisher, doi, number, f"文献下载 · 需要人工处理 #{number}", text)

    def clear(self, kind: str | None = None, reason: str = "resolved") -> None:
        with self._lock:
            if self.episode is None or (kind and self.episode["kind"] != kind):
                return
            self._finish_locked(reason)

    def _finish_locked(self, reason: str) -> None:
        episode = self.episode
        self.episode = None
        if episode and episode["alerted"]:
            waited = int(time.monotonic() - episode["since"])
            log(f"HUMAN {reason}: {episode['kind']} {episode['doi']} after {waited}s")
            self.box.close()
            STATUS.update(status="working", human=None,
                          last_human={"kind": episode["kind"], "doi": episode["doi"], "result": reason,
                                      "waited_sec": waited, "at": common.now_iso()})

    def expire_stale(self) -> None:
        with self._lock:
            if self.episode and time.monotonic() - self.episode["last_seen"] > EPISODE_STALE_SEC:
                self._finish_locked("left_page")


HUMAN = HumanMonitor()


def build_downloader_class():
    from instsci.publisher_batch import DownloadResult, PublisherBatchDownloader

    class AlertingDownloader(PublisherBatchDownloader):
        @staticmethod
        def _event(result, state, detail=""):
            PublisherBatchDownloader._event(result, state, detail)
            if TRACE_FLAG.exists() or os.environ.get("LITDL_TRACE"):  # every step, live (for debugging)
                log(f"  · {result.doi} {state} {str(detail)[:240]}")

        def fetch_one(self, context, record, run_dir):
            STATUS.update(status="working", current={"doi": record.doi, "publisher": self.profile.name,
                                                     "job_id": CURRENT_JOB["id"], "since": common.now_iso(),
                                                     "since_ts": time.time()})
            result = None
            NAVIGATIONS.clear()
            try:
                if cancel_requested():
                    raise JobCancelled("cancelled before start")
                result = super().fetch_one(context, record, run_dir)
                trail = " > ".join(e.get("state", "") for e in result.events if not e.get("state", "").startswith("visual_checkpoint"))[-900:]
                if result.ok:  # where the PDF came from: the first thing to look at when a wrong file was saved
                    log(f"ok {record.doi}: {result.size_bytes} bytes from {str(result.pdf_url)[:200]} | {trail}")
                else:
                    log(f"failed {record.doi}: {result.reason} | {trail}")
                return result
            except JobCancelled:
                log(f"job {CURRENT_JOB['id']} cancelled: {record.doi}")
                result = DownloadResult(doi=record.doi, status="failed", state="cancelled", reason="cancelled")
                return result
            finally:
                if result is None or not result.ok:
                    # InstSci reuses one work tab for every paper: stop any SSO/redirect chain left
                    # by this paper so it cannot hijack the next paper's navigation.
                    page = getattr(context, "_instsci_work_page", None)
                    try:
                        if page is not None and not page.is_closed():
                            page.goto("about:blank", wait_until="commit", timeout=10_000)
                    except Exception:
                        pass
                HUMAN.clear(reason="record_finished")
                STATUS.update(current=None)

        def _work_page(self, context):
            page = super()._work_page(context)
            if not getattr(page, "_pf_nav_hooked", False):
                # SAML/IdP hops can last <1 s; InstSci only polls every 3 s, so record navigations.
                page.on("framenavigated", lambda frame: frame == page.main_frame
                        and NAVIGATIONS.append((time.time(), str(frame.url))))
                page._pf_nav_hooked = True
            return page

        def _pf_roundtrip_back_at(self) -> float:
            """Time we came back to the publisher after an IdP/SAML hop in this record (0 if not)."""
            from urllib.parse import urlparse

            idp_seen = False
            back_at = 0.0
            for stamp, url in NAVIGATIONS:
                lower = url.lower()
                host = (urlparse(lower).hostname or "")
                on_publisher = any(host == d or host.endswith("." + d) for d in self.profile.base_domains)
                if not on_publisher and ("saml" in lower or host.startswith(("idp.", "sso.", "cas."))
                                         or "/idp/" in lower):
                    idp_seen, back_at = True, 0.0
                elif idp_seen and on_publisher and not back_at:
                    back_at = stamp
            return back_at

        def _title(self, page):
            # Called every few seconds by every InstSci wait loop: the cheapest place to abort.
            if cancel_requested():
                raise JobCancelled("cancelled")
            return PublisherBatchDownloader._title(page)

        def _notify_manual_challenge(self, page, result):  # replaced by HumanMonitor
            return False

        def _is_challenge_page(self, page):
            if cancel_requested():
                raise JobCancelled("cancelled")
            if super()._is_challenge_page(page):
                return True
            # ScienceDirect PDF host: "Request Verification: In Progress" with Turnstile in an
            # iframe (no "cloudflare" text in the page body) and localized "请稍候…" titles.
            title = self._title(page).casefold()
            if any(marker in title for marker in CHALLENGE_TITLE_MARKERS):
                return True
            body = self._body_text(page, 1_200).casefold()
            return "request verification" in body or "captcha challenge" in body

        def _capture_pdf_viewer_download(self, page, result):
            # InstSci clicks the PDF viewer's download button and waits up to pdf_timeout for a
            # download. On a verification page that only burns 90 s, so settle the check first.
            time.sleep(2)
            if self._is_challenge_page(page):
                self._wait_for_challenge(page, result)
                return None, ""  # caller re-reads the page state with the new clearance
            return super()._capture_pdf_viewer_download(page, result)

        def _wait_for_challenge(self, page, result, *, deadline=None):
            if not self._is_challenge_page(page):
                return True
            started = time.time()
            end_at = deadline if deadline is not None else started + max(0.0, float(self.login_timeout_sec))
            previous_state = result.state
            url = str(getattr(page, "url", "") or "")
            self._event(result, "challenge_detected", url[:300])
            human = False
            try:
                while True:
                    now = time.time()
                    if not human and now - started >= CHALLENGE_GRACE_SEC:
                        human = True
                        # A person needs real time: never less than the login timeout.
                        end_at = max(end_at, now + float(self.login_timeout_sec))
                        result.state = "challenge_or_viewer_timeout"
                        self._event(result, "challenge_manual_wait", "complete verification in visible browser")
                    if human:
                        HUMAN.seen("challenge", self.profile.name, result.doi, url)
                    remaining = end_at - time.time()
                    if remaining <= 0:
                        break
                    time.sleep(min(HUMAN_POLL_SEC if human else 3, remaining))
                    if not self._is_challenge_page(page):
                        self._event(result, "challenge_resolved" if human else "challenge_auto_cleared",
                                    str(getattr(page, "url", "") or "")[:300])
                        result.state = previous_state
                        return True
                cleared = not self._is_challenge_page(page)
                if cleared:
                    result.state = previous_state
                return cleared
            finally:
                if human:
                    HUMAN.clear("challenge")

        def _is_human_login_page(self, page):
            if cancel_requested():
                raise JobCancelled("cancelled")
            hit = super()._is_human_login_page(page)
            if hit:
                self._pf_idp_seen, self._pf_left_idp_at = True, 0.0
            elif getattr(self, "_pf_idp_seen", False) and not getattr(self, "_pf_left_idp_at", 0.0):
                self._pf_left_idp_at = time.time()
            left = getattr(self, "_pf_left_idp_at", 0.0)
            back = self._pf_roundtrip_back_at()
            if (not hit and getattr(self, "_pf_current_doi", "")
                    and ((left and time.time() - left > CHOOSER_AFTER_LOGIN_SEC)
                         or (back and time.time() - back > CHOOSER_AFTER_ROUNDTRIP_SEC))
                    and self._pf_on_chooser(page)):
                # Logged in at the school, yet the publisher parks us on its login/chooser page.
                raise NotEntitled("institution login completed but the publisher still asks for an institution")
            if hit and getattr(self, "_pf_current_doi", ""):
                HUMAN.seen("login", self.profile.name, self._pf_current_doi, str(getattr(page, "url", "") or ""))
            return hit

        def _select_institution(self, page, result):
            selected = super()._select_institution(page, result)
            if selected and getattr(self, "_pf_current_doi", ""):
                self._pf_selections = getattr(self, "_pf_selections", 0) + 1
                left = getattr(self, "_pf_left_idp_at", 0.0)
                back_after_login = bool(left) and time.time() - left > BACK_AFTER_LOGIN_SEC
                if back_after_login or self._pf_selections >= MAX_INSTITUTION_SELECTIONS:
                    # e.g. Springer: SSO succeeds, then the journal still is not licensed and the
                    # publisher sends us back to its institution chooser (would loop for 15 min).
                    self._event(result, "not_entitled_detected", f"selections={self._pf_selections}")
                    raise NotEntitled("institution login completed but the publisher still requires login")
            return selected

        def _pf_on_chooser(self, page) -> bool:
            from urllib.parse import urlparse

            from instsci.auth_signals import is_login_url

            url = str(getattr(page, "url", "") or "")
            host = (urlparse(url).hostname or "").lower()
            title = PublisherBatchDownloader._title(page).casefold()
            return (is_login_url(url) or host.startswith("wayf.") or "/wayf" in url.lower()
                    or any(marker in title for marker in CHOOSER_TITLE_MARKERS))

        def _complete_login_from_current_page(self, page, result):
            # The page already names our institution ("Access provided by / Brought to you by …")
            # but has no full text: we are recognised and simply not licensed. Logging in again
            # cannot help, so do not ask the user to.
            try:
                recognised = self._has_publisher_institution_session(page)
                accessible = recognised and self._article_access_available(page)
            except JobCancelled:
                raise
            except Exception:
                recognised = accessible = False
            if recognised and not accessible:
                self._event(result, "not_entitled_detected", "institution recognised on a paywalled page")
                raise NotEntitled("publisher recognises the institution but the article is not licensed")
            self._pf_current_doi = result.doi
            self._pf_selections, self._pf_idp_seen, self._pf_left_idp_at = 0, False, 0.0
            try:
                return super()._complete_login_from_current_page(page, result)
            finally:
                self._pf_current_doi = ""
                HUMAN.clear("login")

    return AlertingDownloader


CHALLENGE_TITLE_MARKERS = ("请稍候", "just a moment", "attention required", "security verification", "安全验证",
                           "are you a robot", "人机验证", "captcha", "verify you are human", "请验证您是真人")


def apply_proxy_to_browser() -> str:
    """Start every browser of this process with the proxy choice from the settings.

    InstSci imports cloakbrowser.launch_persistent_context when it launches, so wrapping the module
    attribute is enough. Chromium follows Windows' proxy settings unless told otherwise.
    """
    import cloakbrowser

    mode, server = common.proxy_setting()
    original = getattr(cloakbrowser.launch_persistent_context, "_litdl_original", cloakbrowser.launch_persistent_context)

    def launch_persistent_context(*args, **kwargs):
        if mode == "direct":
            kwargs["args"] = [a for a in (kwargs.get("args") or []) if not a.startswith("--proxy-")] + ["--no-proxy-server"]
        elif mode == "custom":
            kwargs["proxy"] = server
        return original(*args, **kwargs)

    launch_persistent_context._litdl_original = original
    cloakbrowser.launch_persistent_context = launch_persistent_context
    return common.proxy_label()


def mark_profile_clean_exit() -> None:
    """Avoid Chrome's "Restore pages?" bubble after the previous browser was killed."""
    preferences = common.PROFILE_DIR / "Default" / "Preferences"
    try:
        data = json.loads(preferences.read_text(encoding="utf-8"))
        profile = data.setdefault("profile", {})
        if profile.get("exit_type") != "Normal" or profile.get("exited_cleanly") is not True:
            profile["exit_type"] = "Normal"
            profile["exited_cleanly"] = True
            preferences.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError):
        pass


def heartbeat_loop(stop: threading.Event) -> None:
    """Window status, plus early challenge detection from the window title.

    InstSci only checks for challenges between its own steps (some wait 60-90 s), so the
    title of the visible tab is watched here as well; both feed the same episode.
    Each beat the resource guard also keeps the browser below the user's programs and logs
    moments when it (or the PC's memory) is under heavy load.
    """
    title_since = 0.0
    stuck_noticed: set[str] = set()
    guard = common.ProcessGuard(os.getpid())
    load_logged = 0.0
    while not stop.wait(2):
        try:
            windows = common.browser_windows()
            window = {"found": bool(windows), "count": len(windows)}
            if windows:
                window.update(title=windows[0]["title"][:120], iconic=windows[0]["iconic"])
            titles = " ".join(w["title"] for w in windows).casefold()
            current = STATUS.data.get("current") or {}
            episode = HUMAN.episode
            limit = int(CURRENT_JOB.get("skip_after") or 0)  # the engine skips the paper itself before this
            if (current and (not limit or limit > STUCK_SEC + 60)
                    and time.time() - float(current.get("since_ts") or time.time()) >= STUCK_SEC):
                doi = current.get("doi", "")
                if (episode is None and doi not in stuck_noticed) or (episode and episode["kind"] == "stuck"):
                    stuck_noticed.add(doi)  # once per record; kept fresh while it lasts
                    HUMAN.seen("stuck", current.get("publisher", ""), doi, titles[:150])
            if current and any(marker in titles for marker in CHALLENGE_TITLE_MARKERS):
                title_since = title_since or time.monotonic()
                if time.monotonic() - title_since >= CHALLENGE_GRACE_SEC:
                    HUMAN.seen("challenge", current.get("publisher", ""), current.get("doi", ""),
                               "title: " + titles[:150])
            else:
                if title_since and HUMAN.episode and HUMAN.episode["kind"] == "challenge":
                    HUMAN.clear("challenge", reason="title_cleared")
                title_since = 0.0
            HUMAN.expire_stale()
            if common.RAISE_FLAG.exists():  # `show-browser` / the window's 显示浏览器 button
                common.RAISE_FLAG.unlink(missing_ok=True)
                log(f"raise browser (requested): {common.raise_browser()}")
            load = guard.tick()
            heavy = (load["cpu_pct"] >= HEAVY_CPU_PCT or load["private_mb"] >= HEAVY_PRIVATE_MB
                     or (current and 0 <= load["available_mb"] < LOW_AVAILABLE_MB))
            if heavy and time.monotonic() - load_logged >= LOAD_LOG_GAP_SEC:
                load_logged = time.monotonic()
                log(f"heavy load: browser cpu={load['cpu_pct']}% private={load['private_mb']}MB "
                    f"pc_available={load['available_mb']}MB doi={current.get('doi', '')} "
                    f"title={window.get('title', '')}")
            STATUS.update(window=window, load=load)
        except Exception as exc:
            log(f"heartbeat error: {type(exc).__name__}: {exc}")
    guard.close()


def process_job(job_path: Path, context, launch, config, downloader_class):
    from instsci.publisher_batch import PaperRecord
    from instsci.publisher_profiles import get_publisher_profile
    from instsci.session_broker import ensure_live_browser_context

    running = job_path.with_name(job_path.name.replace(".job.json", ".running.json"))
    job_path.replace(running)
    job = common.read_json(running, {})
    job_id = job.get("id", running.stem)
    CURRENT_JOB["id"] = job_id
    CURRENT_JOB["skip_after"] = int(job.get("skip_after") or 0)
    first = (job.get("records") or [{}])[0]
    CURRENT_JOB["doi"], CURRENT_JOB["title"] = str(first.get("doi", "")), str(first.get("title", ""))  # for the notice
    done = running.with_name(f"{job_id}.done.json")
    summary: dict = {}
    try:
        previous = context
        context = ensure_live_browser_context(context, launch)
        restarted = context is not previous
        profile = get_publisher_profile(job["publisher"])
        institution = job.get("institution") or common.institution_of(config)
        downloader = downloader_class(
            config, profile=profile, institution_query=institution,
            institution_aliases=tuple(job.get("institution_aliases") or common.institution_aliases(config, institution)),
            login_timeout_sec=int(job.get("login_timeout") or 900), pdf_timeout_sec=int(job.get("pdf_timeout") or 90),
            post_login_hold_sec=0, post_run_hold_sec=0, keep_debug_artifacts=False,
            cancel_requested=cancel_requested,  # InstSci checks it in every pause
        )
        records = [PaperRecord(**record) for record in job.get("records", [])]
        log(f"job {job_id}: {profile.name} {[r.doi for r in records]}")
        summary = downloader.run_records_with_context(context, records, Path(job["output_dir"]), retry_failed=True)
        summary.update(browser_restarted=restarted, job_id=job_id)
    except JobCancelled:
        log(f"job {job_id} cancelled")
        summary = {"job_id": job_id, "error": "cancelled", "count": 0, "success": 0, "missing": 1}
    except Exception as exc:
        log(f"job {job_id} error: {traceback.format_exc()}")
        summary = {"job_id": job_id, "error": f"{type(exc).__name__}: {exc}", "count": 0, "success": 0, "missing": 1}
        STATUS.update(last_error=summary["error"][:300])
    finally:
        CURRENT_JOB["id"] = ""
        save_session(context)
        summary["finished_at"] = common.now_iso()
        if common.cancel_path(job_id).exists():
            summary["cancelled"] = True
        common.write_json(done, summary)
        running.unlink(missing_ok=True)
    return context


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--idle-minutes", type=int, default=60)
    parser.add_argument("--launched-by", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--spawn", action="store_true",
                        help="trampoline: start the real broker and exit, so it has no living parent "
                             "in the caller's process tree (agents kill whole trees on timeout)")
    args = parser.parse_args(common.cli_args())

    common.isolate_environment()
    if args.spawn:
        argv = common.module_command("broker", "--idle-minutes", str(args.idle_minutes),
                                     "--launched-by", args.launched_by, "--token", args.token, windowed=True)
        common.launch_with("CreateProcess", argv, common.CACHE)
        return 0
    lock = common.FileLock(common.BROKER_LOCK)
    if not lock.acquire():
        return 0  # another broker already serves the queue
    log_path = common.BROKER_LOG
    if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
        log_path.replace(log_path.with_suffix(".old.log"))
    stream = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = stream
    common.BROKER_STOP.unlink(missing_ok=True)
    common.lower_own_priority()  # node and the browser inherit it; ProcessGuard keeps it that way

    global STATUS
    STATUS = Status(args.launched_by)
    STATUS.update(token=args.token)
    log(f"broker {common.VERSION} start pid={os.getpid()} desktop={STATUS.data['desktop']} "
        f"session={STATUS.data['session']} input={STATUS.data['input_desktop']} via={args.launched_by} "
        f"proxy={apply_proxy_to_browser()} browser_dir={STATUS.data['browser_dir']}")
    # Jobs left running by a crashed broker are reported back instead of silently vanishing.
    for stale in common.QUEUE_DIR.glob("*.running.json"):
        job_id = stale.name[: -len(".running.json")]
        common.write_json(stale.with_name(f"{job_id}.done.json"),
                          {"job_id": job_id, "error": "broker_restarted", "count": 0, "success": 0, "missing": 1})
        stale.unlink(missing_ok=True)

    # Leftovers from earlier browsers (Playwright artifacts, download stubs); only this tool uses TMP_DIR.
    for leftover in common.TMP_DIR.iterdir():
        try:
            if time.time() - leftover.stat().st_mtime > 600:
                if leftover.is_dir():
                    common.safe_rmtree(leftover, common.TMP_DIR)
                else:
                    leftover.unlink()
        except Exception:
            pass

    stop = threading.Event()
    context = None
    try:
        orphans = common.chrome_pids_using(common.PROFILE_DIR)
        if orphans:
            log(f"closing orphan browser processes on our profile: {orphans}")
            common.kill_pids(orphans)
            time.sleep(2)
        config = common.load_instsci_config()
        from instsci.publisher_profiles import get_publisher_profile

        downloader_class = build_downloader_class()
        launcher = downloader_class(config, profile=get_publisher_profile("elsevier"),
                                    institution_query=common.institution_of(config))
        def launch():
            mark_profile_clean_exit()
            new_context = launcher._launch_context()
            log(f"restored {restore_cookies(new_context)} saved cookies (school SSO / publisher sessions)")
            return new_context

        context = launch()
        STATUS.update(status="ready", browser_ready=True)
        threading.Thread(target=heartbeat_loop, args=(stop,), name="litdl-heartbeat", daemon=True).start()
        idle_deadline = time.time() + args.idle_minutes * 60
        while not common.BROKER_STOP.exists():
            jobs = sorted(common.QUEUE_DIR.glob("*.job.json"))
            if jobs:
                context = process_job(jobs[0], context, launch, config, downloader_class)
                STATUS.update(status="ready", jobs_done=STATUS.data["jobs_done"] + 1)
                idle_deadline = time.time() + args.idle_minutes * 60
                continue
            if time.time() > idle_deadline:
                log("idle timeout; closing browser")
                break
            time.sleep(1)
    except Exception as exc:
        log(f"broker fatal: {traceback.format_exc()}")
        STATUS.update(status="error", last_error=f"{type(exc).__name__}: {exc}"[:300])
    finally:
        stop.set()
        HUMAN.clear(reason="broker_stopped")
        if context is not None:
            save_session(context)
            try:
                context.close()
            except Exception:
                pass
        STATUS.update(status="stopped", browser_ready=False, window={"found": False})
        common.BROKER_STOP.unlink(missing_ok=True)
        lock.release()
        log("broker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
