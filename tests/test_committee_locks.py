import unittest

from sop.committee_locks import MonthlyLocks


GENERATION = "问界 M5 2026款"
BETA = "问界 M5 BETA 2026款"
OLD = "问界 M5 2025款"
MONTH = "2028-02"


def lock(generation=GENERATION, month=MONTH, value=40, source="main", **extra):
    return {"metric": "locked_orders", "grain": "model_generation", "generation": generation,
            "source_id": source, "month": month, "value": value,
            "coverage_status": "monthly_source_cutoff_unknown", "complete": False, **extra}


class MonthlyLocksTest(unittest.TestCase):
    def lookup(self, rows, names=(GENERATION,), month=MONTH):
        return MonthlyLocks({"model_sales": rows}, "2028-03-10").lookup(names, month)

    def test_actual_source_rollover_is_specific_to_nonempty_month_sheet_and_generation(self):
        self.assertEqual(self.lookup([lock(value=0), lock(month="2028-03", value=0)]), (0, "跨月重算"))
        for other in (lock(month="2028-03", value=None), lock(month="2028-04"), lock(OLD, month="2028-03"),
                      lock(month="2028-03", source="other"), lock(BETA, month="2028-03", source="main")):
            with self.subTest(other=other):
                self.assertIsNone(self.lookup([lock(), other])[0])
        self.assertIsNone(self.lookup([lock(month="2028-03", complete=True)], month="2028-03")[0])

    def test_explicit_completion_and_cutoff_contradictions(self):
        self.assertEqual(self.lookup([lock(value=0, complete=True)]), (0, "已结"))
        dated = lock(as_of="2028-02-29")
        del dated["complete"]
        self.assertEqual(self.lookup([dated]), (40, "已结"))
        for kwargs in ({"as_of":"2028-02-28"}, {"as_of":"2028-04-01"}, {"as_of":"bad"},
                       {"partial":True}, {"known_days":28,"expected_days":29}):
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(self.lookup([lock(complete=True, **kwargs), lock(month="2028-03")])[0])

    def test_beta_and_frozen_group_members_count_once(self):
        records = [lock(complete=True), lock(BETA, value=5, source="beta", complete=True),
                   lock(OLD, value=23, source="old"), lock(OLD, month="2028-03", source="old")]
        self.assertEqual(self.lookup(records), (45, "已结"))
        self.assertEqual(self.lookup(records, (GENERATION, OLD, BETA)), (68, "跨月重算"))
        self.assertEqual(self.lookup(records[:2], (GENERATION, OLD)), (None, "缺少部分代际锁单"))
        for duplicate in (records[0], lock(source="other", complete=True), lock(BETA, source="main", complete=True)):
            self.assertIsNone(self.lookup([records[0], duplicate])[0])
        self.assertIsNone(self.lookup([records[0], lock(BETA, source="beta", value=None)])[0])

    def test_excludes_wrong_grain_metrics_and_invalid_values(self):
        for excluded in (lock(metric="delivered"), lock(grain="version"), lock(is_allocated=True), lock(derived=True)):
            self.assertIsNone(self.lookup([excluded])[0])
        self.assertIsNone(self.lookup([lock(GENERATION + "汇总")], (GENERATION + "汇总",))[0])
        for invalid in (None, -1, True, "0", 1.5):
            self.assertIsNone(self.lookup([lock(value=invalid, complete=True)])[0])
        index = MonthlyLocks({"sales": [lock(complete=True)]}, "2028-03-10")
        self.assertIsNone(index.lookup((GENERATION,), MONTH)[0])
