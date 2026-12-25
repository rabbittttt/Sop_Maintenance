"""Weekly SOP sign-off by brand, using Beijing business dates and the plan audit ledger."""
from datetime import datetime, time, timedelta
import json

from .store import TZ, ValidationError, stamp, text_field

BRANDS = ("智界", "享界", "尊界")
ISSUE_TYPE = "sop_weekly_missing"


def create_schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sop_weekly_keeps (
            id INTEGER PRIMARY KEY, week_start TEXT NOT NULL, brand TEXT NOT NULL,
            owner TEXT NOT NULL, recorded_at TEXT NOT NULL, UNIQUE(week_start,brand));
        CREATE TRIGGER IF NOT EXISTS sop_weekly_keeps_no_update BEFORE UPDATE ON sop_weekly_keeps
            BEGIN SELECT RAISE(ABORT, 'Weekly confirmations are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS sop_weekly_keeps_no_delete BEFORE DELETE ON sop_weekly_keeps
            BEGIN SELECT RAISE(ABORT, 'Weekly confirmations are immutable'); END;
    """)


def boundaries(now):
    today = now.astimezone(TZ).date() if now.tzinfo else now.date()
    monday = today - timedelta(days=today.weekday())
    return monday.isoformat(), datetime.combine(monday + timedelta(days=4), time(15), TZ)


def next_check(started, now):
    """Wake at the cutoff even when the periodic worker started between minutes."""
    _, cutoff = boundaries(started)
    if stamp(started) >= stamp(cutoff):
        return 60
    remaining = (cutoff - (now if now.tzinfo else now.replace(tzinfo=TZ))).total_seconds()
    return min(60, max(0, remaining))


def _committee_activity(db, start, now):
    # The work happened on the entry date, independently of the decision's
    # effective date. Read only this week's batches, including tags and backfills.
    decisions = db.execute("""SELECT id, owner, recorded_at FROM committee_decisions
                              WHERE recorded_at BETWEEN ? AND ? ORDER BY id""", (start, now))
    for decision, owner, at in decisions:
        # A broad scope can include empty brands. Zero is a valid confirmation.
        # A blank first filled by a correction counts only at the correction time.
        brands = db.execute("""SELECT DISTINCT a.brand FROM valid_committee_amounts a
            JOIN committee_amounts original USING(decision_id, model_key, month)
            WHERE a.decision_id=? AND a.sop IS NOT NULL AND original.sop IS NOT NULL""", (decision,))
        for (brand,) in brands:
            if brand in BRANDS:
                yield brand, "confirmed", owner, at, decision


def _correction_activity(db, start, now):
    # Only the cells the operator corrected count, not every brand in the
    # attached decision. Retain earlier edits for the Friday cutoff until voided.
    rows = db.execute("""SELECT DISTINCT json_extract(i.product_json, '$.brand'),
                             c.owner, c.recorded_at, c.id
        FROM plan_corrections c JOIN corrected_inputs i ON i.correction_id=c.id
        WHERE c.recorded_at BETWEEN ? AND ? AND c.action='edit'
          AND NOT EXISTS (SELECT 1 FROM current_input_edits x WHERE x.voided=1
                AND x.source=i.source AND x.product_id=i.product_id AND x.month=i.month)
        ORDER BY c.id""", (start, now))
    for brand, owner, at, entry in rows:
        if brand in BRANDS:
            yield brand, "corrected", owner, at, entry


def _activity(store, start, now):
    # Resolve brands as they were at the time of the save, including new models
    # created by the same grid or workbook transaction. No reads of sales files.
    db = store.db
    versions = {}
    rows = db.execute("""SELECT e.id,e.product_id,e.recorded_at,e.owner,
            COALESCE((SELECT MAX(c.id) FROM catalog_versions c WHERE c.operation_id=e.operation_id),
                     v.catalog_id,(SELECT c.id FROM catalog_versions c WHERE c.recorded_at<=e.recorded_at
                                   ORDER BY c.recorded_at DESC,c.id DESC LIMIT 1)) AS catalog_id
        FROM events e LEFT JOIN plan_save_versions v ON v.operation_id=e.operation_id
        WHERE e.recorded_at>=? AND e.recorded_at<=? AND e.entity='plan' AND e.action!='delete'
          AND e.month>=substr(e.recorded_at,1,7)
          AND COALESCE(e.operation_id,'') NOT LIKE 'correct:%'
          AND NOT EXISTS (SELECT 1 FROM current_input_edits x WHERE x.voided=1
                AND x.source=COALESCE(e.operation_id,'event:'||e.id) AND x.product_id=e.product_id AND x.month=e.month)
          AND json_extract(e.before_json,'$.sop') IS NOT json_extract(e.after_json,'$.sop')
        ORDER BY e.id""", (start, now))
    for event, product, at, owner, catalog in rows:
        if catalog not in versions:
            saved = db.execute("SELECT payload FROM catalog_versions WHERE id=?", (catalog,)).fetchone()
            versions[catalog] = {p["id"]:p.get("brand") for p in json.loads(saved[0])} if saved else {}
        brand = versions[catalog].get(product)
        if brand in BRANDS:
            yield brand, "edited", owner, at, event
    yield from _committee_activity(db, start, now)
    yield from _correction_activity(db, start, now)
    for row in db.execute("""SELECT json_extract(c.product_json, '$.brand'),
                                    json_extract(c.plan_json, '$.owner'), c.recorded_at, c.batch_id
                             FROM standalone_plan_cells c
                             WHERE c.recorded_at>=? AND c.recorded_at<=? AND c.month>=substr(c.recorded_at,1,7)
                               AND NOT EXISTS (SELECT 1 FROM current_input_edits x WHERE x.voided=1
                                   AND x.source=c.operation_id AND x.product_id=c.product_id AND x.month=c.month)
                             ORDER BY c.batch_id""", (start, now)):
        if row[0] in BRANDS:
            yield row[0], "edited", row[1] or "", row[2], row[3]
    for row in db.execute("""SELECT brand,owner,recorded_at,id FROM sop_weekly_keeps
                             WHERE week_start=? AND recorded_at<=?""", (start, now)):
        yield row[0], "kept", row[1], row[2], row[3]


def status(store, now=None):
    with store.lock:
        now = now or store.clock()
        start, cutoff = boundaries(now)
        current = stamp(now)
        due = current >= stamp(cutoff)
        thursday = cutoff.date() - timedelta(days=1)
        advance_notice = not due and current[:10] >= thursday.isoformat()
        # Polling is frequent. Replay this week's changes only after a write or boundary.
        revisions = tuple(store.db.execute("""SELECT (SELECT MAX(id) FROM events),
                        (SELECT MAX(id) FROM sop_weekly_keeps), (SELECT MAX(id) FROM plan_corrections),
                        (SELECT MAX(id) FROM committee_decisions), (SELECT MAX(id) FROM catalog_versions),
                        (SELECT MAX(id) FROM committee_deletions)""").fetchone())
        max_recorded = store.db.execute("""SELECT MAX(ts) FROM (
                        SELECT MAX(recorded_at) ts FROM events
                        UNION ALL SELECT MAX(recorded_at) FROM sop_weekly_keeps
                        UNION ALL SELECT MAX(recorded_at) FROM plan_corrections
                        UNION ALL SELECT MAX(recorded_at) FROM committee_decisions
                        UNION ALL SELECT MAX(recorded_at) FROM catalog_versions
                        UNION ALL SELECT MAX(recorded_at) FROM committee_deletions)""").fetchone()[0] or ""
        cache = getattr(store, "_weekly_status", None)
        key = (start, advance_notice, due, revisions)
        if cache and cache[0] == key and cache[1] <= current and current >= max_recorded:
            return cache[2]
        items = {b: {"brand": b, "action": "pending"} for b in BRANDS}
        on_time = set()
        for brand, action, owner, at, entry in _activity(store, start, current):
            if at <= stamp(cutoff):
                on_time.add(brand)
            # Audit sources have independent IDs. Show the latest surviving
            # entry, but evaluate the cutoff using every surviving entry.
            previous = items[brand].get("recorded_at", "")
            if at > previous or (at == previous and action != "kept"):
                items[brand] = {"brand": brand, "action": action, "owner": owner,
                                "recorded_at": at, "entry": entry}
        pending = [b for b in BRANDS if items[b]["action"] == "pending"]
        result = {"week_start": start, "friday": cutoff.date().isoformat(), "due": due,
                  "items": list(items.values()),
                  "missed_cutoff": [b for b in BRANDS if b not in on_time] if due else [],
                  "overdue": pending if due else []}
        # Early reminders belong only to the SOP page, never to the frozen Friday report.
        if advance_notice:
            result["reminders"] = pending
        if not store.db.in_transaction and current >= max_recorded:
            store._weekly_status = (key, current, result)
        return result


def keep(store, body, actor):
    brand = body.get("brand")
    owner = text_field(actor, "维护人", 100)
    if not owner or brand not in BRANDS or set(body) - {"brand", "week_start", "owner"}:
        raise ValidationError("请核对品牌和维护人。")
    with store.lock:
        store.db.execute("BEGIN IMMEDIATE")
        try:
            now = store.clock()
            current = status(store, now)
            if body.get("week_start") != current["week_start"]:
                raise ValidationError("维护周已切换，请刷新后核对。")
            item = next(row for row in current["items"] if row["brand"] == brand)
            if item["action"] not in ("pending", "kept"):
                raise ValidationError(f"{brand}本周计划已维护，请刷新后核对。")
            if item["action"] == "pending":
                store.db.execute("""INSERT INTO sop_weekly_keeps(week_start,brand,owner,recorded_at)
                                    VALUES (?,?,?,?)""", (current["week_start"],brand,owner,stamp(now)))
            store.db.commit()
            return {"ok": True, "weekly_maintenance": status(store, now)}
        except Exception:
            store.db.rollback()
            raise


def issues(current):
    return [{"type": ISSUE_TYPE, "id": f"weekly-{current['week_start']}-{brand}",
             "category": "risk", "severity": "error", "title": f"{brand} · SOP计划",
             "detail": f"{brand}计划代表本周未维护（周五 15:00 截止）",
             "record_ids": [], "group_key": None} for brand in current["overdue"]]
