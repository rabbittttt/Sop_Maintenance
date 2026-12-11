"""Project confirmed history onto plan cells without changing the underlying plans."""
from collections import defaultdict

from .committee import _model_key
from .plan_scope import is_model_plan, plan_total
from .receipt_actuals import confirmed_quantity, receipt_indexes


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

    def amount(self, products, month, *, detail=False):
        product = products[0]
        row = self.plans.get((product["id"], month), {})
        if month not in self.receipt_months:
            return row.get("sop") if detail else plan_total(products, month, self.plans)
        actual = self.receipt(products, month, detail=detail)
        if actual is not None:
            return actual
        if detail:
            return row.get("sop")
        known = []
        if not self.complete(products):
            products = [p for p in products if not is_model_plan(p)]
        for p in products:
            if is_model_plan(p):
                direct = self.plans.get((p["id"], month), {}).get("sop")
                if direct is not None:
                    return direct
                if p.get("summary_generation"):
                    return self.automatic(p, month)
            else:
                value = self.amount([p], month, detail=True)
                if value is not None:
                    known.append(value)
        return sum(known) if known else None
