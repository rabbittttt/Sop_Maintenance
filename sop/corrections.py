"""Correct a recorded SOP quantity without moving its original business date."""
import json
import uuid

from . import committee, committee_backfill, dated_plans
from .correction_ledger import revision
from .plan_scope import MODEL_PLAN_LABEL, is_model_plan, plan_total
from .store import ConflictError, ValidationError, quantity, stamp, text_field


class CorrectionDenied(PermissionError):
    pass


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _event_source(db, entry):
    row = db.execute("""SELECT id,operation_id,owner,recorded_at FROM events WHERE id=?
                        AND entity='plan' AND action!='delete'""", (entry,)).fetchone()
    if not row or (row["operation_id"] or "").startswith("correct:"):
        raise ValidationError("未找到原计划记录。")
    return row


def _original(db, kind, entry):
    if kind == "committee":
        decision = db.execute("""SELECT d.*,t.effective_day,b.event_id FROM committee_decisions d
             JOIN committee_dates t ON t.id=d.id LEFT JOIN committee_backfills b ON b.decision_id=d.id
             WHERE d.id=?""", (entry,)).fetchone()
        if not decision:
            raise ValidationError("未找到计委记录。")
        event = _event_source(db, decision["event_id"]) if decision["event_id"] else None
    else:
        event = _event_source(db, entry)
        decision = db.execute("""SELECT d.*,t.effective_day FROM committee_decisions d
            JOIN committee_dates t ON t.id=d.id LEFT JOIN committee_backfills b ON b.decision_id=d.id
            WHERE d.operation_id=? OR b.event_id=(SELECT MAX(id) FROM events WHERE entity='plan'
            AND (operation_id=? OR id=?)) LIMIT 1""", (event["operation_id"], event["operation_id"], entry)).fetchone()
    origin = event or decision
    source = origin["operation_id"] or ("event:" if event else "committee:") + str(origin["id"])
    return source, origin, decision


def _inputs(db, source):
    records = {}
    for row in db.execute("""SELECT product_id,month,after_json FROM events WHERE entity='plan' AND action!='delete'
              AND (operation_id=? OR (operation_id IS NULL AND 'event:'||id=?))
              AND json_extract(before_json,'$.sop') IS NOT json_extract(after_json,'$.sop')""", (source, source)):
        data = json.loads(row["after_json"])
        if data.get("actual_receipt") is None and data.get("reason") != "按实际入库量修正":
            records[row["product_id"], row["month"]] = data["sop"]
    for row in db.execute("SELECT product_id,month,plan_json FROM dated_plan_inputs WHERE operation_id=?", (source,)):
        records[row["product_id"], row["month"]] = json.loads(row["plan_json"])["sop"]
    for row in db.execute("SELECT * FROM current_input_edits WHERE source=?", (source,)):
        key = row["product_id"], row["month"]
        if row["voided"]:
            records.pop(key, None)
        else:
            records[key] = row["sop"]
    return records


def _can_correct(origin, decision, actor, admin):
    owners = {origin["owner"]}
    if decision:
        owners.add(decision["owner"])
    return admin or (bool(actor) and all(owner.casefold() == actor.casefold() for owner in owners))


def _load(store, kind, entry, actor, admin):
    if kind not in ("committee", "plan") or not str(entry).isascii() or not str(entry).isdigit() or len(str(entry))>18:
        raise ValidationError("请选择有效的原记录。")
    db = store.db
    source, origin, decision = _original(db, kind, int(entry))
    if not _can_correct(origin, decision, actor, admin):
        raise CorrectionDenied("仅原维护人或管理员可以更正这笔记录。")
    day = decision["effective_day"] if decision else (
        db.execute("SELECT MIN(effective_day) FROM standalone_plan_cells WHERE operation_id=?", (source,)).fetchone()[0]
        or origin["recorded_at"][:10])
    inputs = _inputs(db, source)
    did = decision["id"] if decision else None
    revised = revision(db, did) if did else None
    frozen = json.loads((revised or decision)["payload"]) if did else {"products": [], "plans": []}
    amounts = {(a["model_key"],a["month"]): dict(a) for a in db.execute(
        "SELECT model_key,brand,model,month,sop FROM valid_committee_amounts WHERE decision_id=?", (did,))}
    sales = store._catalog_sales(store._read_source_sales())
    groups = committee._model_groups(sales)
    products = {p["id"]:p for group in groups.values() for p in group}
    blocked = set()
    if kind == "plan":
        # An event stores a product ID, not its label. Resolve the preview
        # from the same catalog that a committee backfill would use.
        original = committee_backfill.saved_context(db, origin["operation_id"], origin["recorded_at"])[-1]
        original_groups = committee._model_groups(original)
        catalog = {pid:committee._model_key(p) for pid, p in products.items()}
        resolved = committee.model_mapping(original_groups, catalog)
        saved = {p["id"]:p for group in original_groups.values() for p in group}
        saved.update({p["id"]:p for p in frozen["products"]})
        for row in db.execute("""SELECT product_id, product_json FROM standalone_plan_cells WHERE operation_id=?
                                 UNION ALL SELECT product_id, product_json FROM corrected_inputs WHERE source=?""",
                              (source, source)):
            if row["product_id"] not in saved and row["product_json"]:
                saved[row["product_id"]] = json.loads(row["product_json"])
        for pid in {pid for pid, _ in inputs}:
            old, current = saved.get(pid), products.get(pid)
            if old is None:
                raise ValidationError("原计划缺少可核实的车型或版本，无法更正。")
            key = committee._model_key(old)
            if (not current or resolved.get(key, key) != catalog[pid] or is_model_plan(old) != is_model_plan(current)
                    or (old.get("version") != current.get("version") and any(
                        p.get("version") == old.get("version") for p in groups[catalog[pid]]))):
                blocked.add(pid)
            products[pid] = old
    products.update({p["id"]:p for p in frozen["products"]})
    cells = []
    if kind == "committee":
        for (key, month), a in sorted(amounts.items()):
            label = a["brand"] + " " + a["model"]
            if key.startswith("["):
                label += " · 单代际（" + json.loads(key)[1] + "）"
            cells.append({"label":label, "month": month, "model_key":key, "sop":a["sop"]})
    else:
        for (pid, month), sop in sorted(inputs.items()):
            p = products.get(pid)
            if p:
                label = " ".join([p["brand"],p["model"],"车型总量" if is_model_plan(p) else p["version"]])
                cells.append({"label":label,"month":month,"product_id":pid,"sop":sop,
                              **({"identity_conflict":True} if pid in blocked else {})})
    if not cells:
        raise ValidationError("这笔记录没有可更正的计划量，或已全部作废。")
    preview = {"kind":kind,"id":int(entry),"day":day,"owner":origin["owner"],"cells":cells,
               "base_revision":store.data_revision()}
    return preview, source, origin, did, frozen, amounts, inputs, groups, products


def _batch_preview(store, entry, actor, admin):
    if not str(entry).isascii() or not str(entry).isdigit() or len(str(entry)) > 18:
        raise ValidationError("请选择有效的原记录。")
    detail = committee.get_decision(store, entry)
    cells = detail["batch_amounts"]
    editable = []
    for did in sorted({row["decision_id"] for row in cells}):
        _, origin, decision = _original(store.db, "committee", did)
        if _can_correct(origin, decision, actor, admin):
            editable.append(did)
    if not editable:
        raise CorrectionDenied("仅原维护人或管理员可以更正这次计委记录。")
    return {"kind": "committee-batch", "id": detail["decision"]["id"], "cells": cells,
            "editable_ids": editable, "base_revision": store.data_revision()}


def preview(store, kind, entry, actor, admin=False):
    with store.lock:
        if kind == "committee-batch":
            return _batch_preview(store, entry, actor, admin)
        return _load(store, kind, entry, actor, admin)[0]


def _selected(body, preview):
    if body.get("base_revision")!=preview["base_revision"]:
        raise ConflictError([{"message":"计划或原记录已更新，请重新打开核对。"}])
    action, changes = body.get("action"), body.get("changes")
    if action not in ("edit","void") or not isinstance(changes,list) or not 1<=len(changes)<=20000:
        raise ValidationError("请选择需要修改或作废的明细。")
    seen, selected = set(), []
    identity = {"decision_id", "model_key", "month"} if preview["kind"] == "committee-batch" else set()
    fields = ({"index","sop"} if action=="edit" else {"index"}) | identity
    for item in changes:
        if not isinstance(item,dict) or set(item)!=fields:
            raise ValidationError("更正明细无效。")
        index = item["index"]
        if type(index) is not int or not 0<=index<len(preview["cells"]) or index in seen:
            raise ValidationError("更正明细重复或不存在。")
        seen.add(index)
        cell = preview["cells"][index]
        if identity and (type(item["decision_id"]) is not int or any(item[k] != cell[k] for k in identity)):
            raise ValidationError("原计委记录、车型或月份不一致，请重新核对。")
        if cell.get("identity_conflict"):
            raise ValidationError(f"{cell['label']} 的原编号与当前车型或版本冲突，本批更正未保存。")
        value = quantity(item["sop"], False) if action=="edit" else None
        if action=="void" or value!=cell["sop"]:
            selected.append({**cell,"after":value})
    if not selected:
        raise ValidationError("计划量没有变化。")
    return selected


def _prior_inputs(db, source, day, origin_at, ordinal, months, order):
    current = (day, origin_at, ordinal)
    prior, following = {}, {}
    history = db.execute("""SELECT * FROM plan_input_history WHERE month BETWEEN ? AND ? AND source!=?
                            ORDER BY day,origin_at,ordinal""", (min(months), max(months), source))
    for r in history:
        key = r["product_id"], r["month"]
        earlier = (r["day"], r["origin_at"], r["ordinal"]) < current
        if r["day"] == day and r["source"] in order:
            earlier = not order[r["source"]]
        if earlier:
            prior[key] = r["sop"]
        else:
            following.setdefault(key, r["day"])
    return current, prior, following


def _update_frozen(frozen, amounts, inputs, groups, products, selected, void, owner, now, prior=None):
    """Project the edited cells back into the original model/version hierarchy."""
    prior = prior or {}
    plans = {(p["product_id"],p["month"]):p for p in frozen["plans"]}
    frozen_groups = committee._model_groups(frozen)
    linked = committee.contributors(frozen_groups, frozen_groups)
    changes, touched, anchors = {}, set(), {}
    removed = {(c["model_key"], c["month"]) for c in selected if void and "model_key" in c}
    restored = {}
    for cell in selected:
        month = cell["month"]
        if "product_id" in cell:
            pid = cell["product_id"]
            changes[pid, month] = cell["after"]
            if void and (pid, month) in prior:
                restored[pid, month] = prior[pid, month]
            continue
        key = cell["model_key"]
        if void:
            amounts.pop((key,month))
            for product in linked[key]:
                # Keep an independently confirmed member when only its parent was selected.
                pair = committee._model_key(product), month
                if pair in amounts and pair not in removed:
                    continue
                pid = product["id"]
                if (pid,month) in inputs or (pid,month) in plans:
                    changes[pid,month] = None
            continue
        # A direct correction to a model total takes precedence over its versions.
        candidates = frozen_groups[key]
        anchor = anchors.get(key) or next((p for p in candidates if is_model_plan(p)),None)
        # Preserve the original version identity when it was the only input.
        if not anchor and len(candidates)==1 and (candidates[0]["id"],month) in inputs:
            changes[candidates[0]["id"],month] = cell["after"]
            continue
        if not anchor:
            # A model total can have moved to a different product ID since the
            # meeting. Never put today's ID into another frozen model's cell.
            frozen_ids = {p["id"] for p in frozen["products"]}
            actual = next((p for p in groups.get(key,[]) if is_model_plan(p) and p["id"] not in frozen_ids),None)
            anchor = actual or {**candidates[0],"id":"manual_"+uuid.uuid4().hex,"source_ids":[],
                                "source_backed":False,"plan_level":"model","version":MODEL_PLAN_LABEL}
            frozen["products"].append(anchor)
            products[anchor["id"]] = anchor
            for parent in frozen["products"]:
                if anchor.get("parent_generation") and parent.get("summary_generation")==anchor["parent_generation"]:
                    parent["summary_member_product_ids"]=sorted(set(parent.get("summary_member_product_ids",[]))|{anchor["id"]})
        anchors[key] = anchor
        changes[anchor["id"],month] = cell["after"]
    frozen_groups = committee._model_groups(frozen)
    linked = committee.contributors(frozen_groups, frozen_groups)
    membership = {}
    for key, members in linked.items():
        for p in members:
            membership.setdefault(p["id"],set()).add(key)
    for (pid,month), value in changes.items():
        if void and restored.get((pid, month)) is None:
            plans.pop((pid,month),None)
        else:
            effective_value = restored.get((pid, month)) if void else value
            plans[pid,month] = {**plans.get((pid,month),{}),"product_id":pid,"month":month,
                                "sop":effective_value,"owner":owner,"updated_at":now,"actual_receipt":None}
        for key in membership.get(pid,()):
            touched.add((key,month))
    for pair in touched & amounts.keys():
        key, month = pair
        amount = plan_total(linked[key],month,plans)
        if void and amount is None:
            amounts.pop(pair)
        else:
            amounts[pair]["sop"] = amount
    for cell in selected:
        if not void and "model_key" in cell:
            pair = cell["model_key"], cell["month"]
            if pair not in touched or amounts[pair]["sop"] != cell["after"]:
                raise ValidationError("更正量与原计委车型或月份不一致，未保存。请核对车型总量和版本明细。")
    frozen["plans"] = list(plans.values())
    return changes



def _apply_inputs(store, source, origin, day, did, changes, groups, products, void, owner, now, cid, reason, selected,
                  *, frozen=None, order):
    """Compare with business time, never treat today's correction as a later save."""
    db = store.db
    reason = "历史计划更正 · " + reason
    months = [cell["month"] for cell in selected]
    ordinal = db.execute("SELECT MAX(id) FROM events WHERE operation_id=?", (source,)).fetchone()[0] or (
        origin["id"] if source.startswith("event:") else 0)
    current, prior, following = _prior_inputs(db, source, day, origin["recorded_at"], ordinal, months, order)
    # An explicit confirmation can retain unchanged quantities without a plan event.
    confirmed = db.execute("""SELECT a.model_key,a.month,MIN(t.effective_day)
        FROM valid_committee_amounts a JOIN committee_dates t ON t.id=a.decision_id
        JOIN committee_decisions d ON d.id=t.id WHERE a.month BETWEEN ? AND ?
        AND d.id!=? AND (COALESCE(d.operation_id,'') NOT LIKE 'history:%' OR ? LIKE 'history:%')
        AND NOT EXISTS (SELECT 1 FROM committee_backfills WHERE decision_id=d.id)
        AND (t.effective_day>? OR (t.effective_day=? AND
             COALESCE((SELECT value FROM json_each(?) WHERE key=d.operation_id), d.recorded_at>?)))
        GROUP BY a.model_key,a.month""", (min(months),max(months),did or 0,source,day,day,_json(order),current[1]))
    for key,month,later in confirmed:
        for p in groups.get(key,()):
            pair = p["id"],month
            following[pair] = min(later,following.get(pair,later))
    # A later save may have blocked a late model total or version from ever
    # entering the live ledger. Undoing that save must reveal those inputs too.
    if void:
        affected = {(committee._model_key(products[pid]),m) for pid,m in changes}
        # A confirmation with no edits still ended the earlier plan's interval.
        affected.update((cell["model_key"], cell["month"]) for cell in selected if "model_key" in cell)
        for extra in db.execute("""SELECT product_id,month,product_json FROM current_input_edits
                     WHERE overlay_end=? AND voided=0 AND source!=?
                     UNION ALL SELECT product_id,month,product_json FROM dated_plan_inputs
                     WHERE overlay_end=?""", (day,source,day)):
            pid,m = extra["product_id"],extra["month"]
            p = json.loads(extra["product_json"])
            if (committee._model_key(p),m) in affected and (pid,m) in prior:
                changes.setdefault((pid,m),None)
                products.setdefault(pid,p)
    _, historical = dated_plans.day_context(store, groups, day)
    related = dated_plans._related(groups, historical)
    catalog = {p["id"]:p for p in store._catalog_items()}
    current_keys = {p["id"]:key for key, group in groups.items() for p in group}
    resolved = committee.model_mapping(committee._model_groups(frozen), current_keys) if did and frozen else {}
    saved, created, identity_skipped = [], set(), 0
    for (pid,month), desired in changes.items():
        p = products[pid]
        model_key = committee._model_key(p)
        target_key = resolved.get(model_key, model_key) if did else model_key
        if did and ((pid in catalog and (current_keys.get(pid)!=target_key or is_model_plan(catalog[pid])!=is_model_plan(p))) or
                    any(q["id"] != pid and is_model_plan(q) == is_model_plan(p)
                        and (is_model_plan(p) or q.get("version") == p.get("version"))
                        for q in groups.get(target_key,()))):
            # Updating a historical decision does not authorize writing through
            # a reused ID or creating a second total in the current catalog.
            identity_skipped += 1
            continue
        related_ids = {pid, *related[pid], *(x["id"] for x in groups.get(target_key,()))}
        later = min((following[i,month] for i in related_ids if (i,month) in following),default=None)
        value = prior.get((pid,month)) if void else desired
        db.execute("""INSERT INTO corrected_inputs VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (cid,source,pid,month,*current,later or now[:10],int(void),value,_json(p)))
        if later or month<now[:7]:
            continue
        if pid not in catalog:
            peers = groups.get(target_key,[])
            if value is None or not is_model_plan(p) or not any(x.get("active",True) for x in peers):
                continue
            target_peer = next((x for x in peers if x.get("active", True)), peers[0])
            labels = {"brand": target_peer["brand"], "model": target_peer["model"], "version": MODEL_PLAN_LABEL,
                      "plan_level": "model", "lifecycle_set": True}
            db.execute("""INSERT INTO product_catalog
                (id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month)
                VALUES (?,'{}',?,1,0,1,?,?,?)""", (pid,_json(labels),now,now,now[:7]))
            catalog[pid] = p
            current_keys[pid] = target_key
            created.add(pid)
        old = db.execute("SELECT * FROM plans WHERE product_id=? AND month=?", (pid,month)).fetchone()
        if (old and old["actual_receipt"] is not None) or (old["sop"] if old else None)==value:
            continue
        saved.append(((pid,month),{"product_id":pid,"month":month,"sop":value,"owner":owner,
                                 "revision":old["revision"] if old else 0,"forecast":old["forecast"] if old else None,
                                 "reason":reason,"notes":old["notes"] if old else ""}))
    op = "correct:"+str(cid)
    if created:
        store._validate_model_plan_catalog(created)
        store._record_catalog(owner,reason,operation_id=op)
    store._apply_changes(saved,"plan",owner,reason,"",operation_id=op)
    return len(saved), identity_skipped


def _apply(store, data, selected, action, actor, reason, *, from_entry=False):
    """Write one revision inside the caller's transaction."""
    preview_data,source,origin,did,frozen,amounts,inputs,groups,products = data
    void = action=="void"
    now = stamp(store.clock())
    months = [cell["month"] for cell in selected]
    ordinal = store.db.execute("SELECT MAX(id) FROM events WHERE operation_id=?", (source,)).fetchone()[0] or (
        origin["id"] if source.startswith("event:") else 0)
    decision = store.db.execute("SELECT level,period,meeting_no FROM committee_decisions WHERE id=?", (did,)).fetchone() if did else None
    order = dated_plans.same_day_order(store.db, preview_data["day"], decision)
    _, prior, _ = (_prior_inputs(store.db, source, preview_data["day"], origin["recorded_at"], ordinal, months, order)
                   if void and not source.startswith("history:") else (None, {}, None))
    changes = _update_frozen(frozen,amounts,inputs,groups,products,selected,void,actor,now,prior=prior)
    cid = store.db.execute("""INSERT INTO plan_corrections
        (source,decision_id,owner,reason,recorded_at,action,changes,payload,amounts)
        VALUES (?,?,?,?,?,?,?,?,?)""",(source,did,actor,reason,now,action,_json(selected),
        _json(frozen) if did else None,_json(list(amounts.values())) if did else None)).lastrowid
    # Matching supplements freeze committee amounts only. Editing one here must
    # not create a live model override that the original entry never wrote.
    if from_entry and source.startswith("history:"):
        linked = {(pid, month) for pid, month in store.db.execute(
            "SELECT product_id,month FROM current_input_edits WHERE source=? AND voided=0", (source,))}
        changes = {cell: value for cell, value in changes.items() if cell in linked}
        if not changes:
            return {"ok":True,"count":len(selected),"live_count":0,"correction_id":cid,"identity_skipped":0}
    live, skipped = _apply_inputs(store,source,origin,preview_data["day"],did,changes,groups,products,
                                  void,actor,now,cid,reason,selected,frozen=frozen,order=order)
    return {"ok":True,"count":len(selected),"live_count":live,"correction_id":cid,"identity_skipped":skipped}


def edit_committee_cells(store, decision_id, edits, actor, admin, reason, *, void=False, from_entry=False):
    """Resolve frozen model/month pairs after the entry batch has checked its revision."""
    data = _load(store, "committee", decision_id, actor, admin)
    preview_data = data[0]
    selected = []
    for cell in preview_data["cells"]:
        pair = cell["model_key"], cell["month"]
        if pair in edits:
            previous, value = edits[pair]
            if cell["sop"] != previous or (not void and value == previous):
                raise ValidationError("原决策量已变化或与更正量相同，请核对。")
            selected.append({**cell, "after": None if void else quantity(value, False)})
    if not selected or len(selected) != len(edits):
        raise ValidationError("未找到需更正的原计委车型和月份。")
    return _apply(store, data, selected, "void" if void else "edit", actor, reason, from_entry=from_entry)


def _save_batch(store, body, actor, admin, reason):
    preview_data = _batch_preview(store, body.get("id"), actor, admin)
    selected = _selected(body, preview_data)
    grouped = {}
    for cell in selected:
        did = cell["decision_id"]
        if did not in preview_data["editable_ids"]:
            raise CorrectionDenied("仅原维护人或管理员可以更正这笔记录。")
        if body["action"] == "void" and did != preview_data["id"]:
            raise ValidationError("只能作废当前选中记录的明细。")
        if body["action"] == "edit" and cell.get("supplemented"):
            raise ValidationError("该项已补录，请修改补录记录。")
        grouped.setdefault(did, {})[cell["model_key"], cell["month"]] = cell["sop"], cell["after"]
    # Keep every correction on its original decision, inside the same transaction.
    result = {"ok": True, "count": len(selected), "live_count": 0, "identity_skipped": 0}
    for did, edits in sorted(grouped.items()):
        saved = edit_committee_cells(store, did, edits, actor, admin, reason, void=body["action"] == "void")
        result["live_count"] += saved["live_count"]
        result["identity_skipped"] += saved["identity_skipped"]
    return result


def save(store, body, actor, admin=False):
    reason = text_field(body.get("reason"),"更正原因",500)
    actor = text_field(actor,"维护人",100)
    if not reason or not actor:
        raise ValidationError("请填写维护人和本次更正原因。")
    with store.lock:
        store.ensure_daily_snapshots()
        db = store.db
        db.execute("BEGIN IMMEDIATE")
        try:
            if body.get("kind") == "committee-batch":
                result = _save_batch(store, body, actor, admin, reason)
            else:
                data = _load(store,body.get("kind"),body.get("id"),actor,admin)
                selected = _selected(body,data[0])
                result = _apply(store, data, selected, body["action"], actor, reason)
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise
