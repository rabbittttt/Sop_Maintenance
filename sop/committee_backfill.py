"""Reconstruct one completed SOP save using only versioned data, then tag it atomically."""

import json
import uuid

from . import committee
from .plan_scope import plan_total
from .source_rules import project_generation_hierarchy, project_generation_sources
from .store import TZ, ValidationError, horizon, stamp, text_field


def saved_context(db, op, saved_at):
    """Use the exact catalog and rules pinned to the original plan operation."""
    versions = db.execute("SELECT * FROM plan_save_versions WHERE operation_id=?", (op,)).fetchone()
    own_catalog = db.execute("SELECT MAX(id) FROM catalog_versions WHERE operation_id=?", (op,)).fetchone()[0]

    def version(table, key, own=None):
        version_id = own or (versions[key] if versions else None)
        if version_id:
            row = db.execute(f"SELECT id, payload FROM {table} WHERE id=?", (version_id,)).fetchone()
        elif not versions:
            # Older batches predate the context pointers but retain timestamped versions.
            rows = db.execute(f"""SELECT id, recorded_at FROM {table} WHERE recorded_at<=?
                                  ORDER BY recorded_at DESC,id DESC LIMIT 2""", (saved_at,)).fetchall()
            if len(rows) == 2 and rows[0]["recorded_at"] == rows[1]["recorded_at"] == saved_at:
                raise ValidationError("同一时刻存在多个历史版本，无法确定原保存使用的车型或规则。")
            row = rows and db.execute(f"SELECT id, payload FROM {table} WHERE id=?", (rows[0]["id"],)).fetchone()
        else:
            row = None
        if not row:
            raise ValidationError("该次保存缺少历史车型目录、规则或计划设置，无法核对原车型。")
        return row["id"], json.loads(row["payload"])

    catalog_id, catalog = version("catalog_versions", "catalog_id", own_catalog)
    rules_id, groups = version("generation_rules_versions", "rules_id")
    settings_id, settings = version("settings_versions", "settings_id")
    rules = {"groups": groups}
    if settings.get("generation_mode") == "summary":
        sales, _ = project_generation_hierarchy({"products": catalog}, rules)
    else:
        sales, _ = project_generation_sources(
            {"products": [p for p in catalog if not p.get("summary_generation")]}, "detail", rules)

    return catalog_id, rules_id, settings_id, settings, sales


def _source(store, event_id):
    db = store.db
    if (not isinstance(event_id, (str, int)) or not str(event_id).isascii()
            or not str(event_id).isdigit() or len(str(event_id)) > 19 or int(event_id) >= 2**63):
        raise ValidationError("原保存记录编号无效。")
    event = db.execute("""SELECT id, recorded_at, owner, operation_id FROM events
        WHERE id=? AND entity='plan' AND action!='delete'""", (int(event_id),)).fetchone()
    if not event:
        raise ValidationError("未找到可追溯的 SOP 保存批次。")
    op, saved_at = event["operation_id"], event["recorded_at"]
    if (op or "").startswith("correct:"):
        raise ValidationError("请在原计划记录上补标计委。")
    if op:
        where, args = "operation_id=?", (op,)
    else:
        # Match operations._page_keys for saves predating operation IDs. Never
        # combine repeated writes to the same cell under a coarse timestamp.
        where = "operation_id IS NULL AND recorded_at=? AND owner=?"
        args = (saved_at, event["owner"])
        ambiguous = db.execute(f"""SELECT COUNT(*) != COUNT(DISTINCT entity_key)
            FROM events WHERE entity='plan' AND {where}""", args).fetchone()[0]
        if ambiguous or db.execute("""SELECT 1 FROM committee_decisions WHERE operation_id IS NULL
                                     AND recorded_at=? AND owner=?""", args).fetchone():
            raise ValidationError("该条旧记录的保存批次或计委标签无法唯一确定。")
    last, first_month, last_month = db.execute(f"""SELECT MAX(id), MIN(month), MAX(month)
        FROM events WHERE {where} AND entity='plan' AND action!='delete'""", args).fetchone()
    if last != event["id"]:
        raise ValidationError("请选择完整的 SOP 保存批次。")
    if db.execute("""SELECT 1 FROM committee_decisions WHERE operation_id=?
                     UNION ALL SELECT 1 FROM committee_backfills WHERE event_id=?""", (op, last)).fetchone():
        raise ValidationError("该次保存已有计委标签，请刷新操作记录。")

    catalog_id, rules_id, settings_id, settings, sales = saved_context(db, op, saved_at)

    # Event IDs order transactions even if the wall clock has not advanced.
    rows = db.execute("""WITH latest AS (
        SELECT MAX(id) AS id FROM events WHERE entity='plan' AND id<=? GROUP BY product_id, month)
        SELECT e.after_json FROM latest JOIN events e ON latest.id=e.id
        WHERE e.action!='delete' ORDER BY e.product_id, e.month""", (last,))
    plans = [json.loads(row[0]) for row in rows]
    plan_index = {(p["product_id"], p["month"]): p for p in plans}
    # Apply earlier dated entries and corrections that were effective by the save day
    # so backfilling uses the same corrected timeline as snapshots.
    save_day = saved_at[:10]
    for overlay in db.execute("""SELECT product_id, month, plan_json FROM dated_plan_inputs
            WHERE recorded_at<=? AND effective_day<=? AND overlay_end>?
            ORDER BY recorded_at, batch_id""", (saved_at, save_day, save_day)):
        key = overlay["product_id"], overlay["month"]
        if key in plan_index:
            plan_index[key]["sop"] = json.loads(overlay["plan_json"])["sop"]
    for overlay in db.execute("""SELECT product_id, month, sop, voided FROM current_input_edits
            WHERE origin_at<=? AND effective_day<=? AND overlay_end>? AND source!=?
            ORDER BY effective_day, origin_at, ordinal""",
            (saved_at, save_day, save_day, op or f"event:{last}")):
        key = overlay["product_id"], overlay["month"]
        if key in plan_index and not overlay["voided"]:
            plan_index[key]["sop"] = overlay["sop"]
    # Replaying an amended save must use the corrected quantities, never the
    # immutable input that was identified as erroneous.
    source = op or f"event:{last}"
    edits = db.execute("SELECT product_id,month,sop,voided FROM current_input_edits WHERE source=?",
                       (source,)).fetchall()
    if edits:
        adjusted = {(e["product_id"],e["month"]):e["sop"] for e in edits}
        for plan in plans:
            key = plan["product_id"],plan["month"]
            if key in adjusted:
                plan["sop"] = adjusted[key]
        active = db.execute("""SELECT 1 FROM plan_input_history WHERE source=? LIMIT 1""", (source,)).fetchone()
        if not active:
            raise ValidationError("这笔计划已作废。")
    if not plans or any(not {"product_id", "month", "sop"} <= row.keys() for row in plans):
        raise ValidationError("该次保存的历史计划明细不完整。")
    month = saved_at[:7]
    months = committee.plan_months(month, horizon(month, settings.get("bridge_m6", True)), sales, plans)
    meta = {"event": last, "owner": event["owner"], "recorded_at": saved_at, "operation_id": op,
            "base_revision": f"{last}:{catalog_id}:{rules_id}:{settings_id}:" + str(
                db.execute("SELECT MAX(id) FROM plan_corrections WHERE source=?", (source,)).fetchone()[0] or 0), "months": months,
            "start_month": first_month, "end_month": last_month}
    return meta, sales, plans


def preview(store, event_id):
    with store.lock:
        meta, sales, plans = _source(store, event_id)
    groups = committee._model_groups(sales)
    selected = committee._selected_groups({"scope": "all"}, groups, groups)
    inputs = committee.contributors(groups, selected)
    index = {(p["product_id"], p["month"]): p for p in plans}
    models = []
    for key, products in selected.items():
        model = products[0]
        models.append({"value": key, "brand": model["brand"], "model": model["model"],
                       "parent": model.get("parent_generation"), "summary": bool(model.get("summary_generation")),
                       "amounts": {m: plan_total(inputs[key], m, index) for m in meta["months"]}})
    return {**meta, "models": models}


def confirm(store, body, actor):
    owner = text_field(actor, "补标人", 100)
    if not owner or set(body) - {"event", "owner", "committee"}:
        raise ValidationError("请核对补标人和保存批次。")
    with store.lock:
        store.db.execute("BEGIN IMMEDIATE")
        try:
            meta, sales, plans = _source(store, body.get("event"))
            now = stamp(store.clock().astimezone(TZ))
            request = committee.validate_request(body.get("committee"), store, sales, now[:7],
                                                 meta["months"][-1], historical=meta)
            if not request["meeting_date"]:
                raise ValidationError("请选择实际决议日期。")
            decision = committee.capture(store, request, sales, sales, owner, now,
                                         operation_id=uuid.uuid4().hex, historical_plans=plans)
            store.db.execute("INSERT INTO committee_backfills(event_id,decision_id) VALUES (?,?)",
                             (meta["event"], decision["id"]))
            store.db.commit()
            return {"ok": True, "committee": decision}
        except Exception:
            store.db.rollback()
            raise
