"""Initialize the shared evidence pool and select the months of a weekly report."""
import json
import re
from uuid import uuid4


def seed_workspace(service, now):
    """Copy existing sources once, retaining old rounds, baselines and audit history."""
    from .reconcile import _digest, _encode

    db = service.db
    legacy = list(db.execute("SELECT * FROM reconcile_rounds ORDER BY created_at DESC, rowid DESC"))
    targets, source_ids, predecessors, evidence = {}, {}, {}, {}
    has_defaults = db.execute("SELECT 1 FROM reconcile_rules WHERE round_id=''").fetchone()
    rules = service._rules("" if has_defaults or not legacy else legacy[0]["id"])
    for row in legacy:
        for target in service._baseline(row)["targets"]:
            targets.setdefault(target["id"], target)
        previous_rules = service._rules(row["id"])
        for key, label in previous_rules["metrics"].items():
            if key not in rules["metrics"]:
                rules["metrics"][key] = label if label not in rules["metrics"].values() else f"{label}（历史）"
        for key, rule in previous_rules["formulas"].items():
            if key not in rules["formulas"] and key not in rules["metrics"]:
                rules["formulas"][key] = rule
        for source in db.execute("SELECT id,fingerprint,previous_id FROM reconcile_sources WHERE round_id=? ORDER BY rowid", (row["id"],)):
            previous = db.execute("SELECT id FROM reconcile_sources WHERE round_id='workspace' AND fingerprint=?",
                                  (source["fingerprint"],)).fetchone()
            source_id = previous["id"] if previous else uuid4().hex
            source_ids[source["id"]] = source_id
            if source["previous_id"]:
                predecessors.setdefault(source_id, source["previous_id"])
            if not previous:
                db.execute("""INSERT INTO reconcile_sources SELECT ?, 'workspace',name,type,created_at,as_of,
                    owner,NULL,fingerprint,raw_text,content,media_type FROM reconcile_sources WHERE id=?""",
                    (source_id, source["id"]))
        # Original imported fields give stable fingerprints even after a person
        # corrected the value. They are recorded in the first review's before-image.
        originals = {}
        for audit in db.execute("SELECT payload FROM reconcile_audit WHERE round_id=? AND action='records' ORDER BY revision", (row["id"],)):
            for change in json.loads(audit["payload"]):
                original = change["before"]
                originals.setdefault(original["id"], original)
        for stored in db.execute("SELECT payload FROM reconcile_records WHERE round_id=? ORDER BY rowid", (row["id"],)):
            raw = json.loads(stored["payload"])
            rec = service._canonical_record(raw)
            original = originals.get(rec["id"], raw)
            source_id = source_ids[rec["source_id"]]
            fingerprint = _digest({**{k: v for k, v in original.items() if k not in {
                "id", "target_id", "warnings", "updated_by", "updated_at"}}, "status": "pending", "source_id": source_id})
            rec = {**rec, "source_id": source_id}
            if rec["granularity"] != "month" and rec["status"] != "excluded":
                rec["status"] = "pending"
                rec["warnings"] = [*rec.get("warnings", []), "历史日或周记录，请核对月度数量。"]
            key = (source_id, fingerprint)
            if key in evidence:
                saved = evidence[key]
                compared = ("status", "target_id", "metric", "period", "quantity", "scope", "location", "batch")
                if any(saved.get(k) != rec.get(k) for k in compared):
                    saved["status"] = "pending"
                    warning = "同一原始资料在历史记录中的核对结果不同，请重新确认。"
                    if warning not in saved["warnings"]:
                        saved["warnings"].append(warning)
            else:
                evidence[key] = {**rec, "id": uuid4().hex}
    for source_id, predecessor in predecessors.items():
        previous_id = source_ids.get(predecessor)
        if previous_id and previous_id != source_id:
            db.execute("UPDATE reconcile_sources SET previous_id=? WHERE id=?", (previous_id, source_id))
    for (source_id, fingerprint), rec in evidence.items():
        db.execute("INSERT INTO reconcile_records VALUES (?,'workspace',?,?,?)",
                   (rec["id"], source_id, fingerprint, _encode(rec)))
    month = now[:7]
    db.execute("INSERT INTO reconcile_rounds VALUES ('workspace','资料池',?,?,1,1,?,?,'系统',NULL)", (month, month, now, now))
    db.execute("INSERT INTO reconcile_rules VALUES ('workspace',?)", (_encode(rules),))
    service._write_baseline("workspace", 1, {"targets": list(targets.values()), "records": [], "captured_at": now}, None, now, "系统")


def record_months(records):
    return {r["period"] for r in records if r["status"] != "excluded" and r["granularity"] == "month"
            and re.fullmatch(r"(?:19|20|21)\d{2}-(?:0[1-9]|1[0-2])", r["period"])}


def _workspace_months(service, records, current, sales, forecast_history, *, first_month=None):
    start_month = min(current, first_month) if first_month else current
    months = {current}
    if first_month:
        months.add(first_month)
    months.update(row[0] for row in service.db.execute("""
        SELECT month FROM plans WHERE month >= ? AND (sop IS NOT NULL OR forecast IS NOT NULL OR actual_receipt IS NOT NULL)
        UNION SELECT month FROM demand_plans WHERE month >= ? AND quantity IS NOT NULL
        UNION SELECT month FROM receipts WHERE month >= ? AND quantity IS NOT NULL
        UNION SELECT month FROM business_events WHERE entity='receipt' AND action!='delete' AND month >= ?""",
        (start_month, start_month, start_month, start_month)))
    for data in (sales, sales.get("generation_members", {})):
        for field in ("sales", "model_sales"):
            months.update(r["month"] for r in data.get(field, []) if r.get("month", "") >= start_month
                          and r.get("metric") == "locked_orders" and r.get("value") is not None)
    months.update(record_months(records))
    if forecast_history:
        months.update(row[0] for row in service.db.execute("""
            SELECT DISTINCT m.value FROM reconcile_weekly_results w, json_each(w.months) m
            WHERE m.value < ? AND substr(w.created_at,1,7) < m.value""", (current,)))
    return months


def live_baseline(service, records, current, *, reporting_month=None, forecast_history=False, first_month=None):
    from .reconcile_baseline import capture_baseline

    query_only = service.db.execute("PRAGMA query_only").fetchone()[0]
    sales = service.store.read_sales() if query_only else service.store.record_sales()
    months = ({reporting_month} if reporting_month
              else _workspace_months(service, records, current, sales, forecast_history, first_month=first_month))
    earlier = set()
    if forecast_history:
        earlier.update(row[0] for row in service.db.execute("""
            SELECT month FROM plans WHERE month < ? AND (sop IS NOT NULL OR forecast IS NOT NULL)
            UNION SELECT month FROM demand_plans WHERE month < ? AND quantity IS NOT NULL
            UNION SELECT DISTINCT month FROM valid_committee_amounts WHERE month < ? AND sop IS NOT NULL""",
            (current, current, current)))
        for data in (sales, sales.get("generation_members", {})):
            for field in ("sales", "model_sales"):
                earlier.update(r["month"] for r in data.get(field, []) if r.get("metric") == "locked_orders"
                               and r.get("value") is not None and r.get("month") and r["month"] < current)
        earlier.difference_update(months)
    attainment = {}
    baseline = capture_baseline(service.store, current, current, months=sorted(months | earlier), sales=sales,
                                attainment=attainment, lock_progress=service.lock_progress)
    baseline["attainment"] = attainment
    if earlier:
        baseline["records"] = [r for r in baseline["records"] if r["period"] in months
                               or r["metric"] in {"sop_plan", "demand_plan", "rep_forecast", "locked_orders"}]
    baseline["regular_months"] = months
    ids = {t["id"] for t in baseline["targets"]}
    old = service._baseline(service._round("workspace"))
    baseline["targets"].extend(t for t in old["targets"] if t["id"] not in ids)
    return baseline
