"""Read the exact Beijing midnight snapshot for each demand comparison."""
from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timedelta
import json

from .reconcile_baseline import capture_baseline
from .reconcile_engine import _metric_value
from .store import TZ, stamp


def month_openings(store, targets, current, *, only=None):
    """Automatic snapshots exclude events at 00:00. Never substitute a nearby
    weekly report, a manual snapshot or a subsequently edited plan.
    """
    known_targets = {t["id"] for t in targets}
    reports = {}
    for snapshot_id, business_day, cutoff in store.db.execute("""
            SELECT id,business_date,cutoff_at FROM snapshots
            WHERE kind IN ('daily','sunday') AND auto_key IS NOT NULL
              AND substr(cutoff_at,9,2)='01' AND substr(cutoff_at,1,7)<=?
            ORDER BY cutoff_at""", (current,)):
        period = cutoff[:7]
        if only and period != only:
            continue
        start = date.fromisoformat(period + "-01")
        if (business_day != (start - timedelta(days=1)).isoformat()
                or stamp(datetime.fromisoformat(cutoff)) != stamp(datetime.combine(start, datetime.min.time(), TZ))):
            continue
        frozen = capture_baseline(store, period, period, snapshot_id, opening=True)
        report = {"snapshot_id": snapshot_id, "targets": {}}
        reports[period] = report
        old = {t["id"]: t for t in frozen["targets"]}
        pid_to_target = {pid: t for t in targets for pid in t.get("product_ids", [])}
        # Map renamed/moved non-summary targets back to their current target ID
        # only when the product ID match is strictly one-to-one.
        candidates = defaultdict(set)
        for old_id, before in old.items():
            if old_id in known_targets:
                continue
            matched = {pid_to_target[pid]["id"] for pid in before.get("product_ids", [])
                       if pid in pid_to_target and pid_to_target[pid]["level"] == before["level"]}
            if len(matched) == 1:
                candidates[next(iter(matched))].add(old_id)
        remap = {next(iter(old_ids)): new_id for new_id, old_ids in candidates.items() if len(old_ids) == 1}
        for record in frozen["records"]:
            raw_key = record["target_id"]
            key = remap.get(raw_key, raw_key)
            before = old[raw_key]
            if key not in known_targets:
                targets.append(before)
                known_targets.add(key)
            line = report["targets"].setdefault(key, {"model": before["label"], "values": {}, "missing": {}})
            metric = record["metric"]
            # Model totals belong to the frozen catalog, even if versions change later.
            if record.get("partial"):
                line["missing"][metric] = "冻结明细不完整"
            elif (record.get("as_of") or "") >= start.isoformat():
                line["missing"][metric] = "晚于冻结时点"
            else:
                line["values"][metric] = record["quantity"]
    return reports


def opening_for(reports, period, target, location):
    report = reports.get(period)
    cutoff = (date.fromisoformat(period + "-01") - timedelta(days=1)).isoformat() + " 24:00"
    basis = {"cutoff": cutoff, "snapshot_id": report and report["snapshot_id"], "values": {}, "missing": {}}
    if location:
        basis["reason"] = "冻结量未分库区"
    elif report is None:
        basis["reason"] = "缺少月初快照"
    elif target in report["targets"]:
        basis.update(report["targets"][target])
    return basis


def isolate_receipt_corrections(records, openings, committee_plans=None, *, targets=None, attainment=None,
                                current_month=None):
    """Never compare a corrected receipt (including a rolled-up one) as a plan."""
    emitted_sop = set()
    for record in records:
        if not record.get("corrected_plan"):
            if record.get("metric") == "sop_plan":
                emitted_sop.add((record["target_id"], record["period"]))
            yield record
            continue
        opening = opening_for(openings, record["period"], record["target_id"], "")
        plan = opening["values"].get("sop_plan")
        if plan is not None:
            emitted_sop.add((record["target_id"], record["period"]))
            yield {**record, "quantity": plan, "partial": False, "as_of": opening["cutoff"][:10],
                   "source_ref": f"SOP 冻结计划 / {opening['cutoff']} / 自动快照 #{opening['snapshot_id']}"}
            continue
        decision = (committee_plans or {}).get((record["target_id"], record["period"]))
        if decision is not None:
            emitted_sop.add((record["target_id"], record["period"]))
            yield {**record, "quantity": decision["plan"], "partial": False, "as_of": decision["meeting_date"],
                   "committee_plan": True,
                   "source_ref": f"计委决策 / {decision['label']} / {decision['meeting_date']} / 结论 #{decision['decision_id']}"}
    if not committee_plans:
        return
    target_map = {t["id"]: t for t in (targets or [])}
    for (target_id, period), decision in committee_plans.items():
        if current_month and period >= current_month:
            continue
        if (target_id, period) not in emitted_sop and target_id in target_map:
            opening = opening_for(openings, period, target_id, "")
            if opening["values"].get("sop_plan") is None:
                emitted_sop.add((target_id, period))
                yield {
                    "id": f"baseline:{target_id}:{period}:sop_plan", "source_id": "baseline",
                    "source_ref": f"计委决策 / {decision['label']} / {decision['meeting_date']} / 结论 #{decision['decision_id']}",
                    "original_text": "", "target_id": target_id, "model": target_map[target_id]["label"],
                    "period": period, "granularity": "month", "metric": "sop_plan",
                    "quantity": decision["plan"], "location": "", "batch": "", "scope": "total",
                    "status": "confirmed", "baseline": True, "partial": False, "committee_plan": True,
                    "as_of": decision["meeting_date"],
                }
        if attainment is not None:
            existing = attainment.get((target_id, period))
            if existing is None or existing.get("plan") is None:
                attainment[target_id, period] = {
                    "plan": decision["plan"], "plan_as_of": decision["meeting_date"], "before_receipt": False,
                    "plan_source": "committee", "plan_decision_id": decision["decision_id"],
                    "plan_committee_label": decision["label"],
                }


def frozen_forecasts(db, months, current_month):
    """Keep legacy rounds on their original weekly comparison basis."""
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
