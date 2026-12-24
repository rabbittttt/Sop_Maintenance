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


def _load(store, kind, entry, actor, admin):
    if kind not in ("committee", "plan") or not str(entry).isascii() or not str(entry).isdigit() or len(str(entry))>18:
        raise ValidationError("请选择有效的原记录。")
    db = store.db
    source, origin, decision = _original(db, kind, int(entry))
    owners = {origin["owner"]}
    if decision:
        owners.add(decision["owner"])
    if not admin and (not actor or any(owner.casefold()!=actor.casefold() for owner in owners)):
        raise CorrectionDenied("仅原维护人或管理员可以更正这笔记录。")
    day = decision["effective_day"] if decision else origin["recorded_at"][:10]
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
            cells.append({"label": a["brand"]+" "+a["model"], "month": month, "model_key":key, "sop":a["sop"]})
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


def preview(store, kind, entry, actor, admin=False):
    with store.lock:
        return _load(store, kind, entry, actor, admin)[0]


def _selected(body, preview):
    if body.get("base_revision")!=preview["base_revision"]:
        raise ConflictError([{"message":"计划或原记录已更新，请重新打开核对。"}])
    action, changes = body.get("action"), body.get("changes")
    if action not in ("edit","void") or not isinstance(changes,list) or not 1<=len(changes)<=20000:
        raise ValidationError("请选择需要修改或作废的明细。")
    seen, selected = set(), []
    for item in changes:
        if not isinstance(item,dict) or set(item)!=({"index","sop"} if action=="edit" else {"index"}):
            raise ValidationError("更正明细无效。")
        index = item["index"]
        if type(index) is not int or not 0<=index<len(preview["cells"]) or index in seen:
            raise ValidationError("更正明细重复或不存在。")
        seen.add(index)
        cell = preview["cells"][index]
        if cell.get("identity_conflict"):
            raise ValidationError(f"{cell['label']} 的原编号与当前车型或版本冲突，本批更正未保存。")
        value = quantity(item["sop"], False) if action=="edit" else None
        if action=="void" or value!=cell["sop"]:
            selected.append({**cell,"after":value})
    if not selected:
        raise ValidationError("计划量没有变化。")
    return selected


def _update_frozen(frozen, amounts, inputs, groups, products, selected, void, owner, now):
    """Project the edited cells back into the original model/version hierarchy."""
    plans = {(p["product_id"],p["month"]):p for p in frozen["plans"]}
    frozen_groups = committee._model_groups(frozen)
    linked = committee.contributors(frozen_groups, frozen_groups)
    changes, touched, anchors = {}, set(), {}
    removed = {(c["model_key"], c["month"]) for c in selected if void and "model_key" in c}
    for cell in selected:
        month = cell["month"]
        if "product_id" in cell:
            changes[cell["product_id"], month] = cell["after"]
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
                if (pid,month) in inputs:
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
        if void:
            plans.pop((pid,month),None)
        else:
            plans[pid,month] = {**plans.get((pid,month),{}),"product_id":pid,"month":month,
                                "sop":value,"owner":owner,"updated_at":now,"actual_receipt":None}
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



def _apply_inputs(store, source, origin, day, did, changes, groups, products, void, owner, now, cid, reason, selected):
    """Compare with business time, never treat today's correction as a later save."""
    db = store.db
    reason = "历史计划更正 · " + reason
    months = [cell["month"] for cell in selected]
    ordinal = db.execute("SELECT MAX(id) FROM events WHERE operation_id=?", (source,)).fetchone()[0] or (
        origin["id"] if source.startswith("event:") else 0)
    current = (day, origin["recorded_at"], ordinal)
    prior, following = {}, {}
    history = db.execute("""SELECT * FROM plan_input_history WHERE month BETWEEN ? AND ? AND source!=?
                            ORDER BY day,origin_at,ordinal""", (min(months), max(months), source))
    for r in history:
        key = r["product_id"],r["month"]
        if (r["day"],r["origin_at"],r["ordinal"]) < current:
            prior[key] = r["sop"]
        else:
            following.setdefault(key,r["day"])
    # An explicit confirmation can retain unchanged quantities without a plan event.
    confirmed = db.execute("""SELECT a.model_key,a.month,MIN(t.effective_day)
        FROM valid_committee_amounts a JOIN committee_dates t ON t.id=a.decision_id
        JOIN committee_decisions d ON d.id=t.id WHERE a.month BETWEEN ? AND ?
        AND d.id!=? AND (t.effective_day>? OR (t.effective_day=? AND d.recorded_at>?))
        GROUP BY a.model_key,a.month""", (min(months),max(months),did or 0,day,day,current[1]))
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
    saved, created, identity_skipped = [], set(), 0
    for (pid,month), desired in changes.items():
        p = products[pid]
        model_key = committee._model_key(p)
        if did and ((pid in catalog and (current_keys.get(pid)!=model_key or is_model_plan(catalog[pid])!=is_model_plan(p))) or
                    any(q["id"] != pid and is_model_plan(q) == is_model_plan(p)
                        and (is_model_plan(p) or q.get("version") == p.get("version"))
                        for q in groups.get(model_key,()))):
            # Updating a historical decision does not authorize writing through
            # a reused ID or creating a second total in the current catalog.
            identity_skipped += 1
            continue
        related_ids = {pid, *related[pid], *(x["id"] for x in groups.get(model_key,()))}
        later = min((following[i,month] for i in related_ids if (i,month) in following),default=None)
        value = prior.get((pid,month)) if void else desired
        db.execute("""INSERT INTO corrected_inputs VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (cid,source,pid,month,*current,later or now[:10],int(void),value,_json(p)))
        if later or month<now[:7]:
            continue
        if pid not in catalog:
            peers = groups.get(model_key,[])
            if value is None or not is_model_plan(p) or not any(x.get("active",True) for x in peers):
                continue
            labels = {"brand":p["brand"],"model":p["model"],"version":MODEL_PLAN_LABEL,
                      "plan_level":"model","lifecycle_set":True}
            db.execute("""INSERT INTO product_catalog
                (id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month)
                VALUES (?,'{}',?,1,0,1,?,?,?)""", (pid,_json(labels),now,now,now[:7]))
            catalog[pid] = p
            current_keys[pid] = model_key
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


def _apply(store, data, selected, action, actor, reason):
    """Write one revision inside the caller's transaction."""
    preview_data,source,origin,did,frozen,amounts,inputs,groups,products = data
    void = action=="void"
    now = stamp(store.clock())
    changes = _update_frozen(frozen,amounts,inputs,groups,products,selected,void,actor,now)
    cid = store.db.execute("""INSERT INTO plan_corrections
        (source,decision_id,owner,reason,recorded_at,action,changes,payload,amounts)
        VALUES (?,?,?,?,?,?,?,?,?)""",(source,did,actor,reason,now,action,_json(selected),
        _json(frozen) if did else None,_json(list(amounts.values())) if did else None)).lastrowid
    live, skipped = _apply_inputs(store,source,origin,preview_data["day"],did,changes,groups,products,
                                  void,actor,now,cid,reason,selected)
    return {"ok":True,"count":len(selected),"live_count":live,"correction_id":cid,"identity_skipped":skipped}


def edit_committee_cells(store, decision_id, edits, actor, admin, reason):
    """Resolve frozen model/month pairs after the entry batch has checked its revision."""
    data = _load(store, "committee", decision_id, actor, admin)
    preview_data = data[0]
    selected = []
    for cell in preview_data["cells"]:
        pair = cell["model_key"], cell["month"]
        if pair in edits:
            previous, value = edits[pair]
            if cell["sop"] != previous or value == previous:
                raise ValidationError("原决策量已变化或与更正量相同，请核对。")
            selected.append({**cell, "after": quantity(value, False)})
    if not selected or len(selected) != len(edits):
        raise ValidationError("未找到需更正的原计委车型和月份。")
    return _apply(store, data, selected, "edit", actor, reason)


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
            data = _load(store,body.get("kind"),body.get("id"),actor,admin)
            selected = _selected(body,data[0])
            result = _apply(store, data, selected, body["action"], actor, reason)
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise
