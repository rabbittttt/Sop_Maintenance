"""Effective dates for SOP grid edits. Audit timestamps and original snapshots stay intact."""
import json
from collections import defaultdict

from .snapshot_plans import freeze_summary_plans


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


def _next_days(db, groups, day, start, end):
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
        WHERE a.month BETWEEN ? AND ? AND t.effective_day>?
          AND d.operation_id NOT LIKE 'history:%'
          AND NOT EXISTS (SELECT 1 FROM committee_backfills WHERE decision_id=d.id)
        GROUP BY a.model_key, a.month
    """, (start, end, day))
    for key, month, following in confirmations:
        for product in groups.get(key, ()):
            cell = product["id"], month
            result[cell] = min(following, result.get(cell, following))
    return result


def _related(groups):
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
    return related


def split(store, prepared, groups, day, recorded_at):
    """Return writes to the current ledger and all dated SOP edits in this save."""
    today = recorded_at[:10]
    if day == today:
        return prepared, []
    cells = [(key, row) for key, row in prepared if key[1] >= today[:7]]
    if not cells:
        return prepared, []
    products = {p["id"]: p for group in groups.values() for p in group}
    related = _related(groups)
    months = [key[1] for key, _ in cells]
    later = _next_days(store.db, groups, day, min(months), max(months))
    dated, blocked = [], set()
    for (pid, month), row in cells:
        following = min((later[other, month] for other in related[pid] if (other, month) in later), default=None)
        if following:
            blocked.add((pid, month))
        # The physical ledger already represents this edit from its recording
        # day onwards if it won. Historical reads only need the missing interval.
        dated.append((row, products[pid], following or today))
    return [(key, row) for key, row in prepared if key not in blocked], dated


def decision_inputs(store, request, dated, recorded_at):
    """Use the day's other version inputs when reconstructing an earlier total."""
    day = request["meeting_date"]
    if not dated:
        return None
    snapshot = store.db.execute("""SELECT id FROM snapshots WHERE business_date=?
                                   AND kind IN ('daily','sunday') AND auto_key IS NOT NULL""", (day,)).fetchone()
    if snapshot:
        source = store.get_snapshot(snapshot["id"])["plans"]
        plans = {}
        for row in source:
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
         json.dumps({**row, "updated_at": decision["recorded_at"]}, ensure_ascii=False),
         json.dumps(product, ensure_ascii=False)) for row, product, end in dated))


def annotate(store, items):
    """Cache counts by snapshot, original decision and correction."""
    intervals = store.db.execute("""
        SELECT effective_day, MAX(overlay_end), batch_id, 0 FROM dated_plan_inputs
        WHERE effective_day<overlay_end GROUP BY batch_id,effective_day
        UNION ALL
        SELECT effective_day, MAX(overlay_end), 0, correction_id FROM corrected_inputs
        WHERE effective_day<overlay_end GROUP BY correction_id,effective_day""").fetchall()
    if not intervals:
        return
    for item in items:
        if item["kind"] not in ("daily", "sunday"):
            continue
        day = item["business_date"]
        active = [(d,c) for start,end,d,c in intervals if start<=day<end]
        if not active:
            continue
        key = (max(d for d,_ in active),max(c for _,c in active))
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
        SELECT c.product_id,c.month,c.product_json,c.plan_json,c.effective_day,
               c.recorded_at AS written_at,c.batch_id AS decision_id,0 AS correction_id
        FROM dated_plan_inputs c
        WHERE c.effective_day<=? AND c.overlay_end>? AND (? IS NULL OR c.recorded_at<=?)
        UNION ALL
        SELECT c.product_id,c.month,c.product_json,
               json_object('product_id',c.product_id,'month',c.month,'sop',c.sop,
                           'owner',r.owner,'reason',r.reason,'updated_at',r.recorded_at),
               c.effective_day,r.recorded_at,0,c.correction_id
        FROM corrected_inputs c JOIN plan_corrections r ON r.id=c.correction_id
        WHERE c.effective_day<=? AND c.overlay_end>? AND (? IS NULL OR r.recorded_at<=?)
        ORDER BY written_at, correction_id, decision_id, effective_day
    """, (day, day, cutoff, cutoff)*2).fetchall()
    if not rows:
        return
    plans = {(p["product_id"], p["month"]): p for p in payload["plans"]}
    products = {p["id"] for p in payload["products"]}
    for p in plans.values():
        if "input_sop" in p:
            p["sop"] = p["input_sop"]
    for change in rows:
        pid, month = change["product_id"], change["month"]
        if pid not in products:
            payload["products"].append(json.loads(change["product_json"]))
            products.add(pid)
        row = json.loads(change["plan_json"])
        previous = plans.get((pid, month), {})
        for field in ("forecast", "actual_receipt"):
            row[field] = previous.get(field)
        plans[pid, month] = row
    payload["plans"] = list(plans.values())
    freeze_summary_plans(payload, payload.get("generation_rules", {}).get("groups", {}))
    decision = max(change["decision_id"] for change in rows)
    correction = max(change["correction_id"] for change in rows)
    if decision:
        item["plan_revision"] = decision
    if correction:
        item["correction_revision"] = correction
    item["plan_count"] = len(payload["plans"])
