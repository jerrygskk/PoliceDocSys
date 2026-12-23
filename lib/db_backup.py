"""平時自動備份：常規祖孫式（GFS）輪替（本機）。

單機程式平時零備份，硬碟外的損毀（檔案毀損、誤刪、DB malformed）一旦發生即無救。
本模組在 `dbfile.db` 旁維護 `backups/` 子夾，於程式啟動時做三層帶日期的備份，
各自輪替修剪：

- 每日：`dbfile_backup_day_YYYYMMDD.db`，每天第一次開啟時建一份（當天再開不重做），
        保留最近 `DAILY_KEEP` 份、較舊的刪除。最近一週有逐日粒度。
- 每週：`dbfile_backup_week_YYYYMMDD.db`，每週（ISO 週）第一次開啟時建一份，
        保留最近 `WEEKLY_KEEP` 份。誤刪當天靠每日救、過幾天才發現靠每週救。
- 每月：`dbfile_backup_month_YYYYMMDD.db`，每月第一次開啟時建一份，
        保留最近 `MONTHLY_KEEP` 份。毀損拖超過一個月才發現時的最後退路，
        回溯窗拉到約一年。

備份用 sqlite3 backup API（一致性快照，即使有並發寫入也安全），先寫 `.tmp`
再 `os.replace` 原子換上（中途失敗不會毀掉既有好檔）。**全程失敗一律靜默退讓、
寫 error.log，絕不阻擋程式開啟**（同 app_lock 哲學）。

純邏輯（filename/parse/is_*_due/prune_targets）可單測。
本層只做本機備份，**救不了硬碟整顆故障**；異地備份為後續另一層。
"""
import logging
import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime

from lib.db_utils import REWARD_ACTIVE_SQL, isDiskFullError
from lib.ticket_utils import TICKET_ACTIVE_SQL

BACKUP_DIR_NAME = "backups"
DAILY_PREFIX    = "dbfile_backup_day_"
WEEKLY_PREFIX   = "dbfile_backup_week_"
MONTHLY_PREFIX  = "dbfile_backup_month_"
DAILY_KEEP      = 7    # 每日備份保留份數（最近一週逐日）
WEEKLY_KEEP     = 4    # 每週備份保留份數（約一個月）
MONTHLY_KEEP    = 12   # 每月備份保留份數（約一年）

_DAILY_RE   = re.compile(r"^dbfile_backup_day_(\d{8})\.db$")
_WEEKLY_RE  = re.compile(r"^dbfile_backup_week_(\d{8})\.db$")
_MONTHLY_RE = re.compile(r"^dbfile_backup_month_(\d{8})\.db$")


# ── 路徑 / 檔名 ─────────────────────────────────────────────────
def backup_dir(db_path):
    """備份子夾：與 dbfile.db 同資料夾下的 backups/。"""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), BACKUP_DIR_NAME)


def daily_filename(d):
    return f"{DAILY_PREFIX}{d.strftime('%Y%m%d')}.db"


def weekly_filename(d):
    return f"{WEEKLY_PREFIX}{d.strftime('%Y%m%d')}.db"


def monthly_filename(d):
    return f"{MONTHLY_PREFIX}{d.strftime('%Y%m%d')}.db"


# ── 純邏輯（可單測）────────────────────────────────────────────
def _parse_dates(regex, filenames):
    out = []
    for name in filenames:
        m = regex.match(name)
        if not m:
            continue
        try:
            out.append(datetime.strptime(m.group(1), "%Y%m%d").date())
        except ValueError:
            pass
    return out


def parse_daily_dates(filenames):
    """從檔名清單解析出所有每日備份的日期。"""
    return _parse_dates(_DAILY_RE, filenames)


def parse_weekly_dates(filenames):
    """從檔名清單解析出所有每週備份的日期。"""
    return _parse_dates(_WEEKLY_RE, filenames)


def parse_monthly_dates(filenames):
    """從檔名清單解析出所有每月備份的日期。"""
    return _parse_dates(_MONTHLY_RE, filenames)


def is_daily_due(existing_dates, today):
    """每日備份是否到期：今天尚未備份過。"""
    return today not in existing_dates


def is_weekly_due(existing_dates, today):
    """每週備份是否到期：既有週檔中無任一落在 today 的同一 ISO 週。"""
    wk = today.isocalendar()[:2]   # (ISO 年, ISO 週)
    return not any(d.isocalendar()[:2] == wk for d in existing_dates)


def is_monthly_due(existing_dates, today):
    """每月備份是否到期：既有月檔中無任一落在 today 的同一（年, 月）。"""
    ym = (today.year, today.month)
    return not any((d.year, d.month) == ym for d in existing_dates)


def prune_targets(dates, keep):
    """回傳該刪除的日期（保留最近 keep 份，其餘較舊者刪）。"""
    if keep is None or len(dates) <= keep:
        return []
    return sorted(dates)[:-keep]


# ── I/O（失敗靜默）─────────────────────────────────────────────
def do_backup(db_path, dest):
    """以 sqlite3 backup API 做一致性快照；先寫 .tmp 再原子 replace。

    成功回 True、失敗回 False（並記 error.log）；不拋例外。
    """
    tmp = dest + ".tmp"
    try:
        src = sqlite3.connect(db_path)
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.replace(tmp, dest)
        return True
    except Exception as e:
        logging.error("%s", describeBackupWriteError(e, dest), exc_info=True)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def _prune(bdir, prefix, dates, keep):
    """刪除超出保留份數的舊備份；失敗靜默。"""
    for d in prune_targets(dates, keep):
        try:
            os.remove(os.path.join(bdir, f"{prefix}{d.strftime('%Y%m%d')}.db"))
        except OSError:
            pass


def _ensure_dir(bdir):
    """確保備份資料夾存在。

    ⚠️ **不可只寫 `os.makedirs(bdir, exist_ok=True)`**：`exist_ok` 只吞
    `FileExistsError`，而 Windows 對「UNC 分享根目錄」（如 `\\\\10.107.43.104\\long`，
    後面沒有再帶子資料夾）回的是 `OSError [WinError 50] 不支援這個要求`——
    **即使該資料夾明明存在也照樣拋**，於是異地備份每次開機都靜默失敗。
    故先判斷已存在就直接放行。
    """
    if os.path.isdir(bdir):
        return
    os.makedirs(bdir, exist_ok=True)


class BackupHostUnreachable(OSError):
    """網路備份位置在設定秒數內連不上（由 check_reachable 拋出）。"""


def _unc_host(path):
    """`\\\\主機\\分享\\...` → 主機；非網路路徑回 None（純邏輯，可單測）。"""
    p = (path or "").strip().replace("/", "\\")
    if not p.startswith("\\\\"):
        return None
    host = p[2:].split("\\", 1)[0]
    return host or None


def is_reachable(path, timeout):
    """網路路徑先試連該主機的檔案分享服務（SMB，445 埠），最多等 timeout 秒；
    本機碟／外接碟直接回 True。

    ⚠️ 不能只靠 os.path.isdir 之類去碰：主機不在線時 Windows 要等 20～40 秒才放棄，
    而一輪備份會碰同一位置好幾次，每次都重等。故先敲門，連不上整處略過。
    """
    import socket
    host = _unc_host(path)
    if host is None:
        return True
    try:
        socket.create_connection((host, 445), timeout=timeout).close()
        return True
    except OSError:
        return False


def check_reachable(path, timeout):
    """同 is_reachable，但連不上時拋 BackupHostUnreachable（給備份流程走既有錯誤記錄）。"""
    if not is_reachable(path, timeout):
        raise BackupHostUnreachable(f"{timeout} 秒內連不上 {_unc_host(path)}")


def _run_gfs(db_path, bdir, today):
    """對單一備份資料夾跑一輪每日＋每週＋每月 GFS 輪替修剪。"""
    _ensure_dir(bdir)

    failures = 0
    # 每日
    daily = parse_daily_dates(os.listdir(bdir))
    if is_daily_due(daily, today):
        if do_backup(db_path, os.path.join(bdir, daily_filename(today))):
            daily.append(today)
        else:
            failures += 1
    _prune(bdir, DAILY_PREFIX, daily, DAILY_KEEP)

    # 每週
    weekly = parse_weekly_dates(os.listdir(bdir))
    if is_weekly_due(weekly, today):
        if do_backup(db_path, os.path.join(bdir, weekly_filename(today))):
            weekly.append(today)
        else:
            failures += 1
    _prune(bdir, WEEKLY_PREFIX, weekly, WEEKLY_KEEP)

    # 每月
    monthly = parse_monthly_dates(os.listdir(bdir))
    if is_monthly_due(monthly, today):
        if do_backup(db_path, os.path.join(bdir, monthly_filename(today))):
            monthly.append(today)
        else:
            failures += 1
    _prune(bdir, MONTHLY_PREFIX, monthly, MONTHLY_KEEP)
    return failures


# 備份資料夾存取失敗的白話分類（純邏輯，可單測）
# key＝Windows 錯誤碼（OSError.winerror），value＝原因短句。
# ⚠️ 一律以 winerror／errno 判斷，**不要比對錯誤訊息字串**——同一個錯誤碼在不同
# 語系 Windows 上的文字不同（本案現場是「不支援這個要求」，英文版是
# "The request is not supported"），比字串換台機器就失效。
_WINERR_REASONS = {
    50:   "網路位置不接受這項操作（常見於備份路徑只填到分享名稱、後面沒有再帶子資料夾）",
    51:   "無法連線到網路上的這台電腦",
    53:   "找不到這個網路路徑",
    55:   "網路資料夾已不存在或未分享",
    64:   "與這台電腦的連線已中斷",
    67:   "網路名稱不正確或該分享已移除",
    1231: "無法連上網路，可能網路線鬆脫或電腦不在單位網路內",
}


def describeBackupDirError(exc, path, is_extra=False):
    """把備份資料夾的存取例外轉成承辦看得懂的一句話（純邏輯，可單測）。

    `is_extra`＝True 表示這是「異地副本」位置，失敗只是略過、主備份不受影響；
    False 表示主備份（db 旁 backups/）失敗，較嚴重，要提示聯繫維護人員。
    技術細節（traceback、錯誤碼）不進這句話，仍另行寫進 error.log。
    """
    where = "異地備份位置" if is_extra else "備份資料夾"
    tail = ("本次已略過異地備份，主備份不受影響。" if is_extra
            else "本次未能建立備份，請聯繫維護人員並提供 error.log。")
    return f"{where}無法使用：{path}（{_reason_for(exc)}）。{tail}"


def briefBackupDirError(path, is_extra=False):
    """給畫面顯示的短句（不含原因括號，原因留在 error.log）。

    面板空間有限，巢狀括號的說明在畫面上讀不動；使用者要知道的只有
    「哪個位置沒備到」。純顯示，不觸發任何動作。
    """
    if is_extra:
        return f"異地備份位置無法使用：{path}。本次已略過異地備份。"
    return f"備份資料夾無法使用：{path}。本次未能建立備份。"


# 本次啟動的備份失敗紀錄：{備份資料夾路徑: 短句}。
# 由 run_auto_backup 於失敗時寫入、成功時清掉；供系統設定面板顯示。
# ⚠️ 只是顯示用的一份記錄，不重試、不影響備份流程本身。
_LAST_ERRORS = {}


def last_backup_error(bdir):
    """回本次啟動時該備份位置的失敗短句；本次成功或未跑過回 None。"""
    return _LAST_ERRORS.get((bdir or "").strip())


def describeBackupWriteError(exc, dest):
    """備份「寫入單一檔案」失敗的白話說明（純邏輯，可單測）。"""
    return (f"備份檔寫入失敗：{dest}（{_reason_for(exc)}）。"
            "本次未能建立這份備份，其餘備份不受影響。")


def _reason_for(exc):
    """把例外對應成一句原因短語；對照不到回「無法存取」。"""
    winerr = getattr(exc, "winerror", None)
    errno_ = getattr(exc, "errno", None)
    if isinstance(exc, BackupHostUnreachable):
        return "網路電腦在設定的秒數內沒有回應，可能未開機或網路不通"
    if winerr in _WINERR_REASONS:
        return _WINERR_REASONS[winerr]
    if isDiskFullError(exc):
        return "磁碟空間不足"
    if isinstance(exc, PermissionError) or errno_ == 13 or winerr == 5:
        return "沒有寫入權限，或檔案正被其他程式開啟"
    if isinstance(exc, NotADirectoryError):
        return "這個路徑是檔案、不是資料夾"
    if isinstance(exc, FileNotFoundError) or errno_ == 2 or winerr == 3:
        return "找不到這個資料夾"
    if isinstance(exc, sqlite3.DatabaseError):
        return "資料庫檔案讀取失敗，可能損毀或正被鎖定"
    return "無法存取"


def run_auto_backup(db_path, now=None, extra_dirs=None, connect_timeout=3):
    """啟動時呼叫：主備份（db 旁 backups/）＋可選異地副本（extra_dirs 各一份），
    每處各自跑每日／每週輪替修剪。全程靜默，絕不阻擋開程式。

    extra_dirs：絕對路徑清單（第二備份位置），由呼叫端讀設定後傳入。每處各自
    獨立 try——某處失敗（如網路碟斷線、權限不足）不影響其他處，也不擋開程式。
    connect_timeout：異地位置為網路路徑時，先試連最多等幾秒，連不上即略過。
    """
    today = (now or datetime.now()).date()
    dirs = [(backup_dir(db_path), False)]
    for d in (extra_dirs or []):
        if d and d.strip():
            dirs.append((d.strip(), True))
    for bdir, is_extra in dirs:
        try:
            if is_extra:
                check_reachable(bdir, connect_timeout)
            failures = _run_gfs(db_path, bdir, today)
            if failures:
                _LAST_ERRORS[bdir] = f"有 {failures} 份到期備份檔寫入失敗，請查看 error.log。"
            else:
                _LAST_ERRORS.pop(bdir, None)
        except Exception as e:
            # 白話結論寫在訊息第一行（承辦看 error.log 時看得懂），
            # 技術細節仍由 exc_info 附完整 traceback 於其後。
            logging.error("%s", describeBackupDirError(e, bdir, is_extra),
                          exc_info=True)
            _LAST_ERRORS[bdir] = briefBackupDirError(bdir, is_extra)


def latest_backup_date(bdir):
    """該資料夾中最新一份備份（每日或每週）的日期；讀不到／無備份回 None。
    供系統設定「自動備份」面板顯示異地副本最近時間、判斷是否過舊。"""
    try:
        names = os.listdir(bdir)
    except OSError:
        return None
    dates = (parse_daily_dates(names) + parse_weekly_dates(names)
             + parse_monthly_dates(names))
    return max(dates) if dates else None


def quick_check(db_path):
    """對 DB 跑 PRAGMA quick_check 偵測「檔案層級損毀」（頁面毀損／malformed）。

    回 True＝完好、或無法判定（檔案不存在、鎖定、權限不足）——一律不擋開程式；
    回 False＝明確偵測到損毀（須警示並跳過當日備份，避免壞檔擠掉好備份）。

    ⚠️ 判定順序：OperationalError（鎖定／忙線）是 DatabaseError 的子類，須先攔並
    當「無法判定」放行，否則會把「資料庫忙線中」誤判成損毀。
    """
    if not os.path.exists(db_path):
        return True   # 新裝／空殼由建表流程處理，非損毀
    try:
        conn = sqlite3.connect(db_path, timeout=2)
        try:
            rows = conn.execute("PRAGMA quick_check").fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        logging.error("quick_check 無法執行（鎖定／忙線，非損毀判定）：%s",
                      db_path, exc_info=True)
        return True
    except sqlite3.DatabaseError:
        logging.error("quick_check 開啟／執行失敗（疑似損毀）：%s",
                      db_path, exc_info=True)
        return False
    except Exception:
        logging.error("quick_check 未預期例外（非損毀判定）：%s",
                      db_path, exc_info=True)
        return True
    ok = (len(rows) == 1 and rows[0][0] == "ok")
    if not ok:
        logging.error("quick_check 偵測到資料庫異常：%s / %s", db_path, rows)
    return ok


def deep_check_if_due(db_path, now=None):
    """每 ISO 週第一次開啟時多跑一次深層 PRAGMA integrity_check（比 quick_check 徹底）。

    搭每週備份的到期訊號決定要不要跑：主備份資料夾（db 旁 backups/）的每週備份檔
    （parse_weekly_dates＋is_weekly_due）若本週已存在＝未到期→放行不檢查；本週尚無週檔
    ＝到期→跑深層檢查。**每週最多跑一次、不需另存狀態**——到期狀態的推進由同次啟動稍後
    的 run_auto_backup 建出本週週檔自然完成（本函式只檢查、不建備份）。備份資料夾不存在／
    listdir 失敗一律視為到期（保守跑檢查）。

    回 True＝完好、或無法判定（未到期、鎖定／忙線、檔案不存在、其他例外）——不擋開程式；
    回 False＝明確偵測到損毀（結果非單列 "ok"，或開啟／執行時 DatabaseError）。
    錯誤分類完全比照 quick_check：OperationalError（鎖定／忙線）是 DatabaseError 子類，
    須先攔並當「無法判定」放行，否則把「忙線中」誤判成損毀。
    """
    if not os.path.exists(db_path):
        return True   # 新裝／空殼由建表流程處理，非損毀
    today = (now or datetime.now()).date()
    bdir = backup_dir(db_path)
    try:
        weekly = parse_weekly_dates(os.listdir(bdir))
        due = is_weekly_due(weekly, today)
    except OSError:
        due = True    # 資料夾不存在／listdir 失敗＝保守視為到期
    if not due:
        return True   # 本週已檢查過（週檔已在），放行不重跑
    try:
        conn = sqlite3.connect(db_path, timeout=2)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        logging.error("deep_check 無法執行（鎖定／忙線，非損毀判定）：%s",
                      db_path, exc_info=True)
        return True
    except sqlite3.DatabaseError:
        logging.error("deep_check 開啟／執行失敗（疑似損毀）：%s",
                      db_path, exc_info=True)
        return False
    except Exception:
        logging.error("deep_check 未預期例外（非損毀判定）：%s",
                      db_path, exc_info=True)
        return True
    ok = (len(rows) == 1 and rows[0][0] == "ok")
    if not ok:
        logging.error("deep_check 偵測到資料庫異常：%s / %s", db_path, rows)
    return ok


# ── 備份還原（列舉候選／驗檔／筆數預覽／覆蓋還原）────────────────────
# 重置留底：tab_settings._doReset 產於 db 同目錄 dbfile_backup_YYYYMMDD_HHMMSS.db
# 還原前留底：restore_backup 覆蓋前另存 dbfile_prerestore_YYYYMMDD_HHMMSS.db
_RESET_RE      = re.compile(r"^dbfile_backup_(\d{8})_(\d{6})\.db$")
_PRERESTORE_RE = re.compile(r"^dbfile_prerestore_(\d{8})_(\d{6})\.db$")
PRERESTORE_PREFIX = "dbfile_prerestore_"
RESET_PREFIX      = "dbfile_backup_"          # 重置留底（帶時間戳，與 GFS 每日/每週不同）

PRERESTORE_KEEP = 3   # 還原前留底保留份數（只為選錯份備退路，不需多）
RESET_KEEP      = 3   # 跨年度重置留底保留份數（約 3 季；每年一次，3 份涵蓋近 3 年）


def _prune_timestamped(db_dir, regex, prefix, keep):
    """修剪帶時間戳的留底檔（_RESET_RE / _PRERESTORE_RE 格式），保留最新 keep 份。
    失敗靜默——留底修剪不能反過來阻擋主操作。"""
    entries = []
    try:
        for nm in os.listdir(db_dir):
            m = regex.match(nm)
            if m:
                entries.append((nm, _to_dt(m.group(1), m.group(2))))
    except OSError:
        return
    entries.sort(key=lambda x: x[1], reverse=True)   # 最新在前
    for nm, _ in entries[keep:]:
        try:
            os.remove(os.path.join(db_dir, nm))
        except OSError:
            pass


def _to_dt(ymd, hms=None):
    try:
        return datetime.strptime(ymd + (hms or ""),
                                 "%Y%m%d%H%M%S" if hms else "%Y%m%d")
    except ValueError:
        return datetime.min


def _entry(path, source, kind, when):
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return {"path": path, "name": os.path.basename(path),
            "source": source, "kind": kind, "when": when, "size": size}


def list_backups(db_path, extra_dirs=None, connect_timeout=3):
    """彙整所有可還原備份，最新在前。來源三類：
       - 主備份：db 旁 backups/（每日／每週）
       - 異地副本：extra_dirs 各資料夾（每日／每週；網路位置連不上即略過）
       - 重置／還原留底：db 同目錄的 dbfile_backup_*_*.db／dbfile_prerestore_*.db
    每筆 dict：{path,name,source,kind,when(datetime),size}。讀不到的資料夾靜默略過。"""
    out = []

    def scan_gfs(bdir, source):
        try:
            names = os.listdir(bdir)
        except OSError:
            return
        for nm in names:
            m = _DAILY_RE.match(nm)
            if m:
                out.append(_entry(os.path.join(bdir, nm), source, "每日",
                                  _to_dt(m.group(1))))
                continue
            m = _WEEKLY_RE.match(nm)
            if m:
                out.append(_entry(os.path.join(bdir, nm), source, "每週",
                                  _to_dt(m.group(1))))
                continue
            m = _MONTHLY_RE.match(nm)
            if m:
                out.append(_entry(os.path.join(bdir, nm), source, "每月",
                                  _to_dt(m.group(1))))

    scan_gfs(backup_dir(db_path), "主備份")
    for d in (extra_dirs or []):
        if d and d.strip() and is_reachable(d.strip(), connect_timeout):
            scan_gfs(d.strip(), "異地副本")

    db_dir = os.path.dirname(os.path.abspath(db_path))
    try:
        names = os.listdir(db_dir)
    except OSError:
        names = []
    for nm in names:
        m = _RESET_RE.match(nm)
        if m:
            out.append(_entry(os.path.join(db_dir, nm), "重置留底", "留底",
                              _to_dt(m.group(1), m.group(2))))
            continue
        m = _PRERESTORE_RE.match(nm)
        if m:
            out.append(_entry(os.path.join(db_dir, nm), "還原前留底", "留底",
                              _to_dt(m.group(1), m.group(2))))

    out.sort(key=lambda e: e["when"], reverse=True)
    return out


_RESTORE_FIELDS = {
    "Document_Task": {"doc_id", "receive_date"},
    "Document_Criminal": {"doc_id", "subject_summary"},
    "Document_General": {"doc_id", "subject"},
    "Ref_Personnel": {"staff_id", "staff_name"},
}


def _openBackupReadonly(path):
    uri = Path(path).absolute().as_uri()
    # UNC 保留前導雙斜線，SQLite URI 的 authority 刻意留空。
    if not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    return sqlite3.connect(uri + "?mode=ro", uri=True, timeout=2)


def verify_backup(path):
    """嚴格驗證將供還原的備份；無法驗證也不允許覆蓋現役庫。"""
    from contextlib import closing

    if not path or not os.path.isfile(path):
        return False, "備份檔案不存在或無法存取。"
    try:
        with closing(_openBackupReadonly(path)) as conn:
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                return False, "備份檔完整性檢查失敗，不予還原。"
            for table, required in _RESTORE_FIELDS.items():
                if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone():
                    return False, "此檔案不是可還原的本系統備份。"
                columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                if not required.issubset(columns):
                    return False, "此備份缺少必要欄位，不予還原。"
    except (sqlite3.Error, OSError, ValueError):
        logging.warning("無法驗證備份檔", exc_info=True)
        return False, "無法驗證此備份（可能損毀、忙線或無法存取），不予還原。"
    return True, ""


def backup_doc_counts(path):
    """讀備份內主表未刪除筆數（供還原前預覽、確認選對份）。
    回 {task,crim,gen,reward,ticket}（值可能為 None＝該表讀不到，例如舊備份
    尚無 Document_Ticket）或 None（整檔開不了）。
    唯讀、吞例外。"""
    try:
        conn = sqlite3.connect(path, timeout=2)
        try:
            def cnt(sql):
                try:
                    return conn.execute(sql).fetchone()[0]
                except Exception:
                    return None
            return {
                "task": cnt("SELECT COUNT(*) FROM Document_Task "
                            "WHERE receive_date IS NOT NULL"),
                "crim": cnt("SELECT COUNT(*) FROM Document_Criminal "
                            "WHERE subject_summary IS NOT NULL "
                            "AND TRIM(subject_summary) <> ''"),
                "gen":  cnt("SELECT COUNT(*) FROM Document_General "
                            "WHERE subject IS NOT NULL "
                            "AND TRIM(subject) <> ''"),
                "reward": cnt("SELECT COUNT(*) FROM Document_Reward "
                              f"WHERE {REWARD_ACTIVE_SQL}"),
                "ticket": cnt("SELECT COUNT(*) FROM Document_Ticket "
                              f"WHERE {TICKET_ACTIVE_SQL}"),
            }
        finally:
            conn.close()
    except Exception:
        return None


def formatDocCounts(counts, prefix="", suffix=""):
    """主表筆數摘要（備份內容／重置預覽共用）。None 值顯示「—」。

    ⚠️ 取值一律走 `counts.get()`：缺 key（舊備份無該主表、或呼叫端只給部分
    欄位）與「讀不到」同樣顯示「—」，不可讓摘要因 KeyError 整個炸掉。
    """
    def s(key):
        value = counts.get(key)
        return "—" if value is None else str(value)
    return (
        f"{prefix}交辦 {s('task')} 筆、"
        f"刑案 {s('crim')} 筆、一般 {s('gen')} 筆、"
        f"敘獎 {s('reward')} 筆、罰單 {s('ticket')} 筆{suffix}"
    )


def find_latest_usable_backup(db_path, extra_dirs=None, connect_timeout=3):
    """從所有候選備份（最新在前）逐份 quick_check，回第一份完好的 entry；無則 None。
    給開機救援「自動挑最新可還原的備份」用——最新那份也壞就自動跳下一份。"""
    for e in list_backups(db_path, extra_dirs=extra_dirs,
                          connect_timeout=connect_timeout):
        ok, _ = verify_backup(e["path"])
        if ok:
            return e
    return None


# 預設管理者密碼（同 db_seed 種子；備份缺 hash 列時的退路，見 verify_admin_password）
_DEFAULT_ADMIN_PW = "admin"


def verify_admin_password(backup_path, password):
    """對某份備份 DB 內的 admin_password_hash 驗證管理者密碼。回 True/False，吞例外。

    開機救援專用：本體 DB 已損毀、驗不了密碼，故改驗「將要還原的那份備份」內的 hash
    （備份是完好 SQLite，內含當時的密碼）。若選到改密碼前的舊備份，要輸的是當時的密碼。

    ⚠️ 備份缺 admin_password_hash 列時（極舊備份／異常空殼）退回「預設密碼」比對——
    否則任何密碼都驗不過、admin 被鎖在還原之外。使用者仍須輸入預設密碼（非直接放行）。
    """
    import hashlib
    try:
        from lib.auth_manager import _hash_eq
        h = hashlib.sha256(password.encode()).hexdigest()
        conn = sqlite3.connect(backup_path, timeout=2)
        try:
            row = conn.execute(
                "SELECT value FROM App_Settings WHERE key='admin_password_hash'"
            ).fetchone()
        finally:
            conn.close()
        stored = row[0] if row else None
        if stored is None:
            stored = hashlib.sha256(_DEFAULT_ADMIN_PW.encode()).hexdigest()
        return _hash_eq(stored, h)
    except Exception:
        return False


def restore_backup(db_path, src_path, now=None, *, precheck=None):
    """驗證實際將替換的快照，再將現用 DB 留底並原子替換。"""
    import shutil
    import tempfile
    from contextlib import closing
    from time import monotonic

    if not os.path.isfile(src_path):
        return False, "來源備份不存在或無法存取。"
    db_dir = os.path.dirname(os.path.abspath(db_path))
    ts = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=db_dir, prefix=".restore-", suffix=".db",
                                         delete=False) as tmp_file:
            tmp = tmp_file.name

        deadline = monotonic() + 5

        def guardBusy(status, _remaining, _total):
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and monotonic() >= deadline:
                raise sqlite3.OperationalError("backup source is busy")

        with closing(_openBackupReadonly(src_path)) as source:
            with closing(sqlite3.connect(tmp)) as snapshot:
                source.backup(snapshot, pages=128, progress=guardBusy, sleep=0.1)
        ok, msg = verify_backup(tmp)
        if not ok:
            return False, f"{msg} 本體資料未變動。"
        if precheck is not None:
            ok, msg = precheck(tmp)
            if not ok:
                return False, msg

        # 本體可能就是待救援的損毀檔，只保留其原樣供事後檢查。
        if os.path.exists(db_path):
            backup_here = os.path.join(db_dir, f"{PRERESTORE_PREFIX}{ts}.db")
            shutil.copy2(db_path, backup_here)
        os.replace(tmp, db_path)
        tmp = None
    except Exception:
        logging.error("備份還原未完成", exc_info=True)
        return False, "無法準備或換上還原副本，本體資料未變動。"
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                logging.warning("無法清除還原暫存檔", exc_info=True)

    _prune_timestamped(db_dir, _PRERESTORE_RE, PRERESTORE_PREFIX, PRERESTORE_KEEP)
    return True, ""
