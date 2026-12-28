import json
import tempfile
import unittest
from tests import write_rules
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from sop.reconcile import Reconciliation
from sop.store import ConflictError, SOPStore, TZ, ValidationError


class ManualReportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        rules = self.root / "rules.sqlite3"
        write_rules(rules, {})
        env = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(rules)})
        env.start()
        self.addCleanup(env.stop)
        self.sales_file = self.root / "sales.json"
        self.sales = {"products":[{"id":"a", "brand":"A", "model":"M", "version":"Pro"}],
                      "sales":[{"product_id":"a", "month":"2026-12", "metric":"locked_orders", "value":40}]}
        self.sales_file.write_text(json.dumps(self.sales), encoding="utf-8")
        self.service = self.connect()
        self.body = {"owner":"资料负责人", "name":"年终复核", "request_id":str(uuid4())}

    def connect(self):
        store = SOPStore(self.root / "test.db", self.sales_file, lambda: datetime(2026, 12, 10, 12, tzinfo=TZ))
        self.addCleanup(store.close)
        return Reconciliation(store, self.root)

    def test_plan_metrics_only_confirmed_monthly_values(self):
        pool = self.service.detail("workspace")
        model = next(t["id"] for t in pool["targets"] if t["level"] == "model")
        rows = [{"source_ref": str(i), "model": "M", "target_id": target, "period": "2026-12",
                 "granularity": "month", "metric": metric, "quantity": quantity, "scope": "total"}
                for i, (target, metric, quantity) in enumerate([
                    (model, "monthly_stock", 0), ("a", "monthly_stock", 8), ("a", "demand_plan", 42)])]
        pool = self.service.import_sources("workspace", {"owner":"录入", "revision":pool["revision"],
            "source":{"type":"text", "name":"盘点", "raw_text":"库存和要货"}, "records":rows})
        self.assertEqual(self.service.plan_metrics(self.sales), [])
        before = self.service.plan_metrics_revision()
        self.service.update_records("workspace", {"owner":"审核", "revision":pool["revision"], "changes":[
            {"id":r["id"], "status":"confirmed"} for r in pool["records"]]})
        self.assertGreater(self.service.plan_metrics_revision(), before)
        metrics = {r["metric"]: r for r in self.service.plan_metrics(self.sales)}
        self.assertEqual(metrics["monthly_stock"]["quantity"], 0)
        self.assertEqual(metrics["demand_plan"]["versions"], {"a":42})

    def test_snapshot_freezes_shared_evidence_including_pending_and_unparsed_sources(self):
        pool = self.service.detail("workspace")
        rows = [{"source_ref":month, "model":"M", "target_id":"a", "period":month, "granularity":"month",
                 "metric":"monthly_stock", "quantity":amount, "scope":"total"}
                for month, amount in (("2026-11", 12), ("2027-02", 4))]
        pool = self.service.import_sources("workspace", {"owner":"录入", "revision":pool["revision"],
            "source":{"type":"text", "name":"分月盘点", "raw_text":"月末库存12；4"}, "records":rows})
        pool = self.service.update_records("workspace", {"owner":"审核", "revision":pool["revision"], "changes":[
            {"id":pool["records"][0]["id"], "status":"confirmed"}]})
        pool = self.service.import_sources("workspace", {"owner":"录入", "revision":pool["revision"],
            "source":{"type":"excel", "name":"盘点原件.csv", "content_base64":"YSxiCg=="}, "records":[]})
        created = self.service.create_manual(self.body)
        report = self.service.manual(created["id"])
        self.assertEqual((report["manual_id"], report["name"], report["owner"]),
                         (created["id"], self.body["name"], self.body["owner"]))
        self.assertEqual(report["months"], ["2026-11", "2026-12", "2027-02"])
        self.assertEqual(report["result"], pool["result"])
        self.assertEqual(report["sources"], pool["sources"])
        self.assertEqual(report["metrics"], pool["metrics"])
        self.assertEqual(report["formulas"], pool["formulas"])
        self.assertEqual([r["status"] for r in report["records"] if r["metric"] == "monthly_stock"],
                         ["confirmed", "pending"])
        self.assertTrue(any(r.get("baseline") and r["quantity"] == 40 for r in report["records"]))
        self.assertFalse(any(g["period"] == "2027-02" for g in report["result"]["groups"]))
        self.assertEqual(self.service.source("workspace", report["sources"][0]["id"], download=True)[2], b"a,b\n")
        self.sales["sales"][0]["value"] = 96
        self.sales_file.write_text(json.dumps(self.sales), encoding="utf-8")
        live = self.service.update_records("workspace", {"owner":"审核", "revision":pool["revision"], "changes":[
            {"id":pool["records"][1]["id"], "status":"confirmed"}]})
        self.assertNotEqual(live["result"], report["result"])
        restarted = self.connect()
        self.assertEqual(restarted.manual(created["id"]), report)
        self.assertEqual(restarted.create_manual(self.body), created)
        index = restarted.index()
        self.assertEqual([r["id"] for r in index["manual_results"]], [created["id"]])
        self.assertEqual([index[k] for k in ("rounds", "weekly_results", "monthly_results")], [[], [], []])
        action, owner, audit = self.service.db.execute(
            "SELECT action,owner,payload FROM reconcile_audit WHERE round_id=?", ("manual:" + created["id"],)).fetchone()
        self.assertEqual((action, owner, json.loads(audit)["months"]), ("create", self.body["owner"], report["months"]))

    def test_archived_missing_titles_only_use_saved_evidence(self):
        key = self.service.create_manual(self.body)["id"]
        report = self.service.manual(key)
        group = next(g for g in report["result"]["groups"] if g["target_id"] == "a")
        report["result"]["issues"] = [
            {"id":"f", "group_key":group["key"], "type":"missing_data", "title":"关键数据缺失",
             "view":"forecast", "detail":"缺少月初快照。"},
            {"id":"c", "group_key":group["key"], "type":"missing_data", "title":"关键数据缺失",
             "view":"change", "detail":"对账时缺少SOP 计划、代表预测。"}]
        payload = json.dumps(report)
        db = self.service.db
        db.execute("UPDATE reconcile_manual_results SET payload=? WHERE id=?", (payload,key))
        saved = self.service.manual(key)
        self.assertEqual([i["title"] for i in saved["result"]["issues"]], ["缺少月初快照", "缺少计划代表预测销量"])
        self.assertEqual([i["view"] for i in saved["result"]["issues"]], ["forecast", "forecast_live"])
        self.assertEqual(saved["result"]["stats"]["issue_count"], 2)
        self.assertEqual(saved["result"]["issues"][1]["missing_metrics"], ["rep_forecast"])
        self.assertNotIn("SOP", saved["result"]["issues"][1]["detail"])
        self.assertIn("计划代表预测销量", saved["result"]["issues"][0]["detail"])
        self.assertNotIn("要货计划", saved["result"]["issues"][0]["detail"])
        self.assertEqual(saved["result"]["groups"], report["result"]["groups"])
        self.assertEqual(db.execute("SELECT payload FROM reconcile_manual_results WHERE id=?", (key,)).fetchone()[0], payload)

        issue = report["result"]["issues"][0]
        issue.update(title="缺少计划代表预测销量的冻结值", missing_metrics=["rep_forecast"])
        for opening, expected in [
                ({"reason":"缺少月初快照"}, "缺少月初快照"),
                ({"snapshot_id":9, "values":{}}, "月初快照未记录计划代表预测销量"),
                ({"snapshot_id":9, "missing":{"rep_forecast":"晚于冻结时点"}}, "代表预测晚于冻结日")]:
            group["opening"] = opening
            issue["detail"] = opening.get("reason", "计划代表预测销量 · 未留存冻结值") + "。"
            payload = json.dumps(report)
            db.execute("UPDATE reconcile_manual_results SET payload=? WHERE id=?", (payload,key))
            self.assertEqual(self.service.manual(key)["result"]["issues"][0]["title"], expected)
            self.assertEqual(db.execute("SELECT payload FROM reconcile_manual_results WHERE id=?", (key,)).fetchone()[0], payload)

        issue.update(title="月初快照未记录要货计划。计划代表预测销量的资料日期晚于冻结时点",
                     missing_metrics=["demand_plan"])
        payload = json.dumps(report)
        db.execute("UPDATE reconcile_manual_results SET payload=? WHERE id=?", (payload,key))
        saved = self.service.manual(key)["result"]["issues"][0]
        self.assertEqual(saved["title"], "月初快照未记录要货计划。代表预测晚于冻结日")
        self.assertEqual(saved["missing_metrics"], ["demand_plan"])
        self.assertEqual(db.execute("SELECT payload FROM reconcile_manual_results WHERE id=?", (key,)).fetchone()[0], payload)

    def test_saved_plan_and_forecast_checks_keep_separate_evidence(self):
        self.service.store.save_plans({"owner":"计划员", "changes":[
            {"product_id":"a", "month":"2026-12", "sop":10, "forecast":None, "revision":0}]})
        key = self.service.create_manual(self.body)["id"]
        report = self.service.manual(key)
        group = next(g for g in report["result"]["groups"] if g["target_id"].startswith("model:"))
        common = {"view":"change", "group_key":group["key"]}
        report["result"]["issues"] = [
            {**common, "id":"m", "type":"missing_data", "title":"缺少SOP计划量、要货计划、计划代表预测销量",
             "missing_metrics":["sop_plan","demand_plan","rep_forecast"], "detail":"截至取数日没有已确认的SOP计划量、要货计划、计划代表预测销量。"},
            {**common, "id":"z", "type":"zero_baseline", "title":"零基准有差异",
             "detail":"上月一级计委结论为 0，SOP 计划 10 辆。官方预测为 0，代表预测 5 辆。不计算偏差率。"},
            {**common, "id":"d", "type":"demand_plan_deviation", "title":"销量预测与 SOP 计划偏离"}]
        payload = json.dumps(report)
        db = self.service.db
        db.execute("UPDATE reconcile_manual_results SET payload=? WHERE id=?", (payload,key))
        saved = self.service.manual(key)["result"]["issues"]
        self.assertEqual(len({i["id"] for i in saved}), 5)
        self.assertEqual([i["title"] for i in saved if i["view"] == "change"], ["缺少SOP计划量", "零基准有差异"])
        self.assertEqual([i["title"] for i in saved if i["view"] == "forecast_live"],
                         ["缺少要货计划、计划代表预测销量", "零基准有差异", "销量预测与 SOP 计划偏离"])
        self.assertIn("计委", saved[2]["detail"])
        self.assertNotIn("预测", saved[2]["detail"])
        self.assertNotIn("计委", saved[3]["detail"])
        self.assertEqual(db.execute("SELECT payload FROM reconcile_manual_results WHERE id=?", (key,)).fetchone()[0], payload)

    def test_duplicate_concurrent_requests_across_connections(self):
        second = self.connect()
        barrier = Barrier(2)
        def create(service):
            barrier.wait(timeout=5)
            return service.create_manual(self.body)
        with ThreadPoolExecutor(2) as executor:
            first, repeated = executor.map(create, [self.service, second])
        self.assertEqual(first, repeated)
        self.assertEqual(len(self.service.index()["manual_results"]), 1)
        for change in ({"name":"重复编号"}, {"owner":"其他提交人"}):
            with self.assertRaises(ConflictError):
                second.create_manual({**self.body, **change})
        another = self.service.create_manual({**self.body, "request_id":str(uuid4())})
        self.assertNotEqual(another["id"], first["id"])
        self.assertEqual(len(self.service.index()["manual_results"]), 2)

    def test_invalid_creation_has_no_side_effects(self):
        for change in ({"name":" "}, {"name":"A" * 121}, {"owner":""}, {"request_id":""}, {"request_id":[]}, {"request_id":None}):
            with self.assertRaises(ValidationError):
                self.service.create_manual({**self.body, **change})
        self.assertEqual(self.service.index()["manual_results"], [])
        with self.assertRaises(ValidationError):
            self.service.manual("missing")
