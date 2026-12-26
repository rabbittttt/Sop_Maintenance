"""Regression tests for Friday weekly reconciliation input invalidation."""
from datetime import datetime, timedelta
import json
import unittest

from sop import demand
from sop.reconcile import Reconciliation
from sop.store import TZ
from tests import test_committee_decisions as plans


class WeeklyReconcileLinkageTest(unittest.TestCase):
    def setUp(self):
        self.f = plans.CommitteeDecisionsTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.store
        self.service = Reconciliation(self.store, self.f.root)
        self.f.now = datetime(2026, 11, 20, 15, 0, tzinfo=TZ)
        # Seed a 问界 model alongside the fixture models so all-brand edits are tested.
        self.store.save_products({
            "owner": "管理员",
            "changes": [{
                "brand": "问界", "model": "M9 2026款", "version": "Max",
                "active": True, "plan_level": "version",
            }],
        }, can_manage_models=True)
        self.m9_id = next(
            p["id"] for p in self.store._catalog_items()
            if p["brand"] == "问界" and p["model"] == "M9 2026款"
        )
        self.store.save_plans({
            "owner": "计划员",
            "changes": [{"product_id": self.m9_id, "month": self.f.target, "sop": 100, "forecast": 120, "revision": 0}],
        })
        self.service.ensure_weekly()

    def _archive_count(self):
        return self.store.db.execute("SELECT COUNT(*) FROM reconcile_weekly_archive").fetchone()[0]

    def _m9_sop_values(self, report):
        return [
            r["quantity"] for r in report["records"]
            if r["metric"] == "sop_plan" and "M9" in r["model"] and r["period"] == self.f.target
        ]

    def _m9_forecast_values(self, report):
        return [
            r["quantity"] for r in report["records"]
            if r["metric"] == "rep_forecast" and "M9" in r["model"] and r["period"] == self.f.target
        ]

    def test_monday_to_friday_before_cutoff_stays_frozen_on_all_inputs(self):
        frozen = self.service.weekly("latest")
        home_frozen = self.service.weekly_home()
        archives_before = self._archive_count()

        # Advance to next Monday (due == False).
        self.f.now = datetime(2026, 11, 23, 10, 0, tzinfo=TZ)
        rev = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?",
                                    (self.m9_id, self.f.target)).fetchone()[0]
        self.store.save_plans({
            "owner": "问界代表",
            "changes": [{"product_id": self.m9_id, "month": self.f.target, "sop": 999, "forecast": 888, "revision": rev}],
        })
        demand_key = demand.model_key("问界", "M9 2026款")
        self.store.db.execute("INSERT INTO demand_plans VALUES (?,?,?,?,?,?,?,?)",
                              (demand_key, "问界", "M9 2026款", self.f.target, 777, 1, "导入", "2026-11-23 10:00:00"))
        self.service.ensure_weekly()
        self.assertEqual(self.service.weekly("latest"), frozen)
        self.assertEqual(self.service.weekly_home()["week_of"], home_frozen["week_of"])
        self.assertEqual(self._archive_count(), archives_before)

    def test_friday_window_refreshes_for_wenjie_forecast_demand_workspace_receipt_catalog_and_sales(self):
        # 1. Idempotent when nothing changes.
        archives = self._archive_count()
        self.service.ensure_weekly()
        self.assertEqual(self._archive_count(), archives)

        # 2. 问界 SOP edit.
        self.f.now += timedelta(minutes=1)
        rev = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?",
                                    (self.m9_id, self.f.target)).fetchone()[0]
        self.store.save_plans({
            "owner": "问界代表",
            "changes": [{"product_id": self.m9_id, "month": self.f.target, "sop": 240, "forecast": 120, "revision": rev}],
        })
        self.service.ensure_weekly()
        self.assertIn(240, self._m9_sop_values(self.service.weekly("latest")))
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 3. Forecast-only edit (sop unchanged).
        self.f.now += timedelta(minutes=1)
        rev = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?",
                                    (self.m9_id, self.f.target)).fetchone()[0]
        self.store.save_plans({
            "owner": "问界代表",
            "changes": [{"product_id": self.m9_id, "month": self.f.target, "sop": 240, "forecast": 360, "revision": rev}],
        })
        self.service.ensure_weekly()
        self.assertIn(360, self._m9_forecast_values(self.service.weekly("latest")))
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 4. Demand plan update.
        self.f.now += timedelta(minutes=1)
        demand_key = demand.model_key("享界", "S9 2026款")
        self.store.db.execute("INSERT INTO demand_plans VALUES (?,?,?,?,?,?,?,?)",
                              (demand_key, "享界", "S9 2026款", self.f.target, 321, 1, "导入", "2026-11-20 15:03:00"))
        self.service.ensure_weekly()
        self.assertIn(321, [r["quantity"] for r in self.service.weekly("latest")["records"]
                            if r["metric"] == "demand_plan"])
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 5. Workspace rule (alert threshold) update.
        self.f.now += timedelta(minutes=1)
        ws = self.service.detail("workspace")
        rules = {"metrics": dict(ws["metrics"]), "formulas": dict(ws["formulas"]),
                 "alert_thresholds": {"min_percent": 33}}
        self.service.update_rules("workspace", {
            "owner": "管理员", "revision": ws["revision"], **rules,
        })
        self.service.ensure_weekly()
        self.assertEqual(self.service.weekly("latest")["alert_thresholds"]["min_percent"], 33)
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 6. Receipt update.
        self.f.now += timedelta(minutes=1)
        self.store.save_receipts({
            "scope": "model", "owner": "入库员",
            "changes": [{"model_key": self.f.s9, "month": self.f.target, "quantity": 188, "revision": 0, "status": "settled"}],
        })
        self.service.ensure_weekly()
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 7. Catalog update (new model).
        self.f.now += timedelta(minutes=1)
        self.store.save_products({
            "owner": "管理员",
            "changes": [{"brand": "尚界", "model": "H5 2026款", "version": "Max", "active": True}],
        }, can_manage_models=True)
        self.service.ensure_weekly()
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 8. Sales refresh version bump.
        self.f.now += timedelta(minutes=1)
        data = json.loads(self.store.sales_path.read_text(encoding="utf-8"))
        data.setdefault("meta", {})["as_of"] = "2026-11-20"
        self.store.sales_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.store.record_sales()
        self.service.ensure_weekly()
        archives += 1
        self.assertEqual(self._archive_count(), archives)

        # 9. Calling ensure_weekly() again without mutations is strictly a no-op.
        self.service.ensure_weekly()
        self.assertEqual(self._archive_count(), archives)


if __name__ == "__main__":
    unittest.main()
