"""Backdated entries are separate from live plan edits and actual receipt corrections."""
from datetime import timedelta
import json
import unittest
import uuid

from sop.backup import SnapshotBackup
from sop.committee_adjustments import adjustment_report
from sop.corrections import CorrectionDenied
from sop.history_entry import save
from sop.operations import list_operations
from sop.reconcile_baseline import capture_baseline
from sop.store import ValidationError, stamp
from tests import test_committee_decisions as fixtures


class HistoricalEntriesTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CommitteeDecisionsTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.store
        self.model = self.f.older_r7

    def body(self, **overrides):
        state = self.store.state()
        body = dict(request_id=str(uuid.uuid4()), kind="committee", owner="client",
                    base_revision=state["committee"]["base_revision"],
                    generation_signature=state["generation_view"]["signature"],
                    committee=dict(period="2026-09", meeting_date="2026-09-05", meeting_no=1, level=3),
                    changes=[dict(model_key=self.model, month="2026-10", quantity=110)])
        return {**body, **overrides}

    def submit(self, body):
        return save(self.store, body, "tester")

    def legacy_snapshot(self, day, model_key, month, value):
        """Seed a snapshot from the retired standalone SOP entry form."""
        brand, model = model_key.split("|")
        cutoff = day + "T23:59:59+08:00"
        payload = dict(products=[dict(id="old", brand=brand, model=model, generation=f"{brand} {model}",
                                     plan_level="model", version="车型总量")],
                       plans=[dict(product_id="old", month=month, sop=value, forecast=None,
                                   actual_receipt=None, owner="tester", updated_at=day)],
                       sales=[], demand_plans=[], receipts=[],
                       meta=dict(owner="tester", months=[month], snapshot_cutoff_at=cutoff))
        with self.store.db as db:
            return db.execute("""INSERT INTO snapshots
                (business_date, cutoff_at, created_at, kind, label, plan_count, payload)
                VALUES (?,?,?,'backfill','历史计划',1,?)""",
                (day, cutoff, stamp(self.f.now), json.dumps(payload))).lastrowid

    def test_reject_ordinary_plan_and_preserve_old_snapshot(self):
        db = self.store.db
        def live():
            return [tuple(row) for row in db.execute("SELECT * FROM plans ORDER BY product_id,month")]
        before = live()
        snapshot_id = self.legacy_snapshot("2026-08-01", self.model, self.f.target, 0)
        body = self.body(kind="sop", business_date="2026-08-01", label="八月版")
        del body["committee"]
        with self.assertRaisesRegex(ValidationError, "仅支持补录计委决策量"):
            self.submit(body)
        self.assertEqual(len(self.store.snapshots()["items"]), 1)
        snapshot = self.store.get_snapshot(snapshot_id)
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
        baseline = capture_baseline(self.store, self.f.target, self.f.target, snapshot_id)
        sop = [r for r in baseline["records"] if r["metric"] == "sop_plan" and r.get("quantity") is not None]
        self.assertEqual([(r["quantity"], r["as_of"]) for r in sop], [(0, "2026-08-01")])

    def test_backfill_matching_receipts_and_pre_meeting_reference(self):
        self.legacy_snapshot("2026-08-01", self.model, "2026-10", 110)
        self.legacy_snapshot("2026-09-05", self.model, "2026-10", 999)
        self.legacy_snapshot("2026-09-04", self.f.s7, "2026-10", 130)
        self.assertFalse(self.store.matching("2026-10", "智界", "R7 2026款")["complete_weeks"])
        record = self.submit(self.body(changes=[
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

    def test_committee_versions_come_only_from_the_winning_material(self):
        self.store.save_grid_batch(self.f.confirm(level=3, scope="brands", brands=["智界"]))
        def item():
            return next(row for row in self.store.state()["committee"]["amounts"]
                        if row["model_key"] == self.model and row["month"] == self.f.target)
        self.assertEqual(item()["versions"], {"r7-max":20, "r7-pro":80})
        self.submit(self.body(committee=dict(period="2026-11", meeting_date="2026-11-09", meeting_no=2,
                                             level=3, scope="brands", brands=["智界"]),
                              changes=[dict(model_key=self.model, month=self.f.target, quantity=0)]))
        self.assertEqual(item()["sop"], 0)
        self.assertNotIn("versions", item())

    def test_older_brand_supplement_and_correction_do_not_publish_over_newer_plan(self):
        self.f.now = self.f.now.replace(day=26)
        before = self.store.state()["plans"]
        def enter(day, number, value, **edit):
            return self.submit(self.body(
                committee=dict(period="2026-11", meeting_date=day, meeting_no=number,
                               level=3, scope="brands", brands=["智界"]),
                changes=[dict(model_key=self.model, month=self.f.target, quantity=value, **edit)],
                reason="核对原件"))
        enter("2026-11-20", 2, 155)
        earlier = enter("2026-11-12", 1, 120)["decision_id"]
        self.assertEqual(self.f.amounts()[3, self.model, self.f.target], 155)
        enter("2026-11-12", 1, 130, previous=120, decision_id=earlier)
        self.assertEqual(self.store.get_committee_decision(earlier)["amounts"][0]["sop"], 130)
        self.assertEqual(self.f.amounts()[3, self.model, self.f.target], 155)
        self.assertEqual(self.store.state()["plans"], before)

    def test_sparse_committee_import_only_fills_explicit_cells(self):
        changes = [dict(model_key=self.model, month="2026-10", quantity=0),
                   dict(model_key=self.f.parent_model, month="2026-12", quantity=220)]
        body = self.body(committee=dict(self.body()["committee"], level=2), changes=changes)
        before = self.store.state()["plans"]
        result = self.submit(body)
        self.assertEqual(result, self.submit(body))
        self.assertEqual(before, self.store.state()["plans"])
        self.assertFalse(self.store.snapshots()["items"])
        with self.assertRaisesRegex(ValidationError, "该请求已保存"):
            self.submit(dict(body, changes=changes[:1]))
        detail = self.store.get_committee_decision(result["decision_id"])
        self.assertEqual(detail["decision"]["owner"], "tester")
        self.assertEqual({(a["model_key"],a["month"],a["sop"]) for a in detail["amounts"]},
                         {(self.model,"2026-10",0),(self.f.parent_model,"2026-12",220)})
        with self.assertRaisesRegex(ValidationError, "同次计委"):
            self.submit(self.body(committee=dict(self.body()["committee"], level=2), changes=changes))
        self.submit(self.body(changes=[dict(model_key=self.model, month="2026-12", quantity=75)]))
        self.assertEqual(len(self.store.committee_decisions()["items"]), 2)

    def test_sparse_model_supplement_counts_once_and_only_after_entry(self):
        key = "尊界|M6U 2028款"
        model = dict(client_id="new", plan_level="model", brand="尊界", model="M6U 2028款", plans=[])
        self.store.save_grid_batch(self.f.body(entries=[model]))
        meeting = dict(level=2, period=self.f.previous, meeting_no=1, meeting_date="2026-10-26", scope="all")
        request = self.f.confirm(level=2)
        request["committee"]["meeting_date"] = meeting["meeting_date"]
        original = self.store.save_grid_batch(request)["committee"]["id"]
        self.f.now += timedelta(minutes=1)
        change = dict(model_key=key, month=self.f.target, quantity=500)
        saved = self.submit(self.body(committee=meeting, changes=[change]))["decision_id"]
        for did in (original, saved):
            detail = self.store.get_committee_decision(did)
            self.assertEqual([(r["month"], r["sop"], r.get("supplemented", False))
                              for r in detail["batch_amounts"] if r["model_key"] == key],
                             [(self.f.target, None, True), (self.f.target, 500, False),
                              (self.f.next_target, None, False)])
        self.assertEqual(self.store.committee_decisions()["filled_model_counts"][saved], 1)
        self.assertEqual(self.f.amounts()[2, key, self.f.target], 500)
        self.assertIsNone(self.f.amounts()[2, key, self.f.next_target])

        def timeline():
            return next(row for row in adjustment_report(self.store)["series"]
                        if row["model_key"] == key and row["month"] == self.f.target)

        current = timeline()
        self.assertEqual(current["issues"], [])
        self.assertEqual([s["plan"] for s in current["steps"]], [500])
        self.f.now -= timedelta(seconds=30)
        self.assertIsNone(timeline()["final"])

    def test_supplement_fills_a_blank_confirmation_once_and_preserves_zero(self):
        meeting = dict(level=2, period=self.f.previous, meeting_no=1, meeting_date="2026-10-26", scope="all")
        request = self.f.confirm(level=2, scope="models", models=[self.f.s7])
        request["committee"]["meeting_date"] = meeting["meeting_date"]
        original = self.store.save_grid_batch(request)["committee"]["id"]
        amounts = self.store.get_committee_decision(original)["amounts"]
        self.assertEqual({row["month"]: row["sop"] for row in amounts},
                         {self.f.target: 0, self.f.next_target: None})

        blank = dict(model_key=self.f.s7, month=self.f.next_target, quantity=36)
        zero = dict(blank, month=self.f.target)
        with self.assertRaisesRegex(ValidationError, "其他决议日期"):
            self.submit(self.body(committee=dict(meeting, meeting_date="2026-10-27"), changes=[blank]))
        with self.assertRaisesRegex(ValidationError, "同次计委已包含"):
            self.submit(self.body(committee=meeting, changes=[blank, zero]))
        saved = self.submit(self.body(committee=meeting, changes=[blank]))
        self.assertEqual(self.store.get_committee_decision(original)["amounts"], amounts)
        self.assertEqual(self.store.get_committee_decision(saved["decision_id"])["amounts"][0]["sop"], 36)
        self.assertEqual(self.f.amounts()[(2, self.f.s7, self.f.next_target)], 36)
        with self.assertRaisesRegex(ValidationError, "同次计委已包含"):
            self.submit(self.body(committee=meeting, changes=[blank]))

    def test_correct_original_and_supplement_in_one_idempotent_save(self):
        original = self.submit(self.body())["decision_id"]
        correction = dict(model_key=self.model, month="2026-10", decision_id=original, previous=110, quantity=0)
        addition = dict(model_key=self.model, month="2026-11", quantity=50)
        batch = self.body(changes=[correction, addition], reason="按原件复核")
        result = self.submit(batch)
        self.assertEqual(result, self.submit(batch))
        self.assertEqual((result["saved_count"], result["corrected_count"]), (2, 1))
        self.assertNotEqual(result["decision_id"], original)
        detail = self.store.get_committee_decision(original)
        self.assertEqual(detail["amounts"][0]["sop"], 0)
        self.assertEqual(detail["decision"]["meeting_date"], "2026-09-05")
        extra = self.store.get_committee_decision(result["decision_id"])
        self.assertEqual([(p["month"], p["sop"]) for p in extra["plans"]], [("2026-11", 50)])
        self.assertEqual([(a["month"], a["sop"]) for a in extra["amounts"]], [("2026-11", 50)])
        audit = self.store.db.execute("SELECT * FROM plan_corrections").fetchall()
        self.assertEqual(len(audit), 1)
        self.assertEqual((audit[0]["decision_id"], audit[0]["owner"], audit[0]["reason"]),
                         (original, "tester", "按原件复核"))
        changed = json.loads(audit[0]["changes"])[0]
        self.assertEqual((changed["sop"], changed["after"]), (110, 0))
        self.assertEqual(self.f.amounts()[(3, self.model, "2026-10")], 0)
        again = self.body(changes=[dict(correction, previous=0, quantity=125)], reason="复查")
        self.assertNotIn("decision_id", self.submit(again))
        self.assertEqual(len(self.store.committee_decisions()["items"]), 2)
        self.assertEqual(self.f.amounts()[(3, self.model, "2026-10")], 125)

    def test_edit_checks_actor_and_rollback_across_multiple_records(self):
        first = self.submit(self.body())["decision_id"]
        other = dict(model_key=self.f.s7, month="2026-10", quantity=12)
        second = save(self.store, self.body(changes=[other]), "other")["decision_id"]
        changes = [dict(model_key=self.model, month="2026-10", quantity=120, previous=110, decision_id=first),
                   dict(other, decision_id=second, previous=12, quantity=0), dict(other, month="2026-12")]
        body = self.body(changes=changes, owner="tester", reason="核对会议纪要")
        revision = self.store.data_revision()
        for actor in (None, "tester", "other"):
            with self.subTest(actor=actor), self.assertRaises(CorrectionDenied):
                save(self.store, body, actor)
            self.assertEqual(self.store.data_revision(), revision)
        result = save(self.store, body, "管理员", admin=True)
        self.assertEqual(result["corrected_count"], 2)
        self.assertEqual([(a["decision_id"], a["sop"]) for a in self.store.get_committee_decision(first)["batch_amounts"]
                          if a["month"] == "2026-10"], [(first, 120), (second, 0)])
        self.assertEqual([r[0] for r in self.store.db.execute("SELECT owner FROM plan_corrections")], ["管理员"]*2)

    def test_stale_or_mismatched_corrections_never_become_additions(self):
        did = self.submit(self.body())["decision_id"]
        edit = dict(model_key=self.model, month="2026-10", decision_id=did, previous=110, quantity=120)
        batch = self.body(changes=[edit], reason="更正")
        for invalid in [dict(batch, reason=" "), dict(batch, base_revision="stale"),
                        dict(batch, committee=dict(batch["committee"], meeting_no=2)),
                        *(dict(batch, changes=[dict(edit, **diff)]) for diff in [
                            dict(decision_id=did+1), dict(previous=100), dict(previous=None),
                            dict(month="2026-11"), dict(quantity=110), dict(quantity=-1)])]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.submit(invalid)
        self.assertEqual(self.store.get_committee_decision(did)["amounts"][0]["sop"], 110)
        self.assertEqual(len(self.store.committee_decisions()["items"]), 1)

    def test_edit_undated_confirmation_and_reject_ambiguous_meeting(self):
        def confirm():
            return self.store.save_grid_batch(self.f.confirm(
                level=2, scope="models", models=[self.f.s7]))["committee"]["id"]
        did = confirm()
        meeting = dict(level=2, period=self.f.previous, meeting_no=1, meeting_date="", scope="all")
        edit = dict(model_key=self.f.s7, month=self.f.target, decision_id=did, previous=0, quantity=70)
        body = self.body(committee=meeting, changes=[edit], reason="原记录更正")
        save(self.store, body, "计委记录人")
        self.assertIsNone(self.store.get_committee_decision(did)["decision"]["meeting_date"])
        self.assertEqual(self.f.amounts()[(2, self.f.s7, self.f.target)], 70)
        confirm()
        batch = self.body(committee=meeting, changes=[dict(edit, previous=70, quantity=80)], reason="复核")
        with self.assertRaisesRegex(ValidationError, "来源不唯一"):
            save(self.store, batch, "计委记录人")

    def test_entry_scope_preserves_selection_but_only_freezes_filled_cells(self):
        for i, selection in enumerate([dict(scope="all"), dict(scope="brands", brands=["智界"]),
                                       dict(scope="models", model_keys=[self.model, self.f.s7])], 1):
            with self.subTest(scope=selection["scope"]):
                meeting = dict(self.body()["committee"], level=2, meeting_no=i, **selection)
                saved = self.submit(self.body(committee=meeting))
                detail = self.store.get_committee_decision(saved["decision_id"])
                decision = detail["decision"]
                self.assertEqual(decision["scope"], selection["scope"])
                self.assertEqual(decision["brands"], selection.get("brands", []))
                self.assertEqual(decision["model_keys"], [self.model])
                self.assertEqual([(r["month"], r["sop"]) for r in detail["amounts"]], [("2026-10", 110)])

    def test_entry_rejects_out_of_scope_or_invalid_selections(self):
        for selection in [dict(scope="brands", brands=["享界"]), dict(scope="models", model_keys=[self.f.s7]),
                          dict(scope="brands", brands=["智界", "不存在"]), dict(scope="models", model_keys=[]),
                          dict(scope="models", model_keys=[self.model, "不存在"]), dict(scope=""),
                          dict(scope="all", brands=["智界"]), dict(brands=["智界"]),
                          dict(scope="all"), dict(scope="brands", brands=["智界", "享界"]),
                          dict(scope="models", model_keys=[self.model, self.f.s9])]:
            with self.subTest(selection=selection), self.assertRaises(ValidationError):
                self.submit(self.body(committee={**self.body()["committee"], **selection}))
        self.assertFalse(self.store.committee_decisions()["items"])

    def test_level3_different_brands_share_meeting_no_without_date_conflict(self):
        first = self.submit(self.body(
            committee=dict(period="2026-09", meeting_date="2026-09-05", meeting_no=1, level=3, scope="brands", brands=["智界"]),
            changes=[dict(model_key=self.model, month="2026-10", quantity=110)]))
        second = self.submit(self.body(
            committee=dict(period="2026-09", meeting_date="2026-09-06", meeting_no=1, level=3, scope="brands", brands=["享界"]),
            changes=[dict(model_key=self.f.s9, month="2026-10", quantity=75)]))
        self.assertEqual(self.store.get_committee_decision(first["decision_id"])["decision"]["brand"], "智界")
        self.assertEqual(self.store.get_committee_decision(second["decision_id"])["decision"]["brand"], "享界")
        # Correcting one brand on its own meeting date must not collide with another brand's date.
        edit = self.body(
            committee=dict(period="2026-09", meeting_date="2026-09-06", meeting_no=1, level=3, scope="brands", brands=["享界"]),
            changes=[dict(model_key=self.f.s9, month="2026-10", decision_id=second["decision_id"], previous=75, quantity=80)],
            reason="更正享界数量")
        save(self.store, edit, "tester")
        self.assertEqual(self.f.amounts()[(3, self.f.s9, "2026-10")], 80)

    def test_backfill_bounds_follow_selected_start_and_committee_level(self):
        def cell(month):
            return dict(model_key=self.model, month=month, quantity=0)

        for i, (level, start, end, outside) in enumerate([
            (1, "2025-03", "2025-12", "2026-01"),
            (2, "2025-07", "2026-01", "2026-02"),
            (1, "2025-08", "2026-02", "2026-03"),
            (2, "2025-09", "2026-12", "2027-01"),
            (3, "2025-09", "2026-03", "2026-04"),
            (3, "2025-12", "2026-06", "2026-07"),
        ], 1):
            with self.subTest(level=level, start=start):
                meeting = dict(period="2025-10", meeting_date="2025-11-09", level=level, meeting_no=i)
                body = self.body(plan_start=start, committee=meeting, changes=[cell(end)])
                for bad in ("2025-02", outside):
                    with self.assertRaisesRegex(ValidationError, "计划月份须在"):
                        self.submit(dict(body, changes=[cell(end), cell(bad)]))
                saved = self.submit(body)
                detail = self.store.get_committee_decision(saved["decision_id"])
                self.assertEqual([(row["month"], row["sop"]) for row in detail["amounts"]], [(end, 0)])
        self.assertEqual(len(self.store.committee_decisions()["items"]), 6)

    def test_custom_plan_end_can_shorten_or_extend_the_default(self):
        start = "2025-10"
        def cell(month):
            return dict(model_key=self.model, month=month, quantity=0)

        for level, end, outside in [(1, "2025-12", "2026-01"), (2, start, "2025-11"), (3, "2027-01", "2027-02")]:
            with self.subTest(level=level, end=end):
                meeting = dict(period="2025-10", meeting_date="2025-11-09", level=level, meeting_no=1)
                body = self.body(plan_start=start, plan_end=end, committee=meeting, changes=[cell(end)])
                for invalid in ("2025-09", "2025-13", "", None):
                    with self.assertRaises(ValidationError):
                        self.submit(dict(body, plan_end=invalid))
                for bad in ("2025-09", outside):
                    with self.assertRaisesRegex(ValidationError, "计划月份须在"):
                        self.submit(dict(body, changes=[cell(end), cell(bad)]))
                saved = self.submit(body)
                detail = self.store.get_committee_decision(saved["decision_id"])
                self.assertEqual([(row["month"], row["sop"]) for row in detail["amounts"]], [(end, 0)])
        self.assertEqual(len(self.store.committee_decisions()["items"]), 3)

    def test_original_snapshot_wins_over_later_backfill(self):
        self.store.manual_snapshot("原留档")
        self.f.now += timedelta(days=2)
        self.legacy_snapshot("2026-11-09", self.model, self.f.target, 222)
        self.submit(self.body(committee=dict(period="2026-11", meeting_date="2026-11-10", meeting_no=1, level=2),
                              changes=[dict(model_key=self.model, month=self.f.target, quantity=170)]))
        row = adjustment_report(self.store)["series"][0]
        self.assertEqual(row["initial"],100)
        self.assertNotIn("补录",row["steps"][0]["flags"])

    def test_invalid_mixed_rows_and_stale_catalog_are_atomic(self):
        one = self.body()["changes"][0]
        for body in (self.body(business_date="2026-09-01"), self.body(generation_signature="stale"),
                     self.body(committee=None), self.body(kind="sop"),
                     self.body(base_revision="stale"), self.body(changes=[one,one]),
                     self.body(changes=[one,dict(one,month="2026-11",quantity=2.2)]),
                     self.body(changes=[one,dict(one,model_key="unknown")]),
                     self.body(committee=dict(level=2,period="2026-09",meeting_date="2026-12-09",meeting_no=1))):
            with self.subTest(body=body),self.assertRaises(ValidationError):
                self.submit(body)
        self.assertFalse(self.store.snapshots()["items"])
        self.assertFalse(self.store.committee_decisions()["items"])
