"""Read dual order/lock stacked trend series with multi-dimension breakdowns from contract 2.0 reports."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import re
import sqlite3

from .order_reports import catalog, open_source
from .order_source import database_path
from .source_rules import normalize_generation

ORDER_REPORT = "鸿蒙智行大定选配比例分析.xlsx"
LOCK_REPORT = "鸿蒙智行锁单选配比例分析.xlsx"

DIM_PRIORITY = ("版本", "动力", "电池包", "外观", "内饰", "轮毂", "门店类型", "地理区域")
ORDER_KPIS = ("留存大定", "净大定", "大定")
LOCK_KPIS = ("交车锁单",)
GRAINS = ("day", "week", "month")
SKIP_PERIODS = frozenset({"total", "last28"})
AGG_MARKERS = ("总计", "合计", "汇总", "近28天", "last28")


def _norm_key(name: str) -> str:
    text = normalize_generation(name or "")
    text = re.sub(r"(总计|汇总|合计)\s*$", "", text)
    return re.sub(r"\s+", "", text).lower()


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


def _match_series(conn, report_id: int, grain: str, generation: str, members: tuple[str, ...]):
    rows = conn.execute(
        """SELECT series_id, scope, name FROM op2_series
           WHERE report_id=? AND grain=? AND scope IN ('generation','combined','model')
           ORDER BY CASE scope WHEN 'generation' THEN 0 WHEN 'combined' THEN 1 ELSE 2 END, sort_no, series_id""",
        (report_id, grain),
    ).fetchall()
    by_norm = defaultdict(list)
    for sid, scope, name in rows:
        by_norm[_norm_key(name)].append((sid, name))

    gen_norm = _norm_key(generation) if generation else ""
    if gen_norm and gen_norm in by_norm:
        sid, name = by_norm[gen_norm][0]
        return [sid], name

    matched_ids = []
    matched_names = []
    seen = set()
    for member in members:
        m_norm = _norm_key(member)
        if not m_norm or m_norm not in by_norm:
            continue
        sid, name = by_norm[m_norm][0]
        if sid not in seen:
            seen.add(sid)
            matched_ids.append(sid)
            matched_names.append(name)
    if matched_ids:
        return matched_ids, generation or " / ".join(matched_names)
    return [], ""


def _load_report_grain(conn, report_id: int, grain: str, generation: str, members: tuple[str, ...], kpi_priority: tuple[str, ...]):
    series_ids, subject_name = _match_series(conn, report_id, grain, generation, members)
    if not series_ids:
        return None, "", set()

    totals_by_period: dict[str, int] = defaultdict(int)
    # dim -> label -> period -> qty (for multi-series aggregation or direct share fallback)
    option_qty: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    # dim -> label -> period -> share (only used when single series provides share without quantity)
    option_share: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    option_order: dict[str, list[str]] = defaultdict(list)
    option_seen: dict[str, set[str]] = defaultdict(set)
    period_set: set[str] = set()
    all_dims: set[str] = set()
    single = len(series_ids) == 1

    for sid in series_ids:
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
                    totals_by_period[pkey] += int(qty)
                    period_set.add(pkey)
            elif item_no in opt_item_info:
                dim, label = opt_item_info[item_no]
                if qty is not None:
                    option_qty[dim][label][pkey] += int(qty)
                if single and share is not None:
                    option_share[dim][label][pkey] = float(share)

    if not period_set:
        return None, "", set()

    filled_periods = _continuous_range(list(period_set), grain)
    totals = [int(totals_by_period.get(p, 0)) for p in filled_periods]

    by_dimension: dict[str, list[dict]] = {}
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
    }, subject_name, set(by_dimension.keys())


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
            dims: set[str] = set()
            subject_name = ""

            for key, report_name, kpi_priority, bucket in (
                ("orders", ORDER_REPORT, ORDER_KPIS, orders),
                ("locks", LOCK_REPORT, LOCK_KPIS, locks),
            ):
                record = current.get(report_name)
                if not record:
                    continue
                rid = record["report_id"]
                for grain in GRAINS:
                    block, matched, block_dims = _load_report_grain(
                        conn, rid, grain, generation, members_clean, kpi_priority
                    )
                    if block:
                        bucket[grain] = block
                        dims.update(block_dims)
                        if not subject_name and matched:
                            subject_name = matched

            if not orders and not locks:
                return {}

            ordered_dims = _order_dims(dims)
            default_dim = "版本" if "版本" in ordered_dims else (ordered_dims[0] if ordered_dims else "")
            return {
                "subject": subject_name or generation,
                "dimensions": ordered_dims,
                "default_dimension": default_dim,
                "orders": orders,
                "locks": locks,
            }
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return {}
