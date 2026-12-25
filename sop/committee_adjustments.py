"""Read-only comparison of frozen committee plans against confirmed monthly receipts."""
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache
import json

from .committee import _model_groups, decision_brand, level_label, mark_supplemented_blanks, model_mapping
from .plan_scope import effective_products, plan_total
from .receipt_actuals import actuals, confirmed_quantity
from .reconcile_baseline import _restore_legacy_receipts
from .reconcile_committee import _frozen_values
from . import dated_plans, correction_ledger
from .snapshot_plans import snapshot_catalog
from .source_rules import MergeRuleError, _generations, normalize_generation
from .store import TZ, stamp


def _scope(products):
    """Identify the generations covered by a model when its plan was confirmed."""
    parent = next((p for p in products if p.get("summary_generation")), None)
    if parent:
        members = parent.get("member_generations", [])
        return "summary", tuple(sorted({normalize_generation(g) for g in members}))
    scope = "member" if any(p.get("parent_generation") for p in products) else "model"
    names = {normalize_generation(g) for p in products for g in _generations(p)}
    if not names and products:
        names.add(normalize_generation(products[0]["brand"] + " " + products[0]["model"]))
    return scope, tuple(names) if len(names) == 1 else ()


class _FrozenPlans:
    def __init__(self, catalog, plans):
        self.models = _model_groups(catalog)
        self.products = {p["id"]: p for group in self.models.values() for p in group}
        self.plans = {(row["product_id"], row["month"]): row for row in plans}

    def quantity(self, key, month, *, snapshot=False, published=None):
        products = self.models.get(key, [])
        if not products:
            return None, "缺少冻结车型"
        ids = {p["id"] for p in products}
        ids.update(pid for p in products for pid in p.get("summary_member_product_ids", []))
        contributors = [self.products[pid] for pid in ids if pid in self.products]
        if snapshot:
            published = plan_total(contributors, month, self.plans)
        if published is None:
            return None, "缺少冻结量"
        for p in effective_products(contributors, month, self.plans):
            row = self.plans.get((p["id"], month), {})
            if row.get("actual_receipt") is not None or row.get("reason") == "按实际入库量修正":
                return None, "历史计划已按入库量修正"
            if row.get("partial"):
                return None, "冻结计划不完整"
        checked, _ = _frozen_values(products, self.products, self.plans, month, published)
        return (checked, "") if checked is not None else (None, "冻结计划不完整或口径不符")


def _ledger(store, cutoff):
    # Both a decision and its date correction must have existed at the read cutoff.
    decisions = store.db.execute("""
        SELECT d.id,d.period,d.level,d.meeting_no,d.scope,d.brands,d.model_keys,d.recorded_at,d.payload,
               h.meeting_date,h.recorded_at AS dated_at,d.operation_id LIKE 'history:%' AS is_backfill
        FROM committee_decisions d LEFT JOIN committee_meeting_dates h ON h.id=(
            SELECT MAX(id) FROM committee_meeting_dates WHERE decision_id=d.id AND recorded_at<=?)
        WHERE d.recorded_at<=? ORDER BY d.id""", (cutoff, cutoff))
    amounts = defaultdict(list)
    for row in store.db.execute("SELECT decision_id,model_key,month,sop FROM committee_amounts"):
        amounts[row["decision_id"]].append(row)
    ledger = []
    for original in decisions:
        row = dict(original)
        row["payload"], values = correction_ledger.revised_values(
            store.db, row["id"], cutoff, row["payload"], amounts[row["id"]])
        if values:
            ledger.append((row, values))
    return ledger


def _collect(store, ledger, catalog_by_id=None):
    series = defaultdict(lambda: defaultdict(list))
    dates = defaultdict(set)
    pending = {}
    for decision, amounts in ledger:
        brand = decision_brand(decision["level"], decision["scope"], decision["brands"], decision["model_keys"])
        batch = (decision["period"], decision["level"], decision["meeting_no"], brand)
        day = decision["meeting_date"]
        if day:
            dates[batch].add(day)
        payload = json.loads(decision["payload"])
        plans = payload["plans"]
        # Older decision payloads predate the receipt flag. Only consult correction
        # events already recorded when this particular decision was frozen.
        legacy = [p["month"] for p in plans if "actual_receipt" not in p
                  and p["month"] < decision["recorded_at"][:7]]
        if legacy:
            with store.lock:
                _restore_legacy_receipts(store, plans, min(legacy), max(legacy), decision["recorded_at"], None)
        frozen = _FrozenPlans(payload, plans)
        resolved = model_mapping(frozen.models, catalog_by_id) if catalog_by_id else {}
        for amount in amounts:
            raw_key, month = amount["model_key"], amount["month"]
            key = resolved.get(raw_key, raw_key)
            scope, generations = _scope(frozen.models.get(raw_key, []))
            plan, issue = frozen.quantity(raw_key, month, published=amount["sop"])
            record = {"id": decision["id"], "recorded_at": decision["recorded_at"],
                      "dated_at": decision["dated_at"], "day": day, "plan": plan,
                      "issue": issue, "generations": generations}
            mark_supplemented_blanks(pending, (batch, key, month, scope), record,
                                     amount["sop"], decision["is_backfill"])
            series[key, month, scope][batch].append(record)
    for batches in series.values():
        for records in batches.values():
            records[:] = [r for r in records if not r.get("supplemented")]
    return series, dates


def _meeting(batch, records, days, month):
    period, level, number, brand = batch
    label = f"{period} · {level_label(level, brand)} · 第 {number} 次"
    reasons = sorted({r["issue"] for r in records if r["issue"]})
    values = {r["plan"] for r in records}
    if len(values) > 1:
        reasons.append("同场确认量冲突")
    if len(days) > 1:
        reasons.append("同场决议日期冲突")
    if any(not r["day"] for r in records):
        reasons.append("缺少实际决议日期")
    day = next(iter(days)) if len(days) == 1 and all(r["day"] for r in records) else None
    if day and day[:7] > month:
        reasons.append("决议晚于目标月")
    late = day and any(max(r["recorded_at"], r["dated_at"] or "")[:10] > day for r in records)
    return {"label": label, "day": day, "records": records, "period": period, "level": level, "meeting_no": number,
            "brand": brand, "plan": next(iter(values)) if len(values) == 1 else None,
            "issue": "、".join(reasons), "flags": ["补录"] if late else []}


def _baseline(store, day, cutoff):
    # Meetings have day precision. A same-day manual snapshot could be post-meeting.
    # A prior business day's automatic 24:00 freeze excludes midnight writes.
    with store.lock:
        row = store.db.execute("""
            SELECT id, kind, business_date, cutoff_at, created_at, payload FROM snapshots
            WHERE kind!='backfill' AND business_date < ? AND created_at <= ? AND substr(created_at,1,10) <= ?
            ORDER BY cutoff_at DESC, id DESC LIMIT 1""", (day, cutoff, day)).fetchone()
        if not row:
            return None, None
        payload = json.loads(row["payload"])
        dated_plans.project(store.db, dict(row), payload, cutoff=cutoff)
    try:
        frozen = _FrozenPlans(snapshot_catalog(payload), payload["plans"])
    except MergeRuleError:
        return None, None
    return row, frozen


def _start(snapshot, key, month, identity, catalog_by_id=None):
    row, frozen = snapshot
    if not row:
        return None
    target_key = key
    if target_key not in frozen.models and catalog_by_id:
        resolved = model_mapping(frozen.models, catalog_by_id)
        matches = [old for old, mapped in resolved.items() if mapped == key]
        if len(matches) == 1:
            target_key = matches[0]
    if _scope(frozen.models.get(target_key, [])) != identity:
        return None
    value, issue = frozen.quantity(target_key, month, snapshot=True)
    if issue:
        return None
    return {"label": f"会前快照 #{row['id']}", "day": row["business_date"], "records": [],
            "plan": value, "issue": "", "flags": ["会前基准"], "cutoff_at": row["cutoff_at"],
            "created_at": row["created_at"]}


def _historical_starts(store, cutoff, catalog_by_id=None):
    """Index only supplied model/month cells. Never pretend they existed on the meeting day."""
    starts = defaultdict(list)
    with store.lock:
        rows = store.db.execute("""SELECT id,business_date,cutoff_at,created_at,payload FROM snapshots
            WHERE kind='backfill' AND created_at<=? ORDER BY business_date DESC, id DESC""", (cutoff,))
        for row in rows:
            payload = json.loads(row["payload"])
            groups = _model_groups(payload)
            resolved = model_mapping(groups, catalog_by_id) if catalog_by_id else {}
            by_id = {p["id"]: key for key, products in groups.items() for p in products}
            for plan in payload["plans"]:
                raw_key = by_id[plan["product_id"]]
                key = resolved.get(raw_key, raw_key)
                starts[key, plan["month"], _scope(groups[raw_key])].append({
                    "label": f"会前补录 #{row['id']}", "day": row["business_date"], "records": [],
                    "plan": plan["sop"], "issue": "", "flags": ["会前基准", "补录"],
                    "cutoff_at": row["cutoff_at"], "created_at": row["created_at"]})
    return starts


def _receipt_index(store, cutoff):
    # Avoid read_sales(), which synchronizes the catalog on read.
    sales = store._catalog_sales(store._read_source_sales())
    groups = _model_groups(sales)
    catalog_by_id = {p["id"]: key for key, products in groups.items() for p in products}
    scopes = {key: _scope(products) for key, products in groups.items()}
    receipts = actuals(store, sales)

    def lookup(key, month, scope, identity):
        if month >= cutoff[:7]:
            return None, "业务月份尚未结束"
        if not identity or scopes.get(key) != (scope, identity):
            return None, "入库车型口径不明或已变化"
        record = receipts.get((key, month))
        if not record or record["quantity"] is None:
            return None, "实际入库量缺失或不完整"
        quantity = confirmed_quantity(record)
        if quantity is None:
            return None, "入库待确认"
        return quantity, "已结算"

    return lookup, catalog_by_id


def _timeline(key, month, scope, batches, dates, lookup, baseline):
    meetings = [_meeting(batch, records, dates[batch], month) for batch, records in batches.items()]
    meetings.sort(key=lambda item: item["day"] or "")
    frequencies = Counter(item["day"] for item in meetings)
    generations = {r["generations"] for records in batches.values() for r in records}
    identity = next(iter(generations)) if len(generations) == 1 else ()
    receipt, status = lookup(key, month, scope, identity)
    result = {"model_key": key, "month": month, "scope": scope, "status": status, "receipt": receipt,
              "initial": None, "final": None, "net": None, "steps": [], "issues": [],
              "counts": dict.fromkeys(("up", "down", "reversal", "returned", "unchanged"), 0)}
    previous = None
    if meetings[0]["day"] and not meetings[0]["issue"] and frequencies[meetings[0]["day"]] == 1:
        previous = baseline(meetings[0]["day"], key, month, (scope, identity))
        if previous:
            result["steps"].append(previous)
    seen = set()
    direction = 0
    for meeting in meetings:
        day = meeting["day"]
        if day:
            meeting["lead_days"] = (date.fromisoformat(month + "-01") - date.fromisoformat(day)).days
            if frequencies[day] > 1:
                meeting["issue"] = "、".join(filter(None, (meeting["issue"], "同日会议顺序不明")))
        if meeting["issue"]:
            result["issues"].append(meeting)
            previous = None
            seen.clear()
            direction = 0
            continue
        value = meeting["plan"]
        if not previous or None in frequencies:
            # An undated meeting cannot be placed on either side of a dated observation.
            meeting["issue"] = "决议时间不全，前值不明" if None in frequencies else "缺少可核实前值，仅作起点"
        else:
            before = previous["plan"]
            delta = value - before
            meeting.update(before=before, delta=delta)
            counts = result["counts"]
            if delta:
                counts["up" if delta > 0 else "down"] += 1
                if direction * delta < 0:
                    counts["reversal"] += 1
                    meeting["flags"].append("方向反复")
                if value in seen:
                    counts["returned"] += 1
                    meeting["flags"].append("调回原量")
                direction = delta
            else:
                counts["unchanged"] += 1
            seen.add(before)
            if receipt is not None:
                old, new = abs(before - receipt), abs(value - receipt)
                late = "补录" in previous["flags"] or "补录" in meeting["flags"]
                meeting.update(error_before=old, error_after=new, gain=old - new,
                               basis="含补录" if late else "当日留档")
        result["steps"].append(meeting)
        previous = meeting
    if result["steps"]:
        result["initial"] = result["steps"][0]["plan"]
        result["final"] = result["steps"][-1]["plan"]
        if receipt is not None and not result["issues"] and len(result["steps"]) > 1:
            result["net"] = abs(result["initial"] - receipt) - abs(result["final"] - receipt)
    return result


def _summarize(series):
    groups = defaultdict(list)
    for row in series:
        for step in row["steps"]:
            if step.get("gain") is not None:
                groups[step["lead_days"], step["level"], row["scope"], row["status"], step["basis"]].append((row["model_key"], step))
    summary = []
    for (lead, level, scope, status, basis), pairs in sorted(groups.items(), reverse=True):
        steps = [step for _, step in pairs]
        before = sum(step["error_before"] for step in steps)
        after = sum(step["error_after"] for step in steps)
        summary.append({"lead_days": lead, "level": level, "scope": scope, "status": status, "basis": basis,
                        "samples": len(steps), "models": len({model for model, _ in pairs}),
                        "improved": sum(step["gain"] > 0 for step in steps),
                        "worsened": sum(step["gain"] < 0 for step in steps),
                        "unchanged": sum(step["delta"] == 0 for step in steps),
                        "up": sum(step["delta"] > 0 for step in steps),
                        "down": sum(step["delta"] < 0 for step in steps),
                        "reversal": sum("方向反复" in step["flags"] for step in steps),
                        "returned": sum("调回原量" in step["flags"] for step in steps),
                        "before_error": before, "after_error": after, "gain": before - after})
    return summary


def adjustment_report(store):
    with store.lock:
        cutoff = stamp(store.clock())
        ledger = _ledger(store, cutoff)
        if not ledger:
            return {"series": [], "summary": [], "as_of": cutoff}
        lookup, catalog_by_id = _receipt_index(store, cutoff)
    series, dates = _collect(store, ledger, catalog_by_id)
    # Process one meeting day at a time to avoid retaining large snapshot payloads.
    @lru_cache(maxsize=1)
    def original(day):
        return _baseline(store, day, cutoff)

    @lru_cache(maxsize=1)
    def historical():
        return _historical_starts(store, cutoff, catalog_by_id)

    def baseline(day, key, month, identity):
        prior = _start(original(day), key, month, identity, catalog_by_id)
        if prior:
            return prior
        return next((row for row in historical().get((key, month, identity), ()) if row["day"] < day), None)

    ordered = sorted(series.items(), key=lambda item: min(r["day"] or "" for batch in item[1].values() for r in batch))
    rows = [_timeline(*identity, batches, dates, lookup, baseline) for identity, batches in ordered]
    rows.sort(key=lambda row: (row["month"], row["model_key"]), reverse=True)
    return {"series": rows, "summary": _summarize(rows), "as_of": cutoff}
