import json
import tempfile
import unittest
from tests import write_rules
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from sop.reconcile import Reconciliation
from sop.store import ConflictError, SOPStore, TZ, ValidationError


class MonthEndTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = self.root / "rules.sqlite3"
        write_rules(config, {})
        env = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(config)})
        env.start()
        self.addCleanup(env.stop)
        self.now = datetime(2026, 12, 1, 0, tzinfo=TZ)
        self.path = self.root / "sales.json"
        self.sales = {"products":[{"id":"a", "brand":"A", "model":"M", "version":"Pro"}],
                      "sales":[{"product_id":"a", "month":m, "metric":"locked_orders", "value":v}
                               for m, v in (("2026-11", 12), ("2026-12", 50))]}
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        self.store = SOPStore(self.root / "sop.sqlite3", self.path, lambda: self.now)
        self.addCleanup(self.store.close)
        self.service = Reconciliation(self.store, self.root)

    def test_model_opening_survives_new_version_but_still_checks_frozen_completeness(self):
        self.now = datetime(2026, 12, 31, 20, tzinfo=TZ)
        self.store.save_plans({"owner":"测试", "changes":[
            {"product_id":"a", "month":month, "sop":100, "forecast":110, "revision":0}
            for month in ("2027-01", "2027-02")]})
        self.now = datetime(2027, 1, 8, 10, tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        self.store.save_products({"changes":[{"brand":"A", "model":"M", "version":"Max"}]})

        def model(report, month):
            return next(g for g in report["result"]["groups"]
                        if g["period"] == month and g["target_id"].startswith("model:"))

        current = model(self.service.detail("workspace"), "2027-01")
        self.assertEqual(current["opening"]["values"], {"sop_plan":100, "rep_forecast":110})
        self.assertEqual(current["plan_difficulty"]["plan"], 100)

        self.sales["model_sales"] = [{"generation":"A M", "brand":"A", "model":"M", "month":"2027-01",
                                      "metric":"locked_orders", "value":80, "as_of":"2027-01-31"}]
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        self.now = datetime(2027, 2, 1, 10, tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        self.service.ensure_monthly()
        draft = self.service.monthly("2027-01")
        closed = model(draft, "2027-01")
        self.assertEqual(closed["plan_difficulty"]["attainment"], 0.8)
        self.assertEqual(closed["calculated"]["rep_forecast_bias"], 30)
        self.assertFalse(any(i["type"] == "scope_mismatch" and i.get("group_key") == closed["key"]
                             for i in draft["result"]["issues"]))
        # February already contained the new version when it froze, but only Pro had a plan.
        february = model(self.service.detail("workspace"), "2027-02")
        self.assertEqual(february["opening"]["missing"]["sop_plan"], "冻结明细不完整")

    def test_monthly_bias_uses_prior_months_without_exporting_them(self):
        months = ["2027-01","2027-02","2027-03"]
        self.now = datetime(2026,12,31,20,tzinfo=TZ)
        self.store.save_plans({"owner":"测试", "changes":[
            {"product_id":"a", "month":m, "sop":100, "forecast":110, "revision":0} for m in months]})
        self.sales["sales"] = [{"product_id":"a","month":m,"metric":"locked_orders","value":100,
                                "as_of":end} for m,end in zip(months, ("2027-01-31","2027-02-28","2027-03-31"))]
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        self.now = datetime(2027,4,1,10,tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        self.service.ensure_monthly()
        draft = self.service.monthly("2027-03")
        self.assertEqual(draft["months"], ["2027-03"])
        self.assertEqual({row["period"] for row in draft["records"]}, {"2027-03"})
        self.assertEqual({g["period"] for g in draft["result"]["groups"]}, {"2027-03"})
        def trends(report):
            return [i for i in report["result"]["issues"] if i["type"] == "forecast_bias_run"]
        self.assertTrue(trends(draft))
        self.assertEqual(trends(draft), trends(self.service.detail("workspace")))
        self.sales["sales"][1]["value"] = 110
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        changed = self.service.monthly("2027-03")
        self.assertFalse(trends(changed))
        self.assertNotEqual(draft["review_token"], changed["review_token"])

    def test_frozen_baseline_versions_enrich_history_without_affecting_current_or_freezes(self):
        period = "2026-12"
        self.now = datetime(2026, 12, 4, 15, tzinfo=TZ)
        self.service.ensure_weekly()

        def freeze(name):
            return self.service.create_manual({"name":name, "owner":"计划员", "request_id":str(uuid4())})["id"]
        first = freeze("相同锁单")
        self.sales["sales"][1]["value"] = 75
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        freeze("同日修订")
        history = self.service.observation_history("a", "", period, "locked_orders")["observations"]
        self.assertEqual([(r["as_of"],r["quantity"],r["date_basis"],r["conflict"]) for r in history], [
            ("2026-12-04",75,"snapshot",True), ("2026-12-04",50,"snapshot",True)])
        self.assertTrue(all(r["report_id"] and r["source_ref"] for r in history))
        current = self.service.detail("workspace")
        group = next(g for g in current["result"]["groups"] if g["target_id"] == "a" and g["period"] == period)
        self.assertEqual(group["values"]["locked_orders"],75)
        self.assertFalse(group["conflicts"])
        self.service.attach_history(current["result"])
        self.assertEqual(group["time_slices"]["locked_orders"]["observations"],history)
        for report_id in [first,freeze("查询后保存")]:
            result = self.service.manual(report_id)["result"]
            self.assertFalse(any("observations" in series for g in result["groups"]
                                 for series in g.get("time_slices", {}).values()))
        self.now = datetime(2026,12,5,9,tzinfo=TZ)
        today_report = freeze("次日观察")
        statements = []
        self.store.db.set_trace_callback(statements.append)
        try:
            revised = self.service.observation_history("a","",period,"locked_orders")["observations"]
            self.assertEqual(revised[0]["report_id"],"manual/" + today_report)
            self.assertEqual((revised[0]["as_of"],revised[0]["quantity"],revised[0]["conflict"]),
                             ("2026-12-05",75,False))
            self.assertEqual(revised[1:],history)
            statements.clear()
            self.service.observation_history("a","",period,"locked_orders")
            self.assertFalse(any("'$.records'" in sql for sql in statements))
        finally:
            self.store.db.set_trace_callback(None)

    def test_system_plan_dates_change_only_with_corresponding_value(self):
        period = "2026-12"
        def save(sop, forecast, revision):
            self.store.save_plans({"owner":"计划员", "changes":[{"product_id":"a","month":period,"sop":sop,
                                                               "forecast":forecast,"revision":revision}]})
        save(150,120,0)
        self.now = datetime(2026,12,5,9,tzinfo=TZ)
        save(151,120,1)
        self.now = datetime(2026,12,7,9,tzinfo=TZ)
        view = self.service.detail("workspace", include_baseline=True)
        stamps = {r["metric"]:r.get("as_of") for r in view["records"] if r["target_id"] == "a" and r["period"] == period}
        self.assertEqual(stamps["sop_plan"],"2026-12-05")
        self.assertEqual(stamps["rep_forecast"],"2026-12-01")
        self.assertIsNone(stamps["locked_orders"])

    def test_local_cutoff_and_catchup_after_restart(self):
        self.now = datetime(2026, 11, 30, 15, 59, 59, tzinfo=timezone.utc)
        self.service.ensure_monthly()
        self.assertEqual([r["month"] for r in self.service.index()["monthly_results"]], ["2026-10"])
        self.now = datetime(2026, 11, 30, 16, tzinfo=timezone.utc)
        self.service.ensure_monthly()
        self.service.ensure_monthly()
        self.assertEqual(self.service.index()["monthly_results"][0]["month"], "2026-11")
        self.now = datetime(2027, 3, 8, 15, tzinfo=TZ)
        restarted = Reconciliation(self.store, self.root)
        restarted.ensure_monthly()
        self.assertEqual([r["month"] for r in restarted.index()["monthly_results"]],
                         ["2027-02", "2027-01", "2026-12", "2026-11", "2026-10"])
        self.assertEqual(restarted.monthly("2027-02")["period_cutoffs"], {"2027-02":"2027-02-28 24:00"})
        with self.assertRaises(ValidationError):
            restarted.monthly("2027-03")

    def test_draft_includes_historical_baseline_and_freezes_reviewed_content(self):
        self.service.ensure_monthly()
        month = "2026-11"
        original = self.service.monthly(month)
        self.assertEqual(original["months"], [month])
        self.assertEqual([r["quantity"] for r in original["records"] if r["metric"] == "locked_orders"], [12])
        self.assertEqual(original["sources"], [])
        self.assertEqual(original["status"], "pending")
        def body(draft):
            return {"owner":"张一", "review_token":draft["review_token"], "revision":draft["revision"]}
        self.sales["sales"][0]["value"] = 15
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        with self.assertRaises(ConflictError):
            self.service.finalize_monthly(month, body(original))
        refreshed = self.service.monthly(month)
        self.assertEqual(original["revision"], refreshed["revision"])
        self.assertNotEqual(original["review_token"], refreshed["review_token"])
        def add_evidence(m, amount):
            pool = self.service.detail("workspace")
            data = {"owner":"资料维护", "revision":pool["revision"],
                    "source":{"type":"text", "name":m, "raw_text":m + "库存"},
                    "records":[{"model":"M", "target_id":"a", "period":m, "quantity":amount, "granularity":"month",
                                "metric":"monthly_stock", "scope":"total", "source_ref":"消息第1行"}]}
            added = self.service.import_sources("workspace", data)
            r = added["records"][-1]
            self.service.update_records("workspace", {"owner":"资料维护", "revision":added["revision"],
                                                      "changes":[{"id":r["id"], "status":"confirmed"}]})
        add_evidence("2026-12", 22)
        add_evidence(month, 10)
        self.store.save_receipts({"owner":"入库补录", "changes":[{"product_id":"a", "month":month, "quantity":9,
                                 "status":"settled", "source":"SP", "batch":"", "revision":0}]})
        draft = self.service.monthly(month)
        self.assertTrue(any(r["metric"] == "inbound_actual" and r["quantity"] == 9 for r in draft["records"]))
        self.assertEqual([s["name"] for s in draft["sources"]], [month])
        self.assertTrue(all(r["period"] == month for r in draft["records"] + draft["result"]["groups"]))
        self.now = datetime(2026, 12, 3, 10, tzinfo=TZ)
        frozen = self.service.finalize_monthly(month, body(draft))
        self.assertEqual(frozen["status"], "final")
        self.assertEqual(frozen["finalized_by"], "张一")
        self.assertEqual(self.service.finalize_monthly(month, body(draft)), frozen)
        with self.assertRaises(ConflictError):
            self.service.finalize_monthly(month, {**body(draft), "owner":"王二"})
        self.sales["sales"][0]["value"] = 24
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        self.assertEqual(Reconciliation(self.store, self.root).monthly(month), frozen)
        self.assertEqual([tuple(r) for r in self.store.db.execute(
            "SELECT action,owner FROM reconcile_audit WHERE round_id=? ORDER BY revision", ("monthly:" + month,))],
            [("create", "系统"), ("finalize", "张一")])

    def test_concurrent_finalization_has_one_audited_owner(self):
        self.service.ensure_monthly()
        draft = self.service.monthly("2026-11")
        barrier = Barrier(2)
        def finalize(owner):
            barrier.wait(timeout=5)
            try:
                return self.service.finalize_monthly("2026-11", {**draft, "owner":owner})["finalized_by"]
            except ConflictError:
                return None
        with ThreadPoolExecutor(2) as executor:
            winners = [owner for owner in executor.map(finalize, ("张一", "王二")) if owner]
        self.assertEqual(winners, [self.service.monthly("2026-11")["finalized_by"]])

    def test_workspace_retains_completed_forecast_month_but_weekly_excludes_it(self):
        self.now = datetime(2026, 10, 30, 15, tzinfo=TZ)
        self.service.ensure_weekly()
        self.now = datetime(2026, 12, 11, 15, tzinfo=TZ)
        history = self.service.detail("workspace")
        self.assertIn("2026-11", history["months"])
        self.assertTrue(any(g["period"] == "2026-11" and g["values"]["locked_orders"] == 12
                            for g in history["result"]["groups"]))
        self.service.ensure_weekly()
        self.assertNotIn("2026-11", self.service.weekly("latest")["months"])

    def test_historical_month_table_closes_only_after_source_rollover(self):
        row = self.sales["sales"][0]
        row.update(coverage_status="monthly_source_cutoff_unknown", complete=False, value=0)
        self.sales["meta"] = {"observation_date":"2026-12-01", "source_files":[{"modified_at":"2026-11-26T08:00:00+08:00"}]}
        self.service.ensure_monthly()
        def result():
            self.path.write_text(json.dumps(self.sales), encoding="utf-8")
            draft = self.service.monthly("2026-11")["result"]
            return next(g for g in draft["groups"] if g["target_id"] == "a")
        self.assertIsNone(result()["plan_difficulty"]["locked"])
        self.sales["meta"]["source_files"] = []
        closed = result()
        self.assertNotIn("unknown_lock_cutoff", closed)
        self.assertEqual((closed["plan_difficulty"]["locked"], closed["plan_difficulty"]["cutoff"]), (0, "2026-11-30"))
        row.update(as_of="2026-11-20", value=9)
        self.assertIsNone(result()["plan_difficulty"]["locked"])

    def test_month_end_evening_file_cannot_be_settled_by_reopening_it(self):
        self.now = datetime(2026, 11, 30, 18, 5, tzinfo=TZ)
        row = self.sales["sales"][0]
        row.update(coverage_status="monthly_source_cutoff_unknown", complete=False, as_of="2026-11-30")

        def publish(fingerprint):
            self.sales["meta"] = {"observation_date":self.now.date().isoformat(),
                                  "source_files":[{"sha256":fingerprint,"modified_at":self.now.isoformat()}]}
            self.path.write_text(json.dumps(self.sales), encoding="utf-8")
            self.store.record_sales()

        def result():
            groups = self.service.monthly("2026-11")["result"]["groups"]
            return next(g for g in groups if g["target_id"] == "a")

        publish("evening")
        self.now = datetime(2026, 12, 1, 7, tzinfo=TZ)
        publish("evening")
        self.service.ensure_monthly()
        pending = result()
        self.assertIsNone(pending["plan_difficulty"]["locked"])
        self.assertTrue(pending["unknown_lock_cutoff"])
        self.now = datetime(2026, 12, 1, 8, tzinfo=TZ)
        row["value"] = 16
        publish("morning")
        closed = result()["plan_difficulty"]
        self.assertEqual((closed["locked"], closed["cutoff"]), (16, "2026-11-30"))
        self.assertEqual(closed["lock_file_updated_at"], "2026-12-01T08:00:00+08:00")

    def test_comparison_history_closes_past_month_and_preserves_zero_and_cross_year_freeze(self):
        self.sales["sales"].extend([
            {"product_id":"a", "month":"2024-03", "metric":"locked_orders", "value":36,
             "coverage_status":"monthly_source_cutoff_unknown", "complete":False},
            {"product_id":"a", "month":"2027-01", "metric":"locked_orders", "value":0, "as_of":"2027-01-31"},
        ])
        self.path.write_text(json.dumps(self.sales), encoding="utf-8")
        self.now = datetime(2026, 12, 31, 23, 59, tzinfo=TZ)
        self.store.save_plans({"owner":"计划员","changes":[{"product_id":"a", "month":"2027-01",
                             "sop":0,"forecast":0,"revision":0}]})
        self.now = datetime(2027, 2, 1, 8, tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        view = self.service.detail("workspace")
        cells = {g["period"]:g for g in view["result"]["groups"] if g["target_id"] == "a"}
        old = cells["2024-03"]
        self.assertTrue(old["comparison_only"])
        self.assertIsNone(old["opening"]["snapshot_id"])
        self.assertEqual(old["plan_difficulty"]["locked"], 36)
        self.assertEqual(old["plan_difficulty"]["cutoff"], "2024-03-31")
        self.assertNotIn("unknown_lock_cutoff", old)
        self.assertIsNone(old["plan_difficulty"]["plan"])
        jan = cells["2027-01"]
        self.assertEqual(jan["opening"]["cutoff"], "2026-12-31 24:00")
        self.assertEqual(jan["plan_difficulty"]["plan"], 0)
        self.assertIsNone(jan["plan_difficulty"]["attainment"])
        self.assertEqual(jan["calculated"]["rep_forecast_bias"], 0)
