"""Read dual order/lock stacked trend series with multi-dimension breakdowns from contract 2.0 reports."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from .order_reports import catalog, open_source
from .order_source import database_path
from .source_rules import normalize_generation

ORDER_REPORT = "鸿蒙智行大定选配比例分析.xlsx"
LOCK_REPORT = "鸿蒙智行锁单选配比例分析.xlsx"

DIM_PRIORITY = ("代际", "版本", "动力", "电池包", "外观", "内饰", "轮毂", "门店类型", "地理区域")
ORDER_KPIS = ("留存大定", "净大定", "大定")
LOCK_KPIS = ("交车锁单",)
GRAINS = ("day", "week", "month")
SKIP_PERIODS = frozenset({"total", "last28"})
AGG_MARKERS = ("总计", "合计", "汇总", "近28天", "last28")


def _norm_key(name: str) -> str:
    text = normalize_generation(name or "")
    text = re.sub(r"(总计|汇总|合计)\s*$", "", text)
    return re.sub(r"\s+", "", text).lower()


_REMOVABLE_STAGE_WORDS = re.compile(r"鸿蒙智行|车型|款|总计|汇总|合计", re.I)
_STAGE_SEPARATORS = re.compile(r"[\s()（）/\\_\-&]+")


def _model_key(value: str) -> str:
    text = str(value or "").strip().lower().replace("（", "(").replace("）", ")")
    text = _REMOVABLE_STAGE_WORDS.sub("", text)
    return _STAGE_SEPARATORS.sub("", text)


def _compact_text(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip().lower()


def _subject_id(name: str, kind: str) -> str:
    digest = hashlib.sha1(_compact_text(name).encode("utf-8")).hexdigest()[:10]
    return f"{kind}_{digest}"


def _workbench_base(source_dir) -> Path:
    return Path(source_dir).resolve().parent.parent


def _resolve_db_path(source_dir, env_key: str, default_parts: tuple[str, ...]) -> Path:
    base = _workbench_base(source_dir)
    configured = os.getenv(env_key, "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
    return base.joinpath(*default_parts)


def _parse_iso_day(value) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    token = raw.split(" ", 1)[0].split("T", 1)[0].replace("/", "-")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
        return None
    try:
        return date.fromisoformat(token).isoformat()
    except ValueError:
        return None


def _read_stage_annotations(source_dir, generation: str, members: tuple[str, ...], matched_name: str) -> list[dict]:
    db_path = _resolve_db_path(source_dir, "VEHICLE_CONFIG_CAMPAIGN_DB", ("database", "vehicle-config", "campaigns", "campaigns.sqlite3"))
    if not db_path.is_file():
        return []
    targets = {_model_key(n) for n in (generation, matched_name, *members) if n}
    targets.discard("")
    if not targets:
        return []
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute(
                "SELECT p.data FROM publications p "
                "JOIN draft d ON d.published_revision = p.revision WHERE d.id = 1 AND p.revision > 0"
            ).fetchone()
        finally:
            conn.close()
        if not row or not row[0]:
            return []
        data = json.loads(row[0])
        sheets = {s.get("name"): s for s in data.get("sheets", []) if isinstance(s, dict)}
        summary = sheets.get("阶段汇总") or sheets.get("车型汇总")
        rows = summary.get("rows") if isinstance(summary, dict) else None
        if not rows or len(rows) < 2:
            return []
        headers = [str(v or "").strip() for v in rows[0]]
        if "代际名" not in headers:
            return []
        events: set[tuple[str, str]] = set()
        for values in rows[1:]:
            rec = dict(zip(headers, values))
            primary = str(rec.get("代际名") or "").strip()
            secondary = str(rec.get("二级代际名") or "").strip()
            if not primary and not secondary:
                continue
            if _model_key(primary) not in targets and _model_key(secondary) not in targets:
                continue
            stage_name = secondary or primary
            for field, label in (("小订开始日期", "小订开始"), ("开始大定日期", "大定开始"), ("首销结束日期", "首销结束")):
                iso_day = _parse_iso_day(rec.get(field))
                if iso_day:
                    events.add((iso_day, f"{stage_name} {label}"))
        return [{"date": day, "text": text, "source": "stage"} for day, text in sorted(events)]
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return []


def _read_shared_annotations(source_dir, generation: str, members: tuple[str, ...], matched_name: str) -> list[dict]:
    db_path = _resolve_db_path(source_dir, "ORDERIQ_ANNOTATIONS_DB", ("database", "orderiq", "annotations", "annotations.sqlite3"))
    if not db_path.is_file():
        return []
    allowed: set[str] = {"*", "鸿蒙智行", _compact_text("鸿蒙智行"), _subject_id("鸿蒙智行", "group")}
    for name in (generation, matched_name, *members):
        clean = (name or "").strip()
        if not clean:
            continue
        allowed.add(clean)
        allowed.add(_compact_text(clean))
        allowed.add(_subject_id(clean, "generation"))
        brand_match = re.match(r"^([\u4e00-\u9fff]{1,3}界)", clean)
        if brand_match:
            brand = brand_match.group(1)
            allowed.add(brand)
            allowed.add(_compact_text(brand))
            allowed.add(_subject_id(brand, "brand"))
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute(
                "SELECT id, date, subject, text FROM annotations ORDER BY date, created_at, id"
            ).fetchall()
        finally:
            conn.close()
        result = []
        for ann_id, ann_date, ann_subject, ann_text in rows:
            subj = str(ann_subject or "").strip()
            day = _parse_iso_day(ann_date)
            text = str(ann_text or "").strip()
            if not day or not text:
                continue
            if subj in allowed or _compact_text(subj) in allowed:
                result.append({"id": ann_id, "date": day, "subject": subj, "text": text, "source": "user"})
        return result
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return []


def _is_regular_period(key: str, grain: str) -> bool:
    if not key or key.lower() in SKIP_PERIODS:
        return False
    if any(marker in key for marker in AGG_MARKERS):
        return False
    if grain == "day":
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", key))
    if grain == "week":
        return bool(re.fullmatch(r"\d{4}-W\d{2}", key, re.I))
    if grain == "month":
        return bool(re.fullmatch(r"\d{4}-\d{2}", key))
    return False


def _next_period(key: str, grain: str) -> str | None:
    if grain == "day":
        try:
            return (date.fromisoformat(key) + timedelta(days=1)).isoformat()
        except ValueError:
            return None
    if grain == "month":
        try:
            year, month = int(key[:4]), int(key[5:7])
            return f"{year + 1:04d}-01" if month == 12 else f"{year:04d}-{month + 1:02d}"
        except ValueError:
            return None
    if grain == "week":
        m = re.fullmatch(r"(\d{4})-W(\d{2})", key, re.I)
        if not m:
            return None
        try:
            monday = date.fromisocalendar(int(m[1]), int(m[2]), 1)
            nxt = monday + timedelta(days=7)
            iso = nxt.isocalendar()
            return f"{iso.year:04d}-W{iso.week:02d}"
        except ValueError:
            return None
    return None


def _continuous_range(keys: list[str], grain: str, limit: int = 800) -> list[str]:
    ordered = sorted(set(keys))
    if len(ordered) <= 1:
        return ordered
    result = [ordered[0]]
    cur = ordered[0]
    target = ordered[-1]
    steps = 0
    while cur < target and steps < limit:
        nxt = _next_period(cur, grain)
        if not nxt or nxt <= cur:
            break
        result.append(nxt)
        cur = nxt
        steps += 1
    if cur < target:
        return ordered
    return result


def _order_dims(dims: set[str]) -> list[str]:
    rank = {d: i for i, d in enumerate(DIM_PRIORITY)}
    return sorted(dims, key=lambda d: (rank.get(d, len(DIM_PRIORITY)), d))


_LEGACY_AGGREGATES = {
    ("问界", "F2N"): "M9&M9U",
    ("尊界", "X6M"): "V680&V800",
    ("尚界", "SHB"): "Z7&Z7T",
    ("享界", "X4"): "S9&S9T",
}


def _aggregate_members(name: str) -> list[str]:
    clean = re.sub(r"(?:汇总|总计|合计)$", "", str(name or "").strip()).strip()
    match = re.fullmatch(r"(\S+?界)\s*(.+?)(?:\s*(20\d{2}\s*款))?", clean)
    if not match:
        return []
    brand, models, year = match.groups()
    pair = _LEGACY_AGGREGATES.get((brand, models), models).split("&")
    if len(pair) != 2 or not all(part.strip() for part in pair):
        return []
    members = []
    for part in pair:
        model = part.strip()
        if brand == "问界" and model == "M9U":
            model = "M9 Ultimate"
        members.append(" ".join(filter(None, (brand, model, year))))
    return members


def _read_series_members(conn, series_id: int) -> list[str]:
    try:
        rows = conn.execute(
            "SELECT name FROM op2_member WHERE series_id=? ORDER BY rowid",
            (series_id,),
        ).fetchall()
        return [str(r[0]).strip() for r in rows if r and str(r[0] or "").strip()]
    except sqlite3.OperationalError:
        return []


def _match_series(conn, report_id: int, grain: str, generation: str, members: tuple[str, ...]):
    rows = conn.execute(
        """SELECT series_id, scope, name FROM op2_series
           WHERE report_id=? AND grain=? AND scope IN ('generation','combined','model')
           ORDER BY CASE scope WHEN 'generation' THEN 0 WHEN 'combined' THEN 1 ELSE 2 END, sort_no, series_id""",
        (report_id, grain),
    ).fetchall()
    by_norm = defaultdict(list)
    for sid, scope, name in rows:
        by_norm[_norm_key(name)].append((sid, name, scope))

    gen_norm = _norm_key(generation) if generation else ""
    if gen_norm and gen_norm in by_norm:
        sid, name, scope = by_norm[gen_norm][0]
        if scope == "combined":
            member_names = _read_series_members(conn, sid) or list(members) or _aggregate_members(name)
            return [(sid, name, scope)], name, True, member_names
        return [(sid, name, scope)], name, False, []

    candidates = list(members) if members else _aggregate_members(generation)
    matched: list[tuple[int, str, str]] = []
    seen = set()
    for member in candidates:
        m_norm = _norm_key(member)
        if not m_norm or m_norm not in by_norm:
            continue
        sid, name, scope = by_norm[m_norm][0]
        if sid not in seen:
            seen.add(sid)
            matched.append((sid, name, scope))
    if matched:
        is_combined = len(matched) >= 2 or len(members) >= 2
        member_names = [m_name for _, m_name, _ in matched] if is_combined else []
        return matched, generation or " / ".join(m_name for _, m_name, _ in matched), is_combined, member_names
    return [], "", False, []


def _load_member_kpi_totals(conn, report_id: int, grain: str, member_names: list[str], kpi_priority: tuple[str, ...]) -> list[tuple[str, dict[str, int]]]:
    rows = conn.execute(
        """SELECT series_id, name FROM op2_series
           WHERE report_id=? AND grain=? AND scope IN ('generation','model')
           ORDER BY CASE scope WHEN 'generation' THEN 0 ELSE 1 END, sort_no, series_id""",
        (report_id, grain),
    ).fetchall()
    by_norm = defaultdict(list)
    for sid, name in rows:
        by_norm[_norm_key(name)].append((sid, name))

    result: list[tuple[str, dict[str, int]]] = []
    for m_name in member_names:
        m_norm = _norm_key(m_name)
        if not m_norm or m_norm not in by_norm:
            continue
        sid, resolved_name = by_norm[m_norm][0]
        periods = {
            pno: pkey
            for pno, pkey in conn.execute(
                "SELECT period_no, period_key FROM op2_period WHERE series_id=? AND status='observed'",
                (sid,),
            )
            if _is_regular_period(pkey, grain)
        }
        if not periods:
            continue
        kpi_item_by_dim = {
            dim: item_no
            for item_no, dim in conn.execute(
                "SELECT item_no, dimension FROM op2_mix_item WHERE series_id=? AND role='kpi' ORDER BY item_no",
                (sid,),
            )
        }
        chosen_kpi = next((kpi_item_by_dim[k] for k in kpi_priority if k in kpi_item_by_dim), None)
        if chosen_kpi is None:
            continue
        m_totals: dict[str, int] = defaultdict(int)
        for pno, qty in conn.execute(
            "SELECT period_no, quantity FROM op2_mix WHERE series_id=? AND item_no=?",
            (sid, chosen_kpi),
        ):
            pkey = periods.get(pno)
            if pkey and qty is not None:
                m_totals[pkey] += int(qty)
        result.append((resolved_name or m_name, dict(m_totals)))
    return result


def _load_report_grain(conn, report_id: int, grain: str, generation: str, members: tuple[str, ...], kpi_priority: tuple[str, ...]):
    matched_series, subject_name, is_combined, member_names = _match_series(conn, report_id, grain, generation, members)
    if not matched_series:
        return None, "", set(), False

    totals_by_period: dict[str, int] = defaultdict(int)
    member_kpi_rows: list[tuple[str, dict[str, int]]] = []
    # dim -> label -> period -> qty (for multi-series aggregation or direct share fallback)
    option_qty: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    # dim -> label -> period -> share (only used when single series provides share without quantity)
    option_share: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    option_order: dict[str, list[str]] = defaultdict(list)
    option_seen: dict[str, set[str]] = defaultdict(set)
    period_set: set[str] = set()
    all_dims: set[str] = set()
    single = len(matched_series) == 1

    for sid, m_name, _scope in matched_series:
        periods = {
            pno: pkey
            for pno, pkey in conn.execute(
                "SELECT period_no, period_key FROM op2_period WHERE series_id=? AND status='observed'",
                (sid,),
            )
            if _is_regular_period(pkey, grain)
        }
        if not periods:
            continue

        items = conn.execute(
            "SELECT item_no, role, dimension, label FROM op2_mix_item WHERE series_id=? ORDER BY item_no",
            (sid,),
        ).fetchall()
        kpi_item_by_dim: dict[str, int] = {}
        opt_item_info: dict[int, tuple[str, str]] = {}
        for item_no, role, dim, label in items:
            if role == "kpi":
                kpi_item_by_dim[dim] = item_no
            elif role == "option" and dim and label:
                opt_item_info[item_no] = (dim, label)
                all_dims.add(dim)
                if label not in option_seen[dim]:
                    option_seen[dim].add(label)
                    option_order[dim].append(label)

        chosen_kpi = next((kpi_item_by_dim[k] for k in kpi_priority if k in kpi_item_by_dim), None)
        if chosen_kpi is None:
            continue

        series_kpi_totals: dict[str, int] = defaultdict(int)
        mix_rows = conn.execute(
            "SELECT period_no, item_no, quantity, share FROM op2_mix WHERE series_id=?",
            (sid,),
        ).fetchall()
        for pno, item_no, qty, share in mix_rows:
            pkey = periods.get(pno)
            if not pkey:
                continue
            if item_no == chosen_kpi:
                if qty is not None:
                    q_int = int(qty)
                    totals_by_period[pkey] += q_int
                    series_kpi_totals[pkey] += q_int
                    period_set.add(pkey)
            elif item_no in opt_item_info:
                dim, label = opt_item_info[item_no]
                if qty is not None:
                    option_qty[dim][label][pkey] += int(qty)
                if single and share is not None:
                    option_share[dim][label][pkey] = float(share)
        if not single:
            member_kpi_rows.append((m_name, dict(series_kpi_totals)))

    if not period_set:
        return None, "", set(), is_combined

    filled_periods = _continuous_range(list(period_set), grain)
    totals = [int(totals_by_period.get(p, 0)) for p in filled_periods]

    by_dimension: dict[str, list[dict]] = {}
    if is_combined:
        if single and len(member_names) >= 2:
            member_kpi_rows = _load_member_kpi_totals(conn, report_id, grain, member_names, kpi_priority)
        if len(member_kpi_rows) >= 2:
            denoms = [sum(m_totals.get(p, 0) for _, m_totals in member_kpi_rows) for p in filled_periods]
            gen_series = []
            for m_name, m_totals in member_kpi_rows:
                vals = [
                    0.0 if (totals[idx] <= 0 or denoms[idx] <= 0) else round(m_totals.get(p, 0) / denoms[idx], 6)
                    for idx, p in enumerate(filled_periods)
                ]
                gen_series.append({"name": m_name, "values": vals})
            by_dimension["代际"] = gen_series

    for dim in _order_dims(all_dims):
        labels = option_order.get(dim, [])
        if not labels:
            continue
        series_list = []
        # Precompute denominator per period from option quantities when available.
        qty_denoms = []
        for p in filled_periods:
            d_sum = sum(option_qty[dim][lbl].get(p, 0) for lbl in labels)
            qty_denoms.append(d_sum)
        for lbl in labels:
            vals = []
            has_nonzero = False
            for idx, p in enumerate(filled_periods):
                total_p = totals[idx]
                q_denom = qty_denoms[idx]
                if total_p <= 0:
                    vals.append(0.0)
                elif q_denom > 0:
                    v = round(option_qty[dim][lbl].get(p, 0) / q_denom, 6)
                    vals.append(v)
                    if v > 0:
                        has_nonzero = True
                elif single and p in option_share[dim][lbl]:
                    v = round(option_share[dim][lbl][p], 6)
                    vals.append(v)
                    if v > 0:
                        has_nonzero = True
                else:
                    vals.append(0.0)
            if has_nonzero or len(labels) <= 8:
                series_list.append({"name": lbl, "values": vals})
        if series_list:
            by_dimension[dim] = series_list

    return {
        "periods": filled_periods,
        "totals": totals,
        "by_dimension": by_dimension,
    }, subject_name, set(by_dimension.keys()), is_combined


def read_order_trend(source_dir, generation: str, members: tuple[str, ...] | list[str] = ()) -> dict:
    """Return dual order & lock stacked trend data across day/week/month and all dimensions."""
    generation = (generation or "").strip()
    members_clean = tuple(m.strip() for m in (members or ()) if isinstance(m, str) and m.strip())[:20]
    if (not generation and not members_clean) or len(generation) > 250:
        return {}
    if any(len(m) > 250 for m in members_clean):
        return {}

    db_path = database_path(source_dir)
    if not db_path.is_file():
        return {}

    try:
        with open_source(db_path) as conn:
            current = catalog(conn)
            orders: dict[str, dict] = {}
            locks: dict[str, dict] = {}
            orders_dims: set[str] = set()
            locks_dims: set[str] = set()
            is_combined = False
            subject_name = ""

            for key, report_name, kpi_priority, bucket, dim_bucket in (
                ("orders", ORDER_REPORT, ORDER_KPIS, orders, orders_dims),
                ("locks", LOCK_REPORT, LOCK_KPIS, locks, locks_dims),
            ):
                record = current.get(report_name)
                if not record:
                    continue
                rid = record["report_id"]
                for grain in GRAINS:
                    block, matched, block_dims, grain_combined = _load_report_grain(
                        conn, rid, grain, generation, members_clean, kpi_priority
                    )
                    if block:
                        bucket[grain] = block
                        dim_bucket.update(block_dims)
                        if grain_combined:
                            is_combined = True
                        if not subject_name and matched:
                            subject_name = matched

            if not orders and not locks:
                return {}

            ordered_orders_dims = _order_dims(orders_dims)
            ordered_locks_dims = _order_dims(locks_dims)
            ordered_dims = _order_dims(orders_dims | locks_dims)
            if is_combined and "代际" in ordered_orders_dims:
                orders_default_dim = "代际"
            else:
                orders_default_dim = "版本" if "版本" in ordered_orders_dims else (ordered_orders_dims[0] if ordered_orders_dims else "")
            locks_default_dim = (
                "动力" if "动力" in ordered_locks_dims
                else ("版本" if "版本" in ordered_locks_dims else (ordered_locks_dims[0] if ordered_locks_dims else ""))
            )
            resolved_subject = subject_name or generation
            stage_annotations = _read_stage_annotations(source_dir, generation, members_clean, resolved_subject)
            shared_annotations = _read_shared_annotations(source_dir, generation, members_clean, resolved_subject)
            return {
                "subject": resolved_subject,
                "is_combined": is_combined,
                "dimensions": ordered_dims,
                "default_dimension": orders_default_dim,
                "orders_dimensions": ordered_orders_dims,
                "orders_default_dimension": orders_default_dim,
                "locks_dimensions": ordered_locks_dims,
                "locks_default_dimension": locks_default_dim,
                "orders": orders,
                "locks": locks,
                "stage_annotations": stage_annotations,
                "annotations": shared_annotations,
            }
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return {}
