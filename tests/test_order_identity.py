"""Order analysis parity, SOP primary-only scope and refresh boundaries."""
from contextlib import closing
import io
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import openpyxl

from sop.data import refresh, VERSION_METRICS
from sop.order_identity import aggregate_members, sheet_generation, subject_id, version_id
from sop import demand
from sop.plan_scope import MODEL_PLAN_LABEL
from sop.store import SOPStore, TZ, ValidationError


class OrderIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "sales.json"

    def publish(self, pairs, versions=None):
        book = openpyxl.Workbook()
        book.remove(book.active)
        for title, quantity in pairs:
            sheet = book.create_sheet(title)
            sheet.append(["指标", "统计类型", "分类", "26-10"])
            sheet.append(["交车锁单", "数量", "数量", quantity])
            rows = {"Ultra 版": quantity} if versions is None or len(book.worksheets) > 1 else versions
            for label, qty in rows.items():
                sheet.append(["版本", "数量", label, qty])
        book.save(self.root / VERSION_METRICS[0]["source_file"])
        book.close()
        return refresh(self.root, self.path, as_of="2026-12-10", version_lock_basis="source_version_quantity")

    def test_only_primary_and_no_beta_including_when_primary_absent(self):
        (self.root / "小订首销发布.json").write_text(json.dumps({
            "schemaVersion": 1, "revision": 2, "sheets": [{"name": "阶段汇总",
            "rows": [["代际名", "二级代际名"], ["问界 M7 2024款", "问界 M7 2024款 Ultra版"],
                     ["问界 M8 2025款", "问界 M8 2025款 纯电版"]]}]}), encoding="utf-8")
        data = self.publish([("问界 M7 2024款by月", 13), ("问界 M7 2024款 Ultra版by月", 44),
                             ("问界 M8 2025款 纯电版by月", 30), ("问界 M7 BeTa 2024款by月", 70),
                             ("问界 M7 2025款BETAby月", 99), ("问界 M7 2024款-Beta by月", 22),
                             ("问界 M7 2024款_Ultra版by月", 64), ("问界by月", 999)])
        self.assertEqual([p["generation"] for p in data["products"]], ["问界 M7 2024款"])
        self.assertEqual(data["products"][0]["version"], "Ultra 版")
        self.assertEqual([row["value"] for row in data["model_sales"]], [13])
        self.assertEqual([row["value"] for row in data["sales"]], [13])
        self.assertEqual(set(data["option_mix_sheets"]), {"问界 M7 2024款"})

    def test_compact_subject_and_latest_plan(self):
        data = self.publish([("问界 M7 2025款by月", 1), ("问界M72026 款by月第2期", 2),
                             ("问界 M7 预订 2027款by月", 99)])
        product = next(p for p in data["products"] if p["model_year"] == "2026款")
        self.assertEqual(product["brand"], "问界")
        self.assertEqual(product["model"], "M7")
        self.assertEqual(product["subject_id"], subject_id("问界 M7 2026款"))
        self.assertEqual(product["id"], version_id("问界 M7 2026款", "Ultra 版"))
        self.assertNotEqual(product["id"], version_id("问界 M7 2026款", "Max"))
        with patch("sop.store.load_merge_rules", side_effect=AssertionError("unexpected old rules")):
            with closing(SOPStore(self.root / "sop.sqlite3", self.path)) as store:
                state = store.read_sales()
                self.assertEqual([p["model"] for p in state["products"]], ["M7 2026款"])
                self.assertEqual([r["value"] for r in state["model_sales"]], [2])
                self.assertEqual([r["value"] for r in state["sales"]], [2])

    def test_report_summary_uses_own_values_and_exposes_members_once(self):
        self.publish([("问界 F2N 2026款by月", 100), ("问界 M9 2026款by月", 2),
                      ("问界 M9 Ultimate 2026款by月", 4)])
        with closing(SOPStore(self.root / "sop.sqlite3", self.path)) as store:
            store.update_settings({"generation_mode": "summary"})
            state = store.read_sales()
            self.assertEqual([p["id"] for p in state["products"] if p.get("plan_level") == "model"],
                             [subject_id("问界 F2N 2026款")])
            for field in ("sales", "model_sales"):
                self.assertEqual([r["value"] for r in state[field]], [100])
                self.assertEqual(sorted(r["value"] for r in state["generation_members"][field]), [2, 4])

    def test_pre_refresh_catalog_cannot_reintroduce_beta_or_stale_year(self):
        data = self.publish([("问界 M7 2025款by月", 1), ("问界 M7 2026款by月", 2)])
        del data["meta"]["order_subjects"]
        beta = "问界 M7 BETA 2027款"
        data["products"].append({**data["products"][0], "id": "old-beta", "generation": beta})
        data["model_sales"].append({**data["model_sales"][0], "generation": beta, "value": 999})
        data["option_mix_sheets"][beta] = {}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with closing(SOPStore(self.root / "sop.sqlite3", self.path)) as store:
            state = store.read_sales()
            self.assertEqual([p["generation"] for p in state["products"]], ["问界 M7 2026款"])
            self.assertEqual([row["value"] for row in state["model_sales"]], [2])
            self.assertNotIn(beta, store._read_source_sales()["option_mix_sheets"])

    def transition_store(self):
        self.today = datetime(2026, 10, 12, 12, tzinfo=TZ)
        store = SOPStore(self.root / "sop.sqlite3", self.path, lambda: self.today)
        self.addCleanup(store.close)
        return store

    def test_previous_year_returns_with_plan_but_not_locks_alone(self):
        old, new = "智界 R7 2026款", "智界 R7 2027款"
        self.publish([(old + "by月", 311)])
        store = self.transition_store()
        pid = version_id(old, "Ultra 版")
        store.save_plans({"owner": "test", "changes": [
            {"product_id": pid, "month": "2026-11", "sop": 500, "forecast": None, "revision": 0}]})
        self.publish([(old + "by月", 311), (new + "by月", 826)])
        data = store.state()
        self.assertEqual({r["generation"]: r["value"] for r in data["model_sales"]}, {old: 311, new: 826})
        self.assertEqual({r["product_id"]: r["value"] for r in data["sales"]}[pid], 311)
        catalog_revision = store.data_revision()
        self.today = self.today.replace(month=11)
        self.assertEqual(len(store.read_sales()["products"]), 2)
        self.today = self.today.replace(month=12)
        visible = store.read_sales()
        self.assertEqual([p["generation"] for p in visible["products"]], [new])
        self.assertEqual({x["model"] for x in visible["lock_models"]}, {"R7 2026款", "R7 2027款"})
        self.assertEqual(store.data_revision(), catalog_revision)
        self.assertEqual(store.db.execute("SELECT sop FROM plans WHERE product_id=?", (pid,)).fetchone()[0], 500)

    def test_demand_only_old_year_uses_same_source_and_rechecks_without_file_change(self):
        self.publish([("智界 R7 2026款by月", 311), ("智界 R7 2027款by月", 826)])
        store = self.transition_store()
        for qty in (40, 0):
            book = openpyxl.Workbook()
            book.active.title = "要货计划"
            book.active.append(["品牌", "车型", "2026-11"])
            book.active.append(["智界", "R7 2026款", qty])
            stream = io.BytesIO()
            book.save(stream)
            book.close()
            demand.import_content(store, stream.getvalue(), base_revision=demand.revision(store), owner="test")
            state = store.state()
            self.assertEqual(sorted(r["value"] for r in state["model_sales"]), [311, 826] if qty else [826])
            self.assertFalse(state["plans"])

    def test_manual_total_without_version_sheet_gets_model_lock(self):
        self.publish([("智界 R7 2026款by月", 311), ("智界 R7 2027款by月", 826)], versions={})
        store = self.transition_store()
        total = store.save_products({"changes": [{"brand": "智界", "model": "R7 2026款",
                                                  "version": MODEL_PLAN_LABEL}]})["items"][0]
        store.save_plans({"owner": "test", "changes": [
            {"product_id": total["id"], "month": "2026-11", "sop": 500, "forecast": None, "revision": 0}]})
        state = store.state()
        product = next(p for p in state["products"] if p["id"] == total["id"])
        self.assertEqual(product["model_lock_generation"], "智界 R7 2026款")
        self.assertEqual([r["value"] for r in state["model_sales"] if r["generation"] == product["model_lock_generation"]], [311])

    def test_multiple_version_sources_are_atomic_and_aggregate_only_same_year(self):
        old, new = "智界 R7 2026款", "智界 R7 2027款"
        def publish(qty):
            self.publish([(old + "by月", 311), (new + "by月", 826)], versions={"Max": 40, "Pro": qty, "Air": 1})
        publish(12)
        store = self.transition_store()
        target = store.save_products({"changes": [{"brand": "智界", "model": "R7 2026款", "version": "双版本"}]})["items"][0]
        pid = target["id"]
        def bind(*ids):
            return store.save_products({"changes": [{"id": pid, "revision": target["revision"],
                                                     "bind_source_ids": list(ids)}]}, can_manage_models=False)
        a, b, c = [version_id(old, name) for name in ("Max", "Pro", "Air")]
        store.save_plans({"owner": "test", "changes": [
            {"product_id": pid, "month": "2026-10", "sop": 8, "forecast": None, "revision": 0},
            {"product_id": c, "month": "2026-10", "sop": 2, "forecast": None, "revision": 0}]})
        for invalid in ([a, a], [a, c], [a, version_id(new, "Ultra 版")]):
            with self.assertRaises(ValidationError):
                bind(*invalid)
            self.assertEqual(store.source_aliases(), {})
        bind(a, b)
        for expected in (52, 77):
            state = store.state()
            self.assertEqual([r["value"] for r in state["sales"] if r["product_id"] == pid], [expected])
            self.assertEqual([r["value"] for r in state["model_sales"] if r["generation"] == old], [311])
            self.assertEqual([r["sop"] for r in state["plans"] if r["product_id"] == pid], [8])
            self.assertEqual(store.source_aliases(), {a: pid, b: pid})
            bound = next(p for p in state["products"] if p["id"] == pid)
            self.assertEqual(set(bound["source_versions"]), {"Max", "Pro"})
            publish(37)

    def test_order_legacy_members_and_name_validation(self):
        for key, members in (("享界 X4", ["享界 S9", "享界 S9T"]), ("尚界 SHB", ["尚界 Z7", "尚界 Z7T"]),
                             ("尊界 X6M", ["尊界 V680", "尊界 V800"]), ("问界 F2N", ["问界 M9", "问界 M9 Ultimate"])):
            self.assertEqual(aggregate_members(key + " 2026款汇总"), [m + " 2026款" for m in members])
        self.assertIsNone(sheet_generation("问界交车锁单by月"))
        self.assertIsNone(sheet_generation("鸿蒙智行by月"))
        self.assertEqual(sheet_generation("尊界 V680&V800by周"), ("尊界 V680&V800", "week"))

    def test_refresh_scopes_catalog_to_latest_years_and_supports_binding_old_year(self):
        from sop.operations import list_operations

        def publish_multi(r7_2026_versions, include_2027=False):
            book = openpyxl.Workbook()
            book.remove(book.active)
            specs = [
                ("智界 R7 2025款by月", 120, {"增程 Max": 40, "增程 Pro": 50, "增程 Ultra": 30}),
                ("智界 R7 2026款by月", 200, r7_2026_versions),
                ("问界 F2N 2025款by月", 80, {"Max": 80}),
                ("问界 M9 2025款by月", 50, {"Max": 50}),
                ("问界 M9 Ultimate 2025款by月", 30, {"Ultra": 30}),
                ("问界 F2N 2026款by月", 150, {"Max": 150}),
                ("问界 M9 2026款by月", 90, {"Max": 90}),
                ("问界 M9 Ultimate 2026款by月", 60, {"Ultra": 60}),
            ]
            if include_2027:
                specs.append(("智界 R7 2027款by月", 300, {"后驱 Pro": 300}))
            for title, total, versions in specs:
                sheet = book.create_sheet(title)
                sheet.append(["指标", "统计类型", "分类", "26-10"])
                sheet.append(["交车锁单", "数量", "数量", total])
                for label, qty in versions.items():
                    sheet.append(["版本", "数量", label, qty])
            book.save(self.root / VERSION_METRICS[0]["source_file"])
            book.close()
            return refresh(self.root, self.path, as_of="2026-12-10", version_lock_basis="source_version_quantity")

        publish_multi({"后驱 Max": 200})
        store = self.transition_store()
        catalog_ids = {r[0] for r in store.db.execute("SELECT id FROM product_catalog")}
        for old_label in ("增程 Max", "增程 Pro", "增程 Ultra"):
            self.assertNotIn(version_id("智界 R7 2025款", old_label), catalog_ids)
        self.assertNotIn(subject_id("问界 F2N 2025款"), catalog_ids)
        self.assertIn(version_id("智界 R7 2026款", "后驱 Max"), catalog_ids)
        self.assertIn(subject_id("问界 F2N 2026款"), catalog_ids)

        ops = list_operations(store, "catalog")["items"]
        self.assertTrue(ops)
        for item in ops:
            self.assertNotIn("2025款", item["detail"])
            self.assertIn("2026款", item["detail"])

        # Re-running record_sales() must not record any spurious catalog version.
        versions_count = store.db.execute("SELECT count(*) FROM catalog_versions").fetchone()[0]
        store.record_sales()
        self.assertEqual(store.db.execute("SELECT count(*) FROM catalog_versions").fetchone()[0], versions_count)

        # lock_models still exposes outgoing 2025款 for manual selection.
        state = store.state()
        self.assertIn("R7 2025款", {m["model"] for m in state["lock_models"]})

        # Single-step manual create + bind to a 2025款 source version works cleanly.
        old_vid = version_id("智界 R7 2025款", "增程 Max")
        created = store.save_products({"owner": "计划代表", "changes": [
            {"brand": "智界", "model": "R7 2025款", "version": "增程 Max", "bind_source_id": old_vid}
        ]})["items"][0]
        self.assertIn("智界 R7 2025款", created["source_generations"])
        self.assertEqual(store.source_aliases(), {old_vid: created["id"]})
        bound_sales = [r for r in store.state()["sales"] if r["product_id"] == created["id"]]
        self.assertEqual([r["value"] for r in bound_sales], [40])

        # Genuine new version on 2026款 and launch of 2027款 are both synced and logged with model years.
        publish_multi({"后驱 Max": 200, "四驱 Ultra": 50})
        store.record_sales()
        latest_op = list_operations(store, "catalog")["items"][0]
        self.assertEqual(latest_op["detail"], "新增 1 项（智界 R7 2026款 四驱 Ultra）")

        publish_multi({"后驱 Max": 200, "四驱 Ultra": 50}, include_2027=True)
        store.record_sales()
        latest_op = list_operations(store, "catalog")["items"][0]
        self.assertEqual(latest_op["detail"], "新增 1 项（智界 R7 2027款 后驱 Pro）")
