"""Material planning warnings for one reconciliation report and its adopted evidence."""
from calendar import monthrange
from decimal import Decimal
from hashlib import sha256


DEFAULT_ALERT_THRESHOLDS = {"min_units": 100, "min_percent": 10, "large_units": 500}
PLAN_WINDOWS = (("two_months_prior_l1", "两个月前一级计委"), ("previous_month_l1", "上月一级计委"),
                ("current_month_latest", "本月最近一次计委"))
ALERT_TYPES = {"plan_change_large", "demand_plan_deviation", "supply_actual_shortfall", "forecast_bias_large"}


def _material(delta, reference, rules):
    if delta is None or reference is None or delta == 0:
        return False
    units = abs(delta)
    if reference == 0:
        return units >= rules["min_units"]
    return (units >= rules["large_units"] or units >= rules["min_units"]
            and units * 100 >= abs(reference) * rules["min_percent"])


def _magnitude(delta, reference):
    if not reference:
        return f"{abs(delta)} 辆"
    percent = Decimal(abs(delta)) * 100 / abs(reference)
    rate = f"{percent:.1f}".removesuffix(".0") + "%" if percent >= Decimal("0.1") else "不足0.1%"
    return f"{abs(delta)} 辆（{rate}）"


def _issue(group, kind, title, sentences, evidence):
    digest = sha256(group["key"].encode("utf-8")).hexdigest()
    return {"id": f"{kind}-{digest}", "type": kind, "title": title, "severity": "warning",
            "group_key": group["key"], "detail": "。".join(sentences) + "。",
            "record_ids": list(dict.fromkeys(evidence))}


def _settled(actual, period):
    if actual["scope"] != ["total"]:
        return True  # A named detail batch can have a final count before month-end.
    year, month = map(int, period.split("-"))
    last_day = f"{period}-{monthrange(year, month)[1]}"
    # An explicitly dated mid-month cumulative total is still provisional.
    # Legacy confirmed monthly totals have no source cutoff.
    return any(not day or day >= last_day for day in actual["dates"])


def _plan_change(group, rules):
    current = group.get("current_sop_plan")
    evidence = group.get("current_sop_record_id")
    if current is None or not evidence:
        return None
    triggers = []
    for key, name in PLAN_WINDOWS:
        ref = group.get("plan_change", {}).get(key) or {}
        delta, plan = ref.get("delta"), ref.get("plan")
        if ref.get("decision_id") is not None and _material(delta, plan, rules):
            movement = "上调" if delta > 0 else "下调"
            triggers.append(f"{name}（{ref['meeting_date']}，结论 #{ref['decision_id']}）为 {plan} 辆，"
                            f"本次{movement} {_magnitude(delta, plan)}")
    if triggers:
        return _issue(group, "plan_change_large", "计划量改动较大", [f"本次正式 SOP 计划 {current} 辆", *triggers], [evidence])


def _demand_deviation(group, rules):
    inputs = group.get("alert_inputs", {})
    sop = inputs.get("sop_plan")
    if not sop:
        return None
    plan = sop["quantity"]
    details, evidence = [], list(sop["record_ids"])
    for key, label in (("demand_plan", "官方要货计划"), ("rep_forecast", "计划代表预测销量")):
        projected = inputs.get(key)
        if projected and sop["scope"] == projected["scope"]:
            delta = projected["quantity"] - plan
            if _material(delta, plan, rules):
                direction = "高于" if delta > 0 else "低于"
                details.append(f"{label} {projected['quantity']} 辆，{direction} SOP 计划 {_magnitude(delta, plan)}")
                evidence.extend(projected["record_ids"])
    if details:
        return _issue(group, "demand_plan_deviation", "销量预测与 SOP 计划偏离", [f"SOP 计划 {plan} 辆", *details], evidence)


def _supply_shortfall(group, rules):
    inputs = group.get("alert_inputs", {})
    plan, actual = inputs.get("month_end_supply_plan"), inputs.get("supply_actual")
    if not plan or not actual or plan["scope"] != actual["scope"] or not _settled(actual, group["period"]):
        return None
    quantity = plan["quantity"]
    delta = quantity - actual["quantity"]
    if delta > 0 and _material(delta, quantity, rules):
        details = [f"供应计划（月末截止有效）为 {quantity} 辆，计划资料日期为{'、'.join(plan['dates'])}",
                   f"实际供应 {actual['quantity']} 辆，少于计划 {_magnitude(delta, quantity)}"]
        return _issue(group, "supply_actual_shortfall", "供应兑现不足", details,
                      [*plan["record_ids"], *actual["record_ids"]])


def _forecast_bias(group, rules):
    locks = group.get("alert_inputs", {}).get("locked_orders")
    if group.get("opening"):
        actual = group.get("plan_difficulty", {}).get("locked")
        if actual is None:
            return None
    elif locks and _settled(locks, group["period"]):
        actual = locks["quantity"]
    else:
        return None
    details = []
    for key, name in (("official_forecast_bias", "官方预测"), ("rep_forecast_bias", "计划代表预测")):
        ref = group.get("forecast_basis", {}).get(key)
        delta = group.get("calculated", {}).get(key)
        if not ref:
            continue
        basis = ref.get("cutoff") or (ref["week_of"] + " 周报" if ref.get("week_of") else "")
        if (basis and ref.get("forecast") is not None
                and ref.get("locked_orders") == actual and _material(delta, actual, rules)):
            direction = "偏高" if delta > 0 else "偏低"
            details.append(f"{basis} 的{name}为 {ref['forecast']} 辆，{direction} {_magnitude(delta, actual)}")
    if details:
        ids = locks["record_ids"] if locks and locks["quantity"] == actual else []
        return _issue(group, "forecast_bias_large", "销量预测偏差较大", [f"交车锁单量 {actual} 辆", *details], ids)


def add_planning_alerts(result, rules, current_month, reporting_month=None):
    """Refresh the report's business warnings without changing existing quality checks."""
    existing = [issue for issue in result["issues"] if issue["type"] not in ALERT_TYPES]
    changes, deviations = [], []
    for group in result["groups"]:
        period = group["period"]
        if group["granularity"] != "month" or reporting_month and period != reporting_month:
            continue
        change = _plan_change(group, rules)
        if change:
            changes.append(change)
        checks = (_demand_deviation,) if period >= current_month else (_supply_shortfall, _forecast_bias)
        for check in checks:
            warning = check(group, rules)
            if warning:
                deviations.append(warning)
    if changes:
        errors = [i for i in existing if i.get("severity") != "warning"]
        warnings = [i for i in existing if i.get("severity") == "warning"]
        existing = [*errors, *changes, *warnings]
    result["issues"] = [*existing, *deviations]
    result["stats"]["issue_count"] = len(result["issues"])
    return result
