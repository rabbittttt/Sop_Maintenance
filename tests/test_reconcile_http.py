"""Exercise reconciliation over the same gateway used by the workbench."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from tests import write_rules
from unittest.mock import patch
from uuid import uuid4

import openpyxl

from server import make_handler
from sop.gateway import GatewayConfig
from sop.reconcile_engine import FORMULAS
from sop.store import SOPStore, TZ
from tests.test_portal_gateway import KEY, ORIGIN, PRINCIPAL, request


def setUpModule():
    # These fixtures create workbooks only. Keep the application default independent.
    from unittest import enterModuleContext
    from unittest.mock import patch
    enterModuleContext(patch.dict("os.environ", ORDER_SOURCE_MODE="excel"))


class ReconcileHTTPTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.orders = self.root / "订单汇总"
        self.orders.mkdir()
        self.docs = self.root / "对账资料"
        self.docs.mkdir()
        self.rules = self.root / "rules.sqlite3"
        write_rules(self.rules, {})
        self.source = self.root / "sales.json"
        self.source.write_text(json.dumps({
            "products": [{"id": "max", "brand": "智界", "model": "R7", "generation": "智界 R7 2027款", "version": "Max"}],
            "sales": [{"product_id": "max", "month": "2026-11", "metric": "locked_orders", "value": 900}],
            "model_sales": [{"brand": "智界", "model": "R7", "generation": "智界 R7 2027款", "month": "2026-11",
                             "metric": "locked_orders", "value": 1500}],
        }), encoding="utf-8")
        self.clock = lambda: datetime(2026, 11, 10, 9, tzinfo=TZ)
        environment = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(self.rules), "SOP_SOURCE_DIR": str(self.orders),
                                                "SOP_RECONCILE_DIR": str(self.docs)})
        environment.start()
        self.addCleanup(environment.stop)

    @contextmanager
    def running(self):
        store = SOPStore(self.root / "test.sqlite3", self.source, self.clock)
        http = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        http.RequestHandlerClass = make_handler(store, Path(__file__).resolve().parents[1] / "web", http.server_port,
                                                gateway=GatewayConfig("/sop", ORIGIN, KEY, True))
        thread = threading.Thread(target=lambda: http.serve_forever(poll_interval=.02), daemon=True)
        thread.start()
        try:
            yield http, store
        finally:
            http.shutdown()
            thread.join(timeout=5)
            http.server_close()
            store.close()

    def api(self, http, path="", body=None, expected=200):
        code, _, data = request(http, "/sop/api/reconcile" + path,
                                method="GET" if body is None else "POST", body=body)
        self.assertEqual(code, expected, data[:500])
        return json.loads(data)

    @staticmethod
    def record(metric, amount):
        return {"source_ref": "供货!D2", "original_text": "=1+1", "model": "R7 2027款", "period": "2026-11",
                "granularity": "month", "metric": metric, "quantity": amount, "scope": "total"}

    def test_review_identifies_blocked_rows_before_confirmation(self):
        with self.running() as (http, _):
            round_id = self.api(http, body={"name": "月度核对", "start_month": "2026-11", "end_month": "2026-11"})["id"]
            path = "/" + round_id
            detail = self.api(http, path + "/import", {"revision": 1,
                "source": {"name": "供货消息", "type": "text", "raw_text": "供应 2600 辆"},
                "records": [self.record("supply_plan", 2600),
                            {**self.record("supply_plan", None), "source_ref": "供货!D3"},
                            {**self.record("supply_plan", 100), "source_ref": "供货!D4", "period": "2026-12"}]})
            valid, missing, outside = detail["records"]
            self.assertEqual(valid["confirmation_errors"], [])
            self.assertTrue(any("数量缺失" in error for error in missing["confirmation_errors"]))
            self.assertTrue(any("月份范围" in error for error in outside["confirmation_errors"]))
            rejected = self.api(http, path + "/records", {"revision": detail["revision"],
                "changes": [{"id": valid["id"], "status": "confirmed"}, {"id": outside["id"], "status": "confirmed"}]}, 400)
            self.assertIn(outside["source_ref"], rejected["error"])
            self.assertTrue(all(record["status"] == "pending" for record in self.api(http, path)["records"]))

    def test_import_preserves_raw_sources_and_defers_period_validation(self):
        with self.running() as (http, _):
            round_id = self.api(http, body={"name": "对账", "start_month": "2026-11", "end_month": "2026-11"})["id"]
            path = "/" + round_id
            source = {"name": "消息", "type": "text", "raw_text": "供货资料随后补发"}
            archived = self.api(http, path + "/import", {"revision": 1, "source": source, "records": []})
            self.assertEqual((archived["added_sources"], archived["added_records"]), (1, 0))
            self.assertEqual(archived["sources"][0]["as_of"], "")
            duplicate = self.api(http, path + "/import", {"revision": archived["revision"], "source": source, "records": []})
            self.assertEqual((duplicate["added_sources"], duplicate["revision"]), (0, archived["revision"]))
            detail = self.api(http, path + "/import", {"revision": archived["revision"],
                "source": {**source, "raw_text": "R7 2027款，供应计划 120 辆"},
                "records": [{**self.record("supply_plan", 120), "period": ""}]})
            record = detail["records"][0]
            self.assertEqual((record["period"], record["status"]), ("", "pending"))
            self.assertTrue(any("期间" in error for error in record["confirmation_errors"]))
            self.api(http, path + "/records", {"revision": detail["revision"],
                "changes": [{"id": record["id"], "status": "confirmed"}]}, expected=400)

    def test_workspace_resolves_imported_versions_by_business_date(self):
        from sop.reconcile import Reconciliation
        with self.running() as (http, store):
            path = "/workspace"
            detail = self.api(http, path)
            for day, quantity in [("2026-11-07",100), ("2026-11-05",81), ("2026-11-11",105)]:
                source = {"name":"供应消息","type":"text","raw_text":str(quantity),"as_of":day}
                detail = self.api(http, path + "/import", {"revision":detail["revision"], "source":source,
                                                           "records":[self.record("supply_plan",quantity)]})
            changes = [{"id":r["id"], "status":"confirmed"} for r in detail["records"]]
            detail = self.api(http, path + "/records", {"revision":detail["revision"], "changes":changes})
            def supply(view):
                return next(g for g in view["result"]["groups"] if g["record_ids"]["supply_plan"])
            self.assertEqual(supply(detail)["values"]["supply_plan"],100)
            self.assertEqual(len(supply(detail)["time_slices"]["supply_plan"]["slices"]),3)
            service = Reconciliation(store, self.root)
            with patch.object(store, "clock", return_value=datetime(2026,11,6,9,tzinfo=TZ)):
                previous = service.detail("workspace")
            self.assertEqual(supply(previous)["values"]["supply_plan"],81)
            source = {"name":"无日期供应","type":"text","raw_text":"70"}
            detail = self.api(http, path + "/import", {"revision":detail["revision"], "source":source,
                                                       "records":[self.record("supply_plan",70)]})
            new = detail["records"][-1]
            self.assertFalse(new.get("as_of"))
            detail = self.api(http, path + "/records", {"revision":detail["revision"],
                              "changes":[{"id":new["id"], "status":"confirmed"}]})
            self.assertIsNone(supply(detail)["values"]["supply_plan"])

    def test_historical_receipt_correction_is_frozen_in_baseline(self):
        with self.running() as (http, store):
            view = store.generation_view()
            def correct(amount, revision):
                store.save_grid_batch({"request_id": str(uuid4()), "owner": "测试",
                    "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
                    "historical_receipt_correction": "2026-11", "changes": [{
                        "product_id": "max", "month": "2026-10", "sop": amount, "revision": revision}]})
            correct(37, 0)
            snapshot = store.manual_snapshot("实际入库")["snapshot"]["id"]
            correct(0, 1)
            for source, expected in ((snapshot, 37), (None, 0)):
                created = self.api(http, body={"name": "入库核对", "start_month": "2026-10",
                                               "end_month": "2026-10", "snapshot_id": source})
                groups = self.api(http, "/" + created["id"])["result"]["groups"]
                self.assertEqual({g["values"]["inbound_actual"] for g in groups}, {expected})
                self.assertEqual(len(groups), 2)

    def test_import_reuses_existing_period_and_retains_older_records(self):
        with self.running() as (http, _):
            body = {"start_month": "2026-11", "end_month": "2026-12", "reuse_period": True}
            first = self.api(http, body=body)["id"]
            self.assertEqual(self.api(http, body={**body, "end_month": "2026-11"})["id"], first)
            existing = self.api(http, body={**body, "name": "旧版核对", "reuse_period": False, "end_month": "2026-11"})["id"]
            self.assertEqual(self.api(http, body={**body, "end_month": "2026-11"})["id"], existing)
            self.assertEqual({r["id"] for r in self.api(http)["rounds"]}, {existing, first})

    def test_defaults_can_be_saved_before_first_round(self):
        with self.running() as (http, _):
            index = self.api(http)
            payload = {"metrics": {**index["metrics"], "custom_count": "待调拨数量"},
                       "formulas": index["formulas"], "revision": index["defaults_revision"]}
            self.api(http, "/defaults/metrics", payload)
            self.assertEqual(self.api(http)["rounds"], [])
            self.api(http, "/defaults/metrics", payload, expected=409)
            created = self.api(http, body={"name": "月度核对", "start_month": "2026-11", "end_month": "2026-11"})
            self.assertEqual(self.api(http, "/" + created["id"])["metrics"], payload["metrics"])

    def test_alert_threshold_validation_inheritance_and_legacy_updates(self):
        with self.running() as (http, store):
            index = self.api(http)
            preset = {"min_percent":10}
            self.assertEqual(index["alert_thresholds"], preset)
            defaults = {k:index[k] for k in ("metrics", "formulas")}
            inherited = {"min_percent":100}
            self.api(http, "/defaults/metrics", {**defaults, "revision":index["defaults_revision"],
                                                "alert_thresholds":{**inherited, "min_units":20, "large_units":20}})
            pool = self.api(http, "/workspace")
            self.assertEqual(pool["alert_thresholds"], inherited)
            body = {key:pool[key] for key in ("metrics", "formulas", "revision")}
            invalid = [None, {}, {**preset,"other":10}, {**preset,"min_units":True},
                       {**preset,"min_units":0}, {**preset,"large_units":99}, {**preset,"large_units":2**53},
                       {**preset,"min_percent":0}, {**preset,"min_percent":101}, {**preset,"min_percent":0.5}]
            for setting in invalid:
                with self.subTest(setting=setting):
                    self.api(http, "/workspace/metrics", {**body,"alert_thresholds":setting}, expected=400)
            self.assertEqual(self.api(http, "/workspace")["revision"], pool["revision"])
            updated = self.api(http, "/workspace/metrics", {**body, "alert_thresholds":preset})
            self.api(http, "/workspace/metrics", {**body, "alert_thresholds":inherited}, expected=409)
            old_client = self.api(http, "/workspace/metrics",
                                  {**body, "revision":updated["revision"], "use_as_default":True})
            self.assertEqual(old_client["alert_thresholds"], preset)
            self.assertEqual(self.api(http)["alert_thresholds"], inherited)
            self.api(http, "/workspace/metrics", {**body, "revision":old_client["revision"],
                                                  "alert_thresholds":preset, "use_as_default":True})
            self.assertEqual(self.api(http)["alert_thresholds"], preset)
            audit = store.db.execute("SELECT payload FROM reconcile_audit WHERE round_id='workspace' AND action='metrics' "
                                     "ORDER BY revision DESC LIMIT 1").fetchone()
            self.assertEqual(json.loads(audit[0])["alert_thresholds"], preset)

    def test_alert_thresholds_freeze_with_weekly_monthly_and_manual_results(self):
        from sop.reconcile import Reconciliation
        self.clock = lambda: datetime(2026, 11, 13, 15, tzinfo=TZ)
        with self.running() as (http, store):
            service = Reconciliation(store, self.root)
            pool = self.api(http, "/workspace")
            measures = {"sop_plan":500, "demand_plan":1000, "supply_plan":1000, "supply_actual":400}
            pool = self.api(http, "/workspace/import", {"revision":pool["revision"],
                "source":{"name":"供应计划核对", "type":"text", "raw_text":"11月计划和供应", "as_of":"2026-11-10"},
                "records":[self.record(metric, amount) for metric, amount in measures.items()]})
            pool = self.api(http, "/workspace/records", {"revision":pool["revision"],
                "changes":[{"id":r["id"], "status":"confirmed"} for r in pool["records"]]})
            def types(detail):
                return {issue["type"] for issue in detail["result"]["issues"]}
            self.assertIn("demand_plan_deviation", types(pool))
            service.ensure_weekly()
            weekly = self.api(http, "/weekly/latest")
            key = self.api(http, "/manual", {"name":"阈值冻结","request_id":str(uuid4())})["id"]
            manual = self.api(http, "/manual/" + key)
            for report in (weekly, manual):
                self.assertEqual(report["alert_thresholds"], pool["alert_thresholds"])
                self.assertIn("demand_plan_deviation", types(report))
            with patch.object(store, "clock", return_value=datetime(2026,12,1,9,tzinfo=TZ)):
                service.ensure_monthly()
                draft = self.api(http, "/monthly/2026-11")
                self.assertNotIn("supply_actual_shortfall", types(draft))
                pool = self.api(http, "/workspace/import", {"revision":pool["revision"],"past_actuals":"confirmed",
                    "source":{"name":"11月终报", "type":"text", "raw_text":"全月供应400辆", "as_of":"2026-11-30"},
                    "records":[self.record("supply_actual", 400)]})
                pool = self.api(http, "/workspace/records", {"revision":pool["revision"], "changes":[
                    {"id":pool["records"][-1]["id"],"status":"confirmed"}]})
                draft = self.api(http, "/monthly/2026-11")
                self.assertIn("supply_actual_shortfall", types(draft))
                final = self.api(http, "/monthly/2026-11/finalize",
                                 {"revision":draft["revision"],"review_token":draft["review_token"]})
                raised = {"min_units":2000, "min_percent":100, "large_units":2000}
                current = self.api(http, "/workspace/metrics", {
                    **{k:pool[k] for k in ("metrics","formulas","revision")}, "alert_thresholds":raised})
                self.assertNotIn("supply_actual_shortfall", types(current))
                self.assertEqual(self.api(http, "/monthly/2026-11"), final)
                self.assertEqual(self.api(http, "/weekly/latest"), weekly)
                self.assertEqual(self.api(http, "/manual/" + key), manual)

    def test_fixed_forecast_rules_and_preexisting_manual_round(self):
        with self.running() as (http, store):
            detail = self.api(http, "/workspace")
            self.assertEqual({t["brand"] for t in detail["targets"]}, {"智界"})
            original = detail["formulas"]
            self.assertNotIn("rep_sop_gap", original)
            body = {"revision": detail["revision"], "metrics": detail["metrics"]}
            key = "official_forecast_bias"
            for change in [{"basis": None}, {"terms": ["+sop_plan", "-locked_orders"]}]:
                changed = {**original, key: {**original[key], **change}}
                self.api(http, "/workspace/metrics", {**body, "formulas": changed}, expected=400)
            editable = {**original, "custom_prediction": {"label": "代表预测参考值", "terms": ["+rep_forecast"]}}
            previous = {**editable, "rep_sop_gap": {"label": "代表要货与SOP差额", "terms": ["+rep_forecast", "-sop_plan"]}}
            store.db.execute("UPDATE reconcile_rules SET payload=? WHERE round_id='workspace'",
                             (json.dumps({"metrics": body["metrics"], "formulas": previous}),))
            self.assertEqual(self.api(http, "/workspace")["formulas"], editable)
            for change in [{"basis": None}, {"terms": ["+demand_plan"]}]:
                altered = {**original, "plan_change": {**original["plan_change"], **change}}
                self.api(http, "/workspace/metrics", {**body, "formulas": altered}, expected=400)
            changed = self.api(http, "/workspace/metrics", {**body, "formulas": editable})
            self.assertEqual(changed["formulas"], editable)

            key = self.api(http, body={"name":"原手工批次", "start_month":"2026-11", "end_month":"2026-11"})["id"]
            legacy = {"metrics": body["metrics"], "formulas": {"supply_gap": original["supply_gap"]}}
            store.db.execute("UPDATE reconcile_rules SET payload=? WHERE round_id=?", (json.dumps(legacy), key))
            old = self.api(http, "/" + key)
            self.assertEqual(old["formulas"], legacy["formulas"])
            self.assertTrue(all(set(g["calculated"]) == {"supply_gap"} for g in old["result"]["groups"]))
            self.assertEqual(self.api(http, f"/{key}/metrics", {**legacy, "revision": old["revision"]})["formulas"],
                             legacy["formulas"])

    def test_new_formula_names_and_capacity_upgrade_together(self):
        with self.running() as (http, store):
            pool = self.api(http, "/workspace")
            base = "官方销量预测偏差"
            labels = {**pool["metrics"], "custom_prediction": "代表销量预测偏差"}
            rules = {"supply_gap":pool["formulas"]["supply_gap"], **{
                f"custom_{i}":{"label":f"旧计算{i}", "terms":["+custom_prediction"]} for i in range(31)}}
            rules["custom_0"]["label"] = base
            rules["custom_1"]["label"] = base + "（历史）"
            rules["custom_2"]["label"] = base + "（历史2）"
            store.db.execute("UPDATE reconcile_rules SET payload=? WHERE round_id='workspace'",
                             (json.dumps({"metrics": labels, "formulas": rules}),))

            upgraded = self.api(http, "/workspace")
            self.assertEqual(upgraded["formulas"]["official_forecast_bias"]["label"], base)
            self.assertEqual(upgraded["formulas"]["rep_forecast_bias"]["label"], "代表销量预测偏差")
            self.assertEqual(upgraded["formulas"]["custom_0"]["label"], base + "（历史3）")
            self.assertEqual(upgraded["metrics"]["custom_prediction"], "代表销量预测偏差（历史）")
            self.assertEqual(upgraded["formulas"]["custom_0"]["terms"], ["+custom_prediction"])
            body = {k:upgraded[k] for k in ("revision", "metrics", "formulas")}
            saved = self.api(http, "/workspace/metrics", body)
            self.assertEqual(saved["formulas"], upgraded["formulas"])
            self.assertEqual(len(saved["formulas"]), len(FORMULAS) + 31)
            self.api(http, "/workspace/metrics", {**body, "revision":saved["revision"],
                     "formulas":{**saved["formulas"], "custom_extra":{"label":"超额公式", "terms":["+sop_plan"]}}},
                     expected=400)

    def test_editable_formulas_demand_and_export(self):
        with self.running() as (http, store):
            store.save_plans({"owner": "计划代表", "changes": [{"product_id": "max", "month": "2026-11",
                             "sop": 100, "forecast": 220, "revision": 0}]})
            model = next(p["model"] for p in store.read_sales()["products"] if p["id"] == "max")
            store.db.execute("INSERT INTO demand_plans VALUES (?,?,?,?,?,?,?,?)",
                             ("test", "智界", model, "2026-11", 0, 1, "测试", "2026-11-01"))
            create = {"name": "基准验证", "start_month": "2026-11", "end_month": "2026-11"}
            path = "/" + self.api(http, body=create)["id"]
            detail = self.api(http, path)
            group = next(g for g in detail["result"]["groups"] if g["values"]["demand_plan"] is not None)
            self.assertEqual(group["values"]["demand_plan"], 0)
            self.assertEqual(group["values"]["rep_forecast"], 220)
            self.assertEqual(group["values"]["sop_plan"], 100)
            self.assertIsNone(group["values"]["inbound_actual"])
            rules = {**detail["formulas"], "custom_difference": {
                "label": "要货差额", "terms": ["+demand_plan", "-locked_orders"]}}
            body = {"revision": detail["revision"], "metrics": detail["metrics"], "formulas": rules, "use_as_default": True}
            self.api(http, path + "/metrics", {**body, "formulas": {**rules, "custom_bad": {
                "label": "无效引用", "terms": ["+unknown"]}}}, expected=400)
            updated = self.api(http, path + "/metrics", body)
            group = next(g for g in updated["result"]["groups"] if g["values"]["demand_plan"] is not None)
            self.assertEqual(group["calculated"]["custom_difference"], -1500)
            self.api(http, path + "/metrics", body, expected=409)
            _, _, blob = request(http, "/sop/api/reconcile" + path + "/export")
            book = openpyxl.load_workbook(BytesIO(blob), read_only=True)
            rows = list(book["对账结果"].values)
            self.assertIn(-1500, [r[rows[0].index("要货差额")] for r in rows[1:]])
            book.close()
            inherited = self.api(http, "/" + self.api(http, body=create)["id"])
            self.assertEqual(inherited["formulas"], rules)

    def test_shared_choices_ignore_campaign_workbook(self):
        for directory in (self.orders, self.docs):
            (directory / "小订及首销数据整理.XLSX").write_bytes(b"legacy")
        for directory, name in ((self.orders, "锁单报表.xlsx"), (self.docs, "首销对账补充.xlsx")):
            (directory / name).write_bytes(b"evidence")
        with self.running() as (http, _):
            def choices():
                return {item["name"] for item in self.api(http, "/shared")["files"]}
            expected = {"锁单报表.xlsx", "首销对账补充.xlsx"}
            self.assertEqual(choices(), expected)
            for directory in (self.orders, self.docs):
                (directory / "小订及首销数据整理.XLSX").unlink()
            self.assertEqual(choices(), expected)

    def test_system_versions_match_in_workspace_and_excel(self):
        with self.running() as (http, store):
            def save(value, revision):
                store.save_plans({"owner":"维护人", "changes":[{"product_id":"max", "month":"2026-11",
                    "sop":value, "forecast":None, "revision":revision}]})

            save(120, 0)
            self.api(http, "/manual", {"request_id":str(uuid4()), "name":"第一版"})
            save(150, 1)
            self.api(http, "/manual", {"request_id":str(uuid4()), "name":"第二版"})
            route = "/workspace/observations?target=max&period=2026-11&metric="
            history = self.api(http, route + "sop_plan")["observations"]
            self.assertEqual({(v["as_of"], v["quantity"], v["conflict"]) for v in history},
                             {("2026-11-10", 120, True), ("2026-11-10", 150, True)})
            self.api(http, route + "inbound_actual", expected=400)
            status, _, blob = request(http, "/sop/api/reconcile/workspace/export")
            self.assertEqual(status, 200)
            book = openpyxl.load_workbook(BytesIO(blob), read_only=True)
            try:
                header, *rows = book["取数版本"].values
                values = [dict(zip(header, row)) for row in rows]
                self.assertTrue(any(r["该版数量"] == 120 and "第一版" in r["来源"]
                                    and r["取数日期"] == "2026-11-10" for r in values))
            finally:
                book.close()

    def test_workspace_accepts_multiple_months_and_freezes_once_per_week(self):
        from sop.reconcile import Reconciliation

        self.clock = lambda: datetime(2026, 11, 13, 15, tzinfo=TZ)
        with self.running() as (http, store):
            service = Reconciliation(store, self.root)
            pool = self.api(http, "/workspace")
            self.assertIsNone(self.api(http, "/weekly/latest"))
            source = {"name": "滚动供应", "type": "text", "raw_text": "历史实绩及预测"}
            records = [{**self.record("supply_plan", amount), "period": month, "source_ref": month}
                       for month, amount in (("2026-10", 1), ("2026-11", 2), ("2027-03", 0))]
            body = {"source": source, "records": records, "revision": pool["revision"]}
            self.api(http, "/workspace/import", body, expected=400)
            pool = self.api(http, "/workspace/import", {**body, "past_actuals": "confirmed"})
            self.assertEqual(pool["months"], ["2026-10", "2026-11", "2027-03"])
            self.assertFalse(any(g["period"] == "2027-03" for g in pool["result"]["groups"]))
            self.assertEqual([r["metric"] for r in pool["records"]], ["supply_actual", "supply_plan", "supply_plan"])
            pool = self.api(http, "/workspace/records", {"revision": pool["revision"],
                "changes": [{"id": r["id"], "status": "confirmed"} for r in pool["records"]]})
            self.assertEqual(pool["months"], ["2026-10", "2026-11", "2027-03"])
            self.assertEqual(len(pool["records"]), 3)
            service.ensure_weekly()
            frozen = self.api(http, "/weekly/latest")
            self.assertEqual(frozen["week_of"], "2026-11-13")
            self.assertEqual(frozen["months"], ["2026-11", "2027-03"])
            self.assertNotIn("2026-10", [r["period"] for r in frozen["records"]])
            source_path = "/weekly/2026-11-13/sources/" + pool["sources"][0]["id"]
            self.assertEqual(self.api(http, source_path)["raw_text"], source["raw_text"])
            self.api(http, source_path + "x", expected=404)
            self.api(http, "/workspace/records", {"revision": pool["revision"], "changes":[
                {"id": pool["records"][-1]["id"], "status": "excluded"}]})
            service.ensure_weekly()
            updated = self.api(http, "/weekly/2026-11-13")
            self.assertEqual(updated["months"], ["2026-11"])
            self.assertNotEqual(updated, frozen)
            service.ensure_weekly()
            self.assertEqual(self.api(http, "/weekly/2026-11-13"), updated)
            for before in (datetime(2026, 11, 16, 9, tzinfo=TZ), datetime(2026, 11, 20, 14, 59, 59, tzinfo=TZ)):
                with patch.object(store, "clock", return_value=before):
                    pool_now = self.api(http, "/workspace")
                    self.api(http, "/workspace/records", {"revision": pool_now["revision"], "changes": [
                        {"id": pool["records"][-1]["id"], "status": "confirmed"}]})
                    service.ensure_weekly()
                    self.assertEqual(self.api(http, "/weekly/latest"), updated)
                    self.assertEqual(self.api(http, "/weekly/latest")["week_of"], "2026-11-13")
                    pool_now = self.api(http, "/workspace")
                    self.api(http, "/workspace/records", {"revision": pool_now["revision"], "changes": [
                        {"id": pool["records"][-1]["id"], "status": "excluded"}]})
            with patch.object(store, "clock", return_value=datetime(2026, 11, 20, 7, tzinfo=timezone.utc)):
                service.ensure_weekly()
                new = self.api(http, "/weekly/latest")
            self.assertEqual(new["week_of"], "2026-11-20")
            self.assertEqual(new["created_at"], "2026-11-20T15:00:00.000000+08:00")
            self.assertEqual(new["months"], ["2026-11"])
            self.assertEqual(len(self.api(http)["weekly_results"]), 2)
            status, _, blob = request(http, "/sop/api/reconcile/weekly/2026-11-20/export")
            self.assertEqual(status, 200)
            book = openpyxl.load_workbook(BytesIO(blob), read_only=True)
            try:
                headers, values = book["对账基准"].values
                self.assertEqual(values[headers.index("周报日期")], "2026-11-20")
            finally:
                book.close()
        self.clock = lambda: datetime(2026, 11, 28, 0, 5, tzinfo=TZ)
        with self.running() as (http, store):
            self.assertEqual(self.api(http, "/weekly/2026-11-13"), updated)
            service = Reconciliation(store, self.root)
            service.ensure_weekly()
            recovered = self.api(http, "/weekly/latest")
            self.assertEqual(recovered["week_of"], "2026-11-27")
            self.assertEqual(recovered["created_at"], "2026-11-28T00:05:00.000000+08:00")
            with patch.object(store, "clock", return_value=datetime(2026, 11, 29, 20, tzinfo=TZ)):
                service.ensure_weekly()
                self.assertEqual(self.api(http, "/weekly/latest"), recovered)

    def test_save_manual_batch_from_workspace_and_reopen_exports(self):
        from sop.reconcile import Reconciliation

        with self.running() as (http, store):
            service = Reconciliation(store, self.root)
            service.ensure_monthly()
            pool = self.api(http, "/workspace")
            pool = self.api(http, "/workspace/import", {"revision": pool["revision"],
                "source": {"type": "text", "name": "会议核对", "raw_text": "供应计划 81 辆"},
                "records": [self.record("supply_plan", 81)]})
            record, = pool["records"]
            pool = self.api(http, "/workspace/records", {"revision": pool["revision"],
                "changes": [{"id": record["id"], "status": "confirmed"}]})
            body = {"name": "周三例会", "owner": "submitted-name", "request_id": str(uuid4())}
            saved = self.api(http, "/manual", body)
            self.assertEqual(self.api(http, "/manual", body), saved)
            batch = "/manual/" + saved["id"]
            report = self.api(http, batch)
            self.assertEqual((report["name"], report["owner"]), ("周三例会", PRINCIPAL))
            index = self.api(http)
            self.assertEqual([entry["id"] for entry in index["manual_results"]], [saved["id"]])
            self.assertEqual(len(index["monthly_results"]), 1)
            self.api(http, "/workspace/records", {"revision": pool["revision"],
                "changes": [{"id": record["id"], "quantity": 19}]})
            self.assertEqual(self.api(http, batch), report)
            self.assertEqual(self.api(http, batch + "/sources/" + record["source_id"])["raw_text"], "供应计划 81 辆")
            self.api(http, batch + "/sources/unknown", expected=404)
            url = "/sop/api/reconcile" + batch
            self.assertIn("周三例会", request(http, url + "/summary")[2].decode("utf-8-sig"))
            book = openpyxl.load_workbook(BytesIO(request(http, url + "/export")[2]), read_only=True)
            try:
                columns, *rows = list(book["对账结果"].values)
                self.assertIn(81, [row[columns.index("供应计划")] for row in rows])
                self.assertIn(PRINCIPAL, list(book["对账基准"].values)[1])
            finally:
                book.close()
            status, _, logs = request(http, "/sop/api/operations?entity=reconcile")
            self.assertEqual(status, 200)
            entry = next(item for item in json.loads(logs)["items"] if item["subject"] == "周三例会")
            self.assertEqual((entry["owner"], entry["action"]), (PRINCIPAL, "保存当前对账批次"))

    def test_month_end_exports_frozen_forecasts_with_late_actuals(self):
        from sop import demand
        from sop.reconcile import Reconciliation

        sales = json.loads(self.source.read_text(encoding="utf-8"))
        sales.update(sales=[], model_sales=[])
        self.source.write_text(json.dumps(sales), encoding="utf-8")
        self.clock = lambda: datetime(2026, 10, 26, 9, tzinfo=TZ)
        with self.running() as (http, store):
            service = Reconciliation(store, self.root)
            def plan(forecast, revision):
                store.save_plans({"owner": "计划代表", "changes": [{"product_id": "max", "month": "2026-11",
                                  "sop": 1400, "forecast": forecast, "revision": revision}]})

            with patch.object(store, "clock", return_value=datetime(2026, 10, 30, 15, tzinfo=TZ)):
                plan(1550, 0)
                model = next(p["model"] for p in store.read_sales()["products"] if p["id"] == "max")
                service.ensure_weekly()
            with patch.object(store, "clock", return_value=datetime(2026, 10, 31, 23, 59, 59, tzinfo=TZ)):
                plan(1560, 1)
                entries = [{"brand":"智界", "model":model, "plans":[{"month":"2026-11", "sop":1680}]}]
                with patch.object(demand, "_parse", return_value=(None, entries)):
                    demand.import_content(store, b"fixture", base_revision=demand.revision(store), owner="测试")
            with patch.object(store, "clock", return_value=datetime(2026, 11, 1, 0, tzinfo=TZ)):
                plan(1800, 2)
                store.db.execute("UPDATE demand_plans SET quantity=2000")
            with patch.object(store, "clock", return_value=datetime(2026, 11, 13, 15, tzinfo=TZ)):
                group = next(g for g in service.detail("workspace")["result"]["groups"] if g["values"]["demand_plan"] == 2000)
                self.assertEqual(group["opening"]["values"], {"sop_plan":1400, "demand_plan":1680, "rep_forecast":1560})
                self.assertIsNone(group["calculated"]["official_forecast_bias"])
                service.ensure_weekly()
            with patch.object(store, "clock", return_value=datetime(2026, 12, 1, 9, tzinfo=TZ)):
                service.ensure_monthly()
                month_path = "/monthly/2026-11"
                draft = self.api(http, month_path)
                group = next(g for g in draft["result"]["groups"] if g["values"]["demand_plan"] == 2000)
                target = group["target_id"]
                self.assertEqual(draft["status"], "pending")
                self.assertNotIn("rep_sop_gap", group["calculated"])
                self.assertIsNone(group["calculated"]["official_forecast_bias"])
                self.assertIsNone(group["calculated"]["rep_forecast_bias"])

                pool = self.api(http, "/workspace")
                pool = self.api(http, "/workspace/import", {"revision": pool["revision"],
                    "source": {"name": "11月实绩", "type": "text", "raw_text": "交车锁单1500辆"},
                    "records": [{**self.record("locked_orders", 1500), "target_id": target}]})
                record = next(r for r in pool["records"] if r["metric"] == "locked_orders")
                pool = self.api(http, "/workspace/records", {"revision": pool["revision"],
                                "changes": [{"id": record["id"], "status": "confirmed"}]})
                self.api(http, month_path + "/finalize", {"revision": draft["revision"],
                         "review_token": draft["review_token"]}, expected=409)
                reviewed = self.api(http, month_path)
                final = self.api(http, month_path + "/finalize", {"revision": reviewed["revision"],
                                 "review_token": reviewed["review_token"]})
                self.assertEqual((final["status"], final["finalized_by"]), ("final", PRINCIPAL))
                group = next(g for g in final["result"]["groups"] if g["target_id"] == target)
                self.assertEqual(group["calculated"]["official_forecast_bias"], 180)
                self.assertEqual(group["calculated"]["rep_forecast_bias"], 60)
                self.api(http, "/workspace/records", {"revision": pool["revision"],
                         "changes": [{"id": record["id"], "quantity": 1300}]})
                self.assertEqual(self.api(http, month_path), final)
                self.assertEqual(self.api(http, month_path + "/sources/" + record["source_id"])["raw_text"], "交车锁单1500辆")
                self.api(http, month_path + "/sources/unknown", expected=404)
                url = "/sop/api/reconcile" + month_path
                self.assertIn("已定稿", request(http, url + "/summary")[2].decode("utf-8-sig"))
                book = openpyxl.load_workbook(BytesIO(request(http, url + "/export")[2]), read_only=True)
                try:
                    headers, *rows = list(book["对账结果"].values)
                    self.assertNotIn("代表要货与SOP差额", headers)
                    row = next(dict(zip(headers, values)) for values in rows if values[headers.index("官方销量预测偏差")] == 180)
                    self.assertEqual([row[key] for key in ("预测冻结时点（北京时间）", "基准要货计划", "基准代表预测销量")],
                                     ["2026-10-31 24:00", 1680, 1560])
                    self.assertIn("已定稿", list(book["对账基准"].values)[1])
                finally:
                    book.close()

    def test_monthly_input_distinguishes_actuals_from_old_forecasts(self):
        with self.running() as (http, _):
            pool = self.api(http, "/workspace")
            source = {"name":"每日入库", "type":"text", "raw_text":"月内入库"}
            record = {**self.record("inbound_actual", 7), "source_start_date":"2026-11-04"}
            body = {"source": source, "records":[record], "revision":pool["revision"]}
            self.api(http, "/workspace/import", body, expected=400)
            pool = self.api(http, "/workspace/import", {**body, "past_actuals":"planned"})
            self.assertEqual(pool["records"][0]["metric"], "sop_plan")
            body.update(revision=pool["revision"], records=[{**record, "source_start_date":"2026-10-04"}])
            self.api(http, "/workspace/import", {**body, "past_actuals":"confirmed"}, expected=400)

            body["records"] = [{**record, "metric": "sop_plan", "original_metric": "inbound_forecast"}]
            self.api(http, "/workspace/import", body, expected=400)
            pool = self.api(http, "/workspace/import", {**body, "past_actuals":"confirmed"})
            self.assertEqual(pool["records"][-1]["metric"], "inbound_actual")

    def test_inventory_upgrade_keeps_evidence_and_uses_month_end_cutoff(self):
        from sop.reconcile_engine import FORMULAS, METRICS
        with self.running() as (http, store):
            pool = self.api(http, "/workspace")
            old_metrics = {"closing_stock": "期末库存", "opening_stock": "期初库存", "transit": "在途车辆",
                           "inbound_forecast": "预计入库", "custom_arrival": "自定义到货", "custom_stock":"月末库存"}
            old_formulas = {"expected_closing": {"label": "计算期末库存", "terms": ["+opening_stock"]},
                            "custom_free": {"label": "可用量", "terms": ["+closing_stock", "+inbound_forecast"]},
                            "custom_road": {"label": "含在途", "terms": ["+closing_stock", "+transit"]}}
            store.db.execute("UPDATE reconcile_rules SET payload=? WHERE round_id='workspace'",
                             (json.dumps({"metrics":old_metrics, "formulas":old_formulas}),))
            pool = self.api(http, "/workspace")
            self.assertEqual(pool["metrics"], {**METRICS, "custom_arrival": "自定义到货", "custom_stock":"月末库存（历史）"})
            self.assertEqual(set(pool["formulas"]), set(FORMULAS) | {"custom_free"})
            self.assertEqual(pool["formulas"]["custom_free"]["terms"], ["+monthly_stock", "+sop_plan"])
            source = {"name":"旧库存表", "type":"text", "raw_text":"期末库存 37，在途 5"}
            pool = self.api(http, "/workspace/restore", {"revision":pool["revision"], "imports":[{
                "source":source, "records":[self.record("closing_stock", 37), self.record("transit", 5)]}]})
            stock, archived = pool["records"]
            self.assertEqual((stock["metric"], archived["status"], archived["legacy_metric_label"]),
                             ("monthly_stock", "excluded", "在途车辆"))
            pool = self.api(http, "/workspace/records", {"revision":pool["revision"], "changes":[
                {"id":stock["id"], "status":"confirmed"}]})
            self.assertEqual(pool["period_cutoffs"]["2026-11"], "2026-11-30 24:00")
            _, _, blob = request(http, "/sop/api/reconcile/workspace/export")
            with BytesIO(blob) as stream:
                book = openpyxl.load_workbook(stream, read_only=True)
                rows = list(book["对账结果"].values)
                self.assertIn("月末库存", rows[0])
                self.assertNotIn("库存差额（辆）", rows[0])
                self.assertEqual(rows[1][rows[0].index("数据截止（北京时间）")], "2026-11-30 24:00")
                book.close()

    def test_workspace_reuses_legacy_evidence_and_saved_review(self):
        with self.running() as (http, _):
            body = {"name": "历史资料", "start_month":"2026-11", "end_month":"2026-11"}
            source = {"name":"历史消息", "type":"text", "raw_text":"供应 12 辆"}
            record = self.record("supply_plan", 12)
            for _ in range(2):
                path = "/" + self.api(http, body=body)["id"]
                old = self.api(http, path + "/import", {"revision":1, "source":source, "records":[record]})
                self.api(http, path + "/records", {"revision":old["revision"], "changes":[
                    {"id":old["records"][0]["id"], "quantity":20, "status":"confirmed"}]})
            pool = self.api(http, "/workspace")
            self.assertEqual(len(pool["sources"]), 1)
            sole, = pool["records"]
            self.assertEqual((sole["status"], sole["quantity"]), ("confirmed", 20))
            replay = self.api(http, "/workspace/import", {"revision":pool["revision"], "source":source, "records":[record]})
            self.assertEqual((replay["added_sources"], replay["added_records"]), (0, 0))

    def test_frozen_inventory_report_keeps_original_results_and_export(self):
        from sop.reconcile import Reconciliation
        self.clock = lambda: datetime(2026, 11, 13, 15, tzinfo=TZ)
        with self.running() as (http, store):
            service = Reconciliation(store, self.root)
            service.ensure_weekly()
            report = self.api(http, "/weekly/latest")
            # Simulate a frozen report produced before the inventory simplification.
            report.pop("period_cutoffs")
            report.pop("alert_thresholds")
            report["metrics"].pop("monthly_stock")
            report["metrics"]["closing_stock"] = "期末库存"
            report["formulas"]["expected_closing"] = {"label":"计算期末库存", "terms":["+opening_stock"]}
            for group in report["result"]["groups"]:
                group["values"]["closing_stock"] = 30
                group["calculated"]["expected_closing"] = 31
                group["balance"] = {"expected_closing":31, "difference":-1}
            store.db.execute("UPDATE reconcile_weekly_results SET payload=? WHERE week_of=?",
                             (json.dumps(report), report["week_of"]))
            self.assertEqual(self.api(http, "/weekly/latest"), report)
            _, _, blob = request(http, "/sop/api/reconcile/weekly/latest/export")
            book = openpyxl.load_workbook(BytesIO(blob), read_only=True)
            rows = list(book["对账结果"].values)
            self.assertEqual(rows[1][rows[0].index("库存差额（辆）")], -1)
            self.assertEqual(rows[1][rows[0].index("计算期末库存")], 31)
            self.assertNotIn("数据截止（北京时间）", rows[0])
            self.assertNotIn("月末库存", rows[0])
            book.close()

    def test_manual_round_keeps_its_original_inventory_rules(self):
        from sop.reconcile_engine import FORMULAS
        with self.running() as (http, store):
            key = self.api(http, body={"name":"旧批次", "start_month":"2026-11", "end_month":"2026-11"})["id"]
            path = "/" + key
            old = {"metrics":{"closing_stock":"已报期末库存"}, "formulas":{**FORMULAS,
                   "expected_closing":{"label":"计算期末库存",
                                       "terms":["+opening_stock", "+inbound_actual", "-locked_orders", "+adjustments"]}}}
            store.db.execute("UPDATE reconcile_rules SET payload=? WHERE round_id=?", (json.dumps(old), key))
            amounts = {"opening_stock":10, "inbound_actual":3, "locked_orders":2, "adjustments":-1, "closing_stock":8}
            records = [{**self.record(metric, value), "location":"东库"} for metric, value in amounts.items()]
            records.append(self.record("opening_stock", 18))
            detail = self.api(http, path + "/import", {"revision":1, "source":{"name":"旧表", "type":"text",
                                                                               "raw_text":"东库库存核对"}, "records":records})
            self.assertIn("库区", "".join(detail["records"][-1]["confirmation_errors"]))
            detail = self.api(http, path + "/records", {"revision":detail["revision"], "changes":[
                {"id":r["id"], "status":"confirmed"} for r in detail["records"][:-1]]})
            group = next(g for g in detail["result"]["groups"] if g["location"] == "东库")
            self.assertEqual(group["balance"], {"actual_closing":8, "expected_closing":10, "difference":-2, "missing":[]})
            mismatch = next(i for i in detail["result"]["issues"] if i["type"] == "balance_mismatch")
            self.assertEqual(len(mismatch["record_ids"]), 5)
            self.assertNotIn("period_cutoffs", detail)
            _, _, blob = request(http, "/sop/api/reconcile" + path + "/export")
            book = openpyxl.load_workbook(BytesIO(blob), read_only=True)
            header, *rows = list(book["对账结果"].values)
            east = next(r for r in rows if r[header.index("库区")] == "东库")
            self.assertEqual((east[header.index("库存差额（辆）")], east[header.index("已报期末库存")]), (-2, 8))
            self.assertIn("期末库存存在差额", [r[0] for r in book["异常"].values])
            book.close()
            pool = self.api(http, "/workspace")
            self.assertEqual(set(pool["formulas"]), set(FORMULAS))
            self.assertIn("monthly_stock", pool["metrics"])
            self.assertTrue(any(r["metric"] == "monthly_stock" and r["status"] == "confirmed" for r in pool["records"]))

    def test_round_reuses_sop_shows_conflict_exports_and_persists(self):
        with self.running() as (http, store):
            def save_plan(quantity, revision):
                store.save_plans({"owner": "plan", "changes": [{"product_id": "max", "month": "2026-11",
                                                                "sop": quantity, "forecast": None, "revision": revision}]})

            save_plan(3000, 0)
            snapshot = store.manual_snapshot("确认版")["snapshot"]["id"]
            round_id = self.api(http, body={"name": "月度核对", "owner": "forged", "start_month": "2026-11",
                                            "end_month": "2026-11", "snapshot_id": str(snapshot)})["id"]
            path = "/" + round_id
            round_ = self.api(http, path)
            self.assertEqual(round_["owner"], PRINCIPAL)
            target = next(target["id"] for target in round_["targets"] if target["level"] == "model")

            def model_group(detail):
                return next(group for group in detail["result"]["groups"] if group["target_id"] == target)

            self.assertEqual(model_group(round_)["values"]["locked_orders"], 1500)
            save_plan(3200, 1)
            self.assertEqual(model_group(self.api(http, path))["values"]["sop_plan"], 3000)
            xlsx = self.docs / "供应.xlsx"
            book = openpyxl.Workbook()
            book.active.append(["车型", "2026-11", "供应量"])
            book.active.append(["R7 2027款", "2026-11", 2600])
            book.save(xlsx)
            shared = self.api(http, "/shared")["files"][0]
            import_body = {"revision": round_["revision"], "source": {"name": "供应.xlsx", "type": "excel", "shared_id": shared["id"]},
                           "records": [{**self.record("supply_plan", 2600), "status": "confirmed"}]}
            round_ = self.api(http, path + "/import", import_body)
            record = round_["records"][0]
            self.assertEqual((record["status"], record["target_id"]), ("pending", target))
            self.assertIsNone(model_group(round_)["supply_gap"])
            self.assertEqual(self.api(http, path + "/import", {**import_body, "revision": round_["revision"]})["added_records"], 0)
            self.api(http, path + "/records", {"revision": 1, "changes": [{"id": record["id"], "status": "confirmed"}]}, 409)
            round_ = self.api(http, path + "/records", {"revision": round_["revision"],
                                                         "changes": [{"id": record["id"], "status": "confirmed"}]})
            self.assertEqual(model_group(round_)["supply_gap"], 400)
            self.assertEqual(request(http, "/sop/api/reconcile" + path + "/sources/" + record["source_id"] + "/download")[2], xlsx.read_bytes())
            round_ = self.api(http, path + "/import", {"revision": round_["revision"],
                "source": {"name": "计划群消息", "type": "text", "raw_text": "11月SOP计划 2800 辆"},
                "records": [self.record("sop_plan", 2800)]})
            competing = round_["records"][-1]
            round_ = self.api(http, path + "/records", {"revision": round_["revision"],
                                                         "changes": [{"id": competing["id"], "status": "confirmed"}]})
            self.assertEqual(model_group(round_)["baseline_values"]["sop_plan"], 3000)
            self.assertIsNone(model_group(round_)["supply_gap"])
            self.assertTrue(any(issue["type"] == "source_conflict" for issue in round_["result"]["issues"]))
            round_ = self.api(http, path + "/records", {"revision": round_["revision"],
                                                         "changes": [{"id": competing["id"], "status": "excluded"}]})
            code, _, blob = request(http, "/sop/api/reconcile" + path + "/export")
            self.assertEqual(code, 200)
            with BytesIO(blob) as stream:
                exported = openpyxl.load_workbook(stream)
                self.assertEqual(exported.sheetnames, ["对账结果", "异常", "资料明细", "对账基准"])
                evidence = [cell for row in exported["资料明细"] for cell in row if cell.value == "=1+1"]
                self.assertTrue(evidence)
                self.assertTrue(all(cell.data_type == "s" for cell in evidence))
                exported.close()
            self.assertIn("400", request(http, "/sop/api/reconcile" + path + "/summary")[2].decode("utf-8-sig"))
            round_ = self.api(http, path + "/baseline", {"revision": round_["revision"], "snapshot_id": ""})
            self.assertEqual(model_group(round_)["supply_gap"], 600)
            self.assertEqual(round_["baseline_version"], 2)
            # A previously selected shared version must not resolve to updated bytes.
            xlsx.write_bytes(b"changed")
            self.api(http, path + "/import", {**import_body, "revision": round_["revision"]}, 400)

        with self.running() as (http, store):
            self.assertEqual(model_group(self.api(http, path))["supply_gap"], 600)
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM reconcile_baselines WHERE round_id=?", (round_id,)).fetchone()[0], 2)
