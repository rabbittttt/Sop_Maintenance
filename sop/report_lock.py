"""Project a published lock report directly into SOP's existing sales and option views."""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
import hashlib

from .order_reports import iter_series
from .order_identity import clean_text, eligible, subject_names, version_id
from .order_source import report_snapshot
from .option_mix import _share_display


def _table(series):
    grain = series["grain"]
    suffix = {"day": "天", "week": "周", "month": "月"}[grain]
    periods = [p for p in series["period"] if p["period_key"] != "total" and p["status"] != "inactive"]
    columns = {}
    for index, p in enumerate(periods):
        key = p["period_key"]
        column = "near28" if key == "last28" else f"{grain}:{key}"
        columns[column] = [index, f"{key} / item "]
    table = {"source_sheet": f"{series['name']}by{suffix}", "columns": columns, "rows": [],
             "latest_date": None, "covered_days": 0, "range_counts": grain in ("day", "month"),
             "subject_key": series["subject_key"], "scope": series["scope"], "brand": series["brand"],
             "member_keys": [m["member_key"] for m in series["member"]],
             "members": [m["name"] for m in series["member"]]}
    items = sorted(series["mix_item"], key=lambda item: item["item_no"])
    facts = {(r["period_no"], r["item_no"]): r for r in series["mix"]}
    if {item for _, item in facts}.difference(item["item_no"] for item in items):
        raise ValueError("锁单报表缺少对应的选配字典")
    for item in items:
        number = item["item_no"]
        dim = item["dimension"]
        values = [facts.get((p["period_no"], number), {}) for p in periods]
        counts = [v.get("quantity") for v in values]
        if item["role"] == "kpi" and dim == "交车锁单":
            if grain == "day":
                table["daily_locks"] = {p["period_key"]: value for p, value in zip(periods, counts)
                                        if p["period_key"] != "last28"}
            elif grain == "month":
                table["month_locks"] = counts
        if item["role"] != "option":
            continue
        shares = [v.get("share") for v in values]
        table["rows"].append({"dimension": dim, "option": item["label"], "counts": counts,
                              "shares": shares, "count_row": number, "share_row": number,
                              "displays": [_share_display(v, "0.00%") for v in shares],
                              "bases": [v.get("base_count") for v in values], "basis": item["basis"]})
    if grain == "day":
        # Preserve explicit unknowns. A missing or incomplete day is not a zero.
        table.setdefault("daily_locks", {})
        days = [date.fromisoformat(p["period_key"]) for p in periods
                if p["period_key"] != "last28" and p["status"] == "observed"]
        window = next((p for p in periods if p["period_key"] == "last28" and p["status"] == "observed"), None)
        if window:
            start = datetime.fromisoformat(window["start_at"]).date()
            end = (datetime.fromisoformat(window["end_at"]) - timedelta(seconds=1)).date()
            table.update(latest_date=end.isoformat(), covered_days=(end - start).days + 1)
        elif days:
            latest = max(days)
            table.update(latest_date=latest.isoformat(), covered_days=sum((latest - day).days < 28 for day in days))
    elif grain == "month":
        table["periods"] = periods
    return table


def option_tables(ref, secondary=()):
    sheets = {}
    with report_snapshot([ref]) as (db, current):
        for series in iter_series(db, current[ref.name]):
            if series["scope"] not in ("generation", "combined"):
                continue
            if not eligible(series["name"], secondary) or any(
                    not eligible(member["name"], secondary) for member in series["member"]):
                continue
            tables = sheets.setdefault(series["name"], {"tables": {}})["tables"]
            if series["grain"] in tables:
                raise ValueError("锁单报表存在重复代际或多个无法区分的期次")
            tables[series["grain"]] = _table(series)
    names = subject_names(sheets, secondary)
    selected = {}
    for raw, name in names.items():
        tables = selected.setdefault(name, {"tables": {}})["tables"]
        if tables.keys() & sheets[raw]["tables"].keys():
            raise ValueError(f"锁单报表存在重复代际和周期：{name}")
        tables.update(sheets[raw]["tables"])
    if not selected:
        raise ValueError("未找到车型代际的锁单数据")
    return selected


def _month_coverage(p, cutoff):
    first = date.fromisoformat(p["period_key"] + "-01")
    days = calendar.monthrange(first.year, first.month)[1]
    start = datetime.combine(first, datetime.min.time())
    end = start + timedelta(days=days)
    actual_end = min(datetime.fromisoformat(p["end_at"]), cutoff)
    complete = (p["status"] == "observed" and datetime.fromisoformat(p["start_at"]) == start
                and actual_end >= end)
    return {"complete": complete, "coverage_status": "complete" if complete else "partial",
            "expected_days": days, "known_days": days if complete else None,
            "as_of": (actual_end - timedelta(seconds=1)).date().isoformat() if complete else None}


def lock_data(ref, sheets, observation, basis):
    from .data import SHANGHAI, VERSION_METRICS, _build_lock_data, _product

    cutoff = datetime.fromisoformat(ref.data_as_of)
    through = (cutoff - timedelta(seconds=1)).date().isoformat()
    products, sales, models, sources = [], [], [], []
    last_month = observation.strftime("%Y-%m")
    monthly = {name: info["tables"]["month"] for name, info in sheets.items() if "month" in info["tables"]}
    seen = set()
    for name, table in monthly.items():
        product = _product(name, "", table["brand"])
        source_id = "src_" + hashlib.sha256((ref.name + "|" + table["source_sheet"]).encode()).hexdigest()[:12]
        sources.append({"id": source_id, "file": ref.name, "sheet": table["source_sheet"],
                        "range": table["subject_key"], "revision": ref.revision, "metric": "delivery_reference"})
        months = {}
        for i, p in enumerate(table["periods"]):
            month = p["period_key"]
            if month > last_month:
                continue
            months[i] = {"source_id": source_id, "month": month, **_month_coverage(p, cutoff)}
            if "month_locks" in table:
                models.append({**months[i], "subject_id": product["id"], "brand": product["brand"], "model": product["model"],
                               "generation": name, "model_year": product["version"], "metric": "locked_orders",
                               "value": table["month_locks"][i], "grain": "model_generation",
                               "source_cell": f"{month} / 交车锁单", "is_allocated": False})
        for item in table["rows"]:
            if item["dimension"] != "版本":
                continue
            label = clean_text(item["option"])
            pid = version_id(name, label)
            if not label or pid in seen:
                raise ValueError(f"锁单报表版本为空或重复：{name} {label}")
            seen.add(pid)
            products.append({"id": pid, "subject_id": product["id"], "brand": product["brand"], "model": product["model"],
                             "version": label, "source_version": f"{product['version']} · {label}",
                             "model_year": product["version"], "configuration": label,
                             "generation": name, "name": f"{name} {label}", "source_backed": True})
            for i, month in months.items():
                value = item["counts"][i]
                if value is not None:
                    sales.append({**month, "product_id": pid, "metric": "delivery_reference", "value": value,
                                  "source_row": None, "source_cell": f"{month['month']} / 版本 / {label}"})
    if not products:
        raise ValueError("锁单选配月报缺少版本目录，保留上次结果")
    latest = max((r["month"] for r in sales), default=None)
    meta = {"generated_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
            "observation_date": observation.isoformat(), "data_through": latest, "latest_month": latest,
            "data_through_label": through, "exact_cutoff_date": through,
            "data_as_of": ref.data_as_of, "metrics": VERSION_METRICS, "quality": [], "reconciliation": [],
            "source_files": [{"name": ref.name, "modified_at": ref.saved_at, "revision": ref.revision,
                              "data_as_of": ref.data_as_of}], "unit": "单", "product_grain": "年款内具体配置版本",
            "brands": sorted({product["brand"] for product in products})}
    version_data = {"meta": meta, "products": products, "sales": sales, "sources": sources}
    result = _build_lock_data(version_data, models, basis)
    result["meta"]["metric_coverage"]["locked_orders"].update(exact_cutoff_date=through,
                                                               cutoff_status="来源报表业务截止时间")
    result["meta"]["notes"][-1] = f"来源报表业务截止上界为 {ref.data_as_of}，各月按实际覆盖区间判断完整性。"
    result["version_reference"]["reconciliation"] = result["meta"]["reconciliation"]
    result["option_mix_sheets"] = sheets
    return result
