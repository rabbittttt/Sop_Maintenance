"""Model-only exports are editable inputs with safe aggregate fallbacks."""
import json
import os
import tempfile
import unittest
from tests import write_rules
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import openpyxl

from sop.plan_scope import is_model_plan
from sop.roundtrip import PlanRoundtrip
from sop.store import SOPStore, TZ, ValidationError
from sop.plan_scope import generation_model_groups
from sop.xlsx_export import write_export_workbook
from tests.xlsx_edits import change_rows
from tests.xlsx_edits import edit_cell


class ModelExportRoundtripTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sop-model-export-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.rules = self.root / "rules.sqlite3"
        write_rules(self.rules, {'智界 Together 2026款汇总': ['智界 A 2026款', '智界 B 2026款']})
        environment = patch.dict(os.environ, {"SOP_VEHICLE_RULES_DB": str(self.rules)})
        environment.start(); self.addCleanup(environment.stop)
        self.source = self.root / "sales.json"
        self.payload = {"meta": {}, "products": [
            {"id": pid, "brand": brand, "model": model, "generation": f"{brand} {model} 2026款", "version": "Max"}
            for pid, brand, model in [("a", "智界", "A"), ("b", "智界", "B"), ("c", "智界", "C"), ("d", "享界", "S9")]],
            "sales": [], "model_sales": []}
        self.source.write_text(json.dumps(self.payload, ensure_ascii=False), encoding="utf-8")
        self.store = SOPStore(self.root / "test.sqlite3", self.source, lambda: datetime(2026, 10, 29, 12, tzinfo=TZ))
        self.addCleanup(self.store.close)
        for pid, value in [("a", 10), ("b", 20), ("c", 5), ("d", 40)]:
            self.save(pid, value)
        self.service = PlanRoundtrip(self.store)
        self.path = self.root / "model-export.xlsx"

    def save(self, pid, value, month="2026-10", forecast=None):
        row = self.store.db.execute("SELECT * FROM plans WHERE product_id=? AND month=?", (pid, month)).fetchone()
        self.store.save_plans({"owner": "web", "changes": [{"product_id": pid, "month": month, "sop": value,
            "forecast": forecast, "revision": row["revision"] if row else 0}]})

    def value(self, pid, month="2026-10"):
        row = self.store.db.execute("SELECT sop FROM plans WHERE product_id=? AND month=?", (pid, month)).fetchone()
        return row["sop"] if row else None

    def model_id(self, model):
        return next((p["id"] for p in self.store.read_sales(include_excluded=True)["products"]
                     if p["model"] == model and is_model_plan(p)), None)

    def export(self, *, locks=False, months=None, selected=None, legacy=False):
        months = months or ["2026-10", "2026-12"]
        products = self.store.read_sales()["products"]
        if selected is not None:
            products = [p for p in products if p["id"] in selected]
        rows, ids, parents = [], [], []
        for (brand, model, parent), _ in generation_model_groups(products)[0]:
            for metric in (["锁单数", "SOP计划量"] if locks else ["SOP计划量"]):
                rows.append(["车型汇总", brand, model, metric, *([7 if metric == "锁单数" else None] * len(months)), ""])
                ids.append(None); parents.append(parent)
        body = {"schema_version": 1, "current_month": "2026-10", "months": months,
                "include_versions": False, "include_locks": locks, "scope": "test",
                "headers": ["层级", "品牌", "车型", "指标", *months, "数据说明"], "rows": rows,
                "row_product_ids": ids, "row_parent_generations": parents,
                "selected_product_ids": [p["id"] for p in products],
                "annual_plans": [{m[:4]: None for m in months if m.endswith("-12")} for _ in rows]}
        clean, context = self.service.prepare(body)
        payload = {**clean, "roundtrip": context, "output_path": str(self.path)}
        if legacy:
            from sop.xlsx_export import _manifest
            def old_manifest(data, layout):
                result = _manifest(data, layout); result.pop("model_inputs", None)
                return result
            with patch("sop.xlsx_export._manifest", side_effect=old_manifest):
                write_export_workbook(payload)
        else:
            write_export_workbook(payload)
        self.service.register(self.path, context)
        book = openpyxl.load_workbook(self.path)
        try:
            self.manifest = json.loads("".join(row[1].value for row in book["_sop_import"].iter_rows(min_row=6)))
        finally:
            book.close()
        self.original = self.path.read_bytes()

    def address(self, model, month="2026-10"):
        key = next(key for key, item in self.manifest["model_inputs"].items() if item["model"] == model)
        row = next(row["row"] for row in self.manifest["rows"] if row["key"] == key)
        column = next(col["column"] for col in self.manifest["columns"] if col.get("month") == month)
        return f"{openpyxl.utils.get_column_letter(column)}{row}"

    def import_file(self, choice=None):
        result = self.service.import_content(self.path.read_bytes(), choice,
            confirmation_token=getattr(self, 'confirmation_token', None) if choice else None)
        self.confirmation_token = result.get('confirmation_token')
        return result

    def create_model(self, model="C 2026款", value=80):
        view = self.store.generation_view()
        result = self.store.save_grid_batch({"request_id": str(uuid.uuid4()), "owner": "web",
            "generation_mode": view["mode"], "generation_rule_signature": view["rule_signature"],
            "changes": [], "catalog_changes": [], "entries": [{"client_id": "model", "brand": "智界",
                "model": model, "plan_level": "model", "plans": [{"month": "2026-10", "sop": value}]}]})
        return result["entry_ids"]["model"]

    def test_same_workbook_can_omit_a_previously_added_model_and_add_another_year(self):
        self.export(months=["2026-10", "2027-03"])
        book = openpyxl.load_workbook(self.path)
        try:
            row = book["SOP计划"].max_row + 1
        finally:
            book.close()
        for year, quantity in [(2027, 123), (2028, 56)]:
            if year == 2028:
                change_rows(self.path, row, delete=True)
            change_rows(self.path, row, insert={"A": "智界", "B": f"Future {year}款", "D": quantity})
            imported = self.service.import_content(self.path.read_bytes(), actor="member", can_manage_models=False)
            self.assertEqual((imported["created"], imported["imported"]), (1, 1))
        repeated = self.import_file()
        self.assertEqual((repeated["created"], repeated["imported"]), (0, 0))
        active = {p["id"] for p in self.store.list_products()["items"] if p["active"]}
        for year, expected in [(2027, 123), (2028, 56)]:
            pid = self.model_id(f"Future {year}款")
            self.assertIn(pid, active)
            self.assertEqual(self.value(pid, "2027-03"), expected)

    def test_confirmed_model_receipt_displays_in_plan_cell_and_old_copy_cannot_overwrite_it(self):
        from sop.receipt_actuals import actuals

        model_key = "智界|C 2026款"
        month = "2026-10"
        self.store.clock = lambda: datetime(2026, 11, 2, tzinfo=TZ)
        def receipt(value, revision):
            self.store.save_receipts({"scope": "model", "owner": "actuals", "changes": [
                {"model_key": model_key, "month": month, "quantity": value, "status": "settled",
                 "source": "SP", "batch": "", "revision": revision}]})
        receipt(0, 0)
        self.export(selected={"c"})
        addr = self.address("C 2026款")
        book = openpyxl.load_workbook(self.path, data_only=True)
        try:
            self.assertEqual(book["SOP计划"][addr].value, 0)
        finally:
            book.close()
        receipt(12, actuals(self.store, self.store.read_sales())[model_key, month]["revision"])
        self.assertEqual(self.import_file()["imported"], 0)
        self.assertEqual(self.value("c"), 5)
        self.assertIsNone(self.model_id("C 2026款"))
        edit_cell(self.path, addr, 9)
        content = self.path.read_bytes()
        preview = self.service.import_content(content)
        review = self.service.import_content(content, receipt_token=preview["confirmation_token"])
        self.assertEqual(review["status"], "conflict")
        self.assertEqual((review["conflicts"][0]["baseline"], review["conflicts"][0]["database"]), (0, 12))
        imported = self.service.import_content(content, "workbook", confirmation_token=review["confirmation_token"],
                                               receipt_token=preview["confirmation_token"])
        self.assertEqual(imported["imported"], 1)
        self.assertEqual(actuals(self.store, self.store.read_sales())[model_key, month]["quantity"], 9)

    def test_partial_model_scope_only_exports_selected_versions_and_preserves_model_total(self):
        anchor = self.create_model(value=80)
        self.store.save_products({"changes": [{"brand": "智界", "model": "C 2026款", "version": "Extra"}]})
        self.store.clock = lambda: datetime(2026, 11, 2, tzinfo=TZ)
        self.store.save_receipts({"scope": "model", "owner": "test", "changes": [{"model_key": "智界|C 2026款",
            "month": "2026-10", "quantity": 55, "status": "settled", "source": "SP", "revision": 0}]})
        self.store.save_receipts({"owner": "test", "changes": [{"product_id": "c", "month": "2026-10",
            "quantity": 3, "status": "settled", "source": "SP", "revision": 0}]})
        self.export(selected={anchor, "c"})
        book = openpyxl.load_workbook(self.path, data_only=True)
        try:
            self.assertEqual(book["SOP计划"][self.address("C 2026款")].value, 3)
        finally:
            book.close()
        self.assertEqual(self.import_file()["imported"], 0)
        self.assertEqual(self.value(anchor), 80)

    def test_noop_does_not_create_overrides_or_undo_new_web_values_after_refresh(self):
        self.export()
        before = [tuple(row) for row in self.store.db.execute("SELECT * FROM plans ORDER BY product_id,month")]
        self.assertEqual(self.import_file()["imported"], 0)
        self.assertIsNone(self.model_id("C 2026款"))
        self.assertIsNone(self.value(self.model_id("Together 2026款")))
        self.assertEqual([tuple(row) for row in self.store.db.execute("SELECT * FROM plans ORDER BY product_id,month")], before)
        parent = self.model_id("Together 2026款")
        self.save(parent, 90); self.save("c", 8)
        self.store.record_sales()
        self.assertEqual(self.import_file()["imported"], 0)
        self.assertEqual((self.value(parent), self.value("c")), (90, 8))

    def test_previous_export_requires_receipt_confirmation_and_preserves_blank_history(self):
        pid = self.create_model()
        self.export()
        self.store.clock = lambda: datetime(2026, 12, 1, tzinfo=TZ)
        for historical, current, expected in [(81, 20, 81), (None, 21, 81)]:
            with self.subTest(historical=historical):
                edit_cell(self.path, self.address("C 2026款"), historical)
                edit_cell(self.path, self.address("C 2026款", "2026-12"), current)
                content = self.path.read_bytes()
                preview = self.service.import_content(content)
                self.assertEqual(preview['status'], 'confirm_receipts')
                result = self.service.import_content(content, receipt_token=preview['confirmation_token'])
                if result.get('status') == 'conflict':
                    result = self.service.import_content(content, 'workbook', receipt_token=preview['confirmation_token'],
                                                         confirmation_token=result['confirmation_token'])
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.value(pid), expected)
                self.assertEqual(self.value(pid, "2026-12"), current)
                row = self.store.db.execute("SELECT actual_receipt FROM plans WHERE product_id=? AND month='2026-10'", (pid,)).fetchone()
                self.assertEqual(row['actual_receipt'], expected)

    def test_raw_null_parent_can_save_zero_and_same_file_clear_is_never_silently_ignored(self):
        parent = self.model_id("Together 2026款")
        self.export()
        edit_cell(self.path, self.address("Together 2026款"), 0)
        self.assertEqual(self.import_file()["imported"], 1)
        self.assertEqual(self.value(parent), 0)
        edit_cell(self.path, self.address("Together 2026款"), None)
        result = self.import_file()
        self.assertFalse(result["ok"])
        self.assertEqual(result["conflicts"][0]["database"], 0)
        self.assertEqual(self.import_file("workbook")["imported"], 1)
        self.assertIsNone(self.value(parent))
        self.assertEqual((self.value("a"), self.value("b")), (10, 20))
        self.assertEqual(self.import_file()["imported"], 0)

    def test_model_without_anchor_is_created_once_and_same_file_clear_and_zero_work(self):
        self.export()
        edit_cell(self.path, self.address("C 2026款"), 123)
        result = self.import_file()
        self.assertEqual((result["imported"], result["created"]), (1, 1))
        pid = self.model_id("C 2026款")
        self.assertEqual(self.import_file()["created"], 0)
        edit_cell(self.path, self.address("C 2026款"), None)
        self.assertFalse(self.import_file()["ok"])
        self.assertEqual(self.import_file("workbook")["imported"], 1)
        self.assertIsNone(self.value(pid))
        edit_cell(self.path, self.address("C 2026款"), 0)
        self.assertEqual(self.import_file()["imported"], 1)
        self.assertEqual(self.model_id("C 2026款"), pid)
        self.assertEqual((self.value(pid), self.value("c")), (0, 5))
        self.store.record_sales()
        self.assertEqual(self.service.import_content(self.original)["imported"], 0)
        self.assertEqual(self.value(pid), 0)

    def test_web_conflicts_keep_model_forecast_and_unselected_brand(self):
        pid = self.create_model()
        self.save(pid, 80, forecast=77)
        self.export(selected={pid, "c"})
        edit_cell(self.path, self.address("C 2026款"), 100)
        self.save(pid, 90, forecast=88)
        conflict = self.import_file()
        self.assertFalse(conflict["ok"])
        self.assertEqual((conflict["conflicts"][0]["baseline"], conflict["conflicts"][0]["database"]), (80, 90))
        self.assertEqual(self.import_file("db")["imported"], 0)
        self.assertEqual(self.value(pid), 90)
        self.assertFalse(self.import_file()['ok'])
        self.assertEqual(self.import_file("workbook")["imported"], 1)
        self.assertEqual(self.store.db.execute("SELECT forecast FROM plans WHERE product_id=?", (pid,)).fetchone()[0], 88)
        self.assertEqual(self.value("d"), 40)
        self.assertTrue(all(p["active"] for p in self.store.list_products()["items"]))

    def test_concurrent_new_model_override_conflicts_instead_of_creating_duplicate(self):
        self.export(selected={"c"})
        edit_cell(self.path, self.address("C 2026款"), 12)
        pid = self.create_model(value=9)
        result = self.import_file()
        self.assertFalse(result["ok"])
        self.assertEqual(result["conflicts"][0]["database"], 9)
        self.assertEqual(self.import_file("workbook")["created"], 0)
        self.assertEqual((self.model_id("C 2026款"), self.value(pid)), (pid, 12))

    def test_add_future_model_without_version_and_keep_other_model_years(self):
        self.export(months=["2026-10", "2027-03"])
        book = openpyxl.load_workbook(self.path)
        try:
            at = book["SOP计划"].max_row + 1
        finally:
            book.close()
        change_rows(self.path, at, insert={"A": "智界", "B": "Future 2027款", "D": 123})
        result = self.import_file()
        self.assertEqual((result["created"], result["imported"]), (1, 1))
        pid = self.model_id("Future 2027款")
        self.assertEqual(self.value(pid, "2027-03"), 123)
        self.assertEqual(self.import_file()["created"], 0)
        self.assertFalse(next(p for p in self.store.list_products()["items"] if p["id"] == pid)["source_backed"])
        self.assertEqual((self.value("a"), self.value("b"), self.value("c"), self.value("d")), (10, 20, 5, 40))

    def test_copy_model_above_original_as_new_year_without_duplicating_on_reimport(self):
        self.export()
        row = int(self.address("C 2026款")[1:])
        change_rows(self.path, row, copy_from=row)
        with self.assertRaisesRegex(ValidationError, "重复"):
            self.import_file()
        edit_cell(self.path, f"B{row}", "C 2027款 合计")
        edit_cell(self.path, f"C{row}", 14)
        result = self.service.import_content(self.path.read_bytes(), actor="member", can_manage_models=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["created"], result["imported"]), (1, 1))
        new = self.model_id("C 2027款")
        self.assertEqual((self.value(new), self.value("c")), (14, 5))
        self.assertEqual(self.import_file()["created"], 0)
        change_rows(self.path, row + 1, delete=True)
        with self.assertRaisesRegex(ValidationError, "原车型行"):
            self.import_file()

    def test_omitted_model_and_versions_keep_history_and_concurrent_changes(self):
        total = self.create_model()
        self.export(locks=True, selected=[total, "c"])
        change_rows(self.path, int(self.address("C 2026款")[1:]), delete=True)
        self.save("c", 73)
        result = self.service.import_content(self.path.read_bytes(), actor="member", can_manage_models=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["imported"], result["deactivated"]), (0, 0))
        self.assertTrue(all(p["active"] for p in self.store.list_products()["items"]))
        self.assertEqual((self.value(total), self.value("c")), (80, 73))
        self.assertEqual(self.import_file()["deactivated"], 0)

    def test_model_and_its_lock_row_can_both_be_omitted(self):
        self.export(locks=True)
        row = int(self.address("C 2026款")[1:])
        change_rows(self.path, row, delete=True)
        change_rows(self.path, row - 1, delete=True)
        self.assertEqual(self.import_file()["deactivated"], 0)
        self.assertEqual(self.value("c"), 5)

    def test_omit_rule_managed_summary(self):
        self.export()
        change_rows(self.path, int(self.address("Together 2026款")[1:]), delete=True)
        result = self.import_file()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["imported"], result["deactivated"]), (0, 0))
        self.assertTrue(all(p["active"] for p in self.store.list_products()["items"]))

    def test_locked_reference_headers_metadata_names_and_formulas_are_rejected(self):
        for kind in ("lock", "header", "metadata", "name", "formula"):
            with self.subTest(kind=kind):
                self.export(locks=True)
                address = self.address("C 2026款")
                row = int("".join(c for c in address if c.isdigit()))
                if kind == "lock":
                    lock = next(r for r in self.manifest["rows"] if r["kind"] == "model_total" and r["metric"] == "锁单数")
                    edit_cell(self.path, f"C{lock['row']}", 8)
                elif kind == "header": edit_cell(self.path, "C4", "改月份")
                elif kind == "metadata": edit_cell(self.path, "B2", "changed", sheet=2)
                elif kind == "name": edit_cell(self.path, f"B{row}", "改车型 2027款")
                elif kind == "formula": edit_cell(self.path, address, "1+1", formula=True)
                with self.assertRaises(ValidationError): self.import_file()
                self.assertIsNone(self.model_id("C 2026款"))
                self.assertEqual(self.value("c"), 5)

    def test_unopened_month_and_new_model_without_year_are_rejected(self):
        self.export(months=["2026-10", "2028-01"])
        edit_cell(self.path, self.address("C 2026款", "2028-01"), 1)
        with self.assertRaisesRegex(ValidationError, "不可维护"): self.import_file()
        self.export()
        book = openpyxl.load_workbook(self.path)
        try: at = book["SOP计划"].max_row + 1
        finally: book.close()
        change_rows(self.path, at, insert={"A": "智界", "B": "Future", "C": 5})
        with self.assertRaisesRegex(ValidationError, "年款"): self.import_file()

    def test_old_model_only_files_still_request_new_trusted_export(self):
        self.export(legacy=True)
        with self.assertRaisesRegex(ValidationError, "重新导出"): self.import_file()


if __name__ == "__main__":
    unittest.main()
