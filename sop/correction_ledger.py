"""Append-only corrections. Original plan events and committee evidence remain immutable."""
import json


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


def revision(db, decision_id, cutoff=None):
    return db.execute("""SELECT * FROM plan_corrections WHERE decision_id=? AND (? IS NULL OR recorded_at<=?)
                         ORDER BY id DESC LIMIT 1""", (decision_id, cutoff, cutoff)).fetchone()


def revised_values(db, decision_id, cutoff, payload, amounts):
    row = revision(db, decision_id, cutoff)
    return (row["payload"], json.loads(row["amounts"])) if row else (payload, amounts)
