"""Remove a single committee confirmation without undoing its plan edits."""
from .store import ConflictError, ModelAdminRequired, ValidationError, stamp


def install(db):
    # Upgrade the old unconditional guards once, in the same transaction as
    # their replacements. A direct delete without a matching audit still fails.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='committee_deletions'").fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS committee_deletions (
            id INTEGER PRIMARY KEY, decision_id INTEGER NOT NULL UNIQUE,
            owner TEXT NOT NULL, recorded_at TEXT NOT NULL)""")
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS committee_deletions_no_{action}
                BEFORE {action} ON committee_deletions
                BEGIN SELECT RAISE(ABORT, 'Deletion audit is immutable'); END""")
        for name, table, key in (
                ("committee_decisions", "committee_decisions", "id"),
                ("committee_amounts", "committee_amounts", "decision_id"),
                ("committee_dates", "committee_meeting_dates", "decision_id"),
                ("dated_plans", "dated_plan_cells", "decision_id")):
            db.execute(f"DROP TRIGGER IF EXISTS {name}_no_delete")
            db.execute(f"""CREATE TRIGGER {name}_no_delete BEFORE DELETE ON {table}
                WHEN NOT EXISTS (SELECT 1 FROM committee_deletions WHERE decision_id=OLD.{key})
                BEGIN SELECT RAISE(ABORT, 'Committee history is immutable'); END""")
        # Corrections also carry independent SOP inputs. Only their link and
        # copies of the frozen decision may be cleared; the audit stays intact.
        db.execute("DROP TRIGGER IF EXISTS plan_corrections_no_update")
        db.execute("""CREATE TRIGGER plan_corrections_no_update BEFORE UPDATE ON plan_corrections
            WHEN NOT EXISTS (SELECT 1 FROM committee_deletions WHERE decision_id=OLD.decision_id)
              OR NEW.decision_id IS NOT NULL OR NEW.payload IS NOT NULL OR NEW.amounts IS NOT NULL
              OR (NEW.id, NEW.source, NEW.owner, NEW.reason, NEW.recorded_at, NEW.action, NEW.changes)
                 IS NOT (OLD.id, OLD.source, OLD.owner, OLD.reason, OLD.recorded_at, OLD.action, OLD.changes)
            BEGIN SELECT RAISE(ABORT, 'Corrections are immutable'); END""")
        db.commit()
    except Exception:
        db.rollback()
        raise


def delete_decision(store, body, actor, *, admin=False):
    if not admin or not actor:
        raise ModelAdminRequired("仅管理员可以永久删除计委记录。")
    did = body.get("id")
    if (set(body) != {"id", "revision"} or type(did) is not int or not 0 < did <= 2**63 - 1
            or not isinstance(body["revision"], str)):
        raise ValidationError("请选择一条计委记录并核对后删除。")
    with store.lock:
        db = store.db
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("""SELECT t.date_revision, COALESCE(c.id,0) FROM committee_dates t
                                LEFT JOIN revised_decisions c ON c.decision_id=t.id WHERE t.id=?""", (did,)).fetchone()
            if not row:
                raise ValidationError("该计委记录已不存在，请刷新列表。")
            if body["revision"] != f"{did}:{row[0]}:{row[1]}":
                raise ConflictError([{"message": "计委记录已更新，请重新核对后再删除。"}])
            db.execute("INSERT INTO committee_deletions(decision_id,owner,recorded_at) VALUES (?,?,?)",
                       (did, actor, stamp(store.clock())))
            # A backdated grid save can include independent edits, even outside
            # the confirmed scope. Preserve the original plan timeline.
            db.execute("""INSERT INTO standalone_plan_cells
                          (batch_id,operation_id,recorded_at,product_id,month,effective_day,overlay_end,plan_json,product_json)
                          SELECT d.id,d.operation_id,d.recorded_at,c.product_id,c.month,
                                 c.effective_day,c.overlay_end,c.plan_json,c.product_json
                          FROM dated_plan_cells c JOIN committee_decisions d ON d.id=c.decision_id
                          WHERE d.id=?""", (did,))
            db.execute("""UPDATE plan_corrections SET decision_id=NULL,payload=NULL,amounts=NULL
                          WHERE decision_id=?""", (did,))
            for table in ("dated_plan_cells", "committee_backfills", "committee_meeting_dates", "committee_amounts"):
                db.execute(f"DELETE FROM {table} WHERE decision_id=?", (did,))
            db.execute("DELETE FROM committee_decisions WHERE id=?", (did,))
            # Keep the idempotency keys, without replaying a deleted decision.
            db.execute("""UPDATE grid_batch_requests SET result='{"committee_deleted":true}'
                          WHERE json_extract(result,'$.committee.id')=? OR json_extract(result,'$.decision_id')=?""",
                       (did, did))
            db.commit()
        except Exception:
            db.rollback()
            raise
    return {"ok": True, "id": did}
