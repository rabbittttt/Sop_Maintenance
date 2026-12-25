"""Persistent local SOP data, immutable audit events, and cutoff snapshots."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import unicodedata
import uuid
from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from . import dated_plans, correction_ledger, model_years
from .snapshot_plans import compare_plans, freeze_summary_plans
from .brand import brand_order_key
from .order_identity import order_rules, publication_subjects, version_id, subject_id
from .plan_scope import MODEL_PLAN_LABEL, is_model_plan, effective_products, plan_total
from .source_rules import (MergeRuleError, load_merge_rules, summary_names, project_generation_sources, order_source_view,
                           normalize_generation, product_display_model, catalog_model_input,
                           project_generation_hierarchy, generation_display_model, generation_parent,
                           _generations as source_generations)

TZ = timezone(timedelta(hours=8))
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
WEIGHTS = {**{i: 0.02 for i in range(9, 14)}, **{i: 0.075 for i in range(5, 9)},
           **{i: 0.10 for i in range(1, 5)}, 0: 0.20}


def _receipt_weighted_score(pairs):
    """Weight eligible model or month scores by their unrounded receipt quantities."""
    weighted, total = 0.0, 0
    for score, quantity in pairs:
        if score is not None and quantity:
            weighted += score * quantity
            total += quantity
    return weighted / total if total else None


def _model_match(plan, actual):
    return min(plan, actual) / max(plan, actual) * 100 if plan or actual else None


class ValidationError(ValueError):
    pass


class ModelAdminRequired(PermissionError):
    pass


class ConflictError(ValueError):
    def __init__(self, conflicts):
        super().__init__("数据已被更新，请先刷新后再保存。")
        self.conflicts = conflicts


def now_local():
    return datetime.now(TZ)


def stamp(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=TZ)
    return value.astimezone(TZ).isoformat(timespec="microseconds")


def month_add(month, offset):
    validate_month(month)
    year, m = map(int, month.split("-"))
    ordinal = year * 12 + m - 1 + offset
    return f"{ordinal // 12:04d}-{ordinal % 12 + 1:02d}"


def validate_month(value):
    if not isinstance(value, str) or not MONTH_RE.fullmatch(value):
        raise ValidationError("月份格式必须为 YYYY-MM。")
    if not 1900 <= int(value[:4]) <= 2199:
        raise ValidationError("月份超出支持范围。")
    return value


def horizon(current_month, bridge_m6=True):
    validate_month(current_month)
    year, month = map(int, current_month.split("-"))
    annual = f"{year + (1 if month >= 9 else 0):04d}-12"
    return max(annual, month_add(current_month, 6)) if bridge_m6 else annual


def month_range(start, end):
    result = []
    cursor = start
    while cursor <= end:
        result.append(cursor)
        cursor = month_add(cursor, 1)
    return result


def sunday_before(month):
    first = date.fromisoformat(validate_month(month) + "-01")
    return first - timedelta(days=(first.weekday() + 1) % 7 or 7)


def week_zero_for_month(month):
    """Mon-Sun week: use prior week if the first week has >4 in-month days."""
    first = date.fromisoformat(validate_month(month) + "-01")
    if first.weekday() <= 2:  # Monday, Tuesday, Wednesday: seven, six, five days.
        return sunday_before(month)
    return first + timedelta(days=6 - first.weekday())


def cutoff_for(business_date):
    return datetime.combine(business_date + timedelta(days=1), time.min, TZ)


def text_field(value, label, max_length=2000):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise ValidationError(f"{label}格式不正确或超过 {max_length} 字。")
    return value.strip()


def receipt_status(value):
    """Old clients and archived receipts used a separate status for settled corrections."""
    return "settled" if value == "corrected" else value


def _receipt_record(row):
    record = dict(row)
    if "status" in record:
        record["status"] = receipt_status(record["status"])
    return record


def quantity(value, nullable=True):
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 10**12:
        raise ValidationError("数量必须为非负整数；未填写请使用空值。")
    return value


def display_version(value, fallback="未命名版本"):
    """Only remove a source model-year prefix; never use the label as identity."""
    value = str(value or "").strip()
    return re.sub(r"^20\d{2}款(?:\s*[·・:：/\-]\s*|\s*)", "", value).strip() or fallback


def catalog_name_key(product):
    """Match complete catalog labels without using them as permanent identity."""
    def normalize(value):
        return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()
    return tuple(normalize(display_version(product.get(key), "") if key == "version" else product.get(key))
                 for key in ("brand", "model", "version"))


def version_name_key(product):
    """Keep the full generation, including year and qualifiers, when matching source versions."""
    version = product.get("version") or product.get("configuration")
    brand, model, label = catalog_name_key({**product, "version": version})
    generation = product.get("generation") or product.get("source_generation")
    if generation:
        generation = " ".join(unicodedata.normalize("NFKC", str(generation)).split()).casefold()
    else:
        year = re.match(r"^20\d{2}款", str(product.get("source_version") or version or ""))
        suffix = str(product.get("model_year") or (year.group() if year else ""))
        generation = f"{brand} {model}"
        if suffix and not model.endswith(suffix):
            generation += " " + suffix
    return brand, model, label, generation


def _mark_name_conflicts(products, *, projected=False):
    by_name = defaultdict(list)
    for product in products:
        # Raw source rows may store the model year only in the generation.
        labels = product if projected else {**product, "model": product_display_model(product)}
        key = (product.get("parent_generation"), product.get("summary_generation"), catalog_name_key(labels))
        by_name[key].append(product)
    for group in by_name.values():
        for product in group:
            product["name_conflict"] = len(group) > 1


class SOPStore:
    def __init__(self, db_path, sales_path, clock=now_local):
        self.db_path = Path(db_path)
        self.sales_path = Path(sales_path)
        self._sales_cache = None
        self._version_cache = None
        self._order_rules_cache = None
        self.clock = clock
        self.lock = threading.RLock()
        self.catalog_operation_details = {}
        self.snapshot_plan_counts = {}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self._schema()
        self.record_sales()

    def close(self):
        with self.lock:
            self.db.close()

    def _schema(self):
        from .committee import create_schema
        from . import committee_delete
        from .demand import create_schema as create_demand_schema
        from .user_views import create_schema as create_user_view_schema
        from .weekly_maintenance import create_schema as create_weekly_schema

        create_schema(self.db)
        dated_plans.create_schema(self.db)
        create_demand_schema(self.db)
        create_user_view_schema(self.db)
        create_weekly_schema(self.db)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS product_catalog (
            id TEXT PRIMARY KEY, source_json TEXT NOT NULL, overrides_json TEXT NOT NULL,
            active INTEGER NOT NULL, source_present INTEGER NOT NULL,
            revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            start_month TEXT, end_month TEXT, source_generations_json TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS deleted_model_sources (
            kind TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(kind,value));
        CREATE TABLE IF NOT EXISTS source_aliases (
            source_id TEXT PRIMARY KEY, target_id TEXT NOT NULL, bound_at TEXT NOT NULL, owner TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS aliases_no_update BEFORE UPDATE ON source_aliases
          BEGIN SELECT RAISE(ABORT, 'Source bindings are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS aliases_no_delete BEFORE DELETE ON source_aliases
          BEGIN SELECT RAISE(ABORT, 'Source bindings are immutable'); END;
        CREATE TABLE IF NOT EXISTS catalog_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT NOT NULL,
            owner TEXT NOT NULL, reason TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS catalog_no_update BEFORE UPDATE ON catalog_versions
          BEGIN SELECT RAISE(ABORT, 'Product catalog versions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS catalog_no_delete BEFORE DELETE ON catalog_versions
          BEGIN SELECT RAISE(ABORT, 'Product catalog versions are immutable'); END;
        CREATE TABLE IF NOT EXISTS plans (
            product_id TEXT NOT NULL, month TEXT NOT NULL, forecast INTEGER, sop INTEGER,
            owner TEXT NOT NULL, reason TEXT NOT NULL, notes TEXT NOT NULL,
            revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(product_id, month));
        CREATE TABLE IF NOT EXISTS shipments (
            product_id TEXT NOT NULL, month TEXT NOT NULL, quantity INTEGER NOT NULL,
            source TEXT NOT NULL, status TEXT NOT NULL, batch TEXT NOT NULL,
            owner TEXT NOT NULL, revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(product_id, month));
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL, action TEXT NOT NULL,
            product_id TEXT NOT NULL, month TEXT NOT NULL, entity_key TEXT NOT NULL,
            before_json TEXT, after_json TEXT NOT NULL, owner TEXT NOT NULL,
            reason TEXT NOT NULL, notes TEXT NOT NULL, recorded_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS events_product_month ON events(product_id, month, id);
        CREATE INDEX IF NOT EXISTS events_cutoff ON events(recorded_at, id);
        CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
          BEGIN SELECT RAISE(ABORT, 'Audit events are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
          BEGIN SELECT RAISE(ABORT, 'Audit events are immutable'); END;
        CREATE TABLE IF NOT EXISTS sales_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, digest TEXT NOT NULL,
            recorded_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS sales_no_update BEFORE UPDATE ON sales_versions
          BEGIN SELECT RAISE(ABORT, 'Sales versions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS sales_no_delete BEFORE DELETE ON sales_versions
          BEGIN SELECT RAISE(ABORT, 'Sales versions are immutable'); END;
        CREATE TABLE IF NOT EXISTS settings_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS settings_no_update BEFORE UPDATE ON settings_versions
          BEGIN SELECT RAISE(ABORT, 'Setting versions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS settings_no_delete BEFORE DELETE ON settings_versions
          BEGIN SELECT RAISE(ABORT, 'Setting versions are immutable'); END;
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, business_date TEXT NOT NULL,
            cutoff_at TEXT NOT NULL, created_at TEXT NOT NULL, kind TEXT NOT NULL,
            label TEXT NOT NULL, plan_count INTEGER NOT NULL, payload TEXT NOT NULL,
            auto_key TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS generation_summary_history (generation TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS generation_rules_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, signature TEXT NOT NULL,
            recorded_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS grid_batch_requests (
            request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS snapshots_no_update BEFORE UPDATE ON snapshots
          BEGIN SELECT RAISE(ABORT, 'Snapshots are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS snapshots_no_delete BEFORE DELETE ON snapshots
          BEGIN SELECT RAISE(ABORT, 'Snapshots are immutable'); END;
        """)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if "actual_receipt" not in {row["name"] for row in self.db.execute("PRAGMA table_info(plans)")}:
                self.db.execute("ALTER TABLE plans ADD COLUMN actual_receipt INTEGER")
                # Only an audited change made after the target month qualifies.
                self.db.execute("""UPDATE plans SET actual_receipt=sop WHERE (product_id,month,sop) IN (
                    SELECT product_id,month,json_extract(after_json,'$.sop') FROM events
                    WHERE entity='plan' AND month < substr(recorded_at,1,7) AND reason='按实际入库量修正'
                    AND json_extract(before_json,'$.sop') IS NOT json_extract(after_json,'$.sop'))""")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        for ledger in ("events", "catalog_versions", "committee_decisions"):
            if "operation_id" not in {row["name"] for row in self.db.execute(f"PRAGMA table_info({ledger})")}:
                self.db.execute(f"ALTER TABLE {ledger} ADD COLUMN operation_id TEXT")
            self.db.execute(f"CREATE INDEX IF NOT EXISTS {ledger}_operation ON {ledger}(operation_id) "
                            "WHERE operation_id IS NOT NULL")
        correction_ledger.create_schema(self.db)
        committee_delete.install(self.db)
        # Present historical audit entries under the current name without rewriting the ledger.
        self.db.execute("CREATE TEMP VIEW IF NOT EXISTS receipts AS SELECT * FROM main.shipments")
        self.db.execute("""CREATE TEMP VIEW IF NOT EXISTS business_events AS
            SELECT id, CASE entity WHEN 'shipment' THEN 'receipt' ELSE entity END AS entity,
                action, product_id, month, entity_key, before_json, after_json, owner,
                reason, notes, recorded_at, operation_id FROM events""")
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(product_catalog)")}
        for name, definition in (("start_month", "TEXT"), ("end_month", "TEXT"), ("source_generations_json", "TEXT NOT NULL DEFAULT '[]'")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE product_catalog ADD COLUMN {name} {definition}")
        self.db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", ("service_started_at", json.dumps(stamp(self.clock()))))
        self.db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", ("bridge_m6", "true"))
        self.db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", ("generation_mode", json.dumps("summary")))
        hierarchy_migration = self.db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", ("summary_hierarchy_version", "1"))
        if hierarchy_migration.rowcount:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", ("generation_mode", json.dumps("summary")))
            if self.db.execute("SELECT 1 FROM settings_versions LIMIT 1").fetchone():
                self.db.execute("INSERT INTO settings_versions(recorded_at,payload) VALUES (?,?)", (stamp(self.clock()), json.dumps(self.settings())))
        self.db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", ("zero_week_anchor", json.dumps("month_week_majority")))
        if not self.db.execute("SELECT 1 FROM settings_versions LIMIT 1").fetchone():
            self.db.execute("INSERT INTO settings_versions(recorded_at,payload) VALUES (?,?)", (stamp(self.clock()), json.dumps(self.settings())))

    def settings(self):
        return {row["key"]: json.loads(row["value"]) for row in self.db.execute("SELECT * FROM settings")}

    def update_settings(self, values):
        if not isinstance(values, dict):
            raise ValidationError("设置必须为对象。")
        updates = {}
        if "generation_mode" in values:
            if not isinstance(values["generation_mode"], str) or values["generation_mode"] not in {"detail", "summary"}:
                raise ValidationError("代际视图只能选择单代际或汇总代际。")
            updates["generation_mode"] = values["generation_mode"]
        if "bridge_m6" in values:
            if not isinstance(values["bridge_m6"], bool):
                raise ValidationError("bridge_m6 必须为布尔值。")
            updates["bridge_m6"] = values["bridge_m6"]
        if "zero_week_anchor" in values:
            anchor = values["zero_week_anchor"]
            if anchor not in {"previous_sunday", "month_week_majority"}:
                self._validate_sunday(anchor)
            updates["zero_week_anchor"] = anchor
        with self.lock:
            if "generation_mode" in updates:
                self._generation_rules()
            self.ensure_daily_snapshots()
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for key, value in updates.items():
                    self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))
                if updates:
                    self.db.execute("INSERT INTO settings_versions(recorded_at,payload) VALUES (?,?)", (stamp(self.clock()), json.dumps(self.settings())))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            return {"ok": True, "settings": self.settings()}

    def _publication_key(self):
        stat = self.sales_path.stat()
        return (self.sales_path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    def _read_source_sales(self):
        try:
            key = self._publication_key()
        except FileNotFoundError:
            self._sales_cache = self._order_rules_cache = None
            return {"meta": {"warning": "销量文件尚未生成，请刷新销量。"}, "products": [], "sales": [], "sources": []}
        if self._sales_cache is None or self._sales_cache[0] != key:
            with self.sales_path.open("r", encoding="utf-8-sig") as stream:
                raw = json.load(stream)
            if not isinstance(raw, dict) or not isinstance(raw.get("products"), list) or not isinstance(raw.get("sales"), list):
                raise ValidationError("销量数据结构无效。")
            # The large option tables are read-only inputs to option mix and version recording.
            # Keep request-local copies of everything editable, including nested sales rows.
            sheets = raw.pop("option_mix_sheets", None)
            self._sales_cache = (key, raw, sheets)
        _, source, sheets = self._sales_cache
        data = deepcopy(source)
        if sheets is not None:
            data["option_mix_sheets"] = dict(sheets)
        from .model_delete import filter_deleted_sources
        data = filter_deleted_sources(self.db, data)
        rules = self._published_order_rules(data, key)
        if rules is not None:
            data["meta"]["order_subjects"] = deepcopy(rules["subjects"])
            return order_source_view(data, rules)
        return data

    @staticmethod
    def _catalog_product(row):
        source = json.loads(row["source_json"])
        overrides = json.loads(row["overrides_json"])
        item = dict(source)
        item["version"] = display_version(source.get("version"), source.get("configuration") or "未命名版本")
        item.update({key: value for key, value in overrides.items() if key in {"brand", "model", "version", "plan_level", "summary_generation"}})
        if source.get("subject_id"):
            item["version"] = overrides.get("version") or source["version"]
        else:
            item["version"] = display_version(item.get("version"))
        if is_model_plan(item):
            item.update(plan_level="model", version=MODEL_PLAN_LABEL)
        item.update({"id": row["id"], "active": bool(row["active"]),
                     "source_backed": bool(source.get("id")), "source_present": bool(row["source_present"]),
                     "source_generation": source.get("generation") or source.get("model_year") or "",
                     "source_generations": json.loads(row["source_generations_json"]),
                     "source_version": source.get("source_version") or source.get("version") or "",
                     "start_month": row["start_month"], "end_month": row["end_month"],
                     "revision": row["revision"], "created_at": row["created_at"], "updated_at": row["updated_at"]})
        item["name"] = " ".join(str(item.get(k) or "") for k in ("brand", "model", "version")).strip()
        return item

    def _source_has_history(self, pid):
        return (self.db.execute("SELECT 1 FROM plans WHERE product_id=? LIMIT 1", (pid,)).fetchone()
                or self.db.execute("SELECT 1 FROM receipts WHERE product_id=? LIMIT 1", (pid,)).fetchone()
                or self.db.execute("SELECT 1 FROM business_events WHERE product_id=? AND entity IN ('plan','receipt') LIMIT 1", (pid,)).fetchone())

    def _catalog_items(self):
        aliases = self.source_aliases()
        items = []
        for row in self.db.execute("SELECT * FROM product_catalog"):
            if row["id"] in aliases:
                continue
            item = self._catalog_product(row)
            source = json.loads(row["source_json"])
            item["source_ids"] = sorted({source["id"]} if source.get("id") else set())
            item["source_ids"] = sorted(set(item["source_ids"]) | {sid for sid, target in aliases.items() if target == row["id"]})
            generations = set(item["source_generations"])
            combined = json.loads(row["overrides_json"]).get("combined_source_ids", [])
            if combined:
                item["source_ids"] = sorted(set(item["source_ids"]) | set(combined))
                item["source_versions"] = []
            for sid in item["source_ids"]:
                linked = self.db.execute("SELECT source_generations_json,source_json FROM product_catalog WHERE id=?", (sid,)).fetchone()
                if linked:
                    generations.update(json.loads(linked["source_generations_json"]))
                    if combined:
                        original = json.loads(linked["source_json"])
                        label = original.get("configuration") or original.get("version")
                        if label and label not in item["source_versions"]:
                            item["source_versions"].append(label)
            item["source_generations"] = sorted(generations)
            items.append(item)
        _mark_name_conflicts(items)
        return sorted(items, key=lambda p: (brand_order_key(p.get("brand", "")), p.get("model", ""), p.get("version", ""), p["id"]))

    def source_aliases(self):
        with self.lock:
            return {row["source_id"]: row["target_id"] for row in self.db.execute(
                "SELECT a.* FROM source_aliases a JOIN product_catalog p ON p.id=a.target_id ORDER BY a.bound_at,a.source_id")}

    def _known_summary_names(self, rules=None):
        rules = rules or self._generation_rules()
        if "subjects" in rules:
            return summary_names(rules)
        members = {normalize_generation(member) for group in rules["groups"].values() for member in group}
        known = {normalize_generation(row[0]) for row in self.db.execute("SELECT generation FROM generation_summary_history")}
        return summary_names(rules) | (known - members)

    def _remap_sales(self, data, aliases, pending_groups=None):
        result = dict(data)
        known = self._known_summary_names() if aliases and "order_subjects" not in data.get("meta", {}) else set()
        excluded_aliases = {p["id"] for p in data.get("products", [])
                            if p["id"] in aliases and source_generations(p)
                            and all(normalize_generation(g) in known for g in source_generations(p))}
        allowed = {}
        if aliases:
            for target in set(aliases.values()):
                row = self.db.execute("SELECT overrides_json FROM product_catalog WHERE id=?", (target,)).fetchone()
                if row:
                    allowed[target] = set(json.loads(row[0]).get("combined_source_ids", []))
        allowed.update(pending_groups or {})
        generations = {p["id"]: p.get("generation") for p in data.get("products", [])}

        def remap(rows):
            output, seen = {}, defaultdict(set)
            for row in rows:
                sid = row["product_id"]
                if sid in excluded_aliases:
                    continue
                target = aliases.get(sid, sid)
                key = (target, row.get("month"), row.get("metric"))
                ids = seen[key]
                if ids:
                    # Only explicitly selected, distinct versions of the same
                    # year may contribute to the same metric and month.
                    union = ids | {sid}
                    years = {generations.get(source) for source in union}
                    if (sid in ids or not union <= allowed.get(target, set()) or len(years) != 1
                            or not all(years) or key[2] not in {"locked_orders", "delivery_reference"}):
                        raise ValidationError("关联后同一产品月份出现重复销量；请先核对来源，未合并数量。")
                    item = output[key]
                    for field in ("value", "source_version_value"):
                        if row.get(field) is not None:
                            item[field] = (item.get(field) or 0) + row[field]
                    item.pop("source_cell", None)
                    item.pop("source_row", None)
                    item["source_product_ids"] = sorted(union)
                else:
                    output[key] = {**row, "product_id": target}
                ids.add(sid)
            return list(output.values())
        result["sales"] = remap(data.get("sales", []))
        if isinstance(data.get("version_reference"), dict):
            result["version_reference"] = {**data["version_reference"], "sales": remap(data["version_reference"].get("sales", []))}
        return result

    def _ensure_summary_parents(self, rules):
        created = False
        recorded = stamp(self.clock())
        for name in rules["groups"]:
            normalized = normalize_generation(name)
            legacy_id = "summary_plan_" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
            order_id = subject_id(name)
            if "subjects" in rules:
                pid, alternate = order_id, legacy_id
                brand = rules["subjects"][name]["brand"]
            else:
                pid, alternate = legacy_id, order_id
                brand = normalized.partition(" ")[0]
            # Switching rule providers must not fork an existing plan ledger.
            # The projected order subject ID is independent of the persisted plan ID.
            existing = self.db.execute(
                "SELECT overrides_json FROM product_catalog WHERE id=? "
                "AND NOT EXISTS (SELECT 1 FROM product_catalog WHERE id=?)", (alternate, pid)
            ).fetchone()
            if existing and json.loads(existing["overrides_json"]).get("summary_generation") == name:
                pid = alternate
            labels = {"brand": brand,
                      "model": generation_display_model(name), "version": MODEL_PLAN_LABEL,
                      "plan_level": "model", "summary_generation": name}
            cursor = self.db.execute("""INSERT OR IGNORE INTO product_catalog
                (id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month)
                VALUES (?,?,?,?,?,?,?,?,?)""", (pid, "{}", json.dumps(labels, ensure_ascii=False),
                1, 0, 1, recorded, recorded, "1900-01"))
            created = bool(cursor.rowcount) or created
            before = self.db.execute("SELECT overrides_json FROM product_catalog WHERE id=?", (pid,)).fetchone()
            overrides = json.loads(before["overrides_json"])
            if any(overrides.get(field) != value for field, value in labels.items()):
                self.db.execute("UPDATE product_catalog SET overrides_json=?,revision=revision+1,updated_at=? WHERE id=?",
                                (json.dumps({**overrides, **labels}, ensure_ascii=False), recorded, pid))
                created = True
        if created:
            self._record_catalog("汇总规则", "建立或更新汇总代际计划总量；原计划保留")

    def _published_order_rules(self, data=None, key=None):
        """Use the same publication as the quantities. Old snapshots have no subject catalog."""
        try:
            key = key or self._publication_key()
        except FileNotFoundError:
            return None
        deleted_sig = tuple(self.db.execute("SELECT COUNT(*), COALESCE(MAX(rowid),0) FROM deleted_model_sources").fetchone())
        cache_key = (key, deleted_sig)
        if self._order_rules_cache is None or self._order_rules_cache[0] != cache_key:
            if data is None:
                with self.sales_path.open("r", encoding="utf-8-sig") as stream:
                    data = json.load(stream)
                from .model_delete import filter_deleted_sources
                data = filter_deleted_sources(self.db, data)
            subjects = publication_subjects(data)
            self._order_rules_cache = (cache_key, order_rules(subjects, all_years=True) if subjects is not None else None)
        return self._order_rules_cache[1]

    def _generation_rules(self):
        try:
            rules = self._published_order_rules() or load_merge_rules()
        except MergeRuleError as error:
            raise ValidationError(str(error)) from error
        self.db.executemany("INSERT OR IGNORE INTO generation_summary_history(generation) VALUES (?)",
                            [(name,) for name in summary_names(rules)])
        previous = self.db.execute("SELECT signature FROM generation_rules_versions ORDER BY id DESC LIMIT 1").fetchone()
        if not previous or previous["signature"] != rules["signature"]:
            self.db.execute("INSERT INTO generation_rules_versions(signature,recorded_at,payload) VALUES (?,?,?)",
                            (rules["signature"], stamp(self.clock()), json.dumps(rules["groups"], ensure_ascii=False)))
        parent_rules = self._planning_rules(self._catalog_items(), rules) if "subjects" in rules else rules
        self._ensure_summary_parents(parent_rules)
        return rules

    def generation_view(self):
        with self.lock:
            rules = self._generation_rules()
            mode = self.settings().get("generation_mode", "detail")
            return {"mode": mode, "rule_signature": rules["signature"],
                    "signature": mode + ":" + rules["signature"], "config_path": rules["config_path"],
                    "derived": False, "hierarchy": mode == "summary"}

    def _planning_rules(self, catalog, rules):
        month = self.clock().astimezone(TZ).strftime("%Y-%m")
        return model_years.planning_rules(self.db, month, catalog, rules)

    def _projected_products(self):
        """Catalog products as projected for reconciliation targets (display model, hierarchy)."""
        try:
            sales = self._catalog_sales(self._read_source_sales())
        except (ValidationError, MergeRuleError, FileNotFoundError):
            return self._catalog_items()
        return [*sales["products"], *sales.get("generation_members", {}).get("products", [])]

    def _catalog_sales(self, data, include_excluded=False):
        rules = self._generation_rules()
        catalog = self._catalog_items()
        if include_excluded:
            return {key: value for key, value in {**data, "products": catalog}.items() if key != "option_mix_sheets"}
        known = {row[0] for row in self.db.execute("SELECT generation FROM generation_summary_history")}
        mode = self.settings().get("generation_mode", "detail")
        # Order summaries have their own lock observations. Older snapshots
        # derived them from members and excluded summary aliases first.
        if "subjects" in rules:
            rules = self._planning_rules(catalog, rules)
            source = order_source_view(data, rules)
        else:
            source, _ = project_generation_sources(data, "detail", rules, known)
        result = {**self._remap_sales(source, self.source_aliases()), "products": catalog}
        result.pop("option_mix_sheets", None)
        result["lock_models"] = model_years.lock_models(data)
        try:
            if mode == "summary":
                result, warnings = project_generation_hierarchy(result, rules, known)
            else:
                result["products"] = [p for p in result["products"] if not p.get("summary_generation")]
                result, warnings = project_generation_sources(result, mode, rules, known)
        except MergeRuleError as error:
            raise ValidationError(str(error)) from error
        result["products"] = sorted(result["products"], key=lambda p: (brand_order_key(p.get("brand", "")),
                                    p.get("model", ""), p.get("version", ""), p["id"]))
        _mark_name_conflicts(result["products"], projected=True)
        _mark_name_conflicts(result.get("generation_members", {}).get("products", []), projected=True)
        result["generation_view"] = {"mode": mode, "rule_signature": rules["signature"],
            "signature": mode + ":" + rules["signature"], "config_path": rules["config_path"],
            "warnings": warnings, "derived": False, "hierarchy": mode == "summary"}
        meta = dict(result.get("meta", {}))
        coverage = dict(meta.get("metric_coverage", {}))
        locks = [r for r in result.get("sales", []) if r.get("metric") == "locked_orders"]
        model_locks = [r for r in result.get("model_sales", []) if r.get("metric") == "locked_orders"]
        def known_sum(rows):
            values = [r["value"] for r in rows if r.get("value") is not None]
            return sum(values) if values else None
        coverage["locked_orders"] = {**coverage.get("locked_orders", {}),
            "monthly_total": known_sum(locks), "model_monthly_total": known_sum(model_locks),
            "monthly_records": len(locks), "model_monthly_records": len(model_locks)}
        result["meta"] = {**meta, "metric_coverage": coverage}
        if "generation_members" in result:
            member_ids = {p["id"] for p in result["generation_members"]["products"]}
            result["generation_members"]["plans"] = [dict(row) for row in self.db.execute("SELECT * FROM plans ORDER BY product_id,month") if row["product_id"] in member_ids]
            result["generation_members"]["receipts"] = [_receipt_record(row) for row in self.db.execute("SELECT * FROM receipts ORDER BY product_id,month") if row["product_id"] in member_ids]
        return result

    def view_plans(self, sales=None):
        """Return visible plans, deriving summary rows without persisting them."""
        with self.lock:
            sales = sales if sales is not None else self.read_sales()
            rows = [dict(row) for row in self.db.execute("SELECT * FROM plans ORDER BY product_id,month")]
            visible = {p["id"]: p for p in sales["products"]}
            raw_catalog = {p["id"]: p for p in self._catalog_items()}
            plan_index = {(r["product_id"], r["month"]): r for r in rows}
            result = [row for row in rows if row["product_id"] in visible and not visible[row["product_id"]].get("read_only")]
            for product in sales["products"]:
                if product.get("summary_generation") and not product.get("read_only"):
                    members = set(product.get("summary_member_product_ids", []))
                    member_products = [p for p in sales.get("generation_members", {}).get("products", []) if p["id"] in members]
                    months = sorted({row["month"] for row in rows if row["product_id"] in members | {product["id"]}})
                    result = [row for row in result if row["product_id"] != product["id"]]
                    for month in months:
                        item = dict(plan_index.get((product["id"], month), {"product_id": product["id"], "month": month, "sop": None, "forecast": None, "revision": 0}))
                        chosen = effective_products(member_products, month, plan_index)
                        known = sum(plan_index.get((p["id"], month), {}).get("sop") is not None for p in chosen)
                        item.update(auto_sop=plan_total(member_products, month, plan_index),
                                    auto_known_members=known, auto_total_members=len(chosen),
                                    auto_partial=known < len(chosen) or bool(product.get("missing_member_generations")))
                        result.append(item)
                    continue
                if not product.get("read_only"):
                    continue
                members = set(product.get("model_member_product_ids", product["member_product_ids"]))
                months = sorted({row["month"] for row in rows if row["product_id"] in members})
                for month in months:
                    values = [row for row in rows if row["product_id"] in members and row["month"] == month]
                    item = {"product_id": product["id"], "month": month, "revision": 0,
                            "owner": "单代际自动汇总", "reason": "自动汇总", "notes": "", "read_only": True,
                            "updated_at": max((str(row.get("updated_at", "")) for row in values), default="")}
                    for field in ("sop", "forecast"):
                        known_values = [row[field] for row in values if row.get(field) is not None]
                        item[field] = sum(known_values) if known_values else None
                    item["known_members"] = sum(row.get("sop") is not None for row in values)
                    item["total_members"] = len(members)
                    if is_model_plan(product):
                        model_members = [raw_catalog[pid] for pid in members if pid in raw_catalog]
                        has_total = any(is_model_plan(p) and plan_index.get((p["id"], month), {}).get("sop") is not None
                                        for p in model_members)
                        item["sop"] = plan_total(model_members, month, plan_index) if has_total else None
                        item["forecast"] = None
                        chosen = effective_products(model_members, month, plan_index)
                        item["known_members"] = sum(plan_index.get((p["id"], month), {}).get("sop") is not None for p in chosen)
                        item["total_members"] = len(chosen)
                    item["partial"] = item["known_members"] < item["total_members"] or bool(product.get("missing_member_generations"))
                    result.append(item)
            return result

    def _validate_model_aliases(self, data, aliases):
        """A model reference cannot disambiguate overlapping generations of one ID."""
        if not aliases:
            return
        known_summaries = (set() if "order_subjects" in data.get("meta", {}) else self._known_summary_names())
        incoming = {p["id"]: p for p in data.get("products", [])}
        catalog = {row["id"]: row for row in self.db.execute("SELECT * FROM product_catalog")}
        for target in set(aliases.values()):
            source_ids = {target} | {sid for sid, tid in aliases.items() if tid == target}
            generations = set()
            for sid in source_ids:
                row = catalog.get(sid)
                if row:
                    generations.update(json.loads(row["source_generations_json"]))
                    previous_generation = json.loads(row["source_json"]).get("generation")
                    if previous_generation:
                        generations.add(previous_generation)
                generation = incoming.get(sid, {}).get("generation")
                if generation:
                    generations.add(generation)
            months = {}
            for row in data.get("model_sales", []):
                if normalize_generation(row.get("generation")) in known_summaries:
                    continue
                if row.get("generation") in generations and row.get("metric") == "locked_orders" and row.get("value") is not None:
                    months.setdefault(row["month"], set()).add(row["generation"])
            for month, overlap in months.items():
                if len(overlap) > 1:
                    raise ValidationError(f"来源关联存在冲突：{month} 同一产品的多个代际均有车型锁单数，无法确认是否重复；未合并，请先核对来源。")

    def validate_source_data(self, data):
        """Validate extracted data before a caller publishes a refreshed JSON file."""
        with self.lock:
            if not isinstance(data, dict) or not isinstance(data.get("products"), list) or not isinstance(data.get("sales"), list):
                raise ValidationError("销量数据结构无效。")
            seen = set()
            for product in data["products"]:
                if not isinstance(product, dict) or not isinstance(product.get("id"), str) or not product["id"] or product["id"] in seen:
                    raise ValidationError("销量产品编号无效或重复。")
                seen.add(product["id"])
            from .model_delete import filter_deleted_sources
            data = filter_deleted_sources(self.db, data)
            aliases = self.source_aliases()
            existing = {row["id"]: dict(row) for row in self.db.execute("SELECT * FROM product_catalog")}
            aliases = {**aliases, **self._auto_source_bindings(data, existing, aliases)}
            self._remap_sales(data, aliases)
            self._validate_model_aliases(data, aliases)

    def _record_catalog(self, owner, reason, *, operation_id=None):
        self.db.execute("INSERT INTO catalog_versions(recorded_at,owner,reason,payload,operation_id) VALUES (?,?,?,?,?)",
                        (stamp(self.clock()), owner, reason, json.dumps(self._catalog_items(), ensure_ascii=False),
                         operation_id or uuid.uuid4().hex))

    def _ensure_catalog_fields(self):
        changed = False
        for row in self.db.execute("SELECT * FROM product_catalog").fetchall():
            source = json.loads(row["source_json"])
            generations = set(json.loads(row["source_generations_json"]))
            if source.get("generation"):
                generations.add(source["generation"])
            encoded = json.dumps(sorted(generations), ensure_ascii=False)
            # Missing source dates are not evidence of a launch date.
            initial_start = row["created_at"][:7] if row["id"].startswith("manual_") else "1900-01"
            overrides = json.loads(row["overrides_json"])
            start = row["start_month"] if row["start_month"] is not None or overrides.get("lifecycle_set") else initial_start
            end = row["end_month"]
            if not row["active"] and end is None:
                end = month_add(row["updated_at"][:7], -1)
            if (start, end, encoded) != (row["start_month"], row["end_month"], row["source_generations_json"]):
                self.db.execute("UPDATE product_catalog SET start_month=?,end_month=?,source_generations_json=? WHERE id=?", (start, end, encoded, row["id"]))
                changed = True
        return changed

    def _sync_catalog(self, data):
        """Retain plan identities across source refreshes and preserve user labels."""
        source_products = {}
        for product in data["products"]:
            if not isinstance(product, dict) or not isinstance(product.get("id"), str) or not product["id"]:
                raise ValidationError("销量产品必须提供稳定的产品编号。")
            pid = product["id"]
            if pid in source_products:
                raise ValidationError("销量产品编号重复，未更新产品目录。")
            source_products[pid] = product
        existing = {row["id"]: dict(row) for row in self.db.execute("SELECT * FROM product_catalog")}
        aliases = self.source_aliases()
        alias_targets = set(aliases.values())
        self._remap_sales(data, aliases)  # Refuse overlapping inputs before any catalog mutation.
        self._validate_model_aliases(data, aliases)
        candidates = dict(source_products)
        # Upgrade older databases without abandoning products absent from today's source.
        if not self.db.execute("SELECT 1 FROM catalog_versions LIMIT 1").fetchone():
            for row in self.db.execute("SELECT payload FROM sales_versions ORDER BY id DESC"):
                for product in json.loads(row["payload"]).get("products", []):
                    candidates.setdefault(product["id"], product)
            for row in self.db.execute("SELECT product_id FROM plans UNION SELECT product_id FROM receipts"):
                if row["product_id"] not in candidates and row["product_id"] not in existing:
                    candidates[row["product_id"]] = {"id": row["product_id"], "brand": "历史产品", "model": row["product_id"], "version": "待确认版本"}
        # Resolve unique name matches before adding newly observed source IDs.
        auto_bindings = self._auto_source_bindings(data, existing, aliases)
        aliases = {**aliases, **auto_bindings}
        alias_targets = set(aliases.values())
        self._remap_sales(data, aliases)
        self._validate_model_aliases(data, aliases)
        rules = self._published_order_rules() if "order_subjects" in data.get("meta", {}) else None
        active_subjects = (set(self._planning_rules(self._catalog_items(), rules)["subjects"])
                           if rules is not None else None)
        changed = False
        current = stamp(self.clock())
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for pid, source in candidates.items():
                encoded = json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                present = int(pid in source_products)
                before = existing.get(pid)
                if before is None:
                    if (active_subjects is not None and pid in source_products and pid not in auto_bindings
                            and source.get("generation") not in active_subjects
                            and not self._source_has_history(pid)):
                        continue
                    self.db.execute("INSERT INTO product_catalog(id,source_json,overrides_json,active,source_present,revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                                    (pid, encoded, "{}", 1, present, 1, current, current))
                    changed = True
                elif pid not in alias_targets and (encoded != before["source_json"] or present != before["source_present"]):
                    self.db.execute("UPDATE product_catalog SET source_json=?,source_present=?,revision=revision+1,updated_at=? WHERE id=?",
                                    (encoded, present, current, pid))
                    changed = True
            for pid, before in existing.items():
                if pid not in source_products and pid not in alias_targets and before["source_present"]:
                    self.db.execute("UPDATE product_catalog SET source_present=0,revision=revision+1,updated_at=? WHERE id=?", (current, pid))
                    changed = True
            for source_id, target_id in auto_bindings.items():
                self.db.execute("INSERT INTO source_aliases VALUES (?,?,?,?)", (source_id, target_id, current, "来源自动匹配"))
                changed = True
            for target in alias_targets:
                source_ids = [sid for sid, tid in aliases.items() if tid == target]
                primary = next((sid for sid in reversed(source_ids) if sid in source_products), source_ids[-1])
                linked = self.db.execute("SELECT * FROM product_catalog WHERE id=?", (primary,)).fetchone()
                target_row = self.db.execute("SELECT * FROM product_catalog WHERE id=?", (target,)).fetchone()
                present = int(target in source_products or any(sid in source_products for sid in source_ids))
                encoded = (json.dumps(source_products[target], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                           if target in source_products else linked["source_json"] if linked else None)
                if encoded and target_row and (target_row["source_json"] != encoded or target_row["source_present"] != present):
                    self.db.execute("UPDATE product_catalog SET source_json=?,source_present=?,revision=revision+1,updated_at=? WHERE id=?", (encoded, present, current, target))
                    changed = True
            changed = self._ensure_catalog_fields() or changed
            if changed or not self.db.execute("SELECT 1 FROM catalog_versions LIMIT 1").fetchone():
                self._record_catalog("来源刷新", "更新来源产品目录；保留已知产品和人工名称")
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def _auto_source_bindings(self, data, existing, aliases):
        if "order_subjects" in data.get("meta", {}):
            # Only carry an existing ledger row across the ID change when its
            # original subject and option match exactly. Never join by display
            # name, campaign alias or a model stripped of its year.
            previous = defaultdict(set)
            for pid, row in existing.items():
                old = json.loads(row["source_json"])
                if old.get("generation") and old.get("configuration") and not old.get("subject_id"):
                    previous[version_id(old["generation"], old["configuration"])].add(aliases.get(pid, pid))
            bindings = {}
            occupied = {aliases.get(p["id"], p["id"]) for p in data["products"]}
            for product in data["products"]:
                pid = product["id"]
                matches = previous.get(pid, set())
                if pid in existing or pid in aliases or len(matches) != 1:
                    continue
                target = next(iter(matches))
                if target not in occupied:
                    bindings[pid] = target
                    occupied.add(target)
            return bindings
        incoming = {}
        source_names = defaultdict(list)
        present_targets = {aliases.get(p["id"], p["id"]) for p in data["products"]}
        known_summaries = self._known_summary_names()
        def binding_key(product):
            return catalog_name_key({**product, "model": product_display_model(product)})
        def summary_only(product):
            generations = source_generations(product)
            return bool(generations) and all(normalize_generation(g) in known_summaries for g in generations)
        for product in data["products"]:
            if summary_only(product):
                continue
            incoming.setdefault(binding_key(product), []).append(product)
        known = {}
        for product in self._catalog_items():
            if summary_only(product) or is_model_plan(product):
                continue
            known.setdefault(binding_key(product), []).append(product)
            if product["source_backed"]:
                # Compare original source labels even if a planner renamed the displayed version.
                source = json.loads(existing[product["id"]]["source_json"])
                source_names[version_name_key(source)].append(product)
        bindings = {}
        for key, sources in incoming.items():
            matches = known.get(key, [])
            if not all(key) or len(sources) != 1:
                continue
            source = sources[0]
            source_id = source["id"]
            if source_id in existing or source_id in aliases:
                continue
            previous = source_names.get(version_name_key(source), [])
            if previous:
                if len(previous) != 1 or previous[0]["id"] in present_targets:
                    continue
                target = previous[0]
            elif (len(matches) == 1 and not matches[0]["source_backed"]
                  and not matches[0].get("source_ids") and matches[0]["id"].startswith("manual_")):
                target = matches[0]
            else:
                continue
            used = (self.db.execute("SELECT 1 FROM plans WHERE product_id=? LIMIT 1", (source_id,)).fetchone()
                    or self.db.execute("SELECT 1 FROM receipts WHERE product_id=? LIMIT 1", (source_id,)).fetchone()
                    or self.db.execute("SELECT 1 FROM events WHERE product_id=? LIMIT 1", (source_id,)).fetchone())
            if not used:
                bindings[source_id] = target["id"]
        return bindings

    def read_sales(self, *, include_excluded=False):
        with self.lock:
            data = self._read_source_sales()
            self._sync_catalog(data)
            return self._catalog_sales(data, include_excluded=include_excluded)

    def list_products(self):
        return {"items": self.read_sales()["products"]}

    def _check_model_groups(self, body, can_manage_models):
        # The client records all stable IDs when editing an entire model. Recheck
        # membership under the write lock so newly added versions cannot be left behind.
        if "model_groups" not in body:
            return
        groups = body["model_groups"]
        if (not isinstance(groups, list) or len(groups) > 2000
                or any(not isinstance(ids, list) or not ids or len(ids) > 5000
                       or any(not isinstance(pid, str) or not pid for pid in ids)
                       or len(set(ids)) != len(ids) for ids in groups)):
            raise ValidationError("车型成员清单无效，请刷新后重试。")
        if not groups:
            return
        if not can_manage_models:
            raise ModelAdminRequired("整车型修改需要车型管理员权限。")
        sales = self._catalog_sales(self._read_source_sales())
        members = {}
        for p in [*sales["products"], *sales.get("generation_members", {}).get("products", [])]:
            members.setdefault((p["brand"], p["model"], p.get("parent_generation")), set()).add(p["id"])
        complete_groups = {frozenset(ids) for ids in members.values()}
        if any(frozenset(ids) not in complete_groups for ids in groups):
            raise ConflictError([{"kind": "catalog", "field": "model", "reason": "members_changed",
                                  "message": "车型成员已变化，请刷新后重新核对整车型操作。"}])

    def _model_catalog_baseline(self, can_manage_models, changes):
        # Called after BEGIN IMMEDIATE so concurrent requests see the preceding commit.
        if can_manage_models or not changes:
            return None
        return self._model_catalog_state()

    def _model_catalog_state(self):
        identities, active_models = {}, set()
        for product in self._catalog_items():
            model = (product["brand"], product_display_model(product), product.get("summary_generation"))
            identities[product["id"]] = (model, product["model"])
            if product["active"]:
                active_models.add(model)
        return identities, active_models

    def _check_model_catalog(self, before):
        if before is None:
            return
        old_identities, old_active = before
        identities, active_models = self._model_catalog_state()
        if old_active - active_models or any(old_identities[pid] != identities[pid]
                                              for pid in old_identities.keys() & identities.keys()):
            raise ModelAdminRequired("修改车型名称、品牌或停用整个车型需要车型管理员权限。")

    def save_products(self, body, *, can_manage_models=True):
        """Atomically create, rename or deactivate products, keeping IDs permanent."""
        if not isinstance(body, dict) or not isinstance(body.get("changes"), list) or not 1 <= len(body["changes"]) <= 2000:
            raise ValidationError("请提供 1 至 2000 条产品变更。")
        owner = text_field(body.get("owner") or "产品维护", "负责人", 100)
        reason = text_field(body.get("reason") or "维护车型与版本", "变更原因")
        with self.lock:
            self.ensure_daily_snapshots()
            self.read_sales()
            self.db.execute("BEGIN IMMEDIATE")
            try:
                before_catalog = self._catalog_items()
                before_projected = self._projected_products()
                self._check_model_groups(body, can_manage_models)
                model_baseline = self._model_catalog_baseline(can_manage_models, body["changes"])
                prepared, seen, conflicts = [], set(), []
                aliases = self.source_aliases()
                current = stamp(self.clock())
                for change in body["changes"]:
                    if not isinstance(change, dict):
                        raise ValidationError("产品变更格式无效。")
                    supplied_id = change.get("id")
                    if supplied_id is not None and (not isinstance(supplied_id, str) or not supplied_id):
                        raise ValidationError("产品编号格式无效。")
                    pid = supplied_id or "manual_" + uuid.uuid4().hex
                    if pid in seen:
                        raise ValidationError("同一次保存包含重复产品。")
                    seen.add(pid)
                    before = self.db.execute("SELECT * FROM product_catalog WHERE id=?", (pid,)).fetchone()
                    if pid in aliases:
                        raise ValidationError("该来源已关联到其他产品，请维护关联后的产品。")
                    if supplied_id and before is None:
                        raise ValidationError("产品不存在；新增产品请勿指定编号。")
                    revision = change.get("revision", 0)
                    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
                        raise ValidationError("产品版本号必须为非负整数。")
                    if revision != (before["revision"] if before else 0):
                        conflicts.append({"id": pid, "current": self._catalog_product(before) if before else None})
                    prior = self._catalog_product(before) if before else {}
                    if prior.get("summary_generation") and any(field in change and change[field] != prior.get(field)
                            for field in ("brand", "model", "version", "active")):
                        raise ValidationError("汇总车型名称和状态由共享规则维护，当前行仅维护计划数量。")
                    overrides = json.loads(before["overrides_json"]) if before else {}
                    for field, label in (("brand", "品牌"), ("model", "车型"), ("version", "版本名称")):
                        if field in change or not before:
                            value = text_field(change.get(field), label, 200)
                            if field == "version":
                                value = display_version(value, "")
                                if is_model_plan(prior) and value != MODEL_PLAN_LABEL:
                                    raise ValidationError("车型总量行无需填写版本，请保留车型总量标识。")
                            if not value:
                                raise ValidationError(f"请填写{label}。")
                            if field == "model" and before:
                                # Visible source year annotations are not a
                                # rename when another catalog field is saved.
                                if value in {prior.get("model"), product_display_model(prior)}:
                                    continue
                                value = catalog_model_input(value, prior)
                            if value != prior.get(field) or not before:
                                overrides[field] = value
                    if is_model_plan({**prior, **overrides}):
                        if not prior.get("summary_generation") and not re.search(r"20\d{2}款", overrides.get("model", prior.get("model", ""))):
                            raise ValidationError("车型总量请填写带年款的车型名称，例如 M5 2026款。")
                        if change.get("bind_source_id") or "bind_source_ids" in change:
                            raise ValidationError("车型总量无需关联版本销量来源。")
                        overrides["plan_level"] = "model"
                    active = change.get("active", prior.get("active", True))
                    if not isinstance(active, bool):
                        raise ValidationError("启用状态必须为布尔值。")
                    start_month = change.get("start_month", prior.get("start_month", current[:7]))
                    end_month = change.get("end_month", prior.get("end_month"))
                    if not active and prior.get("active") and ("plan_revisions" in change or body.get("model_groups")):
                        revisions = change.get("plan_revisions")
                        if not isinstance(revisions, dict) or len(revisions) > 5000:
                            raise ValidationError("停用前请刷新车型设置，核对最新计划。")
                        for month, version in revisions.items():
                            validate_month(month)
                            if type(version) is not int or version < 0:
                                raise ValidationError("计划修订基准无效。")
                        actual = {r["month"]: r["revision"] for r in self.db.execute(
                            "SELECT month,revision FROM plans WHERE product_id=?", (pid,))}
                        if actual != revisions:
                            conflicts.append({"id": pid, "current": prior, "reason": "plans_changed",
                                              "message": "该车型或版本的计划已更新，请刷新后核对是否仍要停用。"})
                    if not active and prior.get("active", True):
                        end_month = month_add(current[:7], -1)
                    elif not active and end_month is None:
                        end_month = prior.get("end_month") or month_add(before["updated_at"][:7], -1)
                    elif active and prior.get("active") is False:
                        end_month = None
                    for value in (start_month, end_month):
                        if value is not None:
                            validate_month(value)
                    if active and start_month and end_month and end_month < start_month:
                        raise ValidationError("结束月份不能早于开始月份。")
                    if "start_month" in change or "end_month" in change:
                        overrides["lifecycle_set"] = True
                    binding = change.get("bind_source_id")
                    if binding is not None and (not isinstance(binding, str) or not binding):
                        raise ValidationError("关联来源编号无效。")
                    multiple = "bind_source_ids" in change
                    if multiple:
                        ids = change["bind_source_ids"]
                        if (binding is not None or not before or not isinstance(ids, list) or not 1 <= len(ids) <= 500
                                or any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids)):
                            raise ValidationError("请勾选不重复的来源版本。")
                        bindings = ids
                    else:
                        bindings = [binding] if binding else []
                    prepared.append((pid, before, overrides, active, bindings, start_month, end_month))
                if conflicts:
                    raise ConflictError(conflicts)
                pending_bindings, pending_groups = {}, {}
                source_data = self._read_source_sales()
                incoming = {p["id"]: p for p in source_data["products"]}
                for (pid, before, overrides, _, bindings, _, _), change in zip(prepared, body["changes"]):
                    if not bindings:
                        continue
                    if before:
                        prior = self._catalog_product(before)
                        for field in ("brand", "model", "version"):
                            overrides.setdefault(field, prior[field])
                    for binding in bindings:
                        if binding == pid or binding not in incoming:
                            raise ValidationError("请选择本次销量来源中另一条有效来源记录。")
                        if binding in aliases or binding in aliases.values() or binding in pending_bindings or binding in seen or pid in pending_bindings:
                            raise ValidationError("来源已关联或本次请求存在交叉关联，请逐条核对。")
                        if self._source_has_history(binding):
                            raise ValidationError("该来源已填写计划或入库记录，不能关联；请先核对，系统不会自动迁移数量。")
                        if before:
                            from .demand import model_key as demand_model_key
                            bound_item = incoming[binding]
                            bound_key = demand_model_key(bound_item["brand"], product_display_model(bound_item))
                            target_key = demand_model_key(overrides.get("brand", prior["brand"]),
                                                          product_display_model({**prior, **overrides}))
                            if (bound_key != target_key
                                    and self.db.execute("SELECT 1 FROM demand_plans WHERE model_key=? LIMIT 1", (bound_key,)).fetchone()
                                    and not any(item["id"] != binding
                                                and demand_model_key(item["brand"], product_display_model(item)) == bound_key
                                                for item in before_catalog)):
                                raise ValidationError("该来源已有要货计划，不能关联；请先核对，系统不会自动迁移数量。")
                        pending_bindings[binding] = pid
                    if "bind_source_ids" in change:
                        ids = set(bindings) | {k for k, v in aliases.items() if v == pid}
                        if pid in incoming:
                            ids.add(pid)
                        identity = model_years.model_key(prior["brand"], product_display_model(prior))
                        selected_sources = [incoming[i] for i in ids if i in incoming]
                        names = {p.get("generation") for p in selected_sources}
                        if (len(names) != 1 or not all(names)
                                or any(model_years.model_key(p["brand"], product_display_model(p)) != identity
                                       for p in selected_sources)):
                            raise ValidationError("仅可关联同品牌、同车型、同年款的来源版本。")
                        overrides["combined_source_ids"] = sorted(ids)
                        pending_groups[pid] = ids
                combined_aliases = {**aliases, **pending_bindings}
                self._remap_sales(source_data, combined_aliases, pending_groups)
                self._validate_model_aliases(source_data, combined_aliases)
                saved_ids, changed = [], False
                for pid, before, overrides, active, bindings, start_month, end_month in prepared:
                    encoded = json.dumps(overrides, ensure_ascii=False, sort_keys=True)
                    if before is None:
                        self.db.execute("INSERT INTO product_catalog(id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month,end_month) VALUES (?,?,?,?,?,?,?,?,?,?)", (pid, "{}", encoded, int(active), 0, 1, current, current, start_month, end_month))
                        changed = True
                    elif overrides != json.loads(before["overrides_json"]) or active != bool(before["active"]) or (start_month, end_month) != (before["start_month"], before["end_month"]):
                        self.db.execute("UPDATE product_catalog SET overrides_json=?,active=?,start_month=?,end_month=?,revision=revision+1,updated_at=? WHERE id=?", (encoded, int(active), start_month, end_month, current, pid))
                        changed = True
                    if bindings:
                        for binding in bindings:
                            if binding in incoming:
                                encoded_binding = json.dumps(incoming[binding], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                                self.db.execute(
                                    "INSERT OR IGNORE INTO product_catalog(id,source_json,overrides_json,active,source_present,revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                                    (binding, encoded_binding, "{}", 1, 1, 1, current, current))
                        self.db.executemany("INSERT INTO source_aliases VALUES (?,?,?,?)",
                                            [(binding, pid, current, owner) for binding in bindings])
                        primary = pid if pid in incoming else bindings[-1]
                        encoded_source = json.dumps(incoming[primary], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                        self.db.execute("UPDATE product_catalog SET source_json=?,source_present=1,revision=revision+1,updated_at=? WHERE id=?", (encoded_source, current, pid))
                        changed = True
                    saved_ids.append(pid)
                self._validate_model_plan_catalog(saved_ids)
                changed = self._ensure_catalog_fields() or changed
                self._check_model_catalog(model_baseline)
                if changed:
                    after_catalog = self._catalog_items()
                    from .demand import rename_models
                    from .reconcile_baseline import remap_renamed_targets
                    op_id = uuid.uuid4().hex
                    rename_models(self, before_catalog, after_catalog, owner, current, op_id)
                    remap_renamed_targets(self.db, before_projected, self._projected_products(), owner, current)
                    self._record_catalog(owner, reason, operation_id=op_id)
                saved = [p for p in self._catalog_items() if p["id"] in saved_ids]
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            return {"ok": True, "items": saved, "saved_count": len(saved)}

    def _delete_model(self, group, owner, *, operation_id):
        from .model_delete import delete_model
        return delete_model(self, group, owner, operation_id=operation_id)

    def _record_sales_version(self, data):
        previous = self.db.execute("SELECT digest FROM sales_versions ORDER BY id DESC LIMIT 1").fetchone()
        # Only skip encoding option tables that still belong to this publication.
        # Include the filtered view, so retiring a model invalidates the digest too.
        sheets = data.get("option_mix_sheets")
        signature = None
        if sheets and self._sales_cache and self._sales_cache[2]:
            key, _, published = self._sales_cache
            if all(published.get(name) is sheet for name, sheet in sheets.items()):
                view = {**data, "option_mix_sheets": sorted(sheets)}
                signature = (key, json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
                if previous and self._version_cache == (signature, previous["digest"]):
                    return
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        if not previous or previous["digest"] != digest:
            self.db.execute("INSERT INTO sales_versions(digest,recorded_at,payload) VALUES (?,?,?)", (digest, stamp(self.clock()), encoded))
        self._version_cache = (signature, digest)

    def record_sales(self):
        with self.lock:
            data = self._read_source_sales()
            self._sync_catalog(data)
            self._record_sales_version(data)
            return self._catalog_sales(data)

    def state(self):
        from . import committee
        from . import demand
        from .receipt_actuals import receipt_indexes

        with self.lock:
            self.ensure_daily_snapshots()
            committee_base = committee.revision(self)
            data = self.record_sales()
            updated_base = committee.revision(self)
            if updated_base != committee_base:
                # The catalog may have just been synced. Capture the baseline before
                # reading the projected catalog again, including member plan rows.
                committee_base = updated_base
                data = self._catalog_sales(self._read_source_sales())
            settings = self.settings()
            current = self.clock().astimezone(TZ)
            month = current.strftime("%Y-%m")
            end = horizon(month, settings["bridge_m6"])
            visible_ids = {p["id"] for p in data["products"]}
            plans = self.view_plans(data)
            model_receipts, version_receipts = receipt_indexes(self, data)
            # A source without version rows still has a valid model-level observation.
            model_only = {model_years.model_key(m["brand"], m["model"]): m["generation"]
                          for m in data["lock_models"] if not m["versions"]}
            for p in data["products"] + data.get("generation_members", {}).get("products", []):
                if is_model_plan(p):
                    source = model_only.get(model_years.model_key(p["brand"], p["model"]))
                    if source and not p.get("summary_generation"):
                        p["model_lock_generation"] = source
                elif p.get("source_backed") and self._source_has_history(p["id"]):
                    p["source_reserved"] = True
            data.update({
                **demand.state(self),
                "receipt_actuals": list(model_receipts.values()),
                "version_receipt_actuals": [{**record, "product_id": pid, "month": period}
                                           for (pid, period), record in version_receipts.items()],
                "plans": plans,
                "receipts": [_receipt_record(row) for row in self.db.execute("SELECT * FROM receipts ORDER BY product_id,month,source,batch") if row["product_id"] in visible_ids],
                "settings": settings, "now": stamp(current), "current_month": month, "plan_end": end,
                "months": month_range(month, end),
                "history_months": [month_add(month, offset) for offset in (-3, -2, -1)],
                "snapshot_summary": self.snapshot_summary(),
                "committee": committee.state(self, month, committee_base, committee.plan_months(month, end, data, plans), data),
            })
            return data

    def _plan_month_applies(self, product, month, current_month):
        if (not product.get("start_month") or month >= product["start_month"]) and (
                not product.get("end_month") or month <= product["end_month"]):
            return True
        return month < current_month and self.db.execute(
            "SELECT 1 FROM plans WHERE product_id=? AND month=? AND (sop IS NOT NULL OR forecast IS NOT NULL)",
            (product["id"], month),
        ).fetchone() is not None

    def _changes(self, body, entity, products=None, allow_empty=False, *, correcting_receipts=False):
        if not isinstance(body, dict) or not isinstance(body.get("changes"), list) or not (0 if allow_empty else 1) <= len(body["changes"]) <= 20000:
            raise ValidationError("请提供 1 至 20000 条变更。")
        owner = text_field(body.get("owner"), "负责人", 100)
        if not owner:
            raise ValidationError("请填写负责人。")
        reason = text_field(body.get("reason"), "变更原因")
        notes = text_field(body.get("notes"), "备注", 5000)
        if products is None:
            sales = self.read_sales()
            products = {str(p["id"]): p for p in sales["products"] + sales.get("generation_members", {}).get("products", [])}
        seen = set()
        result = []
        confirmed_cells = None
        for change in body["changes"]:
            if not isinstance(change, dict):
                raise ValidationError("变更格式无效。")
            pid = change.get("product_id")
            if not isinstance(pid, str) or pid not in products:
                raise ValidationError("存在无法识别的产品。")
            if products[pid].get("read_only"):
                raise ValidationError("汇总代际为单代际自动相加，只读；请切换单代际后维护。")
            month = validate_month(change.get("month"))
            if entity == "plan":
                current_month = self.clock().astimezone(TZ).strftime("%Y-%m")
                product = products[pid]
                if not product.get("active", True) and month >= current_month:
                    raise ValidationError("已停用产品不能维护当前或未来计划，请先启用产品。")
                if not self._plan_month_applies(product, month, current_month):
                    historical_correction = correcting_receipts and month < current_month
                    if historical_correction and confirmed_cells is None:
                        from .receipt_actuals import confirmed_plan_cells
                        confirmed_cells = confirmed_plan_cells(self, self._catalog_sales(self._read_source_sales()))
                    if not historical_correction or (pid, month) not in confirmed_cells:
                        raise ValidationError("该月份不在产品计划起止范围内。")
            revision = change.get("revision", 0)
            if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
                raise ValidationError("版本号必须为非负整数。")
            row = {"product_id": pid, "month": month, "owner": owner, "revision": revision}
            if entity == "plan":
                if "forecast" not in change or "sop" not in change:
                    raise ValidationError("计划变更需同时提供 forecast 和 sop，未填写使用 null。")
                row.update(forecast=quantity(change["forecast"]), sop=quantity(change["sop"]),
                           reason=text_field(change.get("reason", reason), "变更原因"),
                           notes=text_field(change.get("notes", notes), "备注", 5000))
                key = (pid, month)
            else:
                source = change.get("source", "")
                status = receipt_status(change.get("status", "settled"))
                if source not in ("", "SP", "IoC") or status not in ("settled", "pending"):
                    raise ValidationError("实际入库来源或结算状态不正确。")
                batch = text_field(change.get("batch", ""), "批次", 100)
                row.update(quantity=quantity(change.get("quantity"), False), source=source, status=status, batch=batch)
                key = (pid, month)
            if key in seen:
                raise ValidationError("同一次保存包含重复记录。")
            seen.add(key)
            result.append((key, row))
        return result, owner, reason, notes

    def save_plans(self, body):
        return self._save(body, "plan")

    def save_grid_batch(self, body, *, can_manage_models=True):
        from .grid import save_grid_batch
        return save_grid_batch(self, body, can_manage_models=can_manage_models)

    def _validate_model_plan_catalog(self, changed_ids=None):
        """Check touched totals against the whole catalog, including inactive rows."""
        changed = None if changed_ids is None else set(changed_ids)
        if changed is not None and not changed:
            return
        seen = {}
        for product in self._catalog_items():
            if not is_model_plan(product):
                continue
            touched = changed is None or product["id"] in changed
            model = product_display_model(product)
            summary = product.get("summary_generation", "")
            if touched and not summary and not re.search(r"20\d{2}款", model):
                raise ValidationError("车型总量请保留车型年款，例如 M5 2026款。")
            brand = normalize_generation(product["brand"])
            key = summary, brand, model
            # Untouched legacy duplicates must not block a different model's write.
            if key in seen and (touched or seen[key]):
                raise ValidationError(f"{brand} {model} 只能保留一条车型总量，请维护已有记录。")
            seen[key] = touched

    def _merge_workbook_catalog(self, changes, choice, current_stamp):
        """Merge explicit label edits by trusted product ID within the caller's transaction."""
        updated, seen, conflicts = set(), set(), []
        before_catalog = self._catalog_items()
        before_projected = self._projected_products()
        aliases = self.source_aliases()
        allowed = {"id", "baseline", "brand", "model", "version"}
        for change in changes:
            if isinstance(change, dict) and "active" in change:
                raise ValidationError("请通过右上角「车型设置」停用或启用车型和版本。")
            if not isinstance(change, dict) or set(change) - allowed:
                raise ValidationError("表格车型版本变更格式无效。")
            pid, baseline = change.get("id"), change.get("baseline")
            if not isinstance(pid, str) or not pid or pid in seen or not isinstance(baseline, dict):
                raise ValidationError("表格车型版本编号或基准无效，或同一版本重复出现。")
            seen.add(pid)
            row = self.db.execute("SELECT * FROM product_catalog WHERE id=?", (pid,)).fetchone()
            if row is None or pid in aliases:
                raise ValidationError("表格中的版本已合并或不在当前目录，请重新导出后修改。")
            prior = self._catalog_product(row)
            if prior.get("summary_generation") and any(field in change and change[field] != prior.get(field)
                    for field in ("brand", "model", "version")):
                raise ValidationError("汇总车型名称和状态由共享规则维护，当前行仅维护计划数量。")
            overrides = json.loads(row["overrides_json"])
            fields = [field for field in ("brand", "model", "version") if field in change]
            if not fields:
                raise ValidationError("车型版本变更未提供修改内容。")
            for field in fields:
                if field not in baseline:
                    raise ValidationError("车型版本变更缺少原始字段基准，请重新导出。")
                original, requested, database = baseline[field], change[field], prior.get(field)
                label = {"brand": "品牌", "model": "车型", "version": "版本名称"}[field]
                original = text_field(original, label + "基准", 200)
                requested = text_field(requested, label, 200)
                if field == "version":
                    original, requested = display_version(original, ""), display_version(requested, "")
                    if is_model_plan(prior) and requested != MODEL_PLAN_LABEL:
                        raise ValidationError("车型总量行无需填写版本，请保留车型总量标识。")
                elif field == "model":
                    original = catalog_model_input(original, prior)
                    requested = catalog_model_input(requested, prior)
                    database = catalog_model_input(database, prior)
                    if is_model_plan(prior) and not prior.get("summary_generation") and not re.search(r"20\d{2}款", requested):
                        raise ValidationError("车型总量请保留车型年款，例如 M5 2026款。")
                if not original or not requested:
                    raise ValidationError(f"请完整填写{label}。")
                if requested == original or requested == database:
                    continue
                if database != original:
                    conflict = {"kind": "catalog", "product_id": pid, "field": field,
                                "baseline": original, "workbook": requested, "database": database,
                                **{key: prior.get(key, "") for key in ("brand", "model", "version")}}
                    conflicts.append(conflict)
                    if choice != "workbook":
                        continue
                overrides[field] = requested
            if overrides != json.loads(row["overrides_json"]):
                self.db.execute("""UPDATE product_catalog SET overrides_json=?,
                    revision=revision+1,updated_at=? WHERE id=?""",
                    (json.dumps(overrides, ensure_ascii=False, sort_keys=True), current_stamp, pid))
                updated.add(pid)
        if conflicts and choice is None:
            raise ConflictError(conflicts)
        self._validate_model_plan_catalog(updated)
        if updated:
            after_catalog = self._catalog_items()
            from .demand import rename_models
            from .reconcile_baseline import remap_renamed_targets
            op_id = uuid.uuid4().hex
            rename_models(self, before_catalog, after_catalog, "车型维护", current_stamp, op_id)
            remap_renamed_targets(self.db, before_projected, self._projected_products(), "车型维护", current_stamp)
        return updated

    def import_workbook_plans(self, body, *, before_commit=None, can_manage_models=True):
        from .plan_import import import_workbook_plans
        return import_workbook_plans(self, body, before_commit=before_commit, can_manage_models=can_manage_models)

    def save_receipts(self, body):
        if isinstance(body, dict) and body.get("scope") == "model":
            from .receipt_actuals import save_models
            return save_models(self, body)
        return self._save(body, "receipt")

    def _save(self, body, entity):
        with self.lock:
            # Seal elapsed cutoffs before accepting any new mutations.
            self.ensure_daily_snapshots()
            changes, owner, reason, notes = self._changes(body, entity)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                saved = self._apply_changes(changes, entity, owner, reason, notes, operation_id=uuid.uuid4().hex)
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            return {"ok": True, "items": saved, "saved_count": len(saved)}

    def _apply_changes(self, changes, entity, owner, reason, notes, *, operation_id, historical_receipt_correction=None):
        """Write validated rows inside the caller's transaction, with normal audit events."""
        table = "plans" if entity == "plan" else "shipments"  # Existing physical ledger.
        prepared, conflicts = [], []
        for key, row in changes:
            previous = self.db.execute(f"SELECT * FROM {table} WHERE product_id=? AND month=?", key).fetchone()
            before = dict(previous) if previous else None
            if row["revision"] != (before["revision"] if before else 0):
                conflicts.append({"product_id": row["product_id"], "month": row["month"], "current": before})
            prepared.append((key, row, before))
        if conflicts:
            raise ConflictError(conflicts)
        recorded_at, saved = stamp(self.clock()), []
        current_month = recorded_at[:7]
        if historical_receipt_correction is not None and historical_receipt_correction != current_month:
            raise ValidationError("月份已切换，请刷新后重新核对实际入库量。")
        for key, row, before in prepared:
            if entity == "plan":
                row["actual_receipt"] = before.get("actual_receipt") if before else None
            elif before and not row["source"]:
                row["source"] = before["source"]
            if entity == "plan" and row["month"] < current_month:
                previous_sop = before["sop"] if before else None
                if row["sop"] != previous_sop:
                    if historical_receipt_correction is None:
                        raise ValidationError(f"{row['month']} 已是历史月份，SOP 计划量不可修改。")
                    if row["sop"] is None:
                        raise ValidationError(f"{row['month']} 请填写实际入库量，无入库时填 0。")
                if historical_receipt_correction and row["sop"] is not None:
                    row["actual_receipt"] = row["sop"]
                    row["reason"] = "按实际入库量修正"
            row["revision"] += 1
            row["updated_at"] = recorded_at
            columns = list(row)
            self.db.execute(f"INSERT OR REPLACE INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", [row[column] for column in columns])
            self.db.execute("""INSERT INTO events(entity,action,product_id,month,entity_key,before_json,after_json,owner,reason,notes,recorded_at,operation_id)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (
                "shipment" if entity == "receipt" else entity, "update" if before else "create", row["product_id"], row["month"], json.dumps(key),
                json.dumps(before, ensure_ascii=False) if before else None,
                json.dumps(row, ensure_ascii=False), owner, row.get("reason", reason), row.get("notes", notes), recorded_at, operation_id))
            saved.append(row)
        if entity == "plan" and saved:
            # Pin the catalogs even when multiple saves have the same timestamp.
            # A catalog created later in this batch takes precedence on replay.
            self.db.execute("""INSERT INTO plan_save_versions
                SELECT ?, (SELECT MAX(id) FROM catalog_versions),
                          (SELECT MAX(id) FROM generation_rules_versions),
                          (SELECT MAX(id) FROM settings_versions)""", (operation_id,))
        return saved

    def data_revision(self):
        with self.lock:
            return ":".join(str(self.db.execute(f"SELECT COALESCE(MAX(id),0) FROM {table}").fetchone()[0])
                            for table in ("events", "catalog_versions", "settings_versions", "committee_decisions",
                                          "committee_meeting_dates", "plan_corrections", "committee_deletions"))

    def history(self, product_id=None, month=None, entity=None):
        sql, args = "SELECT * FROM business_events WHERE 1=1", []
        if product_id:
            sql += " AND product_id=?"
            args.append(product_id)
        if month:
            sql += " AND month=?"
            args.append(validate_month(month))
        if entity:
            sql += " AND entity=?"
            args.append("receipt" if entity == "shipment" else entity)
        sql += " ORDER BY id DESC LIMIT 2000"
        with self.lock:
            records = []
            for row in self.db.execute(sql, args):
                item = dict(row)
                item["before"] = json.loads(item.pop("before_json")) if item["before_json"] else None
                item.pop("before_json", None)
                item["after"] = json.loads(item.pop("after_json"))
                item["entity_key"] = json.loads(item["entity_key"])
                records.append(item)
            return {"items": records}

    def _snapshot(self, cutoff, business_date, kind, label, auto_key=None, inclusive=False):
        cutoff_text = stamp(cutoff)
        operator = "<=" if inclusive else "<"
        # Only the last value of each key survives replay. Keep first-seen key order.
        rows = self.db.execute(f"""WITH latest AS (
            SELECT MAX(id) AS last_id, MIN(id) AS first_id FROM business_events
            WHERE recorded_at {operator} ? GROUP BY entity, entity_key)
            SELECT e.id,e.entity,e.entity_key,e.action,e.after_json FROM latest
            JOIN business_events e ON e.id=latest.last_id ORDER BY latest.first_id""", (cutoff_text,))
        last_event_id = None
        state = {"plan": {}, "receipt": {}, "demand": {}}
        for row in rows:
            last_event_id = max(last_event_id or 0, row["id"])
            if row["action"] != "delete":
                state[row["entity"]][row["entity_key"]] = json.loads(row["after_json"])
        sales = self.db.execute(f"SELECT * FROM sales_versions WHERE recorded_at {operator} ? ORDER BY recorded_at DESC,id DESC LIMIT 1", (cutoff_text,)).fetchone()
        payload = json.loads(sales["payload"]) if sales else {"products": [], "sales": [], "meta": {}, "sources": []}
        payload.pop("option_mix_sheets", None)
        catalog = self.db.execute(f"SELECT id,payload FROM catalog_versions WHERE recorded_at {operator} ? ORDER BY recorded_at DESC,id DESC LIMIT 1", (cutoff_text,)).fetchone()
        if catalog:
            catalog_products = json.loads(catalog["payload"])
            aliases = {sid: p["id"] for p in catalog_products for sid in p.get("source_ids", []) if sid != p["id"]}
            # Remap while the original source IDs/generations are still
            # available, before replacing them with the frozen catalog view.
            payload = self._remap_sales(payload, aliases)
            payload["products"] = catalog_products
        settings_row = self.db.execute(f"SELECT payload FROM settings_versions WHERE recorded_at {operator} ? ORDER BY recorded_at DESC,id DESC LIMIT 1", (cutoff_text,)).fetchone()
        settings = json.loads(settings_row["payload"]) if settings_row else {"bridge_m6": True, "zero_week_anchor": "month_week_majority"}
        snap_month = business_date.strftime("%Y-%m")
        payload.update({"plans": list(state["plan"].values()), "receipts": list(state["receipt"].values()),
                        "demand_plans": list(state["demand"].values()), "settings": settings})
        rule_version = self.db.execute(f"SELECT signature,payload FROM generation_rules_versions WHERE recorded_at {operator} ? ORDER BY recorded_at DESC,id DESC LIMIT 1", (cutoff_text,)).fetchone()
        if rule_version:
            frozen_groups = json.loads(rule_version["payload"])
            freeze_summary_plans(payload, frozen_groups)
            payload["generation_rules"] = {"signature": rule_version["signature"], "groups": frozen_groups}
        payload["meta"] = {**payload.get("meta", {}), "snapshot_cutoff_at": cutoff_text,
                           "history_event_id": last_event_id,
                           "sales_version_id": sales["id"] if sales else None,
                           "catalog_version_id": catalog["id"] if catalog else None,
                           "months": month_range(snap_month, horizon(snap_month, settings["bridge_m6"])),
                           "sales_available_at_cutoff": sales is not None}
        created = stamp(self.clock())
        cursor = self.db.execute("INSERT INTO snapshots(business_date,cutoff_at,created_at,kind,label,plan_count,payload,auto_key) VALUES (?,?,?,?,?,?,?,?)", (
            business_date.isoformat(), cutoff_text, created, kind, label, len(payload["plans"]), json.dumps(payload, ensure_ascii=False), auto_key))
        return self.get_snapshot(cursor.lastrowid)

    def ensure_daily_snapshots(self):
        with self.lock:
            current = self.clock().astimezone(TZ)
            started = datetime.fromisoformat(self.settings()["service_started_at"])
            cutoff = datetime.combine(started.date() + timedelta(days=1), time.min, TZ)
            # Only real elapsed cutoffs since installation; audit events provide historical truth.
            while cutoff <= current:
                key = stamp(cutoff)
                if not self.db.execute("SELECT 1 FROM snapshots WHERE auto_key=?", (key,)).fetchone():
                    business_date = cutoff.date() - timedelta(days=1)
                    kind = "sunday" if business_date.weekday() == 6 else "daily"
                    self._snapshot(cutoff, business_date, kind, f"{business_date.isoformat()} 24:00", key)
                cutoff += timedelta(days=1)

    def manual_snapshot(self, label=""):
        with self.lock:
            self.ensure_daily_snapshots()
            self.record_sales()
            current = self.clock().astimezone(TZ)
            # Manual snapshots include all completed writes up to the actual capture time.
            return {"ok": True, **self._snapshot(current, current.date(), "manual", text_field(label, "快照名称", 200) or "手动快照", inclusive=True)}

    def committee_decisions(self):
        from .committee import list_decisions

        with self.lock:
            return list_decisions(self)

    def get_committee_decision(self, decision_id):
        from .committee import get_decision

        with self.lock:
            return get_decision(self, decision_id)

    def snapshots(self):
        with self.lock:
            self.ensure_daily_snapshots()
            items = [dict(row) for row in self.db.execute("""SELECT id,business_date,cutoff_at,created_at,kind,label,plan_count
                                                             FROM snapshots ORDER BY cutoff_at DESC,id DESC""")]
            dated_plans.annotate(self, items)
            return {"items": items}

    def snapshot_summary(self):
        items = self.snapshots()["items"]
        return {"total": len(items), "sunday_count": sum(i["kind"] == "sunday" for i in items),
                "latest": items[0] if items else None, "service_started_at": self.settings()["service_started_at"]}

    def get_snapshot(self, snapshot_id):
        try:
            snapshot_id = int(snapshot_id)
        except (TypeError, ValueError):
            raise ValidationError("快照编号无效。")
        with self.lock:
            row = self.db.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
            if not row:
                raise ValidationError("快照不存在。")
            item = dict(row)
            payload = json.loads(item.pop("payload"))
            if "shipments" in payload:
                payload["receipts"] = payload.pop("shipments")
            if "receipts" in payload:
                payload["receipts"] = [_receipt_record(r) for r in payload["receipts"]]
            dated_plans.project(self.db, item, payload)
            item.pop("auto_key", None)
            return {"snapshot": item, **payload}

    def compare(self, left, right):
        a, b = self.get_snapshot(left), self.get_snapshot(right)
        return compare_plans(a, b)

    @staticmethod
    def _validate_sunday(value):
        try:
            anchor = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValidationError("0 周锚点必须为 YYYY-MM-DD 的周日日期。")
        if anchor.weekday() != 6:
            raise ValidationError("0 周锚点必须为周日。")
        return anchor

    def _matching_products(self, months, brand, model, product_id=""):
        from .committee import _model_key, batch_key, decision_brand, model_aliases
        from .receipt_actuals import actuals, applies

        sales = self.read_sales()
        existing = {(pid, month) for pid, month in self.db.execute("""
            SELECT product_id, month FROM plans WHERE month BETWEEN ? AND ? AND (forecast IS NOT NULL OR sop IS NOT NULL)
            UNION SELECT product_id, month FROM receipts WHERE month BETWEEN ? AND ?
        """, (months[0], months[-1], months[0], months[-1]))}
        selection = sales["products"]
        member_products = sales.get("generation_members", {}).get("products", [])
        catalog = {p["id"]: _model_key(p) for p in selection + member_products if not p.get("read_only")}
        if product_id:
            chosen = next((p for p in selection + member_products if p["id"] == product_id), None)
            if not chosen or (brand and brand != chosen["brand"]) or (model and model != chosen["model"]):
                raise ValidationError("没有符合筛选条件的车型。")
            brand, model = chosen["brand"], chosen["model"]
            if chosen.get("parent_generation"):
                selection = member_products
        if model and not any(p.get("model") == model for p in selection):
            selection = member_products
        selection = [p for p in selection if (not brand or p.get("brand") == brand)
                     and (not model or p.get("model") == model)]
        amounts = actuals(self, sales, months[0] if len(months) == 1 else None)
        # A model entered after its lifecycle began can still have earlier confirmed history.
        batches = defaultdict(list)
        for period, level, number, scope, brands, model_keys, key, month in self.db.execute("""
            SELECT d.period,d.level,d.meeting_no,d.scope,d.brands,d.model_keys,a.model_key,a.month
            FROM valid_committee_amounts a JOIN committee_decisions d ON d.id=a.decision_id
            WHERE d.operation_id LIKE 'history:%' AND a.month BETWEEN ? AND ?""", (months[0], months[-1])):
            batches[batch_key(period, level, number, decision_brand(level, scope, brands, model_keys))].append((key, month))
        backfilled = set()
        for cells in batches.values():
            aliases = model_aliases((k for k, _ in cells), catalog.values())
            backfilled.update((aliases.get(k, k), month) for k, month in cells)
        products = {month: [p for p in selection if applies(p, month) or (p["id"], month) in existing
                            or (_model_key(p), month) in amounts or (_model_key(p), month) in backfilled]
                    for month in months}
        return products, amounts, catalog

    def _matching_zero(self, month, configured):
        if configured == "month_week_majority":
            return week_zero_for_month(month)
        if configured == "previous_sunday":
            return sunday_before(month)
        return self._validate_sunday(configured)

    @staticmethod
    def _matching_result(month, products, zero, amounts, history, now):
        from .committee import _model_key, matching_plans
        from .receipt_actuals import combined

        keys = sorted({_model_key(p) for p in products})
        receipts = {key: amounts.get((key, month)) for key in keys}
        actual_record = combined(receipts.values())
        actual = actual_record["quantity"]
        current_month = now.astimezone(TZ).strftime("%Y-%m")
        actual_status = ("missing" if actual is None else "pending" if actual_record["status"] == "pending"
                         else "in_progress" if month >= current_month else "settled")
        days = [(week, zero - timedelta(weeks=week)) for week in range(13, -1, -1)]
        rows = []
        for week, day in days:
            cutoff = cutoff_for(day)
            plans, decision_ids, status = matching_plans(history, stamp(cutoff), month, keys)
            plan = sum(plans.values()) if plans is not None else None
            match = None
            if plans is not None:
                if actual_status != "settled":
                    status = actual_status
                elif len(keys) == 1:
                    match = _model_match(plan, actual)
                    if match is None:
                        status = "undefined_zero"
                else:
                    # Monthly receipt weights are constant across all 14 weekly contributions.
                    match = _receipt_weighted_score(
                        (_model_match(plans[key], receipts[key]["quantity"]), receipts[key]["quantity"])
                        for key in keys)
                    if match is None:
                        status = "zero_weight"
            rows.append({"week": week, "business_date": day.isoformat(), "cutoff_at": stamp(cutoff),
                         "snapshot_id": None, "decision_ids": decision_ids, "plan": plan, "actual": actual,
                         "match": match, "weight": WEIGHTS[week],
                         "contribution": match * WEIGHTS[week] if match is not None else None, "status": status})
        complete = sum(r["plan"] is not None for r in rows)
        scored = sum(r["status"] == "complete" for r in rows)
        official = scored == 14 and actual_status == "settled"
        return {"month": month, "zero_week": zero.isoformat(), "actual": actual, "actual_status": actual_status,
                "actual_source": actual_record["source"],
                "complete_weeks": complete, "scored_weeks": scored,
                "score": sum(r["contribution"] for r in rows) if official else None,
                "status": "official" if official else "incomplete", "rows": rows,
                "product_count": len(products), "weight_total": sum(WEIGHTS.values()),
                "formula": ("min(actual, committee_plan) / max(actual, committee_plan) * 100" if len(keys) == 1
                            else "sum(model_match_percent * model_actual) / sum(model_actual)"),
                "official": official}

    def matching(self, month, brand="", model="", product_id="", zero_week_date=""):
        from .committee import matching_history

        validate_month(month)
        with self.lock:
            products, amounts, catalog = self._matching_products([month], brand, model, product_id)
            if not products[month]:
                raise ValidationError("没有符合筛选条件的产品。")
            configured = zero_week_date or self.settings().get("zero_week_anchor", "month_week_majority")
            zero = self._matching_zero(month, configured)
            now = self.clock()
            cutoffs = [cutoff_for(zero - timedelta(weeks=week)) for week in range(13, -1, -1)]
            history, decisions = matching_history(self, products, [stamp(t) for t in cutoffs if t <= now], catalog)
            result = self._matching_result(month, products[month], zero, amounts, history, now)
            return {**result, "decisions": decisions}

    def annual_matching(self, year, brand="", model=""):
        """Use one ledger read and one committee timeline for all models and months."""
        from .committee import _model_key, matching_history

        if not isinstance(year, str) or not re.fullmatch(r"(?:19|20|21)[0-9]{2}", year):
            raise ValidationError("年份必须是 1900 至 2199 的四位年份。")
        months = [f"{year}-{m:02d}" for m in range(1, 13)]
        with self.lock:
            products, amounts, catalog = self._matching_products(months, brand, model)
            anchor = self.settings().get("zero_week_anchor", "month_week_majority")
            zeros = [self._matching_zero(month, anchor) for month in months]
            # Display through the week containing Dec 31, even if its Sunday is in January.
            january = sunday_before(months[0]) if anchor == "previous_sunday" else week_zero_for_month(months[0])
            start = january - timedelta(weeks=13)
            year_end = date(int(year), 12, 31)
            last_sunday = year_end + timedelta(days=6 - year_end.weekday())
            days = [start + timedelta(days=d) for d in range(0, (last_sunday - start).days + 1, 7)]

            # A fixed scoring anchor may fall outside the display calendar.
            scoring_days = {zero - timedelta(weeks=w) for zero in zeros for w in range(14)}
            timeline = sorted(scoring_days.union(days))
            now = self.clock()
            cutoffs = [stamp(t) for t in map(cutoff_for, timeline) if t <= now]
            history, decisions = matching_history(self, products, cutoffs, catalog)

        # The set of applicable models and their receipt weights can change each month.
        groups = defaultdict(lambda: defaultdict(list))
        for month, items in products.items():
            for p in items:
                groups["model", p["brand"], p["model"]][month].append(p)
                groups["brand", p["brand"], ""][month].append(p)
                groups["total", "", ""][month].append(p)

        def row_order(key):
            kind, name, label = key
            return kind == "total", brand_order_key(name), kind == "brand", label

        rows = []
        for kind, name, label in sorted(groups, key=row_order):
            selected = groups[kind, name, label]
            scores, statuses, actuals = [], [], []
            partial_actuals = {}
            for month, zero in zip(months, zeros):
                if month not in selected:
                    scores.append(None)
                    statuses.append("inactive")
                    actuals.append(None)
                    continue
                detail = self._matching_result(month, selected[month], zero, amounts, history, now)
                scores.append(detail["score"])
                actual = detail["actual"]
                # Receipt totals may be partial. Never pass them back into the scoring calculation.
                if kind != "model" and actual is None:
                    keys = {_model_key(p) for p in selected[month]}
                    known = [r["quantity"] for key in keys
                             if (r := amounts.get((key, month))) and r["quantity"] is not None]
                    if known:
                        actual = sum(known)
                        partial_actuals[month] = {"filled": len(known), "total": len(keys)}
                actuals.append(actual)
                statuses.append(next((r["status"] for r in reversed(detail["rows"])
                                      if r["status"] != "complete"), "official"))
            rows.append({"kind": kind, "brand": name, "model": label, "scores": scores,
                         "statuses": statuses, "actuals": actuals, "partial_actuals": partial_actuals,
                         "annual_score": _receipt_weighted_score(zip(scores, actuals))})

        # The timeline is already filtered and keyed by model. The weekly matrix can
        # show confirmed quantities even when the scoring scope is still incomplete.
        model_counts = [len({_model_key(p) for p in products[month]}) for month in months]
        weeks = []
        for day in days:
            latest = history.get(stamp(cutoff_for(day)), {})
            plans, confirmed_counts, decision_ids = [], [], []
            for month in months:
                cells = latest.get(month, {}).values()
                confirmed = [value for value, _ in cells if value is not None]
                plans.append(sum(confirmed) if confirmed else None)
                confirmed_counts.append(len(confirmed))
                decision_ids.append(sorted({did for value, did in cells if value is not None}))
            weeks.append({"business_date": day.isoformat(), "plans": plans,
                          "confirmed_counts": confirmed_counts, "decision_ids": decision_ids})
        return {"year": year, "months": months, "zero_weeks": [d.isoformat() for d in zeros],
                "rows": rows, "weeks": weeks, "model_counts": model_counts, "decisions": decisions}
