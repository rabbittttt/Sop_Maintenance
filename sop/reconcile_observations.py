"""Read system observations actually retained by immutable reconciliation reports."""
from collections import defaultdict
from datetime import date
import json

from .reconcile_engine import METRICS

VERSIONED_METRICS = METRICS.keys() - {"inbound_actual"}


class ObservationHistory:
    def __init__(self):
        self.indexed = {}
        self.by_cell = defaultdict(dict)
        self.target_products = {}

    def invalidate(self):
        self.indexed.clear()
        self.by_cell.clear()
        self.target_products.clear()

    def load(self, db, months):
        if not months:
            return
        periods = json.dumps(sorted(months))
        for _ in range(2):
            stale = False
            for kind, table, identifier in (
                ("weekly", "reconcile_weekly_results", "week_of"),
                ("manual", "reconcile_manual_results", "id"),
                ("monthly", "reconcile_monthly_results", "month"),
            ):
                if kind == "monthly":
                    condition = "status='final' AND month IN (SELECT value FROM json_each(?))"
                else:
                    condition = "EXISTS (SELECT 1 FROM json_each(months) WHERE value IN (SELECT value FROM json_each(?)))"
                version_col = "created_at" if kind == "weekly" else "rowid"
                for key, sequence, version in db.execute(
                        f"SELECT {identifier},rowid,{version_col} FROM {table} WHERE {condition}", (periods,)):
                    report = kind + "/" + key
                    if report in self.indexed:
                        if self.indexed[report] == version:
                            continue
                        self.invalidate()
                        stale = True
                        break
                    # Read only the baseline projections, once per immutable report.
                    # Source text, attachments and historic calculated groups are unnecessary here.
                    header = db.execute(f"""SELECT json_extract(payload,'$.name'),json_extract(payload,'$.baseline_at')
                                          FROM {table} WHERE {identifier}=?""", (key,)).fetchone()
                    for (raw_target,) in db.execute(f"""SELECT t_item.value FROM {table} t, json_each(t.payload,'$.targets') t_item
                                                       WHERE t.{identifier}=?""", (key,)):
                        target = json.loads(raw_target)
                        pids = target.get("product_ids")
                        if pids:
                            entry = self.target_products.setdefault(
                                target["id"], {"level": target.get("level"), "product_ids": set()})
                            entry["product_ids"].update(pids)
                    rows = db.execute(f"""SELECT r.value FROM {table} t, json_each(t.payload,'$.records') r
                                        WHERE t.{identifier}=? AND json_extract(r.value,'$.baseline')=1
                                        AND json_extract(r.value,'$.granularity')='month'""", (key,))
                    for (raw,) in rows:
                        row = json.loads(raw)
                        if row.get("metric") not in VERSIONED_METRICS or type(row.get("quantity")) is not int:
                            continue
                        day = row.get("as_of") or (header[1] or "")[:10]
                        try:
                            if date.fromisoformat(day).isoformat() != day:
                                continue
                        except (TypeError, ValueError):
                            continue
                        location = row.get("location") or ""
                        cell = (row["target_id"], "" if location == "全部仓库" else location, row["period"], row["metric"])
                        observation = {"as_of": day, "quantity": row["quantity"], "source_ref": row["source_ref"],
                                       "report_id": report, "report_name": header[0], "observed_at": header[1],
                                       "date_basis": "snapshot" if not row.get("as_of") else
                                                     "source" if row["metric"] == "locked_orders" else "system",
                                       "partial": bool(row.get("partial"))}
                        values = self.by_cell[cell]
                        identity = (day, row["quantity"], observation["partial"])
                        previous = values.get(identity)
                        # A later manual save at the same instant has a random UUID.
                        # Keep the first saved source stable across reads and restarts.
                        rank = (observation["observed_at"] or "", kind, sequence)
                        if previous is None or rank < previous[0]:
                            values[identity] = (rank, observation)
                    self.indexed[report] = version
                if stale:
                    break
            if not stale:
                break

    def alias_targets(self, target_id, product_ids=(), level=None):
        result = [target_id]
        if not product_ids:
            return result
        wanted = set(product_ids)
        for tid, info in self.target_products.items():
            if tid == target_id:
                continue
            if level and info.get("level") != level:
                continue
            if info["product_ids"] & wanted:
                result.append(tid)
        return result

    def for_cell(self, target, location, period, metric, *, alias_ids=()):
        merged = {}
        for tid in dict.fromkeys((target, *alias_ids)):
            for identity, (rank, observation) in self.by_cell.get((tid, location, period, metric), {}).items():
                previous = merged.get(identity)
                if previous is None or rank < previous[0]:
                    merged[identity] = (rank, observation)
        values = [observation for _, observation in merged.values()]
        amounts = defaultdict(set)
        for value in values:
            amounts[value["as_of"]].add(value["quantity"])
        return [{**v, "conflict": len(amounts[v["as_of"]]) > 1}
                for v in sorted(values, key=lambda v: (v["as_of"], v["quantity"]), reverse=True)]
