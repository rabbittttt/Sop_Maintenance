"""Editable summary parents and their member generations share one Excel grid."""
import unittest
from tests import write_rules

import openpyxl

from sop.plan_scope import plan_total
from sop.roundtrip import PlanRoundtrip
from sop.plan_scope import generation_model_groups
from sop.xlsx_export import write_export_workbook
from sop.store import ValidationError
from tests import test_grid_batch as grid
from tests.xlsx_edits import change_rows, edit_cell


class SummaryHierarchyExcelTest(unittest.TestCase):
    setUp = grid.GridBatchTest.setUp

    def products_and_plans(self):
        sales = self.store.read_sales()
        members = sales.get("generation_members", {})
        products = [p for p in sales["products"] if not p.get("read_only")] + members.get("products", [])
        plans = {(r["product_id"], r["month"]): r for r in [*self.store.view_plans(sales), *members.get("plans", [])]}
        return products, plans

    def parent(self):
        return next(p for p in self.store.read_sales()["products"] if "summary_member_product_ids" in p)

    def body(self, months=None):
        months = months or ["2026-09", "2026-10", "2026-12"]
        products, _ = self.products_and_plans()
        rows, ids, scopes = [], [], []
        for (brand, model, parent), members in generation_model_groups(products)[0]:
            rows.append(["车型汇总", brand, model, "", "SOP计划量", *[None for _ in months], ""])
            ids.append(None); scopes.append(parent)
            for product in members:
                rows.append(["版本明细", brand, model, product["version"], "SOP计划量", *[None for _ in months], ""])
                ids.append(product["id"]); scopes.append(parent)
        return {"schema_version": 1, "current_month": "2026-10", "months": months,
                "include_versions": True, "include_locks": False, "scope": "all",
                "headers": ["层级", "品牌", "车型", "版本", "指标", *months, "数据说明"],
                "rows": rows, "row_product_ids": ids, "row_parent_generations": scopes,
                "selected_product_ids": [p["id"] for p in products],
                "annual_plans": [{m[:4]: None for m in months if m.endswith("-12")} for _ in rows]}

    def export(self):
        service = PlanRoundtrip(self.store)
        clean, context = service.prepare(self.body())
        path = self.root / "hierarchy-export.xlsx"
        write_export_workbook({**clean, "roundtrip": context, "output_path": str(path)})
        service.register(path, context)
        return service, path, clean, context

    def input_address(self, path, pid):
        book = openpyxl.load_workbook(path)
        try:
            sheet = book["SOP计划"]
            row = next(r for r in sheet.iter_rows() if any(c.value == pid for c in r))
            return f"E{row[0].row}"  # September, October, December.
        finally:
            book.close()

    def test_old_month_uses_model_and_version_receipts_at_their_own_levels(self):
        from datetime import datetime
        from sop.committee import _model_key
        from sop.receipt_actuals import actuals
        from sop.store import TZ

        self.store.clock = lambda: datetime(2026, 11, 2, tzinfo=TZ)
        products, _ = self.products_and_plans()
        child = next(p for p in products if p["id"] == "a")
        def fields(month, quantity, status="settled"):
            return {"month": month, "quantity": quantity, "status": status, "source": "SP", "batch": "", "revision": 0}
        self.store.save_receipts({"owner": "test", "changes": [
            {"product_id": "a", **fields("2026-10", 4)}, {"product_id": "b", **fields("2026-10", 39, "pending")}]})
        self.store.save_receipts({"scope": "model", "owner": "test", "changes": [
            {"model_key": _model_key(child), **fields("2026-10", 0),
             "revision": actuals(self.store, self.store.read_sales())[_model_key(child), "2026-10"]["revision"]},
            {"model_key": _model_key(child), **fields("2026-12", 99)}]})
        _, path, _, _ = self.export()
        book = openpyxl.load_workbook(path, data_only=True)
        try:
            sheet = book["SOP计划"]
            model_row = next(row for row in sheet if row[1].value == child["model"] + " 合计")
            self.assertEqual((model_row[4].value, model_row[5].value, model_row[6].value), (0, None, 0))
            self.assertEqual(sheet[self.input_address(path, "a")].value, 4)
            self.assertEqual(sheet[self.input_address(path, "b")].value, 20)
            self.assertEqual(next(row for row in sheet if row[1].value == "智界 合计")[4].value, 20)
        finally:
            book.close()

    def test_parent_blank_is_raw_and_noop_roundtrip_does_not_create_override(self):
        parent = self.parent()
        service, path, clean, context = self.export()
        index = context["row_product_ids"].index(parent["id"])
        self.assertIsNone(clean["rows"][index][6])
        book = openpyxl.load_workbook(path, data_only=True)
        try:
            sheet = book["SOP计划"]
            self.assertIsNone(sheet[self.input_address(path, parent["id"])].value)
            self.assertEqual(next(r for r in sheet.iter_rows() if r[1].value == parent["model"] + " 合计")[4].value, 30)
            self.assertEqual(next(r for r in sheet.iter_rows() if r[1].value == "智界 合计")[4].value, 30)
            self.assertEqual(len([m for m in sheet.merged_cells.ranges if str(m).startswith("A5:A")]), 1)
            self.assertTrue(any(sheet.row_dimensions[r[0].row].outlineLevel == 1 and sheet.row_dimensions[r[0].row].hidden
                                for r in sheet.iter_rows() if any(c.value == "a" for c in r)))
        finally:
            book.close()
        self.assertTrue(service.import_content(path.read_bytes())["ok"])
        raw = self.store.db.execute("SELECT sop FROM plans WHERE product_id=?", (parent["id"],)).fetchall()
        self.assertTrue(not raw or all(row["sop"] is None for row in raw))

    def test_omitting_complete_summary_block_only_imports_remaining_model(self):
        parent = self.parent()
        service, path, _, _ = self.export()
        address = self.input_address(path, "c")
        edit_cell(path, address, 67)
        book = openpyxl.load_workbook(path, read_only=True)
        try:
            last = book["SOP计划"].max_row
        finally:
            book.close()
        kept = int(address[1:])
        for row in range(last, 4, -1):
            if row != kept:
                change_rows(path, row, delete=True)
        result = service.import_content(path.read_bytes(), actor="member", can_manage_models=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["imported"], result["deactivated"]), (1, 0))
        amounts = dict(self.store.db.execute("SELECT product_id, sop FROM plans WHERE month='2026-10'"))
        self.assertEqual((amounts["a"], amounts["b"], amounts["c"]), (10, 20, 67))
        self.assertIsNone(amounts.get(parent["id"]))
        self.assertTrue(all(p["active"] for p in self.products_and_plans()[0]))

    def test_export_retired_member_only_when_requested_and_recompute_summary(self):
        service = PlanRoundtrip(self.store)
        body = self.body(['2026-10'])
        parent = self.parent()
        member = next(p for p in self.products_and_plans()[0] if p['id'] == 'b')
        self.store.save_products({'changes': [{'id': 'b', 'revision': member['revision'], 'active': False}]})
        with self.assertRaisesRegex(ValidationError, '已停用车型'):
            service.prepare(body)

        selected_rows = [i for i, row in enumerate(body['rows']) if row[2] != member['model']]
        current = {**body, 'selected_product_ids': [pid for pid in body['selected_product_ids'] if pid != 'b']}
        for field in ('rows', 'annual_plans', 'row_product_ids', 'row_parent_generations'):
            current[field] = [body[field][i] for i in selected_rows]

        for request, expected_total in ((current, 10), ({**body, 'include_inactive': True}, 30)):
            with self.subTest(total=expected_total):
                clean, context = service.prepare(request)
                path = self.root / f'member-{expected_total}.xlsx'
                write_export_workbook({**clean, 'roundtrip': context, 'output_path': str(path)})
                book = openpyxl.load_workbook(path, data_only=True)
                try:
                    sheet = book['SOP计划']
                    totals = {row[1].value: row[3].value for row in sheet.iter_rows()
                              if isinstance(row[1].value, str) and row[1].value.endswith('合计')}
                    self.assertEqual(totals[parent['model'] + ' 合计'], expected_total)
                    self.assertEqual(totals['智界 合计'], expected_total)
                    self.assertEqual(member['model'] + ' 合计' in totals, 'b' in request['selected_product_ids'])
                finally:
                    book.close()

        # Returning an unedited model-only workbook must preserve the roll-up
        # and the retirement status of the member left out of this export.
        index = next(i for i, row in enumerate(body['rows']) if row[:3] == ['车型汇总', parent['brand'], parent['model']])
        row = body['rows'][index]
        model_only = {**body, 'include_versions': False, 'selected_product_ids': [parent['id']],
                      'headers': [name for name in body['headers'] if name != '版本'],
                      'rows': [[*row[:3], *row[4:]]], 'annual_plans': [{}],
                      'row_parent_generations': [None], 'row_product_ids': [None]}
        clean, context = service.prepare(model_only)
        path = self.root / 'active-model-only.xlsx'
        write_export_workbook({**clean, 'roundtrip': context, 'output_path': str(path)})
        service.register(path, context)
        self.assertTrue(service.import_content(path.read_bytes())['ok'])
        amounts = dict(self.store.db.execute("SELECT product_id, sop FROM plans WHERE month='2026-10'"))
        self.assertEqual((amounts['a'], amounts['b']), (10, 20))
        self.assertIsNone(amounts.get(parent['id']))
        self.assertFalse(next(p['active'] for p in self.products_and_plans()[0] if p['id'] == 'b'))

    def test_parent_zero_and_clear_preserve_members_and_totals(self):
        parent = self.parent()
        for value, expected in ((0, 0), (90, 90), (None, 30)):
            service, path, _, _ = self.export()
            edit_cell(path, self.input_address(path, parent["id"]), value)
            self.assertTrue(service.import_content(path.read_bytes())["ok"])
            sales = self.store.read_sales()
            plans = {(r["product_id"], r["month"]): r for r in self.store.view_plans(sales)}
            self.assertEqual(plan_total(sales["products"], "2026-10", plans), expected)
            self.assertEqual(self.store.db.execute("SELECT sop FROM plans WHERE product_id='a' AND month='2026-10'").fetchone()[0], 10)

    def test_identical_parent_and_member_model_names_keep_distinct_inputs(self):
        write_rules(self.config, {'智界 A 2026款汇总': ['智界 A 2026款', '智界 B 2026款']})
        parent = self.parent()
        service, path, _, context = self.export()
        self.assertIn("a", context["selected_product_ids"])
        self.assertIn(parent["id"], context["selected_product_ids"])
        edit_cell(path, self.input_address(path, parent["id"]), 77)
        self.assertTrue(service.import_content(path.read_bytes())["ok"])
        self.assertEqual(self.store.db.execute("SELECT sop FROM plans WHERE product_id='a' AND month='2026-10'").fetchone()[0], 10)
        self.assertEqual(self.store.db.execute("SELECT sop FROM plans WHERE product_id=? AND month='2026-10'", (parent["id"],)).fetchone()[0], 77)


    def test_omitting_parent_keeps_its_override_while_member_plan_is_editable(self):
        parent = self.parent()
        service, path, _, _ = self.export()
        edit_cell(path, self.input_address(path, parent["id"]), 51)
        self.assertTrue(service.import_content(path.read_bytes())["ok"])
        service, path, _, _ = self.export()
        edit_cell(path, self.input_address(path, "a"), 22)
        book = openpyxl.load_workbook(path)
        try:
            sheet = book["SOP计划"]
            row = next(r for r in sheet.iter_rows() if any(c.value == parent["id"] for c in r))
            self.assertTrue(row[1].protection.locked)
            self.assertFalse(row[4].protection.locked)
            sheet.delete_rows(row[0].row)
            book.save(path)
        finally:
            book.close()
        result = service.import_content(path.read_bytes(), actor="member", can_manage_models=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["imported"], result["deactivated"]), (1, 0))
        self.assertEqual(self.parent()["id"], parent["id"])
        amounts = dict(self.store.db.execute("SELECT product_id, sop FROM plans WHERE month='2026-10'"))
        self.assertEqual((amounts[parent["id"]], amounts["a"], amounts["b"]), (51, 22, 20))


if __name__ == "__main__":
    unittest.main()
