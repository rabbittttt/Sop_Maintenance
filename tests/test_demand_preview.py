import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from sop import demand
from sop.store import SOPStore, TZ, ValidationError
from tests import write_rules


def workbook(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "要货计划"
    sheet.append(["品牌", "车型", "2026-11", "2026-12"])
    for row in rows:
        sheet.append(row)
    data = io.BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


class DemandPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        rules = root / "rules.sqlite3"
        write_rules(rules, {})
        override = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(rules)})
        override.start()
        self.addCleanup(override.stop)
        self.store = SOPStore(root / "sop.sqlite3", root / "sales.json",
                              lambda: datetime(2026, 11, 17, 12, tzinfo=TZ))
        self.addCleanup(self.store.close)

    def test_read_only_preview_matches_sparse_import_and_detects_stale_confirmation(self):
        initial = demand.import_content(self.store, workbook([["甲", "A 2027款", 8, 2]]),
                                        base_revision=0, owner="甲")
        file = workbook([["甲", "A 2027款", 0, None], ["乙", "B 2027款", 7, None]])
        writes = self.store.db.total_changes
        with patch.object(self.store, "ensure_daily_snapshots", side_effect=AssertionError("预览不得生成快照")):
            review = demand.preview_content(self.store, file)
        self.assertEqual(self.store.db.total_changes, writes)
        self.assertFalse(self.store.db.in_transaction)
        self.assertEqual(review, {
            "ok": True, "imported": 2, "created": 1, "demand_revision": initial["demand_revision"],
            "changes": [
                {"brand": "甲", "model": "A 2027款", "month": "2026-11", "before": 8, "after": 0},
                {"brand": "乙", "model": "B 2027款", "month": "2026-11", "before": None, "after": 7},
            ]
        })
        result = demand.import_content(self.store, file, base_revision=review["demand_revision"], owner="乙")
        self.assertEqual((result["imported"], result["created"]), (2, 1))
        same = demand.preview_content(self.store, file)
        self.assertEqual((same["imported"], same["created"], same["changes"]), (0, 0, []))
        stale = demand.import_content(self.store, file, base_revision=review["demand_revision"], owner="丙")
        self.assertEqual(stale["status"], "conflict")

    def test_preview_caps_details_only_and_rejects_invalid_input(self):
        file = workbook([["甲", f"A{i} 2027款", i, 1] for i in range(61)])
        review = demand.preview_content(self.store, file)
        self.assertEqual((review["imported"], review["created"], len(review["changes"])), (122, 61, 100))
        for rows in ([["甲", "A 2027款", 1, 2], ["甲", "A 2027款", 2, None]],
                     [["甲", "A 2027款", -1, 2]]):
            with self.assertRaises(ValidationError):
                demand.preview_content(self.store, workbook(rows))
        self.assertEqual(demand.state(self.store)["demand_plans"], [])

    def test_conflicting_export_preview_keeps_concurrent_value(self):
        first = demand.import_content(self.store, workbook([["甲", "A 2027款", 8, 2]]),
                                      base_revision=0, owner="甲")
        raw, _ = demand.export_content(self.store, {"months": ["2026-11"]})
        demand.import_content(self.store, workbook([["甲", "A 2027款", 5, None]]),
                              base_revision=first["demand_revision"], owner="乙")
        edited = load_workbook(io.BytesIO(raw))
        edited.active["C3"] = 9
        data = io.BytesIO()
        edited.save(data)
        edited.close()
        writes = self.store.db.total_changes
        result = demand.preview_content(self.store, data.getvalue())
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["conflicts"][0]["database"], 5)
        self.assertEqual(writes, self.store.db.total_changes)
        self.assertFalse(self.store.db.in_transaction)
