"""Atomic, revision-checked saves for the editable planning grid."""
import hashlib
import json
import re
import uuid

from . import committee, dated_plans
from .plan_scope import MODEL_PLAN_LABEL, is_model_plan
from .receipt_actuals import confirmed_quantity, receipt_indexes

from .source_rules import generation_display_model, normalize_generation, project_generation_sources, generation_parent
from .store import (ConflictError, ModelAdminRequired, TZ, ValidationError, catalog_name_key, display_version,
                       horizon, product_display_model, quantity, stamp, text_field, validate_month)


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError("修订号必须为非负整数，请刷新表格后重试。")
    return value


def save_grid_batch(store, body, *, can_manage_models=True):
    allowed = {"request_id", "owner", "reason", "notes", "generation_mode", "generation_rule_signature",
               "changes", "catalog_changes", "entries", "committee", "historical_receipt_correction", "model_groups",
               "model_deletions", "data_revision"}
    if not isinstance(body, dict) or set(body) - allowed:
        raise ValidationError("表格批量维护请求格式无效。")
    deletions = body.get("model_deletions", [])
    if not isinstance(deletions, list) or len(deletions) > 2000:
        raise ValidationError("请核对要删除的车型。")
    if deletions and not can_manage_models:
        raise ModelAdminRequired("删除车型需要车型管理员权限。")
    if deletions and not isinstance(body.get("data_revision"), str):
        raise ValidationError("缺少删除前的数据版本，请刷新表格后重试。")
    try:
        if not isinstance(body.get("request_id"), str):
            raise ValueError()
        request_id = str(uuid.UUID(body["request_id"]))
        digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                          separators=(",", ":")).encode("utf-8")).hexdigest()
    except (ValueError, TypeError, AttributeError):
        raise ValidationError("保存请求编号或内容无效，请重新开始批量维护。")
    owner = text_field(body.get("owner"), "维护人", 100)
    if not owner:
        raise ValidationError("请填写维护人。")
    reason = text_field(body.get("reason") or "网页批量维护", "变更原因")
    notes = text_field(body.get("notes"), "备注", 5000)
    receipt_month = validate_month(body["historical_receipt_correction"]) if "historical_receipt_correction" in body else None
    changes, edits, entries = (body.get(field, []) for field in ("changes", "catalog_changes", "entries"))
    if any(not isinstance(value, list) or len(value) > limit
           for value, limit in ((changes, 20000), (edits, 2000), (entries, 2000))):
        raise ValidationError("批量维护内容过多或格式无效。")

    with store.lock:
        receipt = store.db.execute("SELECT digest,result FROM grid_batch_requests WHERE request_id=?", (request_id,)).fetchone()
        if receipt:
            if receipt["digest"] != digest:
                raise ValidationError("同一保存编号不能用于不同修改，请重新保存。")
            return committee.saved_result(receipt["result"])
        store.ensure_daily_snapshots()
        sales = store.read_sales()
        view = sales.get("generation_view", {})
        if (body.get("generation_mode") != view.get("mode")
                or body.get("generation_rule_signature") != view.get("rule_signature")):
            raise ValidationError("代际范围或共享规则已变化，请重新加载表格后核对修改。")
        visible = {p["id"]: p for p in sales["products"] + sales.get("generation_members", {}).get("products", [])}
        raw = {p["id"]: p for p in store._catalog_items()}
        rules = store._generation_rules()
        if rules["signature"] != view.get("rule_signature"):
            raise ValidationError("共享规则正在变化，请重新加载表格后重试。")
        current = store.clock().astimezone(TZ)
        current_month, recorded_at = current.strftime("%Y-%m"), stamp(current)

        def editable(pid):
            if not isinstance(pid, str) or pid not in visible:
                raise ValidationError("版本不在当前表格范围内，请刷新后重试。")
            if visible[pid].get("read_only"):
                raise ValidationError("汇总代际只读，请切换至单代际维护。")
            if pid not in raw:
                raise ValidationError("版本不在当前目录内，请刷新后重试。")
            return raw[pid]

        store.db.execute("BEGIN IMMEDIATE")
        try:
            # Another service connection may have completed the same request
            # while this connection was waiting for its SQLite write lock.
            receipt = store.db.execute("SELECT digest,result FROM grid_batch_requests WHERE request_id=?", (request_id,)).fetchone()
            if receipt:
                if receipt["digest"] != digest:
                    raise ValidationError("同一保存编号不能用于不同修改，请重新保存。")
                result = committee.saved_result(receipt["result"])
                store.db.execute("COMMIT")
                return result
            latest_view = store.generation_view()
            if latest_view["signature"] != view["signature"]:
                raise ValidationError("代际范围或共享规则已变化，请重新加载表格后核对修改。")
            plan_end = horizon(current_month, store.settings()["bridge_m6"])
            decision = (committee.validate_request(body["committee"], store, sales, current_month, plan_end)
                        if "committee" in body else None)
            operation_id = uuid.uuid4().hex
            store._check_model_groups(body, can_manage_models)
            if deletions:
                if body["data_revision"] != store.data_revision():
                    raise ConflictError([{"kind": "catalog", "field": "model",
                                          "message": "数据已更新，请刷新后重新确认要删除的车型。"}])
                for group in deletions:
                    store._delete_model(group, owner, operation_id=operation_id)
                store._record_sales_version(store._read_source_sales())
            # A removed member cannot also be renamed or updated by this request.
            raw = {p["id"]: p for p in store._catalog_items()}
            model_baseline = store._model_catalog_baseline(can_manage_models, edits)
            conflicts, trusted_edits, touched = [], [], set()
            for change in edits:
                fields = {"id", "revision", "brand", "model", "version"}
                if isinstance(change, dict) and "active" in change:
                    raise ValidationError("请通过右上角「车型设置」停用或启用车型和版本。")
                if not isinstance(change, dict) or set(change) - fields:
                    raise ValidationError("版本行修改格式无效。")
                pid = change.get("id")
                prior = editable(pid)
                if pid in touched:
                    raise ValidationError("同一版本行不能重复提交。")
                touched.add(pid)
                if _revision(change.get("revision")) != prior["revision"]:
                    conflicts.append({"kind": "catalog", "product_id": pid, "current": prior})
                values = {field: change[field] for field in ("brand", "model", "version") if field in change}
                if prior.get("summary_generation") and any(value != prior.get(field) for field, value in values.items()):
                    raise ValidationError("汇总车型的名称和状态由共享规则维护，当前行仅维护计划数量。")
                if not values:
                    raise ValidationError("版本行未提供修改内容。")
                trusted = {"id": pid, "baseline": {field: prior.get(field) for field in values}, **values}
                trusted_edits.append(trusted)

            receipt_data = None

            def check_receipt(cell, product, month):
                nonlocal receipt_data
                if not receipt_month or month >= current_month:
                    if "receipt_revision" in cell:
                        raise ValidationError("仅历史入库修正可携带实绩修订号。")
                    return None
                if receipt_data is None:
                    receipt_data = receipt_indexes(store, sales)
                models, versions = receipt_data
                if is_model_plan(product):
                    record = models.get((committee._model_key(product), month))
                else:
                    record = versions.get((product.get("id"), month))
                if "receipt_revision" in cell and _revision(cell["receipt_revision"]) != (record["revision"] if record else 0):
                    raise ConflictError([{"kind": "receipt", "month": month, "current": record,
                                          "message": "入库实绩已更新，请刷新后核对。"}])
                return confirmed_quantity(record)

            ordinary, seen = [], set()
            for change in changes:
                if not isinstance(change, dict) or set(change) - {"receipt_revision"} != {"product_id", "month", "sop", "revision"}:
                    raise ValidationError("计划单元格修改格式无效。")
                pid = change.get("product_id")
                editable(pid)
                month = validate_month(change.get("month"))
                if month > plan_end:
                    raise ValidationError(f"{month}超出当前开放计划范围。")
                key = pid, month
                if key in seen:
                    raise ValidationError("同一个计划单元格不能重复提交。")
                seen.add(key)
                sop, revision = quantity(change["sop"]), _revision(change["revision"])
                previous = store.db.execute("SELECT * FROM plans WHERE product_id=? AND month=?", key).fetchone()
                previous = dict(previous) if previous else {}
                if revision != previous.get("revision", 0):
                    conflicts.append({"product_id": pid, "month": month, "current": previous or None})
                actual = check_receipt(change, visible[pid], month)
                if sop != previous.get("sop") or (receipt_month and month < current_month and sop is not None and sop != actual):
                    ordinary.append({"product_id": pid, "month": month, "sop": sop, "revision": revision,
                                     "forecast": previous.get("forecast"), "notes": previous.get("notes", notes)})
            if conflicts:
                raise ConflictError(conflicts)

            updated = store._merge_workbook_catalog(trusted_edits, None, recorded_at)
            catalog = {p["id"]: p for p in store._catalog_items()}
            names = {catalog_name_key({**p, "model": product_display_model(p)}) for p in catalog.values() if not p.get("summary_generation")}
            existing_models = {}
            if receipt_month and entries:
                for product in catalog.values():
                    projection = visible.get(product["id"])
                    if not projection or projection.get("read_only"):
                        continue
                    identity = catalog_name_key({**product, "model": product_display_model(product)})[:2]
                    existing_models.setdefault((identity, generation_parent(product, rules)), []).append(product)
            entry_ids, created = {}, []
            summary_models = {(normalize_generation(name).partition(" ")[0], generation_display_model(name))
                              for name in rules["groups"]}
            for entry in entries:
                if (not isinstance(entry, dict) or set(entry) - {"client_id", "brand", "model", "version", "plans", "plan_level", "parent_generation"}
                        or not isinstance(entry.get("plans", []), list)):
                    raise ValidationError("新增版本行格式无效。")
                client_id = text_field(entry.get("client_id"), "新增行编号", 100)
                if not client_id or client_id in entry_ids:
                    raise ValidationError("新增行编号为空或重复。")
                labels = {}
                if entry.get("plan_level") not in (None, "model", "version"):
                    raise ValidationError("请选择车型或版本维护粒度。")
                for field, label in (("brand", "品牌"), ("model", "车型"), ("version", "版本")):
                    value = text_field(entry.get(field), label, 200)
                    value = display_version(value, "") if field == "version" else value
                    if field == "version" and (entry.get("plan_level") == "model" or not value):
                        value = MODEL_PLAN_LABEL
                    if not value:
                        raise ValidationError(f"新增行请填写{label}。")
                    labels[field] = value
                if is_model_plan(labels):
                    if not re.search(r"20\d{2}款", labels["model"]):
                        raise ValidationError("车型计划请填写带年款的车型，例如 M5 2026款。")
                    labels["plan_level"] = "model"
                name = catalog_name_key({**labels, "model": product_display_model(labels)})
                if name in names:
                    raise ValidationError("相同品牌、车型年款和版本已存在，请在已有行维护。")
                names.add(name)
                parent = generation_parent(labels, rules)
                requested_parent = entry.get("parent_generation")
                if requested_parent is not None and requested_parent != parent:
                    raise ValidationError("新增单代际不属于所选汇总车型，请核对共享规则和年款。")
                if (normalize_generation(labels["brand"]), normalize_generation(labels["model"])) in summary_models and not parent:
                    raise ValidationError("该汇总车型已提供可维护的总量行，请在已有总量行填写。")
                provisional, _ = project_generation_sources({"products": [{**labels, "id": "new-grid-row"}]}, "detail", rules)
                if not any(p["id"] == "new-grid-row" for p in provisional["products"]):
                    raise ValidationError("新增行不在可维护的单代际范围内。")
                values, months = [], set()
                model_products = existing_models.get((name[:2], parent), ()) if is_model_plan(labels) else ()
                for cell in entry.get("plans", []):
                    if not isinstance(cell, dict) or set(cell) - {"receipt_revision"} != {"month", "sop"}:
                        raise ValidationError("新增行计划格式无效。")
                    month, sop = validate_month(cell["month"]), quantity(cell["sop"])
                    if month > plan_end or month in months:
                        raise ValidationError("新增行月份重复或超出当前开放计划范围。")
                    months.add(month)
                    actual = check_receipt(cell, {**labels, "parent_generation": parent}, month)
                    if sop is not None:
                        if receipt_month and month < current_month and actual is None and not any(
                                store._plan_month_applies(product, month, current_month) for product in model_products):
                            raise ValidationError(f"{month} 的实际入库量只能在已有车型或版本行修正。")
                        values.append((month, sop))
                if len(ordinary) + len(values) > 20000:
                    raise ValidationError("一次最多保存20000个计划单元格。")
                pid = "manual_" + uuid.uuid4().hex
                start = min([current_month, *(month for month, _ in values)])
                store.db.execute("""INSERT INTO product_catalog
                    (id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month)
                    VALUES (?,?,?,?,?,?,?,?,?)""", (pid, "{}", json.dumps({**labels, "lifecycle_set": True}, ensure_ascii=False),
                    1, 0, 1, recorded_at, recorded_at, start))
                product = store._catalog_product(store.db.execute("SELECT * FROM product_catalog WHERE id=?", (pid,)).fetchone())
                catalog[pid] = product
                created.append(product)
                entry_ids[client_id] = pid
                ordinary.extend({"product_id": pid, "month": month, "sop": sop, "forecast": None, "revision": 0, "notes": notes}
                                for month, sop in values)

            store._validate_model_plan_catalog(entry_ids.values())
            store._check_model_catalog(model_baseline)
            prepared, _, _, _ = store._changes({"changes": ordinary, "owner": owner, "reason": reason, "notes": notes},
                                               "plan", products=catalog, allow_empty=True, correcting_receipts=bool(receipt_month))
            dated = []
            if decision:
                frozen_sales = store._catalog_sales(store._read_source_sales())
                if frozen_sales["generation_view"]["signature"] != view["signature"]:
                    raise ValidationError("共享规则正在变化，请重新加载表格后重试。")
                if decision["meeting_date"]:
                    groups = committee._model_groups(frozen_sales)
                    prepared, dated, context = dated_plans.split(store, prepared, groups,
                                                                decision["meeting_date"], recorded_at)
            saved = store._apply_changes(prepared, "plan", owner, reason, notes, operation_id=operation_id,
                                         historical_receipt_correction=receipt_month)
            if created or updated or deletions:
                catalog_reason = f"网页维护，删除 {len(deletions)} 个车型年款" if deletions else "网页批量维护车型与版本"
                store._record_catalog(owner, catalog_reason, operation_id=operation_id)
            result = {"ok": True, "items": saved, "entry_ids": entry_ids, "products": created,
                      "saved_count": len(saved), "created_count": len(created),
                      "catalog_updated_count": len(updated), "deactivated_count": 0}
            if deletions:
                result["deleted_model_count"] = len(deletions)
            if decision:
                inputs = None
                if dated:
                    selected = committee._selected_groups(decision, committee._model_groups(sales), groups)
                    inputs = dated_plans.decision_inputs(store, decision, dated, recorded_at,
                                                         committee.contributors(groups, selected), context)
                result["committee"] = committee.capture(store, decision, sales, frozen_sales, owner, recorded_at,
                                                        operation_id=operation_id, historical_plans=inputs)
                if dated:
                    dated_plans.record(store.db, result["committee"], dated)
                    result["historical_count"] = len(ordinary) - len(saved)
            store.db.execute("INSERT INTO grid_batch_requests(request_id,digest,result,created_at) VALUES (?,?,?,?)",
                             (request_id, digest, json.dumps(result, ensure_ascii=False), recorded_at))
            store.db.execute("COMMIT")
            return result
        except Exception:
            store.db.execute("ROLLBACK")
            raise
