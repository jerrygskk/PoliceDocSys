"""create_shared_shortcuts.bat 啟動模式（捷徑帶 full／entry）：本機副本的比對、
更新、失敗時的退路與啟動參數。

在暫存目錄模擬共用資料夾，子程序的 ProgramData 指到暫存目錄。除了實際啟動
那支以外都設 PSD_LAUNCH_DRYRUN_LOG，只記錄要啟動什麼。路徑刻意含中文與空白。
"""
import ctypes
import filecmp
import os
import shutil
import subprocess
import sys
import time
import uuid
from ctypes import wintypes
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 批次檔")

REPO_BAT = Path(__file__).resolve().parent.parent / "packaging" / "create_shared_shortcuts.bat"
SYSTEM32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
FULL = "Police-Document-Manager.exe"
ENTRY = "Police-Entry-Manager.exe"


# ── 環境 ───────────────────────────────────────────────────────

class Site:
    def __init__(self, root: Path, bat_text: bytes = None, programdata: Path = None):
        self.root = root
        self.share = root / "網路 分享" / "公文 系統（測試）"
        self.programdata = programdata or root / "本機 資料"
        self.share.mkdir(parents=True)
        self.programdata.mkdir()
        self.local = self.programdata / "PoliceDocSys"
        self.bat = self.share / "create_shared_shortcuts.bat"
        self.bat.write_bytes(bat_text if bat_text is not None else REPO_BAT.read_bytes())
        self.log = root / "dryrun.log"
        for name in (FULL, ENTRY):
            shutil.copyfile(SYSTEM32 / "PING.EXE", self.share / name)
        (self.share / "dbfile.db").write_bytes(b"")

    def env(self, dryrun=True, **extra):
        env = {**os.environ, "PROGRAMDATA": str(self.programdata), **extra}
        env.pop("PSD_LAUNCH_DRYRUN_LOG", None)
        if dryrun:
            env["PSD_LAUNCH_DRYRUN_LOG"] = str(self.log)
        return env

    def command(self, arg):
        # /u：echo 寫進檔案時用 UTF-16，中文路徑不受主控台字碼頁影響。
        return f'cmd /d /u /c ""{self.bat}" {arg}"'

    def run(self, arg="entry", dryrun=True, **extra):
        result = subprocess.run(self.command(arg), env=self.env(dryrun, **extra),
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        assert result.returncode == 0, result
        return self.last_started()

    def started(self):
        if not self.log.exists():
            return []
        return self.log.read_bytes().decode("utf-16-le").splitlines()

    def last_started(self):
        lines = self.started()
        return lines[-1] if lines else None

    def expect(self, exe_path):
        return f'"{exe_path}" --db-dir "{self.share}"'

    def leftovers(self):
        return sorted(p.name for p in self.local.iterdir()
                      if p.suffix in (".new", ".old", ".lock"))


@pytest.fixture
def site(tmp_path):
    return Site(tmp_path)


def test_local_copy_found_where_if_exist_misfires(tmp_path):
    # 真的 AppData\Local 底下，if exist "檔案\" 也成立（Windows 11 實測），暫存目錄在 D:
    # 重現不了：本機資料夾放在那裡，確認「本機 exe 存在」的判斷不是靠 if exist。
    real = Path(os.environ["LOCALAPPDATA"]) / f"psd-launch-test-{uuid.uuid4().hex}"
    try:
        site = Site(tmp_path, programdata=real)
        assert site.run("entry") == site.expect(site.local / ENTRY)
        assert site.run("entry") == site.expect(site.local / ENTRY)
    finally:
        shutil.rmtree(real, ignore_errors=True)


def _touch(path: Path, delta_seconds: float):
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + delta_seconds))


def _same(a: Path, b: Path):
    return filecmp.cmp(a, b, shallow=False) and \
        abs(a.stat().st_mtime - b.stat().st_mtime) < 2


# 以「不分享」方式開檔：其他程序讀不到、也改不了名，模擬被別人獨佔。
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_INVALID = wintypes.HANDLE(-1).value


class _Exclusive:
    def __init__(self, path):
        self.path = str(path)

    def __enter__(self):
        self.handle = _k32.CreateFileW(self.path, 0x80000000, 0, None, 3, 0x80, None)
        assert self.handle != _INVALID, ctypes.get_last_error()
        return self

    def __exit__(self, *exc):
        _k32.CloseHandle(self.handle)


# ── 1～3 一般比對與更新 ───────────────────────────────────────

def test_first_click_copies_and_starts_local(site):
    started = site.run("entry")
    assert _same(site.local / ENTRY, site.share / ENTRY)
    assert started == site.expect(site.local / ENTRY)
    assert not started.endswith('\\"')
    assert site.leftovers() == []


def test_new_local_folder_open_to_every_account(site):
    # 其他帳號要能換掉第一個人複製的 exe，資料夾必須開放修改並往下繼承。
    site.run("entry")
    script = (
        f"(Get-Acl -LiteralPath '{site.local}').Access | Where-Object {{ "
        "$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value "
        "-eq 'S-1-5-11' } | ForEach-Object { "
        "[string]$_.FileSystemRights + '|' + [string]$_.InheritanceFlags }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                         capture_output=True, text=True, timeout=60).stdout
    rights, inherit = out.strip().split("|")
    assert "Modify" in rights
    assert "ContainerInherit" in inherit and "ObjectInherit" in inherit


def test_unchanged_does_not_copy_again(site):
    site.run("entry")
    st = (site.local / ENTRY).stat()
    started = site.run("entry")
    after = (site.local / ENTRY).stat()
    # 換檔是改名換上，檔案編號會變；沒複製就維持同一個檔案。
    assert (after.st_ino, after.st_mtime_ns) == (st.st_ino, st.st_mtime_ns)
    assert started == site.expect(site.local / ENTRY)


@pytest.mark.parametrize("change", ["size", "time_newer", "time_older"],
                         ids=["size", "time_newer", "time_older"])
def test_changed_share_copy_replaces_local(site, change):
    site.run("entry")
    if change == "size":
        shutil.copyfile(SYSTEM32 / "where.exe", site.share / ENTRY)
    elif change == "time_newer":
        _touch(site.share / ENTRY, 120)
    else:
        _touch(site.share / ENTRY, -86400)  # 退版：網路上的比本機舊
    started = site.run("entry")
    assert _same(site.local / ENTRY, site.share / ENTRY)
    assert started == site.expect(site.local / ENTRY)
    assert site.leftovers() == []


# ── 4 本機那支執行中 ─────────────────────────────────────────

def test_update_while_local_exe_running(site):
    site.run("entry")
    proc = subprocess.Popen([str(site.local / ENTRY), "-n", "60", "127.0.0.1"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        _touch(site.share / ENTRY, 120)
        started = site.run("entry")
        assert _same(site.local / ENTRY, site.share / ENTRY)
        assert started == site.expect(site.local / ENTRY)
        assert [n for n in site.leftovers() if n.endswith(".old")], site.leftovers()
        assert not [n for n in site.leftovers() if not n.endswith(".old")]
    finally:
        proc.kill()
        proc.wait()
    site.run("entry")
    assert site.leftovers() == []


# ── 5、6 讀不到網路上的 exe／本機資料夾建不起來 ──────────────

def test_share_exe_missing_uses_local_when_present(site):
    site.run("entry")
    (site.share / ENTRY).unlink()
    assert site.run("entry") == site.expect(site.local / ENTRY)


def test_share_exe_missing_and_no_local_runs_share_path(site):
    (site.share / ENTRY).unlink()
    assert site.run("entry") == site.expect(site.share / ENTRY)


def test_local_folder_blocked_runs_share_path(site):
    site.local.parent.mkdir(exist_ok=True)
    site.local.write_bytes(b"")  # 同名檔案佔住 PoliceDocSys
    assert site.run("entry") == site.expect(site.share / ENTRY)
    assert site.local.is_file()


# ── 7 失敗分支與下次恢復 ─────────────────────────────────────────

def test_copy_failure_keeps_local(site):
    site.run("entry")
    _touch(site.share / ENTRY, 120)
    before = (site.local / ENTRY).stat().st_mtime_ns
    with _Exclusive(site.share / ENTRY):
        started = site.run("entry")
    assert (site.local / ENTRY).stat().st_mtime_ns == before
    assert started == site.expect(site.local / ENTRY)
    assert site.leftovers() == []


def test_old_rename_failure_keeps_local(site):
    site.run("entry")
    _touch(site.share / ENTRY, 120)
    before = (site.local / ENTRY).stat().st_mtime_ns
    with _Exclusive(site.local / ENTRY):
        started = site.run("entry")
    assert (site.local / ENTRY).stat().st_mtime_ns == before
    assert started == site.expect(site.local / ENTRY)
    assert site.leftovers() == []


def test_no_local_after_failed_swap_runs_share_then_recovers(site):
    # 換到一半失敗的結果：舊檔已改名、新檔沒換上。
    site.run("entry")
    (site.local / ENTRY).rename(site.local / f"{ENTRY}.4242.old")
    new = site.local / f"{ENTRY}.new"
    shutil.copyfile(site.share / ENTRY, new)
    with _Exclusive(new):
        assert site.run("entry") == site.expect(site.share / ENTRY)
    assert site.run("entry") == site.expect(site.local / ENTRY)
    assert _same(site.local / ENTRY, site.share / ENTRY)
    assert site.leftovers() == []


def test_leftovers_of_killed_launcher_do_not_block_update(site):
    site.run("entry")
    _touch(site.share / ENTRY, 120)
    (site.local / f"{ENTRY}.new").write_bytes(b"partial")
    (site.local / f"{ENTRY}.lock").write_bytes(b"")
    assert site.run("entry") == site.expect(site.local / ENTRY)
    assert _same(site.local / ENTRY, site.share / ENTRY)
    assert site.leftovers() == []


# ── 8 兩個 BAT 同時跑 ────────────────────────────────────────

def test_click_while_copying_ends_without_starting(site):
    site.run("entry")
    _touch(site.share / ENTRY, 120)
    before = (site.local / ENTRY).stat().st_mtime_ns
    lock = site.local / f"{ENTRY}.lock"
    lock.write_bytes(b"")
    count = len(site.started())
    with _Exclusive(lock):
        site.run("entry")
        assert len(site.started()) == count
        assert (site.local / ENTRY).stat().st_mtime_ns == before
        # 另一支程式各有各的鎖，不受影響。
        assert site.run("full") == site.expect(site.local / FULL)
    assert site.run("entry") == site.expect(site.local / ENTRY)
    assert _same(site.local / ENTRY, site.share / ENTRY)


@pytest.mark.parametrize("has_local", [False, True], ids=["first", "update"])
def test_concurrent_launchers(site, has_local):
    if has_local:
        site.run("entry")
    # 較大的檔案拉長複製時間；dry run 不會執行它。
    with open(site.share / ENTRY, "wb") as f:
        f.truncate(120 * 1024 * 1024)
    # 各寫各的紀錄檔：兩個 cmd 同時 >> 同一個檔，搶輸的那行會靜默遺失。
    logs = [site.root / f"dryrun{i}.log" for i in range(2)]
    procs = [subprocess.Popen(site.command("entry"),
                              env={**site.env(), "PSD_LAUNCH_DRYRUN_LOG": str(log)},
                              stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for log in logs]
    for p in procs:
        assert p.wait(timeout=180) == 0
    assert _same(site.local / ENTRY, site.share / ENTRY)
    assert site.leftovers() == []
    # 撞上對方正在複製的那個直接結束、沒有紀錄；至少要有一個開起程式。
    runs = [log.read_bytes().decode("utf-16-le").strip() for log in logs if log.exists()]
    assert runs
    for line in runs:
        exe = line.split('"')[1]
        assert Path(exe).is_file(), line


# ── 9 不開測試開關：start 真的啟動且參數完整 ─────────────────

def _command_lines_under(image_name, root: Path):
    """只回傳執行檔位於 root 底下的程序：使用者可能正開著同名的正式程式，不能波及。"""
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command",
         "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
         f"Get-CimInstance Win32_Process -Filter \"Name='{image_name}'\" | "
         "ForEach-Object { '{0}|{1}|{2}' -f $_.ProcessId, $_.ExecutablePath, $_.CommandLine }"],
        capture_output=True, timeout=60)
    prefix = str(root).lower() + "\\"
    found = []
    for line in out.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3 and parts[1].lower().startswith(prefix):
            found.append([parts[0], parts[2]])
    return found


def _start_and_read_command_line(site, fake_name):
    """假 exe 用 cmd.exe 複本：它不認得 --db-dir，會停在互動模式，可讀到收到的命令列。"""
    shutil.copyfile(SYSTEM32 / "cmd.exe", site.share / ENTRY)
    # 不可攔輸出：被 start 的程式會繼承管線，測試就一直等它關閉。
    result = subprocess.run(site.command("entry"), env=site.env(dryrun=False),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=60)
    assert result.returncode == 0, result
    found = []
    try:
        for _ in range(50):
            found = _command_lines_under(ENTRY, site.root)
            if found:
                break
            time.sleep(0.2)
    finally:
        for pid, _cmd in found:
            subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
    return found


def test_real_start_passes_arguments(site):
    found = _start_and_read_command_line(site, ENTRY)
    assert len(found) == 1, found
    cmdline = found[0][1]
    assert str(site.local / ENTRY) in cmdline
    assert cmdline.endswith(f'--db-dir "{site.share}"'), cmdline


def test_real_start_from_share_when_local_folder_blocked(site):
    site.local.parent.mkdir(exist_ok=True)
    site.local.write_bytes(b"")
    found = _start_and_read_command_line(site, ENTRY)
    assert len(found) == 1, found
    cmdline = found[0][1]
    assert str(site.share / ENTRY) in cmdline
    assert cmdline.endswith(f'--db-dir "{site.share}"'), cmdline


# ── 10、11 參數分流 ──────────────────────────────────────────

def test_no_argument_goes_to_shortcut_mode(site):
    """非網路路徑：進到 PowerShell 段落後報錯，不建任何捷徑、不碰本機副本。"""
    result = subprocess.run(site.command(""), env=site.env(),
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    assert result.returncode == 1, result
    assert result.stderr.strip(), result
    assert not list(site.share.parent.glob("*.lnk"))
    assert not site.local.exists()
    assert site.started() == []


def test_entry_argument_only_touches_entry(site):
    site.run("entry")
    assert (site.local / ENTRY).is_file()
    assert not (site.local / FULL).exists()


def test_full_argument_only_touches_full(site):
    started = site.run("full")
    assert started == site.expect(site.local / FULL)
    assert not (site.local / ENTRY).exists()


# ── 建捷徑模式（不帶參數），從本機管理共用以真的 UNC 路徑執行 ──

FULL_LNK = "公文收發管理系統"
ENTRY_LNK = "公文快速登錄系統"


def _unc(path: Path) -> str:
    drive, rest = os.path.splitdrive(str(path))
    return rf"\\localhost\{drive[0]}${rest}"


def _ps(script: str) -> str:
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script],
        capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr.decode("utf-8", errors="replace")
    return out.stdout.decode("utf-8").strip()


def _make_lnk(lnk: Path, target: str):
    _ps(f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); "
        f"$s.TargetPath = '{target}'; $s.Save()")


def _read_lnk(lnk: Path) -> dict:
    import json
    return json.loads(_ps(
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); "
        "@{TargetPath=$s.TargetPath; Arguments=$s.Arguments; WindowStyle=$s.WindowStyle; "
        "IconLocation=$s.IconLocation; WorkingDirectory=$s.WorkingDirectory} | ConvertTo-Json"))


def _create_shortcuts(site):
    bat = _unc(site.bat)
    result = subprocess.run(f'cmd /d /c ""{bat}""', stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr.decode("cp950", errors="replace")


@pytest.fixture
def unc_site(tmp_path):
    if not os.path.isdir(_unc(tmp_path)):
        pytest.skip("本機管理共用（\\\\localhost\\X$）無法存取")
    return Site(tmp_path)


def test_shortcuts_named_with_folder_and_point_to_bat(unc_site):
    site = unc_site
    folder = site.share.name
    _create_shortcuts(site)
    parent = site.share.parent
    assert sorted(p.name for p in parent.glob("*.lnk")) == sorted(
        [f"{FULL_LNK}（{folder}）.lnk", f"{ENTRY_LNK}（{folder}）.lnk"])
    for lnk_name, arg, exe in ((FULL_LNK, "full", FULL), (ENTRY_LNK, "entry", ENTRY)):
        lnk = _read_lnk(parent / f"{lnk_name}（{folder}）.lnk")
        assert lnk["TargetPath"].lower() == _unc(site.bat).lower()
        assert lnk["Arguments"] == arg
        assert lnk["WindowStyle"] == 7
        local_exe = Path(os.environ["ProgramData"]) / "PoliceDocSys" / exe
        assert lnk["IconLocation"].lower() == (str(local_exe) + ",0").lower()
        assert lnk["WorkingDirectory"] == ""


def test_old_fixed_name_shortcut_removed_only_when_pointing_here(unc_site, tmp_path):
    site = unc_site
    parent = site.share.parent
    _make_lnk(parent / f"{FULL_LNK}.lnk", _unc(site.share / FULL).upper())
    elsewhere = tmp_path / "別處" / ENTRY
    elsewhere.parent.mkdir()
    shutil.copyfile(SYSTEM32 / "PING.EXE", elsewhere)
    _make_lnk(parent / f"{ENTRY_LNK}.lnk", _unc(elsewhere))
    _create_shortcuts(site)
    assert not (parent / f"{FULL_LNK}.lnk").exists()
    assert (parent / f"{ENTRY_LNK}.lnk").exists()


def test_old_year_folder_gets_its_own_shortcuts(unc_site):
    site = unc_site
    _create_shortcuts(site)
    old_year = site.share.parent / "公文 系統（舊年度）"
    shutil.copytree(site.share, old_year)
    old_site = SimpleSite(old_year)
    _create_shortcuts(old_site)
    parent = site.share.parent
    names = sorted(p.name for p in parent.glob("*.lnk"))
    assert len(names) == 4, names
    lnk = _read_lnk(parent / f"{FULL_LNK}（{site.share.name}）.lnk")
    assert lnk["TargetPath"].lower() == _unc(site.bat).lower()


class SimpleSite:
    def __init__(self, share: Path):
        self.share = share
        self.bat = share / "create_shared_shortcuts.bat"


def test_shortcut_click_runs_launcher(unc_site):
    """經由捷徑本身啟動：捷徑 → BAT（full）→ 記錄要開本機的完整版並帶網路上的資料夾。"""
    site = unc_site
    _create_shortcuts(site)
    lnk = site.share.parent / f"{FULL_LNK}（{site.share.name}）.lnk"
    subprocess.run(f'cmd /d /c start "" "{lnk}"', env=site.env(), timeout=60)
    # 捷徑開的 cmd 沒有 /u：記錄是主控台字碼頁（OEM）編碼。
    for _ in range(100):
        if site.log.exists() and site.log.read_bytes().endswith(b"\n"):
            break
        time.sleep(0.2)
    lines = site.log.read_bytes().decode("oem").splitlines()
    assert lines == [f'"{site.local / FULL}" --db-dir "{_unc(site.share)}"']
