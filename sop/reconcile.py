"""Persistent, versioned reconciliation rounds on the SOP database."""
from __future__ import annotations

import base64
import binascii
from calendar import monthrange
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, timedelta
from hashlib import sha256
import json
import os
import re
from pathlib import Path
from uuid import UUID, uuid4

from .lock_progress import LockProgress
from .order_source import Report, resolve_files
from .paths import PLAN_WORKBOOK_NAME, project_path, source_directory
from .reconcile_alerts import DEFAULT_ALERT_THRESHOLDS, add_planning_alerts, forecast_gap, saved_alerts
from .reconcile_baseline import capture_baseline
from .reconcile_committee import add_plan_changes, latest_committee_plans
from .reconcile_engine import FORMULAS, LEGACY_INVENTORY, MAX_SAFE_INTEGER, METRICS, model_results, reconcile, validate_record
from .reconcile_forecast import frozen_forecasts, isolate_receipt_corrections, month_openings, opening_for
from .reconcile_observations import ObservationHistory, VERSIONED_METRICS
from .reconcile_weekly import live_baseline, record_months, seed_workspace
from .source_rules import normalize_generation
from .store import ConflictError, ValidationError, month_add, month_range, stamp, text_field as store_text_field, validate_month

MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_IMPORT_BYTES = 26 * 1024 * 1024
MAX_RECORDS = 10000
EXCLUDED_SHARED_WORKBOOKS = {PLAN_WORKBOOK_NAME.casefold(), "小订及首销数据整理.xlsx"}
SHEET_TYPES = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               ".xls": "application/vnd.ms-excel", ".csv": "text/csv; charset=utf-8"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
RECORD_FIELDS = {"target_id": ("关联车型", 160), "model": ("原文车型", 200), "variant": ("原文版本", 200),
                 "period": ("期间", 40), "granularity": ("时间粒度", 10), "metric": ("指标", 60),
                 "location": ("库区", 200), "batch": ("批次", 200), "scope": ("范围", 16)}
METRIC_ALIASES = {"inbound_forecast": "sop_plan", "closing_stock": "monthly_stock"}
RETIRED_METRICS = {"opening_stock": "期初库存", "transit": "在途车辆", "adjustments": "库存调整"}


def _active_rules(saved, *, manual=False):
    labels = {**METRICS, **{key: name for key, name in saved["metrics"].items()
                            if key not in METRIC_ALIASES and key not in RETIRED_METRICS}}
    formulas = {key: dict(rule) for key, rule in FORMULAS.items()
                if not manual or key == "supply_gap" or key in saved["formulas"]}
    for key, rule in saved["formulas"].items():
        if key == "expected_closing":
            continue
        if FORMULAS.get(key, {}).get("basis"):
            formulas[key]["label"] = rule["label"]
            if manual and rule.get("basis") == "pre_month_weekly":
                formulas[key]["basis"] = rule["basis"]
            continue
        keys = [term[1:] for term in rule["terms"]]
        mapped = [METRIC_ALIASES.get(k, k) for k in keys]
        # A retired operand has no current value. Two formerly distinct
        # operands can also collapse into one metric and double-count it.
        if any(k not in labels for k in mapped) or len(set(keys)) != len(set(mapped)):
            continue
        formulas[key] = {**rule, "terms": [term[0] + k for term, k in zip(rule["terms"], mapped)]}
    # A newly introduced standard label can already belong to a maintained
    # field or formula. Preserve the old key and all references to it.
    introduced = {labels[k] for k in labels.keys() - saved["metrics"].keys()}
    introduced.update(formulas[k]["label"] for k in formulas.keys() - saved["formulas"].keys())
    occupied = set(labels.values()) | {rule["label"] for rule in formulas.values()}
    existing = [(labels, k) for k in saved["metrics"] if k in labels]
    existing.extend((formulas[k], "label") for k in saved["formulas"] if k in formulas)
    for item, key in existing:
        name = item[key]
        if name not in introduced:
            continue
        index = 1
        while True:
            suffix = "（历史）" if index == 1 else f"（历史{index}）"
            replacement = name[:40 - len(suffix)] + suffix
            if replacement not in occupied:
                item[key] = replacement
                occupied.add(replacement)
                break
            index += 1
    rules = {"metrics": labels, "formulas": formulas}
    if not manual or "alert_thresholds" in saved:
        limits = saved.get("alert_thresholds", DEFAULT_ALERT_THRESHOLDS)
        rules["alert_thresholds"] = dict(limits) if manual else {"min_percent": limits["min_percent"]}
    return rules


def _validate_alert_thresholds(value):
    # Older clients can still submit all three fields, but only the rate is retained.
    if not isinstance(value, dict) or value.keys() not in ({"min_percent"}, {"min_percent", "min_units", "large_units"}):
        raise ValidationError("请填写业务预警偏差率。")
    if any(type(n) is not int or not 1 <= n <= MAX_SAFE_INTEGER for n in value.values()):
        raise ValidationError("提醒阈值须为安全范围内的正整数。")
    if value["min_percent"] > 100:
        raise ValidationError("偏差百分比须为 1 至 100。")
    if "large_units" in value and value["large_units"] < value["min_units"]:
        raise ValidationError("大额差异量不能小于起报量。")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_encode(value).encode("utf-8")).hexdigest()


def _saved_report(payload):
    """Apply current display scopes and labels using only the saved batch."""
    report = json.loads(payload)
    result = report.get("result", {})
    labels = {**METRICS, **report.get("metrics", {})}
    # Older batches also compared trims. Keep the captured model totals and
    # the other trim metrics, without recomputing anything from today's catalog.
    levels = {t["id"]: t.get("level") for t in report.get("targets", [])}
    version_keys = set()
    for group in result.get("groups", []):
        if levels.get(group.get("target_id")) == "version":
            group.pop("plan_change", None)
            version_keys.add(group["key"])
        progress = group.get("plan_difficulty")
        if progress and progress.get("plan_reason") == "缺少正式 SOP 计划":
            progress["plan_reason"] = "缺少 SOP 计划量"
    if result.get("issues"):
        def version_change(issue):
            change = issue.get("view") == "change" or issue.get("type") in ("plan_change_large", "plan_reversal")
            return change and issue.get("group_key") in version_keys

        result["issues"] = [issue for issue in saved_alerts(result["issues"], labels) if not version_change(issue)]
        if "stats" in result:
            result["stats"]["issue_count"] = len(result["issues"])
        for issue in result["issues"]:
            if issue.get("detail") and issue.get("type") in ("plan_change_large", "missing_data"):
                issue["detail"] = issue["detail"].replace("本次正式 SOP 计划", "取数时 SOP 计划量").replace(
                    "缺少正式 SOP 计划", "缺少 SOP 计划量")
    legacy = [i for i in result.get("issues", []) if i.get("type") == "missing_data" and i.get("detail")
              and (i.get("title") == "关键数据缺失" or
                   (i.get("view") == "forecast" and i.get("title", "").endswith(("的冻结值", "的资料日期晚于冻结时点"))))]
    if not legacy:
        return report
    groups = {g["key"]: g for g in result["groups"]}
    for issue in legacy:
        text = issue["detail"].rstrip("。").removeprefix("对账时")
        if issue.get("view") == "forecast":
            group = groups.get(issue.get("group_key"), {})
            opening = group.get("opening") or {}
            if text == "缺少月初快照":
                opening = {**opening, "reason": text}
            level = levels.get(group.get("target_id"))
            keys = issue.get("missing_metrics")
            if issue["title"].endswith("的资料日期晚于冻结时点"):
                # Late forecasts were excluded from missing_metrics, even in mixed alerts.
                keys = [k for k in ("demand_plan", "rep_forecast")
                        if k in (keys or []) or opening.get("missing", {}).get(k) == "晚于冻结时点"]
            if not keys and level:
                keys = ["rep_forecast"] if level == "version" else ["demand_plan", "rep_forecast"]
            gap = forecast_gap(opening, keys, labels) if opening and keys else None
            if gap:
                title, reason, missing = gap
                issue.update(title=title, detail=reason + "。", missing_metrics=missing)
                continue
        elif issue.get("view") == "difficulty" and "日量" in text and "锁单" not in text:
            text = labels["locked_orders"] + " · " + text
        issue["title"] = text
    return report


def text_field(value, label, max_length):
    text = store_text_field(value, label, max_length)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError(f"{label}包含无效字符。") from None
    return text


def _owner(body):
    value = text_field(body.get("owner"), "维护人", 100)
    if not value:
        raise ValidationError("请先填写维护人。")
    return value


class Reconciliation:
    def __init__(self, store, root):
        self.store, self.root = store, Path(root)
        self.db = store.db
        self.observations = ObservationHistory()
        self.lock_progress = LockProgress(store)
        with self.store.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS reconcile_rounds (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, start_month TEXT NOT NULL, end_month TEXT NOT NULL,
                    revision INTEGER NOT NULL, baseline_version INTEGER NOT NULL, baseline_at TEXT NOT NULL,
                    created_at TEXT NOT NULL, owner TEXT NOT NULL, snapshot_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS reconcile_baselines (
                    round_id TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL,
                    snapshot_id INTEGER, created_at TEXT NOT NULL, owner TEXT NOT NULL,
                    PRIMARY KEY(round_id, version)
                );
                CREATE TABLE IF NOT EXISTS reconcile_sources (
                    id TEXT PRIMARY KEY, round_id TEXT NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL,
                    created_at TEXT NOT NULL, as_of TEXT NOT NULL, owner TEXT NOT NULL, previous_id TEXT,
                    fingerprint TEXT NOT NULL, raw_text TEXT NOT NULL, content BLOB, media_type TEXT,
                    UNIQUE(round_id, fingerprint)
                );
                CREATE TABLE IF NOT EXISTS reconcile_records (
                    id TEXT PRIMARY KEY, round_id TEXT NOT NULL, source_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    payload TEXT NOT NULL, UNIQUE(source_id, fingerprint)
                );
                CREATE INDEX IF NOT EXISTS reconcile_records_round ON reconcile_records(round_id);
                CREATE TABLE IF NOT EXISTS reconcile_rules (round_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reconcile_weekly_results (
                    week_of TEXT PRIMARY KEY, created_at TEXT NOT NULL, months TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reconcile_weekly_archive (
                    id INTEGER PRIMARY KEY, week_of TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reconcile_monthly_results (
                    month TEXT PRIMARY KEY, status TEXT NOT NULL CHECK(status IN ('pending','final')),
                    created_at TEXT NOT NULL, finalized_at TEXT, finalized_by TEXT, payload TEXT
                );
                CREATE TABLE IF NOT EXISTS reconcile_manual_results (
                    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, owner TEXT NOT NULL,
                    created_at TEXT NOT NULL, months TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reconcile_audit (
                    round_id TEXT NOT NULL, revision INTEGER NOT NULL, action TEXT NOT NULL,
                    payload TEXT NOT NULL, created_at TEXT NOT NULL, owner TEXT NOT NULL,
                    PRIMARY KEY(round_id, revision)
                );
            """)

    @contextmanager
    def _transaction(self):
        with self.store.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def index(self):
        with self.store.lock:
            rounds = [dict(row) for row in self.db.execute("SELECT * FROM reconcile_rounds WHERE id!='workspace' ORDER BY created_at DESC, rowid DESC")]
            weekly = [{**dict(row), "months": json.loads(row["months"])} for row in self.db.execute(
                "SELECT week_of AS id,week_of,created_at,months FROM reconcile_weekly_results ORDER BY week_of DESC")]
            monthly = [dict(row) for row in self.db.execute(
                "SELECT month,status,created_at,finalized_at,finalized_by FROM reconcile_monthly_results ORDER BY month DESC")]
            manual = [{**dict(row), "months": json.loads(row["months"])} for row in self.db.execute(
                "SELECT id,name,owner,created_at,months FROM reconcile_manual_results ORDER BY created_at DESC,rowid DESC")]
            snapshots = [dict(row) for row in self.db.execute(
                "SELECT id,label,cutoff_at AS cutoff FROM snapshots ORDER BY cutoff_at DESC, id DESC")]
            defaults = self._rules("")
            today = stamp(self.store.clock())[:10]
            return {"rounds": rounds, "snapshots": snapshots, "current_month": today[:7], "current_date": today,
                    "weekly_results": weekly, "latest_weekly": weekly[0] if weekly else None, "monthly_results": monthly,
                    "manual_results": manual,
                    **defaults, "defaults_revision": _digest(defaults)}

    def _round(self, round_id, body=None):
        row = self.db.execute("SELECT * FROM reconcile_rounds WHERE id=?", (round_id,)).fetchone()
        if not row:
            raise ValidationError("对账记录不存在。")
        if body is not None and (type(body.get("revision")) is not int or body["revision"] != row["revision"]):
            raise ConflictError([{"round_id": round_id, "revision": row["revision"], "reason": "对账资料已更新，请重新读取。"}])
        return dict(row)

    def _baseline(self, row):
        return json.loads(self.db.execute("SELECT payload FROM reconcile_baselines WHERE round_id=? AND version=?",
                                         (row["id"], row["baseline_version"])).fetchone()[0])

    def _rules(self, round_id, *, historical=False):
        row = self.db.execute("SELECT payload FROM reconcile_rules WHERE round_id=?", (round_id,)).fetchone()
        manual = round_id not in ("", "workspace")
        rules = json.loads(row[0]) if row else {"metrics": {}, "formulas": {}}
        # Older workspaces may have persisted the retired built-in as an editable rule.
        rules["formulas"].pop("rep_sop_gap", None)
        if historical and round_id not in ("", "workspace") and "expected_closing" in rules["formulas"]:
            labels = {k: v for k, v in METRICS.items() if k != "monthly_stock"}
            return {**rules, "metrics": {**labels, **LEGACY_INVENTORY, **rules["metrics"]}}
        return _active_rules(rules, manual=manual)

    def _ensure_workspace(self):
        if not self.db.execute("SELECT 1 FROM reconcile_rounds WHERE id='workspace'").fetchone():
            with self._transaction():
                if not self.db.execute("SELECT 1 FROM reconcile_rounds WHERE id='workspace'").fetchone():
                    seed_workspace(self, stamp(self.store.clock()))

    def _workspace_baseline(self):
        with self.store.lock:
            self._ensure_workspace()
            return live_baseline(self, self._records("workspace"), stamp(self.store.clock())[:7])

    def _weekly_input_revisions(self):
        self._ensure_workspace()
        event, catalog, sales, committee = self.store.db.execute("""
            SELECT (SELECT COALESCE(MAX(id),0) FROM events),
                   (SELECT COALESCE(MAX(id),0) FROM catalog_versions),
                   (SELECT COALESCE(MAX(id),0) FROM sales_versions),
                   (SELECT COALESCE(MAX(id),0) FROM committee_decisions)
        """).fetchone()
        demand = list(self.store.db.execute("""
            SELECT COUNT(*), COALESCE(MAX(revision),0), COALESCE(MAX(updated_at),'')
            FROM demand_plans
        """).fetchone())
        round_row = self.db.execute("SELECT revision FROM reconcile_rounds WHERE id='workspace'").fetchone()
        workspace_round = round_row[0] if round_row else 0
        workspace_counts = list(self.db.execute("""
            SELECT (SELECT COUNT(*) FROM reconcile_sources WHERE round_id='workspace'),
                   (SELECT COUNT(*) FROM reconcile_records WHERE round_id='workspace')
        """).fetchone())
        workspace_rules = _digest(self._rules("workspace"))
        return {
            "event": event,
            "catalog": catalog,
            "sales": sales,
            "committee": committee,
            "demand": demand,
            "workspace_round": workspace_round,
            "workspace_counts": workspace_counts,
            "workspace_rules": workspace_rules,
        }

    def ensure_weekly(self):
        """Freeze Friday's result; re-run it after an affected brand signs off or inputs edit."""
        from . import weekly_maintenance as maintenance
        with self.store.lock:
            clock = self.store.clock()
            current = maintenance.status(self.store, clock)
            if not current["due"]:
                return
            now, friday = stamp(clock), current["friday"]
            correction = self.store.db.execute("SELECT MAX(id) FROM plan_corrections").fetchone()[0]
            deletion = self.store.db.execute("SELECT MAX(id) FROM committee_deletions").fetchone()[0]
            # A meeting date can change the selected baseline without changing quantities
            # or the brand's weekly sign-off. Only track edits since this Friday's cutoff.
            cutoff_stamp = stamp(maintenance.boundaries(clock)[1])
            meeting_date = self.db.execute("""SELECT MAX(id) FROM committee_meeting_dates
                WHERE recorded_at >= ?""", (cutoff_stamp,)).fetchone()[0]
            inputs = self._weekly_input_revisions()
            check = (current, correction, deletion, meeting_date, inputs)
            if getattr(self, "_checked_week", None) == check:
                return
            existing = self.db.execute("SELECT created_at,payload FROM reconcile_weekly_results WHERE week_of=?",
                                       (friday,)).fetchone()
            prior = json.loads(existing["payload"]) if existing else {}
            if (prior.get("weekly_maintenance") == current and prior.get("plan_correction") == correction
                    and prior.get("committee_deletion") == deletion
                    and prior.get("meeting_date_revision") == meeting_date
                    and prior.get("weekly_inputs") == inputs):
                self._checked_week = check
                return
            detail = self.detail("workspace", include_baseline=True, first_month=friday[:7])
            sources = {r["source_id"] for r in detail["records"]}
            result = detail["result"]
            result["issues"][:0] = maintenance.issues(current)
            result["stats"]["issue_count"] = len(result["issues"])
            frozen = {**detail, "plan_correction": correction, "committee_deletion": deletion,
                      "meeting_date_revision": meeting_date, "weekly_inputs": inputs,
                      "id": friday, "week_of": friday, "created_at": now,
                      "name": friday + " 周对账", "weekly_maintenance": current,
                      "sources": [s for s in detail["sources"] if s["id"] in sources]}
            with self._transaction():
                if existing:
                    self.db.execute("""INSERT INTO reconcile_weekly_archive(week_of,created_at,payload)
                                       VALUES (?,?,?)""", (friday, existing["created_at"], existing["payload"]))
                self.db.execute("""INSERT INTO reconcile_weekly_results VALUES (?,?,?,?)
                    ON CONFLICT(week_of) DO UPDATE SET created_at=excluded.created_at,
                        months=excluded.months,payload=excluded.payload""",
                    (friday, now, _encode(frozen["months"]), _encode(frozen)))

            if existing:
                self.observations.invalidate()
            self._checked_week = check
            self._home_key = None

    def weekly_home(self):
        """Publish only the panel fields. A past week's outstanding reminders stay in its archive."""
        from . import weekly_maintenance as maintenance
        with self.store.lock:
            self.ensure_weekly()
            current = maintenance.status(self.store)
            latest = self.db.execute("""SELECT week_of,created_at FROM reconcile_weekly_results
                                        ORDER BY week_of DESC LIMIT 1""").fetchone()
            if not latest:
                return None
            key = (tuple(latest), current)
            if getattr(self, "_home_key", None) == key:
                return self._home_report
            report = self.weekly("latest")
            if not report:
                return None
            model_groups, issues = model_results(report)
            issues = [issue for issue in issues if issue.get("type") != maintenance.ISSUE_TYPE]
            issues = maintenance.issues(current) + issues
            keys = {i.get("group_key") for i in issues}
            groups = [{k:g.get(k) for k in ("key", "model", "period")} for g in model_groups if g["key"] in keys]
            items = [{k:i[k] for k in ("type","category","title","severity","detail","group_key") if k in i}
                     for i in issues]
            self._home_report = {"week_of": report["week_of"], "months": report["months"],
                                 "result": {"issues": items, "groups": groups}}
            self._home_key = key
            return self._home_report

    def weekly(self, key):
        with self.store.lock:
            if key == "latest":
                row = self.db.execute("SELECT payload FROM reconcile_weekly_results ORDER BY week_of DESC LIMIT 1").fetchone()
            else:
                row = self.db.execute("SELECT payload FROM reconcile_weekly_results WHERE week_of=?", (key,)).fetchone()
            if row:
                return _saved_report(row["payload"])
            if key != "latest":
                raise ValidationError("周对账结果不存在。")
            return None

    def _manual_request(self, request_id, name, owner):
        row = self.db.execute("SELECT id,name,owner FROM reconcile_manual_results WHERE request_id=?",
                              (request_id,)).fetchone()
        if row and (row["name"] != name or row["owner"] != owner):
            raise ConflictError([{"reason": "该创建请求已用于其他批次，请重新发起。"}])
        return {"id": row["id"]} if row else None

    def create_manual(self, body):
        owner = _owner(body)
        name = text_field(body.get("name"), "批次名称", 120)
        if not name:
            raise ValidationError("请填写批次名称。")
        try:
            request_id = str(UUID(body.get("request_id", "")))
        except (ValueError, TypeError, AttributeError):
            raise ValidationError("创建请求编号无效，请重新发起。") from None
        with self.store.lock:
            receipt = self._manual_request(request_id, name, owner)
            if receipt:
                return receipt
            for _ in range(3):
                version = self.db.execute("PRAGMA data_version").fetchone()[0]
                detail = self.detail("workspace", include_baseline=True)
                # Capturing sales synchronizes the catalog in its own transaction.
                # Verify the completed read under the writer lock before publishing.
                with self._transaction():
                    receipt = self._manual_request(request_id, name, owner)
                    if receipt:
                        return receipt
                    if version != self.db.execute("PRAGMA data_version").fetchone()[0]:
                        continue
                    now, report_id = stamp(self.store.clock()), uuid4().hex
                    frozen = {**detail, "id": report_id, "manual_id": report_id, "name": name,
                              "created_at": now, "owner": owner, "status": "final"}
                    self.db.execute("INSERT INTO reconcile_manual_results VALUES (?,?,?,?,?,?,?)",
                                    (report_id, request_id, name, owner, now, _encode(detail["months"]), _encode(frozen)))
                    self._audit("manual:" + report_id, 1, "create", {"name": name, "months": detail["months"],
                                "workspace_revision": detail["revision"]}, now, owner)
                    return {"id": report_id}
        raise ConflictError([{"reason": "生成期间资料已更新，请重新生成批次。"}])

    def manual(self, report_id):
        with self.store.lock:
            row = self.db.execute("SELECT payload FROM reconcile_manual_results WHERE id=?", (report_id,)).fetchone()
            if row:
                return _saved_report(row["payload"])
            raise ValidationError("手动对账批次不存在。")

    def ensure_monthly(self):
        """Open the previous month on first use, then fill any intervening closed months."""
        with self.store.lock:
            now = stamp(self.store.clock())
            last_closed = month_add(now[:7], -1)
            query = "SELECT MAX(month) FROM reconcile_monthly_results"
            latest = self.db.execute(query).fetchone()[0]
            if latest and latest >= last_closed:
                return
            with self._transaction():
                latest = self.db.execute(query).fetchone()[0]
                first = month_add(latest, 1) if latest else last_closed
                for month in month_range(first, last_closed):
                    self.db.execute("INSERT INTO reconcile_monthly_results(month,status,created_at) VALUES (?,'pending',?)",
                                    (month, now))
                    self._audit("monthly:" + month, 1, "create", {"month": month}, now, "系统")

    def _monthly_row(self, month):
        row = self.db.execute("SELECT * FROM reconcile_monthly_results WHERE month=?", (validate_month(month),)).fetchone()
        if not row:
            raise ValidationError("月末对账批次不存在。")
        return row

    def monthly(self, month):
        with self.store.lock:
            row = self._monthly_row(month)
            if row["status"] == "final":
                return _saved_report(row["payload"])
            detail = self.detail("workspace", include_baseline=True, reporting_month=month)
            detail.update(id=month, month_of=month, name=month + " 月末对账", status="pending",
                          created_at=row["created_at"], finalized_at=None, finalized_by=None)
            # Live capture time changes on every read; the evidence, its sources,
            # formulas, revision and computed results identify the reviewed draft.
            detail["review_token"] = _digest({key: value for key, value in detail.items() if key != "baseline_at"})
            return detail

    def finalize_monthly(self, month, body):
        owner = _owner(body)
        with self.store.lock:
            version = self.db.execute("PRAGMA data_version").fetchone()[0]
            draft = self.monthly(month)
            # read_sales() synchronizes the product catalog in its own transaction.
            # Guard the interval before the write lock against other connections.
            with self._transaction():
                current = self._monthly_row(month)
                if (type(body.get("revision")) is not int or body["revision"] != draft["revision"]
                        or body.get("review_token") != draft["review_token"]):
                    raise ConflictError([{"month": month, "reason": "月末对账的数据已更新，请重新核对后定稿。"}])
                if current["status"] == "final":
                    frozen = json.loads(current["payload"])
                    if frozen["review_token"] == draft["review_token"] and current["finalized_by"] == owner:
                        return frozen
                    raise ConflictError([{"month": month, "reason": "该月末批次已定稿，请刷新。"}])
                if version != self.db.execute("PRAGMA data_version").fetchone()[0]:
                    raise ConflictError([{"month": month, "reason": "核对期间数据已更新，请刷新后定稿。"}])
                now = stamp(self.store.clock())
                final = {**draft, "status": "final", "finalized_at": now, "finalized_by": owner}
                self.db.execute("""UPDATE reconcile_monthly_results SET status='final', finalized_at=?, finalized_by=?,
                                   payload=? WHERE month=?""", (now, owner, _encode(final), month))
                self._audit("monthly:" + month, 2, "finalize", {"review_token": draft["review_token"],
                            "workspace_revision": draft["revision"]}, now, owner)
                return final

    def update_rules(self, round_id, body):
        owner = _owner(body)
        labels, formulas = body.get("metrics"), body.get("formulas")
        if not isinstance(labels, dict) or not METRICS.keys() <= labels.keys() or len(labels) > 64:
            raise ValidationError("须保留基础指标，最多可设置64个指标。")
        required = FORMULAS.keys()
        existing_formulas = {}
        if round_id not in ("defaults", "workspace"):
            with self.store.lock:
                existing_formulas = self._rules(round_id, historical=True)["formulas"]
                required = required & existing_formulas.keys()
        if not isinstance(formulas, dict) or not required <= formulas.keys() or len(formulas.keys() - FORMULAS.keys()) > 31:
            raise ValidationError("须保留内置计算指标，最多可设置31个自定义公式。")
        names = set()
        for key, label in [*labels.items(), *((k, v.get("label") if isinstance(v, dict) else None) for k, v in formulas.items())]:
            if key not in METRICS and key not in FORMULAS and not re.fullmatch(r"custom_[a-z0-9]{1,40}", key):
                raise ValidationError("指标编号无效。")
            if not isinstance(label, str) or not label.strip() or len(label) > 40 or any(c in label for c in "+-＋－\n\r"):
                raise ValidationError("指标名称须为1至40个字符，不能含加减号或换行。")
            if label != label.strip() or label in names:
                raise ValidationError("指标名称重复或含首尾空格。")
            names.add(label)
        if labels.keys() & formulas.keys():
            raise ValidationError("指标编号重复。")
        for key, formula in formulas.items():
            terms = formula.get("terms")
            standard = FORMULAS.get(key, {})
            basis = existing_formulas.get(key, standard).get("basis")
            if formula.get("basis") != basis or (basis and terms != standard["terms"]):
                raise ValidationError(f"{formula['label']}的计算基准不可更改。")
            if not isinstance(terms, list) or not 1 <= len(terms) <= 32 or not all(
                isinstance(t, str) and t[:1] in {"+", "-"} and t[1:] in labels for t in terms
            ):
                raise ValidationError(formula["label"] + "的公式须由基础指标和加减号组成。")
        rules = {"metrics": labels, "formulas": formulas}
        if "alert_thresholds" in body:
            _validate_alert_thresholds(body["alert_thresholds"])
            rules["alert_thresholds"] = {"min_percent": body["alert_thresholds"]["min_percent"]}
        with self._transaction():
            current = self._rules("" if round_id == "defaults" else round_id)
            if "alert_thresholds" not in rules and "alert_thresholds" in current:
                rules["alert_thresholds"] = current["alert_thresholds"]
            if round_id == "defaults":
                if body.get("revision") != _digest(current):
                    raise ConflictError([{"reason": "默认指标已更新，请刷新后重新维护。"}])
                self.db.execute("INSERT OR REPLACE INTO reconcile_rules VALUES ('',?)", (_encode(rules),))
                revision = self.db.execute("SELECT COALESCE(MAX(revision),0)+1 FROM reconcile_audit WHERE round_id=''").fetchone()[0]
                self._audit("", revision, "metrics", rules, stamp(self.store.clock()), owner)
                return {**rules, "defaults_revision": _digest(rules)}
            row = self._round(round_id, body)
            removed = current["metrics"].keys() - labels.keys()
            if removed and any(r["metric"] in removed for r in self._records(round_id)):
                raise ValidationError("已有资料使用该指标，请保留指标。")
            payload = _encode(rules)
            self.db.execute("INSERT OR REPLACE INTO reconcile_rules VALUES (?,?)", (round_id, payload))
            if body.get("use_as_default") is True:
                defaults = rules if "alert_thresholds" in body else {
                    **rules, "alert_thresholds": self._rules("")["alert_thresholds"]}
                self.db.execute("INSERT OR REPLACE INTO reconcile_rules VALUES ('',?)", (_encode(defaults),))
            revision = row["revision"] + 1
            self.db.execute("UPDATE reconcile_rounds SET revision=? WHERE id=?", (revision, round_id))
            self._audit(round_id, revision, "metrics", {**rules, "use_as_default": body.get("use_as_default") is True},
                        stamp(self.store.clock()), owner)
        return self.detail(round_id)

    @staticmethod
    def _canonical_record(record, *, historical=False):
        metric = record["metric"]
        if not historical and metric in RETIRED_METRICS:
            return {**record, "status": "excluded", "legacy_metric_label": RETIRED_METRICS[metric]}
        if not historical and metric in METRIC_ALIASES:
            migrated = {**record, "metric": METRIC_ALIASES[metric], "original_metric": metric}
            if metric == "closing_stock" and record["granularity"] != "month" and record["status"] == "confirmed":
                migrated["status"] = "pending"
            return migrated
        if record["metric"] == "sales_actual":
            return {**record, "metric": "locked_orders"}
        if record["metric"] in {"sales_plan", "outbound_actual"}:
            # Legacy forecast and outbound evidence must be reviewed under the new definitions.
            metric = "demand_plan" if record["metric"] == "sales_plan" else ""
            return {**record, "metric": metric, "status": "excluded" if record["status"] == "excluded" else "pending",
                    "warnings": [*record.get("warnings", []), "旧指标口径已变更，请重新核对原文。"]}
        return record

    def _records(self, round_id, *, historical=False):
        result = []
        for payload, as_of in self.db.execute("""SELECT r.payload,s.as_of FROM reconcile_records r
            JOIN reconcile_sources s ON s.id=r.source_id WHERE r.round_id=? ORDER BY r.rowid""", (round_id,)):
            record = self._canonical_record(json.loads(payload), historical=historical)
            if as_of:
                record = {**record, "as_of": as_of}
            result.append(record)
        return result

    def plan_metrics_revision(self):
        row = self.db.execute("SELECT revision FROM reconcile_rounds WHERE id='workspace'").fetchone()
        return row[0] if row else 0

    def plan_metrics(self, data):
        """Expose only confirmed monthly quantities, without any source contents."""
        from .plan_scope import generation_model_groups, is_model_plan
        from .reconcile_baseline import _target_id_for_products
        from .reconcile_engine import _metric_versions, _metric_value

        products = [p for p in data["products"] + data.get("generation_members", {}).get("products", [])
                    if not p.get("read_only")]
        cells = defaultdict(list)
        for record in self._records("workspace"):
            if (record["metric"] in ("monthly_stock", "demand_plan") and record["status"] == "confirmed"
                    and record["granularity"] == "month"):
                cells[record["target_id"], record["metric"], record["period"]].append(record)
        if not cells:
            return []
        cutoff = self.store.clock().date().isoformat()
        amounts = defaultdict(dict)
        for (target, metric, month), rows in cells.items():
            selected, _ = _metric_versions(rows, METRICS[metric], cutoff)
            quantity, coverage = _metric_value(selected, METRICS[metric], lambda *_: None, corroborate=True)
            if coverage is not None:
                amounts[target, metric][month] = quantity

        result = []
        for (brand, model, parent), group in generation_model_groups(products)[0]:
            summary = next((p for p in group if p.get("summary_generation") and is_model_plan(p)), None)
            target = summary["id"] if summary else _target_id_for_products(brand, model, parent)
            for metric in ("monthly_stock", "demand_plan"):
                versions = defaultdict(dict)
                for p in group:
                    if not is_model_plan(p):
                        for month, value in amounts.get((p["id"], metric), {}).items():
                            versions[month][p["id"]] = value
                totals = amounts.get((target, metric), {})
                for month in sorted(totals.keys() | versions.keys()):
                    detail = versions.get(month, {})
                    result.append({"brand": brand, "model": model, "month": month, "metric": metric,
                                   "quantity": totals.get(month, sum(detail.values())), "versions": detail})
        return result

    def observation_history(self, target_id, location, period, metric):
        validate_month(period)
        if metric not in VERSIONED_METRICS or not target_id:
            raise ValidationError("请指定可查看历史取数的车型和指标。")
        with self.store.lock:
            self.observations.load(self.db, {period})
            aliases = ()
            if self.db.execute("SELECT 1 FROM reconcile_rounds WHERE id='workspace'").fetchone():
                targets = self._workspace_baseline()["targets"]
                current = next((t for t in targets if t["id"] == target_id), None)
                if current:
                    aliases = self.observations.alias_targets(target_id, current.get("product_ids", ()), current.get("level"))
            values = self.observations.for_cell(target_id, "" if location == "全部仓库" else location, period, metric,
                                                alias_ids=aliases)
            return {"observations": values}

    def attach_history(self, result):
        groups = result["groups"]
        with self.store.lock:
            self.observations.load(self.db, {g["period"] for g in groups if g.get("time_slices")})
            target_info = {}
            if groups and self.db.execute("SELECT 1 FROM reconcile_rounds WHERE id='workspace'").fetchone():
                target_info = {t["id"]: t for t in self._workspace_baseline()["targets"]}
            for group in groups:
                info = target_info.get(group["target_id"])
                aliases = (self.observations.alias_targets(group["target_id"], info.get("product_ids", ()), info.get("level"))
                           if info else ())
                for metric, series in group.get("time_slices", {}).items():
                    values = self.observations.for_cell(group["target_id"], group["location"], group["period"], metric,
                                                        alias_ids=aliases)
                    if values:
                        series["observations"] = values

    def _bias_history(self, month, today, targets, records, rules):
        """Read two prior months for a single-month draft without expanding its evidence or export."""
        history = []
        for offset in (-2, -1):
            period = month_add(month, offset)
            openings = month_openings(self.store, list(targets), today[:7], only=period)
            if not openings:
                continue
            baseline = capture_baseline(self.store, period, period, lock_progress=self.lock_progress)
            locks = [r for r in baseline["records"] + records if r["period"] == period and
                     r["granularity"] == "month" and r["metric"] == "locked_orders"]
            groups = reconcile(locks, rules["metrics"], rules["formulas"], as_of=today, openings=openings)["groups"]
            for group in groups:
                group["opening"] = opening_for(openings, period, group["target_id"], group["location"])
            self.lock_progress.attach(groups, today, {})
            history.extend(groups)
        return history

    def detail(self, round_id, *, include_baseline=False, first_month=None, reporting_month=None):
        with self.store.lock:
            if round_id == "workspace":
                self._ensure_workspace()
            row = self._round(round_id)
            rules = self._rules(round_id, historical=True)
            historical = "expected_closing" in rules["formulas"]
            records = self._records(round_id, historical=historical)
            if reporting_month:
                all_records = records
                records = [r for r in records if r["granularity"] == "month" and r["period"] == reporting_month]
            elif first_month:
                records = [r for r in records if r["granularity"] == "month" and r["period"] >= first_month]
            today = stamp(self.store.clock())[:10]
            current = today[:7]
            baseline = (live_baseline(self, records, current, reporting_month=reporting_month,
                                      forecast_history=not first_month and not reporting_month,
                                      first_month=first_month)
                        if round_id == "workspace" else self._baseline(row))
            openings = (month_openings(self.store, baseline["targets"], current, only=reporting_month)
                        if round_id == "workspace" else {})
            if round_id == "workspace":
                historical_months = sorted(
                    m for m in (
                        {r["period"] for r in baseline["records"]}
                        | {m for _, m in baseline["attainment"]}
                        | {r["period"] for r in records if r.get("granularity") == "month"}
                        | ({reporting_month} if reporting_month else set())
                    )
                    if re.fullmatch(r"\d{4}-\d{2}", m) and m < current
                )
                committee_plans = latest_committee_plans(
                    self.store, baseline["targets"], historical_months, baseline["captured_at"])
                baseline["records"] = list(isolate_receipt_corrections(
                    baseline["records"], openings, committee_plans,
                    targets=baseline["targets"], attainment=baseline["attainment"], current_month=current))
            row["baseline_at"] = baseline["captured_at"]
            sources = [dict(item) for item in self.db.execute("""
                SELECT id,name,type,created_at,as_of,owner,previous_id,content IS NOT NULL AS has_file
                FROM reconcile_sources WHERE round_id=? ORDER BY rowid DESC
            """, (round_id,))]
            committee_targets = baseline["targets"]
            if reporting_month:
                source_ids = {r["source_id"] for r in records}
                sources = [s for s in sources if s["id"] in source_ids]
                target_ids = {r["target_id"] for r in [*baseline["records"], *records]}
                baseline["targets"] = [t for t in baseline["targets"] if t["id"] in target_ids]
        labels = {t["id"]: t["label"] for t in baseline["targets"]}
        candidates = [{**r, "model": labels.get(r["target_id"], r["model"])} for r in records]
        evidence = baseline["records"] + candidates
        forecasts = {}
        if any(rule.get("basis") == "pre_month_weekly" for rule in rules["formulas"].values()):
            with self.store.lock:
                forecasts = frozen_forecasts(self.db, record_months(evidence), current)
        result = reconcile(evidence, rules["metrics"], rules["formulas"], frozen_forecasts=forecasts,
                           as_of=today, time_slices=round_id == "workspace", openings=openings)
        if round_id == "workspace":
            for group in result["groups"]:
                period = group["period"]
                if group["granularity"] == "month" and period <= current:
                    group["opening"] = opening_for(openings, period, group["target_id"], group["location"])
                    if period not in baseline["regular_months"]:
                        group["comparison_only"] = True
        if round_id == "workspace" and "plan_change" in rules["formulas"]:
            with self.store.lock:
                add_plan_changes(self.db, [g for g in result["groups"] if not g.get("comparison_only")],
                                 committee_targets, baseline["records"],
                                 baseline["captured_at"], today)
        if round_id == "workspace":
            result["attainment_basis"] = "latest_sop"
            self.lock_progress.attach(result["groups"], today, baseline["attainment"], baseline["lock_updated_at"])
            history = []
            if reporting_month and any(g.get("calculated", {}).get(k) is not None for g in result["groups"]
                                       for k in ("official_forecast_bias", "rep_forecast_bias")):
                with self.store.lock:
                    history = self._bias_history(reporting_month, today, committee_targets, all_records, rules)
            add_planning_alerts(result, rules["alert_thresholds"], current, reporting_month=reporting_month,
                                targets=committee_targets, today=today, history=history, labels=rules["metrics"],
                                formulas=rules["formulas"])
        months = [reporting_month] if reporting_month else sorted({g["period"] for g in result["groups"]} | record_months(records))
        cutoffs = {month: f"{month}-{monthrange(int(month[:4]), int(month[5:]))[1]} 24:00"
                   for month in months if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month)}
        issue_record_ids = {rid for issue in result["issues"] for rid in issue["record_ids"]}
        review = [{**record, "confirmation_errors": self._confirmation_errors(candidate, row, rules["metrics"])}
                  if record["status"] != "confirmed" else record for record, candidate in zip(records, candidates)]
        if round_id == "workspace":
            row.pop("start_month")
            row.pop("end_month")
        return {**row, "months": months, **({} if historical else {"period_cutoffs": cutoffs}), "sources": sources,
                "records": (baseline["records"] + records if include_baseline else review),
                "targets": [{"id": t["id"], "label": t["label"], "level": t["level"], "brand": t.get("brand", "")}
                            for t in baseline["targets"]],
                "result": result, "baseline_count": len(baseline["records"]), **rules,
                "baseline_records": [r for r in baseline["records"] if r["id"] in issue_record_ids]}

    @staticmethod
    def _snapshot_id(value):
        if value in (None, ""):
            return None
        if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 12:
            value = int(value)
        if type(value) is not int or not 1 <= value <= 10**12:
            raise ValidationError("基准快照编号无效。")
        return value

    def _write_baseline(self, round_id, version, baseline, snapshot_id, now, owner):
        self.db.execute("INSERT INTO reconcile_baselines VALUES (?,?,?,?,?,?)",
                        (round_id, version, _encode(baseline), snapshot_id, now, owner))

    def _audit(self, round_id, revision, action, details, now, owner):
        self.db.execute("INSERT INTO reconcile_audit VALUES (?,?,?,?,?,?)",
                        (round_id, revision, action, _encode(details), now, owner))

    def create(self, body):
        start, end = validate_month(body.get("start_month")), validate_month(body.get("end_month"))
        reuse = body.get("reuse_period") is True
        name = (start if start == end else f"{start} 至 {end}") if reuse else text_field(body.get("name"), "轮次名称", 120)
        owner = _owner(body)
        if not name or not 1 <= len(month_range(start, end)) <= 60:
            raise ValidationError("请填写轮次名称，并选择有效的月份范围（最长 60 个月）。")
        snapshot_id = self._snapshot_id(body.get("snapshot_id"))
        round_id = uuid4().hex
        def existing_period():
            return self.db.execute("""SELECT id FROM reconcile_rounds WHERE id!='workspace' AND start_month <= ? AND end_month >= ?
                ORDER BY (start_month=? AND end_month=?) DESC, created_at DESC, rowid DESC LIMIT 1""",
                (start, end, start, end)).fetchone() if reuse else None

        with self.store.lock:
            existing = existing_period()
            if existing:
                return {"id": existing["id"]}
            baseline = capture_baseline(self.store, start, end, snapshot_id)
            now = stamp(self.store.clock())
            with self._transaction():
                existing = existing_period()
                if existing:
                    return {"id": existing["id"]}
                self.db.execute("INSERT INTO reconcile_rounds VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    round_id, name, start, end, 1, 1, baseline["captured_at"], now, owner, snapshot_id))
                self.db.execute("INSERT INTO reconcile_rules VALUES (?,?)", (round_id, _encode(self._rules(""))))
                self._write_baseline(round_id, 1, baseline, snapshot_id, now, owner)
                self._audit(round_id, 1, "create", {"baseline_version": 1}, now, owner)
        return {"id": round_id}

    def update_baseline(self, round_id, body):
        if round_id == "workspace":
            raise ValidationError("资料池直接读取当前 SOP 数据。")
        owner, snapshot_id = _owner(body), self._snapshot_id(body.get("snapshot_id"))
        with self.store.lock:
            row = self._round(round_id, body)
            previous = self._baseline(row)
            baseline = capture_baseline(self.store, row["start_month"], row["end_month"], snapshot_id)
            now = stamp(self.store.clock())
            version, revision = row["baseline_version"] + 1, row["revision"] + 1
            # Keep reviewed catalog links resolvable after a vehicle is retired or renamed.
            current_ids = {t["id"] for t in baseline["targets"]}
            linked_ids = {r["target_id"] for r in self._records(round_id)}
            baseline["targets"].extend(t for t in previous["targets"] if t["id"] in linked_ids - current_ids)
            with self._transaction():
                self._round(round_id, body)
                self._write_baseline(round_id, version, baseline, snapshot_id, now, owner)
                self.db.execute("""UPDATE reconcile_rounds SET baseline_at=?, snapshot_id=?, revision=?, baseline_version=?
                                  WHERE id=?""", (baseline["captured_at"], snapshot_id, revision, version, round_id))
                self._audit(round_id, revision, "baseline", {"baseline_version": version}, now, owner)
        return self.detail(round_id)

    def _shared_files(self):
        orders = source_directory(self.root).resolve()
        configured = os.environ.get("SOP_RECONCILE_DIR")
        roots = [orders]
        if configured:
            roots.insert(0, project_path(self.root, configured).resolve())
        elif orders.name == "订单汇总":
            roots.insert(0, (orders.parent / "对账资料").resolve())
        result = {}
        for root in dict.fromkeys(roots):
            entries = list(root.iterdir()) if root.is_dir() else []
            if root == orders:
                entries = [path for path in entries if path.suffix.lower() != ".xlsx"]
                entries.extend(resolve_files(root))
            for path in sorted(entries, key=lambda entry: entry.name):
                name = path.name
                if isinstance(path, Report):
                    key = _digest([str(path.db), name, path.report_id, path.revision])
                    result[key] = (path, None)
                    continue
                if (name.startswith(("~$", ".")) or name.casefold() in EXCLUDED_SHARED_WORKBOOKS
                        or name.lower().endswith(".pending.xlsx") or path.suffix.lower() not in SHEET_TYPES
                        or path.is_symlink() or not path.is_file() or path.resolve().parent != path.parent):
                    continue
                try:
                    info = path.stat()
                except FileNotFoundError:
                    continue
                if 0 < info.st_size <= MAX_FILE_BYTES:
                    signature = (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
                    result[_digest([str(path), signature])] = (path, signature)
        return result

    def shared(self):
        return {"files": [{"id": key, "name": path.name} for key, (path, _) in self._shared_files().items()]}

    def read_shared(self, file_id):
        entry = self._shared_files().get(file_id) if isinstance(file_id, str) else None
        if not entry:
            raise ValidationError("共享文件不存在或已更新，请重新选择。")
        path, signature = entry
        if isinstance(path, Report):
            from .report_export import export_report
            content = export_report(path)
            if len(content) > MAX_FILE_BYTES:
                raise ValidationError("已发布报表超过对账资料大小限制。")
            return path.name, SHEET_TYPES[".xlsx"], content
        try:
            with path.open("rb") as stream:
                content = stream.read(MAX_FILE_BYTES + 1)
                info = os.fstat(stream.fileno())
                named_info = path.stat()
        except OSError:
            raise ValidationError("共享文件暂时无法读取，请稍后重试。") from None
        # Windows reports different ctime semantics on an open file handle.
        named = (named_info.st_size, named_info.st_mtime_ns, named_info.st_ctime_ns, named_info.st_ino)
        if (len(content) != signature[0] or signature != named
                or (info.st_size, info.st_mtime_ns, info.st_ino) != (signature[0], signature[1], signature[3])):
            raise ValidationError("共享文件正在更新，请重新选择。")
        return path.name, SHEET_TYPES[path.suffix.lower()], content

    def _source_input(self, value):
        if not isinstance(value, dict) or value.get("type") not in ("excel", "text", "image"):
            raise ValidationError("请选择 Excel、消息或截图资料。")
        kind = value["type"]
        name, as_of = text_field(value.get("name"), "资料名称", 240), text_field(value.get("as_of"), "资料日期", 10)
        raw_text = text_field(value.get("raw_text"), "资料原文", 200000)
        if as_of:
            try:
                if date.fromisoformat(as_of).isoformat() != as_of:
                    raise ValueError
            except ValueError:
                raise ValidationError("资料日期须为 YYYY-MM-DD。") from None
        content, media = None, None
        if value.get("shared_id"):
            if kind != "excel" or value.get("content_base64"):
                raise ValidationError("共享资料只能使用选定的表格文件。")
            name, media, content = self.read_shared(value["shared_id"])
        elif value.get("content_base64") is not None:
            encoded = value["content_base64"]
            if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_FILE_BYTES + 2) // 3):
                raise ValidationError("资料文件不能超过 15 MB。")
            try:
                content = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                raise ValidationError("资料文件编码无效。") from None
            media = (SHEET_TYPES if kind == "excel" else IMAGE_TYPES if kind == "image" else {}).get(Path(name).suffix.lower())
            if not media or not 0 < len(content) <= MAX_FILE_BYTES:
                raise ValidationError("资料文件类型无效、为空或超过 15 MB。")
        if not name or any(ord(c) < 32 or c in "/\\" for c in name):
            raise ValidationError("资料名称不能为空或包含路径字符。")
        if kind == "text" and not raw_text:
            raise ValidationError("消息原文不能为空。")
        fingerprint = _digest([kind, as_of, raw_text, sha256(content).hexdigest() if content else None,
                               name.casefold() if content is None and not raw_text else None])
        return {"name": name, "type": kind, "as_of": as_of, "raw_text": raw_text,
                "content": content, "media_type": media, "fingerprint": fingerprint}

    @staticmethod
    def _record_fields(value):
        fields = {key: text_field(value.get(key), label, limit) for key, (label, limit) in RECORD_FIELDS.items()}
        amount = value.get("quantity")
        if amount is not None and (type(amount) is not int or abs(amount) > 10**12):
            raise ValidationError("数量须为整数，无法识别的数量请留空。")
        return {**fields, "quantity": amount}

    @staticmethod
    def _aliases(baseline):
        targets = {target["id"]: target for target in baseline["targets"]}
        aliases = defaultdict(set)
        for target in targets.values():
            for name in target["aliases"]:
                if name:
                    aliases[normalize_generation(name).casefold()].add(target["id"])
        return targets, aliases

    def _candidate(self, value, source_id, targets, aliases):
        if not isinstance(value, dict):
            raise ValidationError("候选记录格式无效。")
        fields = self._record_fields(value)
        if not fields["target_id"]:
            label = " ".join(filter(None, (fields["model"], fields["variant"])))
            matches = aliases[normalize_generation(label).casefold()]
            if len(matches) == 1:
                fields["target_id"] = next(iter(matches))
        elif fields["target_id"] not in targets:
            raise ValidationError("所选车型不在本轮基准目录中，请重新选择。")
        warnings = value.get("warnings", [])
        if not isinstance(warnings, list) or len(warnings) > 30:
            raise ValidationError("候选记录提示格式无效。")
        source_ref = text_field(value.get("source_ref"), "来源位置", 500)
        if not source_ref:
            raise ValidationError("候选记录缺少来源位置。")
        return {**fields, "source_id": source_id, "source_ref": source_ref,
                "original_text": text_field(value.get("original_text"), "记录原文", 10000),
                "warnings": [text_field(item, "记录提示", 500) for item in warnings], "status": "pending"}

    def import_sources(self, round_id, body, *, restore=False):
        owner = _owner(body)
        imports = body.get("imports") if restore else [body]
        if not isinstance(imports, list) or not 1 <= len(imports) <= 100:
            raise ValidationError("请选择要导入的资料。")
        total = 0
        prepared = []
        for item in imports:
            if not isinstance(item, dict) or not isinstance(item.get("records"), list):
                raise ValidationError("候选记录列表格式无效。")
            total += len(item["records"])
            if total > MAX_RECORDS:
                raise ValidationError("单次最多导入 10,000 条候选记录。")
            source = self._source_input(item.get("source"))
            if not restore and not item["records"] and not (source["content"] or source["raw_text"]):
                raise ValidationError("请选择文件或粘贴消息原文。")
            prepared.append((source, item["records"]))
        now = stamp(self.store.clock())
        live = self._workspace_baseline() if round_id == "workspace" else None
        with self._transaction():
            row = self._round(round_id, body)
            targets, aliases = self._aliases(live or self._baseline(row))
            added, imported_ids, record_ids = 0, [], []
            for source, values in prepared:
                existing = self.db.execute("SELECT id FROM reconcile_sources WHERE round_id=? AND fingerprint=?",
                                           (round_id, source["fingerprint"])).fetchone()
                source_id = existing["id"] if existing else uuid4().hex
                if not existing:
                    previous = self.db.execute("""SELECT id FROM reconcile_sources WHERE round_id=? AND type=? AND name=?
                                                  ORDER BY rowid DESC LIMIT 1""", (round_id, source["type"], source["name"])).fetchone()
                    self.db.execute("INSERT INTO reconcile_sources VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                        source_id, round_id, source["name"], source["type"], now, source["as_of"], owner,
                        previous["id"] if previous else None, source["fingerprint"], source["raw_text"],
                        source["content"], source["media_type"]))
                    imported_ids.append(source_id)
                for value in values:
                    candidate = self._candidate(value, source_id, targets, aliases)
                    if live is not None:
                        self._monthly_input(candidate, value, body, now[:10], restore)
                    identity = {key: val for key, val in candidate.items() if key not in {"warnings", "target_id", "original_metric"}}
                    fingerprint = _digest(identity)
                    if existing and candidate["metric"] in {"monthly_stock", "sop_plan"}:
                        # Reimporting the same source after upgrading must match
                        # its original candidate fingerprint, including reviewed rows.
                        previous_metric = "closing_stock" if candidate["metric"] == "monthly_stock" else "inbound_forecast"
                        old_fingerprint = _digest({**identity, "metric": previous_metric})
                        if self.db.execute("SELECT 1 FROM reconcile_records WHERE source_id=? AND fingerprint=?",
                                           (source_id, old_fingerprint)).fetchone():
                            continue
                    candidate.update(id=uuid4().hex, updated_at=now, updated_by=owner)
                    cursor = self.db.execute("INSERT OR IGNORE INTO reconcile_records VALUES (?,?,?,?,?)",
                                             (candidate["id"], round_id, source_id, fingerprint, _encode(candidate)))
                    if cursor.rowcount:
                        record_ids.append(candidate["id"])
                        added += 1
            if round_id != "workspace" and self.db.execute("SELECT COUNT(*) FROM reconcile_records WHERE round_id=?", (round_id,)).fetchone()[0] > 2 * MAX_RECORDS:
                raise ValidationError("当前对账期间最多可保存 20,000 条记录。")
            if imported_ids or added:
                revision = row["revision"] + 1
                self.db.execute("UPDATE reconcile_rounds SET revision=? WHERE id=?", (revision, round_id))
                self._audit(round_id, revision, "restore" if restore else "import",
                            {"sources": imported_ids, "records": record_ids}, now, owner)
        return {**self.detail(round_id), "added_records": added, "added_sources": len(imported_ids)}

    @staticmethod
    def _monthly_input(record, raw, body, today, restore):
        month = record["period"]
        input_metric = record["metric"]
        marker = raw.get("original_metric")
        if marker in ("inbound_actual", "inbound_forecast") and input_metric in ("sop_plan", "inbound_actual", "inbound_forecast"):
            input_metric = marker
        if input_metric in ("inbound_actual", "inbound_forecast") and (marker or input_metric == "inbound_forecast"):
            record["original_metric"] = input_metric
        record["metric"] = METRIC_ALIASES.get(record["metric"], record["metric"])
        if record["granularity"] != "month":
            if restore:
                record["warnings"].append("历史资料需要核对月度数量。")
                return
            raise ValidationError("请按自然月汇总资料后导入。")
        if month:
            validate_month(month)
        day = raw.get("source_start_date")
        if day:
            try:
                valid = date.fromisoformat(day).isoformat() == day and day[:7] == month
            except (TypeError, ValueError):
                valid = False
            if not valid:
                raise ValidationError("原始日期须为对应月份的有效日期。")
            record["source_start_date"] = day
        if not month or not (month < today[:7] or day and day < today):
            return
        past_metrics = {"inbound_actual": ("inbound_actual", "sop_plan"),
                        "inbound_forecast": ("inbound_actual", "sop_plan"),
                        "supply_plan": ("supply_actual", "supply_plan"), "supply_actual": ("supply_actual", "supply_plan")}
        choices = past_metrics.get(input_metric)
        if choices:
            decision = body.get("past_actuals")
            if decision not in ("confirmed", "planned"):
                raise ValidationError("请确认已发生期间的入库或供应数量为实绩，或保留为计划。")
            record["metric"] = choices[0] if decision == "confirmed" else choices[1]
            record["past_actuals"] = decision

    @staticmethod
    def _period_in_scope(record, row):
        period = record["period"]
        if not row["start_month"] <= period[:7] <= row["end_month"]:
            return False
        if record["granularity"] == "week":
            # Whole weeks must be contained in the chosen round.
            end = (date.fromisoformat(period) + timedelta(days=6)).isoformat()
        else:
            end = period
        return end[:7] <= row["end_month"]

    @classmethod
    def _confirmation_errors(cls, record, row, labels):
        errors = validate_record(record, labels)
        if row["id"] == "workspace":
            if record["granularity"] != "month":
                errors.append("请核对并填写自然月的数量。")
        elif not errors and not cls._period_in_scope(record, row):
            errors.append("记录期间须完整落在本轮月份范围内。")
        return errors

    def update_records(self, round_id, body):
        owner, changes = _owner(body), body.get("changes")
        if not isinstance(changes, list) or not 1 <= len(changes) <= MAX_RECORDS:
            raise ValidationError("请选择要更新的记录。")
        now = stamp(self.store.clock())
        live = self._workspace_baseline() if round_id == "workspace" else None
        with self._transaction():
            row = self._round(round_id, body)
            baseline = live or self._baseline(row)
            targets = {target["id"]: target for target in baseline["targets"]}
            rules = self._rules(round_id, historical=True)
            labels = rules["metrics"]
            edits = []
            seen = set()
            for change in changes:
                if not isinstance(change, dict) or not isinstance(change.get("id"), str) or change["id"] in seen:
                    raise ValidationError("待更新记录无效或重复。")
                seen.add(change["id"])
                stored = self.db.execute("SELECT payload FROM reconcile_records WHERE round_id=? AND id=?",
                                         (round_id, change["id"])).fetchone()
                if not stored:
                    raise ValidationError("待更新记录不存在。")
                before = json.loads(stored["payload"])
                merged = {**self._canonical_record(before, historical="expected_closing" in rules["formulas"]), **change}
                record = {**before, **self._record_fields(merged), "status": merged["status"]}
                if record["status"] not in ("pending", "confirmed", "excluded"):
                    raise ValidationError("确认状态无效。")
                target = targets.get(record["target_id"])
                if record["target_id"] and target is None:
                    if record["status"] == "excluded":
                        record["target_id"] = ""
                    else:
                        raise ValidationError("所选车型不在本轮基准目录中。")
                if record["status"] == "confirmed":
                    errors = self._confirmation_errors({**record, "model": target["label"] if target else record["model"]}, row, labels)
                    if errors:
                        raise ValidationError(f"{record['source_ref']}：" + "；".join(errors))
                if record != before:
                    record.update(updated_at=now, updated_by=owner)
                    self.db.execute("UPDATE reconcile_records SET payload=? WHERE id=?", (_encode(record), record["id"]))
                    edits.append({"before": before, "after": record})
            if edits:
                revision = row["revision"] + 1
                self.db.execute("UPDATE reconcile_rounds SET revision=? WHERE id=?", (revision, round_id))
                self._audit(round_id, revision, "records", edits, now, owner)
        return self.detail(round_id)

    def source(self, round_id, source_id, *, download=False):
        with self.store.lock:
            fields = ("name,media_type,content" if download else
                      "id,name,type,created_at,as_of,owner,previous_id,raw_text,content IS NOT NULL AS has_file")
            row = self.db.execute(f"SELECT {fields} FROM reconcile_sources WHERE round_id=? AND id=?",
                                  (round_id, source_id)).fetchone()
        if not row or (download and row["content"] is None):
            raise ValidationError("资料或原始文件不存在。")
        return (row["name"], row["media_type"], row["content"]) if download else dict(row)
