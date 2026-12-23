"""Synthetic published reports; no workbench checkout or business files required."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from io import BytesIO
from openpyxl import load_workbook
from sop.data import refresh
from sop.option_mix import read_option_mix
from sop.order_source import ORDER_FILES, SourceError, resolve_files
from sop.reconcile import Reconciliation
from sop.refresh import SalesRefresh
from sop.store import ValidationError


class PublishedOrderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.input = self.root / "shared" / "订单汇总"
        self.input.mkdir(parents=True)
        self.db = self.root / "order-preprocess.sqlite3"
        env = patch.dict(os.environ, {
            "ORDER_PREPROCESS_DB": str(self.db), "ORDER_SOURCE_MODE": "auto",
            "SHARED_DATA_ROOT": str(self.input.parent), "SOP_SOURCE_DIR": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.model = "测试 M6 2026款"
        self.lock = ORDER_FILES[2]
        self.writer = sqlite3.connect(self.db)
        self.addCleanup(self.writer.close)
        self.writer.executescript("""
            CREATE VIEW op2_contract AS SELECT 2 AS major, 0 AS minor;
            CREATE TABLE op2_head(report_id, file_name, kind, revision, saved_at, data_as_of,
                                  series_count, period_count, fact_count);
            CREATE VIEW op2_current AS SELECT * FROM op2_head;
            CREATE TABLE op2_series(series_id, report_id, subject_key, scope, name, brand, grain, phase, sort_no);
            CREATE TABLE op2_member(series_id,member_key,name);
            CREATE TABLE op2_period(series_id,period_no,period_key,start_at,end_at,status);
            CREATE TABLE op2_mix_item(series_id,item_no,role,dimension,label,basis);
            CREATE TABLE op2_mix(series_id,period_no,item_no,quantity,share,base_count);
            INSERT INTO op2_period VALUES
              (1,1,'2026-12-01','2026-12-01 00:00:00','2026-12-02 00:00:00','observed'),
              (1,2,'2026-12-02','2026-12-02 00:00:00','2026-12-03 00:00:00','observed'),
              (1,3,'total','2026-12-01 00:00:00','2026-12-03 00:00:00','observed'),
              (1,4,'last28','2026-11-05 00:00:00','2026-12-03 00:00:00','observed'),
              (2,1,'2026-12','2026-12-01 00:00:00','2026-12-03 00:00:00','observed');
            INSERT INTO op2_mix_item VALUES
              (1,1,'kpi','交车锁单','',''), (1,2,'option','版本','A','锁单'),
              (2,1,'kpi','交车锁单','',''), (2,2,'option','版本','A','锁单'), (2,3,'option','版本','B','锁单');
            INSERT INTO op2_mix VALUES
              (1,1,1,4,NULL,NULL),(1,2,1,0,NULL,NULL),(1,3,1,999,NULL,NULL),
              (1,1,2,1,0.25,4),(1,2,2,0,NULL,0),(1,4,2,5,0.5,10),
              (2,1,1,4,NULL,NULL),(2,1,2,1,0.25,4);
        """)
        with self.writer:
            self.report(1, self.lock, "lock_mix", 2, 5, 8)
            self.series(1, 1, "day")
            self.series(2, 1, "month")
        (self.input / self.lock).write_bytes(b"broken obsolete Excel")
        (self.input / self.lock.replace(".xlsx", "_2021-2025.xlsx")).write_bytes(b"old archive")

    def report(self, rid, name, kind, count, periods, facts):
        self.writer.execute("INSERT INTO op2_head VALUES (?,?,?,?,?,?,?,?,?)",
                            (rid, name, kind, f"{rid:032x}", "2026-12-03 13:00:00.000",
                             "2026-12-03 00:00:00", count, periods, facts))

    def series(self, sid, rid, grain, phase=0):
        self.writer.execute("INSERT INTO op2_series VALUES (?,?,?,'generation',?,'测试',?,?,0)",
                            (sid, rid, "gen:" + self.model, self.model, grain, phase))

    def publish(self):
        return refresh(self.input, self.root / "sales.json", as_of="2026-12-05",
                       version_lock_basis="source_version_quantity")

    def test_no_workbooks_or_mixed_archives(self):
        before = self.db.read_bytes()
        self.assertEqual([ref.name for ref in resolve_files(self.input)], [self.lock])
        with patch("openpyxl.load_workbook", side_effect=AssertionError("unexpected workbook")):
            result = self.publish()
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual([item["version"] for item in result["products"]], ["A", "B"])
        self.assertEqual([row["value"] for row in result["sales"]], [1])
        self.assertEqual([row["value"] for row in result["model_sales"]], [4])
        self.assertEqual(result["meta"]["reconciliation"][0]["difference"], -3)
        self.assertFalse(result["sales"][0]["complete"])
        sheets = result["option_mix_sheets"]
        self.assertEqual(sheets[self.model]["tables"]["day"]["daily_locks"],
                         {"2026-12-01": 4, "2026-12-02": 0})
        near = read_option_mix(published_sheets=sheets)
        self.assertEqual(near["covered_days"], 28)
        self.assertEqual(near["rows"][0]["share"], .5)
        self.assertEqual(near["rows"][0]["sample_count"], 10)
        interval = read_option_mix(published_sheets=sheets, basis="day:2026-12-01..2026-12-02")
        self.assertEqual(interval["rows"][0]["share"], .25)
        self.assertFalse(list(self.root.rglob(".order-source")))

    def test_order_subject_uses_declared_brand_and_members_and_filters_secondary_and_beta(self):
        import json
        from sop.order_identity import subject_id
        parent = "问界 M8 2025款"
        child = "问界 M8 2025款 纯电版"
        (self.input / "小订首销发布.json").write_text(json.dumps({
            "schemaVersion": 1, "revision": 1, "sheets": [{"name": "阶段汇总",
            "rows": [["代际名", "二级代际名"], [parent, child]]}]}), encoding="utf-8")
        with self.writer:
            self.writer.execute("UPDATE op2_series SET name=?,brand='问界',subject_key='gen:opaque'", (parent,))
            for sid, name in enumerate((child, "问界 M8 2026款Beta", "问界 测试组合"), 3):
                self.series(sid, 1, "month")
                self.writer.execute("UPDATE op2_series SET name=?,brand='问界',subject_key=? WHERE series_id=?",
                                    (name, "gen:" + str(sid), sid))
                for suffix in ("period", "mix_item", "mix"):
                    rows = self.writer.execute(f"SELECT * FROM op2_{suffix} WHERE series_id=2").fetchall()
                    for row in rows:
                        self.writer.execute(f"INSERT INTO op2_{suffix} VALUES ({','.join('?' for _ in row)})", (sid, *row[1:]))
            self.writer.execute("UPDATE op2_series SET scope='combined' WHERE series_id=5")
            self.writer.executemany("INSERT INTO op2_member VALUES(5,?,?)",
                                    [("gen:opaque", parent), ("gen:other", "问界 M7 2026款")])
            self.writer.execute("UPDATE op2_head SET series_count=5,period_count=8,fact_count=14")
        result = self.publish()
        subjects = result["meta"]["order_subjects"]
        self.assertEqual(set(subjects), {parent, "问界 测试组合"})
        self.assertEqual(subjects[parent]["id"], subject_id(parent))
        self.assertEqual(subjects["问界 测试组合"]["members"], [parent, "问界 M7 2026款"])
        self.assertEqual({p["generation"] for p in result["products"]}, set(subjects))
        self.assertEqual(set(result["option_mix_sheets"]), set(subjects))
        self.assertEqual([row["value"] for row in result["model_sales"]], [4, 4])

    def test_revisions_and_bad_data_keep_last_good(self):
        sales = self.root / "sales.json"
        self.publish()
        good = sales.read_bytes()
        watcher = SalesRefresh(None, root=self.root)
        with patch("sop.order_reports.iter_series", side_effect=AssertionError("read facts while polling")):
            first = watcher.fingerprint()
            with self.writer:
                self.writer.execute("UPDATE op2_head SET revision=?", ("b"*32,))
            self.assertNotEqual(first, watcher.fingerprint())
        with self.writer:
            self.writer.execute("DELETE FROM op2_mix WHERE series_id=1 AND period_no=2")
        with self.assertRaises(SourceError):
            self.publish()
        self.assertEqual(good, sales.read_bytes())
        with self.writer:
            self.writer.execute("DELETE FROM op2_head")
        with patch.dict(os.environ, ORDER_SOURCE_MODE="sqlite"):
            with self.assertRaisesRegex(SourceError, "缺数据"):
                self.publish()
        self.assertEqual(good, sales.read_bytes())

    def test_export_only_when_selected_and_recheck_version(self):
        service = object.__new__(Reconciliation)
        service.root = self.root
        with patch("sop.report_export.export_report", side_effect=AssertionError("exported while listing")):
            listing = service.shared()["files"]
        self.assertEqual([file["name"] for file in listing], [self.lock])
        key = listing[0]["id"]
        name, _, content = service.read_shared(key)
        self.assertEqual(name, self.lock)
        with closing(load_workbook(BytesIO(content), read_only=True)) as book:
            self.assertIn("op2_mix", book.sheetnames)
        with self.writer:
            self.writer.execute("UPDATE op2_head SET revision=?", ("f" * 32,))
        with self.assertRaises(ValidationError):
            service.read_shared(key)
