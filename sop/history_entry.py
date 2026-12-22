"""Explicitly dated, model-level history. No writes to current SOP or its event ledger."""
from datetime import date
import hashlib
import json
import uuid

from . import committee
from .plan_scope import MODEL_PLAN_LABEL, is_model_plan
from .store import TZ, ValidationError, cutoff_for, quantity, stamp, text_field, validate_month


def _freeze(sales, changes, owner, now, reason):
    groups = committee._model_groups(sales)
    products = [dict(p) for group in groups.values() for p in group]
    anchors = {}
    cells = {}
    plans = []
    for i, change in enumerate(changes, 1):
        if not isinstance(change, dict) or set(change) != {"model_key", "month", "quantity"}:
            raise ValidationError(f"第 {i} 项补录格式无效。")
        key = change["model_key"]
        if not isinstance(key, str) or key not in groups:
            raise ValidationError(f"第 {i} 项车型年款未找到，请刷新后核对。")
        month = validate_month(change["month"])
        if month in cells.setdefault(key, set()):
            raise ValidationError(f"第 {i} 项车型和月份重复。")
        cells[key].add(month)
        if key not in anchors:
            totals = [p for p in groups[key] if is_model_plan(p)]
            if len(totals) > 1:
                raise ValidationError(f"第 {i} 项车型总量不唯一。")
            if totals:
                anchors[key] = totals[0]["id"]
            else:
                # Version-only models get an anchor inside this frozen payload only.
                p = groups[key][0]
                anchor = "history_model_" + uuid.uuid5(uuid.NAMESPACE_URL, key).hex
                products.append({**p, "id": anchor, "version": MODEL_PLAN_LABEL, "plan_level": "model",
                                 "name": f"{p['brand']} {p['model']} {MODEL_PLAN_LABEL}",
                                 "source_ids": [], "source_backed": False, "source_version": ""})
                anchors[key] = anchor
        plans.append({"product_id": anchors[key], "month": month, "sop": quantity(change["quantity"], False),
                      "forecast": None, "actual_receipt": None, "owner": owner, "updated_at": now,
                      "reason": reason, "notes": "", "revision": 1})
    # Retain the association when a member only had version rows in the live catalog.
    for product in products:
        if product.get("summary_generation"):
            product["summary_member_product_ids"] = [p["id"] for p in products
                if p.get("parent_generation") == product["summary_generation"]]
    return products, plans, cells


def _snapshot(store, body, products, plans, owner, now, rules):
    day = body.get("business_date")
    try:
        business = date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ValidationError("请填写有效的版本日期。") from None
    if day != business.isoformat() or day > now[:10] or business.year < 1900:
        raise ValidationError("版本日期无效或晚于今天。")
    cutoff = stamp(cutoff_for(business)) if day < now[:10] else now
    for plan in plans:
        plan["recorded_at"] = now
        plan["updated_at"] = day
    label = text_field(body.get("label"), "版本名称", 100)
    label = day + " · " + (label or "SOP计划")
    payload = {"plans": plans, "products": products, "sales": [], "receipts": [], "demand_plans": [],
               "generation_rules": rules, "meta": {"snapshot_cutoff_at": cutoff, "owner": owner,
                   "sales_available_at_cutoff": False, "months": sorted({p["month"] for p in plans})}}
    row = store.db.execute("""INSERT INTO snapshots
        (business_date,cutoff_at,created_at,kind,label,plan_count,payload)
        VALUES (?,?,?,'backfill',?,?,?)""",
        (day, cutoff, now, label, len(plans), json.dumps(payload, ensure_ascii=False)))
    return {"snapshot_id": row.lastrowid}


def _decision(store, body, products, plans, cells, owner, now, request_id):
    months = sorted({p["month"] for p in plans})
    sales = {"products": products}
    fields = body.get("committee")
    if not isinstance(fields, dict) or set(fields) != {"level", "period", "meeting_no", "meeting_date"}:
        raise ValidationError("请核对计委级别、期次、次数和实际决议日期。")
    req = committee.validate_request({
        **fields, "scope": "models", "model_keys": list(cells), "base_revision": body["base_revision"],
        "start_month": months[0], "end_month": months[-1]},
        store, sales, now[:7], months[-1], historical={"months": months, "base_revision": committee.revision(store)})
    previous = store.db.execute("""SELECT t.meeting_date,a.model_key,a.month
        FROM committee_decisions d JOIN committee_dates t ON t.id=d.id
        JOIN committee_amounts a ON a.decision_id=d.id
        WHERE d.period=? AND d.level=? AND d.meeting_no=?""",
        (req["period"], req["level"], req["meeting_no"]))
    for day, key, month in previous:
        if day and day != req["meeting_date"]:
            raise ValidationError("同次计委已有其他决议日期，请核对期次和会议次数。")
        if month in cells.get(key, ()):
            raise ValidationError(f"同次计委已包含 {month} 的该车型，请核对已有决议。")
    result = committee.capture(store, req, sales, sales, owner, now, operation_id=request_id,
                               historical_plans=plans, explicit_months=cells)
    return {"decision_id": result["id"]}


def save(store, body, actor):
    owner = text_field(actor, "维护人", 100)
    kind = body.get("kind")
    changes = body.get("changes")
    if not owner or kind not in ("sop", "committee"):
        raise ValidationError("请核对补录类型和维护人。")
    allowed = {"owner", "kind", "request_id", "changes", "base_revision", "generation_signature"}
    allowed.update({"business_date", "label"} if kind == "sop" else {"committee"})
    if set(body) - allowed or not isinstance(changes, list) or not 1 <= len(changes) <= 20000:
        raise ValidationError("请核对补录字段并提供 1 至 20000 条数量。")
    try:
        request_id = "history:" + str(uuid.UUID(str(body.get("request_id"))))
    except ValueError:
        raise ValidationError("补录请求编号无效。") from None
    digest = hashlib.sha256(json.dumps({**body, "owner": owner}, sort_keys=True).encode()).hexdigest()
    with store.lock:
        sales = store.read_sales()
        store.db.execute("BEGIN IMMEDIATE")
        try:
            previous = store.db.execute("SELECT digest,result FROM grid_batch_requests WHERE request_id=?",
                                        (request_id,)).fetchone()
            if previous:
                if previous["digest"] != digest:
                    raise ValidationError("该请求已保存，请重新打开补录窗口。")
                store.db.rollback()
                return json.loads(previous["result"])
            signature = sales["generation_view"]["signature"]
            if body.get("base_revision") != committee.revision(store) or body.get("generation_signature") != signature:
                raise ValidationError("车型、规则或计划已更新，请刷新后核对补录数据。")
            now = stamp(store.clock().astimezone(TZ))
            reason = "补录SOP计划" if kind == "sop" else "补录计委决策"
            products, plans, cells = _freeze(sales, changes, owner, now, reason)
            if kind == "sop":
                view = sales["generation_view"]
                groups = {}
                if view["hierarchy"]:
                    row = store.db.execute("""SELECT payload FROM generation_rules_versions
                        WHERE signature=? ORDER BY id DESC LIMIT 1""", (view["rule_signature"],)).fetchone()
                    groups = json.loads(row[0])
                result = _snapshot(store, body, products, plans, owner, now,
                                   {"signature": view["rule_signature"], "groups": groups})
            else:
                result = _decision(store, body, products, plans, cells, owner, now, request_id)
            result.update(ok=True, saved_count=len(plans))
            store.db.execute("INSERT INTO grid_batch_requests(request_id,digest,result,created_at) VALUES (?,?,?,?)",
                             (request_id, digest, json.dumps(result), now))
            store.db.commit()
            return result
        except Exception:
            store.db.rollback()
            raise
