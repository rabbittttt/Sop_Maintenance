import unittest
from datetime import date, timedelta

from sop.lock_progress import progress_row
from sop.reconcile_alerts import DEFAULT_ALERT_THRESHOLDS, add_planning_alerts
from sop.reconcile_engine import FORMULAS, METRICS, reconcile
from sop.reconcile_export import _threshold_text
from tests.test_reconcile_engine import record


class PlanningAlertsTest(unittest.TestCase):
    def test_rate_only_and_legacy_summary(self):
        old = {"min_units":100, "min_percent":10, "large_units":500}
        self.assertIn("500 辆", _threshold_text(old))
        self.assertNotIn("500 辆", _threshold_text(DEFAULT_ALERT_THRESHOLDS))
        def types(plan, demand):
            result = self.evaluate([record("s", "sop_plan", plan), record("d", "demand_plan", demand)], rules=old)
            return [issue["type"] for issue in result["issues"]]
        self.assertEqual(types(20, 22), ["demand_plan_deviation"])
        self.assertFalse(types(20000, 21000))

    def test_pace_lag_close_and_zero_do_not_share_an_alert(self):
        start, last = date(2026, 11, 1), date(2026, 11, 20)
        daily = {last - timedelta(days=i): 90 for i in range(28)}
        def alerts(row, now="2026-11", percent=10):
            result = reconcile([record("s", "sop_plan", 2200)])
            result["groups"][0]["plan_difficulty"] = row
            add_planning_alerts(result, {"min_percent": percent}, now)
            self.assertTrue(all(issue["view"] == "difficulty" for issue in result["issues"]))
            return [issue["type"] for issue in result["issues"]]
        row = progress_row(daily, start, date(2026, 11, 23), 3000)
        self.assertEqual((row["required_daily"], row["lag_days"], row["projection"]), (120, 2, [2700]))
        self.assertEqual(alerts(row), ["lock_lag", "attainment_risk"])
        self.assertEqual(alerts(row, percent=11), ["lock_lag"])
        self.assertFalse(alerts({**row, "lag_days":1, "projection":[2700,2800]}))
        self.assertFalse(alerts({**row, "lag_days":0, "avg28":None}))
        self.assertFalse(alerts(progress_row(daily, start, start, 3000)))
        self.assertEqual(alerts({"plan":0, "locked":1}), ["zero_baseline"])
        self.assertFalse(alerts({"plan":0, "locked":0}))
        self.assertEqual(alerts({"plan":80, "locked":88}), ["locks_over_plan"])
        self.assertEqual(alerts({"plan":80, "locked":72, "remaining_days":0}, "2026-12"), ["plan_missed"])
        self.assertFalse(alerts({"plan":80, "locked":None, "remaining_days":0}, "2026-12"))

    def test_data_quality_and_missing_only_for_active_comparable_targets(self):
        result = reconcile([record("s","sop_plan",100,as_of="2026-11-20"),
                            record("d","demand_plan",100,as_of="2026-10-19")])
        g = result["groups"][0]
        g["opening"] = {"values":{}, "reason":"缺少月初快照", "cutoff":"2026-10-31 24:00"}
        target = {"id":g["target_id"], "level":"model", "active_months":["2026-11"]}
        def run():
            add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11", targets=[target], today="2026-11-23")
            return result["issues"]
        checks = run()
        self.assertEqual({i["type"] for i in checks}, {"source_date_gap","missing_data"})
        self.assertEqual(len({i["id"] for i in checks}), len(checks))
        self.assertEqual({i["view"] for i in checks if i["category"] == "missing"}, {"forecast_live","difficulty","forecast","supply"})
        self.assertFalse(any(i["view"] == "change" for i in checks))
        self.assertEqual([i["view"] for i in checks if i["title"] == "缺少月初快照"], ["forecast"])
        missing = {i["view"]: i for i in checks if i["type"] == "missing_data"}
        self.assertEqual(missing["forecast_live"]["title"], "缺少计划代表预测销量")
        self.assertIn("2026-10-31 24:00", missing["forecast"]["detail"])
        self.assertIn("无法核对当时的要货计划、计划代表预测销量", missing["forecast"]["detail"])
        self.assertEqual(missing["forecast"]["missing_metrics"], [])
        self.assertEqual(missing["difficulty"]["title"], "缺少交车锁单量（完整日）")
        self.assertEqual(missing["difficulty"]["missing_metrics"], ["locked_orders"])
        target["active_months"] = []
        self.assertEqual([i["type"] for i in run()], ["source_date_gap"])
        g["alert_inputs"]["demand_plan"]["dates"] = ["2026-10-20"]
        self.assertFalse(run())

    def test_missing_titles_follow_scope_zero_conflicts_and_metric_names(self):
        result = reconcile([record("d", "demand_plan", 100), record("s", "sop_plan", 0)])
        group, = result["groups"]
        group.update(opening={"values":{"demand_plan":0}}, plan_difficulty={"plan":0, "locked":0})
        target = {"id":group["target_id"], "level":"model"}
        def warnings(now="2026-11"):
            add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, now, targets=[target], today=now + "-15",
                                labels={**METRICS, "rep_forecast":"代表预估量"})
            issues = [i for i in result["issues"] if i["type"] == "missing_data"]
            self.assertEqual(len(issues), len({i["view"] for i in issues}))
            return {i["view"]:i for i in issues}
        self.assertNotIn("change", warnings())
        self.assertEqual(warnings()["forecast_live"]["title"], "缺少代表预估量")
        self.assertEqual(warnings()["forecast"]["title"], "月初快照未记录代表预估量")
        self.assertNotIn("difficulty", warnings())
        group["conflicts"].append("rep_forecast")
        group["opening"]["missing"] = {"rep_forecast":"冻结明细不完整"}
        self.assertEqual(set(warnings()), {"supply"})
        target["level"] = "version"
        result = reconcile([record("r", "rep_forecast", 100)])
        group, = result["groups"]
        self.assertNotIn("change", warnings())
        group.update(opening={"reason":"缺少月初快照", "values":{}}, plan_difficulty={"plan":None, "locked":None})
        past = warnings("2026-12")
        self.assertEqual(past["forecast"]["title"], "缺少月初快照")
        self.assertIn("代表预估量", past["forecast"]["detail"])
        self.assertNotIn("要货计划", past["forecast"]["detail"])
        self.assertEqual(past["forecast"]["missing_metrics"], [])
        self.assertEqual(past["difficulty"]["title"], "缺少SOP计划量、月结交车锁单量")
        self.assertEqual(past["difficulty"]["missing_metrics"], ["sop_plan", "locked_orders"])
        self.assertIn("月结锁单未确认", past["difficulty"]["detail"])

    def test_plan_change_only_checks_the_plan_used_for_committee_comparison(self):
        result = reconcile([record("locks", "locked_orders", 50)])
        group, = result["groups"]
        def checks():
            add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11",
                                targets=[{"id":group["target_id"], "level":"model"}])
            return {i["view"]:i for i in result["issues"] if i["type"] == "missing_data"}
        alerts = checks()
        self.assertEqual(alerts["change"]["missing_metrics"], ["sop_plan"])
        self.assertEqual(alerts["change"]["title"], "缺少SOP计划量")
        self.assertNotIn("预测", alerts["change"]["detail"])
        self.assertEqual(alerts["forecast_live"]["missing_metrics"], ["demand_plan", "rep_forecast"])
        group["values"]["sop_plan"] = 400
        group["current_sop_plan"] = None
        self.assertIn("change", checks())
        for plan in (0, 300):
            group["current_sop_plan"] = plan
            self.assertNotIn("change", checks())
        group["current_sop_plan"] = None
        group["conflicts"] = ["sop_plan"]
        self.assertNotIn("change", checks())

    def test_forecast_alert_distinguishes_late_values_from_missing_snapshot_entries(self):
        result = reconcile([record("d", "demand_plan", 100), record("r", "rep_forecast", 80)])
        group, = result["groups"]
        target = {"id":group["target_id"], "level":"model"}
        opening = group["opening"] = {"snapshot_id":7, "cutoff":"2026-10-31 24:00", "values":{},
                                      "missing":{"rep_forecast":"晚于冻结时点"}}
        def alerts():
            add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11", targets=[target])
            return [i for i in result["issues"] if i.get("type") == "missing_data" and i["view"] == "forecast"]

        mixed, = alerts()
        self.assertEqual(mixed["title"], "月初快照未记录要货计划。代表预测晚于冻结日")
        self.assertEqual(mixed["missing_metrics"], ["demand_plan"])
        self.assertEqual(mixed["forecast_notes"]["demand_plan"][0], "月初快照未记录要货计划")
        self.assertEqual(mixed["forecast_notes"]["rep_forecast"][0], "代表预测晚于冻结日")
        opening["values"]["demand_plan"] = 0
        late, = alerts()
        self.assertEqual(late["title"], "代表预测晚于冻结日")
        self.assertIn("计划代表预测销量的资料日期晚于 2026-10-31 24:00", late["detail"])
        self.assertEqual(late["missing_metrics"], [])
        self.assertEqual(late["id"], mixed["id"])
        opening["values"]["rep_forecast"] = 0
        self.assertFalse(alerts())

    def test_supply_missing_by_month_and_scope_without_turning_zero_into_missing(self):
        def missing(*rows, period="2026-11", comparison_only=False):
            result = reconcile([dict(r, period=period) for r in rows], as_of="2026-11-15")
            group, = result["groups"]
            group["comparison_only"] = comparison_only
            target = {"id":group["target_id"], "level":"model"}
            for _ in range(2):
                add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11", targets=[target])
            alerts = [i for i in result["issues"] if i.get("view") == "supply" and i.get("category") == "missing"]
            self.assertLessEqual(len(alerts), 1)
            return alerts[0]["missing_metrics"] if alerts else []

        sop = record("sop", "sop_plan", 80)
        plan = record("plan", "supply_plan", 0)
        actual = record("actual", "supply_actual", 0)
        self.assertEqual(missing(sop), ["supply_plan"])
        self.assertEqual(missing(sop, period="2026-12"), ["supply_plan"])
        self.assertFalse(missing(sop, plan))
        self.assertFalse(missing(sop, {**plan, "quantity":100}, period="2026-12"))
        self.assertEqual(missing(sop, period="2026-10"), ["supply_plan", "supply_actual"])
        self.assertEqual(missing(sop, actual, period="2026-10"), ["supply_plan"])
        self.assertEqual(missing(sop, plan, period="2026-10"), ["supply_actual"])
        self.assertEqual(missing(sop, plan, {**actual, "as_of":"2026-10-20"}, period="2026-10"), ["supply_actual"])
        self.assertFalse(missing(sop, plan, actual, period="2026-10"))
        self.assertFalse(missing(sop, plan, {**actual, "as_of":"2026-11-02"}, period="2026-10"))
        self.assertFalse(missing(sop, period="2026-10", comparison_only=True))
        self.assertFalse(missing({**sop, "quantity":0}))
        self.assertFalse(missing(record("demand", "demand_plan", 120)))
        self.assertFalse(missing(record("lock", "locked_orders", 10)))
        self.assertEqual(missing({**plan, "quantity":100}), ["sop_plan"])
        self.assertFalse(missing(sop, plan, record("other", "supply_plan", 12, source_id="other")))
        self.assertEqual(missing({**plan, "quantity":100, "location":"北库"}, period="2026-10"), ["supply_actual"])

    def test_gap_checks_only_use_configured_inputs(self):
        formulas = {**FORMULAS, "supply_gap":{"label":"供应缺口", "terms":["+sop_plan", "-monthly_stock"]}}
        result = reconcile([record("s","sop_plan",100)], formulas=formulas)
        target = {"id":result["groups"][0]["target_id"], "level":"model"}
        add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11", targets=[target], formulas=formulas)
        missing, = [i for i in result["issues"] if i.get("view") == "supply"]
        self.assertEqual(missing["missing_metrics"], ["monthly_stock"])

    def test_frozen_forecast_warning_only_uses_affected_forecast_and_adopted_locks(self):
        result = reconcile([record("locks", "locked_orders", 100)])
        group, = result["groups"]
        group.update(opening={"values":{"demand_plan":100, "rep_forecast":150}},
                     plan_difficulty={"locked":100,"lock_source":"完整日量汇总"})
        for name, value in (("official_forecast_bias",100),("rep_forecast_bias",150)):
            group["calculated"][name] = value - 100
            group["forecast_basis"][name] = {"forecast":value,"locked_orders":100,"cutoff":"2026-10-31 24:00"}
        add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-12")
        warning, = [i for i in result["issues"] if i["type"] == "forecast_bias_large"]
        self.assertEqual(warning["record_ids"], [])
        self.assertEqual(warning["related_metrics"], ["rep_forecast_bias","rep_forecast","locked_orders"])
        group["plan_difficulty"]["lock_source"] = "月结交车锁单"
        add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-12")
        warning, = [i for i in result["issues"] if i["type"] == "forecast_bias_large"]
        self.assertEqual(warning["record_ids"], ["locks"])

    def test_same_direction_requires_three_consecutive_comparable_months(self):
        months = ["2026-10","2026-11","2026-12"]
        result = reconcile([record(m,"locked_orders",100,period=m) for m in months])
        for group in result["groups"]:
            group.update(opening={"values":{"demand_plan":110, "rep_forecast":90}},
                         plan_difficulty={"locked":100, "remaining_days":0})
            for name, n in (("official_forecast_bias",110),("rep_forecast_bias",90)):
                group["calculated"][name] = n-100
                group["forecast_basis"][name] = {"forecast":n,"locked_orders":100,"cutoff":"冻结日"}
        def runs():
            add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2027-01")
            return [i for i in result["issues"] if i["type"] == "forecast_bias_run"]
        trend, = runs()
        self.assertIn("3 个月偏高",trend["detail"])
        self.assertIn("3 个月偏低",trend["detail"])
        middle = result["groups"][1]
        middle["calculated"]["rep_forecast_bias"] = 10
        middle["calculated"]["official_forecast_bias"] = 9
        self.assertFalse(runs())
        result["groups"].pop(1)
        self.assertFalse(runs())

    def evaluate(self, rows, *, now="2026-11", rules=None, forecasts=None):
        result = reconcile(rows, as_of=now+"-15", frozen_forecasts=forecasts)
        return add_planning_alerts(result, rules or DEFAULT_ALERT_THRESHOLDS, now)

    def test_demand_groups_two_forecasts_and_only_links_adopted_evidence(self):
        result = self.evaluate([record("s", "sop_plan", 1200),
            record("prior", "demand_plan", 1700, as_of="2026-10-10"),
            record("official", "demand_plan", 1320, as_of="2026-11-08"),
            record("rep", "rep_forecast", 1000), record("supply", "supply_plan", 1100)])
        self.assertEqual([i["type"] for i in result["issues"]], ["supply_gap", "demand_plan_deviation", "forecast_disagreement"])
        self.assertEqual([i["view"] for i in result["issues"][1:]], ["forecast_live", "forecast_live"])
        self.assertEqual(result["issues"][-1]["record_ids"], ["official", "rep"])
        alert = result["issues"][1]
        self.assertEqual(alert["record_ids"], ["s","official","rep"])
        self.assertIn("高于 SOP 计划 120 辆（10%）", alert["detail"])
        self.assertIn("低于 SOP 计划 200 辆", alert["detail"])
        self.assertEqual(alert["severity"], "warning")
        self.assertEqual(result["stats"]["issue_count"], 3)
        add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11")
        self.assertEqual(result["issues"][1], alert)
        add_planning_alerts(result, {"min_units":3000, "min_percent":50, "large_units":4000}, "2026-11")
        self.assertEqual([i["type"] for i in result["issues"]], ["supply_gap"])
        self.assertEqual(result["stats"]["issue_count"], 1)

    def test_threshold_edges_partial_conflicts_and_scope(self):
        def warning(plan, demand, **changes):
            result = self.evaluate([record("s","sop_plan",plan),record("d","demand_plan",demand,**changes)])
            return any(i["type"] == "demand_plan_deviation" for i in result["issues"])
        self.assertTrue(warning(1000, 1100))
        self.assertFalse(warning(1001, 1101))
        self.assertFalse(warning(10000, 10500))
        self.assertTrue(warning(80, 72))
        self.assertTrue(warning(80, 0))
        self.assertFalse(warning(10000, 10499))
        self.assertFalse(warning(0, 100))
        for delta in (1, 10000):
            alert, = self.evaluate([record("s","sop_plan",0),record("d","demand_plan",delta)])["issues"]
            self.assertEqual(alert["type"], "zero_baseline")
            self.assertEqual(alert["view"], "forecast_live")
            self.assertNotIn("%", alert["detail"])
        self.assertFalse(self.evaluate([record("s","sop_plan",0),record("d","demand_plan",0)])["issues"])
        gap, = self.evaluate([record("s","sop_plan",10000), record("p","supply_plan",9999)])["issues"]
        self.assertEqual(gap["type"], "supply_gap")
        self.assertFalse(warning(0, 99))
        self.assertFalse(warning(1000, 500, partial=True))
        self.assertFalse(warning(1000, 500, scope="detail", batch="甲"))
        result = self.evaluate([record("s","sop_plan",1000), record("d","demand_plan",1200),
                                record("d2","demand_plan",1400,source_id="不同来源")])
        self.assertEqual([i["type"] for i in result["issues"]], ["source_conflict"])
        dates = [record("s","sop_plan",1000,scope="detail",batch="甲"),
                 record("d","demand_plan",500,scope="detail",batch="乙")]
        self.assertEqual([i["type"] for i in self.evaluate(dates)["issues"]], ["scope_mismatch"])
        dates[1]["batch"]="甲"
        self.assertEqual(self.evaluate(dates)["issues"][0]["type"], "demand_plan_deviation")

    def test_month_end_commitment_and_late_actual_ignore_post_close_revisions(self):
        def source(key, metric, units, day, **extra):
            return record(key, metric, units, period="2026-10", as_of=day, **extra)
        plan = source("plan","supply_plan",2000,"2026-10-31")
        actual = source("actual","supply_actual",1600,"2026-11-04")
        rows = [source("old","supply_plan",1990,"2026-10-08"), plan, source("late","supply_plan",1600,"2026-11-01"),
                source("first-actual","supply_actual",500,"2026-10-25"), actual]
        result = self.evaluate(rows)
        warning, = result["issues"]
        self.assertEqual(warning["type"], "supply_actual_shortfall")
        self.assertEqual(warning["record_ids"], ["plan","actual"])
        self.assertIn("2026-10-31", warning["detail"])
        self.assertIn("少于计划 400 辆（20%）", warning["detail"])
        self.assertFalse(self.evaluate([plan, {**actual, "quantity":2200}])["issues"])
        self.assertFalse(self.evaluate([{**plan,"as_of":""}, actual])["issues"])
        self.assertFalse(self.evaluate([{**plan,"as_of":"2026-11-01"}, actual])["issues"])
        self.assertEqual(self.evaluate([{**plan,"scope":"detail","batch":"甲"}, actual])["issues"][0]["type"], "scope_mismatch")
        self.assertFalse(self.evaluate([{**plan,"partial":True}, actual])["issues"])
        conflict = self.evaluate([*rows, {**plan,"id":"other","quantity":1000,"source_id":"other"}])
        self.assertFalse(any(i["type"]=="supply_actual_shortfall" for i in conflict["issues"]))
        self.assertFalse(self.evaluate([plan, actual], now="2026-10")["issues"])

    def test_settled_forecast_bias_uses_only_pre_month_forecast_and_latest_locks(self):
        period = "2026-10"
        inputs = {("r7-2027","",key):(v,("total",)) for key,v in (("demand_plan",1200),("rep_forecast",850))}
        report = {period:{"week_of":"2026-09-28","created_at":"2026-09-29T09:00:00+08:00","inputs":inputs}}
        rows = [record("old","locked_orders",850,period=period,as_of="2026-10-02"),
                record("locks","locked_orders",1000,period=period,as_of="2026-10-31"),
                record("later","demand_plan",1420,period=period)]
        warning, = self.evaluate(rows, forecasts=report)["issues"]
        self.assertEqual((warning["type"],warning["record_ids"]), ("forecast_bias_large",["locks"]))
        self.assertIn("2026-09-28",warning["detail"])
        self.assertIn("偏高 200 辆（20%）",warning["detail"])
        self.assertIn("偏低 150 辆（15%）",warning["detail"])
        self.assertFalse(self.evaluate(rows)["issues"])
        self.assertFalse(self.evaluate(rows, now=period, forecasts=report)["issues"])
        self.assertFalse(self.evaluate([record("locks","locked_orders",1,scope="detail",batch="乙",period=period)],
                                       forecasts=report)["issues"])
        zero = self.evaluate([record("zero","locked_orders",0,period=period)], forecasts=report)["issues"][0]
        self.assertIn("交车锁单量 0 辆",zero["detail"])
        self.assertNotIn("%",zero["detail"])

    def test_past_month_waits_for_final_total_but_named_batches_can_settle_earlier(self):
        period = "2028-02"
        plan = record("plan", "supply_plan", 1000, as_of="2028-02-18", period=period)
        raw = record("actual", "supply_actual", 550, period=period)
        frozen = {period:{"week_of":"2028-01-24", "created_at":"2028-01-24", "inputs":{
            ("r7-2027","","demand_plan"):(1000,("total",))}}}
        for day, expected in (("2028-02-12",False),("2028-02-28",False),("2028-02-29",True),
                              ("2028-03-03",True),("",True)):
            with self.subTest(day=day):
                actual = {**raw,"as_of":day}
                locks = {**actual,"id":"locks","metric":"locked_orders"}
                result = self.evaluate([plan,actual,locks], now="2028-03", forecasts=frozen)
                self.assertEqual(result["groups"][0]["calculated"]["official_forecast_bias"], 450)
                self.assertEqual([i["type"] for i in result["issues"]],
                                 ["supply_actual_shortfall","forecast_bias_large"] if expected else [])
        batch = {"scope":"detail", "batch":"已交批次", "as_of":"2028-02-15"}
        frozen[period]["inputs"][("r7-2027","","demand_plan")] = (1000, ("detail",frozenset(["已交批次"])))
        result = self.evaluate([{**plan,**batch},{**raw,**batch},{**raw,**batch,"id":"locks","metric":"locked_orders"}],
                               now="2028-03", forecasts=frozen)
        self.assertEqual([i["type"] for i in result["issues"]], ["supply_actual_shortfall","forecast_bias_large"])

    def test_committee_windows_aggregate_and_take_priority_with_month_scope(self):
        rows = [record("formal","sop_plan",2000,baseline=True),record("demand","demand_plan",2400)]
        result = reconcile(rows+[record("other","sop_plan",2000,period="2026-12"),
                                 record("other-demand","demand_plan",2400,period="2026-12")])
        g = result["groups"][0]
        g.update(current_sop_plan=2000, current_sop_record_id="formal", plan_change={
            "two_months_prior_l1":{"meeting_date":"2026-09-08","decision_id":2,"plan":1600,"delta":400},
            "previous_month_l1":{"meeting_date":"2026-10-08","decision_id":4,"plan":2500,"delta":-500},
            "current_month_latest":{"meeting_date":"2026-11-08","decision_id":6,"plan":1999,"delta":1}})
        add_planning_alerts(result, DEFAULT_ALERT_THRESHOLDS, "2026-11", reporting_month="2026-11")
        self.assertEqual([i["type"] for i in result["issues"]], ["plan_change_large","plan_reversal","demand_plan_deviation"])
        alert = result["issues"][0]
        self.assertEqual(alert["record_ids"], ["formal"])
        for term in ("2026-09-08","2026-10-08","1600 辆","2500 辆","上调 400 辆","下调 500 辆"):
            self.assertIn(term, alert["detail"])
        self.assertNotIn("2026-11-08",alert["detail"])
        self.assertEqual(alert["group_key"],g["key"])
