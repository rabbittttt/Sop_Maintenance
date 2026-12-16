"""Catalog API must import pending sheet input before changing its rows."""
import http.client
import json
import os
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from server import make_handler, runtime_options
from sop.refresh import SalesRefresh
from sop.store import SOPStore, TZ, ValidationError
from tests import empty_rules_db
from tests.test_portal_gateway import frame_headers


class SheetSync:
    def __init__(self, status="synced", checked=True):
        self.lock = threading.RLock()
        self._input_checked = checked
        self.value = status
        self.calls = 0

    def sync(self):
        self.calls += 1
        return {"status": self.value, "message": "sheet state", "conflicts": []}

    def status(self):
        return {"status": self.value}


class CatalogAPITest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        sales = self.root / "sales.json"
        sales.write_text(json.dumps({"meta": {}, "products": [], "sales": []}), encoding="utf-8")
        self.store = SOPStore(self.root / "test.sqlite3", sales, lambda: datetime(2026, 10, 23, 12, tzinfo=TZ))
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.now = 0
        self.refresh = SalesRefresh(self.store, root=self.root, clock=lambda: self.now)
        self.http.RequestHandlerClass = make_handler(self.store, self.root, self.http.server_port, source_refresh=self.refresh)
        self.thread = threading.Thread(target=lambda: self.http.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http.shutdown()
        self.thread.join()
        self.http.server_close()
        self.store.close()
        self.temp.cleanup()

    def request(self, method="GET", body=None, path="/api/products", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.http.server_port)
        connection.request(method, path, json.dumps(body) if body is not None else None,
                           {"Content-Type": "application/json", **(headers or {})})
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def change(self):
        return {"owner": "test", "changes": [{"brand": "A", "model": "Future", "version": "Max"}]}

    def test_member_can_create_and_rename_version_but_model_rename_needs_admin(self):
        code, created = self.request("POST", self.change())
        self.assertEqual(code, 200)
        self.assertNotIn("workbook_sync", created)
        product = created["items"][0]
        self.store.save_plans({"owner": "test", "changes": [{"product_id": product["id"], "month": "2027-12", "sop": 0, "forecast": None, "revision": 0}]})
        reference = {"id": product["id"], "revision": product["revision"]}
        denied, _ = self.request("POST", {"owner": "test", "changes": [{**reference, "model": "Renamed"}]})
        self.assertEqual(denied, 403)
        code, changed = self.request("POST", {"owner": "test", "changes": [{**reference, "version": "Ultra"}]})
        self.assertEqual(code, 200)
        self.assertEqual(changed["items"][0]["id"], product["id"])
        saved = self.request()[1]["items"][0]
        self.assertEqual((saved["model"], saved["version"]), ("Future", "Ultra"))
        self.assertEqual(self.store.state()["plans"][0]["sop"], 0)

    def set_launch_mode(self, *, portal=False, secret_env="SOP_DEV_PROXY_SECRET", hostname="127.0.0.1", writes=True):
        if portal:
            cfg = self.root / "gateway.json"
            origin = f"http://{hostname}:{self.http.server_port}"
            cfg.write_text(json.dumps({"base_path": "/sop", "public_origin": origin,
                                       "proxy_secret_env": secret_env, "allow_writes": writes,
                                       "data_dir": str(self.root), "vehicle_rules_db": str(empty_rules_db)}), encoding="utf-8")
            with patch.dict(os.environ, {secret_env: "d" * 48}):
                options, gateway = runtime_options(["--gateway-config", str(cfg)])
            headers = {"Origin": origin, "X-SOP-Proxy-Key": "d" * 48, **frame_headers("developer")}
        else:
            with patch.dict(os.environ):
                options, gateway = runtime_options(["--local-debug", "--data-dir", str(self.root)])
            headers = {}
        self.http.RequestHandlerClass = make_handler(self.store, self.root, self.http.server_port,
            source_refresh=self.refresh, gateway=gateway, local_debug=options.local_debug)
        return (gateway.base_path if gateway else "") + "/api", headers

    def test_local_debug_can_rename_and_retire_models_in_both_launch_modes(self):
        for portal in (False, True):
            with self.subTest(portal=portal):
                base, headers = self.set_launch_mode(portal=portal)
                if portal:
                    self.assertFalse(self.request(path=base + "/session", headers=headers)[1]["canManageModels"])
                    headers["X-SOP-Admin"] = "1"
                status, session = self.request(path=base + "/session", headers=headers)
                self.assertEqual((status, session["canWrite"], session["canManageModels"]), (200, True, True))
                path = base + "/products"
                model = "Portal" if portal else "Console"
                status, result = self.request("POST", {"changes": [{"brand": "A", "model": model, "version": "Max"}]},
                                              path, headers)
                self.assertEqual(status, 200, result)
                row = next(p for p in result["items"] if p["model"] == model)
                pid = row["id"]
                def update_model(product, **fields):
                    return self.request("POST", {"changes": [{"id": pid, "revision": product["revision"], **fields}],
                                                 "model_groups": [[pid]]}, path, headers)
                status, result = update_model(row, model=model + " 2028款")
                self.assertEqual(status, 200, result)
                renamed = next(p for p in result["items"] if p["id"] == pid)
                self.assertEqual(renamed["model"], model + " 2028款")
                status, result = update_model(renamed, active=False, plan_revisions={})
                self.assertEqual(status, 200, result)
                saved = next(p for p in self.store.list_products()["items"] if p["id"] == pid)
                self.assertFalse(saved["active"])

    def model_delete_payload(self, product_ids):
        catalog = {row["id"]: row for row in self.store.list_products()["items"]}
        group = [{"id": pid, "revision": catalog[pid]["revision"]} for pid in product_ids]
        view = self.store.generation_view()
        return {"request_id": str(uuid.uuid4()), "owner": "test", "generation_mode": view["mode"],
                "generation_rule_signature": view["rule_signature"], "data_revision": self.store.data_revision(),
                "model_deletions": [group]}

    def test_save_model_deletion_uses_existing_management_permission(self):
        (self.root / "model_admins.json").write_text('["developer"]', encoding="utf-8")
        for mode in ("console", "source-portal", "release-portal"):
            with self.subTest(mode=mode):
                base, headers = self.set_launch_mode(portal=mode != "console",
                    secret_env="SOP_PROXY_SECRET" if mode == "release-portal" else "SOP_DEV_PROXY_SECRET")
                new_model = {"changes": [{"brand": "A", "model": mode + " 2027款", "version": "Max"}]}
                status, result = self.request("POST", new_model, base + "/products", headers)
                self.assertEqual(status, 200, result)
                pid = result["items"][0]["id"]
                save_path = base + "/plans/batch-edit"
                body = self.model_delete_payload([pid])
                if mode == "release-portal":
                    member = {**headers, **frame_headers("member"), "X-SOP-User": "member"}
                    self.assertEqual(self.request("POST", body, save_path, member)[0], 403)
                    self.assertEqual([p["id"] for p in self.store.list_products()["items"]], [pid])
                    headers["X-SOP-User"] = "developer"
                    self.assertEqual(self.request("POST", body, save_path, headers)[0], 403)
                if mode != "console":
                    headers["X-SOP-Admin"] = "1"
                status, result = self.request("POST", body, save_path, headers)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["deleted_model_count"], 1)
                self.assertEqual(self.store.list_products()["items"], [])

    def test_permanent_delete_rejects_stale_or_partial_group_atomically(self):
        base, headers = self.set_launch_mode()
        changes = [{"brand": "A", "model": "Future 2027款", "version": version} for version in ("Max", "Ultra")]
        rows = self.store.save_products({"changes": changes})["items"]
        ids = [product["id"] for product in rows]
        path = base + "/plans/batch-edit"
        stale = self.model_delete_payload(ids)
        self.store.save_plans({"owner": "other", "changes": [{"product_id": ids[0], "month": "2027-01",
                                                              "forecast": None, "sop": 29, "revision": 0}]})
        status, result = self.request("POST", stale, path, headers)
        self.assertEqual(status, 409, result)
        partial = self.model_delete_payload(ids[:1])
        status, result = self.request("POST", partial, path, headers)
        self.assertIn(status, (400, 409), result)
        self.assertEqual({p["id"] for p in self.store.list_products()["items"]}, set(ids))
        self.assertEqual(self.store.state()["plans"][0]["sop"], 29)

    def test_model_deletion_survives_source_refresh_and_restart_and_preserves_snapshot(self):
        base, headers = self.set_launch_mode()
        source = {"meta": {}, "products": [], "sales": [], "model_sales": []}
        ids = ("max26", "ultra26", "max27")
        for pid, year, version in zip(ids, (2026, 2026, 2027), ("Max", "Ultra", "Max")):
            generation = f"智界 R7 {year}款"
            source["products"].append({"id": pid, "brand": "智界", "model": "R7",
                                       "generation": generation, "version": version})
            source["sales"].append({"product_id": pid, "month": "2026-10", "metric": "locked_orders", "value": 3})
        for year in (2026, 2027):
            source["model_sales"].append({"brand": "智界", "model": "R7", "generation": f"智界 R7 {year}款",
                                          "month": "2026-10", "metric": "locked_orders", "value": 7})
        self.store.sales_path.write_text(json.dumps(source), encoding="utf-8")
        self.store.record_sales()
        self.store.save_plans({"owner": "test", "changes": [
            {"product_id": pid, "month": "2027-01", "sop": 10, "forecast": 11, "revision": 0} for pid in ids]})
        self.store.save_receipts({"owner": "test", "changes": [
            {"product_id": pid, "month": "2026-09", "quantity": 4, "revision": 0} for pid in ids]})
        before = self.store.manual_snapshot()
        previous_snapshot = self.store.get_snapshot(before["snapshot"]["id"])
        history = self.store.history("max26")["items"]
        self.assertTrue(history)
        save = self.model_delete_payload(ids[:2])
        status, result = self.request("POST", save, base + "/plans/batch-edit", headers)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["deleted_model_count"], 1)
        new_version = {**source["products"][0], "id": "pro26", "version": "Pro"}
        source["products"].append(new_version)
        self.store.sales_path.write_text(json.dumps(source), encoding="utf-8")
        self.store.record_sales()
        db, sales, clock = self.store.db_path, self.store.sales_path, self.store.clock
        self.store.close()
        self.store = SOPStore(db, sales, clock)
        self.assertEqual({row["id"] for row in self.store.list_products()["items"]}, {"max27"})
        for table, column in (("product_catalog", "id"), ("plans", "product_id"), ("shipments", "product_id")):
            records = self.store.db.execute(f"SELECT DISTINCT {column} FROM {table}")
            self.assertEqual({row[0] for row in records}, {"max27"}, table)
        state = self.store.state()
        for field in ("plans", "receipts", "sales"):
            self.assertEqual({row["product_id"] for row in state[field]}, {"max27"}, field)
        self.assertEqual({row["generation"] for row in state["model_sales"]}, {"智界 R7 2027款"})
        self.assertEqual(self.store.get_snapshot(before["snapshot"]["id"]), previous_snapshot)
        self.assertTrue(all(event in self.store.history("max26")["items"] for event in history))
        after = self.store.manual_snapshot()
        for field in ("plans", "receipts", "sales"):
            self.assertEqual({row["product_id"] for row in after[field]}, {"max27"}, field)

    def test_debug_grant_requires_local_source_launcher_writable_gateway_and_local_listener(self):
        for settings in ({"secret_env": "SOP_PROXY_SECRET"}, {"hostname": "portal.example.test"}, {"writes": False}):
            with self.subTest(settings=settings):
                base, headers = self.set_launch_mode(portal=True, **settings)
                status, session = self.request(path=base + "/session", headers=headers)
                self.assertEqual((status, session["canManageModels"]), (200, False))
                if settings.get("writes") is False:
                    self.assertEqual(self.request("POST", self.change(), base + "/products", headers)[0], 403)
        base, headers = self.set_launch_mode(portal=True)
        headers["X-SOP-Admin"] = "1"
        without_identity = {k: v for k, v in headers.items() if k != "Sop-Frame-Identity"}
        self.assertFalse(self.request(path=base + "/session", headers=without_identity)[1]["canManageModels"])
        self.assertEqual(self.request(path=base + "/session", headers={})[0], 403)
        base, headers = self.set_launch_mode()
        with patch.object(self.http, "server_address", ("0.0.0.0", self.http.server_port)):
            self.assertFalse(self.request(path=base + "/session", headers=headers)[1]["canManageModels"])

    def test_revision_conflict_is_exposed(self):
        _, created = self.request("POST", self.change())
        product = created["items"][0]
        code, _ = self.request("POST", {"changes": [{"id": product["id"], "revision": 0, "model": "Wrong"}]})
        self.assertEqual(code, 409)
        self.assertEqual(self.store.list_products()["items"][0]["model"], "Future")

    def test_rejected_refresh_preserves_published_source(self):
        previous = self.store.sales_path.read_bytes()

        class Reader:
            @staticmethod
            def refresh(output_path):
                candidate = {"meta": {}, "products": [], "sales": [], "model_sales": []}
                output_path.write_text(json.dumps(candidate), encoding="utf-8")
                return candidate

        with patch.object(self.refresh, "reader", Reader.refresh), patch.object(self.store, "validate_source_data", side_effect=ValidationError("来源冲突")):
            code, waiting = self.request("POST", {}, "/api/refresh")
            self.assertEqual((code, waiting["status"]), (200, "waiting"))
            self.now += self.refresh.stable_seconds
            code, error = self.request("POST", {}, "/api/refresh")
            self.assertIn("来源冲突", error["error"])
        self.assertEqual(code, 400)
        self.assertEqual(self.store.sales_path.read_bytes(), previous)
        self.assertEqual(list(self.root.glob(".sales-*.pending.json")), [])


if __name__ == "__main__":
    unittest.main()
