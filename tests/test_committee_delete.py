"""Permanent single-record removal with real SQL and isolated gateway requests."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sqlite3
import threading
import unittest
import uuid

from server import make_handler
from sop import committee, committee_backfill, corrections, history_entry, weekly_maintenance
from sop.committee_adjustments import adjustment_report
from sop.committee_delete import delete_decision
from sop.gateway import GatewayConfig
from sop.operations import list_operations
from sop.store import ConflictError, SOPStore, TZ, ValidationError
from tests import test_committee_decisions as fixtures
from tests.test_portal_gateway import KEY, ORIGIN, PRINCIPAL, request


class CommitteeDeleteTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CommitteeDecisionsTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.store = self.f.store
        self.db = self.store.db
        self.db.execute("PRAGMA foreign_keys=ON")

    def body(self, did):
        return {"id": did, "revision": self.store.get_committee_decision(did)["delete_revision"]}

    def remove(self, did):
        return delete_decision(self.store, self.body(did), "管理员", admin=True)

    def test_gateway_requires_current_admin_even_for_owner(self):
        did = self.store.save_grid_batch(self.f.confirm(owner=PRINCIPAL))["committee"]["id"]
        body = self.body(did)
        path = "/sop/api/committee-decisions/delete"
        server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.addCleanup(server.server_close)

        def handler(writes):
            return make_handler(self.store, self.f.root, server.server_port,
                                gateway=GatewayConfig("/sop", ORIGIN, KEY, writes))

        server.RequestHandlerClass = handler(False)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.02), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        headers = {"X-SOP-User": PRINCIPAL, "X-SOP-Admin": "1"}

        def post(identity, data=body):
            return request(server, path, method="POST", body=data, headers=identity)[0]

        self.assertEqual(post(headers), 403)
        server.RequestHandlerClass = handler(True)
        self.assertEqual(post({"X-SOP-User": PRINCIPAL}, {**body, "admin": True}), 403)
        self.assertEqual(post({**headers, "X-SOP-User": "someone-else"}), 403)
        self.assertEqual(post({**headers, "Origin": "https://other.example.test"}), 403)
        for invalid in ({"id": did}, {**body, "id": True}, {**body, "id": [did]}, {**body, "ids": [did]}):
            self.assertEqual(post(headers, invalid), 400)
        self.assertEqual(post(headers), 200)
        self.assertEqual(post(headers), 400)
        self.assertFalse(self.f.history())
        items = list_operations(self.store, "committee")["items"]
        self.assertEqual([(x["owner"], x["action"], x["subject"]) for x in items],
                         [(PRINCIPAL, "永久删除", f"计委记录 #{did}")])
        self.assertNotIn("decision", items[0])

    def test_one_of_same_meeting_removed_preserves_live_plan_and_refreshes_history(self):
        f = self.f
        scope = dict(scope="models", models=[f.s9], end_month=f.target)
        first = f.dated("2026-11-09", [], **scope)["committee"]["id"]
        request_body = f.confirm(period=f.current, changes=[f.edit("s9", 0)], **scope)
        request_body["committee"]["meeting_date"] = "2026-11-09"
        did = self.store.save_grid_batch(request_body)["committee"]["id"]
        f.dated("2026-11-09", [], level=2, scope="models", models=[f.s7])
        f.now = datetime(2026, 11, 16, 12, tzinfo=TZ)
        before = self.store.data_revision(), committee.revision(self.store)
        self.assertEqual(f.amounts()[1, f.s9, f.target], 0)
        self.assertIn(str(did), self.store.matching(f.target, brand="享界")["decisions"])
        self.remove(did)
        self.assertNotEqual(self.store.data_revision(), before[0])
        self.assertNotEqual(committee.revision(self.store), before[1])
        self.assertEqual(f.saved_plan("s9"), 0)
        self.assertEqual(f.amounts()[1, f.s9, f.target], 75)
        self.assertEqual(set(self.store.matching(f.target, brand="享界")["decisions"]), {str(first)})
        batch = self.store.get_committee_decision(first)["batch_amounts"]
        self.assertEqual([a["decision_id"] for a in batch], [first])
        with self.assertRaises(ValidationError):
            self.store.get_committee_decision(did)
        with self.assertRaisesRegex(ValidationError, "已被管理员删除"):
            self.store.save_grid_batch(request_body)
        for table in ("committee_amounts", "committee_meeting_dates", "valid_committee_amounts", "dated_plan_cells"):
            self.assertFalse(self.db.execute(f"SELECT 1 FROM {table} WHERE decision_id=?", (did,)).fetchone())
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM plan_corrections").fetchone()[0], 0)
        self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())

    def test_date_change_correction_and_void_require_fresh_confirmation(self):
        f = self.f
        for change in ("edit", "void"):
            did = f.dated("2026-11-08", [], scope="models", models=[f.s9], end_month=f.target)["committee"]["id"]
            old = self.body(did)
            date_revision = self.store.get_committee_decision(did)["decision"]["date_revision"]
            committee.save_meeting_date(self.store, {"id": did, "date_revision": date_revision,
                                        "owner": "复核人", "meeting_date": "2026-11-09"})
            with self.assertRaises(ConflictError):
                delete_decision(self.store, old, "管理员", admin=True)
            old = self.body(did)
            cell = {"index": 0, "sop": 120} if change == "edit" else {"index": 0}
            corrections.save(self.store, {"kind": "committee", "id": did, "base_revision": self.store.data_revision(),
                             "action": change, "reason": "核实", "changes": [cell]}, "复核人", True)
            with self.assertRaises(ConflictError):
                delete_decision(self.store, old, "管理员", admin=True)
            live = f.saved_plan("s9")
            self.remove(did)
            self.assertEqual(f.saved_plan("s9"), live)
            self.assertFalse(self.db.execute("SELECT * FROM valid_committee_amounts").fetchall())
            self.assertFalse(self.db.execute("""SELECT 1 FROM plan_corrections WHERE decision_id IS NOT NULL
                                              OR payload IS NOT NULL OR amounts IS NOT NULL""").fetchall())
            self.assertFalse(adjustment_report(self.store)["series"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM plan_corrections").fetchone()[0], 2)

    def test_deleted_tag_frees_original_event_and_invalidates_weekly_status(self):
        f = self.f
        f.now = datetime(2026, 11, 20, 14, tzinfo=TZ)
        event = list_operations(self.store, "plan")["items"][0]["plan_event"]
        tag = f.confirm(scope="models", models=[f.s9], end_month=f.target)["committee"]
        tag.update(meeting_date="2026-11-09", base_revision=committee_backfill.preview(self.store, event)["base_revision"])
        body = {"event": event, "committee": tag}
        did = committee_backfill.confirm(self.store, body, "补标人")["committee"]["id"]
        f.dated("2026-11-20", [], scope="models", models=[f.s7])
        self.assertNotIn("享界", weekly_maintenance.status(self.store)["reminders"])
        self.remove(did)
        self.assertIn("享界", weekly_maintenance.status(self.store)["reminders"])
        self.assertFalse(self.db.execute("SELECT * FROM committee_backfills").fetchone())
        replacement = committee_backfill.confirm(self.store, body, "重新补标")["committee"]["id"]
        self.assertGreater(replacement, did)

    def test_history_only_can_be_reentered_but_old_request_cannot_replay(self):
        state = self.store.state()
        body = dict(request_id=str(uuid.uuid4()), kind="committee", base_revision=state["committee"]["base_revision"],
                    generation_signature=state["generation_view"]["signature"],
                    committee=dict(period="2026-09", meeting_date="2026-09-05", meeting_no=1, level=3),
                    changes=[dict(model_key=self.f.older_r7, month="2026-10", quantity=0)])
        did = history_entry.save(self.store, body, "补录人")["decision_id"]
        self.remove(did)
        with self.assertRaisesRegex(ValidationError, "已被管理员删除"):
            history_entry.save(self.store, body, "补录人")
        body.update(request_id=str(uuid.uuid4()), base_revision=committee.revision(self.store))
        self.assertGreater(history_entry.save(self.store, body, "补录人")["decision_id"], did)

    def test_backdated_grid_keeps_independent_plan_timeline_and_atomic_guards(self):
        f = self.f
        f.now = datetime(2026, 12, 20, 12, tzinfo=TZ)
        self.store.save_grid_batch(f.body(changes=[f.edit("s9", 500)]))
        f.now = datetime(2026, 12, 25, 12, tzinfo=TZ)
        did = f.dated("2026-12-10", [f.edit("s9", 400)], scope="models", models=[f.s7])["committee"]["id"]
        original = self.store.get_committee_decision(did)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE committee_meeting_dates SET meeting_date='2026-12-01'")
        for table in ("committee_decisions", "committee_meeting_dates", "committee_amounts", "dated_plan_cells"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(f"DELETE FROM {table}")
        self.db.execute("""CREATE TEMP TRIGGER test_abort BEFORE DELETE ON committee_decisions
                           BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test rollback"):
            self.remove(did)
        self.db.execute("DROP TRIGGER test_abort")
        self.assertEqual(self.store.get_committee_decision(did), original)
        self.assertFalse(self.db.execute("SELECT * FROM committee_deletions").fetchall())
        self.assertFalse(self.db.execute("SELECT * FROM standalone_plan_cells").fetchall())
        self.remove(did)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM committee_deletions")
        self.store.close()
        f.store = SOPStore(f.db_path, f.source, lambda: f.now)
        self.assertFalse(f.history())
        self.assertEqual([f.daily_plan(f"2026-12-{day}") for day in (10, 19, 20)], [400, 400, 500])
        self.assertEqual(f.saved_plan("s9"), 500)
        self.assertEqual(f.store.db.execute("""SELECT day FROM plan_input_history
            WHERE product_id='s9' AND sop=400""").fetchone()[0], "2026-12-10")
