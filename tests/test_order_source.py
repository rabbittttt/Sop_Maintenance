"""Contract and publish tests for the read-only order-preprocess database."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from sop import data, order_source as source
from sop.refresh import SalesRefresh

SCHEMA = """
CREATE TABLE run(run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL);
CREATE TABLE run_file(run_id TEXT, file_id TEXT, file_name TEXT, run_key TEXT, source TEXT,
    saved_at TEXT, sheets INTEGER, rows INTEGER, cells INTEGER, PRIMARY KEY(run_id,file_id));
CREATE TABLE sheet(run_id TEXT, parent_key TEXT, sheet_key TEXT, ordinal INTEGER, name TEXT,
    rows INTEGER, cols INTEGER, freeze TEXT, state TEXT, PRIMARY KEY(run_id,parent_key,sheet_key));
CREATE TABLE cell(run_id TEXT, parent_key TEXT, sheet_key TEXT, row INTEGER, col INTEGER,
    number REAL, number_format TEXT, data_type TEXT, text TEXT, PRIMARY KEY(run_id,parent_key,sheet_key,row,col));
CREATE TABLE "merge"(run_id TEXT, parent_key TEXT, sheet_key TEXT, min_row INTEGER, min_col INTEGER,
    max_row INTEGER, max_col INTEGER);
CREATE TABLE block(run_id TEXT, parent_key TEXT, sheet_key TEXT, block_no INTEGER, title TEXT,
    min_row INTEGER, max_row INTEGER, min_col INTEGER, max_col INTEGER, row_count INTEGER,
    col_count INTEGER, row_starts TEXT, PRIMARY KEY(run_id,parent_key,sheet_key,block_no));
CREATE TABLE block_cell(run_id TEXT, parent_key TEXT, sheet_key TEXT, block_no INTEGER, row INTEGER,
    col INTEGER, number REAL, number_format TEXT, text TEXT, PRIMARY KEY(run_id,parent_key,sheet_key,block_no,row,col));
"""
LOCK = source.ORDER_FILES[2]
OTHER = source.ORDER_FILES[1]
ARCHIVE = LOCK.replace(".xlsx", "_2021-2025.xlsx")
MONTH = "测试界 A 2026款by月"


class OrderSourceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.orders = self.root / "shared" / "订单汇总"
        self.orders.mkdir(parents=True)
        self.db = self.root / "database" / "order-preprocess" / "order-preprocess.sqlite3"
        self.db.parent.mkdir(parents=True)
        env = patch.dict(os.environ, {
            "ORDER_SOURCE_MODE": "auto", "ORDER_PREPROCESS_DB": "",
            "SOP_SOURCE_DIR": str(self.orders), "SOP_DATA_DIR": str(self.root / "state"),
            "PLANHUB_APP_DATA_DIR": str(self.root / "state"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.writer = sqlite3.connect(self.db)
        self.addCleanup(self.writer.close)
        self.writer.executescript(SCHEMA)
        self.add_report("a", "first", LOCK, 10, 3)
        self.add_report("a", "second", OTHER, 19, 7)
        self.add_report("z", "third", LOCK, 1, 2)
        for name in (LOCK, ARCHIVE, source.ORDER_FILES[0]):
            (self.orders / name).write_bytes(b"old Excel")

    def add_report(self, run, parent, file, value, day):
        stamp = f"2026-12-{day:02d} 12:00:00.123"
        with self.writer as db:
            db.execute("INSERT OR IGNORE INTO run VALUES (?,?)", (run, stamp))
            db.execute("INSERT INTO run_file VALUES (?,?,?,?,NULL,?,2,6,5)", (run, parent, file, run, stamp))
            key = run, parent
            db.execute("INSERT INTO sheet VALUES (?,?,'extra',1,'附表',3,8,NULL,'hidden')", key)
            db.execute("INSERT INTO sheet VALUES (?,?,'main',0,?,3,4,'D2','visible')", (*key, MONTH))
            db.execute('INSERT INTO "merge" VALUES (?,?,\'extra\',2,1,2,3)', key)
            rows = [["指标", "统计类型", "分类", "26-12"], ["交车锁单", "数量", "数量", value],
                    ["版本", "数量", "标准版", value]]
            cells = [("main", r, c, x, "General") for r, row in enumerate(rows, 1)
                     for c, x in enumerate(row, 1)]
            cells.extend([("extra", 1, 1, "26/12/1", "YYYY-MM-DD"), ("extra", 1, 2, "26WK49", "General"),
                          ("extra", 1, 3, "26-12-01 00:00", "General"), ("extra", 2, 1, "=1+2", "General"),
                          ("extra", 3, 1, .456, "0%"), ("extra", 3, 2, 28.2, "0.0%"),
                          ("extra", 3, 3, -1.5, "0%"), ("extra", 3, 4, -3.8, "0%")])
            for sheet, r, c, v, fmt in cells:
                num = not isinstance(v, str)
                kind = "n" if num else "f" if v.startswith("=") else "s"
                db.execute("INSERT INTO cell VALUES (?,?,?,?,?,?,?,?,?)",
                           (*key, sheet, r, c, v if num else None, fmt, kind, None if num else v))

    def files(self):
        return {p.name: p for p in source.resolve_files(self.orders)}

    def test_independent_versions_and_cell_semantics(self):
        self.add_report("b", "x", OTHER, 29, 8)
        before = self.db.read_bytes()
        files = self.files()
        self.assertEqual(files[ARCHIVE], self.orders / ARCHIVE)
        self.assertEqual(files[source.ORDER_FILES[0]], self.orders / source.ORDER_FILES[0])
        for file, expected in [(LOCK, 10), (OTHER, 29)]:
            with closing(load_workbook(files[file], data_only=True)) as book:
                self.assertEqual(book.sheetnames, [MONTH, "附表"])
                self.assertEqual(book.active["D2"].value, expected)
                self.assertEqual(book.active.freeze_panes, "D2")
                extra = book["附表"]
                self.assertEqual(extra.sheet_state, "hidden")
                self.assertEqual([cell.value for cell in extra[1][:3]], ["26/12/1", "26WK49", "26-12-01 00:00"])
                self.assertEqual(extra["A2"].value, "=1+2")
                self.assertIn("A2:C2", extra.merged_cells)
                self.assertIsNone(extra["B2"].value)
                self.assertEqual(extra["A3"].number_format, "0%")
                for i, value in enumerate([.456, .282, -1.5, -.038], 1):
                    self.assertAlmostEqual(extra.cell(3, i).value, value)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual((self.orders / LOCK).read_bytes(), b"old Excel")
        saved = datetime.fromtimestamp(files[LOCK].stat().st_mtime, timezone(timedelta(hours=8)))
        self.assertEqual(saved.strftime("%Y-%m-%d %H:%M:%S"), "2026-12-03 12:00:00")
        self.add_report("c", "archive", ARCHIVE, 12, 9)
        self.assertNotEqual(self.files()[ARCHIVE], self.orders / ARCHIVE)
        self.assertEqual(self.files()[LOCK], files[LOCK])

    def test_strict_and_excel_modes(self):
        os.environ["ORDER_SOURCE_MODE"] = "sqlite"
        self.assertNotIn(ARCHIVE, self.files())
        with self.assertRaisesRegex(source.SourceError, "缺数据"):
            source.resolve_files(self.orders, required=source.ORDER_FILES)
        os.environ["ORDER_SOURCE_MODE"] = "excel"
        with patch.object(source, "database_path", side_effect=AssertionError("touched database")):
            self.assertEqual(self.files()[LOCK], self.orders / LOCK)

    def test_same_run_overwrite_and_failed_refresh_keep_snapshot(self):
        published = self.root / "sales.json"
        def publish():
            return data.refresh(self.orders, published, as_of="2026-12-10",
                                version_lock_basis="source_version_quantity")
        first = publish()
        self.assertEqual(first["model_sales"][0]["value"], 10)
        self.assertEqual(first["sales"][0]["value"], 10)
        watcher = SalesRefresh(None, root=self.root)
        initial = watcher.fingerprint()
        with self.writer as db:
            db.execute("UPDATE run_file SET saved_at='2026-12-11 12:00:00.000' WHERE file_id='first'")
            db.execute("UPDATE cell SET number=25 WHERE parent_key='first' AND number=10")
        self.assertNotEqual(watcher.fingerprint(), initial)
        self.assertEqual(publish()["model_sales"][0]["value"], 25)
        saved = published.read_bytes()
        self.writer.execute("BEGIN EXCLUSIVE")
        try:
            with self.assertLogs("sop", level="WARNING") as logs:
                self.assertEqual(watcher.poll()["status"], "error")
            self.assertIn("database is locked", logs.output[-1])
            self.assertNotIn("database is locked", watcher.status()["message"])
            with self.assertRaises(source.SourceError):
                publish()
        finally:
            self.writer.rollback()
        self.assertEqual(published.read_bytes(), saved)
        self.assertEqual(publish()["model_sales"][0]["value"], 25)

    def test_current_sales_skip_incomplete_archive(self):
        self.add_report("b", "archive", ARCHIVE, 5, 7)
        with self.writer as db:
            db.execute("DELETE FROM sheet WHERE parent_key='archive'")
        watcher = SalesRefresh(None, root=self.root)
        self.assertEqual(Path(watcher.fingerprint()[0][0]).name, LOCK)
        with self.assertRaises(source.SourceError):
            self.files()

    def test_incomplete_workbook_does_not_fall_back(self):
        with self.writer as db:
            db.execute("DELETE FROM sheet WHERE parent_key='first' AND ordinal=1")
        with self.assertRaisesRegex(source.SourceError, "未写完整"):
            self.files()
