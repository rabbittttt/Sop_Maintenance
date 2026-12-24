"""Export a consistent revision of a reconciliation round."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .reconcile_engine import model_results


STATUS_LABELS = {"pending": "待确认", "confirmed": "已确认", "excluded": "已排除"}
MONTH_END_STATUS = {"pending": "待补数", "final": "已定稿"}
GRAIN_LABELS = {"month": "月", "week": "周", "day": "日"}
COMMITTEE_WINDOWS = {"two_months_prior_l1": "两个月前一级计委", "previous_month_l1": "上月一级计委",
                     "current_month_latest": "本月最近一次计委"}


def _write_row(sheet, row_number, values):
    for column, value in enumerate(values, 1):
        if value is None:
            continue
        cell = sheet.cell(row_number, column)
        if isinstance(value, str):
            cell.value = ILLEGAL_CHARACTERS_RE.sub("", value).replace("\ufffe", "").replace("\uffff", "")
            cell.data_type = "s"
        else:
            cell.value = value
            if type(value) is int:
                cell.number_format = "0"


def _table(workbook, name, headers, rows, widths):
    sheet = workbook.create_sheet(name)
    _write_row(sheet, 1, headers)
    for row_number, row in enumerate(rows, 2):
        _write_row(sheet, row_number, row)
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="0069AD")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[1].height = 27
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width


def _forecast_columns(group):
    basis = group.get("forecast_basis", {})
    official = basis.get("official_forecast_bias") or {}
    representative = basis.get("rep_forecast_bias") or {}
    return (official.get("cutoff") or representative.get("cutoff") or official.get("week_of") or representative.get("week_of"),
            official.get("forecast"), representative.get("forecast"))


def _threshold_text(limits):
    if "large_units" not in limits:
        return (f"偏差率绝对值 ≥ {limits['min_percent']}%。基准为 0 且有差异时单独提醒，不计偏差率。"
                "供应缺口 > 0 台即提醒。")
    # Stored batches keep the thresholds that produced their original warnings.
    units, percent, large = limits["min_units"], limits["min_percent"], limits["large_units"]
    return (f"差额绝对值达到 {large} 辆，或达到 {units} 辆且偏差率达到 {percent}%。"
            f"基准为 0 时，差额达到 {units} 辆即提醒。")


def _slice_rows(groups, metrics):
    for group in groups:
        for key, info in group.get("time_slices", {}).items():
            selected = set(info["record_ids"])
            identity = (group["model"], group["period"], group["location"], metrics[key])
            amounts = {}
            for entry in [*info["slices"], *info.get("observations", [])]:
                if entry.get("as_of") and entry.get("quantity") is not None:
                    amounts.setdefault(entry["as_of"], set()).add(entry["quantity"])
            for version in info["slices"]:
                ids = version["record_ids"]
                day = version.get("as_of")
                status = "待核对" if version.get("conflict") or len(amounts.get(day, ())) > 1 else None
                yield (*identity, day or "未注明", version["quantity"], "本批次资料", None, status,
                       "；".join(rid for rid in ids if rid in selected), "；".join(ids))
            for obs in info.get("observations", []):
                origin = " · ".join(filter(None, (obs.get("report_name"), obs.get("source_ref"))))
                basis = {"snapshot":"快照观测日", "system":"计划变更日", "source":"锁单来源截止日"}.get(obs.get("date_basis"))
                day = obs.get("as_of")
                status = "待核对" if obs.get("conflict") or len(amounts.get(day, ())) > 1 else None
                yield (*identity, day or "未注明", obs["quantity"], origin, basis, status, None, None)


def workbook_bytes(detail):
    workbook = Workbook()
    workbook.remove(workbook.active)
    model_groups, issues = model_results(detail)
    metrics = detail["metrics"]
    sources = {item["id"]: item["name"] for item in detail["sources"]}
    targets = {item["id"]: item["label"] for item in detail["targets"]}
    groups = {item["key"]: item for item in model_groups}
    records = {item["id"]: item for item in detail["records"]}
    sources["baseline"] = "SOP基准"
    monthly = detail["id"] == "workspace" or bool(detail.get("week_of") or detail.get("month_of") or detail.get("manual_id"))
    period_headers = ["月份"] if monthly else ["期间", "粒度"]
    formulas = detail["formulas"]
    numeric_formulas = {key: rule for key, rule in formulas.items()
                        if key != "rep_sop_gap" and rule.get("basis") != "committee_plans"}
    has_plan_change = formulas.get("plan_change", {}).get("basis") == "committee_plans"
    change_headers = [f"计划量改动（{name}）" for name in COMMITTEE_WINDOWS.values()] if has_plan_change else []
    opening = any(rule.get("basis") == "pre_month_snapshot" for rule in formulas.values())
    forecast_headers = ["预测冻结时点（北京时间）" if opening else "预测基准周报", "基准要货计划", "基准代表预测销量"] if opening or any(
        rule.get("basis") == "pre_month_weekly" for rule in formulas.values()) else []
    cutoffs = detail.get("period_cutoffs")
    has_slices = any(group.get("time_slices") for group in groups.values())
    archived_balance = "expected_closing" in formulas and "closing_stock" in metrics
    _table(workbook, "对账结果", ["车型", *period_headers, *(["数据截止（北京时间）"] if cutoffs is not None else []),
                               "库区", *metrics.values(), "SOP基准量", "锁单基准量",
                               *(rule["label"] for rule in numeric_formulas.values()), *change_headers, *forecast_headers,
                               *(["库存差额（辆）"] if archived_balance else []), "部分基准"],
           ((group["model"], group["period"], *([] if monthly else [GRAIN_LABELS[group["granularity"]]]),
             *([cutoffs.get(group["period"])] if cutoffs is not None else []), group["location"],
             *(group["values"].get(key) for key in metrics), group["baseline_values"].get("sop_plan"),
             group["baseline_values"].get("locked_orders"), *(group["calculated"][key] for key in numeric_formulas),
             *((group.get("plan_change", {}).get(slot, {}).get("delta") for slot in COMMITTEE_WINDOWS) if has_plan_change else ()),
             *(_forecast_columns(group) if forecast_headers else ()), *([group["balance"]["difference"]] if archived_balance else []),
             "、".join(metrics[key] for key in group["partial_baseline_metrics"])) for group in groups.values()),
           [34, 16, *([] if monthly else [10]), *([26] if cutoffs is not None else []), 20, *([15] * len(metrics)),
            16, 16, *([20] * len(numeric_formulas)), *([26] * len(change_headers)), *([20] * len(forecast_headers)),
            *([20] if archived_balance else []), 24])
    _table(workbook, "异常", ["类型", "车型", "期间", "说明", "来源位置", "记录编号"],
           ((issue["title"], groups.get(issue["group_key"], {}).get("model"), groups.get(issue["group_key"], {}).get("period"),
             issue["detail"], "；".join(f"{sources.get(records[rid]['source_id'], '')} / {records[rid]['source_ref']}"
                                     for rid in issue["record_ids"] if rid in records), "；".join(issue["record_ids"]))
            for issue in issues), [34, 34, 16, 52, 56, 46])
    _table(workbook, "资料明细", ["状态", "车型", "原文车型", "原文版本", "期间", "粒度", "指标", "数量", "库区", "批次",
                               "范围", "来源", "来源位置", "原文", "记录编号", *(["资料日期"] if has_slices else [])],
           ((STATUS_LABELS[row["status"]], targets.get(row["target_id"]), row["model"], row.get("variant"),
             row["period"], GRAIN_LABELS.get(row["granularity"]), metrics.get(row["metric"], row.get("legacy_metric_label")), row["quantity"],
             row["location"], row["batch"], {"total": "合计", "detail": "明细"}.get(row["scope"]), sources.get(row["source_id"]),
             row["source_ref"], row["original_text"], row["id"], *([row.get("as_of")] if has_slices else [])) for row in detail["records"]),
           [12, 34, 24, 18, 16, 10, 18, 14, 18, 18, 12, 28, 40, 56, 40, *([16] if has_slices else [])])
    if detail.get("month_of"):
        headers = ["名称", "结算月份", "状态", "生成时间", "基准时间", "定稿时间", "定稿人", "资料修订"]
        values = [detail["name"], detail["month_of"], MONTH_END_STATUS[detail["status"]], detail["created_at"],
                  detail["baseline_at"], detail.get("finalized_at"), detail.get("finalized_by"), detail["revision"]]
        widths = [28, 16, 14, 32, 32, 32, 20, 16]
    elif detail.get("manual_id"):
        headers = ["批次名称", "覆盖月份", "创建时间", "创建人", "基准时间", "资料修订"]
        values = [detail["name"], "、".join(detail["months"]), detail["created_at"], detail["owner"],
                  detail["baseline_at"], detail["revision"]]
        widths = [32, 50, 32, 24, 32, 16]
    elif monthly:
        headers = ["名称", "周报日期", "覆盖月份", "基准时间", "资料修订"]
        values = [detail["name"], detail.get("week_of"), "、".join(detail["months"]), detail["baseline_at"], detail["revision"]]
        widths = [28, 16, 50, 30, 16]
    else:
        headers = ["对账记录", "开始月份", "结束月份", "基准时间", "快照编号", "基准版本", "记录修订", "创建人"]
        values = [detail[key] for key in ("name", "start_month", "end_month", "baseline_at", "snapshot_id",
                                          "baseline_version", "revision", "owner")]
        widths = [32, 16, 16, 30, 14, 14, 14, 26]
    if detail.get("alert_thresholds"):
        headers.append("重大偏差预警口径")
        values.append(_threshold_text(detail["alert_thresholds"]))
        widths.append(100)
    _table(workbook, "对账基准", headers, [values], widths)
    if has_plan_change and any("plan_change" in group for group in groups.values()):
        _table(workbook, "计委对照", ["车型", "计划所属月", "库区", "对比基准", "基准月份", "计委日期", "计委级别",
                                    "当前SOP计划量", "计委计划量", "计划量改动", "结论编号"],
               ((g["model"], g["period"], g["location"], COMMITTEE_WINDOWS[slot], ref["month"], ref.get("meeting_date"),
                 ref.get("level"), g.get("current_sop_plan"), ref.get("plan"), ref.get("delta"), ref.get("decision_id"))
                for g in groups.values() for slot, ref in g.get("plan_change", {}).items() if slot in COMMITTEE_WINDOWS),
               [34, 16, 18, 24, 16, 18, 14, 20, 18, 18, 16])
    if has_slices:
        _table(workbook, "取数版本", ["车型", "业务月份", "库区", "指标", "取数日期", "该版数量", "来源",
                                    "日期口径", "核对状态", "采用的记录编号", "该版记录编号"],
               _slice_rows(groups.values(), metrics), [34, 16, 18, 22, 16, 16, 46, 20, 12, 44, 44])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def summary_bytes(detail):
    model_groups, issues = model_results(detail)
    groups = {group["key"]: group for group in model_groups}
    records = {record["id"]: record for record in detail["records"]}
    sources = {source["id"]: source["name"] for source in detail["sources"]}
    sources["baseline"] = "SOP基准"
    scope = ("覆盖月份 " + ("、".join(detail["months"]) or "暂无")
             if detail.get("week_of") or detail.get("month_of") or detail.get("manual_id") or detail["id"] == "workspace"
             else f"期间 {detail['start_month']} 至 {detail['end_month']}")
    lines = [detail["name"], scope,
             f"SOP基准 {detail['baseline_at']}（版本 {detail['baseline_version']}） · 记录修订 {detail['revision']}",
             f"待确认 {detail['result']['stats']['pending_records']} 条 · 异常 {len(issues)} 项", ""]
    if detail.get("month_of"):
        status = MONTH_END_STATUS[detail["status"]]
        if detail.get("finalized_at"):
            status += f" · {detail['finalized_at']} · {detail['finalized_by']}"
        lines.insert(2, "月末对账状态 " + status)
    if detail.get("alert_thresholds"):
        lines.insert(-1, "重大偏差预警口径　" + _threshold_text(detail["alert_thresholds"]))
    for issue in issues:
        group = groups.get(issue["group_key"], {})
        lines.append(" · ".join(filter(None, (group.get("model"), group.get("period"), issue["title"], issue["detail"]))))
        for record_id in issue["record_ids"]:
            record = records.get(record_id)
            if record:
                lines.append(f"  {sources.get(record['source_id'], '')} / {record['source_ref']}")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")
