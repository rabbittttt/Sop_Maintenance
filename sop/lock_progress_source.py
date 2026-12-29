"""Read daily model-level locks from one published lock/option workbook."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from .source_rules import normalize_generation
from .order_identity import compact_text, eligible
from .store import TZ


def _beijing(value):
    moment = datetime.fromisoformat(value)
    return moment.astimezone(TZ) if moment.tzinfo else moment.replace(tzinfo=TZ)


def lock_window(meta, recorded, first_seen=None):
    """The source day is still open. File times bound freshness, never the last order."""
    observed = recorded.date()
    for field in ("observation_date", "generated_at"):
        if meta.get(field):
            observed = min(observed, _beijing(meta[field]).date())
    files = meta.get("source_files") or []
    updated = None
    for source in files:
        if source.get("data_as_of"):
            observed = min(observed, _beijing(source["data_as_of"]).date())
        modified = source.get("modified_at")
        if modified:
            moment = _beijing(modified)
            observed = min(observed, moment.date())
            if len(files) == 1 and len(modified) >= 16 and moment <= recorded:
                updated = moment.isoformat(timespec="seconds")
        fingerprint = source.get("sha256")
        if first_seen is not None and fingerprint:
            # A copy can have a newer filesystem timestamp but identical contents.
            original_day, original_time = first_seen.setdefault(fingerprint, (observed, updated))
            observed = min(observed, original_day)
            if len(files) == 1:
                updated = original_time
    return observed, updated


def _observations(table, today):
    if not table or table.get("error"):
        return {}, "缺少可用的车型交车锁单日表"
    if "daily_locks" not in table:
        return {}, "此版日表未留存交车锁单总量"
    if table["daily_locks"] is None:
        return {}, "日表交车锁单数量总行重复"
    if not table["daily_locks"]:
        return {}, "日表缺少交车锁单数量总行或日期列"
    values = {}
    for key, quantity in table["daily_locks"].items():
        try:
            day = date.fromisoformat(key)
        except (ValueError, TypeError):
            continue
        if day > today:
            continue
        valid = (not isinstance(quantity, bool) and isinstance(quantity, (int, float))
                 and 0 <= quantity <= 10**12 and quantity == int(quantity))
        values[day] = int(quantity) if valid else None
    # The lock feed skips dates with no orders. Fill only inside this
    # published sheet, before matching contributors or replaying a vintage.
    # An explicit invalid cell remains unknown and an old feed stays stale.
    observed = [day for day, count in values.items() if count is not None]
    if observed and "subject_key" not in table:
        first, last = min(observed), max(observed)
        for offset in range(1, (last - first).days):
            values.setdefault(first + timedelta(days=offset), 0)
    # Today's column can bound a preceding gap but its own count is still open.
    values.pop(today, None)
    return values, "" if values else "日表暂无已结束日期"


def _target_locks(target, sources, tables):
    result = {"daily": {}, "covered_dates": set(), "sources": (), "reason": ""}
    key = compact_text if target.get("order_subject") else normalize_generation
    names = {key(name) for name in target.get("source_generations", ()) if name}
    if not names or any(name not in sources for name in names):
        result["reason"] = "缺少车型或成员代际的交车锁单日表"
        return result
    if target.get("level") != "summary" and len(names) > 1:
        result["reason"] = "车型关联多个代际，交车锁单口径不唯一"
        return result

    # Historical plans can have multiple contributors. Order subjects always
    # use their own sheet, including when reading an older published batch.
    result["sources"] = tuple(sorted(raw for name in names for raw in sources[name]))
    observations = []
    for raw in result["sources"]:
        values, reason = tables[raw]
        result["covered_dates"].update(values)
        observations.append(values)
        if reason:
            result["reason"] = reason
    if result["reason"]:
        return result
    for day in result["covered_dates"]:
        counts = [values.get(day) for values in observations]
        if None not in counts:
            result["daily"][day] = sum(counts)
    if not result["daily"]:
        result["reason"] = "没有各来源均完整的交车锁单日量"
    return result


def load_daily_locks(published_sheets, targets, today: date):
    """Read one vintage. The caller caps today at its observation date.

    covered_dates also includes blank or ambiguous days so a correction can
    supersede an older value without treating a missing observation as zero.
    """
    sources, primary = defaultdict(list), defaultdict(list)
    tables = {}
    for raw, sheet in (published_sheets or {}).items():
        sources[normalize_generation(raw)].append(raw)
        if eligible(raw):
            primary[compact_text(raw)].append(raw)
        tables[raw] = _observations(sheet.get("tables", {}).get("day"), today)
    return {key: _target_locks(target, primary if target.get("order_subject") else sources, tables)
            for key, target in targets.items()}


def trend_periods(sheets, generation, today):
    """Daily published model totals for installations without the order portal."""
    if not generation or len(generation) > 250:
        return {}
    name = normalize_generation(generation)
    selected = {key: value for key, value in sheets.items() if normalize_generation(key) == name}
    if not selected:
        return {}
    daily = load_daily_locks(selected, {"model": {"source_generations": [generation]}}, today)["model"]["daily"]
    result = {}
    for grain, pattern in (("day", "%Y-%m-%d"), ("week", "%GWK%V"), ("month", "%Y-%m")):
        values = defaultdict(int)
        for day in sorted(daily):
            values[day.strftime(pattern)] += daily[day]
        result[grain] = {"periods": list(values), "totals": list(values.values()), "series": []}
    return result
