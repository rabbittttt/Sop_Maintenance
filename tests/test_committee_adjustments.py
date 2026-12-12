"""Demand deviations use frozen decisions, never displayed plans or inbound actuals."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from sop.committee import save_meeting_date
from sop.committee_adjustments import _ledger, adjustment_report
from sop.store import SOPStore, TZ
from tests import write_rules


class AdjustmentTest(unittest.TestCase):
    target = "2026-11"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        rules = root / "rules.sqlite3"
        write_rules(rules, {})
        env = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(rules)})
        env.start()
        self.addCleanup(env.stop)
        self.source = root / "sales.json"
        self.data = {"meta": {}, "products": [
            {"id": pid, "brand": "A", "model": pid, "version": "Pro", "generation": f"A {pid} 2026款"}
            for pid in ("M", "N")],
            "sales": [{"product_id": "M", "month": self.target, "metric": "locked_orders", "value": 1}],
            "model_sales": [{"generation": f"A {pid} 2026款", "month": self.target,
                             "metric": "locked_orders", "value": value, "complete": True}
                            for pid, value in (("M", 12000), ("N", 0))]}
        self.source.write_text(json.dumps(self.data), encoding="utf-8")
        self.now = datetime(2026, 10, 1, 10, tzinfo=TZ)
        self.store = SOPStore(root / "test.sqlite3", self.source, lambda: self.now)
        self.addCleanup(self.store.close)

    def edit(self, pid, value):
        row = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?",
                                    (pid, self.target)).fetchone()
        return {"product_id": pid, "month": self.target, "revision": row[0] if row else 0,
                "sop": value}

    def decide(self, day, number, level=3, **values):
        state = self.store.state()
        view = state["generation_view"]
        decision = {"level": level, "meeting_no": number, "period": "2026-10", "scope": "models",
                    "model_keys": [f"A|{pid} 2026款" for pid in values], "start_month": self.target,
                    "end_month": self.target, "base_revision": state["committee"]["base_revision"]}
        if day:
            decision["meeting_date"] = f"2026-10-{day:02}"
        result = self.store.save_grid_batch({"owner": "test", "request_id": str(uuid4()),
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "changes": [self.edit(pid, value) for pid, value in values.items()], "committee": decision})
        return result["committee"]["id"]

    def report(self, month=12):
        self.now = datetime(2026, month, 20, 12, tzinfo=TZ)
        before = self.store.db.total_changes
        report = adjustment_report(self.store)
        self.assertEqual(self.store.db.total_changes, before)
        return report

    def test_frozen_baseline_and_three_contributions(self):
        self.store.save_plans({"owner": "test", "changes": [dict(self.edit("M", 10000), forecast=None)]})
        self.store.manual_snapshot("before")
        for day, value in enumerate((11000, 13500, 12500), 2):
            self.now = self.now.replace(day=day)
            self.decide(day, day - 1, M=value)
        self.store.save_plans({"owner": "test", "changes": [dict(self.edit("M", 77), forecast=None)]})
        self.store.manual_snapshot("later")
        report = self.report()
        row, = report["series"]
        self.assertEqual((row["initial"], row["final"], row["locked"], row["net"]), (10000, 12500, 12000, 1500))
        self.assertEqual([s.get("gain") for s in row["steps"]], [None, 1000, -500, 1000])
        self.assertEqual([s.get("delta") for s in row["steps"]], [None, 1000, 2500, -1000])
        self.assertEqual(row["counts"], dict(up=2, down=1, returned=0, reversal=1, unchanged=0))
        self.assertEqual([s["gain"] for s in report["summary"]], [1000, -500, 1000])

    def test_no_snapshot_split_meeting_zero_and_paired_sample(self):
        self.now = self.now.replace(day=10)
        with patch.object(self.store, "ensure_daily_snapshots"):
            self.decide(2, 1, M=10000, N=0)
            self.decide(3, 2, M=11000)
            self.decide(3, 2, M=11000, N=100)
            self.decide(4, 3, M=10000)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 0)
        report = self.report()
        second, first = report["series"]
        self.assertEqual((second["locked"], second["initial"], second["net"]), (0, 0, -100))
        self.assertEqual(len(first["steps"]), 3)
        self.assertEqual(len(first["steps"][1]["records"]), 2)
        self.assertIsNone(first["steps"][0].get("gain"))
        self.assertIn("起点", first["steps"][0]["issue"])
        self.assertEqual(first["counts"]["returned"], 1)
        self.assertEqual(first["net"], 0)
        comparison = report["summary"][0]
        self.assertEqual((comparison["samples"], comparison["improved"], comparison["worsened"]), (2, 1, 1))
        self.assertEqual((comparison["before_error"], comparison["after_error"], comparison["gain"]), (2000, 1100, 900))
        self.assertEqual(comparison["basis"], "含补录")

    def test_conflict_or_ambiguous_sequence_breaks_chain(self):
        self.now = self.now.replace(day=10)
        self.decide(1, 1, M=100)
        self.decide(2, 2, M=0)
        self.decide(2, 2, M=50)
        self.decide(3, 3, M=90)
        self.decide(4, 4, M=80)
        self.decide(4, 1, level=2, M=70)
        self.decide(5, 5, M=65)
        report = self.report()
        row, = report["series"]
        self.assertIsNone(row["net"])
        self.assertEqual(report["summary"], [])
        self.assertEqual([s["issue"] for s in row["issues"]], ["同场确认量冲突", "同日会议顺序不明", "同日会议顺序不明"])
        self.assertEqual([r["plan"] for r in row["issues"][0]["records"]], [0, 50])

    def test_missing_day_and_date_correction_as_known_then(self):
        self.now = self.now.replace(day=10)
        first = self.decide(None, 1, M=10000)
        self.decide(5, 2, M=11000)
        self.now = self.now.replace(day=20)
        save_meeting_date(self.store, {"id": first, "date_revision": 0, "meeting_date": "2026-10-01", "owner": "test"})
        self.now = self.now.replace(day=15)
        earlier, = adjustment_report(self.store)["series"]
        self.assertIn("缺少实际决议日期", earlier["issues"][0]["issue"])
        self.assertEqual(earlier["steps"][0]["plan"], 11000)
        current, = self.report()["series"]
        self.assertEqual(current["net"], 1000)
        self.assertEqual(current["steps"][0]["records"][0]["recorded_at"][:10], "2026-10-10")

    def test_receipt_correction_is_not_a_backfilled_decision(self):
        self.now = self.now.replace(day=5)
        self.decide(5, 1, M=10000)
        self.now = datetime(2026, 12, 2, 10, tzinfo=TZ)
        view = self.store.state()["generation_view"]
        self.store.save_grid_batch({"owner": "test", "request_id": str(uuid4()), "reason": "按实际入库量修正",
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "historical_receipt_correction": "2026-12", "changes": [self.edit("M", 12000)]})
        self.decide(10, 2, M=12000)
        row, = self.report()["series"]
        self.assertEqual(row["initial"], 10000)
        self.assertIsNone(row["net"])
        self.assertIn("入库量修正", row["issues"][0]["issue"])

        # A legacy freeze can have neither the new column nor the original edit reason.
        ledger = _ledger(self.store, self.now.isoformat())
        for decision, _ in ledger:
            payload = json.loads(decision["payload"])
            for plan in payload["plans"]:
                plan.pop("actual_receipt", None)
                plan.pop("reason", None)
            decision["payload"] = json.dumps(payload)
        with patch("sop.committee_adjustments._ledger", return_value=ledger):
            legacy, = self.report()["series"]
        self.assertEqual(legacy, row)

    def test_unfinished_month_and_missing_model_total(self):
        self.now = self.now.replace(day=10)
        self.decide(1, 1, M=100)
        self.decide(5, 2, M=120)
        report = self.report(month=11)
        self.assertEqual(report["summary"], [])
        row, = report["series"]
        self.assertEqual(row["steps"][1]["delta"], 20)
        self.assertIsNone(row["locked"])
        self.assertIsNone(row["net"])
        self.data["model_sales"] = []
        self.source.write_text(json.dumps(self.data), encoding="utf-8")
        row, = self.report()["series"]
        self.assertIsNone(row["locked"])
        self.assertIn("缺少", row["status"])
