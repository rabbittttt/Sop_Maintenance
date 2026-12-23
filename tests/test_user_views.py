"""Exercise shared views and per-account preferences through the trusted workbench gateway."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from tests import write_rules
from unittest.mock import patch

from server import make_handler
from sop import user_views
from sop.gateway import GatewayConfig
from sop.store import SOPStore, TZ, ValidationError
from tests.test_portal_gateway import KEY, ORIGIN, RefreshStub, frame_headers, request


ALICE = "EXAMPLE\\alice"
BOB = "EXAMPLE\\bob"
PATH = "/sop/api/user-views"


class UserViewsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="sop-view-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = self.root / "rules.sqlite3"
        write_rules(config, {})
        patcher = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(config)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = self.open_store()
        self.addCleanup(self.store.close)

    def open_store(self):
        return SOPStore(self.root / "test.sqlite3", self.root / "sales.json",
                        lambda: datetime(2026, 11, 19, 12, tzinfo=TZ))

    @contextmanager
    def running(self, *, gateway=True, console_user=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        cfg = GatewayConfig("/sop", ORIGIN, KEY, True) if gateway else None
        server.RequestHandlerClass = make_handler(
            self.store, self.root, server.server_port, source_refresh=RefreshStub(),
            gateway=cfg, console_user=console_user,
        )
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()

    def test_gateway_uses_the_authenticated_account_for_every_operation(self):
        with self.running() as server:
            def call(account, payload=None, path=PATH):
                status, _, content = request(
                    server, path, method="GET" if payload is None else "POST",
                    body=payload, headers=frame_headers(account),
                )
                return status, json.loads(content)

            empty = {"active": "", "views": []}
            self.assertEqual(call(ALICE), (200, empty))
            self.assertEqual(call(None)[0], 403)
            save = {"action": "save", "name": "日常", "config": {"showLocks": True}}
            self.assertEqual(call(ALICE, {**save, "owner": BOB})[0], 400)
            self.assertEqual(call(None, save)[0], 403)
            status, first = call(ALICE, save)
            self.assertEqual(status, 200)
            alice_id = first["active"]
            self.assertEqual(first["id"], alice_id)
            self.assertEqual(call(ALICE.upper())[1], {k: first[k] for k in ("active", "views")})
            status, shared = call(BOB, path=PATH+"?account=EXAMPLE%5Calice")
            self.assertEqual((status, shared["active"]), (200, ""))
            self.assertEqual(shared["views"], [{**first["views"][0], "owned": False}])
            self.assertEqual(shared["views"][0]["owner"], ALICE.lower())
            self.assertTrue(first["views"][0]["owned"])
            self.assertEqual(call(BOB, {"action": "select", "id": alice_id})[1]["active"], alice_id)
            self.assertEqual(call(BOB, {"action": "delete", "id": alice_id})[0], 400)
            status, second = call(BOB, {**save, "config": {"showLocks": False}})
            self.assertEqual(status, 200)
            self.assertNotEqual(second["id"], alice_id)
            self.assertTrue(call(ALICE)[1]["views"][0]["config"]["showLocks"])
            self.assertFalse(call(BOB)[1]["views"][0]["config"]["showLocks"])
            status, remaining = call(ALICE, {"action": "delete", "id": alice_id})
            self.assertEqual((status, remaining["active"]), (200, ""))
            self.assertEqual([v["id"] for v in remaining["views"]], [second["id"]])
            self.assertEqual(call(BOB)[1]["active"], second["id"])

            # Distinct non-ASCII account names must not be joined by Unicode expansion.
            non_ascii = "EXAMPLE\\groß"
            call(non_ascii, save)
            foreign = call("EXAMPLE\\gross")[1]
            self.assertEqual(foreign["active"], "")
            self.assertTrue(all(not v["owned"] for v in foreign["views"]))

    def test_standalone_browser_headers_do_not_become_an_account(self):
        save = {"action": "save", "name": "本地", "config": {}}
        with self.running(gateway=False) as server:
            path = "/api/user-views"
            self.assertEqual(request(server, path)[0], 403)
            self.assertEqual(request(server, path, method="POST", body=save, headers={"Origin": None})[0], 403)
        with self.running(gateway=False, console_user=BOB) as server:
            status, _, _ = request(server, path, method="POST", body=save, headers={"Origin": None})
            self.assertEqual(status, 200)
        self.assertFalse(user_views.get_views(self.store, ALICE)["views"][0]["owned"])
        self.assertEqual(len(user_views.get_views(self.store, BOB)["views"]), 1)

    def test_default_by_name_only_until_an_account_chooses_another_view(self):
        def update(user, action, **fields):
            return user_views.update_views(self.store, user, {"action": action, **fields})

        other = update(ALICE, "save", name="周会", config={})["id"]
        self.assertEqual(user_views.get_views(self.store, BOB)["active"], "")
        default = update(ALICE, "save", name="默认", config={"range": "rolling"})["id"]
        self.assertEqual(user_views.get_views(self.store, BOB)["active"], default)
        self.assertFalse(self.store.db.execute("SELECT 1 FROM user_view_selection WHERE account=?",
                                               (BOB.lower(),)).fetchone())
        update(BOB, "select", id=other)
        update(ALICE, "save", name="默认", config={"brand": "智界"})
        reopened = self.open_store()
        self.addCleanup(reopened.close)
        self.assertEqual(user_views.get_views(reopened, BOB)["active"], other)
        self.assertEqual(user_views.get_views(reopened, ALICE)["active"], default)
        update(ALICE, "delete", id=other)
        self.assertEqual(user_views.get_views(reopened, BOB)["active"], default)
        copy = update(BOB, "copy", name="默认", config={})["id"]
        self.assertEqual(user_views.get_views(reopened, BOB)["active"], copy)
        self.assertEqual(user_views.get_views(reopened, "new_user")["active"], default)

    def test_shared_selection_survives_reload_and_tracks_updates_and_deletion(self):
        def update(user, action, **fields):
            return user_views.update_views(self.store, user, {"action": action, **fields})

        mine = update(ALICE, "save", name="主视图", config={})["id"]
        shared = update(ALICE, "save", name="重点", config={"brand": "智界"})["id"]
        update(ALICE, "select", id=mine)
        update(BOB, "select", id=shared)
        self.assertEqual(user_views.get_views(self.store, ALICE)["active"], mine)
        reopened = self.open_store()
        self.addCleanup(reopened.close)
        self.assertEqual(user_views.get_views(reopened, BOB)["active"], shared)
        update(ALICE, "save", name="重点", config={"brand": "享界"})
        self.assertEqual(user_views.get_views(reopened, BOB)["views"][1]["config"], {"brand": "享界"})
        copy = update(BOB, "copy", name="重点", config={"brand": "尊界"})
        self.assertNotEqual(copy["active"], shared)
        with self.assertRaises(ValidationError):
            update(BOB, "copy", name="重点", config={})
        update(BOB, "select", id=shared)
        update(ALICE, "delete", id=shared)
        after = user_views.get_views(reopened, BOB)
        self.assertEqual(after["active"], "")
        self.assertEqual(after["views"][0]["config"], {"brand": "尊界"})
        with self.assertRaises(ValidationError):
            update(BOB, "select", id=shared)
        self.assertEqual(user_views.get_views(self.store, ALICE)["views"][0]["id"], mine)

    def test_concurrent_tabs_merge_different_views_and_reload_from_database(self):
        other_store = self.open_store()
        self.addCleanup(other_store.close)

        def save(store, name):
            return user_views.update_views(store, ALICE, {"action": "save", "name": name, "config": {"query": name}})

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(save, store, name) for store, name in [(self.store, "甲"), (other_store, "乙")]]
            a, b = [future.result() for future in futures]
        reopened = self.open_store()
        self.addCleanup(reopened.close)
        result = user_views.get_views(reopened, ALICE)
        self.assertEqual({view["id"] for view in result["views"]}, {a["id"], b["id"]})
        self.assertIn(result["active"], {a["id"], b["id"]})
        self.assertEqual(save(self.store, "甲")["id"], a["id"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_import_only_adds_missing_names_and_respects_existing_selection(self):
        def import_views(principal=ALICE, *, active="legacy-a"):
            return user_views.update_views(self.store, principal, {
                "action": "import", "active": active,
                "views": [{"id": "legacy-a", "name": "本地甲", "config": {"showLocks": True}},
                          {"id": "legacy-b", "name": "本地乙", "config": {"showLocks": True}}],
            })

        first = import_views()
        self.assertEqual(first["imported"], 2)
        self.assertEqual(first["active"], first["views"][0]["id"])
        self.assertNotEqual(first["active"], "legacy-a")
        edited = user_views.update_views(self.store, ALICE, {
            "action": "save", "name": "本地乙", "config": {"showLocks": False},
        })
        self.assertEqual(edited["id"], first["views"][1]["id"])
        repeated = import_views()
        self.assertEqual(repeated["imported"], 0)
        self.assertEqual(repeated["active"], edited["id"])
        self.assertFalse(repeated["views"][1]["config"]["showLocks"])
        user_views.update_views(self.store, ALICE, {"action": "select", "id": ""})
        self.assertEqual(import_views()["active"], "")
        bob = import_views(BOB, active="legacy-b")
        self.assertEqual(bob["active"], bob["views"][1]["id"])
        self.assertTrue(bob["views"][1]["config"]["showLocks"])

    def test_too_many_views_in_import_rolls_back_all_rows(self):
        user_views.update_views(self.store, ALICE, {"action": "save", "name": "日常", "config": {}})
        before = user_views.get_views(self.store, ALICE)
        with patch("sop.user_views.MAX_VIEWS", 2):
            with self.assertRaises(ValidationError):
                user_views.update_views(self.store, ALICE, {
                    "action": "import", "active": "legacy-a",
                    "views": [{"id": "legacy-a", "name": "本地甲", "config": {}},
                              {"id": "legacy-b", "name": "本地乙", "config": {}}],
                })
        self.assertEqual(user_views.get_views(self.store, ALICE), before)
