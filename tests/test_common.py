import os
import sys
from pathlib import Path

from litdownloader import common


def test_data_home_is_the_test_home(tmp_path):
    assert common.BASE.name.startswith("litdl-test-")
    assert common.SETTINGS.parent == common.BASE and common.RUNS_DIR == common.BASE / "runs"


def test_home_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    monkeypatch.delenv(common.HOME_ENV, raising=False)
    monkeypatch.setattr(sys, "argv", ["litdl", "status"])
    assert common.data_home() == (tmp_path / "profile" / common.APP_NAME).resolve()
    common.remember_home(tmp_path / "chosen")
    assert common.data_home() == (tmp_path / "chosen").resolve()
    monkeypatch.setenv(common.HOME_ENV, str(tmp_path / "env"))
    assert common.data_home() == (tmp_path / "env").resolve()
    monkeypatch.setattr(sys, "argv", ["litdl", "status", "--home", str(tmp_path / "argv")])
    assert common.data_home() == (tmp_path / "argv").resolve()
    assert common.cli_args() == ["status"]
    common.remember_home(None)
    assert not common.home_pointer().exists()


def test_redirected_home_detects_msix_private_storage():
    assert common.redirected_home(Path(r"C:\Users\u\AppData\Local\Packages\Claude_x\LocalCache\Local\LitDownloader"))
    assert not common.redirected_home(Path(r"C:\Users\u\LitDownloader"))
    assert not common.redirected_home(Path(r"D:\Packages\LitDownloader"))


def test_settings_defaults_and_setup_flag():
    common.save_settings({})
    assert common.store_mode() == "folder" and common.target_collection() == ""
    assert common.library_dir() == common.DEFAULT_LIBRARY and common.pace() == common.DEFAULT_PACE
    assert not common.setup_done()
    common.save_settings({"setup_done": True, "institution": "某大学", "store": "BOTH", "pace": {"gap": [1, 2], "x": 9}})
    assert common.setup_done() and common.store_mode() == "both"
    assert common.pace() == {"gap": [1, 2], "batch": 30, "rest": [180, 300]}
    common.save_settings({})


def test_module_command_carries_the_home():
    command = common.module_command("broker", "--token", "t")
    assert command[1:6] == ["-X", "utf8", "-m", "litdownloader.broker", "--token"] and command[-2:] == ["--home", str(common.BASE)]


def test_file_lock_excludes_second_holder(tmp_path):
    first, second = common.FileLock(tmp_path / "x.lock"), common.FileLock(tmp_path / "x.lock")
    assert first.acquire() and not second.acquire() and second.held_by_other()
    first.release()
    assert not second.held_by_other()


def test_followed_run_ignores_the_previous_runs_pointer():
    # a new run holds the driver lock but the pointer still names the previous run (another process)
    old = {"token": "old", "pid": 999999, "run_dir": "run-old"}
    common.write_json(common.CURRENT_RUN, old)
    lock = common.FileLock(common.DRIVER_LOCK)
    assert lock.acquire()
    try:
        assert common.followed_run(True) == {}
        new = {"token": "new", "pid": os.getpid(), "run_dir": "run-new"}
        common.write_json(common.CURRENT_RUN, new)
        assert common.followed_run(True) == new
        common.write_json(common.CURRENT_RUN, {k: v for k, v in old.items() if k != "pid"})  # written by 0.10.4
        assert common.followed_run(True) == {}
    finally:
        lock.release()
    common.write_json(common.CURRENT_RUN, old)
    assert common.followed_run(False) == old  # no run going: the last run stays readable
    common.CURRENT_RUN.unlink()
