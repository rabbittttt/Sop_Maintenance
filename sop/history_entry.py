"""Backfill missing decisions and correct explicitly identified quantities atomically."""
import hashlib
import json
import uuid

from . import committee, corrections
from .plan_scope import MODEL_PLAN_LABEL, is_model_plan
from .store import TZ, ValidationError, horizon, month_add, quantity, stamp, text_field, validate_month


def _prepare(sales, changes, owner, now):
    groups = committee._model_groups(sales)
    products = [dict(p) for group in groups.values() for p in group]
    anchors = {}
    cells = {}
    edits = {}
    plans = []
    fields = {"model_key", "month", "quantity"}
    for i, change in enumerate(changes, 1):
        if not isinstance(change, dict) or set(change) not in (fields, fields | {"decision_id", "previous"}):
            raise ValidationError(f"第 {i} 项补录格式无效。")
        key = change["model_key"]
        if not isinstance(key, str) or key not in groups:
            raise ValidationError(f"第 {i} 项车型年款未找到，请刷新后核对。")
        month = validate_month(change["month"])
        if month in cells.setdefault(key, set()):
            raise ValidationError(f"第 {i} 项车型和月份重复。")
        cells[key].add(month)
        if "decision_id" in change:
            did = change["decision_id"]
            if type(did) is not int or did < 1:
                raise ValidationError(f"第 {i} 项原计委记录编号无效。")
            edits[key, month] = did, quantity(change["previous"], False), quantity(change["quantity"], False)
            continue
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
                      "reason": "补录计委决策", "notes": "", "revision": 1})
    # Retain the association when a member only had version rows in the live catalog.
    for product in products:
        if product.get("summary_generation"):
            product["summary_member_product_ids"] = [p["id"] for p in products
                if p.get("parent_generation") == product["summary_generation"]]
    return products, plans, cells, edits


def _decision(store, body, sales, owner, now, request_id, admin):
    products, plans, cells, edits = _prepare(sales, body["changes"], owner, now)
    months = sorted({month for group in cells.values() for month in group})
    sales = {"products": products}
    fields = body.get("committee")
    required = {"level", "period", "meeting_no", "meeting_date"}
    allowed = required | {"scope", "brands", "model_keys"}
    if not isinstance(fields, dict) or not required <= fields.keys() <= allowed:
        raise ValidationError("请核对计委级别、期次、次数、实际决议日期和决策范围。")
    # Clients predating the scope selector only supplied the four meeting fields.
    if fields.keys() == required:
        fields = {**fields, "scope": "models", "model_keys": list(cells)}
    if not plans and not fields["meeting_date"]:
        # A quantity correction can retain an undated original decision.
        fields = {k: v for k, v in fields.items() if k != "meeting_date"}
    req = committee.validate_request({
        **fields, "base_revision": body["base_revision"],
        "start_month": months[0], "end_month": months[-1]},
        store, sales, now[:7], months[-1], historical={"months": months, "base_revision": committee.revision(store)})
    # Historic entries can cover retired models. Only the explicitly filled cells are frozen.
    if req["scope"] != "all":
        groups = committee._model_groups(sales)
        if req["scope"] == "brands":
            brands = set(req["brands"])
            if brands - {group[0]["brand"] for group in groups.values()}:
                raise ValidationError("所选计委品牌已不在车型目录中。")
            selected = {key for key, group in groups.items() if group[0]["brand"] in brands}
        else:
            selected = set(req["model_keys"])
            if selected - groups.keys():
                raise ValidationError("所选计委车型已不在车型目录中。")
        if cells.keys() - selected:
            raise ValidationError("补录车型超出所选计委决策范围。")
    # The selected calendar can start before the first nonblank cell.
    start = validate_month(body.get("plan_start", req["period"]))
    if "plan_end" in body:
        end = validate_month(body["plan_end"])
        if end < start:
            raise ValidationError("计划止月不能早于计划起月。")
    else:
        end = month_add(start, 6) if req["level"] == 3 else horizon(start)
    if months[0] < start or months[-1] > end:
        raise ValidationError(f"补录的计划月份须在 {start} 至 {end} 内。")
    grouped = _resolve_edits(store, req, sales, cells, edits)
    saved = {}
    if grouped:
        reason = text_field(body.get("reason"), "更正原因", 500)
        if not reason:
            raise ValidationError("请填写更正原因。")
        skipped = 0
        for did, batch in grouped.items():
            correction = corrections.edit_committee_cells(store, did, batch, owner, admin, reason, from_entry=True)
            skipped += correction["identity_skipped"]
        saved.update(corrected_count=len(edits), identity_skipped=skipped)
    if plans:
        additions = {key: {month for month in group if (key, month) not in edits} for key, group in cells.items()}
        result = committee.capture(store, req, sales, sales, owner, now, operation_id=request_id,
                                   historical_plans=plans, explicit_months={k: v for k, v in additions.items() if v})
        saved["decision_id"] = result["id"]
    return saved


def _resolve_edits(store, req, sales, cells, edits):
    """Validate the merged meeting and map each edit back to a single frozen model."""
    previous = [
        row for row in store.db.execute("""SELECT t.meeting_date,a.model_key,a.month,a.sop,d.id,
            d.scope,d.brands,d.model_keys,COALESCE(r.payload,d.payload) AS payload
            FROM committee_decisions d
            LEFT JOIN revised_decisions r ON r.decision_id=d.id
            JOIN committee_dates t ON t.id=d.id
            JOIN valid_committee_amounts a ON a.decision_id=d.id
            WHERE d.period=? AND d.level=? AND d.meeting_no=?""",
            (req["period"], req["level"], req["meeting_no"]))
        if committee.decision_brand(req["level"], row["scope"], row["brands"], row["model_keys"]) == req["brand"]
    ]
    current_groups = committee._model_groups(sales)
    catalog_by_id = {p["id"]: key for key, group in current_groups.items() for p in group}
    aliases = dict(committee.model_aliases((row["model_key"] for row in previous), current_groups))
    seen_decisions = set()
    for row in previous:
        did = row["id"]
        if did in seen_decisions or not row["payload"]:
            continue
        seen_decisions.add(did)
        try:
            frozen_groups = committee._model_groups(json.loads(row["payload"]))
        except (TypeError, ValueError):
            continue
        for old_key, new_key in committee.model_mapping(frozen_groups, catalog_by_id).items():
            if old_key != new_key and old_key not in aliases:
                aliases[old_key] = new_key
    sources = {}
    for row in previous:
        day, key, month, sop, did = row["meeting_date"], row["model_key"], row["month"], row["sop"], row["id"]
        if day and day != req["meeting_date"]:
            raise ValidationError("同次计委已有其他决议日期，请核对期次和会议次数。")
        current = aliases.get(key, key)
        if sop is not None and month in cells.get(current, ()):
            if (current, month) not in edits:
                raise ValidationError(f"同次计委已包含 {month} 的该车型，请核对已有决议。")
            sources.setdefault((current, month), []).append((did, key))

    grouped = {}
    for pair, (did, before, after) in edits.items():
        matches = sources.get(pair, [])
        if len(matches) != 1 or matches[0][0] != did:
            raise ValidationError("计委数量来源不唯一或原记录已变化，请在历史快照中核对。")
        frozen_key, month = matches[0][1], pair[1]
        grouped.setdefault(did, {})[frozen_key, month] = before, after
    return grouped


def save(store, body, actor, *, admin=False):
    owner = text_field(actor or body.get("owner"), "维护人", 100)
    changes = body.get("changes")
    if body.get("kind") != "committee":
        raise ValidationError("计划量仅支持补录计委决策量。")
    if not owner:
        raise ValidationError("请填写维护人。")
    allowed = {"owner", "kind", "request_id", "changes", "base_revision", "generation_signature",
               "committee", "plan_start", "plan_end", "reason"}
    if set(body) - allowed or not isinstance(changes, list) or not 1 <= len(changes) <= 20000:
        raise ValidationError("请核对补录字段并提供 1 至 20000 条数量。")
    try:
        request_id = "history:" + str(uuid.UUID(str(body.get("request_id"))))
    except ValueError:
        raise ValidationError("补录请求编号无效。") from None
    digest = hashlib.sha256(json.dumps({**body, "owner": owner}, sort_keys=True).encode()).hexdigest()
    with store.lock:
        if any(isinstance(row, dict) and "decision_id" in row for row in changes):
            if not actor:
                raise corrections.CorrectionDenied()
            store.ensure_daily_snapshots()
        sales = store.read_sales()
        store.db.execute("BEGIN IMMEDIATE")
        try:
            previous = store.db.execute("SELECT digest,result FROM grid_batch_requests WHERE request_id=?",
                                        (request_id,)).fetchone()
            if previous:
                if previous["digest"] != digest:
                    raise ValidationError("该请求已保存，请重新打开补录窗口。")
                store.db.rollback()
                return committee.saved_result(previous["result"])
            signature = sales["generation_view"]["signature"]
            if body.get("base_revision") != committee.revision(store) or body.get("generation_signature") != signature:
                raise ValidationError("车型、规则或计划已更新，请刷新后核对补录数据。")
            now = stamp(store.clock().astimezone(TZ))
            result = _decision(store, body, sales, owner, now, request_id, admin)
            result.update(ok=True, saved_count=len(changes))
            store.db.execute("INSERT INTO grid_batch_requests(request_id,digest,result,created_at) VALUES (?,?,?,?)",
                             (request_id, digest, json.dumps(result), now))
            store.db.commit()
            return result
        except Exception:
            store.db.rollback()
            raise
