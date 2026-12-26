"""End-to-end ledger invariants for historical quantity changes."""
import json
import unittest
import uuid
from datetime import datetime

from sop import committee, committee_backfill, correction_ledger, corrections, history_entry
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

    def test_matching_edits_link_only_the_same_model_and_month(self):
        f = self.f
        def enter(rows):
            state = self.s.state()
            return history_entry.save(self.s, dict(
                kind="committee", request_id=str(uuid.uuid4()), base_revision=state["committee"]["base_revision"],
                generation_signature=state["generation_view"]["signature"],
                committee=dict(period="2026-12", meeting_date="2026-12-10", meeting_no=1,
                               level=3, scope="brands", brands=["智界"]), changes=rows, reason="复核"), "录入人", admin=True)

        rows = [dict(model_key=f.older_r7, month=f.target, quantity=220),
                dict(model_key=f.s7, month=f.target, quantity=320),
                dict(model_key=f.older_r7, month=f.next_target, quantity=420)]
        did = enter(rows)["decision_id"]
        self.day(14)
        self.fix("committee", did, 250, lambda c: c["model_key"] == f.older_r7 and c["month"] == f.target)
        rows[0]["quantity"] = 250
        self.day(16)
        enter([dict(row, decision_id=did, previous=row["quantity"], quantity=value)
               for row, value in zip(rows, [255, 350, 450])])
        values = {p["sop"] for p in self.s.view_plans()}
        self.assertIn(255, values)
        self.assertFalse(values & {350, 450})
        self.assertEqual(f.amounts()[3, f.s7, f.target], 350)
        self.assertEqual(f.amounts()[3, f.older_r7, f.next_target], 450)

    def test_same_day_meeting_number_wins_over_reverse_entry_and_edit_order(self):
        f = self.f
        def meeting(number, value):
            body = f.confirm(level=3, period="2026-12", scope="brands", brands=["智界"],
                             changes=[f.edit("s7", value)])
            body["committee"].update(meeting_date="2026-12-10", meeting_no=number)
            return self.s.save_grid_batch(body)["committee"]["id"]

        newer = meeting(2, 450)
        self.day(13)
        older = meeting(1, 320)
        self.assertEqual(f.saved_plan("s7"), 450)
        match = lambda c: c["model_key"] == f.s7 and c["month"] == f.target
        self.fix("committee", older, 350, match)
        self.assertNotIn(350, [r["sop"] for r in self.s.view_plans()])
        self.assertEqual(f.amounts()[3, f.s7, f.target], 450)
        self.fix("committee", newer, 460, match)
        self.assertIn(460, [r["sop"] for r in self.s.view_plans()])
        self.assertEqual(f.amounts()[3, f.s7, f.target], 460)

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
               "committee":{"period":"2026-12","meeting_date":"2026-12-10","meeting_no":1,"level":2},
               "changes":[{"model_key":key,"month":f.target,"quantity":220} for key in [f.older_r7,f.s9]]}
        did = history_entry.save(self.s,req,"录入人")["decision_id"]
        match = lambda c:c["model_key"]==f.older_r7
        self.day(14)
        self.fix("committee",did,260,match)
        plans = self.s.view_plans()
        total = next(p for p in plans if p["sop"]==260)
        self.assertEqual(f.daily_plan("2026-12-13",total["product_id"]),260)
        self.assertEqual((f.saved_plan("r7-pro"),f.saved_plan("r7-max")),(80,20))
        self.assertEqual(f.amounts()[(2,f.older_r7,f.target)],260)
        self.fix("committee",did,None,match)
        self.assertNotIn(260,[r["sop"] for r in self.s.view_plans()])
        self.assertEqual(f.amounts(),{(2,f.s9,f.target):220})

    def create_pair(self, month=None):
        labels = ["T6 2027款", "T6 精英版 2027款"]
        ids = self.s.save_grid_batch(self.f.body(entries=[
            {"client_id":str(i), "plan_level":"model", "brand":"智界", "model":model,
             "plans":[{"month":month or self.f.target, "sop":qty}]}
            for i,(model,qty) in enumerate(zip(labels,[30,5]))]))["entry_ids"]
        return ids["0"], ids["1"]

    def swap_pair(self, base, trim):
        labels = {base:"T6精英版 2027款", trim:"T6 2027款"}
        self.s.save_products({"owner":"目录", "changes":[
            {"id":p["id"],"revision":p["revision"],"model":labels[p["id"]]}
            for p in self.s.list_products()["items"] if p["id"] in labels]})

    def test_filter_cannot_reassign_a_single_model_decision(self):
        from sop.reconcile import Reconciliation

        month = self.f.next_target
        base, trim = self.create_pair(month)
        did = self.f.dated("2026-12-10",[],scope="models",models=["智界|T6 精英版 2027款"],
                           start_month=month,end_month=month)["committee"]["id"]
        self.day(16)
        self.swap_pair(base,trim)
        self.day(28)
        for label, expected in [("T6 2027款",None),("T6精英版 2027款",5)]:
            detail = self.s.matching(month,brand="智界",model=label,zero_week_date="2026-12-20")
            self.assertEqual(detail["rows"][-1]["plan"],expected)
            annual = self.s.annual_matching("2027",brand="智界",model=label)
            week = next(w for w in annual["weeks"] if w["business_date"]=="2026-12-20")
            self.assertEqual(week["plans"][0],expected)
        report = Reconciliation(self.s,self.f.root).detail("workspace")
        groups = {g["current_sop_plan"]:g["plan_change"]["current_month_latest"]
                  for g in report["result"]["groups"] if g["period"]==month and g["target_id"].startswith("model:")}
        self.assertEqual((groups[30]["decision_id"],groups[30]["plan"]),(did,5))
        self.assertIsNone(groups[5]["decision_id"])

    def test_plan_correction_uses_original_catalog_and_rejects_crossed_ids_atomically(self):
        base,trim = self.create_pair()
        self.s.save_grid_batch(self.f.body(changes=[self.f.edit(base,42),self.f.edit("s9",81)]))
        # Deliberately keep the same timestamp for the subsequent catalog edit.
        self.swap_pair(base,trim)
        item = list_operations(self.s,"plan")["items"][0]
        self.assertIn("T6 2027款",next(c["subject"] for c in item["changes"] if "42" in c["detail"]))
        eid = item["correction_event"]
        preview = corrections.preview(self.s,"plan",eid,"复核人",True)
        old = next(c for c in preview["cells"] if c["product_id"]==base)
        self.assertIn("T6 2027款",old["label"])
        self.assertTrue(old["identity_conflict"])
        live, rev = self.s.view_plans(), self.s.data_revision()
        for action in ("edit","void"):
            changes = [dict(index=i,sop=0) if action=="edit" else dict(index=i) for i in range(2)]
            with self.assertRaisesRegex(ValidationError,"原编号"):
                corrections.save(self.s,dict(kind="plan",id=eid,action=action,base_revision=rev,
                                             reason="复核",changes=changes),"复核人",True)
            self.assertEqual((self.s.view_plans(),self.s.data_revision()),(live,rev))

    def test_swapped_versions_in_one_model_reject_old_plan_write(self):
        self.s.save_grid_batch(self.f.body(changes=[self.f.edit("r7-max",90)]))
        eid = self.s.history("r7-max",self.f.target)["items"][0]["id"]
        labels = {"r7-max":"Pro","r7-pro":"Max"}
        self.s.save_products({"owner":"目录","changes":[
            {"id":p["id"],"revision":p["revision"],"version":labels[p["id"]]}
            for p in self.s.list_products()["items"] if p["id"] in labels]})
        with self.assertRaisesRegex(ValidationError,"Max.*原编号"):
            self.fix("plan",eid,0)
        self.assertEqual((self.f.saved_plan("r7-max"),self.f.saved_plan("r7-pro")),(90,80))

    def test_late_edit_and_void_keep_snapshot_model_and_unchanged_sibling(self):
        base,trim = self.create_pair()
        self.day(20)
        self.s.state()
        self.swap_pair(base,trim)
        self.day(23)
        day = "2026-12-15"
        keys = ["智界|T6 2027款","智界|T6精英版 2027款"]
        def daily():
            return [self.f.daily_plan(day,pid) for pid in (base,trim)]
        self.assertEqual(daily(),[30,5])
        did = self.f.dated(day,[self.f.edit(trim,99)],scope="models",models=keys,
                           end_month=self.f.target)["committee"]["id"]
        amounts = {a["model_key"]:a["sop"] for a in self.s.get_committee_decision(did)["amounts"]}
        self.assertEqual([amounts[key] for key in keys],[99,5])
        self.assertEqual(daily(),[99,5])
        self.fix("committee",did,0,lambda c:c["model_key"]==keys[0])
        self.assertEqual(daily(),[0,5])
        self.fix("committee",did,None,lambda c:c["model_key"]==keys[0])
        self.assertEqual(daily(),[30,5])

    def test_backdated_change_stops_at_later_save_under_previous_id(self):
        base,trim = self.create_pair()
        self.day(17)
        self.s.save_grid_batch(self.f.body(changes=[self.f.edit(base,70)]))
        self.day(20)
        self.s.state()
        self.swap_pair(base,trim)
        live = self.s.view_plans()
        self.day(23)
        did = self.f.dated("2026-12-15",[self.f.edit(trim,99)],scope="models",models=["智界|T6 2027款"],
                           end_month=self.f.target)["committee"]["id"]
        self.assertEqual(self.f.daily_plan("2026-12-16",base),99)
        self.assertEqual(self.f.daily_plan("2026-12-17",base),70)
        self.assertEqual(self.fix("committee",did,0)["live_count"],0)
        self.assertEqual(self.f.daily_plan("2026-12-16",base),0)
        self.assertEqual(self.f.daily_plan("2026-12-17",base),70)
        self.assertEqual(self.s.view_plans(),live)

    def test_id_only_rename_cannot_cross_brand_year_or_merge_two_models(self):
        old = {"智界|T6 2027款":[{"id":"x"}]}
        renamed = "智界|新名称 2027款"
        self.assertEqual(committee.model_mapping(old,{"x":renamed}),{"智界|T6 2027款":renamed})
        for other in ("智界|T6 2028款","享界|T6 2027款"):
            self.assertEqual(committee.model_mapping(old,{"x":other}),{})
        merged = {**old,"智界|T6 精英版 2027款":[{"id":"y"}]}
        self.assertEqual(committee.model_mapping(merged,{"x":renamed,"y":renamed}),{})

    def crossed_catalog(self):
        # A frozen trim and the present base model share an ID. The current
        # trim label also differs by a single space from its old spelling.
        models = ["T6 2027款", "T6精英版 2027款"]
        ids = self.s.save_grid_batch(self.f.body(entries=[
            {"client_id":str(i), "plan_level":"model","brand":"智界","model":model,
             "plans":[{"month":"2027-06","sop":100+i}]} for i,model in enumerate(models)]))["entry_ids"]
        base, trim = "智界|T6 2027款", "智界|T6 精英版 2027款"
        frozen = {"products":[dict(id=pid, brand="智界", model=key.split("|")[1],
                                   version="车型总量（不分版本）", plan_level="model")
                              for key,pid in [(base,ids["1"]),(trim,ids["0"])]]}
        months = [f"2027-{i:02}" for i in range(6,13)]
        before = [30,20,15,16,17,18,19]
        extra = [5,10,30,31,32,33,34]
        plans = [dict(product_id=p["id"], month=m, sop=q)
                 for p,values in zip(frozen["products"],[before,extra]) for m,q in zip(months,values)]
        req = dict(period="2026-10",level=2,meeting_no=1,scope="all",brands=[],meeting_date="2026-10-26",
                   start_month=months[0],end_month=months[-1])
        did = committee.capture(self.s,req,frozen,frozen,"录入人","2026-11-01T12:00:00+08:00",
                                operation_id="test-committee",historical_plans=plans)["id"]
        return did,base,trim,months,[a+b for a,b in zip(before,extra)],ids

    def correct_series(self,did,key,quantities):
        data = corrections.preview(self.s,"committee",did,"复核人",True)
        changes = [{"index":i,"sop":quantities[int(c["month"][-2:])-6]}
                   for i,c in enumerate(data["cells"]) if c["model_key"]==key]
        return corrections.save(self.s,dict(kind="committee",id=did,action="edit",reason="归并",
                                base_revision=data["base_revision"],changes=changes),"复核人",True)

    def test_crossed_ids_edit_only_frozen_model_and_preserve_current_plans(self):
        did,base,trim,months,expected,ids = self.crossed_catalog()
        live = self.s.view_plans()
        self.assertEqual(self.correct_series(did,trim,[0]*7)["identity_skipped"],7)
        self.assertEqual(self.correct_series(did,base,expected)["identity_skipped"],7)
        detail = self.s.get_committee_decision(did)
        for rows in [detail["amounts"],detail["batch_amounts"]]:
            cells = {(a["model_key"],a["month"]):a["sop"] for a in rows}
            self.assertEqual([cells[base,m] for m in months],expected)
            self.assertEqual([cells[trim,m] for m in months],[0]*7)
        self.assertEqual(self.s.view_plans(),live)
        alias = "智界|T6精英版 2027款"
        state = self.s.state()
        self.assertEqual(state["committee"]["model_aliases"]["2026-10|2|1"].get(trim),alias)
        req = dict(kind="committee",request_id=str(uuid.uuid4()),base_revision=state["committee"]["base_revision"],
                   generation_signature=state["generation_view"]["signature"],
                   committee=dict(period="2026-10",level=2,meeting_no=1,meeting_date="2026-10-26"),
                   plan_start=months[0],plan_end=months[-1],changes=[dict(model_key=alias,month=months[0],quantity=8)])
        with self.assertRaisesRegex(ValidationError,"同次计委已包含"):
            history_entry.save(self.s,req,"录入人")
        req["committee"].update(period="2026-12",meeting_date="2026-12-02")
        history_entry.save(self.s,req,"录入人")
        state = self.s.state()["committee"]
        self.assertEqual(state["model_aliases"]["2026-10|2|1"].get(trim),alias)
        values = {a["month"]:a["sop"] for a in state["amounts"] if a.get("current_model_key",a["model_key"])==alias}
        self.assertEqual([values[m] for m in months],[8]+[0]*6)
        self.assertEqual(committee.model_aliases([trim],[alias,trim]),{})
        self.assertEqual(committee.model_aliases([trim],[base]),{})
        self.assertEqual(committee.model_aliases([trim],[alias.replace("2027","2028")]),{})
        for model, qty in [("T6 2027款",expected[0]),("T6精英版 2027款",0)]:
            history,_ = committee.matching_history(self.s, {months[0]:[{"id":ids["0" if qty else "1"],
                                                    "brand":"智界","model":model}]}, ["2026-12-01"])
            self.assertEqual(list(history["2026-12-01"][months[0]].values()),[(qty,did)])

    def test_old_crossed_correction_is_projected_only_with_audit_evidence(self):
        did,base,trim,months,expected,ids = self.crossed_catalog()
        self.correct_series(did,trim,[0]*7)
        db = self.s.db
        prior = db.execute("SELECT * FROM plan_corrections WHERE decision_id=?", (did,)).fetchone()
        frozen, amounts = json.loads(prior["payload"]), json.loads(prior["amounts"])
        changes = []
        for row in amounts:
            i = months.index(row["month"])
            if row["model_key"]==base:
                changes.append({**row, "after":expected[i]})
            else:
                row["sop"] = expected[i]
        frozen["plans"] = [dict(product_id=ids["0"],month=m,sop=v) for m,v in zip(months,expected)]
        when = "2026-12-24T12:00:00+08:00"
        cid = db.execute("""INSERT INTO plan_corrections
            (source,decision_id,owner,reason,recorded_at,action,changes,payload,amounts)
            VALUES (?,?,?,?,?,'edit',?,?,?)""", (prior["source"],did,"复核人","归并",when,
            json.dumps(changes),json.dumps(frozen),json.dumps(amounts))).lastrowid
        live = dict(id=ids["0"],brand="智界",model="T6 2027款",plan_level="model")
        # Omit the last input: neither a similar name nor a matching value suffices.
        for m,q in list(zip(months,expected))[:-1]:
            db.execute("INSERT INTO corrected_inputs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (cid,prior["source"],ids["0"],m,"2026-10-26",when,0,"2026-12-24",0,q,json.dumps(live)))
        self.s.close()
        self.s = SOPStore(self.f.db_path,self.f.source,lambda:self.f.now)
        self.addCleanup(self.s.close)
        detail = self.s.get_committee_decision(did)
        for rows in [detail["amounts"],detail["batch_amounts"]]:
            cells = {(a["model_key"],a["month"]):a["sop"] for a in rows}
            self.assertEqual([cells[base,m] for m in months],expected[:-1]+[19])
            self.assertEqual([cells[trim,m] for m in months],[0]*6+[53])
        self.assertEqual(json.loads(self.s.db.execute("SELECT amounts FROM plan_corrections WHERE id=?",(cid,)).fetchone()[0]),amounts)
        old = correction_ledger.revision(self.s.db,did,"2026-12-23T23:59:59+08:00")
        self.assertEqual(old["amounts"],prior["amounts"])
        self.assertEqual(next(p["sop"] for p in detail["plans"] if p["product_id"]==ids["1"] and p["month"]==months[0]),expected[0])
        self.day(26)
        self.fix("committee",did,36,lambda c:c["model_key"]==base and c["month"]==months[0])
        newer = self.s.get_committee_decision(did)["batch_amounts"]
        self.assertEqual(next(a["sop"] for a in newer if a["model_key"]==base and a["month"]==months[0]),36)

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

    def batch_change(self, entry, *changes):
        data = corrections.preview(self.s, "committee-batch", entry, "管理员", True)
        items = []
        for did, key, value in changes:
            index = next(i for i, c in enumerate(data["cells"]) if
                         (c["decision_id"], c["model_key"], c["month"]) == (did, key, self.f.target))
            items.append(dict(index=index, decision_id=did, model_key=key, month=self.f.target, sop=value))
        return dict(kind="committee-batch", id=entry, action="edit", reason="核对原件",
                    base_revision=data["base_revision"], changes=items)

    def test_batch_member_updates_its_own_record_and_derived_total_only(self):
        f = self.f
        first = self.decide(400)
        second = f.dated("2026-12-10", [], scope="brands", brands=["问界"], end_month=f.target)["committee"]["id"]
        member = committee._model_key(dict(brand="问界", model="A 2026款", parent_generation=f.group))
        body = self.batch_change(first, (second, member, 50))
        self.assertEqual(corrections.save(self.s, body, "计委记录人")["count"], 1)
        amounts = f.amounts()
        self.assertEqual((amounts[1, member, f.target], amounts[1, f.parent_model, f.target]), (50, 68))
        self.assertEqual(self.s.get_committee_decision(first)["amounts"][0]["sop"], 400)
        audit, = self.s.db.execute("SELECT decision_id,changes FROM plan_corrections")
        self.assertEqual(audit["decision_id"], second)
        self.assertIn("单代际", json.loads(audit["changes"])[0]["label"])
        with self.assertRaises(ConflictError):
            corrections.save(self.s, body, "计委记录人")
        body = self.batch_change(first, (second, f.parent_model, 90), (first, f.s9, 450))
        self.assertEqual(corrections.save(self.s, body, "管理员", True)["count"], 2)
        corrections.save(self.s, self.batch_change(first, (second, member, 0)), "管理员", True)
        amounts = f.amounts()
        self.assertEqual((amounts[1, member, f.target], amounts[1, f.parent_model, f.target]), (0, 90))
        self.assertEqual(amounts[1, f.s9, f.target], 450)

    def test_batch_permissions_identity_and_void_are_bound_to_source(self):
        f = self.f
        first = self.decide(400)
        second = f.dated("2026-12-10", [], scope="brands", brands=["问界"], owner="乙",
                         end_month=f.target)["committee"]["id"]
        member = committee._model_key(dict(brand="问界", model="A 2026款", parent_generation=f.group))
        self.assertEqual(corrections.preview(self.s, "committee-batch", first, "乙")["editable_ids"], [second])
        with self.assertRaises(corrections.CorrectionDenied):
            corrections.preview(self.s, "committee-batch", first, "丙")
        body = self.batch_change(first, (first, f.s9, 300), (second, member, 100))
        with self.assertRaises(corrections.CorrectionDenied):
            corrections.save(self.s, body, "计委记录人")
        for wrong in [dict(decision_id=first), dict(model_key=f.parent_model), dict(month=f.next_target)]:
            forged = dict(body["changes"][1], **wrong)
            with self.assertRaises(ValidationError):
                corrections.save(self.s, dict(body, changes=[forged]), "管理员", True)
        for change in body["changes"]:
            del change["sop"]
        body["action"] = "void"
        with self.assertRaises(ValidationError):
            corrections.save(self.s, body, "管理员", True)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM plan_corrections").fetchone()[0], 0)
        corrections.save(self.s, dict(body, changes=body["changes"][:1]), "计委记录人")
        self.assertFalse(self.s.get_committee_decision(first)["amounts"])
        self.assertEqual(f.amounts()[1, member, f.target], 12)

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
