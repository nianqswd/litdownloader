"""Command line and download pipeline.

  litdl setup   --institution <学校> --store folder|zotero|both [--library <文件夹>] --accept
  litdl get     <DOI 或题目> [...]          直接下载；题目先在 Crossref 上找 DOI
  litdl resolve <题目> [...]                只查 DOI、列出候选，不下载
  litdl run     --input <清单或文件夹> [--sheet 表] [--filter 列=文字] [--rows 2-50] [--limit 10]
  litdl plan    （同 run 的参数；只预览，不下载）
  litdl status | stop | skip | skip-publisher | show-browser | stop-browser | gui | zotero | clean | doctor
  litdl skill                              写给 AI 助手的使用说明

Re-running the same `run` command continues the same task: finished papers are skipped,
unfinished and failed ones are retried. Everything is kept inside the data home.
"""
from __future__ import annotations

import sys
import argparse
import json
import os
import re
import shutil
import time
import traceback
import uuid
from collections import Counter
from pathlib import Path

import random

from . import common
from . import inputs
from . import library as lib
from . import zotero as zot

APP_TITLE = "文献下载工具"
COLLECTION = ""  # where in Zotero this run saves to; set in cmd_run once Zotero has been asked
STORE_LABELS = {"folder": "只存到文件夹", "zotero": "存入 Zotero", "both": "文件夹 + Zotero"}
REDIRECT_NOTE = ("数据文件夹被系统重定向到了某个应用的私有目录（在 Claude 桌面版等应用商店/MSIX 应用里运行，"
                 "且数据放在 AppData 下时会这样）。在这里下载的文献和登录状态，平时打开的窗口看不到。"
                 "请把数据文件夹放到 AppData 以外：重新安装时换个位置，或运行 "
                 "litdl setup --data-home <文件夹>。")
SESSION0_NOTE = "Windows 服务会话（会话 0）：浏览器和窗口会借助“任务计划程序”打开到你登录着的桌面"
SESSION0_HELP = ("本命令运行在 Windows 服务会话（会话 0）里，这里启动的程序不会出现在任何屏幕上。"
                 "请确认这台电脑上有人用同一个 Windows 账户登录着桌面（本机或远程桌面都可以）再重试；"
                 "也可以先在桌面上打开“文献下载工具”窗口下载一篇，下载浏览器开着时 AI 助手会直接用它。")
TERMS = ("使用须知：\n"
         "  1. 只用于下载你所在机构有权访问的文献，登录时用你自己的账号。\n"
         "  2. 多数出版社的协议禁止系统性批量下载。请控制数量、保留默认的下载间隔；\n"
         "     使用不当造成的后果（例如学校的 IP 被出版社限制）由使用者自己承担。\n"
         "  3. 本工具不会绕过验证码或访问限制，遇到时由你本人在浏览器里完成。")
LOGIN_TIMEOUT = 900
PDF_TIMEOUT = 90
JOB_TIMEOUT = 2 * LOGIN_TIMEOUT + 600
BROKER_IDLE_MINUTES = 60
RECOGNITION_WAIT = 300  # Zotero may create the parent item minutes after the PDF is stored
DONE_RESULTS = {"completed", "existing", "stored_unrecognized", "needs_review", "unsupported", "skipped", "not_licensed"}
LABELS = {
    "completed": "完成", "existing": "已存在（未重复下载）", "stored_unrecognized": "已存入 Zotero，待识别",
    "needs_review": "待确认", "auth_pending": "人机验证/机构登录未完成", "no_access": "未获取到 PDF（可能无权限）",
    "failed": "失败", "unsupported": "暂不支持的出版社", "not_subscribed": "未订阅的出版社（已跳过）",
    "not_licensed": "学校未订阅该期刊（已确认）", "timeout": "超时，已先跳过",
    "skipped": "已手动跳过", "no_doi": "缺少 DOI（未处理）", "pending": "未处理",
}
RETRY_RESULTS = ("auth_pending", "no_access", "failed", "timeout", "pending")  # a re-run tries these again
HUMAN_REASONS = {"sso_required", "auth_required", "reauth_required", "sso_redirect_stalled", "captcha_required",
                 "challenge_or_viewer_timeout"}
RESTART_REASONS = {"browser_closed", "broker_restarted", "broker_died"}


class StopRun(RuntimeError):
    """Problem that affects every remaining record (Zotero unavailable, broker cannot start…)."""


class StopRequested(RuntimeError):
    """`stop` or the window's 停止: leave the rest untouched so the same command continues later."""


def stop_requested() -> bool:
    return common.STOP_FLAG.exists()


# =========================================================================== run state

class Run:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.state_dir = root / "state"
        self.work_dir = root / "work"
        self.task_path = self.state_dir / "task.json"
        self.records_path = self.state_dir / "records.json"
        self.log_path = self.state_dir / "run.log"
        self.task: dict = common.read_json(self.task_path, {}) or {}
        self.records: list[dict] = common.read_json(self.records_path, []) or []

    def save(self) -> None:
        self.task["updated_at"] = common.now_iso()
        common.write_json(self.task_path, self.task)
        common.write_json(self.records_path, self.records)

    def log(self, message: str = "", *, console: bool = True) -> None:
        if console:
            print(message, flush=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write(f"{common.now_iso()} {message}\n")


def record_id(doi: str) -> str:
    import hashlib

    slug = re.sub(r"[^\w.-]", "_", doi)[:60]
    return f"{slug}-{hashlib.sha1(doi.casefold().encode()).hexdigest()[:6]}"


def publisher_of(doi: str) -> tuple[str, str]:
    from instsci.publisher_profiles import get_publisher_profile, infer_publisher_profile, list_publisher_profiles

    profile = infer_publisher_profile(doi)
    if profile is None:
        return "", ""
    for key in list_publisher_profiles():
        if get_publisher_profile(key).name == profile.name:
            return key, profile.name
    return "", profile.name


def open_run(parsed: inputs.ParsedInput, new: bool) -> tuple[Run, bool]:
    existing = None
    if not new:
        for task in sorted(common.RUNS_DIR.glob("run-*/state/task.json"), reverse=True):
            data = common.read_json(task, {}) or {}
            if data.get("fingerprint") == parsed.fingerprint and data.get("tool") == common.COMMAND:
                existing = task.parent.parent
                break
    resumed = existing is not None
    if existing is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        existing = common.RUNS_DIR / f"run-{stamp}-{uuid.uuid4().hex[:4]}"
    run = Run(existing)
    if not resumed:
        run.task = {"tool": common.COMMAND, "version": common.VERSION, "run_id": existing.name, "fingerprint": parsed.fingerprint,
                    "input": str(parsed.path), "sheet": parsed.sheet, "created_at": common.now_iso(),
                    "collection": COLLECTION}
    known = {r["doi"].casefold(): r for r in run.records}
    for item in parsed.records:
        if item.key in known:
            known[item.key]["rows"] = sorted(set(known[item.key]["rows"]) | set(item.rows))
            continue
        key, name = publisher_of(item.doi)
        run.records.append({"rid": record_id(item.doi), "doi": item.doi, "title": item.title, "year": item.year,
                            "rows": item.rows, "publisher_key": key, "publisher": name or "未知",
                            "result": "pending", "stage": "", "message": "", "attempts": 0})
    run.task["no_doi_rows"] = parsed.no_doi_rows
    run.save()
    return run, resumed


# =========================================================================== broker

def publisher_skipped(rec: dict) -> bool:
    skipped = common.skipped_publishers()
    return bool(skipped) and (str(rec.get("publisher_key", "")).casefold() in skipped
                              or str(rec.get("publisher", "")).casefold() in skipped)


def broker_state() -> dict:
    return common.read_json(common.BROKER_STATE, {}) or {}


def stop_broker(wait: int = 40) -> bool:
    """Stop the current broker. True also when a running task has already started a new one."""
    if not common.broker_alive():
        return True
    pid = common.FileLock(common.BROKER_LOCK).owner_pid()
    common.BROKER_STOP.write_text("stop", encoding="utf-8")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not common.broker_alive() or common.FileLock(common.BROKER_LOCK).owner_pid() != pid:
            return True
        time.sleep(1)
    if pid:
        common.kill_pids([pid])
    common.kill_pids(common.chrome_pids_using(common.PROFILE_DIR))
    time.sleep(2)
    return not common.broker_alive() or common.FileLock(common.BROKER_LOCK).owner_pid() != pid


def on_user_desktop(state: dict) -> bool:
    """The broker sits where the user can see it: the interactive desktop, not in session 0
    (which has a WinSta0\\Default of its own that no screen shows)."""
    return str(state.get("desktop", "")).lower() == "winsta0\\default" and state.get("session") != 0


def describe_broker(state: dict) -> str:
    desktop = state.get("desktop", "?")
    window = state.get("window") or {}
    where = "用户桌面" if on_user_desktop(state) else f"隐藏桌面 {desktop}"
    session = state.get("session")
    if window.get("found"):
        shown = "窗口已显示" + ("（当前最小化）" if window.get("iconic") else "")
    else:
        shown = "窗口未检测到"
    return (f"PID {state.get('pid')}，{where}（{desktop}" + (f"，会话 {session}" if session is not None else "")
            + f"），{shown}，启动方式 {state.get('launch_method') or '?'}")


def broker_error(text: str) -> str:
    if "Session 0" in text:  # InstSci's own refusal names a helper script this program does not have
        return "浏览器进程落在 Windows 会话 0（服务会话），屏幕上显示不出来"
    return text


def broker_outdated(state: dict) -> str:
    """Why a running (idle) browser should be restarted before the next paper: '' when it is current."""
    if state.get("current"):
        return ""
    if state.get("version") != common.VERSION:
        return "浏览器进程是旧版本，正在重启为当前版本…"
    if state.get("proxy", common.proxy_label()) != common.proxy_label():
        return f"代理设置已改为“{common.proxy_label()}”，正在重启下载浏览器…"
    if state.get("browser_dir", str(common.browser_dir())) != str(common.browser_dir()):
        return "浏览器组件的位置已更改，正在重启下载浏览器…"
    return ""


def ensure_component(log) -> None:
    """Download the browser component before the browser starts (only the first time).

    Done here rather than by CloakBrowser inside the broker: it has its own network choice, continues
    an interrupted download and reports progress (see component.py)."""
    from . import component

    try:
        if component.installed():
            return
        component.ensure(log=log, should_stop=stop_requested)
    except component.Stopped:
        if stop_requested():
            raise StopRequested()
        raise StopRun("浏览器组件的下载已停止。已下载的部分保留着，下次开始下载文献时从中断处继续。")
    except component.ComponentError as exc:
        raise StopRun(str(exc))


def ensure_broker(log) -> dict:
    """Make sure exactly one broker runs on the user's visible desktop."""
    if common.broker_alive():
        state = broker_state()
        on_desktop = on_user_desktop(state)
        outdated = broker_outdated(state)
        if on_desktop and not outdated:
            return state
        log(f"[浏览器] {outdated}" if on_desktop else
            f"[浏览器] 现有浏览器进程不在用户桌面（{state.get('desktop')}），正在重启到用户桌面…")
        stop_broker()
    errors: list[str] = []
    os.environ["CLOAKBROWSER_CACHE_DIR"] = str(common.browser_dir())  # settings may have changed since start
    ensure_component(log)
    for method in common.launch_methods():  # the desktop check below still applies
        token = uuid.uuid4().hex
        argv = common.module_command("broker", "--idle-minutes", str(BROKER_IDLE_MINUTES),
                                     "--launched-by", method, "--token", token, windowed=True)
        if method == "CreateProcess":
            argv.append("--spawn")  # trampoline: the broker must not stay in our process tree
        common.BROKER_STATE.unlink(missing_ok=True)
        try:
            pid = common.launch_with(method, argv, common.CACHE)
        except Exception as exc:
            errors.append(f"{method}: {exc}")
            continue
        log(f"[浏览器] 正在用户桌面启动浏览器（{method}）…")
        started = time.monotonic()
        deadline = started + 180
        state: dict = {}
        ours = False
        while time.monotonic() < deadline:
            state = broker_state()
            ours = state.get("token") == token
            if ours and state.get("status") in ("ready", "error", "stopped"):
                break
            if not ours and common.broker_alive() is False and time.monotonic() - started > 30:
                break  # nothing came up within 30 s
            time.sleep(1)
        if not ours or state.get("status") != "ready":
            errors.append(f"{method}: {broker_error(state.get('last_error') or '启动超时')}")
            stop_broker(10)
            continue
        if not on_user_desktop(state):
            errors.append(f"{method}: 浏览器落在 {state.get('desktop')}（会话 {state.get('session')}）")
            stop_broker(20)
            continue
        time.sleep(6)  # let the heartbeat look for the window
        return broker_state()
    message = "无法在用户桌面启动浏览器：" + " | ".join(errors)
    if common.in_service_session():
        sessions = common.own_desktop_sessions()
        if sessions == []:
            message += "。没有找到本账户登录着的桌面"
        message += "。" + SESSION0_HELP
    raise StopRun(message)


def ensure_viewer(log) -> None:
    """Open the progress window on the user's desktop unless this output is already visible there."""
    if common.FileLock(common.GUI_LOCK).held_by_other():
        log("[进度窗口] “文献下载工具”窗口已打开，进度显示在那个窗口里")
        return
    if common.own_console_visible() or common.FileLock(common.VIEWER_LOCK).held_by_other():
        return
    for method in common.launch_methods():
        argv = (common.module_command("watch", "--spawn", windowed=True) if method == "CreateProcess"
                else common.module_command("watch"))
        try:
            common.launch_with(method, argv, common.CACHE)
        except Exception:
            continue
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if common.FileLock(common.VIEWER_LOCK).held_by_other():
                log("[进度窗口] 已在桌面打开“文献下载进度”窗口（只显示进度，关闭不影响下载）")
                return
            time.sleep(0.5)
    log(f"[进度窗口] 没能打开进度窗口（不影响下载；可运行 {common.COMMAND} status 查看进度）")


def submit_job(rec: dict, output_dir: Path, institution: str, aliases: tuple[str, ...]) -> str:
    job_id = f"{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
    job = {"id": job_id, "publisher": rec["publisher_key"], "output_dir": str(output_dir),
           "records": [{"doi": rec["doi"], "title": rec.get("title", ""), "published": rec.get("year", ""), "url": ""}],
           "institution": institution, "institution_aliases": list(aliases),
           "login_timeout": LOGIN_TIMEOUT, "pdf_timeout": PDF_TIMEOUT, "skip_after": common.skip_after(),
           "created_at": common.now_iso()}
    common.write_json(common.QUEUE_DIR / f"{job_id}.job.json", job)
    return job_id


def job_files(job_id: str) -> dict:
    return {kind: common.QUEUE_DIR / f"{job_id}.{kind}.json" for kind in ("job", "running", "done")}


def active_seconds(started: float, now: float, human_total: float, human_since: float) -> float:
    """Time spent on a paper, not counting the time it waited for the user (verification, login)."""
    return now - started - human_total - (now - human_since if human_since else 0.0)


def wait_job(run: Run, rec: dict, job_id: str) -> tuple[dict, bool]:
    files = job_files(job_id)
    started = time.monotonic()
    last_note = started
    shown_episode = None
    human_started = 0.0
    saw_human = False
    restarts = 0
    cancel_sent = False
    limit = common.skip_after()
    human_total = human_since = 0.0  # time waiting for the user does not count towards `limit`
    while True:
        if not cancel_sent and stop_requested():
            common.write_json(common.cancel_path(job_id), {"reason": "stop", "at": common.now_iso()})
            run.log("        [停止] 收到停止请求，正在中止本篇…")
            cancel_sent = True
        if not cancel_sent and publisher_skipped(rec):
            common.write_json(common.cancel_path(job_id), {"reason": "skip_publisher", "at": common.now_iso()})
            run.log(f"        [跳过] {rec['publisher']} 已设为未订阅，正在中止本篇…")
            cancel_sent = True
        if (not cancel_sent and limit
                and active_seconds(started, time.monotonic(), human_total, human_since) > limit):
            common.write_json(common.cancel_path(job_id), {"reason": "timeout", "at": common.now_iso()})
            run.log(f"        [超时] 本篇已处理 {limit // 60} 分钟仍未下载成功，先跳过，继续下一篇"
                    "（可以稍后重试；时长可在“设置”里改）")
            cancel_sent = True
        done = common.read_json(files["done"])
        if done is not None:
            files["done"].unlink(missing_ok=True)
            if shown_episode is not None:
                run.log("        [继续] 人工处理已结束")
            return done, saw_human
        if not common.broker_alive():
            if not files["job"].exists() and not files["running"].exists():
                return {"error": "broker_died"}, saw_human
            if restarts >= 2:
                raise StopRun(f"浏览器进程反复退出，请查看 {common.BROKER_LOG}")
            restarts += 1
            run.log("        [浏览器] 浏览器进程已退出，正在重新启动…")
            ensure_broker(run.log)
            continue
        state = broker_state()
        human = state.get("human") or {}
        now = time.monotonic()
        waiting_for_user = (human.get("kind") in ("challenge", "login")
                            and str(human.get("doi", "")).casefold() == rec["doi"].casefold())
        if waiting_for_user and not human_since:
            human_since = now
        elif not waiting_for_user and human_since:
            human_total += now - human_since
            human_since = 0.0
        if human and str(human.get("doi", "")).casefold() == rec["doi"].casefold():
            if shown_episode != human.get("number"):
                shown_episode = human.get("number")
                human_started = now
                if human.get("kind") == "stuck":
                    window = (state.get("window") or {}).get("title", "")
                    run.log(f"        [可能卡住] 本篇已处理 {int(now - started)} 秒，浏览器停在“{window}”。已弹窗提醒。"
                            f"若需登录/验证请在浏览器完成；若学校未订阅 {rec['publisher']}，运行 "
                            f"{common.COMMAND} skip-publisher {rec.get('publisher_key') or rec['publisher']}；"
                            f"只跳过本篇运行 {common.COMMAND} skip")
                else:
                    saw_human = True
                    what = "人机验证" if human.get("kind") == "challenge" else "机构登录"
                    run.log(f"        [需要人工] {human.get('publisher')} 要求{what}：浏览器已切到最前并弹窗提醒，"
                            f"请在浏览器里完成（最长等待 {LOGIN_TIMEOUT // 60} 分钟）")
                last_note = now
            elif now - last_note >= 60:
                waiting_for = {"challenge": "人机验证", "login": "登录"}.get(human.get("kind"), "本篇完成或跳过")
                run.log(f"        [等待人工] 仍在等待{waiting_for}，已等待 {int(now - human_started)} 秒")
                last_note = now
        else:
            if shown_episode is not None:
                run.log(f"        [继续] 人工处理完成（用时 {int(now - human_started)} 秒），继续下载")
                shown_episode = None
                last_note = now
            elif now - last_note >= 90:
                run.log(f"        [..] 仍在下载（已用 {int(now - started)} 秒）")
                last_note = now
        if now - started > JOB_TIMEOUT:
            return {"error": "driver_timeout"}, saw_human
        time.sleep(2)


# =========================================================================== per record

def classify(reason: str, state: str) -> tuple[str, str]:
    r, s = str(reason or "").lower(), str(state or "").lower()
    if r in HUMAN_REASONS or s in HUMAN_REASONS:
        return "auth_pending", "人机验证或机构登录未在时限内完成"
    if r in ("institution_pdf_entitlement_missing", "not_entitled", "access_denied"):
        return "no_access", "出版社页面显示本机构无此文献权限"
    if r.startswith("notentitled"):
        return "not_licensed", "学校登录有效，但出版社对这篇仍要求机构登录：学校未订阅该期刊"
    if r == "pdf_not_captured":
        return "no_access", "未获取到 PDF（可能无权限，或页面未提供 PDF）"
    if r in ("network_error", "timeout", "navigation_error") or r.startswith("timeout"):
        return "failed", "网络或页面超时"
    if r in RESTART_REASONS:
        return "failed", "浏览器被关闭或重启"
    if r == "driver_timeout":
        return "failed", f"下载超过 {JOB_TIMEOUT // 60} 分钟未结束"
    return "failed", reason or state or "未知原因"


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]{3,}", text.casefold())


def ensure_title(rec: dict) -> None:
    """A bare DOI has no title to check the PDF against: ask Crossref (cached) before judging the file."""
    if len(_words(rec.get("title", ""))) >= 3:
        return
    try:
        from . import resolve

        meta = resolve.lookup_doi(rec["doi"]) or {}
    except Exception:  # offline or Crossref down: verify_pdf then insists on the DOI being printed in the PDF
        meta = {}
    if meta.get("title"):
        rec["title"] = meta["title"]


def verify_pdf(pdf: Path, rec: dict, instsci_verified: bool = False) -> dict:
    """Is this file really the paper? Raises ValueError with the reason when it is not.

    Publisher pages link other PDFs too (journal flyers, supplements); the download core's own
    check is loose (three title words anywhere), so it is recorded but not relied upon.
    """
    import pymupdf

    with pdf.open("rb") as stream:
        if not stream.read(5).startswith(b"%PDF-"):
            raise ValueError("文件不是 PDF")
    with pymupdf.open(pdf) as document:
        pages = len(document)
        texts = [page.get_text() for page in document]
    total = sum(len(t) for t in texts)
    head = " ".join(texts[:2])

    def compact(text: str) -> str:
        return re.sub(r"\s+", "", text).casefold().replace("‐", "-").replace("–", "-")

    doi_ok = rec["doi"].casefold() in compact(head)
    title_words = _words(rec.get("title", ""))
    head_words = set(_words(head))
    title_ratio = (sum(w in head_words for w in title_words) / len(title_words)) if len(title_words) >= 3 else 0.0
    if total < 1500:
        raise ValueError(f"PDF 正文过短（{total} 字符），可能是预览页或错误页")
    if not doi_ok and title_ratio < 0.8:
        if len(title_words) >= 3:
            raise ValueError("PDF 前两页未找到该 DOI，题目也不匹配（可能下到了别的文件）")
        # No title to compare (bare DOI and Crossref unreachable): the DOI printed anywhere will do.
        if rec["doi"].casefold() not in compact(" ".join(texts)):
            raise ValueError("无法核对：没有题目可比对，PDF 里也没有找到该 DOI")
    return {"pages": pages, "bytes": pdf.stat().st_size, "text_chars": total, "doi_on_first_pages": doi_ok,
            "title_match": round(title_ratio, 2), "instsci_verified": instsci_verified,
            "sha256": zot.sha256_file(pdf)}


def finish(run: Run, rec: dict, result: str, message: str) -> None:
    found = rec.pop("found", "")  # what look_for_existing saw, e.g. a Zotero item without a PDF
    if found and result not in ("existing", "completed"):
        message += f"；{found}"
    rec["result"] = result
    rec["message"] = message
    rec["stage"] = "finished"
    work = run.work_dir / rec["rid"]
    try:
        residual = common.safe_rmtree(work, run.work_dir) if work.exists() else []
        rec["cleanup"] = "done" if not residual else "pending"
        rec["residual_paths"] = residual
    except Exception as exc:
        rec["cleanup"] = "pending"
        rec["residual_paths"] = [str(work)]
        rec["message"] += f"；清理失败：{exc}"
    (run.state_dir / "snapshots" / f"{rec['rid']}.json").unlink(missing_ok=True)
    rec["updated_at"] = common.now_iso()
    run.save()
    tail = "" if rec["cleanup"] == "done" else "（注意：临时文件未清理干净）"
    run.log(f"  -> {LABELS.get(result, result)}：{rec['message']}{tail}")


def import_and_verify(run: Run, rec: dict, ctx: dict) -> None:
    zotero: zot.Zotero = ctx["zotero"]
    snapshot_path = run.state_dir / "snapshots" / f"{rec['rid']}.json"
    if rec.get("stage") not in ("import_submitted", "stored"):  # never POST the same PDF twice
        if not zotero.instance_unchanged():
            raise StopRun("Zotero 实例已变化（换了文库目录或重装），请检查后重新运行")
        if zotero.find_doi(rec["doi"]):
            finish(run, rec, "existing", "导入前发现 Zotero 已有该 DOI，未重复导入")
            return
        pdf = Path(rec["pdf"]["path"])
        if not pdf.exists() or zot.sha256_file(pdf) != rec["pdf"]["sha256"]:
            rec["stage"] = ""
            raise ValueError("临时 PDF 已不存在或被改动；重新运行同一命令会重新下载")
        common.write_json(snapshot_path, zotero.snapshot_keys())
        rec["zotero"] = {"server_id": zotero.server_id, "collection_key": zotero.collection_key,
                         "session_id": str(uuid.uuid4())}
        rec["stage"] = "import_submitted"
        run.save()
        response = zotero.import_pdf(pdf, rec["doi"], rec["zotero"]["session_id"], run.log)
        rec["zotero"]["import"] = response
        run.save()
    keys_before = common.read_json(snapshot_path, None)
    if keys_before is None:
        finish(run, rec, "needs_review", "导入结果不明（缺少导入前快照），请在 Zotero 中检查该 DOI")
        return
    try:
        info = zotero.reconcile(keys_before, rec["pdf"]["sha256"], rec["doi"], run.root)
    except zot.ZoteroError as exc:
        finish(run, rec, "needs_review", f"已提交导入，但未能核实保存结果：{exc}")
        return
    rec["zotero"].update(info)
    rec["zotero"]["stored_ts"] = time.time()
    rec["stage"] = "stored"
    run.save()
    if not info["parent_key"]:
        # Zotero recognises in the background and can take minutes: the next paper is not held
        # up for it; recheck_recognition() looks again before the run ends.
        finish(run, rec, "stored_unrecognized",
               f"PDF 已保存为独立附件，Zotero 尚未识别出父条目（{info['item_link']}）{folder_note(rec)}")
    else:
        finish(run, rec, *recognition_verdict(rec))


def folder_note(rec: dict) -> str:
    name = (rec.get("library") or {}).get("name", "")
    return f"；文件夹里另存为 {name}" if name else ""


def page_count(pdf: Path):
    try:
        import pymupdf

        with pymupdf.open(pdf) as document:
            return len(document)
    except Exception:
        return "?"


def deliver(run: Run, rec: dict, ctx: dict) -> None:
    """Hand the verified PDF to every place the user asked for: the folder, Zotero, or both."""
    library, zotero = ctx.get("library"), ctx.get("zotero")
    if library is not None and not rec.get("library"):
        try:
            from . import resolve

            meta = resolve.lookup_doi(rec["doi"])
        except Exception:  # no network for the metadata: file it under its DOI
            meta = None
        entry = library.add(Path(rec["pdf"]["path"]), rec["doi"],
                            meta or {"title": rec.get("title", ""), "year": rec.get("year", "")}, rec["pdf"]["sha256"])
        rec["library"] = {"name": entry["file"], "file": str(library.root / entry["file"])}
        run.save()
    if zotero is not None and rec.get("zotero_fill"):
        attach_existing(run, rec, ctx)
        return
    if zotero is not None and not rec.get("zotero_has"):
        import_and_verify(run, rec, ctx)
        return
    already = "；Zotero 里原本就有这篇" if rec.get("zotero_has") else ""
    finish(run, rec, "completed", f"{rec['pdf'].get('pages', '?')} 页，已保存为 {rec['library']['name']}{already}")


def recognition_verdict(rec: dict) -> tuple[str, str]:
    info = rec["zotero"]
    title = info.get("native_title") or ""
    if not info.get("doi_match"):
        return "needs_review", (f"Zotero 识别出的 DOI 为“{info.get('native_doi') or '空'}”，与清单不一致："
                                f"《{title[:80]}》 {info['item_link']}")
    if not info.get("collection_ok"):
        return "needs_review", f"已入库但未归入“{COLLECTION}”：{info['item_link']}{folder_note(rec)}"
    return "completed", (f"{rec['pdf'].get('pages', '?')} 页，已入 Zotero“{COLLECTION}”，识别为《{title[:80]}》 "
                         f"{info['item_link']}{folder_note(rec)}")


def recheck_recognition(run: Run, wait: bool) -> None:
    """Papers stored as bare PDFs: adopt the parent item once Zotero has recognised them."""
    import urllib.error

    pending = [r for r in run.records if r.get("result") == "stored_unrecognized"
               and (r.get("zotero") or {}).get("attachment_key")]
    announced = False
    while pending:
        waiting = []
        for rec in pending:
            info = rec["zotero"]
            try:
                _, attachment, _ = zot.request(f"/api/users/0/items/{info['attachment_key']}?format=json")
                parent_key = attachment["data"].get("parentItem", "")
                if not parent_key:
                    waiting.append(rec)
                    continue
                _, parent, _ = zot.request(f"/api/users/0/items/{parent_key}?format=json")
            except urllib.error.HTTPError:
                continue  # the attachment is gone (deleted or merged by the user): leave the record as it is
            except Exception:
                waiting.append(rec)
                continue
            data = parent["data"]
            native_doi = data.get("DOI", "").strip()
            info.update(parent_key=parent_key, native_title=data.get("title", ""), native_doi=native_doi,
                        doi_match=native_doi.casefold() == rec["doi"].casefold(),
                        collection_ok=info.get("collection_key") in data.get("collections", []),
                        item_link="zotero://select/library/items/" + parent_key)
            rec["result"], rec["message"] = recognition_verdict(rec)
            rec["updated_at"] = common.now_iso()
            run.save()
            run.log(f"  -> {LABELS[rec['result']]}（Zotero 稍后完成了识别）：{rec['doi']}  {rec['message']}")
        pending = [rec for rec in waiting
                   if wait and time.time() - float(rec["zotero"].get("stored_ts") or 0) < RECOGNITION_WAIT]
        if not pending or stop_requested():
            break
        if not announced:
            announced = True
            run.log(f"[Zotero] 有 {len(pending)} 篇的 PDF 已存入，Zotero 还在识别题录；最多再等 "
                    f"{RECOGNITION_WAIT // 60} 分钟（不影响已下载的文件）…")
        time.sleep(10)


def download(run: Run, rec: dict, ctx: dict) -> dict | None:
    """Return the verified PDF info, or finish the record with a failure and return None."""
    work = run.work_dir / rec["rid"]
    output = work / "download"
    for attempt in (1, 2):
        job_id = rec.get("job_id", "")
        files = job_files(job_id) if job_id else {}
        pending = job_id and any(path.exists() for path in files.values())
        if not pending:
            if output.exists():
                common.safe_rmtree(output, run.work_dir)
            output.mkdir(parents=True, exist_ok=True)
            state = ensure_broker(run.log)
            if not ctx.get("browser_announced"):  # started only now: papers that are already there need no browser
                ctx["browser_announced"] = True
                run.log(f"        [浏览器] {describe_broker(state)}")
                run.log("        [浏览器] 需要人机验证或学校登录时，浏览器会自动切到最前并弹出置顶提示框。")
            job_id = submit_job(rec, output, ctx["institution"], ctx["aliases"])
            rec.update(stage="downloading", job_id=job_id, attempts=rec.get("attempts", 0) + 1)
            run.save()
        run.log("        下载中（浏览器）…")
        summary, saw_human = wait_job(run, rec, job_id)
        rec["job_id"] = ""
        cancel = common.read_json(common.cancel_path(job_id))
        common.cancel_path(job_id).unlink(missing_ok=True)
        if stop_requested() or (cancel or {}).get("reason") == "stop":
            # Not a verdict on this paper: put it back so the next run downloads it.
            rec.update(stage="", result="pending", message="")
            if work.exists():
                common.safe_rmtree(work, run.work_dir)
            run.save()
            raise StopRequested()
        if cancel is not None or publisher_skipped(rec):
            if publisher_skipped(rec):
                finish(run, rec, "not_subscribed", f"{rec['publisher']} 已设为未订阅，跳过")
            elif (cancel or {}).get("reason") == "timeout":
                finish(run, rec, "timeout", f"处理超过 {common.skip_after() // 60} 分钟仍未下载成功，已先跳过"
                                            "（可以稍后重试；在浏览器里打开文献页面看看是否有权限）")
            else:
                finish(run, rec, "skipped", "已按要求跳过本篇")
            return None
        manifest = common.read_json(output / "complete" / "manifest.json", []) or []
        entry = next((m for m in manifest if str(m.get("doi", "")).casefold() == rec["doi"].casefold()), {})
        pdf_path = Path(entry["pdf_path"]) if entry.get("pdf_path") else None
        if pdf_path and pdf_path.exists() and pdf_path.resolve().is_relative_to(work.resolve()):
            try:
                ensure_title(rec)
                info = verify_pdf(pdf_path, rec, instsci_verified=entry.get("verified_match") is True)
            except Exception as exc:
                finish(run, rec, "needs_review", f"下载到的 PDF 未通过核对：{exc}")
                return None
            info["path"] = str(pdf_path)
            rec["pdf"] = info
            rec["stage"] = "downloaded"
            run.save()
            return info
        reason = summary.get("error") or entry.get("reason") or ""
        state = entry.get("state", "")
        result, message = classify(reason, state)
        retry = attempt == 1 and (reason in RESTART_REASONS
                                  or (saw_human and result not in ("auth_pending", "not_licensed")))
        if retry:
            run.log(f"        [重试] {message}；会话已更新，自动重试一次")
            continue
        finish(run, rec, result, message + (f"（{reason}）" if reason and reason not in message else ""))
        return None
    return None


def process_record(run: Run, rec: dict, ctx: dict) -> None:
    if rec.get("stage") in ("import_submitted", "stored"):
        import_and_verify(run, rec, ctx)
        return
    if rec.get("stage") == "downloaded" and rec.get("pdf") and Path(rec["pdf"]["path"]).exists():
        deliver(run, rec, ctx)
        return
    # Asked before the publisher checks: a paper the user already has needs no download, whoever published it.
    if not rec.get("job_id") and look_for_existing(run, rec, ctx):
        return
    if publisher_skipped(rec):
        if rec.get("job_id"):
            common.cancel_path(rec["job_id"]).write_text("{}", encoding="utf-8")
        finish(run, rec, "not_subscribed",
               f"{rec['publisher']} 已设为未订阅，跳过（恢复：{common.COMMAND} unskip-publisher {rec.get('publisher_key')}）")
        return
    if not rec.get("publisher_key"):
        finish(run, rec, "unsupported", f"DOI 前缀 {rec['doi'].split('/')[0]} 暂无浏览器下载配置（{rec['publisher']}）")
        return
    if download(run, rec, ctx) is None:
        return
    deliver(run, rec, ctx)


def look_for_existing(run: Run, rec: dict, ctx: dict) -> bool:
    """Is the paper already where the user keeps papers? Then it is finished here (True), not downloaded again.

    An item Zotero already has is also put into the chosen collection, and gets the PDF it lacks (downloaded
    now, or the copy in the folder), when the user turned that on and allowed us to change Zotero.
    """
    library, zotero = ctx.get("library"), ctx.get("zotero")
    for key in ("zotero_has", "zotero_fill", "found"):
        rec.pop(key, None)
    filed = library.find(rec["doi"]) if library is not None else None
    matches = zotero.find_doi(rec["doi"]) if zotero is not None else []
    notes = []
    if filed:
        rec["library"] = {"name": filed["file"], "file": str(library.root / filed["file"])}
        notes.append(f"文件夹里已有 {filed['file']}")
    if matches:
        info = zotero.describe_existing(matches[0])
        rec["zotero"], rec["zotero_has"] = info, True
        notes.append(zotero_note(info, zotero, ctx))
        if not info["has_pdf"] and (ctx.get("zotero_options") or {}).get("fill_pdf") and ctx.get("writer"):
            rec["zotero_fill"] = info["key"]
    found = "；".join(notes)
    if (library is None or filed) and (zotero is None or (matches and not rec.get("zotero_fill"))):
        finish(run, rec, "existing", found)
        return True
    rec["found"] = found  # told with whatever happens next (a failed download, an unsupported publisher…)
    if filed and zotero is not None:
        # Only Zotero lacks it (or its PDF): use the copy we already have instead of downloading again.
        path = library.root / filed["file"]
        rec["pdf"] = {"path": str(path), "sha256": zot.sha256_file(path), "pages": page_count(path)}
        rec["stage"] = "downloaded"
        run.save()
        run.log("        文件夹里已有这篇的 PDF，直接" + ("补进 Zotero 里原有的条目" if matches else "导入 Zotero") + "（不重新下载）")
        deliver(run, rec, ctx)
        return True
    return False


def zotero_note(info: dict, zotero: zot.Zotero, ctx: dict) -> str:
    """"Zotero 里已有《…》（含 PDF，已加进“X”） link". Puts the item into the collection when that is turned on."""
    options, problem = ctx.get("zotero_options") or {}, ctx.get("write_problem") or ""
    parts = ["含 PDF" if info["has_pdf"] else "没有 PDF"]
    if not info["has_pdf"] and options.get("fill_pdf") and not ctx.get("writer") and problem:
        parts.append(f"{problem}，没能补上")
    if not info["in_collection"]:
        if options.get("add_to_collection") and ctx.get("writer"):
            try:
                ctx["writer"].add_to_collection(info["key"], zotero.collection_key)
                info["in_collection"] = info["added"] = True
                parts.append(f"已加进“{COLLECTION}”")
            except zot.WriteRefused as exc:
                ctx["writer"], ctx["write_problem"] = None, "Zotero 里的授权已被清除"
                parts.append(f"没能加进“{COLLECTION}”：{exc}")
            except Exception as exc:
                parts.append(f"没能加进“{COLLECTION}”：{exc}")
        else:
            parts.append(f"不在“{COLLECTION}”" + (f"（{problem}，没能加进去）" if options.get("add_to_collection") and problem
                                                 else ""))
    return f"Zotero 里已有《{info['title'][:60]}》（{'，'.join(parts)}） {info['item_link']}"


def attach_existing(run: Run, rec: dict, ctx: dict) -> None:
    """Put the verified PDF under the item Zotero already has (it had none): no second item for the paper."""
    key, writer = rec["zotero_fill"], ctx.get("writer")
    if writer is None:  # a resumed task, and the permission has gone meanwhile
        finish(run, rec, "failed", f"PDF 已下载，但{ctx.get('write_problem') or '本工具未获 Zotero 授权'}，"
                                   f"没能补进 Zotero 里原有的条目{folder_note(rec)}")
        return
    added = (rec.get("zotero") or {}).get("added")  # put into the collection by look_for_existing
    _, parent, _ = zot.request(f"/api/users/0/items/{key}?format=json")
    info = ctx["zotero"].describe_existing(parent)
    if info["has_pdf"]:
        finish(run, rec, "existing", f"Zotero 里的《{info['title'][:60]}》已经有 PDF 了，没有再补 {info['item_link']}"
                                     f"{folder_note(rec)}")
        return
    try:
        stored = writer.attach_pdf(key, Path(rec["pdf"]["path"]), zot.attachment_name(parent))
    except zot.WriteRefused as exc:
        ctx["writer"], ctx["write_problem"] = None, "Zotero 里的授权已被清除"
        finish(run, rec, "failed", f"PDF 已下载并核对，但{exc}{folder_note(rec)}")
        return
    except Exception as exc:
        finish(run, rec, "failed", f"PDF 已下载并核对，但补进 Zotero 时出错：{exc}{folder_note(rec)}")
        return
    rec["zotero"] = {**info, **stored}
    where = f"，已加进“{COLLECTION}”" if added else "" if info["in_collection"] else f"，不在“{COLLECTION}”"
    finish(run, rec, "completed", f"{rec['pdf'].get('pages', '?')} 页，已补进 Zotero 里原有的条目"
                                  f"《{info['title'][:80]}》{where} {info['item_link']}{folder_note(rec)}")


# =========================================================================== commands

def prepare_zotero(log) -> zot.Zotero:
    if not zot.ping():
        exe = zot.find_zotero_exe()
        if exe is None:
            raise StopRun("Zotero 未运行，也没有找到 Zotero 的安装位置。请先安装并打开 Zotero，或把保存方式改成“只存到文件夹”。")
        log("[Zotero] 未运行，正在打开 Zotero…")
        common.launch_on_user_desktop([str(exe)], exe.parent)
        if not zot.wait_until_ready(150):
            raise StopRun("Zotero 启动超时。请手动打开 Zotero 后重新运行同一命令。")
    zotero = zot.Zotero(COLLECTION)
    try:
        zotero.preflight()
    except zot.ZoteroError as exc:
        raise StopRun(str(exc)) from exc
    return zotero


def zotero_write(log, zotero: zot.Zotero) -> dict:
    """For papers Zotero already has: the options, and the means to change Zotero if the user allowed it.

    {"zotero_options", "writer" (None without permission), "write_problem" (why not, shown with each paper)}.
    """
    options = common.zotero_options()
    wanted = [text for on, text in ((options["fill_pdf"], "补上缺少的 PDF"),
                                    (options["add_to_collection"], f"加进“{COLLECTION}”")) if on]
    if not wanted:
        return {"zotero_options": options, "writer": None, "write_problem": ""}
    writer, problem, current = None, "", zot.version()
    key = common.zotero_write_state().get("key")
    if current and current < zot.WRITE_MIN_VERSION:
        problem = f"Zotero {'.'.join(map(str, current))} 不能让其他程序修改文库（要 Zotero 10 或更新版本）"
    elif not key:
        problem = "本工具未获 Zotero 授权"
    else:
        candidate = zot.Writer(key, zotero.server_id)
        if candidate.works():
            writer = candidate
        else:
            problem = "Zotero 里的授权已被清除"
            common.save_zotero_write_state({})  # so the window asks again next time
    if writer is not None:
        log("[Zotero] 已获授权：Zotero 里已有的文献会" + "、".join(wanted))
    else:
        log(f"[Zotero] {problem}：Zotero 里已有的文献不会{'、'.join(wanted)}。在“设置 → 保存位置”里点“授权…”"
            f"（或运行 {common.COMMAND} zotero-auth），然后在 Zotero 弹出的窗口里点“始终允许”")
    return {"zotero_options": options, "writer": writer, "write_problem": problem}


def write_report(run: Run) -> Path:
    counts = Counter(r["result"] for r in run.records)
    lines = [f"# 文献下载结果 {run.task.get('run_id')}", "",
             f"- 清单：{run.task.get('input')}（工作表：{run.task.get('sheet') or '-'}）",
             f"- 更新时间：{common.now_iso()}",
             f"- 共 {len(run.records)} 条（按 DOI 去重）；另有 {len(run.task.get('no_doi_rows', []))} 行缺少或 DOI 不完整，未处理", ""]
    lines += [f"| 结果 | 数量 |", "| --- | --- |"]
    lines += [f"| {LABELS.get(k, k)} | {v} |" for k, v in counts.most_common()]
    for result in ("completed", "existing", "stored_unrecognized", "needs_review", "auth_pending", "no_access",
                   "failed", "timeout", "unsupported", "not_subscribed", "not_licensed", "skipped", "pending"):
        items = [r for r in run.records if r["result"] == result]
        if not items:
            continue
        lines += ["", f"## {LABELS[result]}（{len(items)}）", ""]
        for r in items:
            rows = ",".join(str(x) for x in r.get("rows", []))
            lines.append(f"- 行 {rows}｜{r['doi']}｜{r.get('publisher', '')}｜{r.get('message', '')}")
    residual = [p for r in run.records for p in r.get("residual_paths", [])]
    if residual:
        lines += ["", "## 未清理的临时文件", ""] + [f"- {p}" for p in residual]
    no_doi = run.task.get("no_doi_rows", [])
    if no_doi:
        lines += ["", f"## 缺少或不完整 DOI 的行（{len(no_doi)}，未处理，需在清单中补全）", ""]
        lines += [f"- 行 {x['row']}｜{x.get('reason', '缺少 DOI')}｜{x['title'][:100]}" for x in no_doi[:300]]
    path = run.state_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def print_summary(run: Run) -> None:
    counts = Counter(r["result"] for r in run.records)
    run.log("")
    run.log("==================== 结果汇总 ====================")
    run.log(f"共 {len(run.records)} 条：" + "，".join(f"{LABELS.get(k, k)} {v}" for k, v in counts.most_common()))
    for result in ("needs_review", "stored_unrecognized", "auth_pending", "no_access", "failed", "timeout",
                   "unsupported", "not_subscribed", "not_licensed", "skipped"):
        items = [r for r in run.records if r["result"] == result]
        if items:
            run.log(f"[{LABELS[result]}]")
            for r in items[:30]:
                run.log(f"  行 {','.join(map(str, r.get('rows', [])))}  {r['doi']}  {r.get('message', '')}")
            if len(items) > 30:
                run.log(f"  …另 {len(items) - 30} 条见报告")
    retry = sum(1 for r in run.records if r["result"] in RETRY_RESULTS)
    no_doi = len(run.task.get("no_doi_rows", []))
    if no_doi:
        run.log(f"另有 {no_doi} 行缺少或 DOI 不完整，未处理（列在报告末尾）")
    residual = [p for r in run.records for p in r.get("residual_paths", [])]
    run.log("临时文件：" + ("全部已清理" if not residual else f"{len(residual)} 处未清理，见报告"))
    run.log(f"报告：{run.state_dir / 'report.md'}")
    if retry:
        run.log(f"有 {retry} 条可重试：重新运行同一条命令即可只处理这些条目。")


def input_path(value: str) -> Path:
    """Relative paths may be given from the task root (e.g. 文献表)."""
    path = Path(value)
    if not path.is_absolute() and not path.exists() and (common.BASE / path).exists():
        path = common.BASE / path
    return path


def apply_institution(name: str) -> None:
    """Tell the download core (InstSci) which institution to choose on publisher login pages."""
    path = common.INSTSCI_HOME / "config.json"
    data = common.read_json(path, {}) or {}
    if name and (data.get("carsi_idp_name") != name or not data.get("carsi_enabled")):
        data.update(carsi_enabled=True, carsi_idp_name=name, institution_name_zh=name)
        common.write_json(path, data)


def pause(seconds: float) -> None:
    """Sleep between papers, waking up at once when a stop is requested."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not stop_requested():
        time.sleep(min(1.0, max(0.0, end - time.monotonic())))


def cmd_run(args) -> int:
    global COLLECTION
    lock = common.FileLock(common.DRIVER_LOCK)
    if not lock.acquire():
        print(f"[停止] 已有一个下载任务正在运行（PID {lock.owner_pid()}）。请等它结束，不要重复启动。")
        return 3
    try:
        common.STOP_FLAG.unlink(missing_ok=True)  # a stale request must not stop this new run
        if getattr(args, "institution", ""):
            settings = common.load_settings()
            settings["institution"] = args.institution.strip()
            common.save_settings(settings)
        if not common.setup_done():
            print("[停止] 还没有完成首次设置。打开图形界面按向导完成，或运行：")
            print(f"  {common.COMMAND} setup --institution \"你的学校全称\" --store folder --accept")
            print("（--store 可选 folder 只存文件夹 / zotero 存入 Zotero / both 两者都要）")
            return 8
        mode = getattr(args, "store", "") or common.store_mode()
        COLLECTION = common.target_collection(getattr(args, "collection", ""))
        library = lib.Library(common.library_dir()) if mode in ("folder", "both") else None
        zotero = None
        try:
            parsed = inputs.load_records(input_path(args.input), args.sheet, args.filter, args.rows, args.limit)
        except ValueError as exc:
            print(f"[停止] {exc}")
            return 2
        try:
            common.ensure_instsci_home(print)
        except common.MigrationBlocked as exc:
            print(f"[停止] {exc}")
            return 4
        apply_institution(common.configured_institution())
        config = common.load_instsci_config()
        institution = common.institution_of(config)
        run, resumed = open_run(parsed, args.new)
        run.state_dir.mkdir(parents=True, exist_ok=True)
        common.write_json(common.CURRENT_RUN, {
            "token": uuid.uuid4().hex, "pid": os.getpid(), "run_dir": str(run.root), "started_at": common.now_iso(),
            "log_offset": run.log_path.stat().st_size if run.log_path.exists() else 0})
        todo = [r for r in run.records if r["result"] not in DONE_RESULTS]
        run.log("")
        run.task.update(collection=COLLECTION, store=mode)
        run.log(f"========== {common.APP_NAME} v{common.VERSION}  {'继续任务' if resumed else '新任务'} {run.root.name} ==========")
        run.log(f"清单：{parsed.path}  工作表：{parsed.sheet or '-'}  机构：{institution}")
        run.log(f"保存方式：{STORE_LABELS[mode]}" + (f"（文件夹：{library.root}）" if library is not None else ""))
        own_desktop = common.current_desktop()
        run.log(f"[环境] 本命令所在桌面：{own_desktop}"
                + (f"（{SESSION0_NOTE}）" if common.in_service_session() else
                   "" if common.desktop_is_user_visible() else "（隐藏桌面；浏览器会单独启动到用户桌面 WinSta0\\Default）"))
        if common.redirected_home():
            run.log("[注意] " + REDIRECT_NOTE)
        if not getattr(args, "no_window", False):  # getattr: callers may pass their own Namespace
            ensure_viewer(run.log)
        run.log(f"本清单 {len(run.records)} 条（按 DOI 去重），待处理 {len(todo)} 条，"
                f"缺少或不完整 DOI {len(parsed.no_doi_rows)} 行")
        by_publisher = Counter(r["publisher"] for r in todo)
        if todo:
            run.log("出版社分布：" + "，".join(f"{k} {v}" for k, v in by_publisher.most_common()))
        if not todo:
            if mode != "folder" and zot.ping():
                recheck_recognition(run, wait=False)
            write_report(run)
            print_summary(run)
            return 0
        try:
            if mode != "folder":
                zotero = prepare_zotero(run.log)
                COLLECTION = zotero.collection_label
                run.task["collection"] = COLLECTION
                run.log(f"[Zotero] 已连接，文献会保存到“{COLLECTION}”")
            ctx = {"zotero": zotero, "library": library, "institution": institution,
                   "aliases": common.institution_aliases(config, institution)}
            if zotero is not None:
                ctx.update(zotero_write(run.log, zotero))
            pacing = None if getattr(args, "no_pace", False) else common.pace()
            hits = 0
            for index, rec in enumerate(todo, 1):
                if stop_requested():
                    raise StopRequested()
                rows = ",".join(str(x) for x in rec.get("rows", []))
                run.log(f"[{index}/{len(todo)}] {rec['doi']}（{rec['publisher']}，行 {rows}）")
                attempts_before = rec.get("attempts", 0)
                try:
                    process_record(run, rec, ctx)
                except (StopRun, StopRequested, zot.ZoteroError):
                    raise
                except Exception as exc:
                    run.log(f"        [错误] {type(exc).__name__}: {exc}", console=False)
                    run.log(traceback.format_exc(), console=False)
                    if rec.get("stage") in ("import_submitted", "stored"):
                        finish(run, rec, "needs_review", f"导入阶段出错，结果待核实：{exc}")
                    else:
                        finish(run, rec, "failed", f"{type(exc).__name__}: {exc}")
                if pacing and index < len(todo) and rec.get("attempts", 0) != attempts_before:
                    hits += 1  # only papers that actually went to a publisher set the pace
                    if int(pacing["batch"] or 0) and hits % int(pacing["batch"]) == 0:
                        seconds = random.randint(*sorted(int(x) for x in pacing["rest"]))
                        run.log(f"[节奏] 已连续访问出版社 {hits} 篇，休息 {seconds // 60} 分 {seconds % 60} 秒"
                                "（降低被出版社限制的风险；可在设置里调整）")
                    else:
                        seconds = random.randint(*sorted(int(x) for x in pacing["gap"]))
                    pause(seconds)
        except StopRequested:
            if zotero is not None:
                recheck_recognition(run, wait=False)
            run.save()
            left = sum(1 for r in run.records if r["result"] not in DONE_RESULTS)
            run.log(f"[已停止] 按要求停止，进度已保存，还有 {left} 条未处理。重新运行同一条命令即可继续。")
            write_report(run)
            return 6
        except (StopRun, zot.ZoteroError) as exc:
            run.log(f"[停止] {exc}")
            run.log("问题解决后重新运行同一条命令即可从中断处继续。")
            write_report(run)
            return 5
        except KeyboardInterrupt:
            run.log("[中断] 已保存进度。重新运行同一条命令即可继续。")
            run.save()
            return 130
        if zotero is not None:
            recheck_recognition(run, wait=True)
        if run.work_dir.exists() and not any(run.work_dir.iterdir()):
            run.work_dir.rmdir()
        snapshots = run.state_dir / "snapshots"
        if snapshots.exists() and not any(snapshots.iterdir()):
            snapshots.rmdir()
        run.task["finished_at"] = common.now_iso()
        run.save()
        write_report(run)
        print_summary(run)
        return 0
    finally:
        common.STOP_FLAG.unlink(missing_ok=True)
        lock.release()


def cmd_plan(args) -> int:
    try:
        parsed = inputs.load_records(input_path(args.input), args.sheet, args.filter, args.rows, args.limit)
    except ValueError as exc:
        print(f"[停止] {exc}")
        return 2
    print(f"清单：{parsed.path}  工作表：{parsed.sheet or '-'}")
    incomplete = sum(1 for x in parsed.no_doi_rows if x.get("reason", "").startswith("DOI 不完整"))
    print(f"按 DOI 去重后 {len(parsed.records)} 条，缺少 DOI {len(parsed.no_doi_rows) - incomplete} 行，"
          f"DOI 不完整 {incomplete} 行")
    publishers = Counter(publisher_of(r.doi)[1] or f"不支持({r.doi.split('/')[0]})" for r in parsed.records)
    print("出版社分布：" + "，".join(f"{k} {v}" for k, v in publishers.most_common()))
    mode = common.store_mode()
    print(f"保存方式：{STORE_LABELS[mode]}")
    if mode in ("folder", "both"):
        library = lib.Library(common.library_dir())
        print(f"文件夹（{library.root}）里已有 {sum(1 for r in parsed.records if library.find(r.doi))} 条")
    if mode in ("zotero", "both") and zot.ping():
        try:
            zotero = zot.Zotero(common.target_collection())
            zotero.preflight()
            print(f"Zotero 中已有 {sum(1 for r in parsed.records if zotero.find_doi(r.doi))} 条")
        except Exception as exc:
            print(f"Zotero 查重跳过：{exc}")
    for record in parsed.records[:15]:
        print(f"  行 {','.join(map(str, record.rows))}  {record.doi}  {record.title[:70]}")
    if len(parsed.records) > 15:
        print(f"  …共 {len(parsed.records)} 条")
    return 0


def cmd_status(_args) -> int:
    alive = common.broker_alive()
    state = broker_state()
    print("浏览器：" + (describe_broker(state) + f"，状态 {state.get('status')}" if alive else "未运行"))
    if alive and state.get("human"):
        human = state["human"]
        print(f"  正在等待人工处理：{human.get('kind')} {human.get('doi')}（自 {human.get('since')}）")
    load = state.get("load") or {}
    if alive and load:
        print(f"  浏览器占用：CPU {load.get('cpu_pct')}%（100%＝1 个逻辑核），内存 {load.get('private_mb')} MB；"
              f"电脑剩余内存 {load.get('available_mb')} MB。浏览器为低优先级，前台程序优先")
    driver = common.FileLock(common.DRIVER_LOCK)
    print("下载任务：" + (f"运行中（PID {driver.owner_pid()}）" if driver.held_by_other() else "无"))
    tasks = sorted(common.RUNS_DIR.glob("run-*/state/task.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if tasks:
        run = Run(tasks[0].parent.parent)
        counts = Counter(r["result"] for r in run.records)
        print(f"最近任务：{run.root}")
        print("  " + "，".join(f"{LABELS.get(k, k)} {v}" for k, v in counts.most_common()))
    return 0


def resolve_publisher(name: str) -> tuple[str, str]:
    from instsci.publisher_profiles import get_publisher_profile, list_publisher_profiles

    wanted = name.strip().casefold()
    for key in list_publisher_profiles():
        profile_name = get_publisher_profile(key).name
        if wanted in (key.casefold(), profile_name.casefold()) or (wanted and wanted in profile_name.casefold()):
            return key, profile_name
    if wanted.startswith("10."):
        key, profile_name = publisher_of(wanted + "/x")
        if key:
            return key, profile_name
    raise ValueError(f"未知出版社：{name}；可用：{', '.join(list_publisher_profiles())}")


def cancel_current(reason: str, only_publisher: str = "") -> str:
    state = broker_state()
    current = state.get("current") or {}
    job_id = current.get("job_id", "")
    if not common.broker_alive() or not job_id:
        return ""
    if only_publisher and str(current.get("publisher", "")).casefold() != only_publisher.casefold():
        return ""
    common.write_json(common.cancel_path(job_id), {"reason": reason, "at": common.now_iso()})
    return str(current.get("doi", ""))


def cmd_skip(_args) -> int:
    doi = cancel_current("skip")
    print(f"已请求跳过当前这篇：{doi}（几秒内生效，任务继续下一篇）" if doi else "当前没有正在下载的文献。")
    return 0


def cmd_skip_publisher(args) -> int:
    try:
        key, name = resolve_publisher(args.publisher)
    except ValueError as exc:
        print(f"[停止] {exc}")
        return 2
    settings = common.load_settings()
    skipped = [p for p in settings.get("skip_publishers", []) if p.casefold() != key.casefold()]
    if args.command == "skip-publisher":
        settings["skip_publishers"] = skipped + [key]
        common.save_settings(settings)
        doi = cancel_current("skip_publisher", only_publisher=name)
        print(f"已记住：{name}（{key}）未订阅，之后的任务都会跳过它，结果中列为“未订阅的出版社（已跳过）”。")
        if doi:
            print(f"正在下载的 {doi} 属于该出版社，已请求中止，任务会继续下一篇。")
        print(f"如以后订阅了，运行：{common.COMMAND} unskip-publisher {key}")
    else:
        settings["skip_publishers"] = skipped
        common.save_settings(settings)
        print(f"已取消跳过 {name}（{key}）。重新运行同一条 run 命令即可下载这些条目。")
    return 0


def cmd_stop(_args) -> int:
    if not stop_broker():
        print("关闭浏览器失败，请手动关闭 CloakBrowser 窗口。")
    elif common.FileLock(common.DRIVER_LOCK).held_by_other():
        print("已关闭浏览器。注意：下载任务仍在运行，它会自动重新打开浏览器并重试当前这篇。")
    else:
        print("已关闭浏览器。")
    return 0


def cmd_clean(_args) -> int:
    if common.FileLock(common.DRIVER_LOCK).held_by_other():
        print("有下载任务正在运行，暂不清理。")
        return 3
    stop_broker()
    removed = 0
    for directory in (common.TMP_DIR, common.QUEUE_DIR):
        if directory.exists():
            for child in directory.iterdir():
                if child.is_dir():
                    common.safe_rmtree(child, directory)
                else:
                    child.unlink(missing_ok=True)
                removed += 1
    for name in ("cache", "papers"):
        target = common.INSTSCI_HOME / name
        if target.exists():
            common.safe_rmtree(target, common.INSTSCI_HOME)
            removed += 1
    print(f"已清理临时内容 {removed} 项；保留了浏览器登录资料、浏览器组件和任务记录。")
    print(f"数据文件夹当前大小：{data_size() / 1e6:.0f} MB（{common.BASE}）")
    return 0


def data_size() -> int:
    """Bytes in the data home, not counting the program itself (the installer puts it in <home>\app)."""
    program = common.BASE / "app"
    return common.dir_size(common.BASE) - (common.dir_size(program) if program.is_dir() else 0)


def cmd_doctor(_args) -> int:
    settings = common.load_settings()
    mode = common.store_mode(settings)
    print(f"{common.APP_NAME} {common.VERSION}")
    print(f"数据文件夹：{common.BASE}（{data_size() / 1e6:.0f} MB）")
    if common.redirected_home():
        print("[注意] " + REDIRECT_NOTE)
    print("首次设置：" + ("已完成" if common.setup_done() else f"未完成（运行 {common.COMMAND} setup 或打开图形界面）"))
    print(f"学校/机构：{settings.get('institution') or '（未设置）'}")
    print(f"保存方式：{STORE_LABELS[mode]}" + (f"，文件夹 {common.library_dir(settings)}" if mode != "zotero" else ""))
    print(f"网络：下载浏览器 {common.proxy_label(settings)}；下载浏览器组件和查 DOI {common.data_proxy_label(settings)}；"
          f"{skip_after_label(settings)}")
    print(f"浏览器组件：{component_line(settings)}")
    print(f"登录资料：{'已有' if (common.PROFILE_DIR / 'Default').exists() else '还没有（第一次下载时需要登录学校账号）'}")
    if common.in_service_session():
        sessions = common.own_desktop_sessions()
        if sessions is None:
            signed_in = "无法读取本账户登录的桌面"
        elif not sessions:
            signed_in = "没有找到本账户登录着的桌面，浏览器打不开"
        else:
            signed_in = "本账户登录着的桌面：会话 " + "、".join(
                f"{s['id']}" + ("" if s["active"] else "（已断开）") for s in sessions)
        print(f"本进程桌面：{common.current_desktop()}（{SESSION0_NOTE}；{signed_in}）")
    else:
        print(f"本进程桌面：{common.current_desktop()}（用户正在看的桌面：{common.input_desktop() or '无法读取'}）")
    alive = common.broker_alive()
    print("下载浏览器：" + (describe_broker(broker_state()) if alive else "未运行"))
    if mode != "folder":
        print("Zotero：" + ("运行中" if zot.ping() else "未运行") + f"（详细检查：{common.COMMAND} zotero）")
    print("文件位置：")
    for name, path, what in common.locations(settings):
        print(f"  {name}：{path}" + (f"（{what}）" if what else ""))
    print(f"给 AI 助手的说明：{common.skill_file()}（或运行 {common.COMMAND} skill）")
    return 0


def component_line(settings: dict | None = None) -> str:
    from . import component

    activity = common.component_activity()
    if activity.get("state") in component.ACTIVE:
        text = "正在" + ("导入" if activity.get("action") == "import" else "下载") + "：" + component.progress_text(activity)
    else:
        text = component.describe() + ("" if component.installed() else "（第一次下载文献时自动下载，约 540 MB）")
    return f"{text}（{common.browser_dir(settings)}）"


def cmd_browser(args) -> int:
    """The browser component: status, download now, import an archive / folder, stop a download."""
    from . import component

    choice = None
    if getattr(args, "proxy", ""):
        choice = common.parse_data_proxy(args.proxy)
        if choice is None:
            print(f"[停止] 联网方式无效：{args.proxy}（auto / direct / system，或代理地址如 127.0.0.1:7890）")
            return 2
    action = args.action or "status"
    if action == "status":
        print(f"浏览器组件：{component_line()}")
        print(f"需要的版本：{component.version()}（发布页 {component.release_page()}）")
        print(f"下载时的联网方式：{common.data_proxy_label(choice=choice)}")
        return 0
    if action == "stop":
        print("已请求停止下载浏览器组件（已下载的部分保留）。" if component.request_stop() else "没有正在下载的浏览器组件。")
        return 0
    try:
        if action == "download":
            component.ensure(log=print, choice=choice, wait=False)
        else:
            if not args.path:
                print(f"[停止] 请给出压缩包或文件夹：{common.COMMAND} browser import <路径>")
                return 2
            component.import_from(args.path, log=print, choice=choice)
    except component.Stopped:
        print("[已停止] 已下载的部分保留着，再运行一次同一命令从中断处继续。")
        return 6
    except component.ComponentError as exc:
        print(f"[停止] {exc}")
        return 1
    return 0


def cmd_skill(args) -> int:
    """Print the instructions for AI agents (SKILL.md), so an agent can learn the tool by itself."""
    path = common.skill_file()
    if args.path:
        print(path)
        return 0
    print(f"<!-- {path} ；命令：{common.command_path()} -->")
    print(path.read_text(encoding="utf-8"))
    return 0


def _short(text: str, limit: int = 70) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def print_resolution(items) -> None:
    for item in items:
        if item.kind == "doi":
            continue
        if item.kind == "bad":
            print(f"[无法识别] “{_short(item.raw)}”：{item.note}")
        elif item.status == "matched":
            where = "，".join(x for x in (item.journal, item.year) if x)
            print(f"[题目匹配] “{_short(item.query)}” → {item.doi}（《{_short(item.title, 60)}》{'，' + where if where else ''}）")
        elif item.status == "choose":
            print(f"[需要确认] “{_short(item.query)}”：不能确定是哪一篇，未下载。请让用户从候选中选一个，再用它的 DOI 运行 get：")
            for number, c in enumerate(item.candidates[:4], 1):
                where = "，".join(x for x in (c.get("author"), c.get("journal"), c.get("year")) if x)
                print(f"    {number}) {c['doi']}  《{_short(c['title'], 80)}》 {where}（相似度 {c['score']:.2f}）")
        else:
            print(f"[未找到] “{_short(item.query)}”：{item.note}")


def cmd_resolve(args) -> int:
    from . import resolve

    items = resolve.split_lines("\n".join(args.items))
    resolve.resolve_all(items)
    if args.json:
        print(json.dumps([resolve.as_dict(item) for item in items], ensure_ascii=False, indent=2))
        return 0
    for item in items:
        if item.kind == "doi":
            print(f"[DOI] {item.doi}")
    print_resolution(items)
    return 0


def cmd_get(args) -> int:
    from . import resolve

    if not common.setup_done():
        return cmd_run(argparse.Namespace(input="", institution=""))  # prints the first-run instructions
    text = "\n".join(args.items)
    if args.file:
        try:
            text += "\n" + input_path(args.file).read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            print(f"[停止] 读不到文件：{exc}")
            return 2
    items = resolve.split_lines(text)
    if not items:
        print(f"[停止] 没有给出 DOI 或题目。用法：{common.COMMAND} get 10.1016/xxxx \"某篇文献的题目\"")
        return 2
    titles = [item for item in items if item.kind == "title"]
    if titles:
        print(f"正在按题目查找 DOI：{len(titles)} 条（每条几秒）…", flush=True)
        resolve.resolve_all(items)
    print_resolution(items)
    ready: dict[str, tuple[str, str]] = {}
    for item in items:
        if item.kind == "doi" or item.status == "matched":
            ready.setdefault(item.doi.casefold(), (item.doi, item.title))
    unresolved = [item for item in items if item.kind == "bad" or (item.kind == "title" and item.status != "matched")]
    if not ready:
        print("没有可以直接下载的条目。")
        return 7
    path = resolve.write_list(list(ready.values()), "get")
    print(f"开始下载 {len(ready)} 篇（清单：{path}）", flush=True)
    code = cmd_run(argparse.Namespace(command="run", input=str(path), sheet=None, filter=[], rows="", limit=0,
                                      new=False, institution="", no_window=args.no_window,
                                      collection=args.collection, store=args.store, no_pace=args.no_pace))
    if unresolved:
        print(f"\n另有 {len(unresolved)} 条没有下载（见上面的 [需要确认] / [未找到] / [无法识别]）。")
    if code in (5, 6, 130):
        print(f"要继续这次下载：{common.COMMAND} run --input \"{path}\"")
    return code


def cmd_stop_task(_args) -> int:
    if not common.FileLock(common.DRIVER_LOCK).held_by_other():
        print("当前没有正在运行的下载任务。")
        return 0
    common.STOP_FLAG.write_text(common.now_iso(), encoding="utf-8")
    print("已请求停止：正在下载的这篇会中止并保留为“未处理”，任务随后结束（通常几秒，最长约一分半）。")
    print("进度已保存，重新运行同一条命令即可继续。")
    return 0


def cmd_show_browser(_args) -> int:
    if not common.broker_alive():
        print("下载浏览器没有在运行。")
        return 0
    common.RAISE_FLAG.write_text(common.now_iso(), encoding="utf-8")
    print("已请求把下载浏览器切到最前。")
    return 0


def gui_command() -> list[str]:
    return common.module_command("gui", windowed=True)


def cmd_gui(args) -> int:
    items = [text for text in getattr(args, "items", []) if text.strip()]
    if items:
        common.GUI_INBOX.mkdir(parents=True, exist_ok=True)
        head = "#start\n" if getattr(args, "start", False) else ""
        (common.GUI_INBOX / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.txt").write_text(
            head + "\n".join(items) + "\n", encoding="utf-8")
    was_open = common.FileLock(common.GUI_LOCK).held_by_other()
    common.launch_on_user_desktop(gui_command(), common.BASE)
    print(f"“{APP_TITLE}”窗口已经开着，已把它切到最前。" if was_open else f"已在桌面打开“{APP_TITLE}”窗口。")
    if items:
        print(f"已把 {len(items)} 条放进窗口的列表" + ("并开始下载。" if getattr(args, "start", False)
                                              else "；用户在窗口里点“开始下载”即可。"))
    return 0


def cmd_shortcuts(args) -> int:
    """Desktop and Start-menu shortcuts to the window (no --home: they follow the configured data home)."""
    command = gui_command()
    quote = common._ps_quote
    links = [f"(Join-Path ([Environment]::GetFolderPath('Programs')) '{APP_TITLE}.lnk')"]
    if not args.no_desktop:
        links.append(f"(Join-Path ([Environment]::GetFolderPath('Desktop')) '{APP_TITLE}.lnk')")
    if args.folder:
        links.append(quote(str(Path(args.folder).expanduser().resolve() / f"{APP_TITLE}.lnk")))
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $w = New-Object -ComObject WScript.Shell; "
        f"foreach ($p in @({', '.join(links)})) {{ $s = $w.CreateShortcut($p); "
        f"$s.TargetPath = {quote(command[0])}; $s.Arguments = {quote('-X utf8 -m ' + __package__ + '.gui')}; "
        f"$s.WorkingDirectory = {quote(str(Path(command[0]).parent))}; $s.IconLocation = {quote(str(common.ICON))}; "
        f"$s.Description = '{APP_TITLE}：输入 DOI 或题目，下载文献'; $s.Save(); Write-Output $p }}"
    )
    completed = common.run_powershell(script)
    made = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip().lower().endswith(".lnk")]
    if completed.returncode != 0 or not made:
        print(f"[停止] 创建快捷方式失败：{(completed.stderr or completed.stdout or '').strip()[:300]}")
        return 1
    for path in made:
        print(f"已创建快捷方式：{path}")
    return 0


def change_browser_dir(target: Path | None, log=print) -> str:
    """Keep the browser component in `target` from now on (None: the default data\\browser).

    A component that was already downloaded is moved along, so it is not downloaded again.
    Returns '' when done, else why not.
    """
    new = Path(target).expanduser().resolve() if target else common.DEFAULT_BROWSER_DIR.resolve()
    if target:
        problem = common.browser_dir_problem(new)
        if problem:
            return problem
    old = common.browser_dir().resolve()
    settings = common.load_settings()
    if old != new:
        if common.FileLock(common.DRIVER_LOCK).held_by_other():
            return "有下载任务正在运行，请等它结束后再更改"
        if common.component_activity():
            return "浏览器组件正在下载或导入，请等它结束（或停止它）后再更改"
        if not stop_broker():
            return "关不掉正在运行的下载浏览器，请先关闭它再更改"
        if old.is_dir() and any(old.iterdir()):
            log(f"正在把浏览器组件从 {old} 移到 {new}（约 540 MB，请稍候）…")
            new.mkdir(parents=True, exist_ok=True)
            for item in list(old.iterdir()):
                if (new / item.name).exists():
                    continue  # already there (moved earlier): keep the copy at the new place
                shutil.move(str(item), str(new / item.name))
            try:
                old.rmdir()  # only when empty
            except OSError:
                pass
    if new == common.DEFAULT_BROWSER_DIR.resolve():
        settings.pop("browser_dir", None)
    else:
        settings["browser_dir"] = str(new)
    common.save_settings(settings)
    os.environ["CLOAKBROWSER_CACHE_DIR"] = str(new)
    return ""


def skip_after_label(settings: dict | None = None) -> str:
    seconds = common.skip_after(settings)
    return f"单篇超过 {seconds // 60} 分钟未下载成功先跳过" if seconds else "单篇不限时"


def cmd_setup(args) -> int:
    """First-time choices from the command line (the window has a wizard for the same thing)."""
    if args.data_home:
        target = Path(args.data_home).expanduser().resolve()
        common.remember_home(target)
        print(f"数据文件夹已改为 {target}（下次启动生效；本次其余设置仍写入 {common.BASE}，请重新运行一次 setup）")
        return 0
    settings = common.load_settings()
    was_done = common.setup_done()
    if args.institution:
        settings["institution"] = args.institution.strip()
    if args.store:
        settings["store"] = args.store
    if args.library:
        settings["library_dir"] = str(Path(args.library).expanduser().resolve())
    if args.collection is not None:
        settings["collection"] = args.collection.strip()
    if args.accept:
        settings["accepted_terms"] = True
    if args.proxy:
        if args.proxy in ("system", "direct"):
            settings["proxy"] = {"mode": args.proxy}
        elif common.normalize_proxy(args.proxy):
            settings["proxy"] = {"mode": "custom", "server": common.normalize_proxy(args.proxy)}
        else:
            print(f"[停止] 代理地址无效：{args.proxy}（应形如 127.0.0.1:7890 或 http://127.0.0.1:7890）")
            return 2
    if args.component_proxy:
        choice = common.parse_data_proxy(args.component_proxy)
        if choice is None:
            print(f"[停止] 联网方式无效：{args.component_proxy}（auto / direct / system，或代理地址如 127.0.0.1:7890）")
            return 2
        settings["component_proxy"] = choice
    if args.skip_after is not None:
        settings["skip_after"] = max(0, int(args.skip_after * 60))
    if getattr(args, "fill_pdf", ""):  # getattr: callers may pass their own Namespace
        settings["zotero_fill_pdf"] = args.fill_pdf == "on"
    if getattr(args, "add_to_collection", ""):
        settings["zotero_add_to_collection"] = args.add_to_collection == "on"
    settings["setup_done"] = bool(settings.get("institution")) and bool(settings.get("accepted_terms"))
    if settings["setup_done"] and not was_done:
        common.apply_new_install_defaults(settings)  # e.g. the browser does not use the system proxy
    common.save_settings(settings)
    if args.browser_dir:
        problem = change_browser_dir(None if args.browser_dir.lower() == "default" else Path(args.browser_dir))
        if problem:
            print(f"[停止] 浏览器组件位置没有更改：{problem}")
            return 2
        settings = common.load_settings()
    if settings.get("institution"):
        common.ensure_instsci_home(print)
        apply_institution(settings["institution"])
    mode = common.store_mode(settings)
    print(f"数据文件夹：{common.BASE}")
    print(f"学校/机构：{settings.get('institution') or '（未设置）'}")
    print(f"保存方式：{STORE_LABELS[mode]}" + (f"，文件夹 {common.library_dir(settings)}" if mode != "zotero" else "")
          + (f"，Zotero 分类 {settings.get('collection') or '（Zotero 里当前选中的位置）'}" if mode != "folder" else ""))
    if mode != "folder":
        print(f"Zotero 里已有的文献：{existing_label(settings)}")
    print(f"网络：下载浏览器 {common.proxy_label(settings)}；下载浏览器组件和查 DOI {common.data_proxy_label(settings)}；"
          f"{skip_after_label(settings)}")
    print(f"浏览器组件：{common.browser_dir(settings)}")
    if settings["setup_done"]:
        print("设置完成，可以开始下载了。第一次下载时会打开浏览器让你登录学校账号。")
        return 0
    if not settings.get("institution"):
        print("还缺：学校/机构名称（--institution \"学校全称\"，与出版社登录页上显示的名称一致）")
    if not settings.get("accepted_terms"):
        print(TERMS)
        print("同意以上须知请加 --accept")
    return 8


def cmd_zotero(_args) -> int:
    """Connection check: what is missing before papers can be saved to Zotero."""
    steps = zot.diagnose(common.target_collection())
    for step in steps:
        print(("[通过] " if step["ok"] else "[未通过] ") + step["name"] + (f"：{step['detail']}" if step["detail"] else ""))
    ok = all(step["ok"] for step in steps)
    print("Zotero 已连接好。" if ok else "按上面“未通过”的说明处理后，再运行一次本命令。")
    if ok:
        print(f"Zotero 里已有的文献：{existing_label()}；修改授权：{zotero_permission()[1]}")
    return 0 if ok else 1


def existing_label(settings: dict | None = None) -> str:
    options = common.zotero_options(settings)
    return (f"缺 PDF 的补上（{'开' if options['fill_pdf'] else '关'}），"
            f"加进所选分类（{'开' if options['add_to_collection'] else '关'}）")


def zotero_permission() -> tuple[str, str]:
    """May we change Zotero? ("ok" | "none" | "old" | "unknown", what to tell the user). Asks Zotero when it runs."""
    current = zot.version()
    if not current:
        return "unknown", "Zotero 没有运行，暂时查不到"
    if current < zot.WRITE_MIN_VERSION:
        return "old", f"Zotero {'.'.join(map(str, current))} 不支持，要 Zotero 10 或更新版本"
    key = common.zotero_write_state().get("key")
    if not key:
        return "none", "未授权"
    try:
        works = zot.Writer(key, zot.server_id()).works()
    except Exception:
        return "unknown", "Zotero 没有回应，暂时查不到"
    if works:
        return "ok", "已授权"
    common.save_zotero_write_state({})
    return "none", "授权已在 Zotero 里被清除，需要重新授权"


def request_zotero_permission(timeout: float = 600) -> tuple[bool, str]:
    """Ask Zotero to let us change the library: Zotero shows its dialog and the user answers there.

    Only 始终允许 gives a key that lasts; it is kept in common.ZOTERO_WRITE. Returns (granted, message).
    """
    try:
        answer = zot.authorize(timeout)
    except zot.ZoteroError as exc:
        return False, str(exc)
    except Exception as exc:  # no answer in time, Zotero closed meanwhile
        return False, f"没有等到 Zotero 的回答（{type(exc).__name__}），可以再试一次。"
    if answer.get("remember"):
        common.save_zotero_write_state({"key": answer["key"], "server_id": answer["server_id"],
                                        "granted_at": common.now_iso()})
        return True, "已授权。Zotero 里已有的文献，现在可以补上缺少的 PDF、加进所选分类。"
    if answer.get("key"):
        return False, "你点的是“允许”，那只能用一次。请再授权一次，在 Zotero 的窗口里点“始终允许”。"
    if answer.get("denied"):
        common.save_zotero_write_state({"declined_at": common.now_iso()})
        return False, "你在 Zotero 里点了“拒绝”，Zotero 里已有的文献不会补 PDF、也不会加进分类。"
    return False, f"Zotero 一分钟内最多弹 5 次授权窗口，请 {answer.get('busy', 60)} 秒后再试。"


def cmd_zotero_auth(_args) -> int:
    if not zot.ping():
        print("[停止] Zotero 没有运行，请先打开 Zotero（要 10 或更新版本）。")
        return 1
    print("Zotero 会弹出“本地 API 授权”窗口（可能在 Zotero 窗口后面），请在那里点“始终允许”。最多等 10 分钟…")
    granted, message = request_zotero_permission()
    print(message)
    return 0 if granted else 1


def main() -> int:
    common.setup_console()
    common.isolate_environment()
    parser = argparse.ArgumentParser(prog=common.COMMAND, description="用机构权限下载文献，存到文件夹和/或 Zotero")
    parser.add_argument("--version", action="version", version=f"{common.APP_NAME} {common.VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("setup", help="首次设置：学校、保存方式")
    p.add_argument("--institution", default="", help="学校/机构全称")
    p.add_argument("--store", choices=common.STORE_MODES, default="", help="folder 只存文件夹 / zotero / both")
    p.add_argument("--library", default="", help="保存 PDF 的文件夹（folder / both 时用）")
    p.add_argument("--collection", default=None, help="Zotero 分类名；留空＝Zotero 里当前选中的位置")
    p.add_argument("--accept", action="store_true", help="同意使用须知")
    p.add_argument("--data-home", default="", help="把所有数据改放到这个文件夹")
    p.add_argument("--proxy", default="", help="下载浏览器的网络：system 跟随系统代理 / direct 不用代理 / 代理地址如 127.0.0.1:7890")
    p.add_argument("--component-proxy", default="",
                   help="下载浏览器组件、查 DOI 时的网络：auto 自动（默认）/ system / direct / 代理地址")
    p.add_argument("--skip-after", type=float, default=None, help="单篇超过这么多分钟未下载成功就先跳过；0＝不限时")
    p.add_argument("--browser-dir", default="", help="浏览器组件（约 540 MB）放在哪个文件夹；default＝数据文件夹里")
    p.add_argument("--fill-pdf", choices=("on", "off"), default="",
                   help="Zotero 里已有但没有 PDF 的文献：下载后补上 PDF（默认 on；要先 zotero-auth 授权）")
    p.add_argument("--add-to-collection", choices=("on", "off"), default="",
                   help="Zotero 里已有的文献也加进所选分类（默认 off；要先 zotero-auth 授权）")
    for name in ("run", "plan"):
        p = sub.add_parser(name)
        p.add_argument("--input", required=True, help="清单文件，或只含一个清单的文件夹")
        p.add_argument("--sheet", default=None, help="Excel 工作表名；默认“待下载”，没有则用第一个")
        p.add_argument("--filter", action="append", default=[], help="列名=包含文字 / 列名!=文字，可重复")
        p.add_argument("--rows", default="", help="只处理 Excel 行号范围，如 2-60")
        p.add_argument("--limit", type=int, default=0, help="最多处理多少条（按 DOI 去重后）")
        if name == "run":
            p.add_argument("--new", action="store_true", help="不续接旧任务，强制新建")
            p.add_argument("--no-window", action="store_true", help="不打开桌面进度窗口")
            p.add_argument("--institution", default="", help="学校/机构全称（更换时用）")
            p.add_argument("--collection", default="", help="Zotero 分类名；默认用设置里的")
            p.add_argument("--store", choices=common.STORE_MODES, default="", help="本次的保存方式；默认用设置里的")
            p.add_argument("--no-pace", action="store_true", help="本次不加下载间隔（不建议）")
    p = sub.add_parser("get", help="直接给 DOI 或题目下载，不需要清单文件")
    p.add_argument("items", nargs="*", help="DOI、DOI 链接、题目或整条参考文献；每条一个参数，题目加引号")
    p.add_argument("--file", default="", help="从文本文件读入（每行一条）；题目里有引号等特殊字符时用它")
    p.add_argument("--no-window", action="store_true", help="不打开桌面进度窗口")
    p.add_argument("--collection", default="", help="Zotero 分类名；默认用设置里的")
    p.add_argument("--store", choices=common.STORE_MODES, default="", help="本次的保存方式；默认用设置里的")
    p.add_argument("--no-pace", action="store_true", help="本次不加下载间隔（不建议）")
    p = sub.add_parser("resolve", help="只查 DOI、列出候选，不下载")
    p.add_argument("items", nargs="+")
    p.add_argument("--json", action="store_true")
    for name in ("status", "stop-browser", "clean", "doctor", "skip", "stop", "show-browser", "zotero"):
        sub.add_parser(name)
    sub.add_parser("zotero-auth", help="请 Zotero 允许本工具修改文库（补 PDF、加分类用）；要在 Zotero 弹出的窗口里点“始终允许”")
    p = sub.add_parser("gui", help="打开图形界面；可同时把 DOI/题目放进它的列表")
    p.add_argument("items", nargs="*")
    p.add_argument("--start", action="store_true", help="放进列表后直接开始下载")
    for name in ("skip-publisher", "unskip-publisher"):
        sub.add_parser(name).add_argument("publisher", help="出版社名或代号，如 wiley / Springer / 10.1002")
    p = sub.add_parser("browser", help="浏览器组件：查看状态 / 现在下载 / 导入 / 停止下载")
    p.add_argument("action", nargs="?", choices=("status", "download", "import", "stop"), default="status")
    p.add_argument("path", nargs="?", default="", help="import 时：压缩包或文件夹")
    p.add_argument("--proxy", default="", help="这一次用的联网方式：auto / system / direct / 代理地址；默认用设置里的")
    p = sub.add_parser("skill", help="显示写给 AI 助手的使用说明（SKILL.md）")
    p.add_argument("--path", action="store_true", help="只显示文件位置")
    p = sub.add_parser("shortcuts", help="创建/更新图形界面的快捷方式（开始菜单和桌面）")
    p.add_argument("--no-desktop", action="store_true")
    p.add_argument("--folder", default="", help="另外在这个文件夹里也放一个快捷方式")
    args = parser.parse_args(common.cli_args())
    handlers = {"run": cmd_run, "plan": cmd_plan, "status": cmd_status, "stop-browser": cmd_stop,
                "clean": cmd_clean, "doctor": cmd_doctor, "skip": cmd_skip,
                "skip-publisher": cmd_skip_publisher, "unskip-publisher": cmd_skip_publisher,
                "get": cmd_get, "resolve": cmd_resolve, "stop": cmd_stop_task, "show-browser": cmd_show_browser,
                "gui": cmd_gui, "shortcuts": cmd_shortcuts, "setup": cmd_setup, "zotero": cmd_zotero,
                "zotero-auth": cmd_zotero_auth,
                "skill": cmd_skill, "browser": cmd_browser}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
