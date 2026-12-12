import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from sop.lock_progress_plans import current_plans, current_scope, historical_plans
from sop.store import SOPStore, TZ
from tests import write_rules


class LockProgressPlansTest(unittest.TestCase):
    def open_store(self, groups=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        rules = root / "rules.sqlite3"
        write_rules(rules, groups or {})
        env = patch.dict("os.environ", {"SOP_VEHICLE_RULES_DB": str(rules)})
        env.start()
        self.addCleanup(env.stop)
        source = root / "sales.json"
        products = [{"id": pid, "brand": "A", "model": model, "version": pid,
                     "generation": f"A {model} 2026款"} for pid, model in (("a", "M"), ("b", "M"), ("c", "N"))]
        source.write_text(json.dumps({"products": products, "sales": []}), encoding="utf-8")
        self.now = datetime(2026, 6, 19, 8, tzinfo=TZ)
        self.store = SOPStore(root / "plans.sqlite3", source, lambda: self.now)
        self.addCleanup(self.store.close)
        self.store.read_sales()

    def save(self, **values):
        changes = []
        for pid, value in values.items():
            row = self.store.db.execute(
                "SELECT revision FROM plans WHERE product_id=? AND month='2026-06'", (pid,)).fetchone()
            changes.append({"product_id": pid, "month": "2026-06", "revision": row[0] if row else 0,
                            "sop": value, "forecast": None})
        self.store.save_plans({"owner": "测试", "changes": changes})

    def targets(self):
        return current_plans(self.store, "2026-06", current_scope(self.store))

    def test_replay_uses_complete_plans_at_the_cutoff_and_never_writes(self):
        self.open_store()
        self.save(a=1000, c=0)
        self.now = datetime(2026, 6, 20, 23, 59, 59, tzinfo=TZ)
        self.save(b=2000)
        self.now = datetime(2026, 6, 21, 0, 0, tzinfo=TZ)
        self.save(b=2200)
        self.store.db.execute("PRAGMA query_only=ON")
        targets = self.targets()
        first, second = sorted(targets.values(), key=lambda item: item["model"])
        self.assertEqual((first["plan"], second["plan"]), (3200, 0))
        days = {date(2026, 6, day) for day in (18, 19, 20, 21)}
        history = historical_plans(self.store, days, targets)
        self.assertEqual(history[first["id"]], {date(2026, 6, 20): 3000, date(2026, 6, 21): 3200})
        self.assertEqual(history[second["id"]], {day: 0 for day in days if day.day >= 19})

    def test_summary_total_overrides_members_including_explicit_zero(self):
        self.open_store({"A MN 2026款汇总": ["A M 2026款", "A N 2026款"]})
        self.save(a=1000, c=500)
        target, = self.targets().values()
        self.assertIsNone(target["plan"])
        self.assertTrue(target["plan_reason"])
        self.assertEqual(target["source_generations"], ["A M 2026款", "A N 2026款"])
        self.save(b=1500)
        self.assertEqual(self.targets()[target["id"]]["plan"], 3000)
        self.now = datetime(2026, 6, 20, 12, tzinfo=TZ)
        self.save(**{target["id"]: 0})
        current = self.targets()
        self.assertEqual(current[target["id"]]["plan"], 0)
        before, after = date(2026, 6, 19), date(2026, 6, 20)
        self.assertEqual(historical_plans(self.store, {before, after}, current)[target["id"]],
                         {before: 3000, after: 0})
        target["source_generations"] = ["A M 2026款"]
        self.assertEqual(historical_plans(self.store, {before, after}, {target["id"]: target})[target["id"]], {})
