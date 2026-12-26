"""Read single-period shares or derive interval shares from daily, weekly or monthly counts."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import math
from pathlib import Path
import re
import threading
from zipfile import BadZipFile

import openpyxl

from .order_source import Report
from .paths import PROJECT_ROOT, order_workbook, source_directory
from .source_rules import normalize_generation
from .order_identity import order_rules, secondary_keys, subjects_from_sheets, workbook_subjects


SOURCE_NAME = "鸿蒙智行锁单选配比例分析.xlsx"
WINDOW_DAYS = 28
# These are source dimension names, never product or configuration labels. New
# dimensions stay unclassified until their business meaning is reviewed.
VEHICLE_OPTION_DIMENSIONS = frozenset({"动力", "电池包", "版本", "外观", "内饰", "轮毂"})
NON_VEHICLE_DIMENSIONS = frozenset({"门店类型", "地理区域"})
_CACHE_LOCK = threading.RLock()
_LAST_GOOD = {}


class OptionMixError(Exception):
    """The optional source cannot currently provide option proportions."""


def _text(value):
    return str(value).strip() if value is not None else ""


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    match = re.fullmatch(r"(?:20)?(\d{2})[-/](\d{1,2})[-/](\d{1,2})", _text(value))
    if match:
        try:
            year, month, day = map(int, match.groups())
            return date(2000 + year, month, day)
        except ValueError:
            pass
    return None


def _number(value):
    if isinstance(value, str) and re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", value.strip()):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _share(value):
    if isinstance(value, str) and value.rstrip().endswith(("%", "％")):
        percent = _number(value.rstrip()[:-1])
        return percent / 100 if percent is not None and 0 <= percent <= 100 else None
    number = _number(value)
    return float(number) if number is not None and 0 <= number <= 1 else None


def _share_display(share, number_format):
    if share is None:
        return None
    match = re.search(r"0(?:\.(0+))?%", number_format or "")
    digits = len(match.group(1) or "") if match else 2
    amount = (Decimal(str(share)) * 100).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return f"{amount:.{digits}f}%"


def _period_key(value, grain):
    if grain == "day":
        day = _date(value)
        if day:
            return "day:" + day.isoformat()
        return "near28" if "".join(_text(value).split()) == "近28天" else None
    if grain == "month":
        from .data import _month
        month = _month(value)
        return "month:" + month if month else None
    match = re.fullmatch(r"(?:20)?(\d{2})-?\s*W(?:K)?\s*(\d{1,2})", _text(value), re.I)
    if match and 1 <= int(match[2]) <= 53:
        return f"week:20{match[1]}-W{int(match[2]):02d}"
    return None


def _period_table(sheet, grain):
    iterator = iter(sheet.iter_rows())
    header = next(iterator, ())
    table = {"source_sheet": sheet.title, "columns": {}, "rows": [], "latest_date": None, "covered_days": 0}
    if tuple(_text(cell.value) for cell in header[:3]) != ("指标", "统计类型", "分类"):
        return {**table, "error": "表头不是指标／统计类型／分类。"}
    columns = [(i, key) for i, cell in enumerate(header[3:], 3) if (key := _period_key(cell.value, grain))]
    for offset, (col, key) in enumerate(columns):
        # Repeated headers cannot identify one source cell.
        table["columns"][key] = None if key in table["columns"] else [offset, openpyxl.utils.get_column_letter(col + 1)]
    if grain == "day":
        table["daily_locks"] = {}
    observed = set()
    entries = {}
    dimension = statistic = ""
    for row_number, cells in enumerate(iterator, 2):
        if len(cells) < 3:
            continue
        # Use the explicit model control row only. Option rows can inherit
        # labels, but neither their counts nor their shares measure this total.
        if grain == "day" and (_text(cells[0].value), _text(cells[1].value)) == ("交车锁单", "数量"):
            if "daily_lock_row" in table:
                table["daily_locks"] = None
            else:
                table["daily_lock_row"] = row_number
                table["daily_locks"] = {
                    key[4:]: _number(cells[col].value) if table["columns"][key] and col < len(cells) else None
                    for col, key in columns if key.startswith("day:")
                }
        dimension = _text(cells[0].value) or dimension
        statistic = _text(cells[1].value) or statistic
        option = _text(cells[2].value)
        if statistic not in {"占比", "数量"} or not option:
            continue
        values, displays = [], []
        for col, key in columns:
            cell = cells[col] if col < len(cells) else None
            raw = cell.value if cell is not None else None
            value = _share(raw) if statistic == "占比" else _number(raw)
            if value is not None and key.startswith("day:"):
                observed.add(date.fromisoformat(key[4:]))
            values.append(value)
            if statistic == "占比":
                if value is None:
                    displays.append(None if raw is None else "")
                elif isinstance(raw, str) and raw.rstrip().endswith(("%", "％")):
                    displays.append(raw.strip())
                else:
                    displays.append(_share_display(value, cell.number_format))
        if option == "数量":
            continue
        row = entries.setdefault((dimension, option), {"dimension": dimension, "option": option})
        if statistic == "占比":
            row.update(share_row=row_number, shares=values, displays=displays)
        else:
            row["count_row"] = None if "count_row" in row else row_number
            row["counts"] = values
    table["range_counts"] = True
    table["rows"] = list(entries.values())
    if observed:
        latest = max(observed)
        table.update(latest_date=latest.isoformat(), covered_days=sum(
            day >= latest - timedelta(days=WINDOW_DAYS - 1) for day in observed))
    return table


def _selected_table(table, basis, label):
    result = {"source_sheet": table["source_sheet"], "latest_date": table.get("latest_date"),
              "covered_days": table.get("covered_days", 0), "rows": [], "error": table.get("error")}
    if result["error"]:
        return result
    column = table["columns"].get(basis)
    if not column:
        return {**result, "error": f"缺少唯一的“{label}”列。"}
    offset, letter = column
    if basis.startswith("day:"):
        result.update(latest_date=label, covered_days=1)
    counts = {}
    for item in table["rows"]:
        if "share_row" not in item:
            continue
        share, display = item["shares"][offset], item["displays"][offset]
        count = item["counts"][offset] if "counts" in item else None
        count = count if count is not None and count >= 0 else None
        error = None
        if share is None:
            error = (f"{label}占比为空或公式结果未保存。" if display is None else
                     f"{label}占比必须是 0%—100% 的有限数值。")
        counts.setdefault(item["dimension"], []).append(count)
        result["rows"].append({"dimension": item["dimension"], "option": item["option"], "share": share,
                               **({"sample_count": item["bases"][offset]} if "bases" in item else {}),
                               "share_display": display or None, "count": count, "source_error": error,
                               "source_cell": f"{letter}{item['share_row']}"})
    totals = {key: sum(values) if None not in values else None for key, values in counts.items()}
    for row in result["rows"]:
        row.setdefault("sample_count", totals[row["dimension"]])
    if not result["rows"]:
        result["error"] = f"“{label}”列缺少选配项的占比行。"
    return result


def _range_table(table, grain, start, end):
    result = {"source_sheet": table["source_sheet"], "latest_date": None, "covered_days": 0,
              "rows": [], "error": table.get("error")}
    if result["error"]:
        return result
    unit = {"day": "日", "week": "周", "month": "月"}[grain]
    if not table.get("range_counts"):
        return {**result, "error": f"{unit}表区间数量等待锁单来源刷新。"}
    if grain in {"day", "week"}:
        # Sparse sheets only contain columns for periods with orders.
        prefix = grain + ":"
        periods = sorted(key[len(prefix):] for key in table["columns"]
                         if prefix + start <= key <= prefix + end)
        if not periods:
            return {**result, "error": "日表在所选区间内没有日期列。" if grain == "day"
                    else "周表在所选区间内没有周次列。"}
        if grain == "day":
            result.update(latest_date=periods[-1], covered_days=len(periods))
        else:
            result["covered_weeks"] = len(periods)
    else:
        first, last = (int(m[:4]) * 12 + int(m[-2:]) - 1 for m in (start, end))
        periods = [f"{i // 12:04d}-{i % 12 + 1:02d}" for i in range(first, last + 1)]
    columns = []
    for period in periods:
        column = table["columns"].get(f"{grain}:{period}")
        if not column:
            return {**result, "error": f"{unit}表缺少唯一的 {period} 数量列。"}
        columns.append(column)
    groups = {}
    for item in table["rows"]:
        group = groups.setdefault(item["dimension"], [])
        number = item.get("count_row")
        values = [item["counts"][offset] for offset, _ in columns] if number else []
        complete = bool(values) and all(v is not None and v >= 0 and int(v) == v for v in values)
        # A multi-select dimension may have overlapping counts. Only the
        # published denominator can identify its sample size.
        if "bases" in item:
            bases = [item["bases"][offset] for offset, _ in columns]
            total = sum(bases) if all(v is not None for v in bases) else None
            count = sum(values) if complete else None
            share = count / total if total and count is not None and count <= total else None
            result["rows"].append({"dimension": item["dimension"], "option": item["option"],
                                   "count": count, "sample_count": total, "share": share,
                                   "share_display": _share_display(share, "0.00%"),
                                   "source_error": None if share is not None else "区间数量或来源分母不足。",
                                   "source_cell": "、".join(f"{letter}{number}" for _, letter in columns)})
            continue
        group.append({"dimension": item["dimension"], "option": item["option"],
                      "count": sum(values) if complete else None,
                      "source_cell": "、".join(f"{letter}{number}" for _, letter in columns) if number else None})
    for group in groups.values():
        total = sum(row["count"] for row in group) if all(row["count"] is not None for row in group) else None
        error = None
        if total is None:
            error = "区间内选配数量缺失或无效。"
        elif total == 0:
            error = "区间内该维度数量合计为零。"
        for row in group:
            share = row["count"] / total if total else None
            row.update(sample_count=total, share=share, share_display=_share_display(share, "0.00%"), source_error=error)
        result["rows"].extend(group)
    if not groups:
        result["error"] = f"{unit}表缺少选配项数量。"
    return result


@lru_cache(maxsize=4)
def _read_cached(path_string, size, modified_ns, changed_ns, secondary):
    path = Path(path_string)
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = {}
        names = workbook_subjects(workbook.sheetnames, secondary)
        for sheet in workbook.worksheets:
            if sheet.title not in names:
                continue
            generation, grain = names[sheet.title]
            sheets.setdefault(generation, {"tables": {}})["tables"][grain] = _period_table(sheet, grain)
        if not sheets:
            raise OptionMixError("锁单选配表没有可识别的车型代际日表、周表或月表。")
        return sheets
    finally:
        workbook.close()


def _source_rows(path, source_dir=None):
    secondary = frozenset(secondary_keys(source_dir or source_directory(PROJECT_ROOT)))
    if isinstance(path, Report):
        from .report_lock import option_tables
        return option_tables(path, secondary), "ready", None
    identity = str(path.resolve())
    with _CACHE_LOCK:
        try:
            stat = path.stat()
            cache_key = (identity, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            sheets = _read_cached(*cache_key, secondary)
            after = path.stat()
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != cache_key[1:]:
                _read_cached.cache_clear()
                raise OptionMixError("选配文件正在更新，请稍后重试。")
            _LAST_GOOD[identity] = sheets
            return sheets, "ready", None
        except (OSError, ValueError, KeyError, BadZipFile, OptionMixError) as error:
            if identity in _LAST_GOOD:
                return _LAST_GOOD[identity], "stale", f"选配源文件暂不可读取，展示上次有效结果：{error}"
            raise OptionMixError(f"无法读取锁单选配表：{error}") from error


def source_sheets(source_dir=None, *, workbook=None):
    """Parse the same source version as monthly locks before it is published."""
    path = workbook or order_workbook(source_dir or source_directory(PROJECT_ROOT))
    sheets, status, error = _source_rows(path, source_dir)
    if status != "ready":
        raise OptionMixError(error or "选配来源尚未稳定。")
    return sheets


def read_option_mix(source_dir=None, *, published_sheets=None, basis="near28"):
    """Return shares for the requested period and map summary source names."""
    if published_sheets is None:
        path = order_workbook(source_dir or source_directory(PROJECT_ROOT))
        sheets, status, error = _source_rows(path, source_dir)
    else:
        sheets, status, error = published_sheets, "ready", None
    rules = order_rules(subjects_from_sheets(sheets), all_years=True)
    sheets = {name: sheet for name, sheet in sheets.items() if name in rules["subjects"]}
    choices = {"near28": "近28天"}
    available = {key for sheet in sheets.values() for table in sheet.get("tables", {}).values()
                 for key in table["columns"]}
    for key in sorted(available, reverse=True):
        if ":" in key:
            choices[key] = key.split(":", 1)[1]
    grain = basis.split(":")[0] if ":" in basis else "day"
    interval = re.fullmatch(r"(?:month|day|week):([\dW-]+)\.\.([\dW-]+)", basis)
    window_days = WINDOW_DAYS
    window_weeks = None
    if interval:
        start, end = interval.groups()
        if start >= end or any(f"{grain}:{period}" not in choices for period in (start, end)):
            period_name = {"day": "日期", "week": "周次", "month": "月份"}[grain]
            raise OptionMixError(f"请选择有效的起止{period_name}。")
        if grain == "day":
            window_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        elif grain == "week":
            try:
                first, last = (date.fromisocalendar(int(p[:4]), int(p[-2:]), 1) for p in (start, end))
            except ValueError as exc:
                raise OptionMixError("请选择有效的起止周次。") from exc
            window_weeks = (last - first).days // 7 + 1
        label = f"{start} 至 {end}"
    elif basis not in choices:
        raise OptionMixError("当前已发布的选配数据没有该比例口径。")
    else:
        label = choices[basis]
    suffix = {"day": "by天", "month": "by月", "week": "by周"}[grain]
    selected = {}
    for name, sheet in sheets.items():
        if "tables" in sheet:
            table = sheet["tables"].get(grain)
            if table:
                selected[name] = _range_table(table, grain, start, end) if interval else _selected_table(table, basis, label)
        elif basis == "near28":
            selected[name] = sheet
    sheets = selected
    groups = rules["groups"]
    rows, missing_summaries, issues, unclassified_dimensions = [], [], [], set()
    source_coverage = []
    for summary in groups:
        chosen = sheets.get(summary)
        if chosen is None:
            missing_summaries.append({"generation": summary, "error": f"原始锁单选配表缺少该汇总代际自身的 {suffix} 比例。"})
        elif chosen["error"] or not any(row["share"] is not None for row in chosen["rows"]):
            missing_summaries.append({"generation": summary, "error": chosen["error"] or f"汇总代际{label}占比没有可读取数值。"})
    for generation, sheet in sheets.items():
        if sheet["error"]:
            issues.append({"generation": generation, "source_sheet": sheet["source_sheet"], "error": sheet["error"]})
            continue
        if generation in groups and any(item["generation"] == generation for item in missing_summaries):
            continue
        if sheet["latest_date"]:
            source_coverage.append((sheet["latest_date"], sheet["covered_days"]))
        brand = rules["subjects"][generation]["brand"]
        model = generation.removeprefix(brand).strip()
        for row in sheet["rows"]:
            dimension = row["dimension"]
            classified = True if dimension in VEHICLE_OPTION_DIMENSIONS else False if dimension in NON_VEHICLE_DIMENSIONS else None
            if classified is None:
                unclassified_dimensions.add(dimension)
            if row["source_error"]:
                issues.append({"generation": generation, "source_sheet": sheet["source_sheet"],
                               "source_cell": row["source_cell"], "dimension": dimension,
                               "option": row["option"], "error": row["source_error"]})
            rows.append({"generation": generation, "normalized_generation": normalize_generation(generation),
                         "source_generation": generation, "subject_id": rules["subjects"][generation]["id"],
                         "brand": brand, "model": model,
                         "source_sheet": sheet["source_sheet"], "latest_date": sheet["latest_date"],
                         "covered_days": sheet["covered_days"], "covered_weeks": sheet.get("covered_weeks"),
                         "is_vehicle_option": classified, **row})
    latest = max((day for day, _ in source_coverage), default=None)
    # A union of model dates could overstate coverage for every single model.
    # Keep per-row coverage authoritative and make the global badge conservative.
    covered_days = min((days for day, days in source_coverage if day == latest), default=0)
    return {"source_file": SOURCE_NAME, "status": status, "error": error, "basis": basis, "basis_label": label, "basis_choices": choices,
            "latest_date": latest, "covered_days": covered_days, "window_days": window_days,
            "window_weeks": window_weeks, "merge_groups": groups, "missing_summaries": missing_summaries,
            "unclassified_dimensions": sorted(unclassified_dimensions),
            "issues": issues, "rows": rows}
