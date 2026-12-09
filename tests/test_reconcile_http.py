"""Exercise reconciliation over the same gateway used by the workbench."""
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

import openpyxl

from server import make_handler
from sop.gateway import GatewayConfig
from sop.store import SOPStore, TZ
from tests.test_portal_gateway import KEY, ORIGIN, PRINCIPAL, request


class ReconcileHTTPTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.orders = self.root / "订单汇总"
        self.orders.mkdir()
        self.docs = self.root / "对账资料"
        self.docs.mkdir()
        self.rules = self.root / "shared_config.py"
        self.rules.write_text("MERGE_GROUPS = {}", encoding="utf-8")
        self.source = self.root / "sales.json"
        self.source.write_text(json.dumps({
            "products": [{"id": "max", "brand": "智界", "model": "R7", "generation": "智界 R7 2027款", "version": "Max"}],
            "sales": [{"product_id": "max", "month": "2026-11", "metric": "locked_orders", "value": 900}],
            "model_sales": [{"brand": "智界", "model": "R7", "generation": "智界 R7 2027款", "month": "2026-11",
                             "metric": "locked_orders", "value": 1500}],
        }), encoding="utf-8")
        self.clock = lambda: datetime(2026, 11, 10, 9, tzinfo=TZ)
        environment = patch.dict("os.environ", {"SOP_SHARED_CONFIG": str(self.rules), "SOP_SOURCE_DIR": str(self.orders),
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

    def test_workspace_accepts_multiple_months_and_freezes_once_per_week(self):
        from sop.reconcile import Reconciliation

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
            self.assertEqual(frozen["week_of"], "2026-11-09")
            self.assertEqual(frozen["months"], ["2026-11", "2027-03"])
            self.assertNotIn("2026-10", [r["period"] for r in frozen["records"]])
            source_path = "/weekly/2026-11-09/sources/" + pool["sources"][0]["id"]
            self.assertEqual(self.api(http, source_path)["raw_text"], source["raw_text"])
            self.api(http, source_path + "x", expected=404)
            self.api(http, "/workspace/records", {"revision": pool["revision"], "changes":[
                {"id": pool["records"][-1]["id"], "status": "excluded"}]})
            service.ensure_weekly()
            self.assertEqual(self.api(http, "/weekly/2026-11-09"), frozen)
            with patch.object(store, "clock", return_value=datetime(2026, 11, 16, 0, 1, tzinfo=TZ)):
                service.ensure_weekly()
                new = self.api(http, "/weekly/latest")
            self.assertEqual(new["week_of"], "2026-11-16")
            self.assertEqual(new["months"], ["2026-11"])
            self.assertEqual(len(self.api(http)["weekly_results"]), 2)
            self.assertEqual(request(http, "/sop/api/reconcile/weekly/2026-11-16/export")[0], 200)
        with self.running() as (http, _):
            self.assertEqual(self.api(http, "/weekly/2026-11-09"), frozen)

    def test_monthly_input_distinguishes_actuals_from_old_forecasts(self):
        with self.running() as (http, _):
            pool = self.api(http, "/workspace")
            source = {"name":"每日入库", "type":"text", "raw_text":"月内入库"}
            record = {**self.record("inbound_actual", 7), "source_start_date":"2026-11-04"}
            body = {"source": source, "records":[record], "revision":pool["revision"]}
            self.api(http, "/workspace/import", body, expected=400)
            pool = self.api(http, "/workspace/import", {**body, "past_actuals":"planned"})
            self.assertEqual(pool["records"][0]["metric"], "inbound_forecast")
            body.update(revision=pool["revision"], records=[{**record, "source_start_date":"2026-10-04"}])
            self.api(http, "/workspace/import", {**body, "past_actuals":"confirmed"}, expected=400)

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
