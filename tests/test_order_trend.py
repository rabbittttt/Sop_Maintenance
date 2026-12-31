"""Tests for sop.order_trend and GET /api/order-trend."""
from __future__ import annotations

import json
import os
import sqlite3
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

import server
from sop.order_trend import LOCK_REPORT, ORDER_REPORT, _subject_id, read_order_trend
from sop.store import SOPStore


def _build_contract_db(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE op2_contract (major INTEGER NOT NULL, minor INTEGER NOT NULL);
        INSERT INTO op2_contract VALUES (2, 0);
        CREATE TABLE op2_head (kind TEXT PRIMARY KEY, report_id INTEGER NOT NULL);
        CREATE TABLE op2_current (
            kind TEXT, file_name TEXT, report_id INTEGER, revision TEXT,
            data_as_of TEXT, saved_at TEXT, series_count INTEGER, period_count INTEGER, fact_count INTEGER
        );
        CREATE TABLE op2_series (
            series_id INTEGER PRIMARY KEY, report_id INTEGER, subject_key TEXT, scope TEXT,
            name TEXT, brand TEXT, model TEXT, phase INTEGER, phase_label TEXT, grain TEXT, sort_no INTEGER
        );
        CREATE TABLE op2_member (
            series_id INTEGER NOT NULL, member_key TEXT NOT NULL, name TEXT NOT NULL
        );
        CREATE TABLE op2_period (
            series_id INTEGER, period_no INTEGER, period_key TEXT,
            start_at TEXT, end_at TEXT, status TEXT
        );
        CREATE TABLE op2_mix_item (
            series_id INTEGER, item_no INTEGER, role TEXT, dimension TEXT, label TEXT, basis TEXT
        );
        CREATE TABLE op2_mix (
            series_id INTEGER, period_no INTEGER, item_no INTEGER,
            quantity INTEGER, share REAL, stores INTEGER, base_count INTEGER
        );
    """)
    rev = "a" * 32
    for rid, kind, fname, kpi_name in (
        (1, "order_mix", ORDER_REPORT, "留存大定"),
        (2, "lock_mix", LOCK_REPORT, "交车锁单"),
    ):
        conn.execute("INSERT INTO op2_head VALUES (?, ?)", (kind, rid))
        conn.execute(
            "INSERT INTO op2_current VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, fname, rid, rev, "2026-04-10T00:00:00", "2026-04-10T01:00:00", 2, 6, 12),
        )
        for offset, (name, brand, model, scale) in enumerate((
            ("享界 S9 2026款", "享界", "S9 2026款", 1),
            ("享界 S9T 2026款", "享界", "S9T 2026款", 2),
        )):
            sid = rid * 100 + offset
            conn.execute(
                "INSERT INTO op2_series VALUES (?, ?, ?, 'generation', ?, ?, ?, 0, NULL, 'month', ?)",
                (sid, rid, name, name, brand, model, offset),
            )
            # Include a gap month (2026-02 missing) and aggregate rows ('total', 'last28')
            for pno, pkey, start, end in (
                (1, "2026-01", "2026-01-01 00:00:00", "2026-02-01 00:00:00"),
                (2, "2026-03", "2026-03-01 00:00:00", "2026-04-01 00:00:00"),
                (3, "total", "2026-01-01 00:00:00", "2026-04-01 00:00:00"),
                (4, "last28", "2026-03-04 00:00:00", "2026-04-01 00:00:00"),
            ):
                conn.execute("INSERT INTO op2_period VALUES (?, ?, ?, ?, ?, 'observed')", (sid, pno, pkey, start, end))
            items = [
                (1, "kpi", kpi_name, ""),
                (2, "option", "外观", "曜石黑"),
                (3, "option", "版本", "Max"),
                (4, "option", "版本", "Ultra"),
                (5, "option", "动力", "增程"),
                (6, "option", "动力", "纯电"),
            ]
            for ino, role, dim, lbl in items:
                conn.execute("INSERT INTO op2_mix_item VALUES (?, ?, ?, ?, ?, NULL)", (sid, ino, role, dim, lbl))
            # Month 1 (2026-01) and Month 2 (2026-03)
            for pno, base in ((1, 100 * scale), (2, 200 * scale)):
                conn.execute("INSERT INTO op2_mix VALUES (?, ?, 1, ?, NULL, NULL, NULL)", (sid, pno, base))
                conn.execute("INSERT INTO op2_mix VALUES (?, ?, 2, ?, 1.0, NULL, ?)", (sid, pno, base, base))
                conn.execute("INSERT INTO op2_mix VALUES (?, ?, 3, ?, 0.6, NULL, ?)", (sid, pno, int(base * 0.6), base))
                conn.execute("INSERT INTO op2_mix VALUES (?, ?, 4, ?, 0.4, NULL, ?)", (sid, pno, int(base * 0.4), base))
                conn.execute("INSERT INTO op2_mix VALUES (?, ?, 5, ?, 0.7, NULL, ?)", (sid, pno, int(base * 0.7), base))
                conn.execute("INSERT INTO op2_mix VALUES (?, ?, 6, ?, 0.3, NULL, ?)", (sid, pno, int(base * 0.3), base))
            # Aggregate total row should be excluded
            conn.execute("INSERT INTO op2_mix VALUES (?, 3, 1, 99999, NULL, NULL, NULL)", (sid,))
        # Add an explicit combined row with op2_member links
        csid = rid * 100 + 9
        conn.execute(
            "INSERT INTO op2_series VALUES (?, ?, ?, 'combined', ?, ?, ?, 0, NULL, 'month', 9)",
            (csid, rid, "享界 X4 2026款", "享界 X4 2026款", "享界", "X4 2026款"),
        )
        conn.execute("INSERT INTO op2_member VALUES (?, ?, ?)", (csid, "gen:享界 S9 2026款", "享界 S9 2026款"))
        conn.execute("INSERT INTO op2_member VALUES (?, ?, ?)", (csid, "gen:享界 S9T 2026款", "享界 S9T 2026款"))
        for pno, pkey, start, end in (
            (1, "2026-01", "2026-01-01 00:00:00", "2026-02-01 00:00:00"),
            (2, "2026-03", "2026-03-01 00:00:00", "2026-04-01 00:00:00"),
        ):
            conn.execute("INSERT INTO op2_period VALUES (?, ?, ?, ?, ?, 'observed')", (csid, pno, pkey, start, end))
        for ino, role, dim, lbl in (
            (1, "kpi", kpi_name, ""),
            (2, "option", "版本", "Max"),
            (3, "option", "版本", "Ultra"),
            (4, "option", "动力", "增程"),
            (5, "option", "动力", "纯电"),
        ):
            conn.execute("INSERT INTO op2_mix_item VALUES (?, ?, ?, ?, ?, NULL)", (csid, ino, role, dim, lbl))
        for pno, base in ((1, 300), (2, 600)):
            conn.execute("INSERT INTO op2_mix VALUES (?, ?, 1, ?, NULL, NULL, NULL)", (csid, pno, base))
            conn.execute("INSERT INTO op2_mix VALUES (?, ?, 2, ?, 0.6, NULL, ?)", (csid, pno, int(base * 0.6), base))
            conn.execute("INSERT INTO op2_mix VALUES (?, ?, 3, ?, 0.4, NULL, ?)", (csid, pno, int(base * 0.4), base))
            conn.execute("INSERT INTO op2_mix VALUES (?, ?, 4, ?, 0.7, NULL, ?)", (csid, pno, int(base * 0.7), base))
            conn.execute("INSERT INTO op2_mix VALUES (?, ?, 5, ?, 0.3, NULL, ?)", (csid, pno, int(base * 0.3), base))
    conn.commit()
    conn.close()


class TestOrderTrend(unittest.TestCase):
    def test_direct_and_member_aggregation_and_gap_filling(self):
        with TemporaryDirectory() as tmp:
            source_dir = Path(tmp) / "data" / "input"
            source_dir.mkdir(parents=True)
            db_path = Path(tmp) / "custom_order.sqlite3"
            _build_contract_db(db_path)
            with patch.dict(os.environ, {"ORDER_PREPROCESS_DB": str(db_path)}):
                direct = read_order_trend(source_dir, "享界 S9 2026款")
                self.assertFalse(direct["is_combined"])
                self.assertEqual(direct["dimensions"], ["版本", "动力", "外观"])
                self.assertEqual(direct["default_dimension"], "版本")
                self.assertEqual(direct["orders_default_dimension"], "版本")
                self.assertEqual(direct["locks_default_dimension"], "动力")
                self.assertNotIn("代际", direct["orders_dimensions"])
                om = direct["orders"]["month"]
                self.assertEqual(om["periods"], ["2026-01", "2026-02", "2026-03"])
                self.assertEqual(om["totals"], [100, 0, 200])
                max_series = next(s for s in om["by_dimension"]["版本"] if s["name"] == "Max")
                self.assertEqual(max_series["values"], [0.6, 0.0, 0.6])
                self.assertEqual(direct["locks"]["month"]["totals"], [100, 0, 200])

                # Summary parent absent from DB aggregates member generations and defaults orders to 代际, locks to 动力.
                agg = read_order_trend(source_dir, "享界 S9&S9T 汇总", members=["享界 S9 2026款", "享界 S9T 2026款"])
                self.assertTrue(agg["is_combined"])
                self.assertEqual(agg["orders_default_dimension"], "代际")
                self.assertEqual(agg["locks_default_dimension"], "动力")
                self.assertEqual(agg["orders_dimensions"][0], "代际")
                self.assertEqual(agg["orders"]["month"]["periods"], ["2026-01", "2026-02", "2026-03"])
                self.assertEqual(agg["orders"]["month"]["totals"], [300, 0, 600])
                gen_dim = agg["orders"]["month"]["by_dimension"]["代际"]
                s9 = next(s for s in gen_dim if s["name"] == "享界 S9 2026款")
                s9t = next(s for s in gen_dim if s["name"] == "享界 S9T 2026款")
                self.assertAlmostEqual(s9["values"][0], 1 / 3, places=4)
                self.assertAlmostEqual(s9t["values"][2], 2 / 3, places=4)
                ev_series = next(s for s in agg["locks"]["month"]["by_dimension"]["动力"] if s["name"] == "纯电")
                self.assertAlmostEqual(ev_series["values"][0], 0.3, places=4)
                self.assertAlmostEqual(ev_series["values"][2], 0.3, places=4)

                # Explicit scope='combined' row with op2_member links also builds 代际 breakdown from member series.
                combined = read_order_trend(source_dir, "享界 X4 2026款")
                self.assertTrue(combined["is_combined"])
                self.assertEqual(combined["orders_default_dimension"], "代际")
                self.assertEqual(combined["locks_default_dimension"], "动力")
                c_gen_dim = combined["orders"]["month"]["by_dimension"]["代际"]
                c_s9 = next(s for s in c_gen_dim if s["name"] == "享界 S9 2026款")
                c_s9t = next(s for s in c_gen_dim if s["name"] == "享界 S9T 2026款")
                self.assertAlmostEqual(c_s9["values"][0], 1 / 3, places=4)
                self.assertAlmostEqual(c_s9t["values"][0], 2 / 3, places=4)

    def test_stage_and_shared_annotations_loading(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = root / "shared" / "订单汇总"
            source_dir.mkdir(parents=True)
            db_path = root / "order.sqlite3"
            _build_contract_db(db_path)

            campaigns_db = root / "campaigns.sqlite3"
            c_conn = sqlite3.connect(campaigns_db)
            try:
                c_conn.executescript("""
                    CREATE TABLE draft (id INTEGER PRIMARY KEY, published_revision INTEGER);
                    CREATE TABLE publications (revision INTEGER PRIMARY KEY, data TEXT);
                """)
                payload = {
                    "sheets": [{
                        "name": "阶段汇总",
                        "rows": [
                            ["代际名", "二级代际名", "小订开始日期", "开始大定日期", "首销结束日期"],
                            ["享界 S9 2026款", None, "2026-01-05", "2026-01-20 18:00:00", "2026-02-28"],
                            ["问界 M9 2025款", None, "2025-03-01", "2025-03-20", "2025-04-30"],
                        ],
                    }]
                }
                c_conn.execute("INSERT INTO draft VALUES (1, 3)")
                c_conn.execute("INSERT INTO publications VALUES (3, ?)", (json.dumps(payload, ensure_ascii=False),))
                c_conn.commit()
            finally:
                c_conn.close()

            ann_db = root / "annotations.sqlite3"
            a_conn = sqlite3.connect(ann_db)
            try:
                a_conn.execute("""
                    CREATE TABLE annotations (
                        id TEXT PRIMARY KEY, date TEXT NOT NULL, subject TEXT NOT NULL,
                        text TEXT NOT NULL, created_at TEXT NOT NULL
                    )
                """)
                a_conn.executemany(
                    "INSERT INTO annotations VALUES (?, ?, ?, ?, ?)",
                    [
                        ("a1", "2026-01-10", "*", "全局政策发布", "2026-01-10T00:00:00"),
                        ("a2", "2026-02-01", _subject_id("享界", "brand"), "享界权益调整", "2026-02-01T00:00:00"),
                        ("a3", "2026-03-05", _subject_id("享界 S9 2026款", "generation"), "S9增配版上市", "2026-03-05T00:00:00"),
                        ("a4", "2026-03-08", _subject_id("问界 M9 2025款", "generation"), "无关车型批注", "2026-03-08T00:00:00"),
                    ],
                )
                a_conn.commit()
            finally:
                a_conn.close()

            with patch.dict(os.environ, {
                "ORDER_PREPROCESS_DB": str(db_path),
                "VEHICLE_CONFIG_CAMPAIGN_DB": str(campaigns_db),
                "ORDERIQ_ANNOTATIONS_DB": str(ann_db),
            }):
                result = read_order_trend(source_dir, "享界 S9 2026款")
                self.assertEqual(
                    result["stage_annotations"],
                    [
                        {"date": "2026-01-05", "text": "享界 S9 2026款 小订开始", "source": "stage"},
                        {"date": "2026-01-20", "text": "享界 S9 2026款 大定开始", "source": "stage"},
                        {"date": "2026-02-28", "text": "享界 S9 2026款 首销结束", "source": "stage"},
                    ],
                )
                self.assertEqual(
                    [item["text"] for item in result["annotations"]],
                    ["全局政策发布", "享界权益调整", "S9增配版上市"],
                )

    def test_http_endpoint_order_trend(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "order.sqlite3"
            _build_contract_db(db_path)
            sales_path = root / "sales.json"
            sales_path.write_text('{"products":[],"sales":[],"model_sales":[],"meta":{}}', encoding="utf-8")
            store = SOPStore(root / "sop.db", sales_path)
            try:
                with patch.dict(os.environ, {"ORDER_PREPROCESS_DB": str(db_path)}):
                    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), None)
                    port = httpd.server_address[1]
                    httpd.RequestHandlerClass = server.make_handler(store, Path(server.ROOT) / "web", port)
                    thread = Thread(target=httpd.serve_forever, daemon=True)
                    thread.start()
                    try:
                        conn = HTTPConnection("127.0.0.1", port, timeout=10)
                        conn.request("GET", "/api/order-trend?generation=%E4%BA%AB%E7%95%8C%20S9%202026%E6%AC%BE",
                                     headers={"Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        body = json.loads(resp.read())
                        conn.close()
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(body["orders"]["month"]["totals"], [100, 0, 200])
                        self.assertEqual(body["locks"]["month"]["totals"], [100, 0, 200])
                    finally:
                        httpd.shutdown()
                        httpd.server_close()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
