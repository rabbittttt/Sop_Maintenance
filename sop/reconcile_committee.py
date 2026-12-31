"""Compare current SOP with scoped, immutable committee plans."""
from calendar import monthrange
from collections import defaultdict
import json

from .correction_ledger import revised_values
from .committee import _model_groups, _receipt_backed_cells, decision_brand, level_label, model_mapping
from .plan_scope import effective_products, is_model_plan, plan_value
from .reconcile_engine import MAX_SAFE_INTEGER
from .store import month_add


def _confirmed_plan(published):
    return published if type(published) is int and 0 <= published <= MAX_SAFE_INTEGER else None


def _frozen_values(products, all_products, plans, month, published):
    """Check that a published total actually covered all applicable inputs."""
    members = {pid for p in products for pid in p.get("summary_member_product_ids", [])}
    ids = {p["id"] for p in products}
    contributors = [*products, *(all_products[pid] for pid in sorted(members - ids) if pid in all_products)]
    effective = effective_products(contributors, month, plans)
    values = {}
    for p in effective:
        value = plan_value(plans.get((p["id"], month), {}))
        if value is not None or (p.get("start_month") or "") <= month <= (p.get("end_month") or "9999-12"):
            values[p["id"]] = value
    complete = (type(published) is int and 0 <= published <= MAX_SAFE_INTEGER and values
                and all(type(v) is int and 0 <= v <= MAX_SAFE_INTEGER for v in values.values())
                and sum(values.values()) == published and members <= all_products.keys())
    if any(p.get("missing_member_generations") and plan_value(plans.get((p["id"], month), {})) is None
           for p in products if p.get("summary_generation")):
        complete = False
    version_ids = {p["id"] for p in products if not is_model_plan(p)}
    versions = {pid: v for pid, v in values.items() if pid in version_ids and type(v) is int and 0 <= v <= MAX_SAFE_INTEGER}
    return published if complete else None, versions


def add_plan_changes(db, groups, targets, records, captured_at, cutoff):
    day = captured_at[:10]
    month = day[:7]
    slots = {"two_months_prior_l1": month_add(month, -2), "previous_month_l1": month_add(month, -1),
             "current_month_latest": month}
    slot_by_month = {m: slot for slot, m in slots.items()}
    by_key = {t["committee_model_key"]: t["id"] for t in targets if "committee_model_key" in t}
    catalog = {pid: t["committee_model_key"] for t in targets if "committee_model_key" in t
               for pid in t.get("product_ids", [])}
    version_months = {t["id"]: set(t["committee_plan_months"]) for t in targets if "committee_plan_months" in t}
    model_ids = set(by_key.values())
    formal_plans = {(r["target_id"], r["period"]): r for r in records if r["metric"] == "sop_plan"
                    and (r.get("as_of") or "") <= cutoff}
    waiting = {}
    for g in groups:
        comparable = g["granularity"] == "month" and not g["location"]
        formal = formal_plans.get((g["target_id"], g["period"])) if comparable else None
        current = None
        if formal:
            g["baseline_values"]["sop_plan"] = formal["quantity"]
            if formal["partial"] and "sop_plan" not in g["partial_baseline_metrics"]:
                g["partial_baseline_metrics"].append("sop_plan")
            slices = g.get("time_slices", {}).get("sop_plan", {}).get("slices", [])
            formal_conflict = any(formal["id"] in s["record_ids"] and s["quantity"] is None for s in slices)
            applicable = g["target_id"] not in version_months or g["period"] in version_months[g["target_id"]]
            if applicable and not formal_conflict and "sop_plan" not in g["conflicts"]:
                current = formal["quantity"]
                g["current_sop_record_id"] = formal["id"]
        g["current_sop_plan"] = current
        # Model totals already account for version inputs and explicit overrides.
        # Comparing trims as well would flag a redistribution with no net change.
        if not comparable or g["target_id"] not in model_ids:
            continue
        g["plan_change"] = {slot: {"month": m, "decision_id": None, "meeting_date": None,
                                   "level": None, "plan": None, "delta": None} for slot, m in slots.items()}
        waiting[g["target_id"], g["period"]] = g
    if not waiting:
        return
    months = {period for _, period in waiting}
    # Use only meeting-date revisions actually available at capture. Effective
    # meeting date is independent of the editable label for the committee period.
    decisions = db.execute("""
        WITH dated AS (
            SELECT d.id,d.level,d.scope,d.brands,d.model_keys,d.recorded_at,COALESCE(h.meeting_date,substr(d.recorded_at,1,10)) AS day
            FROM committee_decisions d LEFT JOIN committee_meeting_dates h ON h.id=(
                SELECT MAX(id) FROM committee_meeting_dates WHERE decision_id=d.id AND recorded_at<=?)
            WHERE d.recorded_at<=?
        ) SELECT id,level,scope,brands,model_keys,day FROM dated WHERE day BETWEEN ? AND ? AND (level=1 OR day>=?)
          ORDER BY day DESC, recorded_at DESC, id DESC
        """, (captured_at, captured_at, slots["two_months_prior_l1"] + "-01", day, month + "-01"))
    selected = set()
    first, last = min(months), max(months)
    for decision in decisions:
        slot = slot_by_month[decision["day"][:7]]
        amounts = list(db.execute("""SELECT model_key,month,sop FROM committee_amounts
            WHERE decision_id=? AND month BETWEEN ? AND ?""", (decision["id"], first, last)))
        if not any(a["month"] in months for a in amounts):
            continue
        raw = db.execute("SELECT payload FROM committee_decisions WHERE id=?", (decision["id"],)).fetchone()
        payload, amounts = revised_values(db, decision["id"], captured_at, raw[0], amounts)
        frozen = json.loads(payload)
        models = _model_groups(frozen)
        resolved = model_mapping(models, catalog)
        all_products = {p["id"]: p for p in frozen["products"]}
        plans = {(p["product_id"], p["month"]): p for p in frozen["plans"] if p["month"] in months}
        scoped = defaultdict(list)
        for a in amounts:
            old_key, period = a["model_key"], a["month"]
            old_products = models.get(old_key, [])
            # If versions now belong to multiple models the frozen sum cannot
            # be assigned to just one part, even if its old label still exists.
            if len({catalog[p["id"]] for p in old_products if p["id"] in catalog}) > 1:
                continue
            target = by_key.get(resolved.get(old_key))
            if (target, period) in waiting and (slot, target, period) not in selected:
                scoped[target, period].append((a["sop"], old_products))
        for (target, period), entries in scoped.items():
            selected.add((slot, target, period))
            plan = None
            if len(entries) == 1:
                published, _ = entries[0]
                plan = _confirmed_plan(published)
            g = waiting[target, period]
            current = g["current_sop_plan"]
            g["plan_change"][slot].update(decision_id=decision["id"], meeting_date=decision["day"],
                                          level=decision["level"],
                                          brand=decision_brand(decision["level"], decision["scope"], decision["brands"], decision["model_keys"]),
                                          plan=plan,
                                          delta=current - plan if current is not None and plan is not None else None)


def latest_committee_plans(store, targets, months, captured_at, *, cutoffs=None):
    """Return the latest valid non-receipt committee plan per (target_id, month)."""
    months = sorted({m for m in months if m})
    if not months:
        return {}
    today = captured_at[:10]
    cutoff_for = {}
    for period in months:
        if cutoffs and period in cutoffs:
            cutoff_for[period] = cutoffs[period]
        else:
            last_day = monthrange(int(period[:4]), int(period[5:]))[1]
            cutoff_for[period] = min(today, f"{period}-{last_day:02d}")
    by_key = {t["committee_model_key"]: t["id"] for t in targets if "committee_model_key" in t}
    catalog = {pid: t["committee_model_key"] for t in targets if "committee_model_key" in t
               for pid in t.get("product_ids", [])}
    if not by_key:
        return {}
    decisions = store.db.execute("""
        WITH dated AS (
            SELECT d.id, d.level, d.period, d.meeting_no, d.scope, d.brands, d.model_keys,
                   d.recorded_at, COALESCE(h.meeting_date, substr(d.recorded_at, 1, 10)) AS day
            FROM committee_decisions d LEFT JOIN committee_meeting_dates h ON h.id=(
                SELECT MAX(id) FROM committee_meeting_dates WHERE decision_id=d.id AND recorded_at<=?)
            WHERE d.recorded_at<=?
        ) SELECT id, level, period, meeting_no, scope, brands, model_keys, recorded_at, day
          FROM dated WHERE day <= ?
          ORDER BY day DESC, recorded_at DESC, id DESC
        """, (captured_at, captured_at, max(cutoff_for.values())))
    selected = {}
    for decision in decisions:
        applicable = {m for m in months if decision["day"] <= cutoff_for[m]}
        if not applicable:
            continue
        amounts = list(store.db.execute("""SELECT model_key, month, sop FROM committee_amounts
            WHERE decision_id=? AND month BETWEEN ? AND ?""",
            (decision["id"], min(applicable), max(applicable))))
        if not any(a["month"] in applicable for a in amounts):
            continue
        raw = store.db.execute("SELECT payload FROM committee_decisions WHERE id=?", (decision["id"],)).fetchone()
        payload, amounts = revised_values(store.db, decision["id"], captured_at, raw[0], amounts)
        frozen = json.loads(payload)
        models = _model_groups(frozen)
        resolved = model_mapping(models, catalog)
        all_products = {p["id"]: p for p in frozen["products"]}
        plans = {(p["product_id"], p["month"]): p for p in frozen["plans"] if p["month"] in applicable}
        receipt_cells = (_receipt_backed_cells(store, frozen, decision["recorded_at"])
                         if any(a["month"] < decision["recorded_at"][:7] for a in amounts if a["month"] in applicable)
                         else set())
        scoped = defaultdict(list)
        for a in amounts:
            old_key, period = a["model_key"], a["month"]
            if period not in applicable or a["sop"] is None or (old_key, period) in receipt_cells:
                continue
            old_products = models.get(old_key, [])
            if len({catalog[p["id"]] for p in old_products if p["id"] in catalog}) > 1:
                continue
            target = by_key.get(resolved.get(old_key))
            if target and (target, period) not in selected:
                scoped[target, period].append((a["sop"], old_products))
        for (target, period), entries in scoped.items():
            if len(entries) != 1:
                continue
            published, _ = entries[0]
            plan = _confirmed_plan(published)
            if plan is None:
                continue
            brand = decision_brand(decision["level"], decision["scope"], decision["brands"], decision["model_keys"])
            selected[target, period] = {
                "plan": plan,
                "decision_id": decision["id"],
                "meeting_date": decision["day"],
                "level": decision["level"],
                "meeting_no": decision["meeting_no"],
                "brand": brand,
                "label": level_label(decision["level"], brand),
            }
    return selected
