"""Compare confirmed evidence within the same vehicle, place, and period."""

from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date
import json
import re


METRICS = {
    "sop_plan": "SOP计划量",
    "locked_orders": "交车锁单量",
    "demand_plan": "要货计划",
    "rep_forecast": "计划代表预测销量",
    "supply_plan": "供应计划",
    "supply_actual": "实际供应量",
    "inbound_actual": "实际入库量",
    "monthly_stock": "月末库存",
}
FORMULAS = {
    "supply_gap": {"label": "供应缺口", "terms": ["+sop_plan", "-supply_plan"]},
    "official_forecast_bias": {"label": "官方销量预测偏差", "terms": ["+demand_plan", "-locked_orders"],
                               "basis": "pre_month_snapshot"},
    "rep_forecast_bias": {"label": "代表销量预测偏差", "terms": ["+rep_forecast", "-locked_orders"],
                          "basis": "pre_month_snapshot"},
    "plan_change": {"label": "计划量改动", "terms": ["+sop_plan"], "basis": "committee_plans"},
}
LEGACY_INVENTORY = {"transit": "在途车辆", "inbound_forecast": "预计入库", "opening_stock": "期初库存",
                    "closing_stock": "期末库存", "adjustments": "库存调整"}
GRAINS = {"day": "日", "week": "周", "month": "月"}
STATUSES = ("pending", "confirmed", "excluded")
MAX_SAFE_INTEGER = 2**53 - 1


def model_results(detail):
    """Project saved or live evidence onto SOP model rows without adding trims to totals."""
    result = detail["result"]
    targets = detail["targets"]
    versions = {t["id"] for t in targets if t.get("level") == "version"}
    order = {t["id"]: index for index, t in enumerate(targets)}
    groups = [g for g in result["groups"] if g["target_id"] not in versions]
    groups.sort(key=lambda g: order.get(g["target_id"], len(order)))
    positions = {g["key"]: i for i, g in enumerate(groups)}
    trim_records = {r["id"] for r in detail["records"] if r.get("target_id") in versions}

    def visible(issue):
        if issue.get("group_key"):
            return issue["group_key"] in positions
        ids = issue.get("record_ids")
        return not ids or not trim_records.issuperset(ids)

    issues = [issue for issue in result["issues"] if visible(issue)]
    issues.sort(key=lambda issue: positions.get(issue.get("group_key"), len(groups)))
    return groups, issues


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _period_start(period, granularity):
    if granularity == "month" and re.fullmatch(r"[0-9]{4}-[0-9]{2}", period):
        period += "-01"
    elif granularity == "month" or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", period):
        return None
    try:
        return date.fromisoformat(period)
    except ValueError:
        return None


def validate_record(record, labels=METRICS):
    """Return field errors that prevent a record from being confirmed."""
    if not isinstance(record, dict):
        return ["记录格式无效"]
    errors = []
    for field, message in (
        ("id", "缺少记录标识"),
        ("source_id", "缺少来源标识"),
        ("source_ref", "缺少来源位置"),
        ("target_id", "请选择车型或版本"),
        ("model", "缺少车型名称"),
    ):
        if not _text(record.get(field)):
            errors.append(message)
    metric = _text(record.get("metric"))
    if metric not in labels:
        errors.append("指标未识别")
    quantity = record.get("quantity")
    if quantity is None or quantity == "":
        errors.append("数量缺失，不能按 0 处理")
    elif type(quantity) is not int or abs(quantity) > MAX_SAFE_INTEGER:
        errors.append("数量必须是安全范围内的整数")
    elif quantity < 0 and not (metric == "adjustments" and metric in labels):
        errors.append("该指标数量不能为负数")

    granularity = _text(record.get("granularity"))
    if metric == "monthly_stock" and granularity != "month":
        errors.append("库存须填写自然月末的观测值")
    if granularity not in GRAINS:
        errors.append("请选择日、周或月")
    else:
        start = _period_start(_text(record.get("period")), granularity)
        if start is None:
            errors.append("请输入有效期间（YYYY-MM）" if granularity == "month" else "请输入有效日期（YYYY-MM-DD）")
        elif granularity == "week" and start.weekday() != 0:
            errors.append("周期间须使用该周周一日期")
    if _text(record.get("scope")) not in ("total", "detail"):
        errors.append("请选择合计或明细")
    if record.get("status") not in STATUSES:
        errors.append("确认状态无效")
    if not record.get("baseline") and not _text(record.get("location")):
        if "closing_stock" in labels and metric in ("opening_stock", "closing_stock", "inbound_actual", "adjustments"):
            errors.append("库存及出入库指标须明确库区，可填写“全部仓库”")
        elif metric == "inbound_actual":
            errors.append("实际入库量须明确库区，可填写“全部仓库”")
    return errors


def _observation_scope(row):
    return ("total",) if row["scope"] == "total" else ("detail", _text(row.get("batch")) or row["id"])


def _metric_value(rows, label, add_issue, *, corroborate=False):
    """Return a comparable value and its coverage, or flag ambiguity."""
    if not rows:
        return None, None
    if corroborate and len(rows) > 1:
        # A total, or a named detail batch, can be attested by multiple
        # documents. An anonymous detail cannot be identified across sources.
        by_scope = defaultdict(list)
        for row in rows:
            by_scope[_observation_scope(row)].append(row)
        verified = []
        for same_scope in by_scope.values():
            if len({r["quantity"] for r in same_scope}) > 1:
                add_issue("source_conflict", f"{label}同范围数值冲突", "请核对对应资料的统计口径。", same_scope)
                return None, None
            # Equal partial evidence does not turn a partial observation into a total.
            complete = [r for r in same_scope if not r.get("partial")]
            verified.append(complete or same_scope)
        common = set.intersection(*[{r["source_id"] for r in group} for group in verified])
        source = min(common) if common else None
        comparable = [next((r for r in group if r["source_id"] == source), group[0]) for group in verified]
        return _metric_value(comparable, label, add_issue)
    scopes = {row["scope"] for row in rows}
    batches = {_text(row.get("batch")) for row in rows}
    sources = {row["source_id"] for row in rows}
    references = {row["source_ref"] for row in rows}
    all_distinct_details = (
        scopes == {"detail"} and "" not in batches and len(batches) == len(rows)
        and len(sources) == 1 and len(references) == len(rows)
    )
    if len(rows) == 1 or all_distinct_details:
        quantity = sum(row["quantity"] for row in rows)
        if abs(quantity) <= MAX_SAFE_INTEGER:
            coverage = None
            if not any(row.get("partial") is True for row in rows):
                if scopes == {"total"}:
                    coverage = ("total",)
                elif "" not in batches:
                    coverage = ("detail", frozenset(batches))
            return quantity, coverage
        add_issue("numeric_overflow", f"{label}合计超出整数范围", "该指标未计入对账。", rows)
        return None, None

    same_quantity = len({row["quantity"] for row in rows}) == 1
    if (
        len(rows) == 2 and scopes == {"total"} and same_quantity and len(sources) == 2
        and sum(row.get("baseline") is True for row in rows) == 1
        and not any(row.get("partial") is True for row in rows)
    ):
        return rows[0]["quantity"], ("total",)
    if len(scopes) > 1:
        add_issue("mixed_scope", f"{label}同时包含合计与明细", "核对覆盖范围后保留一种口径。", rows)
    elif len(sources) > 1 and not same_quantity:
        add_issue("source_conflict", f"{label}跨来源数值冲突", "请确认采用的资料版本。", rows)
    elif same_quantity or len(references) < len(rows):
        add_issue("possible_duplicate", f"{label}可能重复", "请核对记录是否覆盖同一批车辆。", rows)
    else:
        add_issue("ambiguous_overlap", f"{label}记录范围不明确", "请核对总量、批次或来源后排除重叠记录。", rows)
    return None, None


def _metric_versions(rows, label, cutoff):
    """Keep the latest dated evidence per comparable scope, plus undated evidence."""
    by_date = defaultdict(list)
    for row in rows:
        by_date[row.get("as_of") or None].append(row)
    slices, latest, selected = [], {}, []
    for day in sorted(by_date, key=lambda value: value or "", reverse=True):
        evidence = by_date[day]
        issues = []
        quantity, _ = _metric_value(evidence, label, lambda kind, *_: issues.append(kind), corroborate=bool(day))
        slice_ = {"as_of": day, "quantity": quantity, "record_ids": [r["id"] for r in evidence]}
        if issues:
            slice_["conflict"] = True
            slice_["observations"] = [{"record_id": r["id"], "source_id": r["source_id"],
                                      "source_ref": r["source_ref"], "quantity": r["quantity"]} for r in evidence]
        slices.append(slice_)
        if day and cutoff and day > cutoff:
            continue
        for row in evidence:
            scope = _observation_scope(row)
            if day is None or latest.setdefault(scope, day) == day:
                selected.append(row)
    selected_dates = {r.get("as_of") or None for r in selected}
    return selected, {"as_of": next(iter(selected_dates)) if len(selected_dates) == 1 else None,
                      "record_ids": [r["id"] for r in selected], "slices": slices}


def _same_coverage(coverage, metrics):
    first = coverage[metrics[0]]
    return first is not None and all(coverage[metric] == first for metric in metrics[1:])


def _alert_input(rows, quantity, coverage):
    if coverage is None or quantity is None:
        return None
    scope = ["total"] if coverage[0] == "total" else ["detail", *sorted(coverage[1])]
    complete = [r for r in rows if not r.get("partial")]
    return {"quantity": quantity, "scope": scope, "record_ids": [r["id"] for r in complete],
            "dates": sorted({r.get("as_of") or "" for r in complete})}


def _month_end_supply(rows, period, label):
    # A post-close plan amendment (or a plan with no documented date) cannot
    # replace the commitment for the month which is now being settled.
    dated = [r for r in rows if r.get("as_of") and r["as_of"][:7] <= period]
    if not dated:
        return None
    selected, _ = _metric_versions(dated, label, None)
    quantity, coverage = _metric_value(selected, label, lambda *_: None, corroborate=True)
    return _alert_input(selected, quantity, coverage)


def _period_interval(group):
    grain = group["granularity"]
    start = _period_start(group["period"], grain)
    length = monthrange(start.year, start.month)[1] if grain == "month" else 7 if grain == "week" else 1
    return start.toordinal(), start.toordinal() + length


def _period_issues(groups, records_by_id, add_issue, labels):
    """Flag overlaps within a metric without treating different grains as sums."""
    by_metric = defaultdict(list)
    for group in groups:
        start, end = _period_interval(group)
        for metric, record_ids in group["record_ids"].items():
            if record_ids:
                by_metric[group["target_id"], group["location"], metric].append((start, end, group))
    for (_, _, metric), spans in by_metric.items():
        active = []
        for start, end, group in sorted(spans, key=lambda item: (item[0], item[1])):
            active = [(old_end, old) for old_end, old in active if old_end > start]
            for _, old in active:
                if old["granularity"] == group["granularity"]:
                    continue
                rows = [records_by_id[id_] for current in (old, group) for id_ in current["record_ids"][metric]]
                first = f'{old["period"]}（{GRAINS[old["granularity"]]}）'
                second = f'{group["period"]}（{GRAINS[group["granularity"]]}）'
                add_issue("overlapping_periods", f"{labels[metric]}期间重叠", f"{first}与{second}存在交叠。",
                          rows, group["key"], "warning")
            active.append((end, group))


def _formula_value(rule, values, coverage, evidence, issue):
    terms = rule["terms"]
    keys = [term[1:] for term in terms]
    if not _same_coverage(coverage, keys):
        return None
    amount = sum(values[key] * (1 if term[0] == "+" else -1) for term, key in zip(terms, keys))
    if abs(amount) <= MAX_SAFE_INTEGER:
        return amount
    issue("numeric_overflow", rule["label"] + "超出整数范围", "请核对指标数量。",
          [row for key in keys for row in evidence[key]])
    return None


def _historical_balance(formula, expected, values, coverage, metrics, issue):
    keys = [term[1:] for term in formula["terms"]] + ["closing_stock"]
    actual = values["closing_stock"]
    difference = None
    if expected is not None and _same_coverage(coverage, keys):
        difference = actual - expected
        evidence = [r for key in keys for r in metrics[key]]
        if abs(difference) > MAX_SAFE_INTEGER:
            issue("numeric_overflow", "库存差额超出整数范围", "请核对库存数量。", evidence)
            difference = None
        elif difference:
            issue("balance_mismatch", "期末库存存在差额",
                  f"记录期末 {actual} 辆，计算期末 {expected} 辆，相差 {difference} 辆。", evidence)
    return {"expected_closing": expected, "actual_closing": actual, "difference": difference,
            "missing": [key for key in keys if values[key] is None]}


def reconcile(records, labels=METRICS, formulas=FORMULAS, *, frozen_forecasts=None, as_of=None, time_slices=True,
              openings=None):
    """Calculate evidence groups and retain links to every supporting record."""
    issues = []

    def add_issue(kind, title, detail, rows, group_key=None, severity="error"):
        issues.append({
            "id": f"issue-{len(issues) + 1}", "type": kind, "severity": severity, "title": title,
            "detail": detail, "record_ids": [row["id"] for row in rows if _text(row.get("id"))],
            "group_key": group_key,
        })

    all_records = [record if isinstance(record, dict) else {} for record in records]
    statuses = Counter(_text(record.get("status")) for record in all_records)
    active = [record for record in all_records if record.get("status") != "excluded"]
    ids = Counter(_text(row.get("id")) for row in active if _text(row.get("id")))
    for id_, count in ids.items():
        if count > 1:
            add_issue("duplicate_id", "记录标识重复", "重复标识的记录未计入对账。", [{"id": id_}])

    grouped = defaultdict(list)
    records_by_id = {}
    invalid = 0
    for record in active:
        if record.get("status") != "confirmed":
            continue
        errors = validate_record(record, labels)
        id_ = _text(record.get("id"))
        if errors or ids[id_] > 1:
            invalid += 1
            if errors:
                add_issue("invalid_record", "已确认记录存在缺项", "；".join(errors), [record])
            continue
        clean_record = {field: value.strip() if isinstance(value, str) else value for field, value in record.items()}
        identity = tuple(_text(record.get(field)) for field in ("target_id", "location", "period", "granularity"))
        if identity[1] == "全部仓库":
            identity = (identity[0], "", *identity[2:])
        grouped[identity].append(clean_record)
        records_by_id[id_] = clean_record

    # A target can still have a valid frozen plan after the live plan was cleared.
    for period, snapshot in (openings or {}).items():
        for target in snapshot["targets"]:
            grouped.setdefault((target, "", period, "month"), [])
    groups = []
    for (target, location, period, grain), rows in sorted(grouped.items()):
        group_key = json.dumps([target, location, period, grain], ensure_ascii=False, separators=(",", ":"))

        def group_issue(kind, title, detail, evidence, severity="error"):
            add_issue(kind, title, detail, evidence, group_key, severity)

        metrics = {metric: [] for metric in labels}
        for row in rows:
            metrics[row["metric"]].append(row)
        values = {}
        coverage = {}
        versions = {}
        alert_inputs = {}
        if time_slices and grain == "month" and (not as_of or period < as_of[:7]) and metrics.get("supply_plan"):
            commitment = _month_end_supply(metrics["supply_plan"], period, labels["supply_plan"])
            if commitment:
                alert_inputs["month_end_supply_plan"] = commitment
        all_ids = {metric: [r["id"] for r in evidence] for metric, evidence in metrics.items()}
        for metric, evidence in metrics.items():
            dated = False
            if time_slices and evidence and metric in labels and metric != "inbound_actual":
                evidence, versions[metric] = _metric_versions(evidence, labels[metric], as_of)
                metrics[metric] = evidence
                dated = any(row.get("as_of") for row in evidence)
            values[metric], coverage[metric] = _metric_value(evidence, labels[metric], group_issue,
                corroborate=dated or (time_slices and metric == "inbound_actual"))
            if time_slices and grain == "month" and metric in {"sop_plan", "demand_plan", "rep_forecast", "locked_orders", "supply_actual", "supply_plan"}:
                accepted = _alert_input(evidence, values[metric], coverage[metric])
                if accepted:
                    alert_inputs[metric] = accepted
        baseline = [r for evidence in metrics.values() for r in evidence if r.get("baseline") is True]

        calculated = {}
        forecast_basis = {}
        for key, rule in formulas.items():
            if rule.get("basis") == "committee_plans":
                # Each committee supplies a separate comparison. The reporting
                # service attaches those three deltas to the completed group.
                calculated[key] = None
                continue
            if rule.get("basis") not in ("pre_month_weekly", "pre_month_snapshot"):
                calculated[key] = _formula_value(rule, values, coverage, metrics, group_issue)
                continue
            calculated[key] = None
            report = (frozen_forecasts or {}).get(period) if grain == "month" else None
            if not report:
                forecast_basis[key] = None
                continue
            metric = rule["terms"][0][1:]
            forecast, forecast_scope = report["inputs"].get((target, location, metric), (None, None))
            locks = values["locked_orders"] if coverage["locked_orders"] is not None else None
            forecast_basis[key] = {"week_of": report["week_of"], "created_at": report["created_at"],
                                   "forecast": forecast, "locked_orders": locks}
            if forecast_scope is not None and forecast_scope == coverage["locked_orders"]:
                calculated[key] = forecast - locks

        gap = calculated["supply_gap"]
        if gap is not None and gap > 0:
            evidence = [record for term in formulas["supply_gap"]["terms"] for record in metrics[term[1:]]]
            group_issue("supply_gap", formulas["supply_gap"]["label"] + "为正",
                        f"同口径差额 {gap} 辆。", evidence, "warning")

        group = {
            "key": group_key, "target_id": target, "location": location,
            "model": (baseline or rows)[0]["model"] if rows else openings[period]["targets"][target]["model"],
            "period": period, "granularity": grain, "values": values, "supply_gap": gap,
            "baseline_values": {row["metric"]: row["quantity"] for row in baseline},
            "partial_baseline_metrics": [row["metric"] for row in baseline if row.get("partial") is True],
            "record_ids": all_ids,
            "conflicts": [metric for metric, evidence in metrics.items() if evidence and values[metric] is None],
            "calculated": calculated,
        }
        if versions:
            group["time_slices"] = versions
        if any(row.get("corrected_plan") for row in baseline):
            group["restored_plan"] = True
        if any(row.get("committee_plan") for row in baseline):
            group["restored_plan_source"] = "committee"
        if any(r.get("unknown_cutoff") for r in metrics.get("locked_orders", [])):
            group["unknown_lock_cutoff"] = True
        if alert_inputs:
            group["alert_inputs"] = alert_inputs
        if forecast_basis:
            group["forecast_basis"] = forecast_basis
        if "expected_closing" in formulas and "closing_stock" in labels:
            group["balance"] = _historical_balance(formulas["expected_closing"], calculated["expected_closing"],
                                                   values, coverage, metrics, group_issue)
        groups.append(group)

    _period_issues(groups, records_by_id, add_issue, labels)
    return {"groups": groups, "issues": issues, "stats": {
        "total_records": len(all_records), "confirmed_records": statuses["confirmed"],
        "pending_records": statuses["pending"], "excluded_records": statuses["excluded"],
        "baseline_records": sum(row.get("baseline") is True for row in all_records),
        "invalid_confirmed_records": invalid, "group_count": len(groups), "issue_count": len(issues),
        "conflict_count": sum(len(group["conflicts"]) for group in groups),
    }}
