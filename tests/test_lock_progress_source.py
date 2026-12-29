"""Synthetic checks for daily model controls in the normal publication path."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import openpyxl

from sop import data
from sop.lock_progress_source import load_daily_locks, trend_periods
from sop.option_mix import SOURCE_NAME, _period_table


MODEL = "智界 R7 2026款"
TODAY = date(2026, 4, 21)


def target_row(sheets, *generations, level="model", today=TODAY):
    targets = {"id": {"source_generations": list(generations), "level": level}}
    return load_daily_locks(sheets, targets, today)["id"]


def published_days(values):
    return {"tables": {"day": {"daily_locks": values}}}


class LockProgressSourceTest(unittest.TestCase):
    def test_model_trend_isolates_year_and_uses_calendar_buckets(self):
        sheets = {MODEL: published_days({"2026-03-29": 8, "2026-03-30": 4, "2026-04-01": 5,
                                         "2026-04-02": 99}),
                  "智界 R7 2025款": published_days({"2026-03-29": 500})}
        actual = trend_periods(sheets, MODEL, date(2026, 4, 2))
        self.assertEqual(actual["day"]["totals"], [8, 4, 0, 5])
        self.assertEqual(actual["week"]["totals"], [8, 9])
        self.assertEqual(actual["month"]["totals"], [12, 5])
        self.assertEqual(trend_periods(sheets, "智界 R7 2027款", TODAY), {})


    def test_refresh_publishes_model_controls_not_other_measures(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workbook = openpyxl.Workbook()
            monthly = workbook.active
            monthly.title = MODEL + "by月"
            monthly.append(["指标", "统计类型", "分类", "26-04"])
            monthly.append(["交车锁单", "数量", "数量", 1900])
            monthly.append(["版本", "数量", "Max", 400])
            daily = workbook.create_sheet(MODEL + "by天")
            days = [date(2026, 4, day) for day in range(1, 23)]
            daily.append(["指标", "统计类型", "分类", *days, "近28天", "总计"])
            daily.append(["交车锁单", "数量", "数量", *([90] * 20), 100, 100, 9999, 9999])
            daily.append(["已交付", "数量", "数量", *([500] * 22)])
            daily.append(["版本", "数量", "Max", *([250] * 22)])
            daily.append(["版本", "占比", "Max", *([.7] * 22), .5])
            workbook.save(root / SOURCE_NAME)
            workbook.close()
            path = root / "sales.json"
            data.refresh(root, path, as_of=TODAY, version_lock_basis="source_version_quantity")
            source = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(source["model_sales"][0]["value"], 1900)
        sheets = source["option_mix_sheets"]
        self.assertEqual(sheets[MODEL]["tables"]["day"]["rows"][0]["shares"][-1], .5)
        result = target_row(sheets, MODEL)
        self.assertEqual(result["daily"], {d: 90 for d in days[:20]})
        self.assertEqual(sum(result["daily"].values()), 1800)
        self.assertEqual(result["covered_dates"], set(days[:20]))

    def test_zero_blank_conflicts_and_non_integer_values_are_distinct(self):
        workbook = openpyxl.Workbook()
        self.addCleanup(workbook.close)
        sheet = workbook.active
        sheet.append(["指标", "统计类型", "分类", "26-04-01", "26-04-02", "26-04-03",
                      "26-04-03", "26-04-04", "26-04-05", "26-04-06"])
        sheet.append(["交车锁单", "数量", None, 0, None, 3, 3, -1, 1.5, True])
        parsed = _period_table(sheet, "day")
        self.assertIsNone(parsed["latest_date"])  # No change to option coverage.
        result = target_row({MODEL: {"tables": {"day": parsed}}}, MODEL)
        self.assertEqual(result["daily"], {date(2026, 4, 1): 0})
        self.assertEqual(len(result["covered_dates"]), 6)
        sheet.append(["交车锁单", "数量", "数量", 8])
        duplicate = target_row({MODEL: {"tables": {"day": _period_table(sheet, "day")}}}, MODEL)
        self.assertFalse(duplicate["daily"])
        self.assertIn("重复", duplicate["reason"])

    def test_skipped_dates_are_zero_within_each_sheet_but_today_and_late_tail_are_not(self):
        leap_day = date(2024, 2, 29)
        result = target_row({MODEL: published_days({"2024-02-28": 5, "2024-03-01": 6})}, MODEL,
                            today=date(2024, 3, 4))
        self.assertEqual(result["daily"], {date(2024, 2, 28): 5, leap_day: 0, date(2024, 3, 1): 6})
        self.assertIn(leap_day, result["covered_dates"])
        sheets = {MODEL: published_days({"2026-04-18": 5, "2026-04-20": 8, "2026-04-21": 990}),
                  MODEL + " BETA": published_days({"2026-04-18": 2, "2026-04-19": 4, "2026-04-21": 99})}
        self.assertEqual(target_row(sheets, MODEL)["daily"],
                         {date(2026,4,18):7, date(2026,4,19):4, date(2026,4,20):8})
        sheets[MODEL]["tables"]["day"]["daily_locks"]["2026-04-19"] = None
        self.assertNotIn(date(2026,4,19), target_row(sheets, MODEL)["daily"])

    def test_summary_requires_all_distinct_contributors_for_the_same_date(self):
        member = "智界 S7 2026款"
        beta = MODEL + " BETA"
        sheets = {
            MODEL: published_days({"2026-04-01": 30, "2026-04-02": 10}),
            beta: published_days({"2026-04-01": 5, "2026-04-02": 0}),
            member: published_days({"2026-04-01": 15, "2026-04-02": None}),
            "智界 合计汇总": published_days({"2026-04-01": 9999}),
        }
        merged = target_row(sheets, MODEL, member, beta, level="summary")
        self.assertEqual(merged["daily"], {date(2026, 4, 1): 50})
        self.assertEqual(set(merged["sources"]), {MODEL, member, beta})
        self.assertFalse(target_row(sheets, MODEL, member)["daily"])
        self.assertFalse(target_row(sheets, MODEL, "未接入", level="summary")["daily"])
        self.assertEqual(target_row(sheets, MODEL)["daily"][date(2026, 4, 2)], 10)

    def test_order_target_never_adds_beta_from_an_old_vintage(self):
        targets = {"current": {"source_generations": [MODEL], "order_subject": True}}
        sheets = {"智界R7 2026款": published_days({"2026-04-01": 30}),
                  MODEL + " BETA": published_days({"2026-04-01": 5})}
        current = load_daily_locks(sheets, targets, TODAY)["current"]
        self.assertEqual(current["daily"], {date(2026, 4, 1): 30})
        self.assertEqual(current["sources"], ("智界R7 2026款",))

    def test_legacy_cache_and_unfinished_day_are_not_inferred(self):
        for sheet in ({}, {"tables": {"day": {"rows": [{"counts": [87]}]}}},
                      published_days({}), published_days({"2026-04-21": 15})):
            with self.subTest(sheet=sheet):
                result = target_row({MODEL: sheet}, MODEL)
                self.assertFalse(result["daily"])
                self.assertTrue(result["reason"])
