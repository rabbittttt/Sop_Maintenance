"""End-to-end ledger invariants for historical quantity changes."""
import unittest
import uuid
from datetime import datetime

from sop import committee_backfill, corrections, history_entry
from sop.operations import list_operations
from sop.store import ConflictError, SOPStore, TZ, ValidationError
from sop.weekly_maintenance import status
from tests import test_committee_decisions as fixtures


class CorrectionsTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CommitteeDecisionsTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.s = self.f.store
        self.day(10)

    def day(self, day):
        self.f.now = datetime(2026, 12, day, 12, tzinfo=TZ)

    def ordinary(self, value):
        self.s.save_grid_batch(self.f.body(changes=[self.f.edit("s9", value)]))
        return self.s.history("s9", self.f.target)["items"][0]["id"]

    def decide(self, value, day=10):
        return self.f.dated(f"2026-12-{day:02d}", [self.f.edit("s9", value)], scope="models",
                            models=[self.f.s9], end_month=self.f.target)["committee"]["id"]

    def body(self, kind, entry, value, match=None):
        data = corrections.preview(self.s,kind,entry,"复核人",True)
        cell = next(i for i,c in enumerate(data["cells"]) if match is None or match(c))
        change = {"index":cell}
        if value is not None:
            change["sop"] = value
        return {"kind":kind,"id":entry,"action":"edit" if value is not None else "void",
                "base_revision":data["base_revision"],"reason":"原凭证复核","changes":[change]}

    def fix(self, kind, entry, value, match=None):
        return corrections.save(self.s,self.body(kind,entry,value,match),"复核人",True)

    def test_older_change_then_later_void_preserves_corrected_predecessor(self):
        did = self.decide(400)
        self.day(20)
        eid = self.ordinary(500)
        self.day(25)
        self.assertEqual(self.fix("committee",did,450)["live_count"],0)
        self.assertEqual(self.f.saved_plan("s9"),500)
        self.assertEqual([self.f.daily_plan("2026-12-"+d) for d in ("09","10","19","20")],[75,450,450,500])
        self.assertEqual(self.f.amounts()[(1,self.f.s9,self.f.target)],450)
        self.assertEqual(self.s.get_committee_decision(did)["batch_amounts"][0]["sop"],450)
        self.fix("plan",eid,550)
        self.assertEqual(self.f.saved_plan("s9"),550)
        self.fix("plan",eid,None)
        self.assertEqual(self.f.saved_plan("s9"),450)
        self.fix("committee",did,None)
        self.assertEqual(self.f.saved_plan("s9"),75)
        self.assertEqual(self.s.get_committee_decision(did)["amounts"],[])
        self.assertNotIn((1,self.f.s9,self.f.target),self.f.amounts())
        self.assertEqual(self.s.db.execute("SELECT sop FROM committee_amounts WHERE decision_id=?",(did,)).fetchone()[0],400)
        self.assertEqual(self.f.daily_plan("2026-12-21"),75)
        self.assertTrue(any("作废" in item["action"] for item in list_operations(self.s)["items"]))

    def test_void_unchanged_confirmation_reveals_previous_correction(self):
        older = self.decide(400)
        self.day(20)
        f = self.f
        later = f.dated("2026-12-20", [], scope="models", models=[f.s9], end_month=f.target)["committee"]["id"]
        self.day(25)
        self.fix("committee", older, 450)
        self.assertEqual((f.daily_plan("2026-12-19"), f.saved_plan("s9")), (450, 400))
        self.fix("committee", later, None)
        self.assertEqual((f.daily_plan("2026-12-21"), f.saved_plan("s9")), (450, 450))

    def test_older_dated_entry_does_not_change_later_decision_or_live_revision(self):
        self.day(20)
        latest = self.decide(500,20)
        self.day(25)
        older = self.decide(400)
        baseline = self.s.history("s9", self.f.target)
        self.fix("committee",older,420)
        self.assertEqual(self.f.daily_plan("2026-12-13"),420)
        self.assertEqual(self.s.history("s9",self.f.target),baseline)
        self.assertEqual(self.f.amounts()[(1,self.f.s9,self.f.target)],500)
        self.fix("committee",latest,None)
        self.assertEqual(self.f.saved_plan("s9"),420)
        self.assertEqual(self.f.amounts()[(1,self.f.s9,self.f.target)],420)
        self.s.close()
        self.s = self.f.store = SOPStore(self.f.db_path,self.f.source,lambda:self.f.now)
        self.assertEqual(self.f.daily_plan("2026-12-23"),420)
        self.assertEqual(self.f.saved_plan("s9"),420)

    def test_partial_ordinary_and_same_day_order_and_stale_write(self):
        self.s.save_grid_batch(self.f.body(changes=[self.f.edit("s9",200),self.f.edit("r7-pro",300)]))
        eid = self.s.history("s9",self.f.target)["items"][0]["id"]
        old = self.body("plan",eid,0,lambda c:c["product_id"]=="r7-pro")
        with self.assertRaises(corrections.CorrectionDenied):
            corrections.save(self.s,{**old,"owner":"计委记录人"},"其他人")
        self.ordinary(800)
        with self.assertRaises(ConflictError):
            corrections.save(self.s,old,"计委记录人")
        self.fix("plan",eid,0,lambda c:c["product_id"]=="r7-pro")
        self.fix("plan",eid,111,lambda c:c["product_id"]=="s9")
        self.assertEqual((self.f.saved_plan("s9"),self.f.saved_plan("r7-pro")),(800,0))
        self.fix("plan",eid,None,lambda c:c["product_id"]=="r7-pro")
        self.assertEqual((self.f.saved_plan("s9"),self.f.saved_plan("r7-pro")),(800,80))

    def test_standalone_backfill_corrects_total_without_changing_versions(self):
        state = self.s.state()
        f = self.f
        req = {"request_id":str(uuid.uuid4()),"kind":"committee","base_revision":state["committee"]["base_revision"],
               "generation_signature":state["generation_view"]["signature"],
               "committee":{"period":"2026-12","meeting_date":"2026-12-10","meeting_no":1,"level":3},
               "changes":[{"model_key":key,"month":f.target,"quantity":220} for key in [f.older_r7,f.s9]]}
        did = history_entry.save(self.s,req,"录入人")["decision_id"]
        match = lambda c:c["model_key"]==f.older_r7
        self.day(14)
        self.fix("committee",did,260,match)
        plans = self.s.view_plans()
        total = next(p for p in plans if p["sop"]==260)
        self.assertEqual(f.daily_plan("2026-12-13",total["product_id"]),260)
        self.assertEqual((f.saved_plan("r7-pro"),f.saved_plan("r7-max")),(80,20))
        self.assertEqual(f.amounts()[(3,f.older_r7,f.target)],260)
        self.fix("committee",did,None,match)
        self.assertNotIn(260,[r["sop"] for r in self.s.view_plans()])
        self.assertEqual(f.amounts(),{(3,f.s9,f.target):220})

    def test_multi_month_total_uses_one_anchor(self):
        f = self.f
        did = f.dated("2026-12-10", [], scope="models", models=[f.older_r7])["committee"]["id"]
        body = self.body("committee", did, 200)
        body["changes"].append({"index": 1, "sop": 240})
        corrections.save(self.s, body, "复核人", True)
        revised = [r for r in self.s.view_plans() if r["sop"] in (200, 240)]
        self.assertEqual(len(revised), 2)
        self.assertEqual(len({r["product_id"] for r in revised}), 1)
        self.fix("committee", did, None, lambda c: c["month"] == f.target)
        remaining = self.s.get_committee_decision(did)
        self.assertEqual([r["sop"] for r in remaining["amounts"]], [240])
        self.assertEqual({r["month"] for r in remaining["plans"]}, {f.next_target})

    def test_tagged_plan_edit_and_decision_void(self):
        eid = self.ordinary(310)
        meta = committee_backfill.preview(self.s,eid)
        tag = self.f.confirm(scope="models",models=[self.f.s9],end_month=self.f.target)["committee"]
        tag.update(meeting_date="2026-12-10",base_revision=meta["base_revision"])
        did = committee_backfill.confirm(self.s,{"event":eid,"committee":tag},"计委记录人")["committee"]["id"]
        self.fix("plan",eid,380)
        self.assertEqual(self.f.amounts()[(1,self.f.s9,self.f.target)],380)
        self.fix("committee",did,410)
        self.assertEqual(self.f.saved_plan("s9"),410)
        self.fix("committee",did,None)
        self.assertEqual(self.f.saved_plan("s9"),75)
        self.assertIn("享界",status(self.s)["reminders"])

    def test_atomic_validation_and_original_owner(self):
        eid = self.ordinary(200)
        body = self.body("plan",eid,500)
        for changes in ([{"index":0,"sop":-1}],body["changes"]*2,[{"index":999,"sop":300}]):
            with self.assertRaises(ValidationError):
                corrections.save(self.s,{**body,"changes":changes},"计委记录人")
        self.assertEqual(self.f.saved_plan("s9"),200)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM plan_corrections").fetchone()[0],0)
        corrections.save(self.s,body,"计委记录人")
        self.assertEqual(self.f.saved_plan("s9"),500)

    def test_excel_correction_tag_and_void_preserve_forecast(self):
        from sop.roundtrip import PlanRoundtrip
        from tests.test_roundtrip import download_fixture, export_body, edit_cell

        self.f.now = datetime(2026,11,20,12,tzinfo=TZ)
        self.s.save_plans({"owner":"维护人","changes":[{**self.f.edit("r7-pro",80),"forecast":523}]})
        trip = PlanRoundtrip(self.s)
        payload = export_body(False,True,("r7-pro",))
        payload["current_month"] = self.f.current
        for row in payload["rows"]:
            row[1:3] = ["智界","R7 2026款"]
            if row[3]:
                row[3] = "Pro"
        clean, context = trip.prepare(payload)
        path = self.f.root / "test.xlsx"
        cells = download_fixture(path,clean,context)
        trip.register(path,context)
        edit_cell(path,cells[("r7-pro",self.f.target)],230)
        trip.import_content(path.read_bytes(),actor="导入人")
        item = list_operations(self.s,"plan")["items"][0]
        eid = item["correction_event"]
        before = committee_backfill.preview(self.s,eid)
        self.fix("plan",eid,205)
        after = committee_backfill.preview(self.s,eid)
        self.assertNotEqual(before["base_revision"],after["base_revision"])
        r7 = next(p for p in after["models"] if p["value"]==self.f.older_r7)
        self.assertEqual(r7["amounts"][self.f.target],225)
        self.fix("plan",eid,None)
        row = self.s.db.execute("SELECT sop,forecast FROM plans WHERE product_id='r7-pro' AND month=?",
                                (self.f.target,)).fetchone()
        self.assertEqual(tuple(row),(80,523))
        with self.assertRaises(ValidationError):
            committee_backfill.preview(self.s,eid)
        self.assertTrue(any(item.get("correction_status")=="已作废" for item in list_operations(self.s,"plan")["items"]))

    def test_historical_correction_does_not_overwrite_actual_receipt(self):
        self.f.now = datetime(2026,11,10,12,tzinfo=TZ)
        did = self.f.dated("2026-11-10",[self.f.edit("s9",300)],scope="models",models=[self.f.s9],
                            end_month=self.f.target)["committee"]["id"]
        self.f.now = datetime(2027,1,3,12,tzinfo=TZ)
        self.s.save_grid_batch(self.f.body(changes=[self.f.edit("s9",250)],historical_receipt_correction="2027-01"))
        self.fix("committee",did,270)
        self.assertEqual(self.f.saved_plan("s9"),250)
        self.assertEqual(self.f.daily_plan("2026-11-15"),270)
        report = self.s.matching(self.f.target,brand="享界",model="S9 2026款")
        self.assertEqual(next(r["plan"] for r in report["rows"] if r["business_date"]=="2026-11-15"),270)
        self.assertEqual(self.s.state()["receipt_actuals"][0]["quantity"],250)

    def test_correction_rebuilds_current_report_without_mutating_archive(self):
        from sop.reconcile import Reconciliation
        self.day(18)
        self.f.now = self.f.now.replace(hour=16)
        eid = self.ordinary(222)
        service = Reconciliation(self.s,self.f.root)
        service.ensure_weekly()
        self.fix("plan",eid,333)
        service.ensure_weekly()
        self.assertIn(333,[r["quantity"] for r in service.weekly("latest")["records"] if r["metric"]=="sop_plan"])
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM reconcile_weekly_archive").fetchone()[0],1)
