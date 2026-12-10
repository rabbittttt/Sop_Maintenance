import json
import sqlite3
import unittest

from sop.reconcile_engine import reconcile
from sop.reconcile_forecast import frozen_forecasts
from tests.test_reconcile_engine import record


class FrozenForecastTests(unittest.TestCase):
    def test_last_publication_before_month_and_scope(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE reconcile_weekly_results (week_of, created_at, payload)")

        def publish(week, created, rows):
            payload = {"result": reconcile(rows), "records": rows}
            db.execute("INSERT INTO reconcile_weekly_results VALUES (?,?,?)", (week, created, json.dumps(payload)))

        def forecast_inputs():
            return frozen_forecasts(db, {"2026-10", "2026-11", "2026-12"}, "2026-12")

        forecast = record("official", "demand_plan", 0)
        rep = record("rep", "rep_forecast", 125, scope="detail", batch="B", location="南库")
        publish("2026-10-12", "2026-10-14T13:00:00+08:00", [{**forecast, "quantity": 1000}])
        old_rep = {**rep, "id":"older-rep", "as_of":"2026-10-01", "quantity":250}
        publish("2026-10-19", "2026-10-31T15:59:59.999999+00:00", [forecast, old_rep, {**rep, "as_of":"2026-10-10"}])
        # October's late weekly report was actually generated at November 1 midnight.
        publish("2026-10-26", "2026-10-31T16:00:00+00:00", [{**forecast, "quantity": 2000}])
        actual = record("lock", "locked_orders", 90)
        rows = [actual, {**forecast, "quantity": 999}, record("rep", "rep_forecast", 800),
                record("sop", "sop_plan", 700), {**actual, "id": "south", "location": "南库", "scope": "detail", "batch": "B"}]
        frozen = forecast_inputs()
        self.assertEqual(set(frozen), {"2026-11"})
        all_warehouses, south = reconcile(rows, frozen_forecasts=frozen)["groups"]
        self.assertEqual(all_warehouses["calculated"]["official_forecast_bias"], -90)
        self.assertEqual(all_warehouses["calculated"]["rep_sop_gap"], 100)
        self.assertIsNone(all_warehouses["calculated"]["rep_forecast_bias"])
        self.assertEqual(south["calculated"]["rep_forecast_bias"], 35)
        self.assertIsNone(south["calculated"]["official_forecast_bias"])
        self.assertEqual(all_warehouses["forecast_basis"]["official_forecast_bias"], {
            "week_of": "2026-10-19", "created_at": "2026-10-31T15:59:59.999999+00:00", "forecast": 0, "locked_orders": 90})
        for changes in [{"batch":"other"}, {"scope":"total"}, {"target_id":"other"}, {"partial":True}]:
            group, = reconcile([{**rows[-1], **changes}], frozen_forecasts=frozen)["groups"]
            self.assertIsNone(group["calculated"]["rep_forecast_bias"], changes)
        # A report without a complete prediction supersedes all earlier ones.
        db.execute("DELETE FROM reconcile_weekly_results WHERE week_of='2026-10-19'")
        publish("2026-10-19", "2026-10-31T22:00:00+08:00", [{**forecast, "partial": True}])
        group, = reconcile([actual, forecast], frozen_forecasts=forecast_inputs())["groups"]
        self.assertIsNone(group["calculated"]["official_forecast_bias"])
        self.assertIsNone(group["forecast_basis"]["official_forecast_bias"]["forecast"])
