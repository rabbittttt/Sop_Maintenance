"""Order analysis parity, SOP primary-only scope and refresh boundaries."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import openpyxl

from sop.data import refresh, VERSION_METRICS
from sop.order_identity import aggregate_members, sheet_generation, subject_id, version_id
from sop.store import SOPStore


class OrderIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "sales.json"

    def publish(self, pairs):
        book = openpyxl.Workbook()
        book.remove(book.active)
        for title, quantity in pairs:
            sheet = book.create_sheet(title)
            sheet.append(["指标", "统计类型", "分类", "26-10"])
            sheet.append(["交车锁单", "数量", "数量", quantity])
            sheet.append(["版本", "数量", "Ultra 版", quantity])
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

    def test_order_legacy_members_and_name_validation(self):
        for key, members in (("享界 X4", ["享界 S9", "享界 S9T"]), ("尚界 SHB", ["尚界 Z7", "尚界 Z7T"]),
                             ("尊界 X6M", ["尊界 V680", "尊界 V800"]), ("问界 F2N", ["问界 M9", "问界 M9 Ultimate"])):
            self.assertEqual(aggregate_members(key + " 2026款汇总"), [m + " 2026款" for m in members])
        self.assertIsNone(sheet_generation("问界交车锁单by月"))
        self.assertIsNone(sheet_generation("鸿蒙智行by月"))
        self.assertEqual(sheet_generation("尊界 V680&V800by周"), ("尊界 V680&V800", "week"))
