"""Read-only month-end demand tracking from published model lock totals."""
from calendar import monthrange
from datetime import date, datetime, timedelta
import json

from .brand import brand_order_key
from .lock_progress_history import evaluate_history
from .lock_progress_plans import current_plans, current_scope, historical_plans
from .lock_progress_source import load_daily_locks, lock_window
from .reconcile_committee import latest_committee_plans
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


def _daily_sheets(payload):
    sheets = {}
    for name, sheet in payload.get("option_mix_sheets", {}).items():
        table = sheet.get("tables", {}).get("day", {})
        day = {key: table[key] for key in ("error", "daily_locks") if key in table}
        sheets[name] = {"tables": {"day": day}}
    return sheets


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

    def sync_versions(self, stop=None):
        """Preload one immutable version at a time without holding the store during decoding."""
        decoder = json.JSONDecoder()
        previous_tail = None
        prefix = '{"meta":'
        while True:
            with self.store.lock:
                if stop is not None and stop.is_set():
                    return
                row = self.store.db.execute("""
                    SELECT id, recorded_at, payload
                    FROM sales_versions WHERE id > ? ORDER BY id LIMIT 1
                """, (self.last_id,)).fetchone()
            if row is None:
                return
            version_id, recorded_at, raw = row
            # record_sales writes sorted JSON. Repeated imports often only change meta.
            # Compare the entire remainder, never just the source date or filename.
            if raw.startswith(prefix + "{"):
                meta, end = decoder.raw_decode(raw, len(prefix))
                tail = raw[end:]
                if tail != previous_tail:
                    sheets = _daily_sheets(json.loads(raw)) if '"daily_locks"' in tail else {}
                    previous_tail = tail
            else:
                payload = json.loads(raw)
                meta = payload.get("meta")
                sheets = _daily_sheets(payload) if '"daily_locks"' in raw else {}
                previous_tail = None
            recorded = datetime.fromisoformat(recorded_at)
            with self.store.lock:
                if version_id <= self.last_id:
                    # A foreground report has already consumed this version.
                    return
                observed, updated = lock_window(meta or {}, recorded, self.first_seen)
                self.versions.append((recorded, observed, sheets, updated))
                self.last_id = version_id

    def monthly_window(self, meta, recorded):
        # Apply the same unchanged-file guard to the calendar month and day sheets.
        with self.store.lock:
            self.sync_versions()
            return lock_window(meta, recorded, self.first_seen)

    def _load_versions(self, now):
        self.sync_versions()
        return sorted((v for v in self.versions if v[0] <= now), key=lambda version: version[0])

    @staticmethod
    def _series(versions, targets, today):
        """Merge each published daily series once, even for a multi-year table."""
        by_target = {key: [] for key in targets}
        previous_sheets = None
        previous_day = None
        for recorded, observed, sheets, updated in versions:
            day = min(today, observed)
            if sheets is not previous_sheets or day != previous_day:
                daily_locks = load_daily_locks(sheets, targets, day)
                previous_sheets, previous_day = sheets, day
            for key, part in daily_locks.items():
                by_target[key].append((recorded, {**part, "updated_at": updated}))
        for key, parts in by_target.items():
            latest = parts[-1][1] if parts else {}
            comparable = [(ts, p) for ts, p in parts if p["sources"] and p["sources"] == latest.get("sources")]
            daily = {}
            for _, part in comparable:
                _merge(daily, part)
            yield key, (daily, comparable, latest.get("reason"))

    def _evaluate_histories(self, histories, targets):
        # The target at each replay date must exclude later plan revisions.
        cutoffs = {day for _, _, _, origins, _ in histories.values() for day in origins}
        with self.store.lock:
            thresholds = historical_plans(self.store, cutoffs, targets)
        for key, (row, daily, cutoff, _, archives) in histories.items():
            row["history"] = evaluate_history(daily, cutoff, row["plan"],
                                              archived_plans=thresholds[key], archived_daily=archives)

    def attach(self, groups, today, attainment, monthly_updated_at=None):
        """Compare locks with the latest formal SOP and separately with frozen forecasts."""
        eligible = [g for g in groups if "opening" in g and not g["location"] and
                    (attainment.get((g["target_id"], g["period"]), {}).get("plan") is not None or
                     g["opening"]["values"] or any(g["record_ids"].get(k) for k in
                     ("sop_plan", "locked_orders", "rep_forecast", "demand_plan")))]
        if not eligible:
            return
        with self.store.lock:
            now = datetime.fromisoformat(stamp(self.store.clock()))
            scope = current_scope(self.store)
            targets = {}
            for period in {g["period"] for g in eligible}:
                targets.update(current_plans(self.store, period, scope, include_inactive=True))
            versions = self._load_versions(now)
        day = date.fromisoformat(today)
        series = dict(self._series(versions, targets, day))
        histories = {}
        for group in eligible:
            key, period, basis = group["target_id"], group["period"], group["opening"]
            start = date.fromisoformat(period + "-01")
            end = _end(start)
            source = attainment.get((key, period), {})
            plan = source.get("plan")
            daily, comparable, error = series.get(key, ({}, [], "未留存版本级日量"))
            actual = group.get("alert_inputs", {}).get("locked_orders")
            conflict = "locked_orders" in group["conflicts"]
            monthly = False
            if period < today[:7]:
                # A partial month cannot become final simply because the calendar rolled over.
                monthly = (actual and actual["scope"] == ["total"] and not group.get("unknown_lock_cutoff")
                           and all(not d or d >= end.isoformat() for d in actual["dates"]))
                locked = actual["quantity"] if monthly else _sum_days(daily, end, end.day)
                if conflict:
                    locked = None
                gap = plan - locked if plan is not None and locked is not None else None
                row = {"plan": plan, "locked": locked, "gap": gap, "remaining_days": 0,
                       "attainment": locked / plan if plan and locked is not None else None,
                       "cutoff": end.isoformat() if locked is not None else None,
                       "reason": "" if locked is not None else "月末锁单未确认",
                       "lock_source": "月结交车锁单" if monthly else "完整日量汇总" if locked is not None else ""}
            else:
                row = progress_row(daily, start, day, plan)
                row["lock_source"] = "月初至完整截至日累计"
                if not daily or error:
                    row["reason"] = error or "缺少已发布的交车锁单日量"
                if row["cutoff"] and row["remaining_days"]:
                    cutoff = date.fromisoformat(row["cutoff"])
                    origins = _origins(daily, cutoff)
                    histories[key] = (row, daily, cutoff, origins, _vintage_series(comparable, origins, now))
            if row["cutoff"]:
                if monthly:
                    if any(rid.startswith("baseline:") for rid in actual["record_ids"]):
                        row["lock_file_updated_at"] = monthly_updated_at
                else:
                    last_day = date.fromisoformat(row["cutoff"])
                    row["lock_file_updated_at"] = next((part["updated_at"] for _, part in reversed(comparable)
                                                       if last_day in part["daily"]), None)
            reason = "入库修正前未留存 SOP 计划" if source.get("before_receipt") else "缺少 SOP 计划量"
            row.update(id=key, label=group["model"], plan_as_of=source.get("plan_as_of"),
                       before_receipt=bool(source.get("before_receipt")), plan_reason=reason if plan is None else "")
            if source.get("plan_source") == "committee":
                row.update(plan_source="committee", plan_decision_id=source.get("plan_decision_id"),
                           plan_committee_label=source.get("plan_committee_label"))
            group["plan_difficulty"] = row
            for formula, metric in (("official_forecast_bias", "demand_plan"), ("rep_forecast_bias", "rep_forecast")):
                forecast = basis["values"].get(metric)
                group["forecast_basis"][formula] = {"cutoff": basis["cutoff"], "forecast": forecast,
                                                     "locked_orders": row["locked"]}
                if period < today[:7] and forecast is not None and row["locked"] is not None:
                    group["calculated"][formula] = forecast - row["locked"]
        self._evaluate_histories(histories, targets)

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
            if self.store.db.execute("PRAGMA query_only").fetchone()[0] == 0:
                self.store.record_sales()
            targets = current_plans(self.store, month, current_scope(self.store))
            versions = self._load_versions(now)
            if start < current:
                final = historical_plans(self.store, {previous_end}, targets)
                missing_targets = [target for key, target in targets.items() if final[key].get(previous_end) is None]
                fallback = (latest_committee_plans(
                    self.store, missing_targets, [month], stamp(now), cutoffs={month: previous_end.isoformat()})
                    if missing_targets else {})
                for key, target in targets.items():
                    target["plan"] = final[key].get(previous_end)
                    if target["plan"] is None and (key, month) in fallback:
                        decision = fallback[key, month]
                        target.update(
                            plan=decision["plan"],
                            plan_as_of=decision["meeting_date"],
                            plan_source="committee",
                            plan_decision_id=decision["decision_id"],
                            plan_committee_label=decision["label"],
                        )
                    target["plan_reason"] = "" if target["plan"] is not None else "缺少月末已录入的完整 SOP 计划"
        rows = []
        histories = {}
        for key, (daily, comparable, error) in self._series(versions, targets, today):
            target = targets[key]
            row = progress_row(daily, start, today, target["plan"])
            if not daily or error:
                row["reason"] = error or "缺少已发布的交车锁单日量"
            row.update(id=key, label=target["label"], plan_reason=target["plan_reason"], history=None)
            if target.get("plan_source") == "committee":
                row.update(
                    plan_as_of=target["plan_as_of"],
                    plan_source="committee",
                    plan_decision_id=target["plan_decision_id"],
                    plan_committee_label=target["plan_committee_label"],
                )
            rows.append(row)
            if row["cutoff"] and row["remaining_days"] and start == current:
                cutoff = date.fromisoformat(row["cutoff"])
                origins = _origins(daily, cutoff)
                histories[key] = (row, daily, cutoff, origins, _vintage_series(comparable, origins, now))
        self._evaluate_histories(histories, targets)
        rows.sort(key=lambda row: (brand_order_key(targets[row["id"]]["brand"]), row["label"]))
        return {"month": month, "months": choices, "today": today.isoformat(),
                "through": min(today - DAY, _end(start)).isoformat(), "rows": rows}
