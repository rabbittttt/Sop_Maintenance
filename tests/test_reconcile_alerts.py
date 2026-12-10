import unittest

from sop.reconcile_alerts import DEFAULT_ALERT_THRESHOLDS, add_planning_alerts
from sop.reconcile_engine import reconcile
from tests.test_reconcile_engine import record


class PlanningAlertsTest(unittest.TestCase):
    def evaluate(self, rows, *, now="2026-11", rules=None, forecasts=None):
        result = reconcile(rows, as_of=now+"-15", frozen_forecasts=forecasts)
        return add_planning_alerts(result, rules or DEFAULT_ALERT_THRESHOLDS, now)

    def test_demand_groups_two_forecasts_and_only_links_adopted_evidence(self):
        result = self.evaluate([record("s", "sop_plan", 1200),
            record("prior", "demand_plan", 1700, as_of="2026-10-10"),
            record("official", "demand_plan", 1320, as_of="2026-11-08"),
            record("rep", "rep_forecast", 1000), record("supply", "supply_plan", 1100)])
        self.assertEqual([i["type"] for i in result["issues"]], ["supply_gap", "demand_plan_deviation"])
        alert = result["issues"][1]
        self.assertEqual(alert["record_ids"], ["s","official","rep"])
        self.assertIn("高于 SOP 计划 120 辆（10%）", alert["detail"])
        self.assertIn("低于 SOP 计划 200 辆", alert["detail"])
        self.assertEqual(alert["severity"], "warning")
        self.assertEqual(result["stats"]["issue_count"], 2)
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
        self.assertTrue(warning(10000, 10500))
        self.assertFalse(warning(10000, 10499))
        self.assertTrue(warning(0, 100))
        self.assertFalse(warning(0, 99))
        self.assertFalse(warning(1000, 500, partial=True))
        self.assertFalse(warning(1000, 500, scope="detail", batch="甲"))
        result = self.evaluate([record("s","sop_plan",1000), record("d","demand_plan",1200),
                                record("d2","demand_plan",1400,source_id="不同来源")])
        self.assertEqual([i["type"] for i in result["issues"]], ["source_conflict"])
        dates = [record("s","sop_plan",1000,scope="detail",batch="甲"),
                 record("d","demand_plan",500,scope="detail",batch="乙")]
        self.assertFalse(self.evaluate(dates)["issues"])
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
        self.assertFalse(self.evaluate([{**plan,"scope":"detail","batch":"甲"}, actual])["issues"])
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
        self.assertEqual([i["type"] for i in result["issues"]], ["plan_change_large","demand_plan_deviation"])
        alert = result["issues"][0]
        self.assertEqual(alert["record_ids"], ["formal"])
        for term in ("2026-09-08","2026-10-08","1600 辆","2500 辆","上调 400 辆","下调 500 辆"):
            self.assertIn(term, alert["detail"])
        self.assertNotIn("2026-11-08",alert["detail"])
        self.assertEqual(alert["group_key"],g["key"])
