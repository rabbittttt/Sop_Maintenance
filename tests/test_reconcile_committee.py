import json
from io import BytesIO
import tempfile
import unittest
from tests import write_rules
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from openpyxl import load_workbook

from sop.committee import _model_key
from sop.reconcile import Reconciliation, _saved_report
from sop.reconcile_baseline import capture_baseline
from sop.reconcile_committee import _frozen_values
from sop.reconcile_export import summary_bytes, workbook_bytes
from sop.store import SOPStore, TZ


class CommitteeReconciliationTest(unittest.TestCase):
    period = "2027-01"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        rule = self.root / "rules.sqlite3"
        write_rules(rule, {})
        env = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB":str(rule)})
        env.start()
        self.addCleanup(env.stop)
        source = self.root / "sales.json"
        source.write_text(json.dumps({"products":[{"id":pid, "model":model, "brand":"A", "version":pid,
                                                  "generation":"A " + model + " 2026款"}
                                                 for pid, model in (("a","M"), ("b","M"), ("c","N"))],
                                      "sales":[]}), encoding="utf-8")
        self.now = datetime(2026, 10, 10, 12, tzinfo=TZ)
        self.store = SOPStore(self.root / "test.db", source, lambda: self.now)
        self.addCleanup(self.store.close)
        self.service = Reconciliation(self.store, self.root)

    def edit(self, **values):
        changes = []
        for pid, value in values.items():
            saved = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?", (pid, self.period)).fetchone()
            changes.append({"product_id":pid,"revision":saved[0] if saved else 0,"month":self.period,"sop":value,"forecast":None})
        self.store.save_plans({"owner":"维护人", "changes":changes})

    def decide(self, day, level, *, pid=None, label=None, target=None):
        state = self.store.state()
        view = self.store.generation_view()
        decision = {"level":level, "period":label or state["current_month"], "meeting_date":day,
                    "scope":"all", "start_month":target or self.period, "end_month":target or self.period,
                    "base_revision":state["committee"]["base_revision"]}
        if pid:
            product = next(p for p in self.store.read_sales()["products"] if p["id"] == pid)
            decision.update(scope="models", model_keys=[_model_key(product)])
        result = self.store.save_grid_batch({"owner":"计委记录", "request_id":str(uuid4()), "generation_mode":view["mode"],
                                          "generation_rule_signature":view["rule_signature"], "changes":[],
                                          "committee":decision})
        return result["committee"]["id"]

    def groups(self):
        return self.service.detail("workspace")["result"]["groups"]

    def model_group(self, groups, model="M"):
        return next(g for g in groups if g["period"] == self.period and g["model"] == f"A {model} 2026款")

    def test_result_order_keeps_sop_brand_order_and_members_below_their_parent(self):
        sales = {"products":[
            {"id":"x", "brand":"享界", "model":"S9", "version":"Pro"},
            {"id":"g", "brand":"智界", "model":"R7", "plan_level":"model", "summary_generation":"R7",
             "summary_member_product_ids":["new", "old"]},
            {"id":"s", "brand":"智界", "model":"S7", "version":"Pro"}],
            "generation_members":{"products":[
                {"id":"new", "brand":"智界", "model":"R7 2027款", "version":"Max", "parent_generation":"R7"},
                {"id":"old", "brand":"智界", "model":"R7 2026款", "version":"Max", "parent_generation":"R7"}]}}
        targets = capture_baseline(self.store, self.period, self.period, sales=sales)["targets"]
        self.assertEqual([t["label"] for t in targets if t["level"] != "version"],
                         ["智界 R7 · 汇总", "智界 R7 2027款", "智界 R7 2026款", "智界 S7", "享界 S9"])

    def test_version_redistribution_has_no_change_alert_even_in_saved_reports(self):
        self.edit(a=60, b=40, c=20)
        self.decide("2026-10-10", 1)
        self.edit(a=90, b=10, c=30)
        report = self.service.detail("workspace")
        result = report["result"]
        m, n = (self.model_group(result["groups"], key) for key in ("M", "N"))
        self.assertEqual(m["plan_change"]["current_month_latest"]["delta"], 0)
        self.assertEqual(n["plan_change"]["current_month_latest"]["delta"], 10)
        version = next(g for g in result["groups"] if g["target_id"] == "a")
        self.assertNotIn("plan_change", version)
        alert, = [i for i in result["issues"] if i.get("view") == "change"]
        self.assertEqual((alert["group_key"], alert["type"]), (n["key"], "plan_change_large"))

        # A legacy snapshot can contain both change and supply alerts for the same trim.
        version["plan_change"] = m["plan_change"]
        result["issues"].extend([{**alert, "id":"old", "group_key":version["key"]},
                                 {**alert, "id":"keep", "type":"missing_data", "view":"supply", "group_key":version["key"]}])
        saved = _saved_report(json.dumps(report))["result"]
        self.assertEqual([i["id"] for i in saved["issues"] if i["id"] in ("old", "keep")], ["keep"])
        self.assertEqual(saved["stats"]["issue_count"], len(saved["issues"]))
        self.assertNotIn("plan_change", next(g for g in saved["groups"] if g["target_id"] == "a"))
        self.assertEqual(self.model_group(saved["groups"])["plan_change"], m["plan_change"])

    def test_receipt_correction_cannot_become_a_committee_change_or_supply_plan(self):
        self.period = "2026-11"
        self.now = datetime(2026,10,27,9,tzinfo=TZ)
        self.edit(a=3000,b=0)
        self.decide("2026-10-27",1)
        self.now = datetime(2026,12,4,9,tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        self.service.ensure_monthly()
        pool = self.service.detail("workspace")
        added = self.service.import_sources("workspace", {"owner":"测试","revision":pool["revision"],
            "past_actuals":"planned","source":{"type":"text","name":"核对","raw_text":"核对","as_of":"2026-11-30"},
            "records":[{"model":"M","target_id":"a","period":self.period,"quantity":quantity,"granularity":"month",
                        "metric":metric,"scope":"total","source_ref":metric}
                       for metric,quantity in (("supply_plan",2900),("locked_orders",1800))]})
        self.service.update_records("workspace", {"owner":"测试","revision":added["revision"],
            "changes":[{"id":r["id"],"status":"confirmed"} for r in added["records"]]})
        view = self.store.generation_view()
        self.store.save_grid_batch({"request_id":str(uuid4()),"owner":"测试","generation_mode":view["mode"],
            "generation_rule_signature":view["rule_signature"],"historical_receipt_correction":"2026-12",
            "changes":[{"product_id":"a","month":self.period,"sop":1800,"revision":1}]})
        for draft in (self.service.detail("workspace"), self.service.monthly(self.period)):
            result = draft["result"]
            group = next(g for g in result["groups"] if g["target_id"] == "a" and g["period"] == self.period)
            self.assertEqual((group["current_sop_plan"],group["values"]["inbound_actual"],group["supply_gap"]),
                             (3000,1800,100))
            self.assertNotIn("plan_change", group)
            model = self.model_group(result["groups"])
            self.assertEqual(model["plan_change"]["two_months_prior_l1"]["delta"],0)
            issues = {i["type"] for i in result["issues"] if i["group_key"] == group["key"]}
            self.assertTrue({"plan_missed","supply_gap"} <= issues)
            self.assertFalse(any(i["type"] == "plan_change_large" for i in result["issues"]))
        with patch("sop.reconcile.month_openings", return_value={}):
            result = self.service.monthly(self.period)["result"]
            group = next(g for g in result["groups"] if g["target_id"] == "a")
            self.assertIsNone(group["current_sop_plan"])
            self.assertIsNone(group["supply_gap"])
            self.assertEqual(group["values"]["inbound_actual"],1800)
            model = self.model_group(result["groups"])
            self.assertEqual(model["current_sop_plan"], 3000)
            self.assertEqual(model["values"]["sop_plan"], 3000)
            self.assertEqual(model["restored_plan_source"], "committee")
            self.assertEqual(model["plan_change"]["two_months_prior_l1"]["delta"], 0)

    def _backfill_committee(self, day, period, level, meeting_no, model_key, month, qty):
        from sop import committee, history_entry
        sales = self.store.read_sales()
        return history_entry.save(self.store, {
            "owner": "补录员",
            "kind": "committee",
            "request_id": str(uuid4()),
            "base_revision": committee.revision(self.store),
            "generation_signature": sales["generation_view"]["signature"],
            "committee": {"level": level, "period": period, "meeting_no": meeting_no,
                          "meeting_date": day, "scope": "models", "model_keys": [model_key]},
            "plan_start": month, "plan_end": month,
            "changes": [{"model_key": model_key, "month": month, "quantity": qty}],
        }, "补录员")["decision_id"]

    def test_backfilled_committee_fills_missing_month_end_snapshot_and_lock_progress(self):
        from sop.lock_progress import LockProgress

        self.period = "2026-11"
        self.now = datetime(2026, 12, 10, 9, tzinfo=TZ)
        self.service.ensure_monthly()
        # No automatic month-end snapshot and no live plans exist for 2026-11.
        self._backfill_committee("2026-10-25", "2026-10", 1, 1, "A|M 2026款", "2026-11", 3000)
        latest_m = self._backfill_committee("2026-11-20", "2026-11", 1, 1, "A|M 2026款", "2026-11", 3200)
        self._backfill_committee("2026-12-05", "2026-12", 1, 1, "A|M 2026款", "2026-11", 3999)
        zero_n = self._backfill_committee("2026-11-18", "2026-11", 1, 2, "A|N 2026款", "2026-11", 0)
        pool = self.service.detail("workspace")
        m_id = next(t["id"] for t in pool["targets"] if t["label"] == "A M 2026款")
        added = self.service.import_sources("workspace", {
            "owner": "测试", "revision": pool["revision"], "past_actuals": "planned",
            "source": {"type": "text", "name": "核对", "raw_text": "核对", "as_of": "2026-11-30"},
            "records": [{"model": "M", "target_id": m_id, "period": "2026-11", "quantity": qty,
                         "granularity": "month", "metric": metric, "scope": "total", "source_ref": metric}
                        for metric, qty in (("supply_plan", 3100), ("locked_orders", 2800))]})
        self.service.update_records("workspace", {
            "owner": "测试", "revision": added["revision"],
            "changes": [{"id": r["id"], "status": "confirmed"} for r in added["records"]]})
        for report in (self.service.detail("workspace"), self.service.monthly("2026-11")):
            result = report["result"]
            model = self.model_group(result["groups"], "M")
            self.assertEqual(model["values"]["sop_plan"], 3200)
            self.assertEqual(model["current_sop_plan"], 3200)
            self.assertEqual(model["restored_plan_source"], "committee")
            self.assertEqual(model["supply_gap"], 100)
            diff = model["plan_difficulty"]
            self.assertEqual((diff["plan"], diff["plan_source"], diff["plan_as_of"], diff["plan_decision_id"]),
                             (3200, "committee", "2026-11-20", latest_m))
            self.assertAlmostEqual(diff["attainment"], 2800 / 3200)
            self.assertEqual(model["plan_change"]["two_months_prior_l1"]["delta"], 200)
            self.assertEqual(model["plan_change"]["previous_month_l1"]["delta"], 0)
            sop_missing = [i for i in result["issues"] if i.get("group_key") == model["key"]
                           and i["type"] == "missing_data" and "sop_plan" in i.get("missing_metrics", [])]
            self.assertEqual(sop_missing, [])
            model_n = self.model_group(result["groups"], "N")
            self.assertEqual(model_n["values"]["sop_plan"], 0)
            self.assertEqual(model_n["plan_difficulty"]["plan"], 0)
            self.assertEqual(model_n["plan_difficulty"]["plan_decision_id"], zero_n)
        progress = {row["label"]: row for row in LockProgress(self.store).report("2026-11")["rows"]}
        self.assertEqual((progress["A M 2026款"]["plan"], progress["A M 2026款"]["plan_source"],
                          progress["A M 2026款"]["plan_reason"]), (3200, "committee", ""))
        self.assertEqual((progress["A N 2026款"]["plan"], progress["A N 2026款"]["plan_source"]), (0, "committee"))

    def test_committee_fallback_respects_snapshot_precedence_and_skips_voided_or_receipt(self):
        from sop import corrections
        from sop.reconcile_committee import latest_committee_plans
        from sop.reconcile_forecast import isolate_receipt_corrections

        self.period = "2026-11"
        self.now = datetime(2026, 10, 27, 9, tzinfo=TZ)
        self.edit(a=3100, b=0)
        self.now = datetime(2026, 12, 4, 9, tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        self.service.ensure_monthly()
        # Automatic opening snapshot (3100) must take precedence over committee fallback (2900).
        first = self._backfill_committee("2026-10-25", "2026-10", 1, 1, "A|M 2026款", "2026-11", 2900)
        voided = self._backfill_committee("2026-11-10", "2026-11", 1, 2, "A|M 2026款", "2026-11", 2700)
        corrections.edit_committee_cells(
            self.store, voided, {("A|M 2026款", "2026-11"): (2700, None)}, "管理员", True, "作废错误记录", void=True)
        # Receipt correction followed by a committee record backed by that receipt must be skipped.
        view = self.store.generation_view()
        self.store.save_grid_batch({
            "request_id": str(uuid4()), "owner": "测试", "generation_mode": view["mode"],
            "generation_rule_signature": view["rule_signature"], "historical_receipt_correction": "2026-12",
            "changes": [{"product_id": "a", "month": "2026-11", "sop": 1800, "revision": 1}]})
        self.decide("2026-11-22", 1, pid="a", label="2026-11", target="2026-11")
        # Precedence check: live detail uses opening snapshot 3100, not fallback 2900.
        live = self.service.monthly("2026-11")["result"]
        model = self.model_group(live["groups"], "M")
        self.assertEqual(model["values"]["sop_plan"], 3100)
        # Fallback check when no snapshot exists: skips voided (2700) and receipt-backed (1800), picks 2900.
        targets = capture_baseline(self.store, "2026-11", "2026-11")["targets"]
        chosen = latest_committee_plans(self.store, targets, ["2026-11"], "2026-12-04T09:00:00.000000+08:00")
        target_id = next(t["id"] for t in targets if t["label"] == "A M 2026款")
        self.assertEqual((chosen[target_id, "2026-11"]["plan"], chosen[target_id, "2026-11"]["decision_id"]),
                         (2900, first))
        # Direct isolate_receipt_corrections check: snapshot wins when present, committee fills when absent.
        rec = {"id": "baseline:m:2026-11:sop_plan", "target_id": target_id, "period": "2026-11",
               "metric": "sop_plan", "quantity": 1800, "corrected_plan": True}
        with_snap = list(isolate_receipt_corrections(
            [rec], {"2026-11": {"snapshot_id": 9, "targets": {target_id: {"values": {"sop_plan": 3100}, "missing": {}}}}},
            chosen))
        self.assertEqual(with_snap[0]["quantity"], 3100)
        self.assertNotIn("committee_plan", with_snap[0])
        without_snap = list(isolate_receipt_corrections([rec], {}, chosen))
        self.assertEqual(without_snap[0]["quantity"], 2900)
        self.assertTrue(without_snap[0]["committee_plan"])

    def test_saved_alert_keeps_committee_dates_and_thresholds_in_exports(self):
        self.now = datetime(2026, 11, 24, 9, tzinfo=TZ)
        self.edit(a=1000, b=100)
        self.decide("2026-11-24", 1)
        self.now = datetime(2026, 12, 9, 9, tzinfo=TZ)
        self.edit(a=900)
        self.decide("2026-12-08", 2)
        self.edit(a=1250)
        snapshot = self.service.create_manual({"request_id":str(uuid4()), "owner":"计划员", "name":"排产复核"})
        saved = self.service.manual(snapshot["id"])
        group = self.model_group(saved["result"]["groups"])
        issue, = [i for i in saved["result"]["issues"] if i["group_key"] == group["key"] and i["type"] == "plan_change_large"]
        for date in ("2026-11-24", "2026-12-08"):
            self.assertIn(date, issue["detail"])
        live = self.service.detail("workspace")
        relaxed = {"min_percent":40}
        updated = self.service.update_rules("workspace", {"owner":"计划员", "revision":live["revision"],
            "metrics":live["metrics"], "formulas":live["formulas"], "alert_thresholds":relaxed})
        self.assertFalse(any(i["type"] == "plan_change_large" and i["group_key"] == group["key"]
                             for i in updated["result"]["issues"]))
        frozen = self.service.manual(snapshot["id"])
        with BytesIO(workbook_bytes(frozen)) as content:
            book = load_workbook(content, read_only=True)
            try:
                self.assertIn(issue["detail"], [row[3] for row in book["异常"].values])
                headers, data = list(book["对账基准"].values)
                rule = data[headers.index("重大偏差预警口径")]
                self.assertIn("10%", rule)
                self.assertIn("供应缺口 > 0", rule)
                self.assertNotIn("500 辆", rule)
            finally:
                book.close()
        summary = summary_bytes(frozen).decode("utf-8-sig")
        self.assertIn(issue["detail"], summary)
        self.assertIn(rule, summary)

    def test_each_model_uses_its_latest_in_scope_decision_for_each_window(self):
        self.edit(a=30, b=10, c=20)
        oct_id = self.decide("2026-10-10", 1)
        self.now = datetime(2026, 11, 29, 9, tzinfo=TZ)
        self.edit(a=33, c=0)
        nov_id = self.decide("2026-11-23", 1, label="2026-10")
        self.edit(a=34)
        self.decide("2026-11-29", 2)
        self.now = datetime(2026, 12, 10, 12, tzinfo=TZ)
        first_dec = self.decide("2026-12-08", 2)
        self.edit(a=40)
        last_dec = self.decide("2026-12-10", 3, pid="a")
        self.decide("2026-12-10", 2, target="2027-02")
        self.edit(a=42, c=7)
        groups = {g["target_id"]:g for g in self.groups() if g["period"] == self.period}
        model = self.model_group(groups.values())
        compare = model["plan_change"]
        self.assertEqual(model["current_sop_plan"], 52)
        self.assertEqual([(v["decision_id"], v["level"], v["plan"], v["delta"]) for v in compare.values()],
                         [(oct_id,1,40,12), (nov_id,1,43,9), (last_dec,3,50,2)])
        other = self.model_group(groups.values(), "N")["plan_change"]
        self.assertEqual((other["current_month_latest"]["decision_id"], other["current_month_latest"]["delta"]), (first_dec,7))
        self.assertEqual(other["previous_month_l1"]["plan"], 0)
        for pid in ("a", "b", "c"):
            self.assertNotIn("plan_change", groups[pid])
        self.now = datetime(2026, 12, 11, 15, tzinfo=TZ)
        self.service.ensure_weekly()
        frozen = self.service.weekly("latest")
        self.edit(a=63)
        self.assertEqual(self.service.weekly("latest"), frozen)
        self.assertNotEqual(self.groups(), frozen["result"]["groups"])

    def test_latest_blank_partial_and_absent_meetings_do_not_fall_back(self):
        from sop.reconcile_committee import latest_committee_plans

        self.now = datetime(2026, 12, 9, 9, tzinfo=TZ)
        self.edit(a=9, b=7, c=3)
        self.decide("2026-12-02", 1)
        self.edit(b=None)
        partial = self.decide("2026-12-08", 2)
        # Partial-version committee plan (a=9, b=None) is accepted as 9.
        self.edit(a=12, b=10)
        groups = {g["target_id"]:g for g in self.groups() if g["period"] == self.period}
        model = next(g for g in groups.values() if g["target_id"].startswith("model:") and g["current_sop_plan"] == 22)
        last = model["plan_change"]["current_month_latest"]
        self.assertEqual((last["decision_id"],last["plan"],last["delta"]), (partial,9,13))
        previous = model["plan_change"]["previous_month_l1"]
        self.assertEqual((previous["month"],previous["decision_id"],previous["delta"]), ("2026-11",None,None))
        self.assertNotIn("plan_change", groups["a"])
        # Partial-version live SOP (a=10, b=None) still computes current_sop_plan and delta.
        self.edit(a=10, b=None)
        groups = {g["target_id"]:g for g in self.groups() if g["period"] == self.period}
        model = next(g for g in groups.values() if g["target_id"].startswith("model:") and g["current_sop_plan"] == 10)
        self.assertEqual(model["plan_change"]["current_month_latest"]["delta"], 1)
        # Partial-version committee decision is also usable by latest_committee_plans.
        targets = capture_baseline(self.store, self.period, self.period)["targets"]
        chosen = latest_committee_plans(self.store, targets, [self.period], "2026-12-09T09:00:00.000000+08:00")
        m_id = next(t["id"] for t in targets if t["label"] == "A M 2026款")
        self.assertEqual((chosen[m_id, self.period]["plan"], chosen[m_id, self.period]["decision_id"]), (9, partial))
        # A truly blank latest meeting (a=None, b=None) still records None and does not fall back.
        self.edit(a=None, b=None)
        blank = self.decide("2026-12-09", 3, pid="a")
        self.edit(a=12, b=10)
        groups = {g["target_id"]:g for g in self.groups() if g["period"] == self.period}
        model = next(g for g in groups.values() if g["target_id"].startswith("model:") and g["current_sop_plan"] == 22)
        last = model["plan_change"]["current_month_latest"]
        self.assertEqual((last["decision_id"],last["plan"],last["delta"]), (blank,None,None))

    def test_catalog_rename_retains_scope_and_a_conflicting_import_blocks_delta(self):
        self.now = datetime(2026, 12, 9, 9, tzinfo=TZ)
        self.edit(a=30, b=20, c=7)
        self.decide("2026-12-08", 1)
        products = self.store.list_products()["items"]
        self.store.save_products({"owner":"目录", "changes":[{"id":p["id"], "revision":p["revision"], "model":"重命名"}
                                  for p in products if p["id"] in ("a", "b")]})
        report = self.service.detail("workspace")
        model = next(g for g in report["result"]["groups"] if g["target_id"].startswith("model:") and g["current_sop_plan"] == 50)
        self.assertEqual(model["plan_change"]["current_month_latest"]["plan"], 50)
        report = self.service.import_sources("workspace", {"owner":"资料", "revision":report["revision"],
            "source":{"name":"消息", "type":"text", "raw_text":"SOP 77辆"},
            "records":[{"target_id":model["target_id"],"model":"重命名","source_ref":"原文","metric":"sop_plan","quantity":77,
                        "period":self.period,"granularity":"month","scope":"total"}]})
        report = self.service.update_records("workspace", {"owner":"资料","revision":report["revision"],
            "changes":[{"id":report["records"][0]["id"],"status":"confirmed"}]})
        updated = next(g for g in report["result"]["groups"] if g["key"] == model["key"])
        self.assertIsNone(updated["current_sop_plan"])
        self.assertEqual(updated["plan_change"]["current_month_latest"]["plan"], 50)
        self.assertIsNone(updated["plan_change"]["current_month_latest"]["delta"])

    def test_summary_uses_frozen_members_or_explicit_override_once(self):
        members = [{"id":key,"brand":"A","model":key,"version":"V","parent_generation":"G"} for key in ("a","b")]
        summary = {"id":"g","brand":"A","model":"G","plan_level":"model","summary_generation":"G",
                   "summary_member_product_ids":["a","b"]}
        products = {p["id"]:p for p in [summary,*members]}
        plans = {("a",self.period):{"sop":10}, ("b",self.period):{"sop":4}}
        self.assertEqual(_frozen_values([summary],products,plans,self.period,14), (14,{}))
        plans["g",self.period] = {"sop":20}
        self.assertEqual(_frozen_values([summary],products,plans,self.period,20), (20,{}))
        del plans["g",self.period], plans["b",self.period]
        self.assertEqual(_frozen_values([summary],products,plans,self.period,10), (None,{}))

    def test_export_distinguishes_negative_zero_and_missing_committee_comparisons(self):
        self.now = datetime(2026, 12, 9, 9, tzinfo=TZ)
        self.edit(a=8, b=5, c=0)
        last = self.decide("2026-12-04", 2)
        self.edit(b=1)
        detail = self.service.detail("workspace", include_baseline=True)
        labels = {t["id"]:t["label"] for t in detail["targets"]}
        book = load_workbook(BytesIO(workbook_bytes(detail)), read_only=True)
        self.addCleanup(book.close)
        headers, *rows = list(book["对账结果"].values)
        model = self.model_group(detail["result"]["groups"])["model"]
        row = next(r for r in rows if r[0] == model)
        self.assertEqual([row[headers.index("计划量改动（" + name + "）")] for name in
                          ("两个月前一级计委","上月一级计委","本月最近一次计委")], [None,None,-4])
        matrix = {row[0]:row for row in rows}
        self.assertEqual(list(matrix), [model, "A N 2026款"])
        self.assertFalse(any(row[1] in (labels["a"],labels["b"],labels["c"]) for row in book["异常"].values))
        self.assertIn(labels["a"], [row[1] for row in book["资料明细"].values])
        self.assertNotIn(labels["a"], summary_bytes(detail).decode("utf-8-sig"))
        self.assertEqual(matrix["A N 2026款"][headers.index("计划量改动（本月最近一次计委）")], 0)
        header, *rows = list(book["计委对照"].values)
        self.assertEqual({r[0] for r in rows}, {model, "A N 2026款"})
        row = next(dict(zip(header,r)) for r in rows if r[0] == model and r[3] == "本月最近一次计委")
        self.assertEqual([row[k] for k in ("计划所属月","基准月份","计委日期","计委级别","当前SOP计划量",
                                         "计委计划量","计划量改动","结论编号")],
                         [self.period, "2026-12", "2026-12-04", 2, 9, 13, -4, last])

    def test_model_total_override_blocks_superseded_version_plans(self):
        self.now = datetime(2026, 12, 9, 9, tzinfo=TZ)
        self.edit(a=30, b=20)
        self.decide("2026-12-01", 1)
        view = self.store.generation_view()
        self.store.save_grid_batch({"owner":"车型维护", "request_id":str(uuid4()), "generation_mode":view["mode"],
                                    "generation_rule_signature":view["rule_signature"], "changes":[], "entries":[{
            "client_id":"total", "brand":"A", "model":"M 2026款", "plan_level":"model",
            "plans":[{"month":self.period,"sop":80}]}]})
        groups = self.groups()
        total = next(g for g in groups if g["target_id"].startswith("model:") and g["current_sop_plan"] == 80)
        self.assertEqual(total["plan_change"]["current_month_latest"]["delta"], 30)
        version = next(g for g in groups if g["target_id"] == "a")
        self.assertIsNone(version["current_sop_plan"])
        self.assertNotIn("plan_change", version)

    def test_newer_import_changes_display_slice_and_preserves_formal_sop_for_comparison(self):
        self.now = datetime(2026, 12, 2, 9, tzinfo=TZ)
        self.edit(a=90, b=0)
        self.decide("2026-12-02", 1)
        self.now = datetime(2026, 12, 6, 9, tzinfo=TZ)
        self.edit(a=100)
        self.now = datetime(2026, 12, 9, 9, tzinfo=TZ)
        def import_sop(day, quantity):
            detail = self.service.detail("workspace")
            detail = self.service.import_sources("workspace", {"owner":"资料", "revision":detail["revision"],
                "source":{"name":"SOP消息", "type":"text", "raw_text":str(quantity), "as_of":day},
                "records":[{"target_id":self.model_group(detail["result"]["groups"])["target_id"],
                            "model":"M","source_ref":"消息","metric":"sop_plan","quantity":quantity,
                            "period":self.period,"granularity":"month","scope":"total"}]})
            self.service.update_records("workspace", {"owner":"资料","revision":detail["revision"], "changes":[
                {"id":detail["records"][-1]["id"],"status":"confirmed"}]})
            return self.service.detail("workspace", include_baseline=True)
        report = import_sop("2026-12-08", 110)
        group = self.model_group(report["result"]["groups"])
        self.assertEqual((group["values"]["sop_plan"],group["baseline_values"]["sop_plan"],group["current_sop_plan"],
                          group["plan_change"]["current_month_latest"]["delta"]), (110,100,100,10))
        book = load_workbook(BytesIO(workbook_bytes(report)), read_only=True)
        self.addCleanup(book.close)
        headers, *rows = list(book["对账结果"].values)
        row = next(r for r in rows if r[0] == group["model"])
        self.assertEqual([row[headers.index(k)] for k in ("SOP计划量","SOP基准量","计划量改动（本月最近一次计委）")], [110,100,10])
        header, *rows = list(book["计委对照"].values)
        row = next(r for r in rows if r[0] == group["model"] and r[3] == "本月最近一次计委")
        self.assertEqual([row[header.index(k)] for k in ("当前SOP计划量","计委计划量","计划量改动")], [100,90,10])
        report = import_sop("2026-12-06", 105)
        group = self.model_group(report["result"]["groups"])
        self.assertIsNone(group["current_sop_plan"])
        self.assertIsNone(group["plan_change"]["current_month_latest"]["delta"])
