"""Project confirmed history onto plan cells without changing the underlying plans."""
from collections import defaultdict

from .committee import _model_key
from .plan_scope import is_model_plan, plan_total
from .receipt_actuals import confirmed_quantity, receipt_indexes
from .store import receipt_status


class WorkbookQuantities:
    def __init__(self, store, sales, plans, current):
        self.plans = plans
        self.current = current
        self.models, self.versions = receipt_indexes(store, sales)
        self.receipt_months = {month for index in (self.models, self.versions) for (_, month), row in index.items()
                               if month < current and confirmed_quantity(row) is not None}
        groups = defaultdict(list)
        for p in [*sales["products"], *sales.get("generation_members", {}).get("products", [])]:
            groups[_model_key(p)].append(p)
        self.complete_ids = {key: {p["id"] for p in group if not p.get("read_only")} for key, group in groups.items()}
        self.children = defaultdict(list)
        for group in groups.values():
            if group[0].get("parent_generation"):
                self.children[group[0]["parent_generation"]].append(group)

    def complete(self, products):
        required = self.complete_ids.get(_model_key(products[0]))
        return bool(required) and required.issubset(p["id"] for p in products)

    def receipt(self, products, month, *, detail=False):
        if month >= self.current:
            return None
        product = products[0]
        if detail and not is_model_plan(product):
            return confirmed_quantity(self.versions.get((product["id"], month)))
        key = _model_key(product)
        if not detail and not self.complete(products):
            return None
        return confirmed_quantity(self.models.get((key, month)))

    def automatic(self, product, month):
        children = self.children.get(product.get("summary_generation"))
        if month in self.receipt_months and children:
            known = [value for group in children if (value := self.amount(group, month)) is not None]
            return sum(known) if known else None
        return self.plans.get((product["id"], month), {}).get("auto_sop")

    def _pending(self, products, month, *, detail=False):
        if month >= self.current:
            return False
        product = products[0]
        if detail and not is_model_plan(product):
            record = self.versions.get((product["id"], month))
        elif not detail and self.complete(products):
            record = self.models.get((_model_key(product), month))
        else:
            return False
        return bool(record and receipt_status(record["status"]) == "pending")

    @staticmethod
    def _is_receipt_override(row):
        return row.get("actual_receipt") is not None or row.get("reason") == "按实际入库量修正"

    def _has_superseded_receipt(self, products, month):
        return any(self._is_receipt_override(self.plans.get((p["id"], month), {})) for p in products)

    def amount(self, products, month, *, detail=False):
        product = products[0]
        row = self.plans.get((product["id"], month), {})
        if month not in self.receipt_months:
            if month < self.current and self._pending(products, month, detail=detail):
                if detail:
                    return None if self._is_receipt_override(row) else row.get("sop")
                if self._has_superseded_receipt(products, month):
                    return None
            return row.get("sop") if detail else plan_total(products, month, self.plans)
        actual = self.receipt(products, month, detail=detail)
        if actual is not None:
            return actual
        if detail:
            if self._pending(products, month, detail=True) and self._is_receipt_override(row):
                return None
            return row.get("sop")
        pending = self._pending(products, month, detail=False)
        if pending and self._has_superseded_receipt(products, month):
            return None
        known = []
        if not self.complete(products):
            products = [p for p in products if not is_model_plan(p)]
        for p in products:
            if is_model_plan(p):
                prow = self.plans.get((p["id"], month), {})
                direct = prow.get("sop")
                if direct is not None:
                    if pending and self._is_receipt_override(prow):
                        continue
                    return direct
                if p.get("summary_generation"):
                    return self.automatic(p, month)
            else:
                value = self.amount([p], month, detail=True)
                if value is not None:
                    known.append(value)
        return sum(known) if known else None
