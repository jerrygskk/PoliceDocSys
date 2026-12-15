"""本機啟動的開機防護：error.log 位置與開檔防護、打包版切換工作目錄、
找不到資料庫就擋下、重啟帶已固定的資料庫資料夾。"""
import logging
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import main
from lib import db_utils
from lib.app_profile import FULL_PROFILE


@pytest.fixture(autouse=True)
def _restore_hook_and_cache(monkeypatch):
    monkeypatch.setattr(db_utils, "_db_dir", None)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)


@pytest.fixture
def opened_logs(monkeypatch):
    """basicConfig 換成「真的開檔」的替身：pytest 已在 root 掛 handler，真的
    basicConfig 會直接略過；這裡保留開檔失敗會拋 OSError 的行為。"""
    handlers = []

    def _basic_config(**kw):
        handlers.append(logging.FileHandler(kw["filename"], encoding=kw.get("encoding")))

    monkeypatch.setattr(main.logging, "basicConfig", _basic_config)
    yield handlers
    for handler in handlers:
        handler.close()


# ── error.log ──────────────────────────────────────────────────

def test_error_log_goes_next_to_database(tmp_path, monkeypatch, opened_logs):
    monkeypatch.setattr(db_utils, "_db_dir", str(tmp_path))
    main._setup_error_handler("測試")
    assert [h.baseFilename for h in opened_logs] == [str(tmp_path / "error.log")]


def test_error_log_unreachable_folder_does_not_raise(tmp_path, monkeypatch, opened_logs):
    """網路斷線時 import 期間就會走到這裡；拋錯程式就無聲消失。"""
    monkeypatch.setattr(db_utils, "_db_dir", str(tmp_path / "不存在"))
    main._setup_error_handler("測試")
    assert opened_logs == []
    assert not (tmp_path / "不存在").exists()


# ── 打包版切換工作目錄 ─────────────────────────────────────────

def test_frozen_start_changes_to_db_folder(tmp_path, monkeypatch):
    db_dir = tmp_path / "共用 資料夾"
    db_dir.mkdir()
    monkeypatch.setattr(db_utils, "_db_dir", str(db_dir))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.chdir(tmp_path)
    main._chdirToDbDir()
    assert os.getcwd() == str(db_dir)


def test_frozen_start_missing_folder_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(db_utils, "_db_dir", str(tmp_path / "不存在"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.chdir(tmp_path)
    main._chdirToDbDir()
    assert os.getcwd() == str(tmp_path)


def test_source_run_does_not_change_directory(tmp_path, monkeypatch):
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    monkeypatch.setattr(db_utils, "_db_dir", str(db_dir))
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.chdir(tmp_path)
    main._chdirToDbDir()
    assert os.getcwd() == str(tmp_path)


# ── 找不到資料庫就擋下 ─────────────────────────────────────────

class _Stop(Exception):
    """資料庫存在時，用來在第一個後續步驟停下的記號。"""


def _run_with_spies(monkeypatch, db_dir):
    """跑 runApplication，回傳 (結束碼, 呼叫紀錄)；QApplication 與後續各步驟皆換成記錄器。"""
    calls = []

    class _App:
        aboutToQuit = SimpleNamespace(connect=lambda cb: None)

        def __init__(self, args):
            pass

        def setFont(self, font):
            pass

        def setStyleSheet(self, style):
            pass

        def setWindowIcon(self, icon):
            pass

    import ui_utils
    from lib import app_lock, db_backup, db_schema

    def spy(name, result=None):
        def _f(*_a, **_k):
            calls.append(name)
            if name == "diskSpaceChecks":
                raise _Stop()
            return result
        return _f

    monkeypatch.setattr(db_utils, "_db_dir", str(db_dir))
    monkeypatch.setattr(main, "QApplication", _App)
    monkeypatch.setattr(main, "_setup_error_handler", lambda *_a: None)
    monkeypatch.setattr(main, "installDateEditInputGuard", lambda app: None)
    monkeypatch.setattr(main, "_installChineseTranslator", lambda app: None)
    monkeypatch.setattr(main, "apply_light_palette", lambda app: None)
    monkeypatch.setattr(ui_utils, "msgCritical", spy("msgCritical"))
    monkeypatch.setattr(db_utils, "diskSpaceChecks", spy("diskSpaceChecks"))
    monkeypatch.setattr(app_lock, "lock_file_path", spy("lock_file_path"))
    monkeypatch.setattr(db_backup, "quick_check", spy("quick_check", True))
    monkeypatch.setattr(db_backup, "run_auto_backup", spy("run_auto_backup"))
    monkeypatch.setattr(db_schema, "ensureSchema", spy("ensureSchema"))
    try:
        code = main.runApplication(FULL_PROFILE)
    except _Stop:
        code = "continued"
    return code, calls


def test_missing_db_blocks_before_any_later_step(tmp_path, monkeypatch, qapp):
    db_dir = tmp_path / "本機 資料夾"
    db_dir.mkdir()
    code, calls = _run_with_spies(monkeypatch, db_dir)
    assert code == 1
    assert calls == ["msgCritical"]
    assert not (db_dir / "dbfile.db").exists()
    assert os.listdir(db_dir) == []


def test_existing_db_continues_to_disk_check(tmp_path, monkeypatch, qapp):
    """反證：資料庫存在時確實會走到後續步驟，上一支的「沒呼叫」才有意義。"""
    (tmp_path / "dbfile.db").write_bytes(b"")
    code, calls = _run_with_spies(monkeypatch, tmp_path)
    assert code == "continued"
    assert calls == ["diskSpaceChecks"]


# ── 重啟 ───────────────────────────────────────────────────────

def _restart_args(monkeypatch):
    from tabs import tab_settings
    popen = []
    monkeypatch.setattr(tab_settings.subprocess, "Popen",
                        lambda args, env: popen.append((args, env)))
    monkeypatch.setattr(tab_settings.QApplication, "quit", staticmethod(lambda: None))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Users\u\AppData\Local\Programs\PoliceDocSys\app.exe")
    tab_settings.TabSettings._restartApp(SimpleNamespace(tab_widget=None))
    assert len(popen) == 1
    return popen[0]


def test_frozen_restart_passes_fixed_db_dir(tmp_path, monkeypatch):
    unc_like = str(tmp_path / "公文 系統")
    monkeypatch.setattr(sys, "argv", ["app.exe", "--db-dir", unc_like])
    db_utils.resolveDbDir()
    args, env = _restart_args(monkeypatch)
    assert args == [sys.executable, "--db-dir", unc_like]
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_frozen_restart_after_relative_db_dir_and_chdir(tmp_path, monkeypatch):
    """相對 --db-dir 啟動後切到資料庫資料夾，重啟仍傳原本那個絕對路徑（不是 年度\\年度）。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["app.exe", "--db-dir", "年度"])
    (tmp_path / "年度").mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    main._chdirToDbDir()
    assert os.getcwd() == str(tmp_path / "年度")
    args, _env = _restart_args(monkeypatch)
    assert args[1:] == ["--db-dir", str(tmp_path / "年度")]
