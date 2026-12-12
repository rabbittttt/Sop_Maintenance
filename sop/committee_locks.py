"""Monthly model lock-order actuals for frozen committee scopes."""
from calendar import monthrange
from collections import defaultdict
from datetime import date
from unicodedata import normalize

from .source_rules import normalize_generation


UNKNOWN_CUTOFF = "monthly_source_cutoff_unknown"


def _quantity(row):
    value = row.get("value")
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and value.is_integer() and value >= 0:
        return int(value)
    return None


def _month_end(month):
    try:
        first = date.fromisoformat(month + "-01")
    except (ValueError, TypeError):
        return None
    if first.isoformat()[:7] != month:
        return None
    return first.replace(day=monthrange(first.year, first.month)[1])


class MonthlyLocks:
    def __init__(self, sales, today):
        self.today = date.fromisoformat(today)
        self.month = self.today.isoformat()[:7]
        self.rows = defaultdict(lambda: defaultdict(list))
        self.latest = {}
        for row in sales.get("model_sales", []):
            if (row.get("metric") != "locked_orders" or row.get("grain", "model_generation") != "model_generation"
                    or row.get("is_allocated") or row.get("derived") or row.get("summary_generation")):
                continue
            raw = " ".join(normalize("NFKC", row.get("generation") or "").split())
            name = normalize_generation(raw)
            month = row.get("month")
            if not name or name.endswith("汇总") or not _month_end(month) or month > self.month:
                continue
            self.rows[name, month][raw].append(row)
        for (_, month), variants in self.rows.items():
            for raw, rows in variants.items():
                if len(rows) == 1 and rows[0].get("source_id") and _quantity(rows[0]) is not None:
                    key = raw, rows[0]["source_id"]
                    self.latest[key] = max(month, self.latest.get(key, ""))

    def _status(self, row, raw, month, last_day):
        known, expected = row.get("known_days"), row.get("expected_days")
        if row.get("partial") or expected is not None and (known is None or known < expected):
            return "当月锁单覆盖不完整"
        cutoff = row.get("as_of")
        if cutoff:
            try:
                day = date.fromisoformat(cutoff)
            except (TypeError, ValueError):
                return "锁单截止日无效"
            if day < last_day or day > self.today:
                return "锁单截止日未证实月结"
        if row.get("complete") is True or cutoff and row.get("complete") is not False:
            return "已结"
        if (row.get("coverage_status") == UNKNOWN_CUTOFF and not cutoff
                and self.latest.get((raw, row.get("source_id")), "") > month):
            return "跨月重算"
        return "锁单月结未确认"

    def lookup(self, generations, month):
        last_day = _month_end(month)
        if not last_day:
            return None, "锁单月份无效"
        if month >= self.month:
            return None, "业务月份尚未结束"
        names = set(map(normalize_generation, generations))
        if not names or "" in names:
            return None, "缺少车型代际"
        total, status = 0, "已结"
        missing = 0
        seen_sources = set()
        for name in sorted(names):
            variants = self.rows.get((name, month))
            if not variants:
                missing += 1
                continue
            for raw, rows in variants.items():
                row = rows[0]
                source = row.get("source_id")
                if len(rows) != 1 or source in seen_sources or len(variants) > 1 and not source:
                    return None, "车型锁单来源重复或冲突"
                if source:
                    seen_sources.add(source)
                value = _quantity(row)
                if value is None:
                    return None, "当月车型锁单缺数"
                evidence = self._status(row, raw, month, last_day)
                if evidence not in ("已结", "跨月重算"):
                    return None, evidence
                if evidence == "跨月重算":
                    status = evidence
                total += value
        if missing:
            return None, "缺少部分代际锁单" if missing < len(names) else "缺少车型锁单"
        return total, status
