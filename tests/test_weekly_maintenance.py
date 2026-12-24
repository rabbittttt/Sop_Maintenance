"""Friday cutoff, per-brand sign-off, corrections and portal responses."""
from datetime import datetime, timedelta, timezone
import json
import unittest
import uuid

from sop import committee_backfill, corrections, history_entry
from sop.operations import list_operations
from sop.reconcile import Reconciliation
from sop.store import TZ, ValidationError
from sop.weekly_maintenance import BRANDS, ISSUE_TYPE, keep, next_check, status
from tests import test_committee_decisions as plans, test_reconcile_http as gateway
from tests.test_portal_gateway import PRINCIPAL, request


class WeeklyMaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.f = plans.CommitteeDecisionsTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.store
        self.f.now = datetime(2026, 11, 20, 14, 59, 59, tzinfo=TZ)
        self.service = Reconciliation(self.store, self.f.root)

    def confirm(self, brand="智界", owner="计划代表"):
        return keep(self.store, {"week_start": "2026-11-16", "brand": brand}, owner)["weekly_maintenance"]

    def amend(self, decision, quantity=None, *, model=None, owner="复核人"):
        data = corrections.preview(self.store, "committee", decision, owner, admin=True)
        changes = [{"index": i} for i, cell in enumerate(data["cells"])
                   if model is None or cell["model_key"] == model]
        if quantity is not None:
            for change in changes:
                change["sop"] = quantity
        corrections.save(self.store, {
            "kind": "committee", "id": decision, "action": "void" if quantity is None else "edit",
            "reason": "核对", "base_revision": data["base_revision"], "changes": changes
        }, owner, admin=True)

    def test_zunjie_void_rolls_back_to_unchanged_confirmations_then_pending(self):
        f = self.f
        f.now = datetime(2026, 11, 13, 10, tzinfo=TZ)
        entry = {"client_id": "new", "brand": "尊界", "model": "S800 2026款", "plan_level": "model",
                 "plans": [{"month": f.target, "sop": 100}]}
        pid = self.store.save_grid_batch(f.body(entries=[entry]))["entry_ids"]["new"]
        decisions = []
        for day, level in ((16, 3), (17, 2), (18, 1)):
            f.now = f.now.replace(day=day)
            body = f.confirm(level, period="2026-11", scope="brands", brands=["尊界"], end_month=f.target,
                             owner=f"代表{level}", changes=[f.edit(pid, 130)] if level == 1 else [])
            decisions.append(self.store.save_grid_batch(body)["committee"]["id"])
        f.now = f.now.replace(day=19)
        self.assertNotIn("尊界", status(self.store)["reminders"])
        self.amend(decisions[2])
        self.assertEqual(f.saved_plan(pid), 100)
        self.assertNotIn("尊界", status(self.store)["reminders"])
        self.assertEqual(status(self.store)["items"][2]["owner"], "代表2")
        with self.assertRaises(ValidationError):
            self.confirm("尊界")
        f.now = f.now.replace(day=20, hour=16)
        self.amend(decisions[1])
        current = status(self.store)
        self.assertEqual(current["items"][2]["owner"], "代表3")
        self.assertNotIn("尊界", current["missed_cutoff"])

        def titles():
            return [i["title"] for i in self.service.weekly_home()["result"]["issues"] if i["type"] == ISSUE_TYPE]

        self.assertNotIn("尊界 · SOP计划", titles())
        self.amend(decisions[0])
        self.assertIn("尊界", status(self.store)["overdue"])
        self.assertIn("尊界 · SOP计划", titles())

    def test_historical_confirmation_after_cutoff_counts_zero_and_is_brand_specific(self):
        self.f.now += timedelta(minutes=1)
        self.service.ensure_weekly()
        state = self.store.state()
        body = {"request_id": str(uuid.uuid4()), "kind": "committee",
                "base_revision": state["committee"]["base_revision"],
                "generation_signature": state["generation_view"]["signature"],
                "committee": {"period": "2026-09", "meeting_date": "2026-09-05", "meeting_no": 1, "level": 3},
                "changes": [{"model_key": key, "month": "2026-10", "quantity": value}
                            for key, value in [(self.f.s9, 0), (self.f.older_r7, 30)]]}
        decision = history_entry.save(self.store, body, "补录人")["decision_id"]
        self.service.ensure_weekly()
        result = self.service.weekly("latest")["weekly_maintenance"]
        self.assertEqual(result["overdue"], ["尊界"])
        self.assertEqual(result["missed_cutoff"], list(BRANDS))
        self.amend(decision, model=self.f.older_r7)
        self.assertEqual(status(self.store)["overdue"], ["智界", "尊界"])
        self.assertEqual(status(self.store)["items"][1]["owner"], "补录人")
        self.f.now += timedelta(days=3)
        self.assertEqual([i["action"] for i in status(self.store)["items"]], ["pending"] * 3)

    def test_edits_of_older_decision_only_count_touched_brands_and_preserve_cutoff(self):
        f = self.f
        f.now = datetime(2026, 11, 13, 12, tzinfo=TZ)
        older = self.store.save_grid_batch(f.confirm(scope="models", models=[f.older_r7, f.s9],
                                                      end_month=f.target))["committee"]["id"]
        f.now = f.now.replace(day=20, hour=14)
        self.assertEqual(status(self.store)["reminders"], list(BRANDS))
        self.amend(older, 200, model=f.s9)
        self.assertEqual(status(self.store)["reminders"], ["智界", "尊界"])
        f.now = f.now.replace(hour=16)
        self.amend(older, 220, model=f.s9, owner="第二人")
        current = status(self.store)
        self.assertEqual(current["missed_cutoff"], ["智界", "尊界"])
        self.assertEqual(current["items"][1]["owner"], "第二人")
        self.amend(older, model=f.s9)
        self.assertEqual(status(self.store)["overdue"], list(BRANDS))

    def test_tag_of_prior_save_counts_at_tag_time_and_blank_scope_does_not(self):
        f = self.f
        eid = list_operations(self.store, "plan")["items"][0]["plan_event"]
        self.store.save_grid_batch(f.confirm(scope="models", models=[f.s9],
                                             start_month=f.next_target, end_month=f.next_target))
        self.assertEqual(status(self.store)["reminders"], list(BRANDS))
        tag = f.confirm(scope="models", models=[f.s9], end_month=f.target)["committee"]
        tag.update(meeting_date="2026-11-09", base_revision=committee_backfill.preview(self.store, eid)["base_revision"])
        did = committee_backfill.confirm(self.store, {"event": eid, "committee": tag}, "补标人")["committee"]["id"]
        self.assertEqual(status(self.store)["items"][1]["owner"], "补标人")
        self.amend(did)
        self.assertEqual(status(self.store)["reminders"], list(BRANDS))

    def test_thursday_notice_is_separate_from_friday_report(self):
        # Beijing time rolls into Thursday without any database writes.
        self.f.now = datetime(2026, 11, 18, 15, 59, 59, tzinfo=timezone.utc)
        self.assertFalse(status(self.store).get("reminders"))
        self.f.now += timedelta(seconds=1)
        week = status(self.store)
        self.assertEqual(week["reminders"], list(BRANDS))
        self.assertFalse(week["due"])
        self.assertFalse(week["overdue"])
        self.assertEqual(self.confirm()["reminders"], ["享界", "尊界"])
        self.f.now = datetime(2026, 11, 20, 14, 59, 59, tzinfo=TZ)
        self.assertEqual(status(self.store)["reminders"], ["享界", "尊界"])
        self.assertIsNone(self.service.weekly_home())
        self.f.now += timedelta(seconds=1)
        week = status(self.store)
        self.assertNotIn("reminders", week)
        self.assertEqual(week["overdue"], ["享界", "尊界"])
        issues = self.service.weekly_home()["result"]["issues"]
        self.assertEqual([i["title"] for i in issues if i.get("type") == ISSUE_TYPE],
                         ["享界 · SOP计划", "尊界 · SOP计划"])

    def test_cutoff_late_changes_and_monday(self):
        self.assertFalse(status(self.store)["due"])
        self.assertEqual(next_check(self.f.now, self.f.now), 1)
        self.assertEqual(next_check(self.f.now, self.f.now + timedelta(seconds=2)), 0)
        self.assertIsNone(self.service.weekly_home())
        self.f.now = datetime(2026, 11, 20, 7, tzinfo=timezone.utc)
        self.assertEqual(status(self.store)["overdue"], ["智界", "享界", "尊界"])
        home = self.service.weekly_home()
        self.assertEqual([i["type"] for i in home["result"]["issues"][:3]], [ISSUE_TYPE] * 3)
        self.assertNotIn("records", home)
        self.f.now = self.f.now.astimezone(TZ) + timedelta(minutes=8)
        self.assertEqual(self.confirm()["overdue"], ["享界", "尊界"])
        self.service.ensure_weekly()
        self.f.now += timedelta(minutes=1)
        self.store.save_grid_batch(self.f.body(changes=[self.f.edit("s9", 343)]))
        issues = self.service.weekly_home()["result"]["issues"]
        self.assertEqual([i["title"] for i in issues if i.get("type") == ISSUE_TYPE], ["尊界 · SOP计划"])
        report = self.service.weekly("latest")
        self.assertEqual(report["weekly_maintenance"]["missed_cutoff"], list(BRANDS))
        self.assertIn(343, [r["quantity"] for r in report["records"] if r["metric"] == "sop_plan"])
        self.service.ensure_weekly()
        archived = self.store.db.execute("SELECT payload FROM reconcile_weekly_archive ORDER BY rowid").fetchall()
        self.assertEqual(len(archived), 2)
        self.assertEqual(json.loads(archived[0][0])["weekly_maintenance"]["overdue"], list(BRANDS))
        self.f.now = datetime(2026, 11, 23, tzinfo=TZ)
        self.assertEqual(status(self.store)["overdue"], [])
        self.assertTrue(all(i["action"] == "pending" for i in status(self.store)["items"]))
        self.assertFalse(any(i.get("type") == ISSUE_TYPE for i in self.service.weekly_home()["result"]["issues"]))
        self.assertEqual(self.service.weekly("latest"), report)
        with self.assertRaises(ValidationError):
            self.confirm()

    def test_confirmation_is_idempotent_and_cannot_override_edits(self):
        before = self.store.state()["plans"]
        self.confirm()
        self.assertEqual(self.confirm(owner="其他人")["items"][0]["owner"], "计划代表")
        self.assertEqual(self.store.state()["plans"], before)
        actions = list_operations(self.store, "plan")["items"]
        self.assertEqual([a["subject"] for a in actions if a["action"] == "维持上周"], ["智界"])
        self.store.save_grid_batch(self.f.body(changes=[self.f.edit("r7-pro", 90), self.f.edit("member-a", 23)]))
        self.assertEqual(status(self.store)["items"][0]["action"], "edited")
        for brand in ("问界", "尚界", "智界"):
            with self.assertRaises(ValidationError):
                self.confirm(brand)
        self.f.now += timedelta(seconds=1)
        self.assertEqual(status(self.store)["overdue"], ["享界", "尊界"])

    def test_excel_sop_change_counts_but_forecast_only_does_not(self):
        from sop.roundtrip import PlanRoundtrip
        from tests.test_roundtrip import download_fixture, export_body, edit_cell

        change = {**self.f.edit("r7-pro", 80), "forecast": 523}
        self.store.save_plans({"owner": "维护人", "changes": [change]})
        self.assertEqual(status(self.store)["items"][0]["action"], "pending")
        trip = PlanRoundtrip(self.store)
        payload = export_body(False, True, ("r7-pro",))
        payload["current_month"] = self.f.current
        for row in payload["rows"]:
            row[1:3] = ["智界", "R7 2026款"]
            if row[3]:
                row[3] = "Pro"
        clean, context = trip.prepare(payload)
        path = self.f.root / "test.xlsx"
        cells = download_fixture(path, clean, context)
        trip.register(path, context)
        edit_cell(path, cells[("r7-pro", self.f.target)], 230)
        trip.import_content(path.read_bytes(), actor="导入人")
        items = status(self.store)["items"]
        self.assertEqual([i["action"] for i in items], ["edited", "pending", "pending"])
        self.assertEqual(items[0]["owner"], "导入人")

    def test_workbench_actor_and_live_home(self):
        http_test = gateway.ReconcileHTTPTest()
        self.addCleanup(http_test.doCleanups)
        http_test.setUp()
        http_test.clock = lambda: self.f.now
        with http_test.running() as (http, _):
            self.f.now += timedelta(minutes=2)
            code, _, data = request(http, "/sop/api/status")
            self.assertEqual(code, 200, data)
            self.assertEqual(datetime.fromisoformat(json.loads(data)["now"]), self.f.now)
            path = "/weekly/latest?home=1"
            self.assertEqual(http_test.api(http, path)["result"]["issues"][0]["type"], ISSUE_TYPE)
            code, _, data = request(http, "/sop/api/weekly-maintenance/keep", method="POST",
                                    body={"week_start": "2026-11-16", "brand": "智界"})
            self.assertEqual(code, 200, data)
            week = json.loads(data)["weekly_maintenance"]
            self.assertEqual(week["items"][0]["owner"], PRINCIPAL)
            self.assertEqual(http_test.api(http, "/weekly/latest")["weekly_maintenance"], week)
            self.assertEqual(http_test.api(http, path)["result"]["issues"][0]["title"], "享界 · SOP计划")
