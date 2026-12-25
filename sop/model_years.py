"""Order source inventory and planned model years in the current SOP scope."""
from collections import defaultdict

from .order_identity import compact_text, latest_subjects
from .plan_scope import is_model_plan
from .source_rules import generation_display_model, product_display_model


def model_key(brand, model):
    return (compact_text(brand).casefold(), compact_text(model).casefold())


def lock_models(data):
    """Choices come from actual model locks, before SOP filters or display aliases."""
    names = {r["generation"] for r in data.get("model_sales", [])
             if r.get("metric") == "locked_orders" and r.get("value") is not None and r.get("generation")}
    subjects = data.get("meta", {}).get("order_subjects", {})
    versions = defaultdict(list)
    for p in data["products"]:
        if p.get("generation") in names:
            versions[p["generation"]].append(p["version"])
    models = []
    for name, info in subjects.items():
        if name in names and not info["is_aggregate"] and not info["members"]:
            models.append({"brand": info["brand"], "model": generation_display_model(name),
                           "generation": name, "versions": versions[name]})
    return models


def planning_rules(db, month, catalog, rules):
    """Project a stable all-year inventory without dropping an outgoing year's lock rows."""
    subjects = rules["subjects"]
    active = set(latest_subjects(subjects))
    if len(active) == len(subjects):
        return rules
    by_model = defaultdict(set)
    for name, info in subjects.items():
        by_model[model_key(info["brand"], generation_display_model(name))].add(name)

    # Keep explicitly created rows separate from automatic year selection.
    manual = set()
    planned = {model_key(brand, model) for brand, model in db.execute(
        "SELECT DISTINCT brand,model FROM demand_plans WHERE month>=? AND quantity>0", (month,))}
    products = {}
    for p in catalog:
        identity = model_key(p["brand"], product_display_model(p))
        products[p["id"]] = (identity, is_model_plan(p))
        if (not p["source_backed"] or p["id"].startswith("manual_")) and not p.get("summary_generation"):
            manual.add(identity)
        generation = p.get("generation") or p.get("summary_generation")
        if generation in subjects:
            by_model[identity].add(generation)
    totals, versions = {}, set()
    for pid, period, qty in db.execute(
            "SELECT product_id,month,sop FROM plans WHERE month>=? AND sop IS NOT NULL", (month,)):
        if pid not in products:
            continue
        identity, total = products[pid]
        if total:
            totals[identity, period] = qty
        elif qty > 0:
            versions.add((identity, period))
    planned.update(key for (key, _), qty in totals.items() if qty > 0)
    planned.update(key for key, period in versions if (key, period) not in totals)
    retained = {name for key in planned | manual for name in by_model.get(key, ())}
    active.update(retained)

    # Keep the combined subject and its own members together, never as
    # independent top-level totals for the same model year.
    for parent, members in rules["groups"].items():
        if parent in active or retained.intersection(members):
            active.add(parent)
            active.update(members)
    return {**rules, "subjects": {n: v for n, v in subjects.items() if n in active},
            "groups": {n: v for n, v in rules["groups"].items() if n in active}}
