"""Main-table saves are atomic and safe to retry, including catalog changes."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from tests import write_rules
import uuid
from datetime import datetime, timedelta
from itertools import count
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server import make_handler
from sop.order_identity import subject_id
from sop.plan_scope import MODEL_PLAN_LABEL
from sop.store import ConflictError, ModelAdminRequired, SOPStore, TZ, ValidationError


class GridBatchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sop-grid-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / "rules.sqlite3"
        write_rules(self.config, {'智界 Together 2026款汇总': ['智界 A 2026款', '智界 B 2026款']})
        rule_patch = patch("sop.source_rules.RULES_DB_PATH", self.config)
        rule_patch.start()
        self.addCleanup(rule_patch.stop)
        source = self.root / "sales.json"
        source.write_text(json.dumps({"meta": {}, "products": [
            {"id": pid, "brand": "智界", "model": pid.upper(), "generation": f"智界 {pid.upper()} 2026款", "version": "Max"}
            for pid in ("a", "b", "c")], "sales": []}), encoding="utf-8")
        self.store = SOPStore(self.root / "test.sqlite3", source, lambda: datetime(2026, 10, 29, 12, tzinfo=TZ))
        self.addCleanup(lambda: self.store.close())
        self.store.save_plans({"owner": "original", "notes": "保留原说明", "changes": [
            {"product_id": pid, "month": "2026-10", "sop": value, "forecast": 100 + value, "revision": 0}
            for pid, value in (("a", 10), ("b", 20))]})

    def body(self, **changes):
        view = self.store.generation_view()
        return {"request_id": str(uuid.uuid4()), "owner": "网页维护人", "generation_mode": view["mode"],
                "generation_rule_signature": view["rule_signature"], "changes": [], "catalog_changes": [], "entries": [], **changes}

    def product(self, pid):
        return next(p for p in self.store.read_sales(include_excluded=True)["products"] if p["id"] == pid)

    def plan(self, pid="a", month="2026-10"):
        row = self.store.db.execute("SELECT * FROM plans WHERE product_id=? AND month=?", (pid, month)).fetchone()
        return dict(row) if row else None

    def edit(self, sop=11, pid="a", month="2026-10"):
        return {"product_id": pid, "month": month, "sop": sop, "revision": (self.plan(pid, month) or {}).get("revision", 0)}

    def entry(self, client_id="new", model="New 2027款"):
        return {"client_id": client_id, "brand": "智界", "model": model, "version": "Plus",
                "plans": [{"month": "2026-11", "sop": 0}, {"month": "2027-01", "sop": 12}]}

    def delete(self, pid="b"):
        return {"id": pid, "revision": self.product(pid)["revision"], "active": False,
                "plan_revisions": {r["month"]: r["revision"] for r in self.store.db.execute("SELECT month,revision FROM plans WHERE product_id=?", (pid,))}}

    def rename(self, pid="b"):
        return {"id": pid, "revision": self.product(pid)["revision"], "version": "Premium"}

    def tables(self):
        return {name: [tuple(r) for r in self.store.db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
                for name in ("product_catalog", "plans", "events", "catalog_versions", "grid_batch_requests")}

    def test_switch_to_order_rules_keeps_the_summary_plan_identity(self):
        self.store.update_settings({"generation_mode": "summary"})
        name = "智界 Together 2026款汇总"
        original = next(p for p in self.store.state()["products"]
                        if p.get("summary_generation") == name and not p.get("read_only"))
        pid = original["id"]
        self.store.save_grid_batch(self.body(changes=[self.edit(123, pid=pid)]))
        source = self.store.sales_path
        data = json.loads(source.read_text(encoding="utf-8"))
        subjects = {p["generation"]: {"id": subject_id(p["generation"]), "brand": "智界",
                                      "members": [], "is_aggregate": False} for p in data["products"]}
        subjects[name] = {"id": subject_id(name), "brand": "智界", "is_aggregate": True,
                          "members": ["智界 A 2026款", "智界 B 2026款"]}
        data["meta"]["order_subjects"] = subjects
        source.write_text(json.dumps(data), encoding="utf-8")
        state = self.store.state()
        self.assertEqual([p["id"] for p in self.store._catalog_items()
                          if p.get("summary_generation") == name], [pid])
        parent = next(p for p in state["products"] if p["id"] == pid)
        self.assertEqual(parent["subject_id"], subject_id(name))
        self.assertEqual(self.plan(pid)["sop"], 123)
        self.store._validate_model_plan_catalog()

    def test_existing_duplicate_does_not_block_other_models(self):
        def total(model):
            return {**self.entry(model=model), "version": MODEL_PLAN_LABEL, "plan_level": "model", "plans": []}

        def create(model):
            return self.store.save_grid_batch(self.body(entries=[total(model)]))["entry_ids"]["new"]

        first = create("Old 2027款")
        original = create("Existing 2027款")
        # Simulate two historical catalog IDs for the same year, with an inactive row.
        self.store.db.execute("""INSERT INTO product_catalog
            (id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month)
            SELECT 'legacy-copy',source_json,overrides_json,0,0,revision,created_at,updated_at,start_month
            FROM product_catalog WHERE id=?""", (original,))
        with self.assertRaisesRegex(ValidationError, "Existing 2027款"):
            self.store._validate_model_plan_catalog()

        new = create("Future 2028款")
        self.store.save_grid_batch(self.body(changes=[self.edit(42, pid=new)]))
        self.assertEqual(self.plan(new)["sop"], 42)
        self.store.save_products({"changes": [{"brand": "智界", "model": "Future 2028款", "version": "Max"}]})
        body = self.body(data_revision=self.store.data_revision(), model_deletions=[
            [{"id": first, "revision": self.product(first)["revision"]}]])
        self.assertEqual(self.store.save_grid_batch(body)["deleted_model_count"], 1)
        self.assertNotIn(first, {p["id"] for p in self.store._catalog_items()})
        self.assertFalse(self.product("legacy-copy")["active"])
        self.assertTrue(self.product(original)["active"])

        with self.assertRaisesRegex(ValidationError, "一条车型总量"):
            self.store.save_products({"changes": [{"id": new, "revision": self.product(new)["revision"],
                                                   "model": "Existing 2027款"}]})
        self.assertEqual(self.product(new)["model"], "Future 2028款")
        with self.assertRaisesRegex(ValidationError, "已存在"):
            create("Future 2028款")
        self.assertEqual(self.plan(new)["sop"], 42)

    def test_model_identity_and_last_version_require_catalog_admin(self):
        # Importing a new year and changing ordinary plan cells still work for a member.
        created = self.store.save_grid_batch(self.body(entries=[self.entry("v1"), {
            **self.entry("v2"), "version": "Base"}], changes=[self.edit()]), can_manage_models=False)
        first, last = (created["entry_ids"][name] for name in ("v1", "v2"))
        self.store.save_products({"changes": [{"id": first, "revision": self.product(first)["revision"],
                                              "active": False}]}, can_manage_models=False)
        for change in ({"model": "Different 2027款"}, {"brand": "享界"}, {"active": False}):
            with self.subTest(change=change), self.assertRaises(ModelAdminRequired):
                self.store.save_products({"owner": "admin", "canManageModels": True, "changes": [
                    {"id": last, "revision": self.product(last)["revision"], **change}]}, can_manage_models=False)
        request = self.body(changes=[self.edit(999)], catalog_changes=[self.delete(last)])
        for admin in (False, True):
            with self.subTest(admin=admin), self.assertRaisesRegex(ValidationError, "车型设置"):
                self.store.save_grid_batch(request, can_manage_models=admin)
        self.assertEqual(self.plan()["sop"], 11)
        self.assertTrue(self.product(last)["active"])

    def test_admin_group_edit_detects_concurrent_version_creation(self):
        pid = self.store.save_grid_batch(self.body(entries=[self.entry()]))["entry_ids"]["new"]
        removal = {"changes": [self.delete(pid)], "model_groups": [[pid]]}
        self.store.save_grid_batch(self.body(entries=[{**self.entry(), "version": "Base"}]))
        with self.assertRaises(ConflictError):
            self.store.save_products(removal, can_manage_models=True)
        self.assertTrue(self.product(pid)["active"])

    def test_one_save_edits_renames_and_adds_without_erasing_history(self):
        from sop.operations import list_operations

        start, ticks = self.store.clock(), count(1)
        self.store.clock = lambda: start + timedelta(microseconds=next(ticks))
        original_b = self.plan("b")
        result = self.store.save_grid_batch(self.body(changes=[self.edit()], entries=[self.entry()], catalog_changes=[
            self.rename("a")]))
        self.assertEqual((result["saved_count"], result["created_count"], result["deactivated_count"]), (3, 1, 0))
        self.assertEqual((self.plan()["sop"], self.plan()["forecast"], self.plan()["notes"]), (11, 110, "保留原说明"))
        self.assertEqual(self.product("a")["version"], "Premium")
        self.assertTrue(self.product("b")["active"])
        self.assertEqual(self.plan("b"), original_b)
        pid = result["entry_ids"]["new"]
        self.assertEqual(self.plan(pid, "2026-11")["sop"], 0)
        self.assertEqual(self.plan(pid, "2027-01")["sop"], 12)
        self.assertEqual(len(self.store.history("a")["items"]), 2)
        record = list_operations(self.store)["items"][0]
        self.assertEqual((record["owner"], len(record["changes"])), ("网页维护人", 4))
        plan_changes = list_operations(self.store, "plan")["items"][0]["changes"]
        self.assertEqual(len(plan_changes), 3)
        self.assertIn("Premium", plan_changes[0]["subject"])
        self.assertIn("New 2027款", plan_changes[1]["subject"])

    def test_invalid_new_cell_rolls_back_other_changes_and_receipt(self):
        before = self.tables()
        entry = self.entry(); entry["plans"][0]["sop"] = -1
        with self.assertRaises(ValidationError):
            self.store.save_grid_batch(self.body(changes=[self.edit()], catalog_changes=[self.rename()], entries=[entry]))
        self.assertEqual(self.tables(), before)

    def test_stale_cell_or_catalog_revision_rolls_back_complete_batch(self):
        for field in ("plan", "catalog"):
            with self.subTest(field=field):
                request = self.body(changes=[self.edit()], entries=[self.entry()], catalog_changes=[self.rename()])
                if field == "plan": request["changes"][0]["revision"] = 0
                else: request["catalog_changes"][0]["revision"] = 0
                before = self.tables()
                with self.assertRaises(ConflictError): self.store.save_grid_batch(request)
                self.assertEqual(self.tables(), before)

    def test_settings_endpoint_retires_one_model_year_and_preserves_its_plans(self):
        from sop.gateway import GatewayConfig
        from tests.test_portal_gateway import KEY, ORIGIN, frame_headers, request

        entries = [self.entry("plus"), {**self.entry("base"), "version": "Base"},
                   self.entry("other", model="New 2026款")]
        created = self.store.save_grid_batch(self.body(entries=entries))["entry_ids"]
        members = [created["plus"], created["base"]]
        payload = {"changes": [self.delete(pid) for pid in members], "model_groups": [members]}
        server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        server.RequestHandlerClass = make_handler(self.store, self.root, server.server_port,
                                                  gateway=GatewayConfig("/sop", ORIGIN, KEY, True))
        worker = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

        def submit(account, body):
            headers = {**frame_headers(account), "X-SOP-User": account, "X-SOP-Admin": "1" if account == "testadmin" else "0"}
            status, _, data = request(server, "/sop/api/products", method="POST", headers=headers, body=body)
            return status, json.loads(data)

        self.assertEqual(submit("member", payload)[0], 403)
        self.assertTrue(all(self.product(pid)["active"] for pid in members))
        self.store.save_plans({"owner": "同事", "changes": [{"product_id": members[0], "month": "2027-12",
                                                         "sop": 15, "forecast": None, "revision": 0}]})
        status, result = submit("testadmin", payload)
        self.assertEqual(status, 409, result)
        self.assertEqual(result["conflicts"][0]["reason"], "plans_changed")
        self.assertTrue(all(self.product(pid)["active"] for pid in members))
        payload["changes"] = [self.delete(pid) for pid in members]
        history = self.store.history(members[0], "2027-12")["items"]
        status, result = submit("testadmin", payload)
        self.assertEqual(status, 200, result)
        self.assertTrue(all(not self.product(pid)["active"] for pid in members))
        self.assertTrue(self.product(created["other"])["active"])
        self.assertEqual(self.plan(members[0], "2027-12")["sop"], 15)
        self.assertEqual(self.store.history(members[0], "2027-12")["items"], history)

    def test_retry_after_restart_returns_same_result_and_ids(self):
        request = self.body(changes=[self.edit()], entries=[self.entry()], catalog_changes=[self.rename()])
        first = self.store.save_grid_batch(request)
        before = self.tables()
        self.store.close()
        self.store = SOPStore(self.root / "test.sqlite3", self.root / "sales.json", lambda: datetime(2026, 10, 29, 12, tzinfo=TZ))
        self.assertEqual(self.store.save_grid_batch(copy.deepcopy(request)), first)
        self.assertEqual(self.tables(), before)
        request["changes"][0]["sop"] = 99
        with self.assertRaisesRegex(ValidationError, "同一保存编号"):
            self.store.save_grid_batch(request)
        self.assertEqual(self.tables(), before)

    def test_readonly_hidden_ids_and_stale_rules_cannot_be_saved(self):
        stale = self.body(changes=[self.edit()])
        self.store.update_settings({"generation_mode": "detail"})
        with self.assertRaisesRegex(ValidationError, "代际范围"): self.store.save_grid_batch(stale)
        self.store.update_settings({"generation_mode": "summary"})
        virtual = next(p for p in self.store.state()["products"] if p.get("read_only"))
        with self.assertRaisesRegex(ValidationError, "只读"):
            self.store.save_grid_batch(self.body(changes=[{"product_id": virtual["id"], "month": "2026-10", "sop": 1, "revision": 0}]))
        self.assertEqual(self.store.save_grid_batch(self.body(changes=[self.edit(sop=12)]))["saved_count"], 1)
        self.assertEqual(self.plan("a")["sop"], 12)
        request = self.body(changes=[self.edit(pid="c")])
        write_rules(self.config, {})
        with self.assertRaisesRegex(ValidationError, "共享规则"): self.store.save_grid_batch(request)

    def test_new_entries_reject_duplicates_and_allow_expanded_single_generations(self):
        request = self.body(entries=[{**self.entry(), "model": "A 2026款", "version": "Max"}])
        with self.assertRaisesRegex(ValidationError, "已存在"): self.store.save_grid_batch(request)
        with self.assertRaises(ValidationError): self.store.save_grid_batch(self.body(entries=[self.entry(), self.entry()]))
        self.store.update_settings({"generation_mode": "summary"})
        added = self.store.save_grid_batch(self.body(entries=[{**self.entry(), "model": "A 2026款",
            "parent_generation": "智界 Together 2026款汇总"}]))
        self.assertEqual(added["created_count"], 1)
        self.assertIn(added["entry_ids"]["new"], {p["id"] for p in self.store.state()["generation_members"]["products"]})
        result = self.store.save_grid_batch(self.body(entries=[self.entry()]))
        self.assertEqual(result["created_count"], 1)

    def test_plan_range_numeric_validation_and_deleted_cell_are_atomic(self):
        bad = [self.body(changes=[self.edit(pid="c", month="2028-01")]),
               self.body(changes=[self.edit(sop=True)]),
               self.body(changes=[self.edit(pid="b")], catalog_changes=[self.delete()])]
        before = self.tables()
        for request in bad:
            with self.assertRaises(ValidationError): self.store.save_grid_batch(request)
            self.assertEqual(self.tables(), before)

    def test_closed_month_rolls_back_grid_creation_and_allows_unchanged_history(self):
        october, november = "2026-10", "2026-11"
        with patch.object(self.store, "clock", return_value=datetime(2026, 11, 1, tzinfo=TZ)):
            before = self.tables()
            entry = {**self.entry(), "plans": [{"month": october, "sop": 0}]}
            request = self.body(changes=[self.edit(month=november)], entries=[entry], catalog_changes=[self.rename()])
            with self.assertRaisesRegex(ValidationError, "2026-10.*历史月份"):
                self.store.save_grid_batch(request)
            self.assertEqual(self.tables(), before)

            result = self.store.save_grid_batch(self.body(changes=[self.edit(sop=10), self.edit(month=november)]))
            self.assertEqual(result["saved_count"], 1)
            self.assertEqual((self.plan(month=october)["sop"], self.plan(month=october)["revision"]), (10, 1))
            self.assertEqual(self.plan(month=november)["sop"], 11)

    def test_confirmed_receipt_correction_records_historical_and_current_reasons_separately(self):
        october, november = "2026-10", "2026-11"
        with patch.object(self.store, "clock", return_value=datetime(2026, 11, 1, tzinfo=TZ)):
            changes = [self.edit(sop=0, month=october), self.edit(sop=18, month=november)]
            with self.assertRaises(ValidationError):
                self.store.save_grid_batch(self.body(changes=changes))
            with self.assertRaises(ValidationError):
                self.store.save_grid_batch(self.body(changes=changes, historical_receipt_correction=october))

            result = self.store.save_grid_batch(self.body(
                changes=changes, historical_receipt_correction="2026-11", reason="正常滚动调整",
            ))
            self.assertEqual(result["saved_count"], 2)
            self.assertEqual((self.plan(month=october)["sop"], self.plan(month=october)["forecast"]), (0, 110))
            self.assertEqual(self.plan(month=november)["sop"], 18)
            historical = self.store.history("a", october)["items"][0]
            self.assertEqual((historical["owner"], historical["reason"]), ("网页维护人", "按实际入库量修正"))
            self.assertEqual(self.store.history("a", november)["items"][0]["reason"], "正常滚动调整")

    def test_confirmed_receipt_correction_rejects_clearing_and_new_catalog_identity(self):
        october, november = "2026-10", "2026-11"
        with patch.object(self.store, "clock", return_value=datetime(2026, 11, 1, tzinfo=TZ)):
            before = self.tables()
            historical_values = [{"month": october, "sop": 0}]
            requests = (
                {"changes": [self.edit(sop=None, month=october)]},
                {"entries": [{**self.entry(), "plan_level": "model", "plans": historical_values}]},
                {"entries": [{**self.entry(model="C 2026款"), "plans": historical_values}]},
            )
            for fields in requests:
                with self.subTest(fields=fields):
                    changes = [self.edit(month=november), *fields.get("changes", [])]
                    with self.assertRaises(ValidationError):
                        self.store.save_grid_batch(self.body(
                            changes=changes, entries=fields.get("entries", []), historical_receipt_correction="2026-11",
                        ))
                    self.assertEqual(self.tables(), before)

    def test_only_confirmed_historical_receipts_extend_the_correction_period(self):
        self.store.save_products({"changes": [{"id": "c", "revision": self.product("c")["revision"],
                                               "start_month": "2027-03"}]})
        with patch.object(self.store, "clock", return_value=datetime(2026, 11, 1, tzinfo=TZ)):
            self.store.save_receipts({"owner": "test", "changes": [
                {"product_id": "c", "month": month, "quantity": 0, "status": status}
                for month, status in [("2026-09", "pending"), ("2026-10", "settled"), ("2026-12", "settled")]]})
            confirmed = self.edit(pid="c", month="2026-10", sop=4)
            for invalid in ("2026-09", "2026-12"):
                with self.subTest(invalid=invalid), self.assertRaisesRegex(ValidationError, "起止范围"):
                    self.store.save_grid_batch(self.body(historical_receipt_correction="2026-11",
                        changes=[confirmed, self.edit(pid="c", month=invalid, sop=10)]))
                self.assertIsNone(self.plan("c", "2026-10"))
            result = self.store.save_grid_batch(self.body(historical_receipt_correction="2026-11", changes=[confirmed]))
            self.assertEqual(result["saved_count"], 1)
            self.assertEqual(self.plan("c", "2026-10")["actual_receipt"], 4)

    def test_confirmed_receipt_correction_can_materialize_an_existing_models_total(self):
        october = "2026-10"
        self.store.save_plans({"owner": "original", "changes": [
            {"product_id": "c", "month": october, "sop": 12, "forecast": None, "revision": 0},
        ]})
        with patch.object(self.store, "clock", return_value=datetime(2026, 11, 1, tzinfo=TZ)):
            entry = {**self.entry(model="C 2026款"), "version": "", "plan_level": "model",
                     "plans": [{"month": october, "sop": 15}]}
            result = self.store.save_grid_batch(self.body(entries=[entry], historical_receipt_correction="2026-11"))
            pid = result["entry_ids"]["new"]
            self.assertEqual(self.plan(pid, october)["sop"], 15)
            self.assertEqual(self.plan("c", october)["sop"], 12)
            self.assertEqual(self.store.history(pid, october)["items"][0]["reason"], "按实际入库量修正")

    def test_rules_changing_between_view_and_validation_leave_values_untouched(self):
        request = self.body(changes=[self.edit()])
        before = self.tables()
        original = self.store.read_sales
        def changed():
            result = original()
            write_rules(self.config, {})
            return result
        with patch.object(self.store, "read_sales", side_effect=changed), self.assertRaisesRegex(ValidationError, "规则正在变化"):
            self.store.save_grid_batch(request)
        self.assertEqual(self.tables(), before)

    def test_console_edits_additions_without_file_but_cannot_delete_model(self):
        maintenance = self.root / "input_file" / "SOP计划维护.xlsx"
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        http_server.RequestHandlerClass = make_handler(self.store, self.root, http_server.server_port)
        thread = threading.Thread(target=lambda: http_server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", http_server.server_port)
        try:
            request = self.body(changes=[self.edit(25)], entries=[self.entry()], catalog_changes=[self.delete()])
            connection.request("POST", "/api/plans/batch-edit", json.dumps(request), {"Content-Type": "application/json"})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 400, result)
            self.assertIn("车型设置", result["error"])
            self.assertEqual(self.plan()["sop"], 10)
            self.assertTrue(self.product("b")["active"])
            request["catalog_changes"] = []
            connection.request("POST", "/api/plans/batch-edit", json.dumps(request), {"Content-Type": "application/json"})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 200, result)
            self.assertNotIn("workbook_sync", result)
            self.assertEqual(self.plan()["sop"], 25)
            self.assertEqual(self.plan(result["entry_ids"]["new"], "2027-01")["sop"], 12)
            self.assertTrue(self.product("b")["active"])
            self.assertFalse(maintenance.exists())
        finally:
            connection.close()
            http_server.shutdown()
            thread.join()
            http_server.server_close()

    def test_http_revision_check_and_retry_require_no_file(self):
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        http_server.RequestHandlerClass = make_handler(self.store, self.root, http_server.server_port)
        thread = threading.Thread(target=lambda: http_server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        def request(body):
            conn = http.client.HTTPConnection("127.0.0.1", http_server.server_port)
            conn.request("POST", "/api/plans/batch-edit", json.dumps(body), {"Content-Type": "application/json"})
            response = conn.getresponse(); result = response.status, json.loads(response.read()); conn.close()
            return result
        try:
            first = self.body(entries=[self.entry()])
            code, result = request(first)
            self.assertEqual(code, 200, result)
            self.assertFalse((self.root / "input_file" / "SOP计划维护.xlsx").exists())
            code, retried = request(first)
            self.assertEqual(code, 200)
            self.assertEqual(retried["entry_ids"], result["entry_ids"])
            current = self.body(changes=[self.edit()], entries=[self.entry("another", "Other 2027款")])
            self.store.save_plans({"owner":"peer", "changes":[{
                "product_id":"a","month":"2026-10","sop":33,"forecast":110,"revision":self.plan()["revision"]}]})
            code, result = request(current)
            self.assertEqual(code, 409, result)
            self.assertEqual(self.plan()["sop"], 33)
            self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM grid_batch_requests").fetchone()[0], 1)
        finally:
            http_server.shutdown(); thread.join(); http_server.server_close()


if __name__ == "__main__":
    unittest.main()
