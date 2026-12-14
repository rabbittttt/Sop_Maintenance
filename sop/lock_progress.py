"""Read-only month-end demand tracking from published model lock totals."""
from calendar import monthrange
from datetime import date, datetime, timedelta
import json

from .brand import brand_order_key
from .lock_progress_history import evaluate_history
from .lock_progress_plans import current_plans, current_scope, historical_plans
from .lock_progress_source import load_daily_locks
from .store import ValidationError, stamp


DAY = timedelta(days=1)


def _end(day):
    return day.replace(day=monthrange(day.year, day.month)[1])


def _sum_days(daily, end, length):
    values = [daily.get(end - DAY * i) for i in range(length)]
    return None if None in values else sum(values)


def progress_row(daily, start, today, plan):
    """Only a continuous prefix can establish month-to-date volume."""
    end = _end(start)
    through = min(today - DAY, end)
    latest = max((day for day in daily if day <= through), default=None)
    cutoff = start - DAY
    while cutoff < through and cutoff + DAY in daily:
        cutoff += DAY
    first_day = today == start
    complete = cutoff >= start
    reason = ""
    if first_day:
        reason = "本月尚无已结束的日期"
    elif not complete:
        reason = f"缺少 {start} 起的完整日量"
    elif cutoff < through and latest > cutoff:
        reason = f"{cutoff + DAY} 缺数，累计仅计至前一日"
    # Recent pace is still observable in a short rolling feed even if the
    # beginning of the month is missing. Never turn that slice into an MTD.
    pace_end = cutoff if complete else latest
    elapsed = cutoff.day if complete else 0
    total = _sum_days(daily, cutoff, elapsed) if complete else None
    if complete or first_day:
        remaining = (end - cutoff).days
    elif latest and latest >= start:
        remaining = (end - latest).days
    else:
        remaining = None
    gap = plan - total if total is not None and plan is not None else None
    needed = max(gap, 0) if gap is not None else None
    if first_day:
        needed = plan
    required = None
    if needed == 0:
        required = 0
    elif needed is not None and remaining:
        required = ((needed * 100 + remaining - 1) // remaining) / 100
    averages = {}
    projections = []
    for length in (7, 28):
        volume = _sum_days(daily, pace_end, length) if pace_end else None
        averages[length] = round(volume / length, 2) if volume is not None else None
        if volume is not None and remaining and (complete or (first_day and pace_end == through)):
            projections.append((total or 0) + round(volume * remaining / length))
    lag_from = cutoff if complete else latest
    return {
        "cutoff": cutoff.isoformat() if complete else None,
        "latest": latest.isoformat() if latest else None,
        "pace_end": pace_end.isoformat() if pace_end else None,
        "lag_days": (through - lag_from).days if lag_from else None,
        "reason": reason, "plan": plan, "locked": total, "gap": gap,
        "attainment": total / plan if plan and total is not None else None,
        "remaining_days": remaining, "required_daily": required,
        "avg7": averages[7], "avg28": averages[28],
        "projection": sorted(set(projections)),
    }


def _vintage(payload, recorded, first_seen):
    """An unchanged workbook reprocessed tomorrow cannot close today's partial column."""
    meta = payload.get("meta") or {}
    observed = min(recorded.date(), date.fromisoformat(meta.get("observation_date") or recorded.date().isoformat()))
    for source in meta.get("source_files", []):
        if source.get("modified_at"):
            observed = min(observed, date.fromisoformat(source["modified_at"][:10]))
        if source.get("sha256"):
            observed = min(observed, first_seen.setdefault(source["sha256"], observed))
    sheets = {}
    for name, sheet in payload.get("option_mix_sheets", {}).items():
        table = sheet.get("tables", {}).get("day", {})
        day = {key: table[key] for key in ("error", "daily_locks") if key in table}
        sheets[name] = {"tables": {"day": day}}
    return recorded, observed, sheets


def _merge(daily, part):
    for day in part["covered_dates"]:
        daily.pop(day, None)
    daily.update(part["daily"])


def _origins(daily, cutoff):
    remaining = (_end(cutoff) - cutoff).days
    if not remaining:
        return []
    starts = sorted({day.replace(day=1) for day in daily if day < cutoff.replace(day=1)})
    return [end - DAY * remaining for end in map(_end, starts)
            if end.day > remaining and _sum_days(daily, end, end.day) is not None]


def _vintage_series(parts, origins, now):
    # Daily reports exclude the open day. Replay at the same Beijing time on
    # the next day, using only versions published by then and dates <= origin.
    daily = {}
    result = {}
    index = 0
    for origin in origins:
        run_at = datetime.combine(origin + DAY, now.timetz())
        while index < len(parts) and parts[index][0] <= run_at:
            _merge(daily, parts[index][1])
            index += 1
        if _sum_days(daily, origin, origin.day) is not None:
            result[origin] = {day: amount for day, amount in daily.items() if day <= origin}
    return result


class LockProgress:
    """Keep only compact day rows from immutable versions, once per server."""
    def __init__(self, store):
        self.store = store
        self.last_id = 0
        self.versions = []
        self.first_seen = {}

    def _load_versions(self, now):
        rows = self.store.db.execute("""
            SELECT id, recorded_at,
                   CASE WHEN instr(payload, '"daily_locks"') THEN payload
                        ELSE json_object('meta', json_extract(payload, '$.meta')) END
            FROM sales_versions WHERE id > ? ORDER BY id
        """, (self.last_id,))
        for version_id, recorded_at, raw in rows:
            payload = json.loads(raw)
            recorded = datetime.fromisoformat(recorded_at)
            self.versions.append(_vintage(payload, recorded, self.first_seen))
            self.last_id = version_id
        return sorted((v for v in self.versions if v[0] <= now), key=lambda version: version[0])

    def attach(self, groups, today):
        """Freeze model-level evidence in the same payload as the batch."""
        start = date.fromisoformat(today[:7] + "-01")
        for month in (today[:7], (start - DAY).isoformat()[:7]):
            eligible = [g for g in groups if g["period"] == month and g["granularity"] == "month"
                        and not g["location"]]
            if not eligible:
                continue
            rows = {row["id"]: row for row in self.report(month)["rows"]}
            for group in eligible:
                row = rows.get(group["target_id"])
                if row:
                    group["plan_difficulty"] = row

    def report(self, month=""):
        with self.store.lock:
            now = datetime.fromisoformat(stamp(self.store.clock()))
            today = now.date()
            current = today.replace(day=1)
            previous_end = current - DAY
            choices = [d.isoformat()[:7] for d in (current, previous_end)]
            if month and month not in choices:
                raise ValidationError("锁单进度仅支持本月和上月月末。")
            month = month or choices[0]
            start = date.fromisoformat(month + "-01")
            targets = current_plans(self.store, month, current_scope(self.store))
            versions = self._load_versions(now)
            if start < current:
                final = historical_plans(self.store, {previous_end}, targets)
                for key, target in targets.items():
                    target["plan"] = final[key].get(previous_end)
                    target["plan_reason"] = "" if target["plan"] is not None else "缺少月末已录入的完整 SOP 计划"
        by_target = {key: [] for key in targets}
        for recorded, observed, sheets in versions:
            locks = load_daily_locks(sheets, targets, min(today, observed))
            for key, part in locks.items():
                by_target[key].append((recorded, part))
        rows = []
        histories = {}
        cutoffs = set()
        for key, target in targets.items():
            parts = by_target[key]
            latest = parts[-1][1] if parts else {}
            comparable = [(ts, p) for ts, p in parts if p["sources"] and p["sources"] == latest.get("sources")]
            daily = {}
            for _, part in comparable:
                _merge(daily, part)
            row = progress_row(daily, start, today, target["plan"])
            if not daily or latest.get("reason"):
                row["reason"] = latest.get("reason") or "缺少已发布的交车锁单日量"
            row.update(id=key, label=target["label"], plan_reason=target["plan_reason"], history=None)
            rows.append(row)
            if row["cutoff"] and row["remaining_days"] and start == current:
                cutoff = date.fromisoformat(row["cutoff"])
                origins = _origins(daily, cutoff)
                cutoffs.update(origins)
                histories[key] = (row, daily, cutoff, _vintage_series(comparable, origins, now))
        with self.store.lock:
            thresholds = historical_plans(self.store, cutoffs, targets)
        for key, (row, daily, cutoff, archives) in histories.items():
            row["history"] = evaluate_history(daily, cutoff, row["plan"],
                                               archived_plans=thresholds[key], archived_daily=archives)
        rows.sort(key=lambda row: (brand_order_key(targets[row["id"]]["brand"]), row["label"]))
        return {"month": month, "months": choices, "today": today.isoformat(),
                "through": min(today - DAY, _end(start)).isoformat(), "rows": rows}
