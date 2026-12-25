"""Model-month receipt actuals shared by planning and matching."""
import json
import uuid

from .committee import _model_groups, _model_key
from .plan_scope import is_model_plan
from .store import ConflictError, ValidationError, receipt_status, stamp


def applies(product, month):
    return (product.get("start_month") or "") <= month <= (product.get("end_month") or "9999-12")


def combined(rows):
    present = [row for row in rows if row]
    known = [row for row in present if row["quantity"] is not None]
    return {
        "quantity": sum(row["quantity"] for row in known) if known and len(known) == len(rows) else None,
        "status": "pending" if any(row["status"] == "pending" for row in present) else "settled",
        "revision": max((row["revision"] for row in present), default=0),
        "source": " / ".join(sorted({row["source"] for row in present if row.get("source")})),
        "batch": "",
    }


def confirmed_quantity(record):
    if record and receipt_status(record["status"]) == "settled":
        return record["quantity"]
    return None


def _aggregate_receipts(groups, by_id, totals, versions, months):
    result = {}
    # Compute single generations before summaries, so parent totals can override their members.
    ordered = sorted(groups.items(), key=lambda item: any(p.get("summary_generation") for p in item[1]))
    for key, ps in ordered:
        parent = next((p for p in ps if p.get("summary_generation")), None)
        for period in months:
            value = totals.get((key, period))
            if parent:
                if value is None:
                    children = {_model_key(by_id[i]) for i in parent.get("summary_member_product_ids", []) if i in by_id
                                 and (applies(by_id[i], period) or (i, period) in versions or (_model_key(by_id[i]), period) in totals)}
                    rows = [result.get((child, period)) for child in children]
                    if parent.get("missing_member_generations"):
                        rows.append(None)
                    value = combined(rows)
            else:
                vrows = [versions.get((p["id"], period)) for p in ps if not is_model_plan(p)
                         and (applies(p, period) or (p["id"], period) in versions)]
                latest_version_rev = max((row["revision"] for row in vrows if row), default=0)
                if value is None or latest_version_rev > value["revision"]:
                    value = combined(vrows)
            if value["revision"]:
                result[key, period] = {**value, "model_key": key, "month": period}
    return result


def receipt_indexes_from_rows(rows, sales):
    """Build model and version receipt indexes from frozen snapshot receipt rows."""
    groups = _model_groups(sales)
    by_id = {p["id"]: p for ps in groups.values() for p in ps}
    versions, totals = {}, {}
    months = set()
    for idx, data in enumerate(rows, 1):
        pid = data.get("product_id")
        period = data.get("month")
        product = by_id.get(pid)
        if not product or not period or data.get("quantity") is None:
            continue
        row = {"quantity": data["quantity"], "source": data.get("source") or "",
               "status": receipt_status(data.get("status") or "settled"),
               "batch": data.get("batch", ""), "revision": data.get("revision") or idx}
        if data.get("scope") == "model" or is_model_plan(product):
            key = (_model_key(product), period)
            if key not in totals or row["revision"] >= totals[key]["revision"]:
                totals[key] = row
        else:
            key = (product["id"], period)
            if key not in versions or row["revision"] >= versions[key]["revision"]:
                versions[key] = row
        months.add(period)
    return _aggregate_receipts(groups, by_id, totals, versions, months), versions


def receipt_indexes(store, sales, month=None):
    """Read the latest model and version receipts from the same ledger snapshot."""
    groups = _model_groups(sales)
    by_id = {p["id"]: p for ps in groups.values() for p in ps}
    versions, totals = {}, {}
    months = set()
    subquery = """SELECT MAX(id) FROM business_events WHERE (entity='receipt' OR
        (entity='plan' AND reason='按实际入库量修正' AND month < substr(recorded_at,1,7)
         AND (json_extract(after_json,'$.actual_receipt') IS NOT NULL OR
              json_extract(after_json,'$.sop') IS NOT json_extract(before_json,'$.sop'))))"""
    if month:
        subquery += " AND month=?"
    subquery += " GROUP BY entity, entity_key"
    query = f"SELECT id, entity, action, month, product_id, after_json FROM business_events WHERE id IN ({subquery}) ORDER BY id"
    for event in store.db.execute(query, (month,) if month else ()):
        if event["action"] == "delete":
            continue
        product = by_id.get(event["product_id"])
        if not product:
            continue
        data = json.loads(event["after_json"] or "{}")
        if not data:
            continue
        period = event["month"]
        receipt = event["entity"] == "plan"
        if not receipt and "quantity" not in data:
            continue
        row = {"quantity": data["sop"] if receipt else data["quantity"],
               "source": "SOP入库" if receipt else data["source"], "status": "settled" if receipt else receipt_status(data["status"]),
               "batch": data.get("batch", ""), "revision": event["id"]}
        if data.get("scope") == "model" or is_model_plan(product):
            totals[_model_key(product), period] = row
        else:
            versions[product["id"], period] = row
        months.add(period)

    return _aggregate_receipts(groups, by_id, totals, versions, months), versions


def actuals(store, sales, month=None):
    models, _ = receipt_indexes(store, sales, month)
    return models


def confirmed_plan_cells(store, sales):
    """Stable product IDs with confirmed receipts, even outside their current lifecycle."""
    models, versions = receipt_indexes(store, sales)
    cells = {key for key, record in versions.items() if confirmed_quantity(record) is not None}
    anchors = {key: [p["id"] for p in products if is_model_plan(p)]
               for key, products in _model_groups(sales).items()}
    for (model, month), record in models.items():
        if confirmed_quantity(record) is not None:
            cells.update((pid, month) for pid in anchors.get(model, ()))
    return cells


def save_models(store, body):
    with store.lock:
        store.ensure_daily_snapshots()
        sales = store.read_sales()
        groups = _model_groups(sales)
        catalog = {p["id"]: p for ps in groups.values() for p in ps}
        changes = body.get("changes")
        if not isinstance(changes, list) or not 1 <= len(changes) <= 20000:
            raise ValidationError("请提供1至20000条实绩。")
        normalized = []
        for item in changes:
            key = item.get("model_key") if isinstance(item, dict) else None
            if not isinstance(key, str) or key not in groups:
                raise ValidationError("未找到对应的车型年款，请刷新后核对。")
            anchor = min(groups[key], key=lambda p: (not is_model_plan(p), p["id"]))
            normalized.append({**item, "product_id": anchor["id"]})
        prepared, owner, _, _ = store._changes({**body, "changes": normalized}, "receipt", products=catalog)
        store.db.execute("BEGIN IMMEDIATE")
        try:
            baseline = actuals(store, sales)
            now = stamp(store.clock())
            operation_id = uuid.uuid4().hex
            for (pid, period), row in prepared:
                key = _model_key(catalog[pid])
                before = baseline.get((key, period))
                if row["revision"] != (before["revision"] if before else 0):
                    raise ConflictError([{"model_key": key, "month": period, "current": before}])
                # Keep legacy provenance per cell, never copy it from a different model or month.
                if before and not row["source"] and before["source"] in ("SP", "IoC"):
                    row["source"] = before["source"]
                row.update(scope="model", brand=catalog[pid]["brand"], model=catalog[pid]["model"])
                store.db.execute("""INSERT INTO events(entity,action,product_id,month,entity_key,before_json,
                    after_json,owner,reason,notes,recorded_at,operation_id) VALUES ('shipment',?,?,?,?,?,?,?,'','',?,?)""",
                    ("update" if before else "create", pid, period, json.dumps(["model", pid, period]),
                     json.dumps(before) if before else None, json.dumps(row, ensure_ascii=False), owner, now, operation_id))
            store.db.execute("COMMIT")
        except Exception:
            store.db.execute("ROLLBACK")
            raise
        return {"ok": True, "saved_count": len(prepared)}
