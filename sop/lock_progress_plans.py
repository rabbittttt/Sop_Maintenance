"""Read current and point-in-time model SOP quantities without refreshing any ledger."""
from collections import defaultdict
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
import json

from .committee import _model_key
from .plan_scope import generation_model_groups, is_model_plan, plan_total
from .reconcile_committee import _frozen_values
from .source_rules import (_declared_generations, normalize_generation,
                           project_generation_hierarchy, project_generation_sources)


def _project(catalog, groups, mode, known=()):
    rules = {"groups": groups}
    if mode == "summary" and groups:
        result, _ = project_generation_hierarchy({"products": catalog}, rules, known)
    else:
        products = [p for p in catalog if not p.get("summary_generation")]
        result, _ = project_generation_sources({"products": products}, "detail", rules, known)
    return result


def current_scope(store):
    """Use only versions already recorded by SOP's normal catalog refresh."""
    active = store._published_order_rules()
    if active is not None:
        data = {"products": store._catalog_items()}
        active = store._planning_rules(data["products"], active)
        if store.settings().get("generation_mode") == "summary":
            return project_generation_hierarchy(data, active)[0]
        data["products"] = [p for p in data["products"] if not p.get("summary_generation")]
        return project_generation_sources(data, "detail", active)[0]
    rules = store.db.execute("SELECT payload FROM generation_rules_versions ORDER BY id DESC LIMIT 1").fetchone()
    known = {r[0] for r in store.db.execute("SELECT generation FROM generation_summary_history")}
    return _project(store._catalog_items(), json.loads(rules[0]) if rules else {},
                    store.settings().get("generation_mode", "detail"), known)


def _targets(sales, month, plans, *, include_inactive=False):
    products = [p for p in sales["products"] if not p.get("read_only") and not p.get("parent_generation")]
    members = sales.get("generation_members", {}).get("products", [])
    by_id = {p["id"]: p for p in [*products, *members]}
    targets = {}
    groups, _ = generation_model_groups(products)
    for (brand, model, parent), group in groups:
        summary = next((p for p in group if p.get("summary_generation") and is_model_plan(p)), None)
        linked = (summary or {}).get("summary_member_product_ids", [])
        contributors = group + [by_id[pid] for pid in linked if pid in by_id]
        if not include_inactive and not any((p.get("start_month") or "") <= month <= (p.get("end_month") or "9999-12")
                   or plans.get((p["id"], month), {}).get("sop") is not None for p in contributors):
            continue
        # Match the model identifiers used by the reconciliation baseline.
        identity = json.dumps([brand, model, parent], ensure_ascii=False, separators=(",", ":"))
        target_id = summary["id"] if summary else "model:" + sha256(identity.encode()).hexdigest()[:24]
        if summary:
            if summary.get("subject_id"):
                sources = {summary["summary_generation"]}
            else:
                sources = {normalize_generation(g) for g in summary["member_generations"]}
        else:
            sources = {g for p in group for g in _declared_generations(p)}
        published = plan_total(contributors, month, plans)
        quantity, _ = _frozen_values(group, by_id, plans, month, published)
        reason = ""
        if quantity is None:
            reason = "本月 SOP 计划缺失" if published is None else "本月 SOP 计划明细不完整"
        targets[target_id] = {
            "id": target_id, "brand": brand, "model": model,
            "label": f"{brand} {model}".strip() + (" · 汇总" if summary else ""),
            "level": "summary" if summary else "model", "product_ids": [p["id"] for p in contributors],
            "committee_model_key": _model_key(group[0]),
            "order_subject": any(p.get("subject_id") for p in group),
            "summary_generation": normalize_generation(summary["summary_generation"]) if summary else None,
            "member_generations": sorted({normalize_generation(g) for g in summary["member_generations"]}) if summary else None,
            "source_generations": sorted(sources), "plan": quantity, "plan_reason": reason,
        }
    return targets


def current_plans(store, month, sales, *, include_inactive=False):
    rows = store.db.execute("SELECT product_id,sop FROM plans WHERE month=?", (month,))
    return _targets(sales, month, {(pid, month): {"sop": quantity} for pid, quantity in rows},
                    include_inactive=include_inactive)


def historical_plans(store, cutoffs, targets):
    """Replay only versions recorded before the next Beijing midnight.

    Meeting dates and business dates can be backdated. The plan ledger includes
    the actual SOP writes behind committee saves, in their original save order.
    """
    results = {key: {} for key in targets}
    if not targets or not cutoffs:
        return results
    by_product = {pid: key for key, target in targets.items() for pid in target["product_ids"]}
    days = sorted(cutoffs)
    events = defaultdict(list)
    rows = store.db.execute("""
        SELECT product_id, month, recorded_at, action, json_extract(after_json, '$.sop')
        FROM business_events WHERE entity='plan' AND month BETWEEN ? AND ? AND recorded_at < ?
        ORDER BY id
        """, (days[0].isoformat()[:7], days[-1].isoformat()[:7], (days[-1] + timedelta(days=1)).isoformat()))
    for pid, month, recorded, action, value in rows:
        events[month].append((pid, recorded, None if action == "delete" else value))

    @lru_cache(maxsize=1)
    def catalog_at(catalog_id, rules_id, mode):
        catalog = store.db.execute("SELECT payload FROM catalog_versions WHERE id=?", (catalog_id,)).fetchone()
        rules = store.db.execute("SELECT payload FROM generation_rules_versions WHERE id=?", (rules_id,)).fetchone()
        return _project(json.loads(catalog[0]), json.loads(rules[0]) if rules else {}, mode)

    for day in days:
        month = day.isoformat()[:7]
        until = (day + timedelta(days=1)).isoformat()
        plans = {(pid, month): {"sop": value} for pid, recorded, value in events[month] if recorded < until}
        if not plans:
            continue
        catalog_id, rules_id, mode = store.db.execute("""
            SELECT (SELECT id FROM catalog_versions WHERE recorded_at < ? ORDER BY recorded_at DESC,id DESC LIMIT 1),
                   (SELECT id FROM generation_rules_versions WHERE recorded_at < ? ORDER BY recorded_at DESC,id DESC LIMIT 1),
                   (SELECT json_extract(payload,'$.generation_mode') FROM settings_versions
                    WHERE recorded_at < ? ORDER BY recorded_at DESC,id DESC LIMIT 1)
            """, (until, until, until)).fetchone()
        if not catalog_id:
            continue
        historical = _targets(catalog_at(catalog_id, rules_id, mode), month, plans)
        # Match stable product IDs through renames, rejecting splits, merges and
        # changes to the constituent generations, even if the display name matches.
        matches = defaultdict(list)
        for old in historical.values():
            linked = {by_product[pid] for pid in old["product_ids"] if pid in by_product}
            if len(linked) == 1:
                matches[next(iter(linked))].append(old)
        for key, versions in matches.items():
            if len(versions) != 1:
                continue
            old, current = versions[0], targets[key]
            if current["level"] == "summary" and current.get("order_subject"):
                same_scope = (
                    old.get("summary_generation") == current.get("summary_generation")
                    and old.get("member_generations") == current.get("member_generations")
                    and bool(current.get("source_generations"))
                    and all(normalize_generation(g) == current.get("summary_generation") for g in current["source_generations"])
                )
            else:
                same_scope = old["source_generations"] == current["source_generations"]
            if old["plan"] is not None and old["level"] == current["level"] and same_scope:
                results[key][day] = old["plan"]
    return results
