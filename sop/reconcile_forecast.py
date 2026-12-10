"""Find the last report actually published before each completed forecast month."""
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
import json

from .reconcile_engine import _metric_value
from .store import TZ


def frozen_forecasts(db, months, current_month):
    months = sorted(month for month in months if month < current_month)
    if not months:
        return {}
    publications = []
    for week, created in db.execute("SELECT week_of,created_at FROM reconcile_weekly_results"):
        when = datetime.fromisoformat(created)
        local = when.astimezone(TZ) if when.tzinfo else when.replace(tzinfo=TZ)
        publications.append((local, week, created))
    publications.sort()
    times = [entry[0] for entry in publications]
    by_report = defaultdict(list)
    for month in months:
        cutoff = datetime.fromisoformat(month + "-01").replace(tzinfo=TZ)
        index = bisect_left(times, cutoff) - 1
        if index >= 0:
            by_report[publications[index]].append(month)

    result = {}
    for (_, week, created), periods in by_report.items():
        payload, = db.execute("SELECT payload FROM reconcile_weekly_results WHERE week_of=?", (week,)).fetchone()
        report = json.loads(payload)
        # Previously frozen reports did not store a coverage signature. Recover
        # it from their own confirmed evidence, including detail batch identities.
        records = {r["id"]: r for r in report["records"] if r.get("status") == "confirmed"}
        for month in periods:
            result[month] = {"week_of": week, "created_at": created, "inputs": {}}
        for group in report["result"]["groups"]:
            month = group["period"]
            if month not in periods or group["granularity"] != "month":
                continue
            for metric in ("demand_plan", "rep_forecast"):
                value = group["values"].get(metric)
                version = group.get("time_slices", {}).get(metric)
                ids = version["record_ids"] if version is not None else group["record_ids"].get(metric, [])
                if value is None or not ids or any(id_ not in records for id_ in ids):
                    continue
                evidence = [records[id_] for id_ in ids]
                amount, scope = _metric_value(evidence, metric, lambda *_: None,
                    corroborate=version is not None and any(r.get("as_of") for r in evidence))
                if scope is not None and amount == value:
                    result[month]["inputs"][group["target_id"], group["location"], metric] = (amount, scope)
    return result
