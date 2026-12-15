"""Read daily model-level locks from one published lock/option workbook."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from .source_rules import normalize_generation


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
    if observed:
        first, last = min(observed), max(observed)
        for offset in range(1, (last - first).days):
            values.setdefault(first + timedelta(days=offset), 0)
    # Today's column can bound a preceding gap but its own count is still open.
    values.pop(today, None)
    return values, "" if values else "日表暂无已结束日期"


def _target_locks(target, sources, tables):
    result = {"daily": {}, "covered_dates": set(), "sources": (), "reason": ""}
    names = {normalize_generation(name) for name in target.get("source_generations", ()) if name}
    if not names or any(name not in sources for name in names):
        result["reason"] = "缺少车型或成员代际的交车锁单日表"
        return result
    if target.get("level") != "summary" and len(names) > 1:
        result["reason"] = "车型关联多个代际，交车锁单口径不唯一"
        return result

    # The model lock total adds distinct standard and BETA sheets. Summaries
    # use the configured members, never their own redundant summary sheet.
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
    sources = defaultdict(list)
    tables = {}
    for raw, sheet in (published_sheets or {}).items():
        sources[normalize_generation(raw)].append(raw)
        tables[raw] = _observations(sheet.get("tables", {}).get("day"), today)
    return {key: _target_locks(target, sources, tables) for key, target in targets.items()}
