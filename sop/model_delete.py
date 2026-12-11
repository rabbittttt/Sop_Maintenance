"""Remove a model from the live catalog while keeping the source and audit history intact."""
import json

from .demand import model_key
from .source_rules import _generations, normalize_generation, product_display_model, select_generation_sources
from .store import ConflictError, ValidationError, stamp


def _source_names(product):
    return {normalize_generation(name) for name in _generations(product)} or {
        normalize_generation(f"{product.get('brand', '')} {product.get('model', '')}")
    }


def filter_deleted_sources(db, data):
    excluded = {"id": set(), "generation": set()}
    for kind, value in db.execute("SELECT kind,value FROM deleted_model_sources"):
        excluded[kind].add(value)
    generations = excluded["generation"]
    if not generations and not excluded["id"]:
        return data
    # Some older sources store the complete year in the model field alone.
    ids = excluded["id"] | {p["id"] for p in data["products"] if _source_names(p) <= generations}
    result = select_generation_sources(data, rules={"groups": {}, "_excluded_generations": generations}, excluded_ids=ids)
    if "model_sales" in result:
        result["model_sales"] = [row for row in result["model_sales"] if not _source_names(row) <= generations]
    if isinstance(result.get("option_mix_sheets"), dict):
        result["option_mix_sheets"] = {name: sheet for name, sheet in result["option_mix_sheets"].items()
                                       if normalize_generation(name) not in generations}
    return result


def delete_model(store, group, owner, *, operation_id):
    """Caller owns the grid write transaction, data revision and final catalog audit."""
    if not store.db.in_transaction:
        raise RuntimeError("Deleting a model requires a write transaction")
    if (not isinstance(group, list) or not 1 <= len(group) <= 5000
            or any(not isinstance(row, dict) or set(row) != {"id", "revision"}
                   or not isinstance(row["id"], str) or not row["id"]
                   or type(row["revision"]) is not int or row["revision"] < 0 for row in group)):
        raise ValidationError("删除车型的成员清单无效，请刷新后重试。")
    ids = [row["id"] for row in group]
    store._check_model_groups({"model_groups": [ids]}, True)
    catalog = {p["id"]: p for p in store._catalog_items()}
    for row in group:
        product = catalog.get(row["id"])
        if not product or product.get("summary_generation"):
            raise ValidationError("只能删除可独立维护的车型年款。")
        if product["revision"] != row["revision"]:
            raise ConflictError([{"kind": "catalog", "id": row["id"], "current": product}])

    selected = [catalog.pop(pid) for pid in ids]
    all_ids = set(ids)
    names = set()
    keys = set()
    for p in selected:
        all_ids.update(p.get("source_ids", []))
        names.update(_source_names(p))
        keys.add(model_key(p["brand"], product_display_model(p)))
    # An explicitly relabelled product can share a source generation or a demand key
    # with a different visible model. Keep those shared references for the survivor.
    for p in catalog.values():
        names.difference_update(_source_names(p))
        keys.discard(model_key(p["brand"], product_display_model(p)))
    db = store.db
    db.executemany("INSERT OR IGNORE INTO deleted_model_sources(kind,value) VALUES ('id',?)",
                   [(pid,) for pid in all_ids])
    db.executemany("INSERT OR IGNORE INTO deleted_model_sources(kind,value) VALUES ('generation',?)",
                   [(name,) for name in names if name])

    # Preserve the exact event keys, including model-scope receipts that only
    # exist in the event ledger. A later manual re-creation starts a new history.
    now = stamp(store.clock())
    event_ids = json.dumps(sorted(all_ids))
    demand_keys = json.dumps(sorted(keys))
    db.execute("""INSERT INTO events(entity,action,product_id,month,entity_key,before_json,after_json,
                    owner,reason,notes,recorded_at,operation_id)
        SELECT e.entity,'delete',e.product_id,e.month,e.entity_key,e.after_json,'{}',?,'删除车型','',?,?
        FROM events e JOIN (
            SELECT MAX(id) latest FROM business_events
            WHERE (entity IN ('plan','receipt') AND product_id IN (SELECT value FROM json_each(?)))
               OR (entity='demand' AND product_id IN (SELECT value FROM json_each(?)))
            GROUP BY entity,entity_key
        ) last ON e.id=last.latest WHERE e.action!='delete'""", (owner, now, operation_id, event_ids, demand_keys))
    for table in ("plans", "shipments"):
        db.execute(f"DELETE FROM {table} WHERE product_id IN (SELECT value FROM json_each(?))", (event_ids,))
    db.execute("DELETE FROM demand_plans WHERE model_key IN (SELECT value FROM json_each(?))", (demand_keys,))
    db.execute("DELETE FROM product_catalog WHERE id IN (SELECT value FROM json_each(?))", (event_ids,))
