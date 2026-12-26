"""Effective dates for SOP grid edits. Audit timestamps and original snapshots stay intact."""
import json
from collections import defaultdict

from .order_identity import YEAR
from .plan_scope import is_model_plan
from .snapshot_plans import freeze_summary_plans, snapshot_catalog
from .source_rules import product_display_model


def _identity(product):
    return (product.get("brand"), "".join(product_display_model(product).split()), product.get("summary_generation"),
            product.get("parent_generation"), None if is_model_plan(product) else product.get("version", ""))


def _snapshot_products(payload):
    # Raw snapshot products can lack the displayed year or parent. Recreate
    # them with that snapshot's own hierarchy before comparing any IDs.
    catalog = snapshot_catalog(payload)
    products = {p["id"]: p for p in payload["products"]}
    products.update({p["id"]: p for p in catalog["products"] + catalog.get("generation_members", {}).get("products", [])
                     if not p.get("read_only")})
    return products


def _indexed_products(products):
    ids = defaultdict(set)
    for p in products.values():
        ids[_identity(p)].add(p["id"])
    return ids


def _resolve(product, products, ids):
    """A recycled ID cannot override a unique complete model/version label."""
    pid = product["id"]
    identity = _identity(product)
    matches = ids.get(identity)
    if matches:
        if len(matches) > 1:
            exact = {i for i in matches if product_display_model(products[i]) == product_display_model(product)}
            if not exact:
                return None
            matches = exact
        if pid in matches:
            return pid
        return next(iter(matches)) if len(matches) == 1 else None
    if pid in products:
        old = _identity(products[pid])
        if (old[0] != identity[0] or old[2:4] != identity[2:4] or YEAR.findall(old[1]) != YEAR.findall(identity[1])
                or is_model_plan(products[pid]) != is_model_plan(product)):
            return None
    # A simple rename with no competing label keeps its stable ID. A product
    # added after the snapshot can also be supplied by a backdated save.
    return pid


def create_schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS dated_plan_cells (
            decision_id INTEGER NOT NULL REFERENCES committee_decisions(id),
            product_id TEXT NOT NULL, month TEXT NOT NULL,
            effective_day TEXT NOT NULL, overlay_end TEXT NOT NULL,
            plan_json TEXT NOT NULL, product_json TEXT NOT NULL,
            PRIMARY KEY (decision_id, product_id, month));
        CREATE INDEX IF NOT EXISTS dated_plan_day ON dated_plan_cells(overlay_end, effective_day);
        CREATE INDEX IF NOT EXISTS dated_plan_month ON dated_plan_cells(month, effective_day);
        CREATE TRIGGER IF NOT EXISTS dated_plans_no_update BEFORE UPDATE ON dated_plan_cells
          BEGIN SELECT RAISE(ABORT, 'Dated plans are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS dated_plans_no_delete BEFORE DELETE ON dated_plan_cells
          BEGIN SELECT RAISE(ABORT, 'Dated plans are immutable'); END;
        CREATE TABLE IF NOT EXISTS standalone_plan_cells (
            batch_id INTEGER NOT NULL, operation_id TEXT, recorded_at TEXT NOT NULL,
            product_id TEXT NOT NULL, month TEXT NOT NULL, effective_day TEXT NOT NULL,
            overlay_end TEXT NOT NULL, plan_json TEXT NOT NULL, product_json TEXT NOT NULL,
            PRIMARY KEY (batch_id, product_id, month));
        CREATE INDEX IF NOT EXISTS standalone_plan_day ON standalone_plan_cells(overlay_end, effective_day);
        CREATE INDEX IF NOT EXISTS standalone_plan_source ON standalone_plan_cells(operation_id, product_id, month);
        CREATE TRIGGER IF NOT EXISTS standalone_plans_no_update BEFORE UPDATE ON standalone_plan_cells
          BEGIN SELECT RAISE(ABORT, 'Dated plans are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS standalone_plans_no_delete BEFORE DELETE ON standalone_plan_cells
          BEGIN SELECT RAISE(ABORT, 'Dated plans are immutable'); END;
    """)


def same_day_order(db, day, decision):
    """Compare same-level meetings by period and sequence before entry time."""
    if not decision:
        return {}
    rows = db.execute("""SELECT d.operation_id,d.period,d.meeting_no FROM committee_decisions d
        JOIN committee_dates t ON t.id=d.id
        WHERE t.effective_day=? AND d.level=? AND d.operation_id IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM committee_backfills WHERE decision_id=d.id)""",
        (day, decision["level"]))
    current = decision["period"], decision["meeting_no"]
    return {op: (period, number) > current for op, period, number in rows if (period, number) != current}


def _next_days(db, groups, day, start, end, order):
    # A dated edit that also became current has a normal audit event. Count it
    # once, at the decision date, never again at the time it was typed in.
    rows = db.execute("""SELECT product_id,month,MIN(day) FROM plan_input_history
                         WHERE month BETWEEN ? AND ? AND day>? GROUP BY product_id,month""",
                      (start, end, day))
    result = {(pid, month): following for pid, month, following in rows}
    # Confirming an unchanged model is also a boundary. History-only tags
    # and matching imports never publish a new current SOP plan.
    confirmations = db.execute("""
        SELECT a.model_key, a.month, MIN(t.effective_day)
        FROM valid_committee_amounts a JOIN committee_dates t ON t.id=a.decision_id
        JOIN committee_decisions d ON d.id=a.decision_id
        WHERE a.month BETWEEN ? AND ? AND (t.effective_day>? OR
              (t.effective_day=? AND d.operation_id IN (SELECT value FROM json_each(?))))
          AND COALESCE(d.operation_id,'') NOT LIKE 'history:%'
          AND NOT EXISTS (SELECT 1 FROM committee_backfills WHERE decision_id=d.id)
        GROUP BY a.model_key, a.month
    """, (start, end, day, day, json.dumps([op for op, later in order.items() if later])))
    for key, month, following in confirmations:
        for product in groups.get(key, ()):
            cell = product["id"], month
            result[cell] = min(following, result.get(cell, following))
    return result


def day_context(store, groups, day):
    snapshot = store.db.execute("""SELECT id FROM snapshots WHERE business_date=?
                                   AND kind IN ('daily','sunday') AND auto_key IS NOT NULL""", (day,)).fetchone()
    if not snapshot:
        return None, {}
    detail = store.get_snapshot(snapshot["id"])
    previous = _snapshot_products(detail)
    identities = _indexed_products(previous)
    historical = {p["id"]: _resolve(p, previous, identities) for group in groups.values() for p in group}
    return detail, historical


def _related(groups, historical):
    # A late total, including the first manual total for a version-only model,
    # must not mask newer detail. Conversely, respect an already set total.
    related = defaultdict(set)
    for products in groups.values():
        ids = {p["id"] for p in products}
        for p in products:
            pid = p["id"]
            related[pid].update(ids)
            for member in p.get("summary_member_product_ids", []):
                related[pid].add(member)
                related[member].add(pid)
    # A later save may have used the ID that belonged to the same product on
    # the meeting day. It still ends the effect of the backdated entry.
    for ids in related.values():
        ids.update({historical[pid] for pid in ids if historical.get(pid)})
    return related


def split(store, prepared, groups, decision, recorded_at):
    """Return writes to the current ledger and all dated SOP edits in this save."""
    today = recorded_at[:10]
    day = decision["meeting_date"]
    order = same_day_order(store.db, day, decision)
    if day == today and not any(order.values()):
        return prepared, [], None
    cells = [(key, row) for key, row in prepared if key[1] >= today[:7]]
    if not cells:
        return prepared, [], None
    products = {p["id"]: p for group in groups.values() for p in group}
    context = day_context(store, groups, day)
    related = _related(groups, context[1])
    months = [key[1] for key, _ in cells]
    later = _next_days(store.db, groups, day, min(months), max(months), order)
    dated, blocked = [], set()
    for (pid, month), row in cells:
        following = min((later[other, month] for other in related[pid] if (other, month) in later), default=None)
        if following:
            blocked.add((pid, month))
        # The physical ledger already represents this edit from its recording
        # day onwards if it won. Historical reads only need the missing interval.
        if following or day != today:
            dated.append((row, products[pid], following or today))
    return [(key, row) for key, row in prepared if key not in blocked], dated, context


def decision_inputs(store, request, dated, recorded_at, groups, context):
    """Use the day's other version inputs when reconstructing an earlier total."""
    detail, historical = context
    if detail:
        from .store import ValidationError

        current = {p["id"] for group in groups.values() for p in group}
        current.update(p["id"] for _, p, _ in dated)
        # Resolve every sibling, including those not edited in this save.
        # Never let two current products claim one historical quantity.
        linked = {}
        for pid in current:
            old = historical[pid]
            if old is None or old in linked:
                raise ValidationError("决议日快照与当前车型或版本无法一一对应，本批计划未保存。")
            linked[old] = pid
        plans = {}
        for row in detail["plans"]:
            if row["product_id"] not in linked:
                continue
            row = {**row, "product_id":linked[row["product_id"]]}
            if "input_sop" in row:
                raw = row["input_sop"]
                row = {k: v for k, v in row.items() if k not in
                       ("auto_sop", "input_sop", "derived", "partial", "auto_known_members", "auto_total_members")}
                row["sop"] = raw
            plans[row["product_id"], row["month"]] = row
    else:
        # Pre-installation dates have no automatic snapshot. Keep the submitted
        # grid's unchanged inputs for the committee material.
        plans = {(r["product_id"], r["month"]): dict(r) for r in store.db.execute(
            "SELECT * FROM plans WHERE month BETWEEN ? AND ?", (request["start_month"], request["end_month"]))}
    for row, _, _ in dated:
        key = row["product_id"], row["month"]
        baseline = plans.get(key, {})
        plans[key] = {**row, "updated_at": recorded_at, "forecast": baseline.get("forecast"),
                      "actual_receipt": baseline.get("actual_receipt")}
    return plans.values()


def record(db, decision, dated):
    db.executemany("""INSERT INTO dated_plan_cells
        (decision_id,product_id,month,effective_day,overlay_end,plan_json,product_json)
        VALUES (?,?,?,?,?,?,?)""", (
        (decision["id"], row["product_id"], row["month"], decision["meeting_date"], end,
         json.dumps({**row, "updated_at": decision["meeting_date"]}, ensure_ascii=False),
         json.dumps(product, ensure_ascii=False)) for row, product, end in dated))


def annotate(store, items):
    """Cache counts by snapshot, original decision, correction and meeting date revision."""
    intervals = store.db.execute("""
        SELECT COALESCE(t.effective_day, c.effective_day), MAX(c.overlay_end), c.batch_id, 0,
               CASE WHEN (SELECT COUNT(*) FROM committee_meeting_dates m WHERE m.decision_id=c.batch_id) > 1
                    THEN COALESCE(t.date_revision, 0) ELSE 0 END AS date_rev
        FROM dated_plan_inputs c LEFT JOIN committee_dates t ON t.id=c.batch_id
        WHERE COALESCE(t.effective_day, c.effective_day)<c.overlay_end
        GROUP BY c.batch_id, COALESCE(t.effective_day, c.effective_day), date_rev
        UNION ALL
        SELECT effective_day, MAX(overlay_end), 0, correction_id, 0 FROM corrected_inputs
        WHERE effective_day<overlay_end GROUP BY correction_id,effective_day""").fetchall()
    if not intervals:
        return
    for item in items:
        if item["kind"] not in ("daily", "sunday"):
            continue
        day = item["business_date"]
        active = [(d,c,dr) for start,end,d,c,dr in intervals if start<=day<end]
        if not active:
            continue
        key = (max(d for d,_,_ in active), max(c for _,c,_ in active), max(dr for _,_,dr in active))
        cached = store.snapshot_plan_counts.get(item["id"])
        if not cached or cached[0]!=key:
            cached = (key, store.get_snapshot(item["id"])["snapshot"])
            store.snapshot_plan_counts[item["id"]] = cached
        item.update(cached[1])


def project(db, item, payload, *, cutoff=None):
    """Apply late entries and their amendments in business order."""
    if item["kind"] not in ("daily", "sunday"):
        return
    day = item["business_date"]
    rows = db.execute("""
        SELECT c.product_id,c.month,c.product_json,c.plan_json,
               COALESCE(t.effective_day, c.effective_day) AS effective_day,
               c.operation_id AS source,0 AS voided,
               c.recorded_at AS written_at,c.batch_id AS decision_id,0 AS correction_id,
               CASE WHEN (SELECT COUNT(*) FROM committee_meeting_dates m WHERE m.decision_id=c.batch_id) > 1
                    THEN COALESCE(t.date_revision, 0) ELSE 0 END AS date_revision
        FROM dated_plan_inputs c LEFT JOIN committee_dates t ON t.id=c.batch_id
        WHERE COALESCE(t.effective_day, c.effective_day)<=? AND c.overlay_end>? AND (? IS NULL OR c.recorded_at<=?)
        UNION ALL
        SELECT c.product_id,c.month,c.product_json,
               json_object('product_id',c.product_id,'month',c.month,'sop',c.sop,
                           'owner',r.owner,'reason',r.reason,'updated_at',c.effective_day),
               c.effective_day,c.source,c.voided,r.recorded_at,0,c.correction_id,0
        FROM corrected_inputs c JOIN plan_corrections r ON r.id=c.correction_id
        WHERE c.effective_day<=? AND c.overlay_end>? AND (? IS NULL OR r.recorded_at<=?)
        ORDER BY written_at, correction_id, decision_id, effective_day
    """, (day, day, cutoff, cutoff)*2).fetchall()
    if not rows:
        return
    plans = {(p["product_id"], p["month"]): p for p in payload["plans"]}
    frozen_days = {key: (p.get("updated_at") or "")[:10] for key, p in plans.items()}
    products = _snapshot_products(payload)
    identities = _indexed_products(products)
    voided = {(c["source"], c["product_id"], c["month"]) for c in rows if c["voided"]}
    for p in plans.values():
        if "input_sop" in p:
            p["sop"] = p["input_sop"]
    for change in rows:
        product = json.loads(change["product_json"])
        pid, month = _resolve(product, products, identities), change["month"]
        if pid is None or product["id"] != change["product_id"]:
            continue
        # A void carries the prior value of the recording-time ID. Where the
        # snapshot used another ID, undo the overlay and retain its own prior.
        if pid != change["product_id"] and (change["source"], change["product_id"], month) in voided:
            continue
        previous = plans.get((pid, month), {})
        if pid != change["product_id"] and frozen_days.get((pid, month), "") > change["effective_day"]:
            continue
        if pid not in products:
            payload["products"].append(product)
            products[pid] = product
            identities[_identity(product)].add(pid)
        row = json.loads(change["plan_json"])
        row["product_id"] = pid
        # Use the business effective date for SOP freshness checks, and retain
        # the untouched forecast timestamp separately.
        row["updated_at"] = change["effective_day"]
        if previous.get("forecast") is not None:
            row["forecast_updated_at"] = previous.get("forecast_updated_at") or previous.get("updated_at")
        for field in ("forecast", "actual_receipt"):
            row[field] = previous.get(field)
        plans[pid, month] = row
    payload["plans"] = list(plans.values())
    freeze_summary_plans(payload, payload.get("generation_rules", {}).get("groups", {}))
    decision = max(change["decision_id"] for change in rows)
    correction = max(change["correction_id"] for change in rows)
    date_rev = max(change["date_revision"] for change in rows)
    if decision:
        item["plan_revision"] = decision
    if correction:
        item["correction_revision"] = correction
    if date_rev:
        item["date_revision"] = date_rev
    item["plan_count"] = len(payload["plans"])
