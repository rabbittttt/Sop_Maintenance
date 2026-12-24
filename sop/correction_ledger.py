"""Append-only corrections. Original plan events and committee evidence remain immutable."""
import json

from .plan_scope import is_model_plan


def create_schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS plan_corrections (
            id INTEGER PRIMARY KEY, source TEXT NOT NULL, decision_id INTEGER,
            owner TEXT NOT NULL, reason TEXT NOT NULL, recorded_at TEXT NOT NULL,
            action TEXT NOT NULL, changes TEXT NOT NULL, payload TEXT, amounts TEXT);
        CREATE INDEX IF NOT EXISTS correction_decision ON plan_corrections(decision_id,id);
        CREATE TABLE IF NOT EXISTS corrected_inputs (
            correction_id INTEGER NOT NULL REFERENCES plan_corrections(id), source TEXT NOT NULL,
            product_id TEXT NOT NULL, month TEXT NOT NULL, effective_day TEXT NOT NULL,
            origin_at TEXT NOT NULL, ordinal INTEGER NOT NULL, overlay_end TEXT NOT NULL,
            voided INTEGER NOT NULL, sop INTEGER, product_json TEXT NOT NULL,
            PRIMARY KEY(correction_id,product_id,month));
        CREATE INDEX IF NOT EXISTS correction_key ON corrected_inputs(source,product_id,month,correction_id);
        CREATE INDEX IF NOT EXISTS correction_period ON corrected_inputs(overlay_end,effective_day);
        CREATE VIEW IF NOT EXISTS current_input_edits AS
            SELECT c.* FROM corrected_inputs c WHERE c.correction_id=(
                SELECT MAX(x.correction_id) FROM corrected_inputs x WHERE x.source=c.source
                AND x.product_id=c.product_id AND x.month=c.month);
        CREATE VIEW IF NOT EXISTS revised_decisions AS
            SELECT c.* FROM plan_corrections c WHERE c.decision_id IS NOT NULL AND c.id=(
                SELECT MAX(x.id) FROM plan_corrections x WHERE x.decision_id=c.decision_id);
        CREATE VIEW IF NOT EXISTS valid_committee_amounts AS
            SELECT a.decision_id,a.model_key,a.brand,a.model,a.month,a.sop FROM committee_amounts a
            WHERE NOT EXISTS (SELECT 1 FROM plan_corrections c WHERE c.decision_id=a.decision_id)
            UNION ALL
            SELECT c.decision_id, json_extract(j.value,'$.model_key'), json_extract(j.value,'$.brand'), json_extract(j.value,'$.model'),
                   json_extract(j.value,'$.month'), json_extract(j.value,'$.sop')
            FROM revised_decisions c, json_each(c.amounts) j;
        CREATE VIEW IF NOT EXISTS dated_plan_inputs AS
            SELECT d.id AS batch_id,d.operation_id,d.recorded_at,c.product_id,c.month,
                   c.effective_day,c.overlay_end,c.plan_json,c.product_json
            FROM dated_plan_cells c JOIN committee_decisions d ON d.id=c.decision_id
            UNION ALL SELECT * FROM standalone_plan_cells;
    """)
    history = db.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name='plan_input_history'").fetchone()
    if not history or "dated_plan_inputs" not in history[0]:
        # Replace the old decision-only join once on existing databases.
        db.executescript("""
        BEGIN IMMEDIATE;
        DROP VIEW IF EXISTS plan_input_history;
        CREATE VIEW plan_input_history AS
            SELECT COALESCE(e.operation_id,'event:'||e.id) AS source, e.product_id, e.month,
                   substr(e.recorded_at,1,10) AS day, e.recorded_at AS origin_at, e.id AS ordinal,
                   CASE WHEN e.action!='delete' THEN json_extract(e.after_json,'$.sop') END AS sop
            FROM events e WHERE e.entity='plan' AND COALESCE(e.operation_id,'') NOT LIKE 'correct:%'
              AND (e.action='delete' OR json_extract(e.before_json,'$.sop') IS NOT json_extract(e.after_json,'$.sop'))
              AND NOT EXISTS (SELECT 1 FROM dated_plan_inputs c
                  WHERE c.operation_id=e.operation_id AND c.product_id=e.product_id AND c.month=e.month)
              AND NOT EXISTS (SELECT 1 FROM corrected_inputs x WHERE x.source=COALESCE(e.operation_id,'event:'||e.id)
                  AND x.product_id=e.product_id AND x.month=e.month)
            UNION ALL
            SELECT c.operation_id,c.product_id,c.month,c.effective_day,c.recorded_at,
                   COALESCE((SELECT MAX(id) FROM events WHERE operation_id=c.operation_id),0),
                   json_extract(c.plan_json,'$.sop')
            FROM dated_plan_inputs c
            WHERE NOT EXISTS (SELECT 1 FROM corrected_inputs x WHERE x.source=c.operation_id
                              AND x.product_id=c.product_id AND x.month=c.month)
            UNION ALL
            SELECT source,product_id,month,effective_day,origin_at,ordinal,sop FROM current_input_edits WHERE NOT voided;
        COMMIT;
        """)
    for table in ("plan_corrections", "corrected_inputs"):
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action} BEFORE {action} ON {table}
                           BEGIN SELECT RAISE(ABORT, 'Corrections are immutable'); END""")
    _recover_crossed_totals(db)


def _recover_crossed_totals(db):
    """Project proven ID collisions from the audit trail, without writing business tables."""
    from .committee import _model_key

    db.execute("""CREATE TEMP TABLE IF NOT EXISTS recovered_totals (
        correction_id INTEGER, model_key TEXT, month TEXT, product_id TEXT, sop INTEGER,
        PRIMARY KEY(correction_id,model_key,month))""")
    # Only old committee edits can exhibit this defect. A later correction may
    # have copied an affected month without editing it. Stop carrying a fix at
    # a new edit, a void or any independently changed quantity.
    pending = {}
    for row in db.execute("""SELECT id,decision_id,changes,amounts,action FROM plan_corrections
                             WHERE decision_id IS NOT NULL ORDER BY id"""):
        cid, did = row["id"], row["decision_id"]
        edits = {(c["model_key"], c["month"]): c for c in json.loads(row["changes"]) if "model_key" in c}
        if not edits and did not in pending:
            continue
        values = {(a["model_key"], a["month"]): a["sop"] for a in json.loads(row["amounts"])}
        fixes = {k: v for k, v in pending.get(did, {}).items()
                 if k not in edits and k in values and values[k] == v[0]}
        missed = {k: c for k, c in edits.items() if row["action"] == "edit" and k in values
                  and c["after"] is not None and values[k] == c["sop"] != c["after"]}
        if missed:
            frozen = json.loads(db.execute("SELECT payload FROM plan_corrections WHERE id=?", (cid,)).fetchone()[0])
            owners = {p["id"]: _model_key(p) for p in frozen["products"] if is_model_plan(p)}
            plans = {(p["product_id"], p["month"]): p.get("sop") for p in frozen["plans"]}
            previous = db.execute("""SELECT amounts FROM plan_corrections WHERE decision_id=? AND id<?
                                     ORDER BY id DESC LIMIT 1""", (did, cid)).fetchone()
            before = json.loads(previous[0]) if previous else db.execute(
                "SELECT model_key,month,sop FROM committee_amounts WHERE decision_id=?", (did,))
            prior = {(a["model_key"], a["month"]): a["sop"] for a in before}
            for entry in db.execute("SELECT * FROM corrected_inputs WHERE correction_id=? AND voided=0", (cid,)):
                pid, month = entry["product_id"], entry["month"]
                product = json.loads(entry["product_json"])
                if product.get("id") != pid or not is_model_plan(product):
                    continue
                target = (_model_key(product), month)
                displaced = (owners.get(pid), month)
                if target not in missed or displaced in edits or displaced not in prior:
                    continue
                qty = missed[target]["after"]
                anchors = [i for i, key in owners.items() if key == target[0]]
                if (len(anchors) != 1 or (anchors[0], month) in plans or plans.get((pid, month)) != qty
                        or target not in prior or prior[target] != values[target] or entry["sop"] != qty
                        or values.get(displaced) != qty or prior[displaced] == qty):
                    continue
                # A repeated attempt on the same target must not turn the
                # previous misdirected quantity into the other model's baseline.
                last = pending.get(did, {}).get(displaced)
                original = last[2] if last and last[0] == prior[displaced] else prior[displaced]
                fixes[target] = (values[target], anchors[0], qty)
                fixes[displaced] = (qty, pid, original)
        if fixes:
            pending[did] = fixes
            db.executemany("INSERT OR REPLACE INTO temp.recovered_totals VALUES (?,?,?,?,?)",
                           [(cid, key, month, pid, qty) for (key, month), (_, pid, qty) in fixes.items()])
        else:
            pending.pop(did, None)
    if db.execute("SELECT 1 FROM temp.recovered_totals LIMIT 1").fetchone():
        db.execute("""CREATE TEMP VIEW IF NOT EXISTS valid_committee_amounts AS
            SELECT a.decision_id,a.model_key,a.brand,a.model,a.month,
                   CASE WHEN f.correction_id IS NULL THEN a.sop ELSE f.sop END AS sop
            FROM main.valid_committee_amounts a
            LEFT JOIN revised_decisions r ON r.decision_id=a.decision_id
            LEFT JOIN temp.recovered_totals f ON f.correction_id=r.id
                AND f.model_key=a.model_key AND f.month=a.month""")


def revision(db, decision_id, cutoff=None):
    row = db.execute("""SELECT * FROM plan_corrections WHERE decision_id=? AND (? IS NULL OR recorded_at<=?)
                        ORDER BY id DESC LIMIT 1""", (decision_id, cutoff, cutoff)).fetchone()
    if not row:
        return None
    fixes = db.execute("SELECT * FROM temp.recovered_totals WHERE correction_id=?", (row["id"],)).fetchall()
    if not fixes:
        return row
    payload, amounts = json.loads(row["payload"]), json.loads(row["amounts"])
    plans = {(p["product_id"],p["month"]): p for p in payload["plans"]}
    cells = {(a["model_key"],a["month"]): a for a in amounts}
    for fix in fixes:
        pid, month = fix["product_id"], fix["month"]
        cells[fix["model_key"],month]["sop"] = fix["sop"]
        plans.setdefault((pid,month), {"product_id":pid,"month":month})["sop"] = fix["sop"]
    payload["plans"] = list(plans.values())
    return {**dict(row), "payload":json.dumps(payload,ensure_ascii=False), "amounts":json.dumps(amounts,ensure_ascii=False)}


def revised_values(db, decision_id, cutoff, payload, amounts):
    row = revision(db, decision_id, cutoff)
    return (row["payload"], json.loads(row["amounts"])) if row else (payload, amounts)
