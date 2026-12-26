"""Single-period shares and quantity-weighted intervals from the lock workbook."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from tests import write_rules
from unittest.mock import patch

import openpyxl

from sop.option_mix import OptionMixError, SOURCE_NAME, read_option_mix


class OptionMixTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.rules = self.root / "rules.sqlite3"
        write_rules(self.rules, {'享界 X4 2026款汇总': ['享界 S9 2026款', '享界 S9T 2026款'], '尊界 X6M 2026款汇总': ['尊界 V680 2026款']})
        rule_patch = patch("sop.source_rules.RULES_DB_PATH", self.rules)
        rule_patch.start()
        self.addCleanup(rule_patch.stop)
        self.path = self.root / SOURCE_NAME

    @staticmethod
    def add_sheet(book, generation, share):
        sheet = book.create_sheet(generation + "by天")
        sheet.append(["指标", "统计类型", "分类", datetime(2026, 8, 17),
                      datetime(2026, 8, 18), "近28天", "总计"])
        sheet.append(["交车锁单", "数量", "数量", 5, 5, 10, 10])
        sheet.append(["动力", "占比", "增程", .2, .3, share, 1 - share])
        sheet.append([None, None, "纯电", .8, .7, 1 - share, share])
        sheet.append([None, "数量", "增程", 2, 2, 2, 2])
        sheet.append([None, None, "纯电", 8, 8, 8, 8])
        sheet.append(["版本", "占比", "Max", 0, 0, 0, 0])
        sheet.append(["地理区域", "占比", "华东", .5, .5, .5, .5])
        sheet.append(["新维度", "占比", "新品", .2, .2, .2, .2])
        for row in (3, 4, 7, 8, 9):
            sheet.cell(row, 6).number_format = "0.00%"

    def save(self, *generations):
        book = openpyxl.Workbook()
        book.remove(book.active)
        for generation in generations:
            self.add_sheet(book, *generation)
        book.save(self.path)

    def test_source_display_value_order_members_and_dimension_types(self):
        self.save(("享界 X4 2026款", .7), ("享界 S9 2026款", .2))
        result = read_option_mix(self.root)
        self.assertEqual(result["status"], "ready")
        self.assertEqual((result["latest_date"], result["covered_days"], result["window_days"]),
                         ("2026-08-18", 2, 28))
        self.assertEqual({row["generation"] for row in result["rows"]},
                         {"享界 X4 2026款", "享界 S9 2026款"})
        row = next(row for row in result["rows"] if row["generation"] == "享界 X4 2026款"
                   and row["dimension"] == "动力" and row["option"] == "增程")
        self.assertEqual(row["source_generation"], "享界 X4 2026款")
        self.assertEqual((row["share"], row["share_display"], row["source_cell"]), (.7, "70.00%", "F3"))
        self.assertNotIn("total_share", row)
        self.assertEqual(result["basis"], "near28")
        self.assertEqual((row["count"], row["sample_count"]), (2, 10))
        self.assertTrue(row["is_vehicle_option"])
        self.assertFalse(next(row for row in result["rows"] if row["dimension"] == "地理区域")["is_vehicle_option"])
        self.assertIsNone(next(row for row in result["rows"] if row["dimension"] == "新维度")["is_vehicle_option"])
        self.assertEqual(result["unclassified_dimensions"], ["新维度"])
        self.assertEqual(next(row for row in result["rows"] if row["dimension"] == "版本")["share"], 0)
        self.assertEqual(result["missing_summaries"], [])
        self.assertEqual(result["merge_groups"], {"享界 X4 2026款": ["享界 S9 2026款", "享界 S9T 2026款"]})

    def test_day_range_uses_only_inclusive_date_columns_and_reports_gaps(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "智界 R7 2026款by天"
        sheet.append(["指标", "统计类型", "分类", "26/4/29", "26/4/30", "26/5/3",
                      "26/5/1", "26/5/4", "近28天", "总计"])
        sheet.append(["动力", "占比", "增程", 1, .9, .1, .5, 1, .8, .7])
        sheet.append(["动力", "数量", "增程", 100, 9, 20, 50, 100, 400, 500])
        sheet.append([None, None, "纯电", 0, 1, 180, 50, 0, 600, 700])
        sheet.append(["内饰", "数量", "黑", 1, 0, 1, None, 1, 1, 1])
        sheet.append([None, None, "白", 1, 1, 1, 1, 1, 1, 1])
        book.save(self.path)
        book.close()

        result = read_option_mix(self.root, basis="day:2026-04-30..2026-05-03")
        self.assertEqual(result["basis_label"], "2026-04-30 至 2026-05-03")
        self.assertEqual((result["covered_days"], result["window_days"]), (3, 4))
        rows = {row["option"]: row for row in result["rows"]}
        self.assertEqual((rows["增程"]["count"], rows["增程"]["sample_count"]), (79, 310))
        self.assertEqual(rows["增程"]["source_cell"], "E3、G3、F3")
        self.assertEqual(rows["增程"]["share_display"], "25.48%")
        self.assertAlmostEqual(rows["纯电"]["share"], 231 / 310)
        for option in ("黑", "白"):
            self.assertIsNone(rows[option]["share"])
            self.assertIn("缺失", rows[option]["source_error"])
        for basis in ("day:2026-05-03..2026-04-30", "day:2026-04-30..2026-05-32"):
            with self.assertRaises(OptionMixError):
                read_option_mix(self.root, basis=basis)

    def test_week_range_counts_across_year_and_missing_week(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "智界 R7 2026款by周"
        sheet.append(["指标", "统计类型", "分类", "26WK51", "27WK01", "26WK52", "总计"])
        sheet.append(["动力", "占比", "增程", 1, .1, .9, .5])
        sheet.append(["动力", "数量", "增程", 100, 10, 9, 119])
        sheet.append([None, None, "纯电", 0, 90, 1, 91])
        book.save(self.path)
        book.close()
        result = read_option_mix(self.root, basis="week:2026-W52..2027-W01")
        row = result["rows"][0]
        self.assertEqual((row["count"], row["sample_count"], row["share_display"]), (19, 110, "17.27%"))
        self.assertEqual((row["covered_weeks"], result["window_weeks"]), (2, 3))
        self.assertEqual(row["source_cell"], "F3、E3")
        with self.assertRaises(OptionMixError):
            read_option_mix(self.root, basis="week:2027-W01..2026-W52")

    def test_month_range_uses_summed_counts_and_requires_complete_dimension(self):
        self.save(("享界 X4 2026款", .7))
        book = openpyxl.load_workbook(self.path)
        sheet = book.create_sheet("享界 X4 2026款by月")
        sheet.append(["指标", "统计类型", "分类", "26-05", "26-06", "26-07"])
        sheet.append(["动力", "占比", "增程", .9, .5, .1])
        sheet.append(["动力", "数量", "增程", 9, 50, 20])
        sheet.append([None, None, "纯电", 1, 50, 180])
        sheet.append(["外观", "数量", "蓝", 0, None, 2])
        sheet.append([None, None, "白", 3, 4, 5])
        sheet.append(["内饰", "数量", "黑", 0, 0, 0])
        book.save(self.path)
        book.close()
        result = read_option_mix(self.root, basis="month:2026-05..2026-07")
        rows = {r["option"]: r for r in result["rows"]}
        self.assertEqual((rows["增程"]["count"], rows["增程"]["sample_count"]), (79, 310))
        self.assertAlmostEqual(rows["增程"]["share"], 79/310)
        self.assertEqual(rows["增程"]["source_cell"], "D3、E3、F3")
        self.assertAlmostEqual(rows["纯电"]["share"], 231/310)
        for option in ("蓝", "白", "黑"):
            self.assertIsNone(rows[option]["share"])
            self.assertTrue(rows[option]["source_error"])
        self.assertNotIn("total", result["basis_choices"])
        with self.assertRaises(OptionMixError):
            read_option_mix(self.root, basis="total")
        book = openpyxl.load_workbook(self.path)
        book["享界 X4 2026款by月"].delete_cols(5)
        book.save(self.path)
        book.close()
        missing = read_option_mix(self.root, basis="month:2026-05..2026-07")
        self.assertFalse(missing["rows"])
        self.assertIn("2026-06", missing["issues"][0]["error"])

    def test_direct_day_week_and_month_columns(self):
        self.save(("智界 R7 2026款", .7))
        book = openpyxl.load_workbook(self.path)
        for grain, period, value in [("周", "26WK33", "58%"), ("月", "26-08", "81%")]:
            sheet = book.create_sheet("智界 R7 2026款by" + grain)
            sheet.append(["指标", "统计类型", "分类", period, "总计"])
            sheet.append(["动力", "占比", "增程", value, .99])
        book.save(self.path)
        book.close()
        for basis, value, cell, grain in [("day:2026-08-17", .2, "D3", "天"),
                                           ("week:2026-W33", .58, "D2", "周"),
                                           ("month:2026-08", .81, "D2", "月")]:
            with self.subTest(basis=basis):
                result = read_option_mix(self.root, basis=basis)
                row = next(r for r in result["rows"] if r["option"] == "增程")
                self.assertEqual((row["share"], row["source_cell"], row["source_sheet"]),
                                 (value, cell, "智界 R7 2026款by" + grain))

    def test_distinct_order_subjects_remain_distinct_in_stale_source(self):
        self.save(("享界 X4 2026款", .7))
        original = read_option_mix(self.root)
        self.save(("享界 X4 2026款", .7), ("享界 X4 2026款汇总", .9))
        updated = read_option_mix(self.root)
        summary = [row for row in updated["rows"] if row["generation"] == "享界 X4 2026款汇总"
                   and row["dimension"] == "动力" and row["option"] == "增程"]
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["share"], .9)
        self.assertEqual(summary[0]["source_generation"], "享界 X4 2026款汇总")
        self.assertNotEqual(original["rows"][0]["share"], summary[0]["share"])
        self.path.write_bytes(b"broken xlsx")
        stale = read_option_mix(self.root)
        self.assertEqual(stale["status"], "stale")
        self.assertIn("暂不可读取", stale["error"])
        self.assertEqual({row["generation"]: row["share"] for row in stale["rows"]
                          if row["dimension"] == "动力" and row["option"] == "增程"},
                         {"享界 X4 2026款": .7, "享界 X4 2026款汇总": .9})

    def test_missing_source_and_independence_from_old_vehicle_rules(self):
        with self.assertRaises(OptionMixError):
            read_option_mix(self.root)
        self.save(("享界 X4 2026款", .7))
        original = read_option_mix(self.root)
        write_rules(self.rules, {'享界 OTHER 2026款汇总': ['享界 S9 2026款']})
        self.assertEqual(read_option_mix(self.root), original)
        self.assertEqual(original["missing_summaries"], [])

    def test_invalid_and_blank_shares_do_not_turn_into_zero(self):
        self.save(("享界 X4 2026款", .7))
        book = openpyxl.load_workbook(self.path)
        book.worksheets[0]["F3"] = 1.2
        book.worksheets[0]["F7"] = None
        book.save(self.path)
        result = read_option_mix(self.root)
        power = next(row for row in result["rows"] if row["dimension"] == "动力" and row["option"] == "增程")
        version = next(row for row in result["rows"] if row["dimension"] == "版本")
        self.assertIsNone(power["share"])
        self.assertIsNone(version["share"])
        self.assertTrue(power["source_error"])
        self.assertTrue(version["source_error"])
        self.assertEqual({issue["source_cell"] for issue in result["issues"]}, {"F3", "F7"})

    def test_intranet_day_headers_and_direct_percentage_column(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "智界 R7 2026款 by天"
        sheet.append(["指标", "统计类型", "分类", "26/1/30", "26/2/25", "26/3/13", "26/5/4",
                      "26/5/11", "26/7/9", "26/10/28", "26/10/30", "近28天", "总计"])
        sheet.append(["交车锁单", "数量", "数量", 1, 1, 1, 1, 1, 1, "1", 1, 8, 8])
        sheet.append(["动力", "占比", "增程", *([None] * 8), "62.50%", .75])
        sheet.append([None, None, "纯电", *([None] * 8), .375, .25])
        sheet["L4"].number_format = "0.0%"
        book.save(self.path)
        book.close()

        result = read_option_mix(self.root)
        self.assertEqual((result["latest_date"], result["covered_days"]), ("2026-10-30", 2))
        self.assertEqual([(row["option"], row["share"], row["share_display"], row["source_cell"])
                          for row in result["rows"]], [("增程", .625, "62.50%", "L3"), ("纯电", .375, "37.5%", "L4")])
        self.assertEqual(result["rows"][0]["source_sheet"], "智界 R7 2026款 by天")
        self.assertEqual(result["rows"][0]["generation"], "智界 R7 2026款")

    def test_quantity_only_sheet_identifies_missing_share_rows(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "智界 R7 2026款by天"
        sheet.append(["指标", "统计类型", "分类", "26/10/30", "近28天", "总计"])
        sheet.append(["交车锁单", "数量", "数量", 1, 8, 8])
        book.save(self.path)
        book.close()

        result = read_option_mix(self.root)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["issues"][0]["source_sheet"], sheet.title)
        self.assertIn("缺少选配项的占比行", result["issues"][0]["error"])


if __name__ == "__main__":
    unittest.main()
