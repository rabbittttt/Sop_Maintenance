"""Capture the SOP planning and lock-order scopes used in one reconciliation round."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json

from .brand import brand_order_key
from .committee import _model_key
from .demand import model_key as demand_model_key
from .lock_progress_source import lock_window
from .receipt_actuals import confirmed_quantity, receipt_indexes, receipt_indexes_from_rows
from .plan_scope import effective_products, is_model_plan, plan_value
from .source_rules import normalize_generation, project_generation_hierarchy, project_generation_sources
from .store import month_range, stamp
from .plan_scope import generation_model_groups


def _target_id_for_products(brand, model, parent):
    identity = json.dumps([brand, model, parent], ensure_ascii=False, separators=(",", ":"))
    return "model:" + sha256(identity.encode()).hexdigest()[:24]


def remap_renamed_targets(db, before_products, after_products, owner, now):
    """Update workspace reconcile_records when a non-summary model is renamed."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reconcile_records'").fetchone():
        return 0
    round_row = db.execute("SELECT revision FROM reconcile_rounds WHERE id='workspace'").fetchone()
    if not round_row:
        return 0

    def model_targets(products):
        groups, _ = generation_model_groups([p for p in products if not p.get("read_only")])
        by_id = {}
        labels = {}
        for (brand, model, parent), group in groups:
            summary = next((p for p in group if p.get("summary_generation") and is_model_plan(p)), None)
            if summary:
                continue
            tid = _target_id_for_products(brand, model, parent)
            label = f"{brand} {model}".strip()
            labels[tid] = label
            for p in group:
                by_id[p["id"]] = (tid, label)
        return by_id, labels

    before_by_id, before_labels = model_targets(before_products)
    after_by_id, after_labels = model_targets(after_products)
    candidates = defaultdict(set)
    for pid, (old_tid, _) in before_by_id.items():
        if pid in after_by_id:
            new_tid, new_label = after_by_id[pid]
            if old_tid != new_tid and old_tid not in after_labels:
                candidates[old_tid].add((new_tid, new_label))
    mapping = {old_tid: next(iter(targets)) for old_tid, targets in candidates.items() if len(targets) == 1}
    if not mapping:
        return 0
    edits = []
    for rid, raw in db.execute("SELECT id, payload FROM reconcile_records WHERE round_id='workspace'").fetchall():
        rec = json.loads(raw)
        target = mapping.get(rec.get("target_id"))
        if not target:
            continue
        before = dict(rec)
        rec["target_id"], rec["model"] = target
        rec.update(updated_at=now, updated_by=owner)
        db.execute("UPDATE reconcile_records SET payload=? WHERE id=?",
                   (json.dumps(rec, ensure_ascii=False, separators=(",", ":")), rid))
        edits.append({"before": before, "after": rec})
    if edits:
        next_rev = round_row["revision"] + 1
        db.execute("UPDATE reconcile_rounds SET revision=? WHERE id='workspace'", (next_rev,))
        db.execute("INSERT INTO reconcile_audit VALUES ('workspace',?,?,?,?,?)",
                   (next_rev, "records", json.dumps(edits, ensure_ascii=False, separators=(",", ":")), now, owner))
    return len(edits)


def _restore_legacy_receipts(store, plans, start, end, cutoff, last_event):
    legacy = {(row["product_id"], row["month"]): row for row in plans
              if "actual_receipt" not in row and start <= row["month"] <= end and row.get("sop") is not None}
    if not legacy:
        return
    events = store.db.execute("""SELECT product_id,month,json_extract(after_json,'$.sop') AS amount
        FROM events WHERE entity='plan' AND reason='按实际入库量修正' AND month BETWEEN ? AND ?
        AND month < substr(recorded_at,1,7) AND recorded_at <= ? AND (? IS NULL OR id <= ?)
        AND json_extract(after_json,'$.sop') IS NOT json_extract(before_json,'$.sop') ORDER BY id DESC""",
        (start, end, cutoff, last_event, last_event))
    for event in events:
        row = legacy.pop((event["product_id"], event["month"]), None)
        if row and row["sop"] == event["amount"]:
            row["actual_receipt"] = event["amount"]


def _before_receipts(store, plans, corrected, start, end, captured):
    """Restore the last formal cells from the first receipt overwrite, including a prior zero."""
    original = {}
    for pid, month, amount, updated_at in store.db.execute("""
            SELECT product_id,month,json_extract(before_json,'$.sop'),json_extract(before_json,'$.updated_at')
            FROM business_events
            WHERE entity='plan' AND month BETWEEN ? AND ? AND recorded_at <= ?
              AND month < substr(recorded_at,1,7) AND reason='按实际入库量修正'
            ORDER BY id""", (start, end, captured)):
        key = (pid, month)
        if key in corrected and key not in original:
            original[key] = {"sop": amount, "updated_at": updated_at}
    # Recompute roll-ups from their members. auto_sop may already include receipts.
    return {key: original.get(key, {}) if key in corrected else
            {"sop": row.get("sop"), "updated_at": row.get("updated_at")}
            for key, row in plans.items()}


def capture_baseline(store, start, end, snapshot_id=None, *, months=None, sales=None, opening=False, attainment=None,
                     lock_progress=None):
    months = month_range(start, end) if months is None else sorted(set(months))
    if months:
        start, end = months[0], months[-1]
    receipts_by_model, receipts_by_version = {}, {}
    if snapshot_id is None:
        if sales is None:
            sales = store.read_sales()
        receipts_by_model, receipts_by_version = receipt_indexes(store, sales)
        plans = store.view_plans(sales) + sales.get("generation_members", {}).get("plans", [])
        demand_rows = store.db.execute("SELECT brand,model,month,quantity,updated_at FROM demand_plans WHERE month BETWEEN ? AND ?", (start, end))
        captured = stamp(store.clock())
        last_event = None
    else:
        frozen = store.get_snapshot(snapshot_id)
        groups = frozen.get("generation_rules", {}).get("groups", {})
        rules = {"groups": groups}
        if groups:
            sales, _ = project_generation_hierarchy(frozen, rules)
        else:
            sales, _ = project_generation_sources(frozen, "detail", rules)
        plans = frozen["plans"]
        demand_rows = frozen.get("demand_plans", [])
        captured = frozen["snapshot"]["cutoff_at"]
        last_event = frozen.get("meta", {}).get("history_event_id") or 0
        if not opening and frozen.get("receipts"):
            receipts_by_model, receipts_by_version = receipt_indexes_from_rows(frozen["receipts"], sales)

    if opening:
        # A receipt correction can never be a target, even in a migrated snapshot.
        plans = [dict(p, sop=None, auto_sop=None, partial=True)
                 if p.get("actual_receipt") is not None or p.get("reason") == "按实际入库量修正" else p
                 for p in plans]
    else:
        _restore_legacy_receipts(store, plans, start, end, captured, last_event)
    demand = {(demand_model_key(r["brand"], r["model"]), r["month"]): dict(r) for r in demand_rows}
    members = sales.get("generation_members", {})
    products = [p for p in [*sales["products"], *members.get("products", [])] if not p.get("read_only")]
    by_id = {p["id"]: p for p in products}
    plan_index = {(row["product_id"], row["month"]): row for row in plans}
    corrected = {(r["product_id"], r["month"]) for r in plans if r.get("actual_receipt") is not None
                 or r.get("reason") == "按实际入库量修正"}
    original = _before_receipts(store, plan_index, corrected, start, end, captured) if attainment is not None and corrected else {}

    def active(p, month):
        return (not p.get("start_month") or p["start_month"] <= month) and (not p.get("end_month") or month <= p["end_month"])
    # SOP and forecast share a maintenance row but can be revised on different dates.
    changes = () if opening else store.db.execute("""SELECT product_id,month,
        MAX(CASE WHEN json_extract(before_json,'$.sop') IS NOT json_extract(after_json,'$.sop') THEN recorded_at END),
        MAX(CASE WHEN json_extract(before_json,'$.forecast') IS NOT json_extract(after_json,'$.forecast') THEN recorded_at END)
        FROM business_events WHERE entity='plan' AND month BETWEEN ? AND ? AND recorded_at <= ?
        AND (? IS NULL OR id <= ?) GROUP BY product_id,month""", (start, end, captured, last_event, last_event))
    dates = {(pid, month): {"sop": sop, "forecast": forecast} for pid, month, sop, forecast in changes}

    def plan_dates(products, month, field):
        stamps = []
        for p in products:
            key = (p["id"], month)
            row = plan_index.get(key, {})
            if field == "sop" and row.get("sop") is None and row.get("auto_sop") is not None:
                children = [by_id[pid] for pid in p.get("summary_member_product_ids", []) if pid in by_id and pid != p["id"]]
                chosen = effective_products(children, month, plan_index)
                stamp_ = plan_dates(chosen, month, field)
            elif row.get(field) is not None:
                stamp_ = (dates.get(key, {}).get(field)
                          or (row.get("forecast_updated_at") if field == "forecast" else None)
                          or row.get("updated_at"))
            else:
                continue
            if not stamp_:
                return None
            stamps.append(stamp_[:10])
        return max(stamps, default=None)
    version_locks, model_locks = defaultdict(list), defaultdict(list)
    for row in [*sales.get("sales", []), *members.get("sales", [])]:
        if row.get("metric") == "locked_orders":
            version_locks[row["product_id"], row["month"]].append(row)
    for row in [*sales.get("model_sales", []), *members.get("model_sales", [])]:
        if row.get("metric") == "locked_orders":
            model_locks[normalize_generation(row.get("generation")), row["month"]].append(row)
    source_names = {source.get("id"): " / ".join(str(source[key]) for key in ("file", "sheet") if source.get(key))
                    for source in sales.get("sources", []) if isinstance(source, dict)}
    # A by-month column in a later workbook represents the closed business
    # month. Opening an old workbook again must not close its in-progress month.
    meta = sales.get("meta") or {}
    window = lock_progress.monthly_window if lock_progress else lock_window
    observed, updated = window(meta, datetime.fromisoformat(captured))
    observed_month = observed.isoformat()[:7]

    def unknown_lock_date(row, month):
        if month >= observed_month and (meta.get("source_files") or meta.get("observation_date") or meta.get("generated_at")):
            return True
        if row.get("as_of"):
            return False
        if row.get("coverage_status") == "monthly_source_cutoff_unknown":
            return month >= observed_month
        return row.get("complete") is False

    targets, records = [], []

    def add(target, month, metric, value, reference, partial=False, as_of=None, *, unknown_cutoff=False, corrected_plan=False):
        if opening and metric not in {"sop_plan", "demand_plan", "rep_forecast"}:
            return
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10**12 or value != int(value):
            return
        records.append({"id": f"baseline:{target['id']}:{month}:{metric}", "source_id": "baseline",
                        "source_ref": reference, "original_text": "", "target_id": target["id"],
                        "model": target["label"], "period": month, "granularity": "month", "metric": metric,
                        "quantity": int(value), "location": "", "batch": "", "scope": "total", "status": "confirmed",
                        "baseline": True, "partial": partial,
                        **({"corrected_plan": True} if corrected_plan else {}),
                        **({"unknown_cutoff": True} if unknown_cutoff else {}),
                        **({"as_of": as_of[:10]} if as_of else {})})

    def add_sop(target, month, contributors, value, partial, as_of, corrected_plan):
        add(target, month, "sop_plan", value, f"SOP计划 / {target['label']} / {month}",
            partial, as_of, corrected_plan=corrected_plan)
        if attainment is None or month > captured[:7]:
            return
        if corrected_plan:
            selected = effective_products(contributors, month, original)
            cells = [original[p["id"], month] for p in selected
                     if original.get((p["id"], month), {}).get("sop") is not None]
            value = sum(cell["sop"] for cell in cells) if cells else None
            dates = [cell.get("updated_at") for cell in cells]
            as_of = max(dates) if dates and all(dates) else None
        attainment[target["id"], month] = {
            "plan": value, "plan_as_of": as_of[:10] if as_of else None, "before_receipt": corrected_plan}

    def add_lock(target, month, rows, evidence=None):
        rows = [row for row in rows if row.get("value") is not None]
        if not rows:
            return
        # Multiple rows are safe only when they are distinct source sheets in
        # the same normalized generation, as with BETA plus the standard row.
        sources = {row.get("source_id") for row in rows}
        if len(rows) > 1 and (len(sources) != len(rows) or None in sources):
            return
        reference = "；".join(" ".join(filter(None, (source_names.get(row.get("source_id")), row.get("source_cell"))))
                             for row in (evidence or rows) if row.get("value") is not None).strip("；")
        partial = any(row.get("known_generations", 0) < row.get("total_generations", 0) for row in rows)
        # Summary rows lose the source coverage flags. Check the contributing
        # sheets too, without manufacturing an as_of date for version selection.
        inputs = [r for r in (evidence or rows) if r.get("value") is not None]
        dates = {row.get("as_of") for row in inputs}
        cutoff = next(iter(dates)) if len(dates) == 1 else None
        unknown = len(dates) > 1 or any(unknown_lock_date(row, month) for row in inputs)
        add(target, month, "locked_orders", sum(row["value"] for row in rows), reference or "SOP 锁单来源",
            partial, cutoff, unknown_cutoff=unknown)

    groups, _ = generation_model_groups(products)
    for (brand, model, parent), group in groups:
        summary = next((p for p in group if p.get("summary_generation") and is_model_plan(p)), None)
        target_id = summary["id"] if summary else _target_id_for_products(brand, model, parent)
        label = f"{brand} {model}".strip()
        base_label = label + (" · 汇总" if summary else "")
        model_target = {"id": target_id, "label": base_label, "level": "summary" if summary else "model",
                        "brand": brand, "aliases": [label, model], "committee_model_key": _model_key(group[0]),
                        "product_ids": [p["id"] for p in group]}
        targets.append(model_target)
        linked = [by_id[pid] for pid in (summary or {}).get("summary_member_product_ids", []) if pid in by_id]
        model_target["active_months"] = [m for m in months if any(active(p, m) for p in group + linked)]
        generation = normalize_generation(summary["summary_generation"] if summary else label)
        source_generations = {normalize_generation(g) for p in group
                              for g in (p.get("source_generations") or [p.get("generation")]) if g}
        if not summary and len(source_generations) == 1:
            generation = next(iter(source_generations))
        version_plan_months = defaultdict(list)
        for month in months:
            official = demand.get((demand_model_key(brand, model), month))
            quantity = official["quantity"] if official else None
            official_date = official.get("updated_at") if official else None
            partial_demand = False
            if quantity is None and linked:
                children = {(p["brand"], p["model"]) for p in linked}
                child_keys = sorted({demand_model_key(cb, cm) for cb, cm in children})
                amounts = [demand[ck, month] for ck in child_keys if (ck, month) in demand]
                quantity = sum(r["quantity"] for r in amounts) if amounts else None
                official_date = max((r["updated_at"] for r in amounts), default=None) if all(r.get("updated_at") for r in amounts) else None
                partial_demand = len(amounts) < len(child_keys) or bool(summary.get("missing_member_generations"))
            add(model_target, month, "demand_plan", quantity, f"要货计划 / {base_label} / {month}", partial_demand, official_date)
            contributing = group + linked
            chosen = effective_products(contributing, month, plan_index)
            chosen = [p for p in chosen if active(p, month)
                      or plan_value(plan_index.get((p["id"], month), {})) is not None]
            known = [p for p in chosen if plan_value(plan_index.get((p["id"], month), {})) is not None]
            for p in known:
                if not is_model_plan(p):
                    version_plan_months[p["id"]].append(month)
            parent_row = plan_index.get((target_id, month), {})
            partial = bool(parent_row.get("partial") or (parent_row.get("sop") is None and parent_row.get("auto_partial")))
            value = sum(plan_value(plan_index[p["id"], month]) for p in known) if known else None
            corrected_plan = any((p["id"], month) in corrected for p in known) or (
                parent_row.get("sop") is None and any((p["id"], month) in corrected for p in linked))
            add_sop(model_target, month, contributing, value, partial or len(known) < len(chosen),
                    plan_dates(known, month, "sop"), corrected_plan)
            forecast_products = effective_products(contributing, month, plan_index, "forecast")
            forecasts = [plan_index.get((p["id"], month), {}).get("forecast") for p in forecast_products
                         if (not p.get("start_month") or p["start_month"] <= month)
                         and (not p.get("end_month") or month <= p["end_month"])
                         or plan_index.get((p["id"], month), {}).get("forecast") is not None]
            forecast_values = [n for n in forecasts if n is not None]
            if forecast_values:
                add(model_target, month, "rep_forecast", sum(forecast_values), f"计划代表预测销量 / {base_label} / {month}",
                    len(forecast_values) < len(forecasts) or bool((summary or {}).get("missing_member_generations")),
                    plan_dates(forecast_products, month, "forecast"))
            receipt_rows = effective_products(contributing, month, plan_index, "actual_receipt")
            expected = [p for p in receipt_rows if (not p.get("start_month") or p["start_month"] <= month)
                        and (not p.get("end_month") or month <= p["end_month"])
                        or plan_index.get((p["id"], month), {}).get("actual_receipt") is not None]
            receipts = [plan_index.get((p["id"], month), {}).get("actual_receipt") for p in expected]
            known_receipts = [amount for amount in receipts if amount is not None]
            receipt = receipts_by_model.get((_model_key(group[0]), month))
            if receipt and receipt["quantity"] is not None:
                add(model_target, month, "inbound_actual", confirmed_quantity(receipt), f"实际入库量 / {base_label} / {month}")
            elif known_receipts:
                partial_receipt = (len(known_receipts) < len(expected) or
                                   (parent_row.get("actual_receipt") is None and
                                    bool((summary or {}).get("missing_member_generations"))))
                add(model_target, month, "inbound_actual", sum(known_receipts),
                    f"已确认实际入库量 / {base_label} / {month}", partial_receipt)
            if summary or len(source_generations) <= 1:
                evidence = [row for member in (summary or {}).get("member_generations", [])
                            for row in model_locks[normalize_generation(member), month]]
                add_lock(model_target, month, model_locks[generation, month], evidence)
        for product in group:
            if is_model_plan(product):
                continue
            version = product.get("version", "")
            target = {"id": product["id"], "label": f"{label} · {version}", "level": "version", "brand": brand,
                      "active_months": [m for m in months if active(product, m)],
                      "committee_plan_months": version_plan_months[product["id"]],
                      "aliases": [f"{label} {version}", f"{model} {version}", product.get("name", "")]}
            targets.append(target)
            for month in months:
                row = plan_index.get((product["id"], month), {})
                add_sop(target, month, [product], plan_value(row), False, plan_dates([product], month, "sop"),
                        (product["id"], month) in corrected)
                add(target, month, "rep_forecast", row.get("forecast"), f"计划代表预测销量 / {target['label']} / {month}",
                    as_of=plan_dates([product], month, "forecast"))
                receipt = receipts_by_version.get((product["id"], month))
                amount = confirmed_quantity(receipt) if receipt else row.get("actual_receipt")
                add(target, month, "inbound_actual", amount, f"已确认实际入库量 / {target['label']} / {month}")
                add_lock(target, month, version_locks[product["id"], month])
    # Keep the SOP catalog's model order, including members directly below each summary.
    targets.sort(key=lambda t: (brand_order_key(t["brand"]), t["level"] == "version"))
    return {"captured_at": captured, "targets": targets, "records": records,
            **({"lock_updated_at": updated} if lock_progress else {})}
