"""lib/db_utils.py 純 SQL / 檔案邏輯單元測試（用暫存 sqlite，無 GUI）。

涵蓋：
  - nextDocId 只增不減
  - listInactiveRefItems 只列停用、依 sort_order
  - performYearEndReset 兩段式重編 id 不撞 PK、清主表、刪停用、歸零 Seq、清歸檔設定、rollback
  - getSetting / setSetting upsert
  - resolveArchivedPdf 各狀態碼（用暫存資料夾）
執行：專案根目錄下 `python -m unittest tests.test_db_utils`
"""
import os
import sys
import sqlite3
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import db_utils, db_schema
from lib.db_utils import (
    nextDocId, listInactiveRefItems, performYearEndReset,
    getSetting, setSetting, resolveArchivedPdf, ARCHIVE_ROOT_KEY,
)

def _build_schema(conn):
    # 直接套用正式 schema 的「程式碼唯一來源」，避免測試自刻假 schema 與正式走鐘。
    # 不播種子（種子在 db_seed），測試自行塞所需資料列。
    db_schema.applySchema(conn)


def _build_legacy_report_schema(db_path, *, pending=False):
    conn = sqlite3.connect(db_path)
    try:
        _build_schema(conn)
        conn.execute("DROP VIEW View_Criminal_Full")
        conn.execute("DROP VIEW View_General_Full")
        conn.execute(
            "ALTER TABLE Document_Criminal DROP COLUMN create_date")
        conn.execute(
            "ALTER TABLE Document_General DROP COLUMN create_date")
        conn.execute(
            "CREATE VIEW View_Criminal_Full AS "
            "SELECT doc_id AS '送文編號' FROM Document_Criminal")
        conn.execute(
            "CREATE VIEW View_General_Full AS "
            "SELECT doc_id AS '送文編號' FROM Document_General")
        conn.executemany(
            "INSERT INTO Document_Criminal"
            "(doc_id, report_date, subject_summary) VALUES(?, ?, ?)",
            [
                ("C1", "2026-07-01", "舊刑案"),
                ("C-DELETED", None, None),
            ])
        conn.executemany(
            "INSERT INTO Document_General"
            "(doc_id, report_date, subject) VALUES(?, ?, ?)",
            [
                ("G1", "2026-07-02", "舊一般"),
                ("G-DELETED", None, None),
            ])
        if pending:
            conn.execute(
                "INSERT INTO Document_Criminal"
                "(doc_id, report_date, subject_summary) VALUES(?, ?, ?)",
                ("C-PENDING", None, "未發文刑案"))
            conn.execute(
                "INSERT INTO Document_General"
                "(doc_id, report_date, subject) VALUES(?, ?, ?)",
                ("G-PENDING", " ", "未發文一般"))
        conn.commit()
    finally:
        conn.close()


class _DbTestBase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.conn = sqlite3.connect(self.db_path)
        _build_schema(self.conn)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        os.remove(self.db_path)


class TestIndexes(_DbTestBase):
    def test_indexes_created(self):
        names = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        for idx in ("idx_task_lastmod", "idx_crim_lastmod", "idx_gen_lastmod",
                    "idx_reward_lastmod", "idx_audit_ts"):
            self.assertIn(idx, names)


class TestGetConn(_DbTestBase):
    def test_busy_timeout_applied(self):
        conn = db_utils.getConn(self.db_path)
        try:
            val = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(val, 3000)


class TestReportCreateDateUpgrade(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "dbfile.db")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_preserves_values_rebuilds_views_and_is_idempotent(self):
        _build_legacy_report_schema(self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertNotIn("create_date", [
                r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_Criminal)")])
            self.assertNotIn("create_date", [
                r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_General)")])
            self.assertNotIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_Criminal_Full)")])
            self.assertNotIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_General_Full)")])
        finally:
            conn.close()

        db_schema.ensureSchema(self.db_path)

        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(
                [r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_Criminal)")].count(
                        "create_date"),
                1)
            self.assertEqual(
                [r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_General)")].count(
                        "create_date"),
                1)
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_Criminal "
                "WHERE doc_id='C1'").fetchone()[0])
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_General "
                "WHERE doc_id='G1'").fetchone()[0])
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_Criminal "
                "WHERE doc_id='C-DELETED'").fetchone()[0])
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_General "
                "WHERE doc_id='G-DELETED'").fetchone()[0])
            self.assertIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_Criminal_Full)")])
            self.assertIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_General_Full)")])
            self.assertEqual(
                conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(
                conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            conn.execute(
                "INSERT INTO Document_Criminal"
                "(doc_id, create_date, report_date, subject_summary) "
                "VALUES(?, ?, ?, ?)",
                ("C-NEW", "2026-07-29", "2026-07-28", "新版刑案"))
            conn.execute(
                "INSERT INTO Document_General"
                "(doc_id, create_date, report_date, subject) "
                "VALUES(?, ?, ?, ?)",
                ("G-NEW", "2026-07-30", "2026-07-29", "新版一般"))
            self.assertEqual(conn.execute(
                "SELECT 登錄日期 FROM View_Criminal_Full "
                "WHERE 送文編號='C-NEW'").fetchone()[0], "2026-07-29")
            self.assertEqual(conn.execute(
                "SELECT 登錄日期 FROM View_General_Full "
                "WHERE 送文編號='G-NEW'").fetchone()[0], "2026-07-30")
            conn.commit()
        finally:
            conn.close()

        db_schema.ensureSchema(self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute(
                "SELECT create_date FROM Document_Criminal "
                "WHERE doc_id='C-NEW'").fetchone()[0], "2026-07-29")
            self.assertEqual(
                [r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_Criminal)")].count(
                        "create_date"),
                1)
            self.assertEqual(
                [r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_General)")].count(
                        "create_date"),
                1)
        finally:
            conn.close()

    def test_restored_legacy_backup_converges_on_restart(self):
        backup_path = os.path.join(self.tmpdir.name, "monthly_backup.db")
        _build_legacy_report_schema(backup_path)
        restored_path = os.path.join(self.tmpdir.name, "restored.db")
        source = sqlite3.connect(backup_path)
        restored = sqlite3.connect(restored_path)
        try:
            source.backup(restored)
        finally:
            source.close()
            restored.close()

        db_schema.ensureSchema(restored_path)

        conn = sqlite3.connect(restored_path)
        try:
            self.assertIn("create_date", [r[1] for r in conn.execute(
                "PRAGMA table_info(Document_Criminal)")])
            self.assertIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_Criminal_Full)")])
            self.assertIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_General_Full)")])
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_Criminal "
                "WHERE doc_id='C1'").fetchone()[0])
        finally:
            conn.close()

    def test_pending_rows_do_not_block_schema_upgrade(self):
        _build_legacy_report_schema(self.db_path, pending=True)

        db_schema.ensureSchema(self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertIn("create_date", [
                r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_Criminal)")])
            self.assertIn("create_date", [
                r[1] for r in conn.execute(
                    "PRAGMA table_info(Document_General)")])
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_Criminal "
                "WHERE doc_id='C-PENDING'").fetchone()[0])
            self.assertIsNone(conn.execute(
                "SELECT create_date FROM Document_General "
                "WHERE doc_id='G-PENDING'").fetchone()[0])
            self.assertIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_Criminal_Full)")])
            self.assertIn("登錄日期", [r[1] for r in conn.execute(
                "PRAGMA table_info(View_General_Full)")])
        finally:
            conn.close()


class TestNextDocId(_DbTestBase):
    def test_increments(self):
        self.conn.execute(
            "INSERT INTO Seq_DocId VALUES('Document_Task', 5)")
        self.assertEqual(nextDocId(self.conn, "Document_Task"), "6")
        self.assertEqual(nextDocId(self.conn, "Document_Task"), "7")

    def test_from_zero(self):
        self.conn.execute("INSERT INTO Seq_DocId VALUES('Document_Criminal', 0)")
        self.assertEqual(nextDocId(self.conn, "Document_Criminal"), "1")


class TestListInactive(_DbTestBase):
    def test_only_inactive_sorted(self):
        self.conn.executemany(
            "INSERT INTO Ref_Personnel(staff_id,staff_name,alias,is_active,sort_order) "
            "VALUES(?,?,?,?,?)",
            [("P01", "在職甲", "", 1, 1),
             ("P02", "離職乙", "", 0, 3),
             ("P03", "離職丙", "", 0, 2)])
        self.conn.commit()
        out = listInactiveRefItems(self.db_path)
        # 只含停用，依 sort_order：丙(2) 先於乙(3)
        self.assertEqual(out, [("人員", "P03", "離職丙"),
                               ("人員", "P02", "離職乙")])

    def test_empty(self):
        self.assertEqual(listInactiveRefItems(self.db_path), [])


class TestYearEndReset(_DbTestBase):
    def _seed(self):
        c = self.conn
        c.execute("INSERT INTO Document_Task(doc_id) VALUES('T1')")
        c.execute("INSERT INTO Document_Criminal(doc_id) VALUES('C1')")
        c.execute("INSERT INTO Document_General(doc_id) VALUES('G1')")
        c.execute("INSERT INTO Seq_DocId VALUES('Document_Task', 42)")
        # 人員：故意讓 sort_order 與 id 不同序，且含一個停用
        c.executemany(
            "INSERT INTO Ref_Personnel(staff_id,staff_name,alias,is_active,sort_order) "
            "VALUES(?,?,?,?,?)",
            [("P05", "甲", "", 1, 2),
             ("P09", "乙", "", 1, 1),
             ("P03", "丙停用", "", 0, 3)])
        c.execute("INSERT INTO App_Settings VALUES(?, 'X:/old')",
                  (ARCHIVE_ROOT_KEY,))
        c.commit()

    def _insert_person(self, staff_id, staff_name, is_active=1, sort_order=9):
        self.conn.execute(
            "INSERT OR REPLACE INTO Ref_Personnel"
            "(staff_id,staff_name,alias,is_active,sort_order) VALUES(?,?,'',?,?)",
            (staff_id, staff_name, is_active, sort_order))
        self.conn.commit()

    def _insert_ticket(self, doc_id, issuer_id, ticket_no,
                       create_date="2026-07-23"):
        # 有效未發文列：register_date=''（NULL 才是軟刪除空殼）
        self.conn.execute(
            "INSERT INTO Document_Ticket"
            "(doc_id,create_date,register_date,sender_id,issuer_id,ticket_no) "
            "VALUES(?,?,'',NULL,?,?)",
            (doc_id, create_date, issuer_id, ticket_no))
        self.conn.execute(
            "INSERT OR REPLACE INTO Seq_DocId VALUES('Document_Ticket', ?)",
            (int(doc_id),))
        self.conn.commit()

    def test_year_end_reset_clears_ticket_before_personnel_reindex(self):
        # P002 為停用且被 Ticket 引用；Ticket 必須先清空，之後才能刪 P002。
        self._insert_person("P002", "停用人員", is_active=0)
        self._insert_ticket("1", issuer_id="P002", ticket_no="D4RD15263")
        performYearEndReset(self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM Document_Ticket"
            ).fetchone()[0], 0)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM Ref_Personnel WHERE is_active=0"
            ).fetchone()[0], 0)
            self.assertEqual(conn.execute(
                "SELECT last_id FROM Seq_DocId WHERE table_name='Document_Ticket'"
            ).fetchone()[0], 0)
            # 重置後不得留下指向已刪除／已改號人員的孤兒關聯
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(),
                             [])
        finally:
            conn.close()

    def test_year_end_reset_leaves_no_orphan_when_issuer_is_reindexed(self):
        # 存活人員也會被重編 id（P05→P01）；Ticket 若沒先清空即成孤兒。
        self._seed()
        self._insert_ticket("1", issuer_id="P05", ticket_no="AB123")
        performYearEndReset(self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM Document_Ticket").fetchone()[0], 0)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(),
                             [])
        finally:
            conn.close()

    def test_full_reset(self):
        self._seed()
        self.conn.execute(
            "INSERT INTO Trash_Documents(table_name, doc_id, payload, "
            "deleted_ts) VALUES('Document_Task','T1','{}','2026-01-01')")
        self.conn.commit()
        performYearEndReset(self.db_path)
        c = sqlite3.connect(self.db_path)
        try:
            # 主表清空
            for t in ("Document_Task", "Document_Criminal", "Document_General"):
                self.assertEqual(
                    c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], 0)
            # 回收筒一併清空
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM Trash_Documents").fetchone()[0], 0)
            # 停用刪除，存活 2 人，依 sort_order 重編：乙(原so1)→P01、甲(原so2)→P02
            rows = c.execute(
                "SELECT staff_id, staff_name, sort_order FROM Ref_Personnel "
                "ORDER BY sort_order").fetchall()
            self.assertEqual(rows, [("P01", "乙", 1), ("P02", "甲", 2)])
            # Seq 歸零
            self.assertEqual(
                c.execute("SELECT last_id FROM Seq_DocId").fetchone()[0], 0)
            # 歸檔設定清空
            self.assertEqual(getSetting(self.db_path, ARCHIVE_ROOT_KEY), "")
        finally:
            c.close()

    def test_no_pk_collision_on_shift(self):
        # 重編後 id 集合與舊集合有交集（P05/P09→P01/P02），兩段式須不撞 PK
        self._seed()
        try:
            performYearEndReset(self.db_path)
        except sqlite3.IntegrityError:
            self.fail("兩段式重編仍撞 PRIMARY KEY")

    def test_rollback_on_failure(self):
        self._seed()
        # 移除 Seq_DocId 表使重置中途失敗，驗證 rollback（資料不變）
        self.conn.execute("DROP TABLE Seq_DocId")
        self.conn.commit()
        with self.assertRaises(sqlite3.Error):
            performYearEndReset(self.db_path)
        c = sqlite3.connect(self.db_path)
        try:
            # 主表仍在（已 rollback）
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM Document_Task").fetchone()[0], 1)
            # 人員未被重編（P05 仍在）
            self.assertIsNotNone(
                c.execute("SELECT 1 FROM Ref_Personnel WHERE staff_id='P05'"
                          ).fetchone())
        finally:
            c.close()


class TestSettings(_DbTestBase):
    def test_get_default(self):
        self.assertEqual(getSetting(self.db_path, "missing", "def"), "def")

    def test_set_then_get(self):
        setSetting(self.db_path, "k", "v1")
        self.assertEqual(getSetting(self.db_path, "k"), "v1")

    def test_upsert_overwrites(self):
        setSetting(self.db_path, "k", "v1")
        setSetting(self.db_path, "k", "v2")
        self.assertEqual(getSetting(self.db_path, "k"), "v2")

    def test_none_stored_as_empty(self):
        setSetting(self.db_path, "k", None)
        self.assertEqual(getSetting(self.db_path, "k"), "")


class TestResolveArchivedPdf(_DbTestBase):
    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.mkdtemp()
        db_utils.clearPdfIndexCache()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        super().tearDown()

    def test_noroot(self):
        self.assertEqual(
            resolveArchivedPdf(self.db_path, "crim", "a.pdf")[1], "noroot")

    def test_empty_fname(self):
        self.assertEqual(
            resolveArchivedPdf(self.db_path, "crim", "")[1], "notfound")

    def test_noaccess(self):
        setSetting(self.db_path, ARCHIVE_ROOT_KEY,
                   os.path.join(self.tmpdir, "不存在"))
        self.assertEqual(
            resolveArchivedPdf(self.db_path, "crim", "a.pdf")[1], "noaccess")

    def test_notfound(self):
        setSetting(self.db_path, ARCHIVE_ROOT_KEY, self.tmpdir)
        self.assertEqual(
            resolveArchivedPdf(self.db_path, "crim", "missing.pdf")[1],
            "notfound")

    def test_stale_cached_path_is_rediscovered_after_move(self):
        setSetting(self.db_path, ARCHIVE_ROOT_KEY, self.tmpdir)
        original = os.path.join(self.tmpdir, "synthetic.pdf")
        with open(original, "wb"):
            pass
        self.assertEqual(resolveArchivedPdf(self.db_path, "crim", "synthetic.pdf"),
                         (original, "ok"))
        folder = os.path.join(self.tmpdir, "子資料夾")
        os.mkdir(folder)
        moved = os.path.join(folder, "synthetic.pdf")
        os.rename(original, moved)
        self.assertEqual(resolveArchivedPdf(self.db_path, "crim", "synthetic.pdf"),
                         (moved, "ok"))

    def test_incomplete_scan_is_not_confirmed_missing(self):
        from unittest.mock import patch

        setSetting(self.db_path, ARCHIVE_ROOT_KEY, self.tmpdir)

        def restricted_walk(base, *, onerror):
            onerror(PermissionError("合成無法讀取"))
            yield base, [], []

        with patch.object(db_utils.os, "walk", side_effect=restricted_walk):
            self.assertEqual(resolveArchivedPdf(self.db_path, "crim", "synthetic.pdf"),
                             (None, "noaccess"))
        self.assertEqual(resolveArchivedPdf(self.db_path, "crim", "synthetic.pdf"),
                         (None, "notfound"))

    def test_ok_recursive(self):
        sub = os.path.join(self.tmpdir, "刑案")
        os.makedirs(sub)
        target = os.path.join(sub, "103-1150612.pdf")
        open(target, "w").close()
        setSetting(self.db_path, ARCHIVE_ROOT_KEY, self.tmpdir)
        path, code = resolveArchivedPdf(self.db_path, "crim", "103-1150612.pdf")
        self.assertEqual(code, "ok")
        self.assertEqual(os.path.normpath(path), os.path.normpath(target))


class TestToUncPath(unittest.TestCase):
    """toUncPath 純分支（已是 UNC／空值）。磁碟機代號解析需 Windows 網路環境，
    不在此測；這裡只測與平台無關的決定性分支。"""

    def test_already_unc_passthrough(self):
        self.assertEqual(db_utils.toUncPath(r"\\srv\share\歸檔\2026"),
                         r"\\srv\share\歸檔\2026")

    def test_unc_trailing_slash_trimmed(self):
        self.assertEqual(db_utils.toUncPath("\\\\srv\\share\\"), r"\\srv\share")

    def test_forward_slash_unc_normalized(self):
        self.assertEqual(db_utils.toUncPath("//srv/share/a"), r"\\srv\share\a")

    def test_empty_returns_none(self):
        self.assertIsNone(db_utils.toUncPath(""))
        self.assertIsNone(db_utils.toUncPath(None))


class TestIsDiskFullError(unittest.TestCase):
    def test_oserror_enospc(self):
        exc = OSError(28, "No space left on device")
        self.assertTrue(db_utils.isDiskFullError(exc))

    def test_sqlite_disk_image_full(self):
        exc = sqlite3.OperationalError("database or disk is full")
        self.assertTrue(db_utils.isDiskFullError(exc))

    def test_unrelated_oserror_not_disk_full(self):
        exc = OSError(13, "Permission denied")
        self.assertFalse(db_utils.isDiskFullError(exc))

    def test_unrelated_exception_not_disk_full(self):
        self.assertFalse(db_utils.isDiskFullError(ValueError("foo")))


class TestDiskSpaceThreshold(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.write(fd, b"x" * 1000)
        os.close(fd)

    def tearDown(self):
        os.remove(self.db_path)

    def test_threshold_scales_with_db_size(self):
        base = db_utils.diskSpaceThreshold(self.db_path)
        self.assertEqual(
            base,
            db_utils.DISK_RUNTIME_FOOTPRINT + 1000 * 2 + db_utils.DISK_SAFETY_MARGIN)

    def test_missing_db_treated_as_zero_size(self):
        threshold = db_utils.diskSpaceThreshold(os.path.join(
            os.path.dirname(self.db_path), "does_not_exist.db"))
        self.assertEqual(
            threshold, db_utils.DISK_RUNTIME_FOOTPRINT + db_utils.DISK_SAFETY_MARGIN)

    def test_checks_same_drive_merged(self):
        # 暫存碟與 DB 同顆 → 單一合併門檻（＝diskSpaceThreshold，與舊行為一致）
        checks = db_utils.diskSpaceChecks(
            self.db_path, temp_dir=os.path.dirname(self.db_path))
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0][1], db_utils.diskSpaceThreshold(self.db_path))

    def test_checks_different_drives_split(self):
        # 不同顆（DB 在 UNC 網路碟）→ 暫存碟查解壓峰值、DB 碟查備份空間
        fake_db = r"\\server\share\dbfile.db"   # 不存在＝db_size 0，splitdrive 可辨識
        checks = db_utils.diskSpaceChecks(fake_db, temp_dir=os.path.dirname(self.db_path))
        self.assertEqual(len(checks), 2)
        roots = [c[0] for c in checks]
        self.assertIn(os.path.dirname(self.db_path), roots)
        self.assertEqual(
            checks[0][1],
            db_utils.DISK_RUNTIME_FOOTPRINT + db_utils.DISK_SAFETY_MARGIN)
        self.assertEqual(checks[1][1], db_utils.DISK_SAFETY_MARGIN)   # db_size=0

    def test_same_drive_case_insensitive(self):
        self.assertTrue(db_utils._sameDrive(r"C:\temp", r"c:\data"))
        self.assertFalse(db_utils._sameDrive(r"C:\temp", r"\\server\share\x"))


if __name__ == "__main__":
    unittest.main()
