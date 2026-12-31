"""Material planning warnings for one reconciliation report and its adopted evidence."""
from calendar import monthrange
from datetime import date
from decimal import Decimal
from hashlib import sha256

from .reconcile_engine import FORMULAS, METRICS
from .store import month_add

DEFAULT_ALERT_THRESHOLDS = {"min_percent": 10}
PLAN_WINDOWS = (("two_months_prior_l1", "两个月前一级计委"), ("previous_month_l1", "上月一级计委"),
                ("current_month_latest", "本月最近一次计委"))
FORECASTS = (("official_forecast_bias", "demand_plan", "官方预测"),
             ("rep_forecast_bias", "rep_forecast", "代表预测"))


def _material(delta, reference, rules):
    return delta is not None and reference not in (None, 0) and abs(delta) * 100 >= abs(reference) * rules["min_percent"]


def _magnitude(delta, reference):
    if not reference:
        return f"{abs(delta)} 辆"
    percent = Decimal(abs(delta)) * 100 / abs(reference)
    rate = f"{percent:.1f}".removesuffix(".0") + "%" if percent >= Decimal("0.1") else "不足0.1%"
    return f"{abs(delta)} 辆（{rate}）"


def _issue(group, kind, title, sentences, evidence=(), *, view="change", category="risk", related=()):
    digest = sha256(group["key"].encode("utf-8")).hexdigest()
    return {"id": f"{kind}-{view}-{digest}", "type": kind, "title": title, "severity": "warning",
            "view": view, "category": category,
            **({"related_metrics": list(dict.fromkeys(related))} if related else {}),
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
        label = ("计委决策 SOP 计划量" if group.get("restored_plan_source") == "committee"
                 else "冻结 SOP 计划量" if group.get("restored_plan") else "取数时 SOP 计划量")
        return _issue(group, "plan_change_large", "计划量改动较大", [f"{label} {current} 辆", *triggers], [evidence])


def _reversal(group, rules):
    items = [group.get("plan_change", {}).get(key) or {} for key, _ in PLAN_WINDOWS]
    if any(item.get("decision_id") is None or item.get("plan") is None for item in items):
        return
    first, second, last = (item["plan"] for item in items)
    if ((second - first) * (last - second) < 0 and _material(second - first, first, rules)
            and _material(last - second, second, rules)):
        return _issue(group, "plan_reversal", "计委计划反向调整",
                      [" → ".join(f"{r['meeting_date']} {r['plan']} 辆" for r in items),
                       f"前次调整 {_magnitude(second - first, first)}，后次调整 {_magnitude(last - second, second)}"])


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
        return _issue(group, "demand_plan_deviation", "销量预测与 SOP 计划偏离",
                      [f"对账时 SOP 计划 {plan} 辆", *details], evidence, view="forecast_live")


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
                      [*plan["record_ids"], *actual["record_ids"]], view="supply")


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
    details, related = [], []
    for key, metric, name in FORECASTS:
        ref = group.get("forecast_basis", {}).get(key)
        delta = group.get("calculated", {}).get(key)
        if not ref:
            continue
        basis = ref.get("cutoff") or (ref["week_of"] + " 周报" if ref.get("week_of") else "")
        if (basis and ref.get("forecast") is not None
                and ref.get("locked_orders") == actual and _material(delta, actual, rules)):
            direction = "偏高" if delta > 0 else "偏低"
            related.extend((key, metric))
            details.append(f"{basis} 的{name}为 {ref['forecast']} 辆，{direction} {_magnitude(delta, actual)}")
    if details:
        monthly = not group.get("opening") or group.get("plan_difficulty", {}).get("lock_source") == "月结交车锁单"
        ids = locks["record_ids"] if monthly and locks and locks["quantity"] == actual else []
        return _issue(group, "forecast_bias_large", "销量预测偏差较大", [f"交车锁单量 {actual} 辆", *details], ids,
                      view="forecast", related=[*related, "locked_orders"])


def _progress(group, rules, current):
    row = group.get("plan_difficulty") or {}
    plan, locked = row.get("plan"), row.get("locked")
    if current and (row.get("lag_days") or 0) >= 2 and (row.get("cutoff") or row.get("latest")):
        end = row.get("cutoff") or row.get("latest")
        yield _issue(group, "lock_lag", "锁单更新滞后",
                     [f"锁单数据截至 {end}，较昨日滞后 {row['lag_days']} 天"], view="difficulty", category="missing")
    if not plan or locked is None:
        return
    label = ("计委决策 SOP 计划" if row.get("plan_source") == "committee"
             else "入库修正前的最后一版 SOP 计划" if row.get("before_receipt") else "取数时最新 SOP 计划")
    detail = [f"{label} {plan} 辆，{row.get('cutoff') or group['period']} 交车锁单 {locked} 辆"]
    if locked > plan and _material(locked - plan, plan, rules):
        yield _issue(group, "locks_over_plan", "锁单超计划较多",
                     [*detail, "超出 " + _magnitude(locked - plan, plan)], view="difficulty")
    elif not current and locked < plan and row.get("remaining_days") == 0 and _material(plan - locked, plan, rules):
        yield _issue(group, "plan_missed", "月末计划未达成",
                     [*detail, "少于计划 " + _magnitude(plan - locked, plan)], view="difficulty")
    elif (current and row.get("remaining_days") and row.get("projection") and
          row.get("avg7") is not None and row.get("avg28") is not None):
        upper = max(row["projection"])
        if locked < plan and upper < plan and _material(plan - upper, plan, rules):
            yield _issue(group, "attainment_risk", "本月计划达成风险",
                         [*detail, f"近 7 天和 28 天日均外推的月底上限为 {upper} 辆，"
                          f"仍差 {_magnitude(plan - upper, plan)}，剩余日均需 {row['required_daily']:g} 辆"], view="difficulty")


def _forecast_pair(group, past):
    if past:
        values = group.get("opening", {}).get("values", {})
        return values.get("demand_plan"), values.get("rep_forecast"), []
    inputs = group.get("alert_inputs", {})
    official, rep = inputs.get("demand_plan"), inputs.get("rep_forecast")
    if official and rep and official["scope"] == rep["scope"]:
        return official["quantity"], rep["quantity"], official["record_ids"] + rep["record_ids"]
    return None, None, []


def _disagreement(group, rules, past):
    official, rep, ids = _forecast_pair(group, past)
    if official is not None and rep is not None and _material(rep - official, official, rules):
        when = "上月末冻结" if past else "对账时"
        return _issue(group, "forecast_disagreement", "官方与代表预测分歧较大",
                      [f"{when}官方预测 {official} 辆，代表预测 {rep} 辆",
                       "相对官方预测相差 " + _magnitude(rep - official, official)], ids,
                      view="forecast" if past else "forecast_live")


def _bias_run(group, rules, lookup):
    """Require three adjacent calendar months with settled, comparable frozen estimates."""
    periods = [month_add(group["period"], i) for i in (-2, -1, 0)]
    series = [lookup.get((group["target_id"], group["location"], period)) for period in periods]
    if not all(series):
        return
    details, related = [], []
    for key, metric, label in FORECASTS:
        direction, amounts = None, []
        for item in series:
            ref = item.get("forecast_basis", {}).get(key) or {}
            delta = item.get("calculated", {}).get(key)
            actual = item.get("plan_difficulty", {}).get("locked")
            if (not ref.get("cutoff") or ref.get("locked_orders") != actual or not _material(delta, actual, rules)
                    or ref.get("forecast") != item.get("opening", {}).get("values", {}).get(metric)):
                break
            trend = "偏高" if delta > 0 else "偏低"
            if direction and direction != trend:
                break
            direction = trend
            amounts.append(f"{item['period']} {_magnitude(delta, actual)}")
        else:
            related.extend((key, metric))
            details.append(f"{label}相对月结锁单连续 3 个月{direction}，" + "、".join(amounts))
    if details:
        return _issue(group, "forecast_bias_run", "预测连续 3 个月同向偏差", details, view="forecast",
                      related=[*related, "locked_orders"])


def _zero_references(group, past):
    notes = {}
    related = {}

    def note(view, message, *metrics):
        notes.setdefault(view, []).append(message)
        related.setdefault(view, []).extend(metrics)

    current = group.get("current_sop_plan")
    for key, name in PLAN_WINDOWS:
        ref = group.get("plan_change", {}).get(key) or {}
        if current and ref.get("decision_id") is not None and ref.get("plan") == 0:
            note("change", f"{name}结论为 0，SOP 计划 {current} 辆")
    inputs = group.get("alert_inputs", {})
    sop = inputs.get("sop_plan")
    if not past and sop and sop["quantity"] == 0:
        for _, metric, label in FORECASTS:
            other = inputs.get(metric)
            if other and other["scope"] == sop["scope"] and other["quantity"]:
                note("forecast_live", f"SOP 计划为 0，{label} {other['quantity']} 辆")
    official, rep, _ = _forecast_pair(group, past)
    if official == 0 and rep:
        note("forecast" if past else "forecast_live", f"官方预测为 0，代表预测 {rep} 辆", "demand_plan", "rep_forecast")
    row = group.get("plan_difficulty") or {}
    if row.get("plan") == 0 and row.get("locked"):
        note("difficulty", f"SOP 计划为 0，累计交车锁单 {row['locked']} 辆")
    if past:
        for key, metric, label in FORECASTS:
            ref = group.get("forecast_basis", {}).get(key) or {}
            if ref.get("locked_orders") == 0 and group.get("calculated", {}).get(key):
                if group.get("opening") or (inputs.get("locked_orders") and _settled(inputs["locked_orders"], group["period"])):
                    note("forecast", f"交车锁单量 0 辆，{label} {ref['forecast']} 辆", key, metric, "locked_orders")
    for view, details in notes.items():
        yield _issue(group, "zero_baseline", "零基准有差异", [*details, "不计算偏差率"], view=view, category="quality",
                     related=related[view])


def _quality(group, past, gap_keys):
    """Only compare scopes and source dates for quantities actually used together."""
    inputs = group.get("alert_inputs", {})
    pairs = []
    if "sop_plan" in gap_keys and "supply_plan" in gap_keys:
        pairs.append(("sop_plan", "supply_plan", "SOP 计划与供应计划", "supply"))
    if past:
        pairs.append(("month_end_supply_plan", "supply_actual", "月末供应计划与实际供应", "supply"))
    else:
        pairs += [("sop_plan", "demand_plan", "SOP 计划与官方预测", "forecast_live"),
                  ("sop_plan", "rep_forecast", "SOP 计划与代表预测", "forecast_live"),
                  ("demand_plan", "rep_forecast", "官方与代表预测", "forecast_live")]
    mismatches, dates, affected = {}, {}, {}
    for first, second, name, view in pairs:
        left, right = inputs.get(first), inputs.get(second)
        if not left or not right:
            values = group.get("values", {})
            if values.get(first) is not None and values.get(second) is not None:
                mismatches.setdefault(view, []).append(name + "覆盖不完整")
                affected.setdefault(view, []).extend((first, second))
            continue
        if left["scope"] != right["scope"]:
            mismatches.setdefault(view, []).append(name + "统计范围不一致")
            affected.setdefault(view, []).extend((first, second))
        elif not past and left["dates"] and right["dates"] and all(left["dates"] + right["dates"]):
            a, b = max(left["dates"]), max(right["dates"])
            if abs((date.fromisoformat(a) - date.fromisoformat(b)).days) > 31:
                dates.setdefault(view, []).append(f"{name}的取数日期分别为 {a}、{b}")
    opening = group.get("opening", {})
    if opening.get("reason") == "冻结量未分库区" and any(group.get("values", {}).get(key) is not None
                                              for key in ("locked_orders", "demand_plan", "rep_forecast")):
        mismatches.setdefault("forecast", []).append("冻结量未分库区，无法与分库区资料比较")
    for metric, reason in opening.get("missing", {}).items():
        if metric in ("demand_plan", "rep_forecast") and reason == "冻结明细不完整":
            label = "官方预测" if metric == "demand_plan" else "代表预测"
            mismatches.setdefault("forecast", []).append(label + " · " + reason)
            affected.setdefault("forecast", []).append(metric)
    for view, details in mismatches.items():
        yield _issue(group, "scope_mismatch", "统计范围不匹配", details, view=view, category="quality",
                     related=affected.get(view))
    for view, details in dates.items():
        yield _issue(group, "source_date_gap", "资料日期相差超过 31 天", details, view=view, category="quality")


def _missing_issue(group, view, missing, details):
    title = "缺少" + "、".join(missing.values())
    return {**_issue(group, "missing_data", title, details, view=view, category="missing"),
            "missing_metrics": list(missing), **({"missing_labels": missing} if len(missing) > 1 else {})}


def saved_alerts(issues, labels):
    """Separate the old combined plan/forecast warnings using only saved evidence."""
    for issue in issues:
        if issue.get("view") != "change":
            yield issue
            continue
        kind = issue["type"]
        if kind in ("demand_plan_deviation", "forecast_disagreement", "source_date_gap", "scope_mismatch"):
            yield {**issue, "view": "forecast_live"}
        elif kind == "missing_data":
            keys = issue.get("missing_metrics")
            if not keys:
                text = issue.get("detail", "")
                keys = [k for k, alias in (("sop_plan", "SOP"), ("demand_plan", "要货计划"), ("rep_forecast", "代表预测"))
                        if labels[k] in text or alias in text]
            forecasts = [k for k in keys if k in ("demand_plan", "rep_forecast")]
            if not forecasts:
                yield issue
                continue
            if "sop_plan" in keys:
                yield {**issue, "title": "缺少" + labels["sop_plan"], "missing_metrics": ["sop_plan"],
                       "detail": "取数时缺少" + labels["sop_plan"] + "。"}
            names = "、".join(labels[k] for k in forecasts)
            yield {**issue, "id": issue["id"] + "-forecast", "view": "forecast_live", "missing_metrics": forecasts,
                   "title": "缺少" + names, "detail": "截至取数日没有已确认的" + names + "。"}
        elif kind == "zero_baseline" and "预测" in issue.get("detail", ""):
            notes = [s for s in issue["detail"].split("。") if s and s != "不计算偏差率"]
            for view in ("change", "forecast_live"):
                parts = [s for s in notes if ("预测" in s) == (view == "forecast_live")]
                if parts:
                    yield {**issue, "view": view, "id": issue["id"] + "-" + view,
                           "detail": "。".join([*parts, "不计算偏差率。"])}
        else:
            yield issue


def forecast_gap(opening, forecasts, labels):
    """Report what the opening snapshot proves, independently of the current plan."""
    cutoff = opening.get("cutoff") or "上月末 24:00"
    if opening.get("reason") == "缺少月初快照":
        names = "、".join(labels[k] for k in forecasts)
        return "缺少月初快照", f"未找到 {cutoff} 的自动快照，无法核对当时的{names}", []

    reasons = opening.get("missing", {})
    missing, late = [], []
    for key in forecasts:
        if opening.get("values", {}).get(key) is not None or reasons.get(key) == "冻结明细不完整":
            continue
        if reasons.get(key) == "晚于冻结时点":
            late.append(labels[key])
        else:
            missing.append(key)
    parts = []
    if missing:
        parts.append("月初快照未记录" + "、".join(labels[k] for k in missing))
    if late:
        short = "、".join("代表预测" if name == METRICS["rep_forecast"] else name for name in late)
        parts.append(short + "晚于冻结日")
        return "。".join(parts), f"{'、'.join(late)}的资料日期晚于 {cutoff}，未纳入偏差计算", missing
    if parts:
        return "。".join(parts), f"该月只采用 {cutoff} 快照中的预测，之后的修订不参与偏差计算", missing


def _missing_supply(group, past, labels, gap_keys):
    """Only regular reconciliation months have a supply side to maintain."""
    if group.get("comparison_only"):
        return
    inputs, values = group.get("alert_inputs", {}), group["values"]
    required = list(gap_keys) if any(values.get(k) is not None for k in gap_keys) else []
    if past and "supply_plan" not in required and values.get("supply_actual") is not None:
        required.append("supply_plan")
    missing = {key: labels[key] for key in required if values.get(key) is None and key not in group["conflicts"]
               and not (key == "sop_plan" and group["location"])}
    if past and "supply_actual" not in group["conflicts"]:
        if values.get("supply_actual") is None:
            missing["supply_actual"] = labels["supply_actual"]
        elif inputs.get("supply_actual") and not _settled(inputs["supply_actual"], group["period"]):
            missing["supply_actual"] = "月结" + labels["supply_actual"]
    if missing:
        details = []
        absent = [name for key, name in missing.items() if key != "supply_actual" or not past]
        if absent:
            details.append("截至取数日没有已确认的" + "、".join(absent))
        if past and "supply_actual" in missing:
            details.append("业务月已结束，缺少覆盖至月末的实际供应量")
        yield _missing_issue(group, "supply", missing, details)


def _missing(group, target, current_month, today, labels, gap_keys):
    period = group["period"]
    if not target or period not in target.get("active_months", [period]):
        return
    opening = group.get("opening", {})
    live, frozen = group["values"], opening.get("values", {})
    row = group.get("plan_difficulty") or {}
    forecasts = ("rep_forecast",) if target["level"] == "version" else ("demand_plan", "rep_forecast")
    keys = ("sop_plan", *forecasts)
    # Avoid alerts for retired models, empty months and all-zero placeholders.
    active = (any(values.get(k) for k in (*keys, "locked_orders") for values in (live, frozen))
              or row.get("locked") or row.get("plan"))
    supply_keys = (*gap_keys, "supply_plan", "supply_actual")
    if any(live.get(k) is not None for k in supply_keys) and (active or any(live.get(k) for k in supply_keys)):
        yield from _missing_supply(group, period < current_month, labels, gap_keys)
    if not active or group["location"]:
        return
    if period >= current_month:
        # The committee comparison uses the SOP page, never a later imported total.
        if (target["level"] != "version" and group.get("current_sop_plan", live.get("sop_plan")) is None
                and group.get("baseline_values", {}).get("sop_plan") is None and "sop_plan" not in group["conflicts"]):
            yield _missing_issue(group, "change", {"sop_plan": labels["sop_plan"]},
                                 ["取数时 SOP 计划页未记录" + labels["sop_plan"]])
        absent = {k: labels[k] for k in forecasts if live.get(k) is None and k not in group["conflicts"]}
        if absent:
            yield _missing_issue(group, "forecast_live", absent, ["截至取数日没有已确认的" + "、".join(absent.values())])
    if period > current_month or not opening:
        return

    progress, details = {}, []
    if row and row.get("plan") is None:
        progress["sop_plan"] = labels["sop_plan"]
        details.append(row.get("plan_reason") or "缺少 SOP 计划量")
    if row.get("locked") is None and "locked_orders" not in group["conflicts"]:
        if period < current_month:
            progress["locked_orders"] = "月结" + labels["locked_orders"]
            details.append("月结锁单未确认")
        elif today and today[-2:] != "01" and target["level"] != "version" and (row.get("lag_days") or 0) < 2:
            progress["locked_orders"] = labels["locked_orders"] + "（完整日）"
            details.append(row.get("reason") or "缺少完整日量")
    if progress:
        yield _missing_issue(group, "difficulty", progress, details)

    gap = forecast_gap(opening, forecasts, labels)
    if gap:
        title, reason, missing = gap
        affected = [k for k in forecasts if opening.get("values", {}).get(k) is None
                    and opening.get("missing", {}).get(k) != "冻结明细不完整"]
        issue = _issue(group, "missing_data", title, [reason], view="forecast", category="missing", related=affected)
        if len(affected) > 1 and opening.get("snapshot_id"):
            issue["forecast_notes"] = {k: list(forecast_gap(opening, [k], labels)[:2]) for k in affected}
        yield {**issue, "missing_metrics": missing}


def add_planning_alerts(result, rules, current_month, reporting_month=None, *, targets=(), today=None, history=(),
                        labels=METRICS, formulas=FORMULAS):
    """Refresh planning warnings, preserving the reconciliation engine's own checks."""
    existing = [issue for issue in result["issues"] if "view" not in issue]
    target_index = {t["id"]: t for t in targets}
    gap_keys = tuple(dict.fromkeys(term[1:] for term in formulas["supply_gap"]["terms"]))
    lookup = {(g["target_id"], g["location"], g["period"]): g for g in (*history, *result["groups"])
              if g["granularity"] == "month"}
    changes, deviations = [], []
    for group in result["groups"]:
        period = group["period"]
        if group["granularity"] != "month" or reporting_month and period != reporting_month:
            continue
        past = period < current_month
        for check in (_plan_change, _reversal):
            warning = check(group, rules)
            if warning:
                changes.append(warning)
        for check in ((_supply_shortfall, _forecast_bias) if past else (_demand_deviation,)):
            warning = check(group, rules)
            if warning:
                deviations.append(warning)
        disagreement = _disagreement(group, rules, past)
        if disagreement:
            deviations.append(disagreement)
        if period <= current_month:
            deviations.extend(_progress(group, rules, period == current_month))
        if past:
            trend = _bias_run(group, rules, lookup)
            if trend:
                deviations.append(trend)
        deviations.extend(_zero_references(group, past))
        deviations.extend(_quality(group, past, gap_keys))
        deviations.extend(_missing(group, target_index.get(group["target_id"]), current_month, today, labels, gap_keys))
    if changes:
        errors = [i for i in existing if i.get("severity") != "warning"]
        warnings = [i for i in existing if i.get("severity") == "warning"]
        existing = [*errors, *changes, *warnings]
    result["issues"] = [*existing, *deviations]
    result["stats"]["issue_count"] = len(result["issues"])
    return result
