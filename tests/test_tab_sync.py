"""Changes observable across tabs must not change frozen reports or edit guards."""
from datetime import datetime
import json
import unittest
from uuid import uuid4

from server import view_revisions
from sop import committee
from sop.committee_adjustments import adjustment_report
from sop.committee_delete import delete_decision
from sop.reconcile import Reconciliation
from sop.store import TZ
from tests import test_committee_decisions as fixtures


class TabSyncTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CommitteeDecisionsTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.store

    def test_snapshot_sales_and_reconciliation_refresh_independently_of_plan_edits(self):
        store = self.store
        edit_revision = store.data_revision()
        before = view_revisions(store)
        store.manual_snapshot("共享快照")
        snapshots = view_revisions(store)
        self.assertGreater(snapshots["snapshots"], before["snapshots"])
        self.assertEqual(snapshots["sales"], before["sales"])
        data = json.loads(self.f.source.read_text(encoding="utf-8"))
        data["sales"] = [{"product_id": "s9", "metric": "locked_orders", "month": self.f.target, "value": 55}]
        self.f.source.write_text(json.dumps(data), encoding="utf-8")
        store.record_sales()
        sales = view_revisions(store)
        self.assertGreater(sales["sales"], snapshots["sales"])
        self.assertEqual(sales["snapshots"], snapshots["snapshots"])
        service = Reconciliation(store, self.f.root)
        service.detail("workspace")
        initial = view_revisions(store)
        report = {"request_id": str(uuid4()), "owner": "测试", "name": "手动对账"}
        service.create_manual(report)
        saved = view_revisions(store)
        self.assertNotEqual(initial["reconcile"], saved["reconcile"])
        service.create_manual(report)
        self.assertEqual(view_revisions(store), saved)
        self.assertEqual(store.data_revision(), edit_revision)

    def test_meeting_date_edit_and_deletion_update_live_views_and_preserve_archives(self):
        f, store = self.f, self.store
        f.now = datetime(2026, 11, 20, 16, tzinfo=TZ)
        service = Reconciliation(store, f.root)
        did = f.dated("2026-11-11", [], scope="models", models=[f.s9], end_month=f.target)["committee"]["id"]

        def meeting(report):
            group = next(g for g in report["result"]["groups"] if g["period"] == f.target
                         and "S9" in g["model"] and "plan_change" in g)
            return group["plan_change"]["current_month_latest"]["meeting_date"]

        def verify(expected):
            service.ensure_weekly()
            self.assertEqual(meeting(service.detail("workspace")), expected)
            self.assertEqual(meeting(service.weekly("latest")), expected)
            decisions = store.matching(f.target, brand="享界")["decisions"]
            self.assertEqual(str(did) in decisions, expected is not None)
            rows = adjustment_report(store)["series"]
            self.assertEqual([s["day"] for r in rows for s in r["steps"] if s.get("level")], [expected] if expected else [])
            self.assertEqual(f.saved_plan("s9"), 75)

        verify("2026-11-11")
        first = view_revisions(store)
        decision = store.get_committee_decision(did)
        committee.save_meeting_date(store, {"id": did, "date_revision": decision["decision"]["date_revision"],
                                            "meeting_date": "2026-11-14", "owner": "复核"})
        verify("2026-11-14")
        self.assertNotEqual(first["reconcile"], view_revisions(store)["reconcile"])
        delete_decision(store, {"id": did, "revision": store.get_committee_decision(did)["delete_revision"]},
                        "测试管理员", admin=True)
        verify(None)
        service.ensure_weekly()
        archived = store.db.execute("SELECT payload FROM reconcile_weekly_archive ORDER BY id")
        self.assertEqual([meeting(json.loads(row[0])) for row in archived], ["2026-11-11", "2026-11-14"])
