"""Read the existing business ledgers as one chronological activity feed."""

import json
import re
from collections import defaultdict
from functools import lru_cache

from .committee import decision_brand, level_label
from .order_identity import aggregate_members, latest_subjects
from .source_rules import normalize_generation, product_display_model
from .store import ValidationError, receipt_status, version_name_key

PAGE_SIZE = 50
EVENT_NAMES = {"plan": "SOP计划", "demand": "要货计划", "receipt": "入库实绩"}
ENTITIES = {*EVENT_NAMES, "catalog", "committee", "reconcile"}
STATUSES = {"pending": "待结算", "settled": "已结算"}


def _decode_cursor(value):
    try:
        stamp, entity, entry, batch = json.loads(value)
        if entity == "shipment":
            entity = "receipt"
        if (not isinstance(stamp, str) or len(stamp) > 50 or entity not in ENTITIES
                or type(entry) is not int or not 0 < entry < 2**63
                or not isinstance(batch, str) or len(batch) > 128):
            raise ValueError
        return stamp, entity, entry, batch
    except (ValueError, TypeError, RecursionError):
        raise ValidationError("操作记录翻页位置无效。") from None


def _page_keys(db, entity, cursor, catalog_details):
    sources, args = [], []
    boundary = _decode_cursor(cursor) if cursor else None
    if not entity or entity in EVENT_NAMES:
        # Older bulk edits stamped every cell once per save. A repeated cell at that
        # exact timestamp proves there were separate saves, so leave those rows alone.
        sources.append("""SELECT e.recorded_at, e.entity, e.id AS entry, '' AS batch,
            e.operation_id, e.owner, COALESCE(e.operation_id,
                CASE WHEN legacy.first_id IS NULL THEN 'event:' || e.id
                     ELSE 'legacy:' || legacy.first_id END) AS group_key
            FROM business_events e LEFT JOIN (
                SELECT recorded_at, entity, owner, MIN(id) AS first_id
                FROM business_events WHERE operation_id IS NULL
                GROUP BY recorded_at, entity, owner
                HAVING COUNT(*) > 1 AND COUNT(DISTINCT entity_key) = COUNT(*)
            ) legacy ON e.operation_id IS NULL AND e.recorded_at = legacy.recorded_at
                    AND e.entity = legacy.entity AND e.owner = legacy.owner"""
            + " WHERE COALESCE(e.operation_id,'') NOT LIKE 'correct:%'"
            + (" AND e.entity=?" if entity else ""))
        if entity:
            args.append(entity)
    for kind, table in (("catalog", "catalog_versions"), ("committee", "committee_decisions")):
        if not entity or entity == kind:
            sources.append(f"""SELECT recorded_at, '{kind}' AS entity, id AS entry, '' AS batch,
                operation_id, owner, COALESCE(operation_id, '{kind}:' || id) AS group_key FROM {table}""")
            if kind == "catalog":
                sources[-1] += " WHERE id IN (SELECT value FROM json_each(?))"
                args.append(json.dumps([entry for entry, detail in catalog_details.items() if detail]))
    if not entity or entity == "plan":
        sources.append("""SELECT created_at AS recorded_at, 'plan' AS entity, id AS entry, 'backfill' AS batch,
                NULL AS operation_id, '' AS owner, 'backfill:' || id AS group_key FROM snapshots WHERE kind='backfill'""")
        sources.append("""SELECT recorded_at, 'plan' AS entity, id AS entry, 'weekly_keep' AS batch,
                NULL AS operation_id, owner, 'weekly_keep:' || id AS group_key FROM sop_weekly_keeps""")
    if not entity or entity == "committee":
        sources.append("""SELECT recorded_at, 'committee' AS entity, id AS entry, 'deletion' AS batch,
                NULL AS operation_id, owner, 'deletion:' || id AS group_key FROM committee_deletions""")
    if not entity or entity in ("committee","plan"):
        sources.append("""SELECT recorded_at,
                    CASE WHEN decision_id IS NOT NULL OR source LIKE 'history:%' THEN 'committee' ELSE 'plan' END AS entity,
                    id AS entry, 'correction' AS batch, NULL AS operation_id, owner, 'correction:'||id AS group_key
                    FROM plan_corrections""" + (" WHERE decision_id IS NULL AND source NOT LIKE 'history:%'" if entity=="plan" else
                                              " WHERE decision_id IS NOT NULL OR source LIKE 'history:%'" if entity=="committee" else ""))
    # Reconciliation creates its tables only when first used.
    if (not entity or entity == "reconcile") and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reconcile_audit'").fetchone():
        sources.append("SELECT created_at AS recorded_at, 'reconcile' AS entity, revision AS entry, "
                       "round_id AS batch, NULL AS operation_id, owner, "
                       "'reconcile:' || revision || ':' || round_id AS group_key FROM reconcile_audit")
    if not sources:
        return [], 0
    order = "recorded_at DESC, entity DESC, entry DESC, batch DESC"
    sql = f"""WITH members AS ({" UNION ALL ".join(sources)}),
              ranked AS (SELECT *, ROW_NUMBER() OVER members_in_order AS position,
                             COUNT(*) OVER members_in_order AS member_count
                         FROM members WINDOW members_in_order AS
                             (PARTITION BY group_key ORDER BY {order}
                              ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING))
              SELECT *, COUNT(*) OVER () AS remaining FROM ranked WHERE position=1"""
    if boundary:
        sql += " AND (recorded_at, entity, entry, batch) < (?,?,?,?)"
        args.extend(boundary)
    keys = db.execute(sql + f" ORDER BY {order} LIMIT ?", [*args, PAGE_SIZE]).fetchall()
    count = keys[0]["remaining"] if keys else 0
    return keys, (count + PAGE_SIZE - 1) // PAGE_SIZE


def _event(row, catalog_at):
    entity = row["entity"]
    after = json.loads(row["after_json"])
    before = json.loads(row["before_json"] or "{}")
    if row["action"] == "delete":
        subject = " ".join(filter(None, [before.get("brand"), before.get("model")])) or row["product_id"]
        return row["owner"], "删除" + EVENT_NAMES[entity], subject, row["month"], "", row["reason"]
    if entity == "demand" or after.get("scope") == "model":
        subject = " ".join((after["brand"], after["model"]))
    else:
        product = catalog_at(row["recorded_at"], row["operation_id"]).get(row["product_id"], {})
        subject = product.get("name") or row["product_id"]
    fields = {"plan": [("actual_receipt", "实际入库量"), ("sop", "SOP计划量"), ("forecast", "计划代表预测销量"), ("notes", "备注")],
              "demand": [("quantity", "要货计划量")],
              "receipt": [("quantity", "实际入库量"), ("status", "结算状态"), ("source", "来源"), ("batch", "批次")]}
    changes = []
    for field, label in fields[entity]:
        old, new = before.get(field), after.get(field)
        if field == "status":
            old, new = STATUSES.get(receipt_status(old), old), STATUSES.get(receipt_status(new), new)
        if old == new or (old in (None, "") and new in (None, "")):
            continue
        changes.append(f"{label} {old if old not in (None, '') else '—'} → {new if new not in (None, '') else '—'}")
    action = ("新增" if row["action"] == "create" else "修改") + EVENT_NAMES[entity]
    return row["owner"], action, subject, row["month"], "；".join(changes), row["reason"]


def _catalog_label(product):
    brand = str(product.get("brand") or "").strip()
    model = product_display_model(product)
    version = str(product.get("version") or "").strip()
    if brand and model and version:
        return f"{brand} {model} {version}"
    return product.get("name") or product["id"]


def _snapshot_generations(products):
    generations = set()
    for product in products.values():
        for field in ("generation", "source_generation", "summary_generation"):
            value = str(product.get(field) or "").strip()
            if value:
                generations.add(value)
        if not product.get("source_backed"):
            display_model = product_display_model(product)
            if re.search(r"20\d{2}款", display_model):
                name = f"{product.get('brand', '')} {display_model}".strip()
                if name:
                    generations.add(name)
    return generations


def _catalog_changes(before, after, owner=None):
    # Older refreshes could retain the missing ID and add its replacement alongside it.
    def by_name(products):
        names = defaultdict(list)
        for product in products.values():
            if product.get("source_present"):
                names[version_name_key(product)].append(product["id"])
        return names

    previous, current = by_name(before), by_name(after)
    replacements = {}
    for name, ids in current.items():
        old = previous.get(name, [])
        if len(ids) == len(old) == 1 and ids[0] not in before:
            replacements[ids[0]] = old[0]

    before_gens, latest_gens = set(), set()
    if owner in ("来源刷新", "汇总规则"):
        before_raw = _snapshot_generations(before)
        all_gens = before_raw | _snapshot_generations(after)
        before_gens = {normalize_generation(g) for g in before_raw}
        subjects = {name: {"is_aggregate": bool(aggregate_members(name)) or "&" in name
                           or name.endswith(("总计", "汇总", "合计"))} for name in all_gens}
        latest_gens = {normalize_generation(name) for name in latest_subjects(subjects)}

    def business_fields(product):
        return (version_name_key(product), product.get("active", True), product.get("start_month") or "1900-01",
                product.get("end_month"), product.get("plan_level") or "version", product.get("summary_generation"))

    added, changed = [], []
    replaced = set(replacements.values())
    for pid, product in after.items():
        if pid in replaced:
            continue
        prior = before.get(replacements.get(pid, pid))
        if prior is None:
            if owner == "来源刷新" and product.get("source_backed") and product.get("subject_id"):
                gen = normalize_generation(product.get("generation") or product.get("source_generation"))
                if gen and gen not in before_gens and gen not in latest_gens:
                    continue
            elif owner == "汇总规则" and product.get("summary_generation"):
                gen = normalize_generation(product["summary_generation"])
                if gen and gen not in before_gens and gen not in latest_gens:
                    continue
            added.append(product)
        elif business_fields(product) != business_fields(prior):
            changed.append(product)
    removed = [p for pid, p in before.items() if pid not in after and pid not in replaced]
    return added, changed, removed


def _catalog_detail(before, after, owner=None):
    added, changed, removed = _catalog_changes(before, after, owner=owner)
    parts = []
    for label, items in (("新增", added), ("变更", changed), ("移出", removed)):
        if items:
            names = "、".join(_catalog_label(p) for p in items[:3])
            parts.append(f"{label} {len(items)} 项（{names}{'等' if len(items) > 3 else ''}）")
    return "；".join(parts)


def _refresh_catalog_details(store, snapshot):
    # Catalog snapshots are immutable. Compare each pair once, including hidden refreshes.
    details = store.catalog_operation_details
    prior = next(reversed(details), None)
    for entry, owner in store.db.execute("SELECT id, owner FROM catalog_versions WHERE id > ? ORDER BY id", (prior or 0,)):
        details[entry] = _catalog_detail(snapshot(prior), snapshot(entry), owner=owner)
        prior = entry


def _committee(db, entry):
    row = db.execute("SELECT period, level, meeting_no, owner, model_count, scope, brands, model_keys, operation_id FROM committee_decisions WHERE id=?",
                     (entry,)).fetchone()
    start, end = db.execute("SELECT MIN(month), MAX(month) FROM committee_amounts WHERE decision_id=?", (entry,)).fetchone()
    brand = decision_brand(row["level"], row["scope"], row["brands"], row["model_keys"])
    subject = level_label(row["level"], brand)
    scope = f"{row['model_count']} 个车型" + (f" · {start} 至 {end}" if start and end else "")
    if row["scope"] == "brands":
        scope = "、".join(json.loads(row["brands"])) + " · " + scope
    elif row["scope"] == "models":
        models = db.execute("""SELECT DISTINCT brand, model FROM committee_amounts
                            WHERE decision_id=? ORDER BY brand, model LIMIT 3""", (entry,))
        labels = "、".join(f"{brand_name} {model}" for brand_name, model in models)
        scope = labels + ("等" if row["model_count"] > 3 else "") + " · " + scope
    source = db.execute("""SELECT e.recorded_at, e.owner FROM committee_backfills b
                           JOIN events e ON e.id=b.event_id WHERE b.decision_id=?""", (entry,)).fetchone()
    reason = f"原保存 {source[0][:19].replace('T', ' ')} · {source[1]}" if source else ""
    action = "补标计委决策" if source else "保存计委决策"
    if (row["operation_id"] or "").startswith("history:"):
        action = "补录计委决策"
        day = db.execute("SELECT meeting_date FROM committee_dates WHERE id=?", (entry,)).fetchone()[0]
        reason = f"决议日期 {day}"
    return row["owner"], action, subject, row["period"], f"第 {row['meeting_no']} 次 · {scope}", reason


def _reconcile(db, batch, revision):
    row = db.execute("""SELECT a.owner, r.name, a.action, a.payload FROM reconcile_audit a
        LEFT JOIN reconcile_rounds r ON r.id=a.round_id WHERE a.round_id=? AND a.revision=?""", (batch, revision)).fetchone()
    action = row["action"]
    data = json.loads(row["payload"])
    if batch.startswith("manual:"):
        return row["owner"], "保存当前对账批次", data["name"], "", "、".join(data["months"]), ""
    if batch.startswith("monthly:"):
        month = batch.removeprefix("monthly:")
        return row["owner"], "月末对账定稿" if action == "finalize" else "生成月末对账", month + " 月末对账", month, "", ""
    if action == "metrics":
        return row["owner"], "维护对账指标", row["name"] or "默认对账指标", "", "", ""
    if action in ("create", "baseline"):
        detail = f"基准版本 {data['baseline_version']}"
    elif action == "records":
        detail = f"更新 {len(data)} 条记录"
    else:
        detail = f"{len(data.get('sources', []))} 份资料 · {len(data.get('records', []))} 条记录"
    actions = {"create": "新建对账", "baseline": "更新对账基准", "records": "修改对账记录",
               "import": "导入对账资料", "restore": "恢复对账资料"}
    return row["owner"], actions[action], row["name"], "", detail, ""


def _operation(db, key, entity_filter, catalog_at, catalog_details):
    kind, entry = key["entity"], key["entry"]
    if key["batch"] == "deletion":
        did = db.execute("SELECT decision_id FROM committee_deletions WHERE id=?", (entry,)).fetchone()[0]
        return {"entity": kind, "recorded_at": key["recorded_at"], "owner": key["owner"],
                "action": "永久删除", "subject": f"计委记录 #{did}", "month": "", "detail": "", "reason": ""}
    if key["batch"] == "correction":
        row = db.execute("SELECT * FROM plan_corrections WHERE id=?", (entry,)).fetchone()
        action = "作废" if row["action"]=="void" else "修改"
        if row["decision_id"]:
            action += f"计委记录 #{row['decision_id']}"
        elif (row["source"] or "").startswith("history:"):
            action += "计委补录"
        else:
            action += "历史计划"
        changes = []
        for c in json.loads(row["changes"]):
            old = "空白" if c["sop"] is None else c["sop"]
            new = "作废" if row["action"]=="void" else c["after"]
            changes.append({"action":action,"subject":c["label"],"month":c["month"],
                            "detail":f"{old} → {new}","reason":row["reason"]})
        return {**changes[0],"entity":kind,"owner":row["owner"],"recorded_at":row["recorded_at"],"changes":changes}
    if kind == "plan" and key["batch"] == "weekly_keep":
        row = db.execute("SELECT brand,week_start FROM sop_weekly_keeps WHERE id=?", (entry,)).fetchone()
        return {"entity": kind, "recorded_at": key["recorded_at"], "owner": key["owner"],
                "action": "维持上周", "subject": row["brand"], "month": "", "reason": "",
                "detail": f"{row['week_start']} 当周 SOP计划量不变"}
    if kind == "plan" and key["batch"] == "backfill":
        row = db.execute("""SELECT label,business_date,plan_count,json_extract(payload,'$.meta.owner') AS owner
                            FROM snapshots WHERE id=?""", (entry,)).fetchone()
        return {"entity": kind, "recorded_at": key["recorded_at"], "owner": row["owner"], "action": "补录SOP计划",
                "subject": row["label"], "month": row["business_date"][:7],
                "detail": f"历史快照 #{entry} · {row['plan_count']} 条计划", "reason": ""}
    single = key["member_count"] == 1
    operation_id = key["operation_id"]
    kinds = {kind} if single or not operation_id else ({entity_filter} if entity_filter else ENTITIES)
    values = []
    plan_event = None
    plan_cells = set()
    if kinds.intersection(EVENT_NAMES):
        if single:
            where, args = "id=?", (entry,)
        elif not operation_id:
            where = "operation_id IS NULL AND recorded_at=? AND owner=? AND entity=?"
            args = (key["recorded_at"], key["owner"], kind)
        else:
            where, args = "operation_id=?", (operation_id,)
            if entity_filter:
                where += " AND entity=?"
                args += (entity_filter,)
        events = db.execute(f"SELECT * FROM business_events WHERE {where} ORDER BY id", args)
        for row in events:
            values.append(_event(row, catalog_at))
            if row["entity"] == "plan" and row["action"] != "delete":
                plan_event = row["id"]
                before = json.loads(row["before_json"] or "{}")
                after = json.loads(row["after_json"])
                if (after.get("sop") != before.get("sop") and after.get("actual_receipt") is None
                        and after.get("reason") != "按实际入库量修正"):
                    plan_cells.add((row["product_id"], row["month"]))
    for member_kind, table in (("catalog", "catalog_versions"), ("committee", "committee_decisions")):
        if member_kind in kinds:
            entries = [entry] if single else [
                row[0] for row in db.execute(f"SELECT id FROM {table} WHERE operation_id=? ORDER BY id", (operation_id,))]
            for member in entries:
                if member_kind == "committee":
                    values.append(_committee(db, member))
                elif catalog_details.get(member):
                    row = db.execute("SELECT owner, reason FROM catalog_versions WHERE id=?", (member,)).fetchone()
                    values.append((row["owner"], "更新车型目录", "车型与版本", "", catalog_details[member], row["reason"]))
    if kind == "reconcile":
        values.append(_reconcile(db, key["batch"], entry))
    fields = ("owner", "action", "subject", "month", "detail", "reason")
    item = dict(zip(fields, values[0]), entity=kind, recorded_at=key["recorded_at"])
    if not single:
        changes = [dict(zip(fields[1:], row[1:])) for row in values]
        item["changes"] = changes
        for field in ("action", "subject", "month", "reason"):
            if any(change[field] != item[field] for change in changes):
                item[field] = "批量维护" if field == "action" else ""
        item["detail"] = ""
    if plan_event:
        amendments = db.execute("""SELECT product_id,month,voided FROM current_input_edits
                                   WHERE source=?""", (operation_id or f"event:{plan_event}",)).fetchall()
        if amendments:
            for pid, month, voided in amendments:
                if voided:
                    plan_cells.discard((pid, month))
                else:
                    plan_cells.add((pid, month))
            item["correction_status"] = "已更正" if plan_cells else "已作废"
        if plan_cells:
            item["correction_event"] = plan_event
        tagged = db.execute("""SELECT d.id, d.level, d.period, d.meeting_no, d.scope, d.brands, d.model_keys FROM committee_decisions d
            WHERE d.operation_id=? OR d.id=(SELECT decision_id FROM committee_backfills WHERE event_id=?)""",
            (operation_id, plan_event)).fetchone()
        if tagged:
            item["decision"] = {
                "id": tagged["id"], "level": tagged["level"], "period": tagged["period"], "meeting_no": tagged["meeting_no"],
                "brand": decision_brand(tagged["level"], tagged["scope"], tagged["brands"], tagged["model_keys"]),
            }
        elif item.get("correction_status") != "已作废":
            item["plan_event"] = plan_event
    if kind=="committee" and not item.get("decision"):
        tagged = db.execute("SELECT id,level,period,meeting_no,scope,brands,model_keys FROM committee_decisions WHERE id=?", (entry,)).fetchone()
        if tagged:
            item["decision"] = {
                "id": tagged["id"], "level": tagged["level"], "period": tagged["period"], "meeting_no": tagged["meeting_no"],
                "brand": decision_brand(tagged["level"], tagged["scope"], tagged["brands"], tagged["model_keys"]),
            }
    if item.get("decision") and not item.get("correction_event"):
        revised = db.execute("SELECT json_array_length(amounts) FROM revised_decisions WHERE decision_id=?",
                             (item["decision"]["id"],)).fetchone()
        if revised:
            item["correction_status"] = "已更正" if revised[0] else "已作废"
    return item


def list_operations(store, entity=None, cursor=None):
    if entity == "shipment":
        entity = "receipt"
    if entity and entity not in ENTITIES:
        raise ValidationError("未知的操作类型。")
    if cursor and len(cursor) > 512:
        raise ValidationError("操作记录翻页位置无效。")
    db = store.db

    @lru_cache(maxsize=2)
    def snapshot(entry):
        if entry is None:
            return {}
        row = db.execute("SELECT payload FROM catalog_versions WHERE id=?", (entry,)).fetchone()
        return {p["id"]: p for p in json.loads(row["payload"])}

    @lru_cache(maxsize=PAGE_SIZE)
    def catalog_id_at(stamp):
        row = db.execute("SELECT id FROM catalog_versions WHERE recorded_at<=? ORDER BY recorded_at DESC,id DESC LIMIT 1",
                         (stamp,)).fetchone()
        return row[0] if row else None

    @lru_cache(maxsize=PAGE_SIZE)
    def operation_catalog(operation_id):
        return db.execute("""SELECT COALESCE((SELECT MAX(id) FROM catalog_versions WHERE operation_id=?),
                            (SELECT catalog_id FROM plan_save_versions WHERE operation_id=?))""",
                          (operation_id, operation_id)).fetchone()[0]

    def catalog_at(stamp, operation_id):
        # Grid and workbook edits can record new product names just after the plan rows.
        entry = operation_catalog(operation_id) if operation_id else None
        return snapshot(entry or catalog_id_at(stamp))

    with store.lock:
        if not entity or entity == "catalog":
            _refresh_catalog_details(store, snapshot)
        details = store.catalog_operation_details
        keys, remaining_pages = _page_keys(db, entity, cursor, details)
        items = [_operation(db, key, entity, catalog_at, details) for key in keys]
        next_cursor = None
        if remaining_pages > 1:
            next_cursor = json.dumps([keys[-1][field] for field in ("recorded_at", "entity", "entry", "batch")],
                                     ensure_ascii=False)
        return {"items": items, "next_cursor": next_cursor, "remaining_pages": remaining_pages}
