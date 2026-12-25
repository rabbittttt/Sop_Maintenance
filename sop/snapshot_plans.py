"""Plan quantities and differences in immutable historical snapshots."""
from collections import defaultdict

from .plan_scope import effective_products, is_model_plan, plan_total
from .source_rules import (MergeRuleError, _generations as source_generations, generation_parent,
                           normalize_generation, project_generation_hierarchy, project_generation_sources)


def snapshot_catalog(payload):
    """Recreate only the saved model hierarchy, never substitute today's catalog or quantities."""
    rules = {"groups": payload.get("generation_rules", {}).get("groups", {})}
    catalog = {"products": payload.get("products", [])}
    if rules["groups"]:
        return project_generation_hierarchy(catalog, rules)[0]
    return project_generation_sources(catalog, "detail", rules)[0]


def snapshot_receipt_scope(payload):
    """Keep generation identities when the history view reduces products to display labels."""
    from .committee import _model_groups

    try:
        groups = _model_groups(snapshot_catalog(payload))
    except MergeRuleError:
        # A legacy snapshot can still display its frozen plans without a safe receipt match.
        return {}
    return {product["id"]: {"model_key": key, "is_model": is_model_plan(product),
                            "summary_generation": product.get("summary_generation")}
            for key, products in groups.items() for product in products}


def freeze_summary_plans(payload, groups):
    """Freeze effective parent values from the same cutoff, retaining raw input."""
    if not groups:
        return
    products = payload.get("products", [])
    plans = {(row["product_id"], row["month"]): row for row in payload.get("plans", [])}
    rules = {"groups": groups}
    detail, _ = project_generation_sources({"products": [p for p in products if not p.get("summary_generation")]}, "detail", rules)
    for parent in products:
        name = parent.get("summary_generation")
        if not name or name not in groups:
            continue
        members = [p for p in detail["products"] if generation_parent(p, rules) == name]
        member_ids = {p["id"] for p in members}
        parent["summary_member_product_ids"] = sorted(member_ids)
        parent["identity_read_only"] = True
        months = {month for pid, month in plans if pid in member_ids | {parent["id"]}}
        for month in months:
            key = parent["id"], month
            row = dict(plans.get(key, {"product_id": parent["id"], "month": month, "forecast": None, "revision": 0}))
            raw = row.get("sop")
            automatic = plan_total(members, month, plans)
            chosen = effective_products(members, month, plans)
            known = sum(plans.get((p["id"], month), {}).get("sop") is not None for p in chosen)
            present = {normalize_generation(g) for p in members for g in source_generations(p)}
            # Manual model totals explicitly name their generation in model labels.
            present.update(normalize_generation(p["brand"] + " " + p["model"]) for p in members if not source_generations(p))
            missing = any(normalize_generation(g) not in present for g in groups[name])
            row.update(input_sop=raw, auto_sop=automatic, sop=raw if raw is not None else automatic,
                       derived=raw is None, partial=raw is None and (known < len(chosen) or missing),
                       auto_known_members=known, auto_total_members=len(chosen))
            plans[key] = row
    payload["plans"] = list(plans.values())

def snapshot_brand_totals(payload):
    """Use the full frozen catalog before the history endpoint drops hierarchy fields."""
    from .committee import _model_groups, _model_key
    from .receipt_actuals import confirmed_quantity, receipt_indexes_from_rows

    products = {p["id"]: p for p in payload.get("products", [])}
    plans = {(row["product_id"], row["month"]): row for row in payload.get("plans", [])}
    by_brand = defaultdict(list)
    for product in products.values():
        by_brand[product.get("brand") or "未归类"].append(product)
    fields = defaultdict(set)
    for (pid, month), row in plans.items():
        if pid not in products:
            products[pid] = {"id": pid, "brand": "未归类", "model": pid}
            by_brand["未归类"].append(products[pid])
        for field in ("sop", "forecast", "actual_receipt"):
            if row.get(field) is not None:
                fields[products[pid].get("brand") or "未归类", month].add(field)
    receipts = payload.get("receipts") or []
    model_receipts = {}
    root_by_brand = by_brand
    if receipts:
        try:
            catalog = snapshot_catalog(payload)
            groups = _model_groups(catalog)
            model_receipts, _ = receipt_indexes_from_rows(receipts, catalog)
            root_by_brand = defaultdict(list)
            for p in catalog.get("products", []):
                if not p.get("read_only"):
                    root_by_brand[p.get("brand") or "未归类"].append(p)
            for (key, month), record in model_receipts.items():
                if confirmed_quantity(record) is not None and key in groups:
                    if any(not p.get("parent_generation") for p in groups[key]):
                        brand = groups[key][0].get("brand") or "未归类"
                        fields[brand, month].add("actual_receipt")
        except MergeRuleError:
            model_receipts = {}
            root_by_brand = by_brand
    result = []
    for (brand, month), metrics in fields.items():
        entry = {"brand": brand, "month": month}
        for field in sorted(metrics):
            if field == "actual_receipt" and model_receipts:
                seen_models = set()
                total = 0
                has_value = False
                for product in root_by_brand[brand]:
                    key = _model_key(product)
                    if key in seen_models:
                        continue
                    seen_models.add(key)
                    rec = model_receipts.get((key, month))
                    qty = confirmed_quantity(rec) if rec else None
                    if qty is not None:
                        total += qty
                        has_value = True
                    else:
                        group = [p for p in root_by_brand[brand] if _model_key(p) == key]
                        val = plan_total(group, month, plans, "actual_receipt")
                        if val is not None:
                            total += val
                            has_value = True
                entry[field] = total if has_value else None
            else:
                entry[field] = plan_total(by_brand[brand], month, plans, field)
        result.append(entry)
    return result


def compare_plans(a, b):
    before = {(r["product_id"], r["month"]): r for r in a["plans"]}
    after = {(r["product_id"], r["month"]): r for r in b["plans"]}
    def product_labels(snapshot):
        return {p["id"]: " / ".join(p[k] for k in ("brand", "model", "version") if p.get(k))
                for p in snapshot.get("products", [])}

    before_labels, after_labels = product_labels(a), product_labels(b)
    items = []
    for pid, month in sorted(before.keys() | after.keys()):
        aa, bb = before.get((pid, month), {}), after.get((pid, month), {})
        changed = [field for field in ("forecast", "sop", "actual_receipt") if aa.get(field) != bb.get(field)]
        changed.extend(field for field in ("owner", "reason", "notes")
                       if (aa.get(field) or "") != (bb.get(field) or ""))
        if not changed:
            continue
        item = {"product_id": pid, "month": month, "changed_fields": changed,
                "label_before": before_labels.get(pid), "label_after": after_labels.get(pid)}
        for field in ("forecast", "sop", "actual_receipt", "owner", "reason", "notes", "revision"):
            item[f"{field}_before"] = aa.get(field)
            item[f"{field}_after"] = bb.get(field)
        items.append(item)
    return {"items": items, "left": a["snapshot"], "right": b["snapshot"]}
