"""Read published order reports within a single SQLite snapshot. Standard library only."""
from contextlib import contextmanager, closing
from datetime import datetime
from pathlib import Path
import re
import sqlite3


_NAMES = {kind: f"鸿蒙智行{label}.xlsx" for kind, label in (
    ("small_mix", "小订选配比例分析"), ("order_mix", "大定选配比例分析"),
    ("lock_mix", "锁单选配比例分析"), ("cancel", "小订退订分析"),
    ("launch", "首销期订单节奏"), ("sku", "SKU收敛度报告"),
    ("funnel", "订单7级转化报表"), ("fee", "选配金统计"),
)}
# Tables, valid grains and fact types are fixed locally, never sourced from SQL text.
_FACTS = {
    "mix": {"day week month": ("mix",)},
    "cancel": {"day": ("cancel_day", "cancel_version"), "hour": ("cancel_hour", "cancel_version"),
               "all": ("cancel_option",)},
    "launch": {"hour day week": ("launch",)},
    "sku": {"week": ("sku", "top")},
    "funnel": {"week month": ("funnel",)},
    "fee": {"month all": ("fee_volume", "fee_rate", "fee_amount", "fee_rank")},
}
_DICTIONARIES = {"mix": ("mix_item",), "sku": ("sku_item",),
                 "fee": ("fee_rights", "fee_band", "fee_item")}


@contextmanager
def open_source(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        yield conn


def _rows(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    names = [c[0] for c in cursor.description]
    return (dict(zip(names, row)) for row in cursor)


def catalog(conn):
    """Read only published heads. Reject other formats even in explicit auto mode."""
    if not conn.execute("SELECT 1 FROM sqlite_schema WHERE name='op2_contract'").fetchone():
        raise ValueError("缺少 op2_contract，仅支持订单预处理契约 2.0")
    if [tuple(row) for row in conn.execute("SELECT major,minor FROM op2_contract")] != [(2, 0)]:
        raise ValueError("不支持的订单预处理接口版本，仅支持契约 2.0")
    records = {}
    for row in _rows(conn, "SELECT * FROM op2_current"):
        name = row["file_name"]
        if (name != _NAMES.get(row["kind"]) or name in records or not row["report_id"]
                or not re.fullmatch("[0-9a-f]{32}", row["revision"])
                or min(row["series_count"], row["period_count"], row["fact_count"]) <= 0
                or datetime.fromisoformat(row["saved_at"]) < datetime.fromisoformat(row["data_as_of"])):
            raise ValueError(f"订单报表发布目录无效 {name}")
        records[name] = row
    if len(records) != conn.execute("SELECT COUNT(*) FROM op2_head").fetchone()[0]:
        raise ValueError("订单报表发布指针不完整")
    return records


def iter_series(conn, record):
    """Stream a pinned report by series. Consume to exhaustion before publishing."""
    rid, kind = record["report_id"], record["kind"]
    family = "mix" if kind.endswith("_mix") else kind
    counts = [0, 0, 0]
    for series in _rows(conn, "SELECT * FROM op2_series WHERE report_id=? ORDER BY sort_no,series_id", (rid,)):
        sid, grain = series["series_id"], series["grain"]
        facts = next((ts for grains, ts in _FACTS[family].items() if grain in grains.split()), ())
        if not facts or (family == "launch" and not series["phase"]):
            raise ValueError(f"报表 {rid} 的序列粒度或首销期次无效")
        for table in ("period", "member", *_DICTIONARIES.get(family, ()), *facts):
            order = " ORDER BY period_no" if table == "period" else ""
            series[table] = list(_rows(conn, f"SELECT * FROM op2_{table} WHERE series_id=?" + order, (sid,)))
        if (len(series["member"]) < 2 if series["scope"] == "combined" else bool(series["member"])):
            raise ValueError(f"序列 {sid} 的合并代际成员无效")
        periods = series["period"]
        if not periods or any(p["period_key"] == "last28" and (family, grain) != ("mix", "day")
                              or grain == "all" and p["period_key"] != "total" for p in periods):
            raise ValueError(f"序列 {sid} 的时间周期无效")
        observed = {p["period_no"] for p in periods if p["status"] == "observed"}
        counts[0] += 1
        counts[1] += len(periods)
        for table in facts:
            if any(f["period_no"] not in observed for f in series[table]):
                raise ValueError(f"序列 {sid} 在未观测周期有数据")
            counts[2] += len(series[table])
        for day in series.get("cancel_day", ()):
            parts = day["small_cancel"], day["order_cancel"]
            if None in parts or day["cancelled"] != sum(parts):
                raise ValueError(f"序列 {sid} 的日度退订数量不符")
        yield series
    if counts != [record["series_count"], record["period_count"], record["fact_count"]]:
        raise ValueError(f"{record['file_name']} 报表数据不完整")
