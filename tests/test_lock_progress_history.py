import unittest
from calendar import monthrange
from datetime import date, timedelta

from sop.lock_progress_history import evaluate_history


def daily_counts(first, last, value=10):
    return {first + timedelta(days=i): value for i in range((last - first).days + 1)}


def archives():
    cutoff = date(2024, 4, 20)
    daily = daily_counts(date(2021, 1, 1), cutoff)
    plans, snapshots = {}, {}
    for end in daily:
        if end.day == monthrange(end.year, end.month)[1]:
            origin = end - timedelta(days=10)
            snapshots[origin] = {day: value for day, value in daily.items() if day <= origin}
            plans[origin] = end.day * 10 + (10 if end.month % 2 else -10)
    return daily, cutoff, plans, snapshots


class LockProgressHistoryTests(unittest.TestCase):
    def test_equal_horizon_complete_calendar_months_and_true_zero(self):
        daily = daily_counts(date(2024, 1, 1), date(2024, 4, 30))
        daily.update(daily_counts(date(2024, 2, 1), date(2024, 2, 29), 0))
        del daily[date(2024, 3, 30)]
        result = evaluate_history(daily, date(2024, 4, 20), 350)
        self.assertEqual(result["samples"], 2)
        self.assertEqual(result["remaining_range"], [0, 100])
        self.assertEqual(result["methods"]["month_progress"]["remaining"], 100)
        self.assertEqual(result["methods"]["recent_7"]["mae"], 0)
        self.assertIsNone(result["methods"]["recent_28"]["remaining"])
        self.assertIsNone(result["probability"])
        self.assertIn("不足", result["reason"])
        del daily[date(2024, 2, 29)]
        self.assertEqual(evaluate_history(daily, date(2024, 4, 20), 350)["samples"], 1)

    def test_shorter_month_and_weekday_pattern(self):
        days = daily_counts(date(2024, 2, 1), date(2024, 4, 26))
        for day in days:
            if day.weekday() >= 5:
                days[day] = 0
        result = evaluate_history(days, date(2024, 4, 26), 300)
        self.assertEqual(result["methods"]["weekday"]["remaining"], 20)
        self.assertEqual(result["methods"]["recent_7"]["remaining"], 29)
        # At March 1 there are 30 days left. February is not comparable.
        self.assertEqual(evaluate_history(days, date(2024, 3, 1), 400)["samples"], 0)

    def test_replay_strict_cutoff_no_current_plan_in_features(self):
        cutoff = date(2024, 2, 19)
        daily = daily_counts(date(2024, 1, 1), cutoff)
        daily.update(daily_counts(date(2024, 1, 22), date(2024, 1, 31), 50))
        result = evaluate_history(daily, cutoff, 300)
        self.assertEqual(result["methods"]["recent_7"]["replay_mae"], 400)
        self.assertEqual(result["methods"]["month_progress"]["samples"], 0)
        self.assertEqual(result["methods"]["month_progress"]["remaining"], 500)
        daily.update(daily_counts(date(2024, 2, 20), date(2024, 4, 30), 999))
        self.assertEqual(evaluate_history(daily, cutoff, 300), result)
        self.assertEqual(evaluate_history(daily, cutoff, 999)["methods"], result["methods"])

    def test_vintage_features_and_eventual_labels_are_separate(self):
        cutoff, origin = date(2024, 4, 20), date(2024, 3, 21)
        daily = daily_counts(date(2024, 1, 1), cutoff, 20)
        vintage = daily_counts(date(2024, 3, 1), origin)
        vintage[origin + timedelta(days=1)] = 999
        result = evaluate_history(daily, cutoff, 700, archived_daily={origin: vintage},
                                  archived_plans={origin + timedelta(days=1): 450})
        self.assertEqual(result["basis"], "mixed")
        self.assertEqual(result["plan_samples"], 0)
        recent = result["methods"]["recent_7"]
        self.assertEqual(recent["archived_mae"], 310)
        self.assertEqual(recent["replay_mae"], 0)
        self.assertEqual(result["methods"]["recent_28"]["archived_samples"], 0)
        self.assertEqual(result["methods"]["month_progress"]["archived_samples"], 0)
        scored = evaluate_history(daily, cutoff, 700, archived_daily={origin: vintage},
                                  archived_plans={origin: 450, date(2024, 2, 19): 500})
        checks = scored["methods"]["recent_7"]["plan_checks"]
        self.assertEqual(checks["archive"], {"samples": 1, "correct": 0})
        self.assertEqual(checks["replay"], {"samples": 1, "correct": 1})
        self.assertEqual(scored["methods"]["recent_7"]["mae"], recent["mae"])

    def test_archive_and_plan_gates_and_calibrated_holdout(self):
        daily, cutoff, plans, snapshots = archives()
        replay = evaluate_history(daily, cutoff, 299, archived_plans=plans)
        self.assertIsNone(replay["probability"])
        self.assertIn("留档", replay["reason"])
        unplanned = evaluate_history(daily, cutoff, 299, archived_daily=snapshots)
        self.assertIn("计划版本", unplanned["reason"])
        self.assertIsNone(unplanned["probability"])
        self.assertEqual(unplanned["methods"]["recent_7"]["archived_mae"], 0)
        validated = evaluate_history(daily, cutoff, 299, archived_plans=plans, archived_daily=snapshots)
        self.assertEqual(validated["basis"], "archive")
        self.assertEqual(validated["probability_samples"], 24)
        self.assertGreater(validated["probability"], 0.9)
        self.assertLess(validated["holdout"]["brier"], validated["holdout"]["baseline_brier"])
        self.assertEqual(validated["reason"], "")
        for plan in (None, 0, 50):
            result = evaluate_history(daily, cutoff, plan, archived_plans=plans, archived_daily=snapshots)
            self.assertIsNone(result["probability"])

    def test_uncalibrated_predictions_are_suppressed_despite_good_brier(self):
        daily, cutoff, plans, snapshots = archives()
        for month in (1, 3, 5):
            daily[date(2023, month, 31)] += 20
        result = evaluate_history(daily, cutoff, 299, archived_plans=plans, archived_daily=snapshots)
        self.assertIsNone(result["probability"])
        self.assertIn("校准", result["reason"])
        self.assertLess(result["holdout"]["brier"], result["holdout"]["baseline_brier"])
