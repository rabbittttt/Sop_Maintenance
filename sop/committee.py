"""Scoped, immutable committee decisions captured inside a planning save."""

import json
from collections import defaultdict
from datetime import date
from functools import lru_cache

from . import correction_ledger
from .order_identity import YEAR
from .plan_scope import effective_products, is_model_plan, plan_total
from .store import ConflictError, TZ, ValidationError, month_add, month_range, stamp, text_field, validate_month


def create_schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS committee_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL, level INTEGER NOT NULL, scope TEXT NOT NULL,
            brands TEXT NOT NULL, model_keys TEXT NOT NULL, model_count INTEGER NOT NULL,
            owner TEXT NOT NULL, recorded_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS plan_save_versions (
            operation_id TEXT PRIMARY KEY, catalog_id INTEGER, rules_id INTEGER, settings_id INTEGER);
        CREATE TABLE IF NOT EXISTS committee_backfills (
            event_id INTEGER PRIMARY KEY REFERENCES events(id),
            decision_id INTEGER NOT NULL UNIQUE REFERENCES committee_decisions(id));
        CREATE INDEX IF NOT EXISTS committee_period ON committee_decisions(period, id);
        CREATE TABLE IF NOT EXISTS committee_meeting_dates (
            id INTEGER PRIMARY KEY, decision_id INTEGER NOT NULL REFERENCES committee_decisions(id),
            meeting_date TEXT NOT NULL, owner TEXT NOT NULL, recorded_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS committee_date_history ON committee_meeting_dates(decision_id,id);
        CREATE TRIGGER IF NOT EXISTS committee_dates_no_update BEFORE UPDATE ON committee_meeting_dates
          BEGIN SELECT RAISE(ABORT, 'Meeting date history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS committee_dates_no_delete BEFORE DELETE ON committee_meeting_dates
          BEGIN SELECT RAISE(ABORT, 'Meeting date history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS committee_dates_no_update BEFORE UPDATE ON committee_meeting_dates
          BEGIN SELECT RAISE(ABORT, 'Meeting date history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS committee_dates_no_delete BEFORE DELETE ON committee_meeting_dates
          BEGIN SELECT RAISE(ABORT, 'Meeting date history is immutable'); END;
        CREATE VIEW IF NOT EXISTS committee_dates AS
            SELECT d.id, h.meeting_date, COALESCE(h.id,0) AS date_revision,
                   COALESCE(h.meeting_date,substr(d.recorded_at,1,10)) AS effective_day
            FROM committee_decisions d LEFT JOIN committee_meeting_dates h ON h.id=(
                SELECT MAX(id) FROM committee_meeting_dates WHERE decision_id=d.id);
        CREATE TABLE IF NOT EXISTS committee_amounts (
            decision_id INTEGER NOT NULL REFERENCES committee_decisions(id),
            model_key TEXT NOT NULL, brand TEXT NOT NULL, model TEXT NOT NULL,
            month TEXT NOT NULL, sop INTEGER,
            PRIMARY KEY (decision_id, model_key, month));
        CREATE TRIGGER IF NOT EXISTS committee_decisions_no_update BEFORE UPDATE ON committee_decisions
          BEGIN SELECT RAISE(ABORT, 'Committee decisions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS committee_decisions_no_delete BEFORE DELETE ON committee_decisions
          BEGIN SELECT RAISE(ABORT, 'Committee decisions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS committee_amounts_no_update BEFORE UPDATE ON committee_amounts
          BEGIN SELECT RAISE(ABORT, 'Committee quantities are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS committee_amounts_no_delete BEFORE DELETE ON committee_amounts
          BEGIN SELECT RAISE(ABORT, 'Committee quantities are immutable'); END;
    """)
    if "meeting_no" not in {row[1] for row in db.execute("PRAGMA table_info(committee_decisions)")}:
        db.execute("ALTER TABLE committee_decisions ADD COLUMN meeting_no INTEGER NOT NULL DEFAULT 1 CHECK(meeting_no >= 1)")
    db.execute("CREATE INDEX IF NOT EXISTS committee_batch ON committee_decisions(period, level, meeting_no)")


def saved_result(raw):
    result = json.loads(raw)
    if result.get("committee_deleted"):
        raise ValidationError("该批次已保存，关联的计委记录已被管理员删除，请刷新后核对。")
    return result


def revision(store):
    """An optimistic base for freezing all selected quantities, including untouched cells."""
    values = store.db.execute("""SELECT
        (SELECT COALESCE(MAX(id), 0) FROM events WHERE entity='plan'),
        (SELECT COALESCE(MAX(id), 0) FROM catalog_versions),
        (SELECT COALESCE(MAX(id), 0) FROM settings_versions),
        (SELECT COALESCE(MAX(id), 0) FROM committee_decisions),
        (SELECT COALESCE(MAX(id), 0) FROM committee_meeting_dates),
        (SELECT COALESCE(MAX(id), 0) FROM plan_corrections),
        (SELECT COALESCE(MAX(id), 0) FROM committee_deletions)""").fetchone()
    return ":".join([store.clock().astimezone(TZ).strftime("%Y-%m"), *map(str, values)])


def plan_months(current_month, plan_end, sales, plans):
    """Use the editable planning calendar, independent of the displayed period."""
    members = sales.get("generation_members", {})
    recorded = (row["month"] for rows in (plans, members.get("plans", []), sales.get("sales", []),
               sales.get("model_sales", []), members.get("sales", []), members.get("model_sales", [])) for row in rows)
    first_month = min(month_add(current_month, -3), min(recorded, default=current_month))
    return month_range(first_month[:4] + "-01", plan_end)


def model_key_brand(key):
    if not isinstance(key, str):
        return ""
    if key.startswith("["):
        try:
            parts = json.loads(key)
        except ValueError:
            return ""
        return parts[2] if isinstance(parts, list) and len(parts) == 4 and parts[0] == "member" and isinstance(parts[2], str) else ""
    brand, sep, _ = key.partition("|")
    return brand if sep else ""


def decision_brand(level, scope, brands, model_keys):
    if level != 3:
        return ""
    if isinstance(brands, str):
        brands = json.loads(brands)
    if isinstance(model_keys, str):
        model_keys = json.loads(model_keys)
    if scope == "brands":
        return brands[0] if len(brands) == 1 else ""
    if scope == "models":
        found = {model_key_brand(key) for key in model_keys} - {""}
        return next(iter(found)) if len(found) == 1 else ""
    return ""


def level_label(level, brand=""):
    base = ("一级", "二级", "三级")[level - 1] + "计委"
    return f"{brand}{base}" if level == 3 and brand else base


def batch_key(period, level, meeting_no, brand=""):
    return (period, level, meeting_no, brand) if level == 3 else (period, level, meeting_no)


def batch_key_str(period, level, meeting_no, brand=""):
    return "|".join(map(str, batch_key(period, level, meeting_no, brand)))


def validate_meeting_date(value, latest_day):
    try:
        day = date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValidationError("请填写有效的实际决议日期。") from None
    if day.isoformat() != value or value > latest_day:
        raise ValidationError("实际决议日期须为 YYYY-MM-DD，且不能晚于原结论录入日期。")
    return value


def validate_request(value, store, sales, current_month, plan_end, *, historical=None):
    fields = {"level", "period", "meeting_no", "meeting_date", "scope", "brands", "model_keys", "base_revision", "start_month", "end_month"}
    if not isinstance(value, dict) or set(value) - fields:
        raise ValidationError("计委决策格式无效。")
    level = value.get("level")
    if type(level) is not int or level not in (1, 2, 3):
        raise ValidationError("请选择一级、二级或三级计委。")
    period = validate_month(value.get("period"))
    meeting_no = value.get("meeting_no", 1)
    if type(meeting_no) is not int or not 1 <= meeting_no <= 2**53 - 1:
        raise ValidationError("会议次数须为正整数。")
    if period > current_month:
        raise ValidationError("计委决策期次不能晚于当前期次。")
    if not value.get("start_month") or not value.get("end_month"):
        raise ValidationError("请选择计委决策的计划起止月份。")
    start_month = validate_month(value["start_month"])
    end_month = validate_month(value["end_month"])
    if start_month > end_month:
        raise ValidationError("计委决策的计划开始月不能晚于结束月。")
    scope = value.get("scope")
    if scope not in ("all", "brands", "models"):
        raise ValidationError("请选择计委决策范围。")

    def selections(field, label):
        values = value.get(field, [])
        if not isinstance(values, list) or len(values) > 2000:
            raise ValidationError(f"{label}选择无效或过多。")
        cleaned = [text_field(item, label, 1000) for item in values]
        if not all(cleaned) or len(set(cleaned)) != len(cleaned):
            raise ValidationError(f"{label}选择为空或重复。")
        return cleaned

    brands, model_keys = selections("brands", "决策品牌"), selections("model_keys", "决策车型")
    if bool(brands) != (scope == "brands") or bool(model_keys) != (scope == "models"):
        raise ValidationError("所选品牌或车型与计委决策范围不一致。")
    if level == 3:
        if scope == "all":
            raise ValidationError("三级计委只能选择单个品牌或同一品牌下的车型。")
        if scope == "brands" and len(brands) != 1:
            raise ValidationError("三级计委只能选择一个品牌。")
        if scope == "models":
            model_brands = {model_key_brand(key) for key in model_keys} - {""}
            if len(model_brands) != 1:
                raise ValidationError("三级计委只能选择同一品牌下的车型。")
    base = value.get("base_revision")
    if not isinstance(base, str) or not base or len(base) > 100:
        raise ValidationError("计委决策缺少计划基准，请刷新后重试。")
    if base != (historical["base_revision"] if historical else revision(store)):
        raise ConflictError([{"kind": "committee", "reason": "plans_changed",
                              "message": "计委决策的计划或车型目录已更新，请刷新后核对决策范围和数量。"}])
    months = historical["months"] if historical else plan_months(current_month, plan_end, sales, store.view_plans(sales))
    if start_month not in months or end_month not in months:
        raise ValidationError(f"计委决策月份须在开放计划范围 {months[0]} 至 {months[-1]} 内。")
    meeting_date = validate_meeting_date(value["meeting_date"], store.clock().astimezone(TZ).date().isoformat()) if "meeting_date" in value else None
    return {"level": level, "period": period, "meeting_no": meeting_no, "meeting_date": meeting_date, "scope": scope, "brands": brands, "model_keys": model_keys,
            "brand": decision_brand(level, scope, brands, model_keys), "start_month": start_month, "end_month": end_month}


def _model_key(product):
    parent = product.get("parent_generation")
    brand, model = product["brand"], product["model"]
    return json.dumps(["member", parent, brand, model], ensure_ascii=False, separators=(",", ":")) if parent else f"{brand}|{model}"


def _model_groups(sales):
    groups = {}
    for product in sales["products"] + sales.get("generation_members", {}).get("products", []):
        if not product.get("read_only"):
            groups.setdefault(_model_key(product), []).append(product)
    return groups


def model_aliases(frozen_keys, current_keys):
    """Only accept one-to-one whitespace changes within the same brand and generation."""
    def index(keys):
        result = {}
        for key in set(keys):
            if key.startswith("["):
                continue  # A single-generation member also requires its exact parent identity.
            brand, _, model = key.partition("|")
            compact = brand, "".join(model.split())
            result[compact] = None if compact in result else key
        return result

    current = index(current_keys)
    return {key: current[k] for k, key in index(frozen_keys).items()
            if key and current.get(k) and current[k] != key}


def model_mapping(groups, catalog):
    """Resolve against the entire catalog, never against a filtered report."""
    def scope(key):
        if key.startswith("["):
            _, parent, brand, model = json.loads(key)
        else:
            parent = None
            brand, _, model = key.partition("|")
        return parent, brand, YEAR.findall("".join(model.split()))

    current = set(catalog.values())
    resolved = {key: key for key in groups if key in current}
    resolved.update(model_aliases(groups, current))
    occupied = set(resolved.values())
    renamed = {}
    for key, products in groups.items():
        if key in resolved:
            continue
        candidates = {catalog[p["id"]] for p in products if p["id"] in catalog}
        if len(candidates) == 1:
            candidate = next(iter(candidates))
            if candidate not in occupied and scope(candidate) == scope(key):
                renamed.setdefault(candidate, []).append(key)
    # An ID can support a one-to-one rename, never a merge into another
    # model which already has its own confirmation.
    resolved.update({keys[0]: target for target, keys in renamed.items() if len(keys) == 1})
    return resolved


def _selected_groups(request, before, after):
    after = {key: products for key, products in after.items()
             if any(product.get("active") is not False for product in products)}
    scope = request["scope"]
    if scope == "all":
        selected = set(after)
    elif scope == "brands":
        brands = set(request["brands"])
        if brands - {products[0]["brand"] for products in after.values()}:
            raise ValidationError("所选计委品牌已不在车型目录中。")
        selected = {key for key, products in after.items() if products[0]["brand"] in brands}
    else:
        final_keys = {product["id"]: key for key, products in after.items() for product in products}
        selected = set()
        for key in request["model_keys"]:
            old_ids = {p["id"] for p in before.get(key, [])}
            mapped = {final_keys[pid] for pid in old_ids if pid in final_keys}
            if len(mapped) == 1:
                selected.update(mapped)
            elif not old_ids and key in after:
                selected.add(key)
            else:
                raise ValidationError("所选计委车型已变化，请核对决策范围。")
    if not selected:
        raise ValidationError("计委决策范围内没有车型。")
    return {key: products for key, products in after.items() if key in selected}


def contributors(groups, selected):
    all_products = {p["id"]: p for products in groups.values() for p in products}
    contributing = {}
    for key, products in selected.items():
        linked_ids = {pid for p in products for pid in p.get("summary_member_product_ids", [])}
        own_ids = {p["id"] for p in products}
        contributing[key] = [*products, *(all_products[pid] for pid in sorted(linked_ids - own_ids) if pid in all_products)]
    return contributing


def capture(store, request, before, sales, owner, recorded_at, *, operation_id, historical_plans=None, explicit_months=None):
    """Freeze effective monthly totals and the raw model/version inputs used by them."""
    groups = _model_groups(sales)
    # A historical import may include since-retired models and a sparse set of months.
    selected = (_selected_groups(request, _model_groups(before), groups) if explicit_months is None
                else {key: groups[key] for key in explicit_months})
    brand = ""
    if request["level"] == 3:
        resolved_brands = {products[0]["brand"] for products in selected.values()}
        if len(resolved_brands) != 1:
            raise ValidationError("三级计委只能选择同一品牌下的车型。")
        brand = next(iter(resolved_brands))
    contributing = contributors(groups, selected)
    frozen_products = {p["id"]: p for products in contributing.values() for p in products}

    start_month, end_month = request["start_month"], request["end_month"]
    if historical_plans is None:
        raw_plans = store.db.execute("SELECT * FROM plans WHERE month BETWEEN ? AND ? ORDER BY product_id, month",
                                     (start_month, end_month))
    else:
        raw_plans = (row for row in historical_plans if start_month <= row["month"] <= end_month)
    plans = [dict(row) for row in raw_plans if row["product_id"] in frozen_products]
    months = month_range(start_month, end_month) if explicit_months is None else None
    plan_index = {(row["product_id"], row["month"]): row for row in plans}
    model_keys = list(selected)
    metadata = {**request, "brand": brand, "model_keys": model_keys, "model_count": len(model_keys),
                "owner": owner, "recorded_at": recorded_at}
    payload = {"products": list(frozen_products.values()), "plans": plans}
    cursor = store.db.execute("""INSERT INTO committee_decisions
        (period, level, meeting_no, scope, brands, model_keys, model_count, owner, recorded_at, payload, operation_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
        request["period"], request["level"], request["meeting_no"], request["scope"],
        json.dumps(request["brands"], ensure_ascii=False), json.dumps(model_keys, ensure_ascii=False),
        len(model_keys), owner, recorded_at, json.dumps(payload, ensure_ascii=False), operation_id))
    decision_id = cursor.lastrowid
    metadata["date_revision"] = 0
    if request["meeting_date"]:
        metadata["date_revision"] = store.db.execute("""INSERT INTO committee_meeting_dates
            (decision_id, meeting_date, owner, recorded_at) VALUES (?,?,?,?)""",
            (decision_id, request["meeting_date"], owner, recorded_at)).lastrowid
    store.db.executemany("""INSERT INTO committee_amounts
        (decision_id, model_key, brand, model, month, sop) VALUES (?, ?, ?, ?, ?, ?)""",
        ((decision_id, key, products[0]["brand"], products[0]["model"], month,
          plan_total(contributing[key], month, plan_index))
         for key, products in selected.items()
         for month in (months if explicit_months is None else sorted(explicit_months[key]))))
    return {"id": decision_id, **metadata}


def _receipt_backed_cells(store, payload, recorded_at):
    """Find frozen model totals whose effective inputs included historical receipts."""
    plans = payload["plans"]
    legacy = [p["month"] for p in plans if "actual_receipt" not in p and p["month"] < recorded_at[:7]]
    if legacy:
        from .reconcile_baseline import _restore_legacy_receipts
        _restore_legacy_receipts(store, plans, min(legacy), max(legacy), recorded_at, None)

    # A corrected plan explicitly clears actual_receipt, even if its old reason survives.
    receipts = {(p["product_id"], p["month"]) for p in plans if p.get("actual_receipt") is not None
                or ("actual_receipt" not in p and p.get("reason") == "按实际入库量修正")}
    if not receipts:
        return set()
    index = {(p["product_id"], p["month"]): p for p in plans}
    groups = _model_groups(payload)
    months = {month for _, month in receipts}
    return {(key, month) for key, products in contributors(groups, groups).items() for month in months
            if any((p["id"], month) in receipts for p in effective_products(products, month, index))}


def matching_history(store, products_by_month, cutoffs, catalog=None):
    """Resolve each model/month once per elapsed Sunday, including backfilled dates."""
    if not cutoffs:
        return {}, {}
    keys = {month: {_model_key(p) for p in products} for month, products in products_by_month.items()}
    if catalog is None:
        groups = _model_groups(store._catalog_sales(store._read_source_sales()))
        catalog = {p["id"]: key for key, group in groups.items() for p in group}
    current = set(catalog.values())

    @lru_cache(maxsize=1)
    def frozen(decision_id, recorded_at):
        row = store.db.execute("""SELECT COALESCE(r.payload,d.payload) AS payload
            FROM committee_decisions d LEFT JOIN revised_decisions r ON r.decision_id=d.id
            WHERE d.id=?""", (decision_id,)).fetchone()
        payload = json.loads(row["payload"])
        return model_mapping(_model_groups(payload), catalog), _receipt_backed_cells(store, payload, recorded_at)

    latest = {month: {} for month in products_by_month}
    history = iter(store.db.execute("""
        SELECT d.id, d.period, d.level, d.meeting_no, d.scope, d.brands, d.model_keys,
               d.recorded_at, t.meeting_date, t.effective_day, a.month, a.model_key, a.sop
        FROM valid_committee_amounts a
        JOIN committee_decisions d ON d.id=a.decision_id
        JOIN committee_dates t ON t.id=d.id
        WHERE a.month BETWEEN ? AND ? AND t.effective_day < ?
        ORDER BY t.effective_day, d.recorded_at, d.id
    """, (min(products_by_month), max(products_by_month), cutoffs[-1][:10])))
    row = next(history, None)
    weeks, meetings = {}, {}
    for cutoff in cutoffs:
        while row and row["effective_day"] < cutoff[:10]:
            month, key = row["month"], row["model_key"]
            # Only past months can be corrected to receipts. Skip such cells before
            # updating the timeline so an earlier genuine decision remains in force.
            if keys.get(month) and (key not in current or month < row["recorded_at"][:7]):
                mapping, receipts = frozen(row["id"], row["recorded_at"])
                if (key, month) in receipts:
                    row = next(history, None)
                    continue
                if key not in current:
                    key = mapping.get(key)
            if key in keys.get(month, ()):
                latest[month][key] = (row["sop"], row["id"])
                if row["id"] not in meetings:
                    meetings[row["id"]] = {
                        **{field: row[field] for field in ("level", "period", "meeting_no", "meeting_date", "recorded_at")},
                        "brand": decision_brand(row["level"], row["scope"], row["brands"], row["model_keys"]),
                    }
            row = next(history, None)
        weeks[cutoff] = {month: values.copy() for month, values in latest.items()}
    # Keep only meetings used by the report, excluding decisions superseded within a week.
    used = {did for week in weeks.values() for cells in week.values() for _, did in cells.values()}
    return weeks, {str(did): meetings[did] for did in sorted(used)}


def matching_plans(history, cutoff, month, keys):
    """Keep the model keys for receipt weighting and require the whole scoring scope."""
    if cutoff not in history:
        return None, [], "future"
    latest = history[cutoff][month]
    plans = {key: latest[key][0] for key in keys if key in latest}
    sources = sorted({latest[key][1] for key in plans})
    if not keys or len(plans) != len(keys):
        return None, sources, "missing_decision"
    if any(value is None for value in plans.values()):
        return None, sources, "missing_plan"
    return plans, sources, "complete"


def state(store, current_period, base_revision, months, catalog):
    # Meetings can skip months and cover only part of a plan. Rank the applicable
    # decisions independently, including explicit blanks as replacements.
    rows = store.db.execute("""
        SELECT id, period, level, meeting_no, scope, brands, model_keys, model_key, brand, model, month, sop FROM (
          SELECT d.period, d.level, d.meeting_no, d.scope, d.brands, d.model_keys,
            d.recorded_at, d.id, t.effective_day,
            a.model_key, a.brand, a.model, a.month, a.sop,
            ROW_NUMBER() OVER (
              PARTITION BY d.level, a.model_key, a.month
              ORDER BY t.effective_day DESC, d.period DESC, d.meeting_no DESC, d.recorded_at DESC, d.id DESC
            ) AS rn
          FROM committee_decisions AS d JOIN valid_committee_amounts AS a ON a.decision_id=d.id
          JOIN committee_dates AS t ON t.id=d.id
        ) WHERE rn=1 ORDER BY effective_day DESC, period DESC, meeting_no DESC, recorded_at DESC, id DESC
        """)
    latest = list(rows)
    current = _model_groups(catalog)
    catalog_by_id = {p["id"]: key for key, group in current.items() for p in group}
    aliases = {}
    if any(row["model_key"] not in current for row in latest):
        # Different meetings can use different spellings or former names of the
        # very same model. Within a meeting two distinct keys must remain distinct.
        batches = {}
        batch_payloads = defaultdict(list)
        for did, period, level, number, scope, brands, model_keys, payload_raw, key in store.db.execute("""
                SELECT DISTINCT d.id, d.period, d.level, d.meeting_no, d.scope, d.brands, d.model_keys,
                       COALESCE(r.payload, d.payload), a.model_key
                FROM committee_decisions d
                LEFT JOIN revised_decisions r ON r.decision_id=d.id
                JOIN valid_committee_amounts a ON a.decision_id=d.id"""):
            batch = batch_key(period, level, number, decision_brand(level, scope, brands, model_keys))
            batches.setdefault(batch, set()).add(key)
            if payload_raw and did not in {item[0] for item in batch_payloads[batch]}:
                batch_payloads[batch].append((did, payload_raw))
        for batch, keys in batches.items():
            mapping = dict(model_aliases(keys, current))
            occupied = set(mapping.values()) | (keys & current.keys())
            for _, payload_raw in batch_payloads[batch]:
                try:
                    frozen_groups = _model_groups(json.loads(payload_raw))
                except (TypeError, ValueError):
                    continue
                resolved = model_mapping(frozen_groups, catalog_by_id)
                for old_key, new_key in resolved.items():
                    if old_key in keys and old_key != new_key and old_key not in mapping and new_key not in occupied:
                        mapping[old_key] = new_key
                        occupied.add(new_key)
            if mapping:
                aliases[batch] = mapping
    unique = {}
    winners = defaultdict(list)
    for row in latest:
        batch = batch_key(row["period"], row["level"], row["meeting_no"],
                          decision_brand(row["level"], row["scope"], row["brands"], row["model_keys"]))
        key = aliases.get(batch, {}).get(row["model_key"], row["model_key"])
        cell = row["level"], key, row["month"]
        if cell not in unique:
            item = {k:row[k] for k in ("level","model_key","brand","model","month","sop")}
            if key != row["model_key"]:
                item["current_model_key"] = key
            unique[cell] = item
            if item["sop"] is not None:
                winners[row["id"]].append((row["model_key"], key, row["month"], item))
    # Use the very same winning decision for versions. A model-only decision
    # must not be filled in from an older meeting or today's version mix.
    for did, raw in store.db.execute("""
            SELECT d.id,COALESCE(r.payload,d.payload) FROM committee_decisions d
            LEFT JOIN revised_decisions r ON r.decision_id=d.id
            WHERE d.id IN (SELECT value FROM json_each(?))""", (json.dumps(list(winners)),)):
        payload = json.loads(raw)
        groups = _model_groups(payload)
        plans = {(p["product_id"], p["month"]): p for p in payload.get("plans", [])}
        for old, key, month, item in winners[did]:
            versions = {}
            for product in effective_products(groups.get(old, []), month, plans):
                pid = product["id"]
                value = plans.get((pid, month), {}).get("sop")
                if value is not None and not is_model_plan(product) and catalog_by_id.get(pid) == key:
                    versions[pid] = value
            if versions:
                item["versions"] = versions
    amounts = [unique[cell] for cell in sorted(unique)]
    batch_aliases = {batch_key_str(*batch): mapping for batch, mapping in aliases.items()}
    return {"current_period": current_period, "model_aliases": batch_aliases,
            "base_revision": base_revision, "plan_months": months, "amounts": amounts}


def _metadata(row):
    result = dict(row)
    result["brands"] = json.loads(result["brands"])
    result["model_keys"] = json.loads(result["model_keys"])
    result["brand"] = decision_brand(result["level"], result["scope"], result["brands"], result["model_keys"])
    return result


def list_decisions(store):
    # Stored amount rows describe the exact coverage of old and new decisions.
    # The first occurrence of each meeting sets its group position in History.
    # Keep undated entries last instead of treating a late entry as a new decision.
    rows = store.db.execute("""SELECT d.id, d.period, d.level, d.meeting_no, d.scope, d.brands, d.model_keys, d.model_count,
        d.owner, d.recorded_at, t.meeting_date, t.date_revision, MIN(a.month) AS start_month, MAX(a.month) AS end_month,
        COUNT(DISTINCT CASE WHEN a.sop IS NOT NULL THEN a.model_key END) AS filled_count
        FROM committee_decisions AS d LEFT JOIN committee_amounts AS a ON a.decision_id=d.id
        JOIN committee_dates AS t ON t.id=d.id
        GROUP BY d.id ORDER BY t.meeting_date DESC, d.recorded_at DESC, d.id DESC""")
    items = [_metadata(row) for row in rows]
    # Keep the original scope and counts intact for audit and deletion confirmations.
    filled = {item["id"]: item.pop("filled_count") for item in items}
    by_id = {item["id"]: item for item in items}
    for did, size, count in store.db.execute("""
            SELECT decision_id, json_array_length(amounts),
                   (SELECT COUNT(DISTINCT json_extract(value,'$.model_key')) FROM json_each(amounts)
                    WHERE json_extract(value,'$.sop') IS NOT NULL)
            FROM revised_decisions"""):
        by_id[did]["correction_status"] = "已更正" if size else "已作废"
        filled[did] = count
    return {"items": items, "filled_model_counts": filled}


def mark_supplemented_blanks(pending, key, row, sop, is_backfill):
    """Process one meeting cell in insertion order, keeping the original evidence."""
    if sop is None:
        pending.setdefault(key, []).append(row)
    elif is_backfill:
        # The entry form only accepts quantities for previously empty cells.
        # Ordinary confirmations, later blanks and explicit zeroes remain comparable.
        for blank in pending.pop(key, ()):
            blank["supplemented"] = True


def get_decision(store, decision_id):
    try:
        decision_id = int(decision_id)
    except (TypeError, ValueError):
        raise ValidationError("计委决策编号无效。") from None
    if not 0 < decision_id <= 2**63 - 1:
        raise ValidationError("计委决策编号无效。")
    row = store.db.execute("""SELECT d.id, period, level, meeting_no, scope, brands, model_keys, model_count, owner, recorded_at, payload,
                              t.meeting_date, t.date_revision FROM committee_decisions d
                              JOIN committee_dates t ON t.id=d.id WHERE d.id=?""", (decision_id,)).fetchone()
    if not row:
        raise ValidationError("计委决策不存在。")
    metadata = _metadata(row)
    payload = json.loads(metadata.pop("payload"))
    amounts = [dict(item) for item in store.db.execute("""SELECT model_key, brand, model, month, sop FROM committee_amounts
        WHERE decision_id=? ORDER BY model_key, month""", (decision_id,))]
    months = {item["month"] for item in amounts}
    metadata.update(start_month=min(months, default=None), end_month=max(months, default=None))
    revised = correction_ledger.revision(store.db, decision_id)
    if revised:
        payload, amounts = json.loads(revised["payload"]), json.loads(revised["amounts"])
        metadata["correction_status"] = "已更正" if amounts else "已作废"
        groups = _model_groups(payload)
        members = contributors(groups, groups)
        active = {(p["id"], a["month"]) for a in amounts for p in members.get(a["model_key"], ())}
        payload["plans"] = [p for p in payload["plans"] if (p["product_id"], p["month"]) in active]
    batch = (metadata["period"], metadata["level"], metadata["meeting_no"])
    batch_ids = [
        item["id"] for item in store.db.execute("""
            SELECT id, level, scope, brands, model_keys FROM committee_decisions
            WHERE period=? AND level=? AND meeting_no=?""", batch)
        if decision_brand(item["level"], item["scope"], item["brands"], item["model_keys"]) == metadata["brand"]
    ]
    batch_ids_json = json.dumps(batch_ids)
    batch_amounts = [dict(item) for item in store.db.execute("""
        SELECT a.model_key, a.month, a.sop, a.decision_id, d.operation_id LIKE 'history:%' AS is_backfill
        FROM committee_decisions d JOIN valid_committee_amounts a ON a.decision_id=d.id
        WHERE d.id IN (SELECT value FROM json_each(?))
        ORDER BY a.model_key, a.month, d.id""", (batch_ids_json,))]
    pending = {}
    for item in batch_amounts:
        mark_supplemented_blanks(pending, (item["model_key"], item["month"]), item,
                                 item["sop"], item.pop("is_backfill"))
    # A parent and its members may have been recorded separately. Use the frozen
    # parent identity, never the current catalog or a guess from its display name.
    summary_models = {}
    if any(item["model_key"].startswith("[") for item in batch_amounts):
        for product in store.db.execute("""
                SELECT DISTINCT json_extract(p.value,'$.summary_generation') AS generation,
                                json_extract(p.value,'$.brand') AS brand, json_extract(p.value,'$.model') AS model
                FROM committee_decisions d LEFT JOIN revised_decisions r ON r.decision_id=d.id
                JOIN json_each(COALESCE(r.payload,d.payload), '$.products') p
                WHERE d.id IN (SELECT value FROM json_each(?))
                AND json_extract(p.value,'$.summary_generation') IS NOT NULL
                AND NOT COALESCE(json_extract(p.value,'$.read_only'),0)""", (batch_ids_json,)):
            summary_models[product["generation"]] = f"{product['brand']}|{product['model']}"
    revision = f"{decision_id}:{metadata['date_revision']}:{revised['id'] if revised else 0}"
    return {"decision": metadata, "amounts": amounts, "batch_amounts": batch_amounts, **payload,
            "summary_models": summary_models, "delete_revision": revision}


def save_meeting_date(store, body):
    owner = text_field(body.get("owner"), "维护人", 100)
    base = body.get("date_revision")
    if not owner or type(base) is not int or base < 0:
        raise ValidationError("请填写维护人并从计委记录选择结论。")
    with store.lock:
        store.db.execute("BEGIN IMMEDIATE")
        try:
            detail = get_decision(store, body.get("id"))
            decision = detail["decision"]
            day = validate_meeting_date(body.get("meeting_date"), decision["recorded_at"][:10])
            if day != decision["meeting_date"]:
                if base != decision["date_revision"]:
                    raise ConflictError([{"message": "实际决议日期已更新，请重新打开该记录。"}])
                now = stamp(store.clock())
                store.db.execute("""INSERT INTO committee_meeting_dates
                    (decision_id, meeting_date, owner, recorded_at) VALUES (?,?,?,?)""",
                    (decision["id"], day, owner, now))
                # Keep companion records from the same meeting batch aligned so
                # multi-part meetings do not split with conflicting meeting dates.
                companions = store.db.execute("""
                    SELECT d.id, d.level, d.scope, d.brands, d.model_keys, d.recorded_at, t.meeting_date
                    FROM committee_decisions d JOIN committee_dates t ON t.id=d.id
                    WHERE d.period=? AND d.level=? AND d.meeting_no=? AND d.id!=?""",
                    (decision["period"], decision["level"], decision["meeting_no"], decision["id"])).fetchall()
                for comp in companions:
                    comp_brand = decision_brand(comp["level"], comp["scope"], comp["brands"], comp["model_keys"])
                    if comp_brand == decision["brand"] and comp["meeting_date"] == decision["meeting_date"]:
                        comp_day = validate_meeting_date(day, comp["recorded_at"][:10])
                        if comp_day != comp["meeting_date"]:
                            store.db.execute("""INSERT INTO committee_meeting_dates
                                (decision_id, meeting_date, owner, recorded_at) VALUES (?,?,?,?)""",
                                (comp["id"], comp_day, owner, now))
                store.snapshot_plan_counts.clear()
                detail = get_decision(store, decision["id"])
            store.db.execute("COMMIT")
        except Exception:
            store.db.execute("ROLLBACK")
            raise
    return detail
