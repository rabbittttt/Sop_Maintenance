"""Backdated entries are separate from live plan edits and actual receipt corrections."""
from datetime import timedelta
import unittest
import uuid

from sop.backup import SnapshotBackup
from sop.committee_adjustments import adjustment_report
from sop.history_entry import save
from sop.operations import list_operations
from sop.reconcile_baseline import capture_baseline
from sop.store import ValidationError
from tests import test_committee_decisions as fixtures


class HistoricalEntriesTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CommitteeDecisionsTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.store
        self.model = self.f.older_r7

    def body(self, kind="sop", **overrides):
        state = self.store.state()
        body = dict(request_id=str(uuid.uuid4()), kind=kind, owner="client",
                    base_revision=state["committee"]["base_revision"],
                    generation_signature=state["generation_view"]["signature"],
                    changes=[dict(model_key=self.model, month="2026-10", quantity=110)])
        if kind == "sop":
            body.update(business_date="2026-08-01", label="八月版")
        else:
            body.update(committee=dict(period="2026-09", meeting_date="2026-09-05", meeting_no=1, level=3))
        return {**body, **overrides}

    def submit(self, body):
        return save(self.store, body, "tester")

    def test_sop_version_is_audited_replay_safe_and_not_live(self):
        db = self.store.db
        def live():
            return [tuple(row) for row in db.execute("SELECT * FROM plans ORDER BY product_id,month")]
        before = live()
        body = self.body(changes=[dict(model_key=self.model, month=self.f.target, quantity=0)])
        saved = self.submit(body)
        self.assertEqual(saved, self.submit(body))
        self.assertEqual(len(self.store.snapshots()["items"]), 1)
        snapshot = self.store.get_snapshot(saved["snapshot_id"])
        self.assertEqual(snapshot["snapshot"]["kind"], "backfill")
        self.assertEqual(snapshot["snapshot"]["business_date"], "2026-08-01")
        self.assertEqual(snapshot["snapshot"]["created_at"][:10], "2026-11-09")
        self.assertEqual(snapshot["plans"][0]["sop"], 0)
        self.assertEqual(snapshot["plans"][0]["owner"], "tester")
        self.assertEqual(snapshot["meta"]["months"], [self.f.target])
        self.assertEqual(before, live())
        self.assertFalse(self.store.committee_decisions()["items"])
        self.assertFalse(self.store.state()["receipt_actuals"])
        log = list_operations(self.store, "plan")["items"]
        item = next(i for i in log if i["action"] == "补录SOP计划")
        self.assertNotIn("plan_event", item)
        self.assertEqual(item["owner"], "tester")
        self.assertEqual(SnapshotBackup(self.store).path_for(snapshot["snapshot"]).suffix, ".xlsx")
        baseline = capture_baseline(self.store, self.f.target, self.f.target, saved["snapshot_id"])
        sop = [r for r in baseline["records"] if r["metric"] == "sop_plan" and r.get("quantity") is not None]
        self.assertEqual([(r["quantity"], r["as_of"]) for r in sop], [(0, "2026-08-01")])
        with self.assertRaises(ValidationError):
            self.submit(dict(body, label="其他"))

    def test_backfill_matching_receipts_and_pre_meeting_reference(self):
        self.submit(self.body())
        self.submit(self.body(business_date="2026-09-05", changes=[
            dict(model_key=self.model, month="2026-10", quantity=999)]))
        self.submit(self.body(business_date="2026-09-04", changes=[
            dict(model_key=self.f.s7, month="2026-10", quantity=130)]))
        self.assertFalse(self.store.matching("2026-10", "智界", "R7 2026款")["complete_weeks"])
        record = self.submit(self.body("committee", changes=[
            dict(model_key=self.model, month="2026-10", quantity=100)]))
        self.store.save_receipts({"scope":"model", "owner":"tester", "changes":[
            dict(model_key=self.model, month="2026-10", quantity=90, status="settled", revision=0)]})
        scores = self.store.matching("2026-10", "智界", "R7 2026款")
        for row in scores["rows"]:
            if row["business_date"] < "2026-09-05":
                self.assertIsNone(row["plan"])
            else:
                self.assertEqual((row["plan"], row["actual"], row["match"]), (100,90,90))
                self.assertEqual(row["decision_ids"], [record["decision_id"]])
        row = adjustment_report(self.store)["series"][0]
        self.assertEqual((row["initial"],row["final"],row["receipt"],row["net"]), (110,100,90,10))
        self.assertEqual(row["steps"][1]["basis"], "含补录")
        self.assertEqual(list_operations(self.store,"committee")["items"][0]["action"], "补录计委决策")

    def test_sparse_committee_import_only_fills_explicit_cells(self):
        changes = [dict(model_key=self.model, month="2026-10", quantity=0),
                   dict(model_key=self.f.parent_model, month="2026-12", quantity=220)]
        body = self.body("committee", changes=changes)
        result = self.submit(body)
        self.assertEqual(result, self.submit(body))
        detail = self.store.get_committee_decision(result["decision_id"])
        self.assertEqual(detail["decision"]["owner"], "tester")
        self.assertEqual({(a["model_key"],a["month"],a["sop"]) for a in detail["amounts"]},
                         {(self.model,"2026-10",0),(self.f.parent_model,"2026-12",220)})
        with self.assertRaisesRegex(ValidationError, "同次计委"):
            self.submit(self.body("committee", changes=changes))
        self.submit(self.body("committee", changes=[dict(model_key=self.model, month="2026-12", quantity=75)]))
        self.assertEqual(len(self.store.committee_decisions()["items"]), 2)

    def test_original_snapshot_wins_over_later_backfill(self):
        self.store.manual_snapshot("原留档")
        self.f.now += timedelta(days=2)
        self.submit(self.body(business_date="2026-11-09", changes=[
            dict(model_key=self.model, month=self.f.target, quantity=222)]))
        self.submit(self.body("committee",committee=dict(period="2026-11", meeting_date="2026-11-10", meeting_no=1, level=2),
                              changes=[dict(model_key=self.model, month=self.f.target, quantity=170)]))
        row = adjustment_report(self.store)["series"][0]
        self.assertEqual(row["initial"],100)
        self.assertNotIn("补录",row["steps"][0]["flags"])

    def test_invalid_mixed_rows_and_stale_catalog_are_atomic(self):
        one = self.body()["changes"][0]
        for body in (self.body(business_date="2027-09-01"), self.body(generation_signature="stale"),
                     self.body("committee", base_revision="stale"), self.body("committee",changes=[one,one]),
                     self.body(changes=[one,dict(one,month="2026-11",quantity=2.2)]),
                     self.body("committee",changes=[one,dict(one,model_key="unknown")]),
                     self.body("committee",committee=dict(level=2,period="2026-09",meeting_date="2026-12-09",meeting_no=1))):
            with self.subTest(body=body),self.assertRaises(ValidationError):
                self.submit(body)
        self.assertFalse(self.store.snapshots()["items"])
        self.assertFalse(self.store.committee_decisions()["items"])
