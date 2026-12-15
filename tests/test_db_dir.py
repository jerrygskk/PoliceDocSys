"""資料庫位置規則（resolveDbDir）：--db-dir → 打包版 exe 旁 → 目前工作目錄。純 stdlib。"""
import os
import sys

import pytest

from lib import db_utils


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    # resolveDbDir 第一次算出就固定；每支測試從未計算的狀態開始，結束後還原原值。
    monkeypatch.setattr(db_utils, "_db_dir", None)


def test_db_dir_argument(tmp_path):
    target = tmp_path / "公文 系統"
    assert db_utils.resolveDbDir(["app.exe", "--db-dir", str(target)]) == str(target)


def test_db_dir_argument_among_other_arguments(tmp_path):
    target = tmp_path / "公文 系統"
    argv = ["app.exe", "-style", "fusion", "--db-dir", str(target), "--other"]
    assert db_utils.resolveDbDir(argv) == str(target)


def test_frozen_without_argument_uses_exe_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "共用" / "app.exe"))
    assert db_utils.resolveDbDir(["app.exe"]) == str(tmp_path / "共用")


def test_db_dir_argument_without_value_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "app.exe"))
    assert db_utils.resolveDbDir(["app.exe", "--db-dir"]) == str(tmp_path)


def test_source_run_uses_working_directory(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.chdir(tmp_path)
    assert db_utils.resolveDbDir(["main.py"]) == str(tmp_path)


def test_relative_argument_is_fixed_on_first_call(tmp_path, monkeypatch):
    """打包版啟動後會切換工作目錄；之後再問仍是第一次算出的絕對路徑。"""
    monkeypatch.chdir(tmp_path)
    first = db_utils.resolveDbDir(["app.exe", "--db-dir", "年度"])
    assert first == str(tmp_path / "年度")
    (tmp_path / "年度").mkdir()
    monkeypatch.chdir(tmp_path / "年度")
    assert db_utils.resolveDbDir(["app.exe", "--db-dir", "年度"]) == first
    assert db_utils.getResourcePath("dbfile.db") == os.path.join(first, "dbfile.db")


def test_get_resource_path_db_uses_resolved_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["app.exe", "--db-dir", str(tmp_path)])
    assert db_utils.getResourcePath("dbfile.db") == str(tmp_path / "dbfile.db")
