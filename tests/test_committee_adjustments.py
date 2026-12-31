"""Compare frozen decisions to receipts, never to lock orders or corrected plans."""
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
                            for pid, value in (("M", 10000), ("N", 900))]}
        self.source.write_text(json.dumps(self.data), encoding="utf-8")
        self.now = datetime(2026, 10, 1, 10, tzinfo=TZ)
        self.store = SOPStore(root / "test.sqlite3", self.source, lambda: self.now)
        self.addCleanup(self.store.close)

    def edit(self, pid, value):
        row = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?",
                                    (pid, self.target)).fetchone()
        return {"product_id": pid, "month": self.target, "revision": row[0] if row else 0,
                "sop": value}

    def decide(self, day, number, level=3, period="2026-10", **values):
        state = self.store.state()
        view = state["generation_view"]
        decision = {"level": level, "meeting_no": number, "period": period, "scope": "models",
                    "model_keys": [f"A|{pid} 2026款" for pid in values], "start_month": self.target,
                    "end_month": self.target, "base_revision": state["committee"]["base_revision"]}
        if day:
            decision["meeting_date"] = f"{period}-{day:02}"
        result = self.store.save_grid_batch({"owner": "test", "request_id": str(uuid4()),
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "changes": [self.edit(pid, value) for pid, value in values.items()], "committee": decision})
        return result["committee"]["id"]

    def settle(self, status="settled"):
        self.now = datetime(2026, 12, 1, 12, tzinfo=TZ)
        self.store.save_receipts({"scope": "model", "owner": "test", "changes": [
            {"model_key": f"A|{pid} 2026款", "month": self.target, "quantity": quantity,
             "revision": 0, "status": status} for pid, quantity in (("M", 12000), ("N", 0))]})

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
            self.decide(day, 1, level=5-day, M=value)
        self.store.save_plans({"owner": "test", "changes": [dict(self.edit("M", 77), forecast=None)]})
        self.store.manual_snapshot("later")
        self.settle()
        report = self.report()
        row, = report["series"]
        self.assertEqual((row["initial"], row["final"], row["receipt"], row["net"]), (10000, 12500, 12000, 1500))
        self.assertEqual([s["level"] for s in report["summary"]], [3, 2, 1])
        self.assertEqual([s.get("gain") for s in row["steps"]], [None, 1000, -500, 1000])
        self.assertEqual([s.get("delta") for s in row["steps"]], [None, 1000, 2500, -1000])
        self.assertEqual(row["counts"], dict(up=2, down=1, returned=0, reversal=1, unchanged=0))
        self.assertEqual([s["gain"] for s in report["summary"]], [1000, -500, 1000])

    def test_level3_brands_stay_separate_in_adjustments_report(self):
        self.now = self.now.replace(day=25)
        self.data["products"].append({"id": "P", "brand": "B", "model": "P", "generation": "B P 2026款", "version": "V"})
        self.source.write_text(json.dumps(self.data), encoding="utf-8")
        self.store.state()
        self.decide(5, 1, level=3, M=10000)
        state = self.store.state()
        view = state["generation_view"]
        self.store.save_grid_batch({"owner": "test", "request_id": str(uuid4()),
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "changes": [self.edit("P", 2000)],
            "committee": {"level": 3, "meeting_no": 1, "period": "2026-10", "meeting_date": "2026-10-06",
                          "scope": "models", "model_keys": ["B|P 2026款"], "start_month": self.target,
                          "end_month": self.target, "base_revision": state["committee"]["base_revision"]}})
        rows = {row["model_key"]: row for row in self.report()["series"]}
        step_a = rows["A|M 2026款"]["steps"][0]
        step_b = rows["B|P 2026款"]["steps"][0]
        self.assertEqual((step_a["brand"], step_a["label"]), ("A", "2026-10 · A三级计委 · 第 1 次"))
        self.assertEqual((step_b["brand"], step_b["label"]), ("B", "2026-10 · B三级计委 · 第 1 次"))
        self.assertEqual(rows["A|M 2026款"]["issues"], [])
        self.assertEqual(rows["B|P 2026款"]["issues"], [])

    def test_previous_month_final_and_extra_meeting_are_kept(self):
        self.now = self.now.replace(day=25)
        self.decide(28, 1, level=1, period="2026-09", M=9000)
        self.decide(5, 1, level=3, M=10000)
        self.decide(12, 1, level=2, M=11000)
        self.decide(14, 2, level=2, M=12000)
        self.decide(22, 1, level=1, M=11500)
        self.settle()
        row, = self.report()["series"]
        steps = [s for s in row["steps"] if s.get("level")]
        self.assertEqual([s["level"] for s in steps], [1, 3, 2, 2, 1])
        self.assertEqual(steps[1]["before"], 9000)
        self.assertEqual([s["gain"] for s in steps[1:]], [1000, 1000, 1000, -500])
        self.assertEqual(row["net"], 2500)

    def test_no_snapshot_split_meeting_zero_and_paired_sample(self):
        self.now = self.now.replace(day=10)
        with patch.object(self.store, "ensure_daily_snapshots"):
            self.decide(2, 1, M=10000, N=0)
            self.decide(3, 2, M=11000)
            self.decide(3, 2, M=11000, N=100)
            self.decide(4, 3, M=10000)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 0)
        self.settle()
        report = self.report()
        second, first = report["series"]
        self.assertEqual((second["receipt"], second["initial"], second["net"]), (0, 0, -100))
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
        self.settle()
        report = self.report()
        row, = report["series"]
        self.assertIsNone(row["net"])
        self.assertEqual([s["issue"] for s in row["issues"]], ["同场确认量冲突"])
        self.assertEqual([r["plan"] for r in row["issues"][0]["records"]], [0, 50])
        same_day = [(s["day"], s["level"], s["plan"], s.get("delta")) for s in row["steps"] if s.get("day") == "2026-10-04"]
        self.assertEqual(same_day, [("2026-10-04", 3, 80, -10), ("2026-10-04", 2, 70, -10)])

    def test_missing_day_and_date_correction_as_known_then(self):
        self.now = self.now.replace(day=10)
        first = self.decide(None, 1, M=10000)
        self.decide(5, 2, M=11000)
        self.now = self.now.replace(day=20)
        save_meeting_date(self.store, {"id": first, "date_revision": 0, "meeting_date": "2026-10-01", "owner": "test"})
        self.now = self.now.replace(day=15)
        earlier, = adjustment_report(self.store)["series"]
        self.assertEqual(earlier["issues"], [])
        self.assertEqual([(s["day"], s["plan"], s["flags"]) for s in earlier["steps"]],
                         [("2026-10-05", 11000, ["补录"]), ("2026-10-10", 10000, ["按录入日"])])
        self.settle()
        current, = self.report()["series"]
        self.assertEqual(current["net"], 1000)
        self.assertEqual(current["steps"][0]["day"], "2026-10-01")
        self.assertNotIn("按录入日", current["steps"][0]["flags"])
        self.assertEqual(current["steps"][0]["records"][0]["recorded_at"][:10], "2026-10-10")

    def test_weekly_matching_skips_receipts_and_keeps_real_plans(self):
        self.now = self.now.replace(day=5)
        original = self.decide(5, 1, M=10000)
        self.now = datetime(2026, 12, 2, 10, tzinfo=TZ)
        view = self.store.state()["generation_view"]
        self.store.save_grid_batch({"owner": "test", "request_id": str(uuid4()),
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "historical_receipt_correction": "2026-12", "changes": [self.edit("M", 12000), self.edit("N", 0)]})
        later = self.decide(2, 1, period="2026-12", M=12000, N=0)
        self.now = datetime(2026, 12, 7, tzinfo=TZ)
        report = self.store.annual_matching("2026")
        week = next(w for w in report["weeks"] if w["business_date"] == "2026-12-06")
        self.assertEqual(week["plans"][10], 10000)
        self.assertEqual(week["confirmed_counts"][10], 1)
        self.assertEqual(week["decision_ids"][10], [original])
        self.assertNotIn(str(later), report["decisions"])
        self.assertEqual(report["rows"][-1]["actuals"][10], 12000)
        single = self.store.annual_matching("2026", brand="A", model="N 2026款")
        self.assertIsNone(next(w for w in single["weeks"] if w["business_date"] == "2026-12-06")["plans"][10])
        self.assertEqual(single["rows"][-1]["actuals"][10], 0)

        # Legacy freezes need receipt evidence from before the meeting was saved.
        from sop.committee import _receipt_backed_cells
        detail = self.store.get_committee_decision(later)
        for plan in detail["plans"]:
            plan.pop("actual_receipt", None)
            plan.pop("reason", None)
        self.assertEqual(_receipt_backed_cells(self.store, detail, detail["decision"]["recorded_at"]),
                         {("A|M 2026款", self.target), ("A|N 2026款", self.target)})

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
        self.assertEqual(row["final"], 10000)
        self.assertEqual(row["receipt"], 12000)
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

    def test_blank_and_post_month_records_do_not_break_valid_chain(self):
        self.now = self.now.replace(day=5)
        self.decide(5, 1, M=10000)
        self.now = self.now.replace(day=10)
        self.decide(10, 2, M=None)
        self.now = self.now.replace(day=15)
        self.decide(15, 3, M=11500)
        self.now = datetime(2026, 12, 2, 10, tzinfo=TZ)
        view = self.store.state()["generation_view"]
        self.store.save_grid_batch({"owner": "test", "request_id": str(uuid4()), "reason": "按实际入库量修正",
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "historical_receipt_correction": "2026-12", "changes": [self.edit("M", 12000)]})
        self.decide(2, 1, period="2026-12", M=12000)
        row, = self.report()["series"]
        self.assertEqual([(s["day"], s["plan"]) for s in row["steps"]],
                         [("2026-10-05", 10000), ("2026-10-15", 11500)])
        self.assertEqual(row["net"], 1500)
        self.assertEqual(len(row["issues"]), 1)
        self.assertIn("入库量修正", row["issues"][0]["issue"])

    def test_partial_version_committee_plan_is_accepted(self):
        self.data["products"].append(
            {"id": "M2", "brand": "A", "model": "M", "version": "Max", "generation": "A M 2026款"})
        self.source.write_text(json.dumps(self.data), encoding="utf-8")
        self.store.state()
        self.now = self.now.replace(day=5)
        self.decide(5, 1, M=10000)
        self.settle()
        row, = self.report()["series"]
        self.assertEqual((row["initial"], row["final"], row["issues"]), (10000, 10000, []))

    def test_generation_label_change_still_matches_confirmed_receipt(self):
        self.now = self.now.replace(day=5)
        self.decide(5, 1, M=10000)
        self.now = self.now.replace(day=15)
        self.decide(15, 2, M=11500)
        # Rename model through catalog API after decisions were frozen.
        product = next(p for p in self.store.list_products()["items"] if p["id"] == "M")
        self.store.save_products(
            {"owner": "test", "changes": [{"id": "M", "revision": product["revision"], "model": "M改款 2026款"}]},
            can_manage_models=True,
        )
        self.now = datetime(2026, 12, 1, 12, tzinfo=TZ)
        self.store.save_receipts({"owner": "test", "changes": [
            {"product_id": "M", "month": self.target, "quantity": 12000, "revision": 0, "status": "settled"}]})
        row, = self.report()["series"]
        self.assertEqual((row["model_key"], row["receipt"], row["status"], row["net"]),
                         ("A|M改款 2026款", 12000, "已结算", 1500))

    def test_unfinished_month_and_missing_model_total(self):
        self.now = self.now.replace(day=10)
        self.decide(1, 1, M=100)
        self.decide(5, 2, M=120)
        report = self.report(month=11)
        self.assertEqual(report["summary"], [])
        row, = report["series"]
        self.assertEqual(row["steps"][1]["delta"], 20)
        self.assertIsNone(row["receipt"])
        self.assertIsNone(row["net"])
        row, = self.report()["series"]
        self.assertIsNone(row["receipt"])
        self.assertIn("缺失", row["status"])
        self.settle("pending")
        pending = self.report()
        self.assertIsNone(pending["series"][0]["receipt"])
        self.assertEqual(pending["series"][0]["status"], "入库待确认")
        self.assertEqual(pending["summary"], [])

    def test_version_receipt_equal_error_and_unchanged_plan(self):
        self.now = self.now.replace(day=10)
        self.decide(1, 1, M=11000)
        self.decide(4, 1, level=2, M=13000)
        self.decide(8, 1, level=1, M=13000)
        self.now = datetime(2026, 12, 1, 12, tzinfo=TZ)
        self.store.save_receipts({"owner": "test", "changes": [
            {"product_id": "M", "month": self.target, "quantity": 12000, "revision": 0, "status": "corrected"}]})
        report = self.report()
        row, = report["series"]
        self.assertEqual((row["receipt"], row["status"]), (12000, "已结算"))
        self.assertEqual([(s["delta"], s["gain"]) for s in row["steps"][-2:]], [(2000, 0), (0, 0)])
        self.assertEqual([r["unchanged"] for r in report["summary"]], [0, 1])

    def test_unfilled_blank_does_not_conflict_with_filled_quantity_in_same_meeting(self):
        self.now = self.now.replace(day=10)
        # Blank before filled (ordinary confirmations, no backfill flag).
        d1 = self.decide(2, 1, M=None)
        d2 = self.decide(2, 1, M=250)
        # Filled before blank in a separate meeting.
        d3 = self.decide(3, 2, M=250)
        d4 = self.decide(3, 2, M=None)
        # Explicit 0 vs 250 must still conflict.
        self.decide(4, 3, M=0)
        self.decide(4, 3, M=250)
        # Blank plus two distinct filled values ignores the blank but keeps the conflict.
        d7 = self.decide(5, 4, M=None)
        self.decide(5, 4, M=100)
        self.decide(5, 4, M=250)

        for did, blank_id, filled_id in ((d1, d1, d2), (d3, d4, d3)):
            rows = {r["decision_id"]: r for r in self.store.get_committee_decision(did)["batch_amounts"]}
            self.assertTrue(rows[blank_id].get("supplemented"))
            self.assertFalse(rows[filled_id].get("supplemented"))
        rows_4 = {r["decision_id"]: r for r in self.store.get_committee_decision(d7)["batch_amounts"]}
        self.assertTrue(rows_4[d7].get("supplemented"))

        report = self.report()
        row, = report["series"]
        self.assertEqual([(s["meeting_no"], s["plan"]) for s in row["steps"]], [(1, 250), (2, 250)])
        self.assertEqual([(s["meeting_no"], s["issue"]) for s in row["issues"]],
                         [(3, "同场确认量冲突"), (4, "同场确认量冲突")])
