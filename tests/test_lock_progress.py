"""Synthetic month-end demand examples and authenticated read-only API."""
from datetime import date, datetime, timedelta
import json
import threading
import unittest
from unittest.mock import patch

from sop.lock_progress import LockProgress, progress_row
from sop.store import TZ
from tests import test_reconcile_http


def series(start, length, quantity):
    return {start + timedelta(days=i): quantity for i in range(length)}


class ProgressTest(unittest.TestCase):
    start = date(2026, 6, 1)

    def test_required_pace_lag_and_open_day(self):
        daily = series(self.start, 20, 90)
        daily.update(series(date(2026, 5, 24), 8, 125))
        daily[date(2026, 6, 21)] = 999
        row = progress_row(daily, self.start, date(2026, 6, 21), 3000)
        self.assertEqual((row["locked"], row["gap"], row["attainment"]), (1800, 1200, .6))
        self.assertEqual((row["remaining_days"], row["required_daily"]), (10, 120))
        self.assertEqual((row["avg7"], row["avg28"], row["projection"]), (90, 100, [2700, 2800]))
        del daily[date(2026, 6, 21)]
        late = progress_row(daily, self.start, date(2026, 6, 25), 3000)
        self.assertEqual((late["cutoff"], late["lag_days"], late["required_daily"]), ("2026-06-20", 4, 120))

    def test_zero_missing_achieved_and_closed(self):
        daily = series(self.start, 30, 100)
        for plan in (0, None):
            row = progress_row(daily, self.start, date(2026, 6, 21), plan)
            self.assertIsNone(row["attainment"])
            self.assertEqual(row["required_daily"], 0 if plan == 0 else None)
        achieved = progress_row(daily, self.start, date(2026, 6, 21), 1800)
        self.assertEqual((achieved["gap"], achieved["required_daily"]), (-200, 0))
        final = progress_row(daily, self.start, date(2026, 7, 1), 3333)
        self.assertEqual((final["gap"], final["remaining_days"], final["required_daily"]), (333, 0, None))
        self.assertEqual(final["projection"], [])

    def test_leap_year_missing_day_and_short_rolling_window(self):
        start = date(2024, 2, 1)
        daily = series(start, 20, 0)
        row = progress_row(daily, start, date(2024, 2, 21), 90)
        self.assertEqual((row["locked"], row["remaining_days"], row["required_daily"], row["avg7"]), (0, 9, 10, 0))
        del daily[date(2024, 2, 15)]
        row = progress_row(daily, start, date(2024, 2, 21), 90)
        self.assertEqual((row["locked"], row["cutoff"], row["remaining_days"]), (0, "2024-02-14", 15))
        self.assertIn("2024-02-15", row["reason"])
        del daily[start]
        row = progress_row(daily, start, date(2024, 2, 21), 90)
        self.assertIsNone(row["locked"])
        self.assertIsNone(row["required_daily"])
        short = progress_row(series(date(2026, 6, 7), 14, 20), self.start, date(2026, 6, 21), 3000)
        self.assertEqual((short["locked"], short["avg7"], short["avg28"], short["projection"]), (None, 20, None, []))
        self.assertEqual(short["remaining_days"], 10)
        first = progress_row({}, date(2027, 1, 1), date(2027, 1, 1), 3100)
        self.assertEqual((first["locked"], first["remaining_days"], first["required_daily"]), (None, 31, 100))


class ProgressHTTPTest(unittest.TestCase):
    def setUp(self):
        fixture = test_reconcile_http.ReconcileHTTPTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fx = fixture
        self.now = datetime(2026, 6, 11, 8, tzinfo=TZ)
        fixture.clock = lambda: self.now
        self.source = json.loads(fixture.source.read_text(encoding="utf-8"))
        self.source["model_sales"] = []
        self.source["sales"] = []
        self.path = "/lock-progress"

    def publish(self, values, fingerprint):
        self.source["meta"] = {"observation_date": self.now.date().isoformat(),
                               "source_files": [{"sha256": fingerprint}]}
        self.source["option_mix_sheets"] = {
            "智界 R7 2027款": {"tables": {"day": {"daily_locks": {d.isoformat(): v for d, v in values.items()}}}}
        }
        self.fx.source.write_text(json.dumps(self.source), encoding="utf-8")

    def test_repeated_tables_preserve_each_cutoff_and_read_later_corrections(self):
        days = series(date(2026, 6, 1), 11, 10)
        self.publish(days, "first")
        with self.fx.running() as (_, store):
            self.now += timedelta(days=1)
            self.publish(days, "second")
            store.record_sales()
            progress = LockProgress(store)
            versions = progress._load_versions(self.now)
            self.assertEqual(len(versions), 2)
            self.assertIs(versions[0][2], versions[1][2])
            target = {"r7": {"source_generations": ["智界 R7 2027款"]}}
            daily, parts, _ = dict(progress._series(versions, target, self.now.date()))["r7"]
            self.assertEqual([sum(part["daily"].values()) for _, part in parts], [100, 110])
            self.assertEqual(sum(daily.values()), 110)

            days[date(2026, 6, 11)] = 0
            self.publish(days, "third")
            store.record_sales()
            self.assertEqual(progress.report()["rows"][0]["locked"], 100)
            self.assertEqual(len(progress.versions), 3)

    def test_foreground_can_finish_while_preload_is_decoding(self):
        from sop.lock_progress import _daily_sheets

        self.publish(series(date(2026, 6, 1), 10, 10), "first")
        with self.fx.running() as (_, store):
            progress = LockProgress(store)
            paused, resume = threading.Event(), threading.Event()

            def decode(payload):
                if threading.current_thread() is worker:
                    paused.set()
                    resume.wait(5)
                return _daily_sheets(payload)

            worker = threading.Thread(target=progress.sync_versions)
            with patch("sop.lock_progress._daily_sheets", side_effect=decode):
                worker.start()
                try:
                    self.assertTrue(paused.wait(2))
                    self.assertTrue(store.lock.acquire(timeout=1))
                    try:
                        self.assertEqual(progress.report()["rows"][0]["locked"], 100)
                    finally:
                        store.lock.release()
                finally:
                    resume.set()
                    worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(progress.versions), 1)

    def test_attainment_uses_latest_formal_plan_and_excludes_receipt_changes(self):
        self.now = datetime(2026, 5, 31, 23, 59, tzinfo=TZ)
        self.publish({}, "initial")
        with self.fx.running() as (http, store):
            def plan(value, revision):
                return {"product_id":"max", "month":"2026-06", "sop":value, "forecast":3200, "revision":revision}

            def model():
                groups = self.fx.api(http, "/workspace")["result"]["groups"]
                return next(g for g in groups if g["period"] == "2026-06" and g["target_id"].startswith("model:"))

            store.save_plans({"owner":"计划员", "changes":[plan(3000, 0)]})
            self.now = datetime(2026, 6, 1, 0, tzinfo=TZ)
            store.save_plans({"owner":"计划员", "changes":[plan(2300, 1)]})
            self.now = datetime(2026, 6, 21, 8, tzinfo=TZ)
            self.publish(series(date(2026, 6, 1), 21, 90), "partial")
            store.record_sales()
            group = model()
            row = group["plan_difficulty"]
            self.assertEqual((row["plan_as_of"], row["plan"], row["locked"], row["required_daily"]),
                             ("2026-06-01", 2300, 1800, 50))
            self.assertEqual((row["gap"], row["attainment"]), (500, 1800/2300))
            self.assertEqual(group["values"]["sop_plan"], 2300)
            self.assertIsNone(group["calculated"]["rep_forecast_bias"])

            self.now = datetime(2026, 9, 2, 8, tzinfo=TZ)
            self.publish(series(date(2026, 6, 21), 10, 90), "settled")
            store.record_sales()
            view = store.state()["generation_view"]
            for revision, amount in [(2, 2500), (3, 2555)]:
                store.save_grid_batch({"owner":"测试", "request_id":f"be449865-7c75-4741-a907-c44a65d967f{revision}",
                                       "generation_mode":view["mode"], "generation_rule_signature":view["rule_signature"],
                                       "historical_receipt_correction":"2026-09", "changes":[
                                           {"product_id":"max", "month":"2026-06", "sop":amount, "revision":revision}]})
            group = model()
            row = group["plan_difficulty"]
            self.assertEqual((row["plan"], row["locked"], row["gap"], row["attainment"]), (2300, 2700, -400, 2700/2300))
            self.assertTrue(row["before_receipt"])
            self.assertEqual(row["plan_as_of"], "2026-06-01")
            alerts = [i for i in self.fx.api(http, "/workspace")["result"]["issues"]
                      if i.get("group_key") == group["key"] and i.get("view") == "difficulty"]
            self.assertEqual([i["type"] for i in alerts], ["locks_over_plan"])
            self.assertIn("2300", alerts[0]["detail"])
            self.assertEqual(group["calculated"]["rep_forecast_bias"], 500)
            self.assertEqual(group["opening"]["values"]["sop_plan"], 3000)
            self.assertEqual(store.db.execute("SELECT actual_receipt FROM plans WHERE month='2026-06'").fetchone()[0], 2555)

    def test_progress_through_authenticated_route_and_earlier_versions(self):
        self.publish(series(date(2026, 6, 1), 11, 90), "first")
        with self.fx.running() as (http, store):
            store.save_plans({"owner": "测试", "changes": [{"product_id":"max", "month":"2026-06",
                              "sop":3000, "forecast":None, "revision":0}]})
            self.now = datetime(2026, 6, 21, 8, tzinfo=TZ)
            update = series(date(2026, 6, 8), 14, 90)
            update[self.now.date()] = 99999
            self.publish(update, "second")
            store.record_sales()
            store.db.execute("PRAGMA query_only=ON")
            row, = self.fx.api(http, self.path)["rows"]
            self.assertEqual((row["plan"], row["locked"], row["gap"], row["remaining_days"], row["required_daily"]),
                             (3000, 1800, 1200, 10, 120))
            self.assertEqual(row["history"]["samples"], 0)
            self.assertIsNone(row["history"]["probability"])
            self.assertTrue(row["history"]["reason"])
            self.fx.api(http, self.path + "?month=2026-07", expected=400)
            store.db.execute("PRAGMA query_only=OFF")
            def difficulty(path):
                groups = self.fx.api(http, path)["result"]["groups"]
                return next(g["plan_difficulty"] for g in groups
                            if g["period"] == "2026-06" and g["target_id"] == row["id"])

            live = difficulty("/workspace")
            self.assertEqual((live["plan"], live["attainment"], live["required_daily"]), (3000, .6, 120))
            self.assertEqual(live["plan_as_of"], "2026-06-11")
            self.assertEqual(live["locked"], row["locked"])
            batch = self.fx.api(http, "/manual", {"name": "日量留档", "request_id": "023a786a-5131-4b98-b1bf-45aed345bbcc"})
            self.now = datetime(2026, 6, 23, 8, tzinfo=TZ)
            self.publish(update, "second")
            store.record_sales()
            row, = self.fx.api(http, self.path)["rows"]
            self.assertEqual((row["locked"], row["lag_days"]), (1800, 2))
            self.assertEqual(difficulty("/workspace")["lag_days"], 2)
            self.assertEqual(difficulty("/manual/" + batch["id"])["lag_days"], 0)
            self.now = datetime(2026, 7, 1, 8, tzinfo=TZ)
            self.publish(series(date(2026, 6, 17), 14, 90), "third")
            store.record_sales()
            final, = self.fx.api(http, self.path + "?month=2026-06")["rows"]
            self.assertEqual((final["plan"], final["locked"], final["gap"], final["remaining_days"]), (3000, 2700, 300, 0))

    def test_zero_and_cleared_plans_do_not_fall_back_to_opening_or_rewrite_archive(self):
        self.now = datetime(2026, 5, 31, 10, tzinfo=TZ)
        self.publish({}, "initial")
        with self.fx.running() as (http, store):
            def save(value, revision):
                store.save_plans({"owner":"测试", "changes":[{"product_id":"max", "month":"2026-06",
                                  "sop":value, "forecast":3100, "revision":revision}]})

            def read(path="/workspace"):
                result = self.fx.api(http, path)["result"]
                self.assertEqual(result["attainment_basis"], "latest_sop")
                group = next(g for g in result["groups"] if g["period"] == "2026-06" and g["target_id"].startswith("model:"))
                return group["plan_difficulty"], [i for i in result["issues"]
                    if i.get("group_key") == group["key"] and i.get("view") == "difficulty"]

            save(3000, 0)
            self.now = datetime(2026, 6, 21, 8, tzinfo=TZ)
            self.publish(series(date(2026, 6, 1), 20, 90), "current")
            store.record_sales()
            save(2400, 1)
            saved = self.fx.api(http, "/manual", {"name":"计划调整", "request_id":"123a786a-5131-4b98-b1bf-45aed345bbcc"})
            save(0, 2)
            zero, issues = read()
            self.assertEqual((zero["plan"], zero["attainment"], zero["required_daily"]), (0, None, 0))
            self.assertEqual([i["type"] for i in issues], ["zero_baseline"])
            save(None, 3)
            absent, issues = read()
            self.assertIsNone(absent["plan"])
            self.assertIsNone(absent["attainment"])
            self.assertIsNone(absent["required_daily"])
            self.assertIn("缺少 SOP 计划量", issues[0]["detail"])
            archived, _ = read("/manual/" + saved["id"])
            self.assertEqual((archived["plan"], archived["attainment"], archived["required_daily"]), (2400, .75, 60))

    def test_skipped_date_counts_zero_for_pace_and_workspace_without_extending_stale_tail(self):
        self.now = datetime(2026, 5, 31, 23, 59, tzinfo=TZ)
        days = series(date(2026, 6, 1), 20, 90)
        del days[date(2026, 6, 15)]
        self.publish({}, "initial")
        with self.fx.running() as (http, store):
            store.save_plans({"owner":"测试", "changes":[{"product_id":"max", "month":"2026-06",
                              "sop":3000, "forecast":None, "revision":0}]})
            self.now = datetime(2026, 6, 23, 8, tzinfo=TZ)
            self.publish(days, "skipped-date")
            store.record_sales()
            store.ensure_daily_snapshots()
            row, = self.fx.api(http, self.path)["rows"]
            self.assertEqual((row["cutoff"], row["locked"], row["avg7"], row["lag_days"]),
                             ("2026-06-20", 1710, 77.14, 2))
            result = self.fx.api(http, "/workspace")["result"]
            group = next(g for g in result["groups"] if g["period"] == "2026-06" and g["target_id"] == row["id"])
            progress = group["plan_difficulty"]
            self.assertEqual((progress["locked"], progress["remaining_days"], progress["required_daily"]), (1710, 10, 129))

    def test_evening_orders_require_a_new_next_day_publication(self):
        self.now = datetime(2026, 6, 20, 18, 5, tzinfo=TZ)
        days = series(date(2026, 6, 1), 19, 10)
        days[date(2026, 6, 20)] = 4

        def publish(fingerprint, modified):
            self.publish(days, fingerprint)
            self.source["meta"]["source_files"][0]["modified_at"] = modified
            self.fx.source.write_text(json.dumps(self.source), encoding="utf-8")

        publish("evening", "2026-06-20T18:00:00+08:00")
        with self.fx.running() as (http, store):
            store.save_plans({"owner":"测试", "changes":[{"product_id":"max", "month":"2026-06",
                              "sop":300, "forecast":270, "revision":0}]})

            def check(day, amount):
                groups = self.fx.api(http, "/workspace")["result"]["groups"]
                group = next(g for g in groups if g["period"] == "2026-06" and g["target_id"].startswith("model:"))
                row = group["plan_difficulty"]
                self.assertEqual((row["cutoff"], row["locked"]), (day, amount))
                for metric in ("official_forecast_bias", "rep_forecast_bias"):
                    self.assertEqual(group["forecast_basis"][metric]["locked_orders"], amount)
                return row

            evening = check("2026-06-19", 190)
            self.assertEqual(evening["lock_file_updated_at"], "2026-06-20T18:00:00+08:00")
            self.now = datetime(2026, 6, 21, 7, tzinfo=TZ)
            self.assertEqual(check("2026-06-19", 190)["lag_days"], 1)
            publish("evening", "2026-06-21T06:59:00+08:00")
            store.record_sales()
            self.assertEqual(check("2026-06-19", 190)["lock_file_updated_at"], evening["lock_file_updated_at"])
            days[date(2026, 6, 20)] = 12
            days[date(2026, 6, 21)] = 99
            publish("morning", "2026-06-20T22:55:00Z")
            store.record_sales()
            morning = check("2026-06-20", 202)
            self.assertEqual(morning["lock_file_updated_at"], "2026-06-21T06:55:00+08:00")

    def test_unknown_month_cutoff_and_revised_day(self):
        with self.fx.running() as (_, store):
            progress = LockProgress(store)
            row, = progress.report()["rows"]
            self.assertIsNone(row["locked"])
            self.assertTrue(row["reason"])
            daily = series(date(2026, 6, 1), 10, 10)
            self.publish(daily, "new")
            store.record_sales()
            row, = progress.report()["rows"]
            self.assertEqual(row["locked"], 100)
            daily[date(2026, 6, 8)] = None
            self.publish(daily, "changed")
            store.record_sales()
            row, = progress.report()["rows"]
            self.assertEqual((row["locked"], row["cutoff"]), (70, "2026-06-07"))

    def test_historical_features_use_only_the_issued_version(self):
        self.now = datetime(2026, 5, 21, 9, tzinfo=TZ)
        self.publish(series(date(2026, 5, 1), 20, 10), "initial")
        with self.fx.running() as (_, store):
            store.save_plans({"owner": "测试", "changes": [{"product_id":"max", "month":"2026-05",
                              "sop":350, "forecast":None, "revision":0}]})
            self.now = datetime(2026, 5, 22, 8, tzinfo=TZ)
            self.publish(series(date(2026, 5, 1), 21, 10), "at-cutoff")
            store.record_sales()
            self.now = datetime(2026, 5, 22, 11, tzinfo=TZ)
            self.publish(series(date(2026, 5, 1), 21, 20), "later-correction")
            store.record_sales()
            self.now = datetime(2026, 6, 21, 9, tzinfo=TZ)
            self.publish(series(date(2026, 5, 22), 30, 20), "final")
            store.record_sales()
            row, = LockProgress(store).report()["rows"]
            past = row["history"]
            self.assertEqual((past["archived_samples"], past["plan_samples"]), (1, 1))
            recent = past["methods"]["recent_7"]
            # At the historical run, 210 + 100 was observable. Later data
            # revised the finished month to 620, but cannot change that forecast.
            self.assertEqual(recent["archived_mae"], 310)
            self.assertEqual(recent["plan_checks"]["archive"], {"samples": 1, "correct": 0})
            self.assertIsNone(past["probability"])
