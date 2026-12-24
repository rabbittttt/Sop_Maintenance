"""Project order subjects and replay historical vehicle configuration snapshots."""
from contextlib import closing
from functools import lru_cache
import json
import sqlite3
import hashlib
import os
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from .paths import PROJECT_ROOT, project_path
from .order_identity import brand_of, clean_text, model_year, YEAR

RULES_DB_PATH = Path("database/vehicle-config/rules/rules.sqlite3")
MODES = {"detail", "summary"}


class MergeRuleError(ValueError):
    pass


def normalize_generation(value):
    """Normalize labels for matching only; source identities remain unchanged."""
    return _normalized_label(str(value or ""))


@lru_cache(maxsize=2048)
def _normalized_label(value):
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"(20\d{2}款)\s*BETA(?=$|[\s_\-–—]|汇总$)", r"\1", value, flags=re.I)
    value = re.sub(r"[\s_\-–—]*[\(\[\{]\s*BETA\s*[\)\]\}][\s_\-–—]*", " ", value, flags=re.I)
    value = re.sub(r"(^|[\s_\-–—])BETA(?=$|[\s_\-–—])[\s_\-–—]*", " ", value, flags=re.I)
    return " ".join(value.split())


def generation_model_key(value):
    """Read a brand/model pair from a shared-rule generation, retaining its year elsewhere."""
    brand, _, model = normalize_generation(value).partition(" ")
    model = re.sub(r"\s+20\d{2}款.*$", "", model).removesuffix("汇总").strip()
    return brand, model


def _product_model_key(product):
    return tuple(normalize_generation(product.get(field)) for field in ("brand", "model"))


def generation_display_model(generation, model=None):
    """Keep year/qualifiers in the visible model; never change source identities."""
    return _display_label(normalize_generation(generation), None if model is None else str(model or ""))


@lru_cache(maxsize=2048)
def _display_label(raw, model):
    brand = brand_of(raw)
    source_model = raw.removeprefix(brand).removesuffix("汇总").strip()
    year = YEAR.search(source_model)
    if year:
        source_model = clean_text(YEAR.sub(lambda m: " " + m[0][:4] + "款", source_model))
        if model == model_year(raw, brand)[0]:
            return source_model
    model = normalize_generation(model) if model is not None else source_model
    suffix = re.search(r"(?:^|\s)(20\d{2}款.*)$", source_model)
    if not suffix:
        return model.removesuffix("汇总").strip()
    base = re.sub(r"(?:^|\s)20\d{2}款.*$", "", model).removesuffix("汇总").strip()
    return " ".join(part for part in (base, suffix.group(1)) if part)


def product_display_model(product):
    model = product.get("catalog_model", product.get("model", ""))
    labels = list(dict.fromkeys(generation_display_model(generation, model)
                               for generation in _generations(product)))
    return " / ".join(labels) if labels else normalize_generation(model)


def catalog_model_input(value, product):
    """Compare editable labels without their source-owned year annotation."""
    label = normalize_generation(value)
    suffixes = {match.group(1).removesuffix("汇总").strip()
                for generation in _generations(product)
                if (match := re.search(r"(?:^|\s)(20\d{2}款.*)$", normalize_generation(generation)))}
    if len(suffixes) == 1:
        suffix = next(iter(suffixes))
        if label.endswith(" " + suffix):
            return label[:-len(suffix)].strip()
    return label


def _declared_generations(product):
    """A manual label is a generation only when it explicitly names a year."""
    generations = _generations(product)
    if generations:
        return {normalize_generation(generation) for generation in generations}
    brand, model = _product_model_key(product)
    if re.search(r"(?:^|\s)20\d{2}款", model):
        return {normalize_generation(f"{brand} {model}")}
    return set()


def _group_candidates(product, member_owners):
    """Use only declared complete generations, with BETA as a same-year alias."""
    generations = _declared_generations(product)
    if not generations:
        return set()
    matches = {member_owners[generation] for generation in generations if generation in member_owners}
    unmapped = generations - member_owners.keys()
    if matches and unmapped:
        raise MergeRuleError("该版本已关联多个代际，只有部分代际属于当前汇总组；请先核对已关联来源并拆分跨代际记录："
                             + "、".join(sorted(generations)))
    return matches


def _display_labels(data):
    result = dict(data)
    if "products" in data:
        result["products"] = []
        for product in data["products"]:
            brand, model = _product_model_key(product)
            catalog_model = product.get("catalog_model", product.get("model", ""))
            model = product_display_model(product)
            item = {**product, "brand": brand, "model": model, "catalog_model": catalog_model}
            if (brand, model) != (product.get("brand"), product.get("model")):
                item["name"] = " ".join((brand, model, str(product.get("version") or ""))).strip()
            result["products"].append(item)
    if "model_sales" in data:
        result["model_sales"] = [{**row, "brand": normalize_generation(row.get("brand")),
                                  "model": generation_display_model(row.get("generation"), row.get("model", ""))}
                                 if "brand" in row or "model" in row else dict(row)
                                 for row in data["model_sales"]]
    return result


def load_merge_rules(path=None):
    """Read published vehicle configuration (state 2) in a fresh SQLite snapshot."""
    base = project_path(PROJECT_ROOT, os.environ.get("PLANHUB_DATA_ROOT") or "../工作台数据")
    path = project_path(PROJECT_ROOT, path or os.environ.get("SOP_VEHICLE_RULES_DB") or base / RULES_DB_PATH)
    label = str(path)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT data FROM state WHERE id=2").fetchone()
        if row is None:
            raise ValueError("车型配置尚无已发布规则")
        rows = json.loads(row[0])["merge_groups"]
        if not isinstance(rows, list):
            raise ValueError("已发布的代际合并规则格式无效")
        pairs = [(item["name"], item["members"]) for item in rows]
        groups, owners, normalized_summaries = {}, {}, set()
        for summary, members in pairs:
            if not isinstance(summary, str) or not summary.strip():
                raise ValueError("汇总代际名称不能为空")
            summary = summary.strip()
            summary_key = normalize_generation(summary)
            if not summary_key or summary_key in normalized_summaries:
                raise ValueError(f"汇总代际重复：{summary}")
            normalized_summaries.add(summary_key)
            if not isinstance(members, (list, tuple)) or not members:
                raise ValueError(f"汇总代际缺少单代际列表：{summary}")
            normalized = []
            for member in members:
                if not isinstance(member, str) or not member.strip():
                    raise ValueError(f"单代际名称不能为空：{summary}")
                member = member.strip()
                member_key = normalize_generation(member)
                if not member_key or member_key in owners:
                    raise ValueError(f"单代际重复归属：{member}")
                normalized.append(member)
                owners[member_key] = summary
            groups[summary] = normalized
        if normalized_summaries & set(owners):
            raise ValueError("汇总代际不能同时作为单代际成员，不能嵌套或循环汇总")
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError) as error:
        raise MergeRuleError(f"无法读取汇总代际规则 {label}：{error}。请恢复有效配置后重试。") from error
    return {"groups": groups, "signature": hashlib.sha256(json.dumps(groups, sort_keys=True, ensure_ascii=False).encode()).hexdigest(), "config_path": label}


def _generations(product):
    values = [product.get("generation"), product.get("source_generation"),
              *(product.get("source_generations") or [])]
    return list(dict.fromkeys(str(value).strip() for value in values if value and str(value).strip()))


def summary_names(rules):
    names = {normalize_generation(name) for name in rules["groups"]}
    if "subjects" in rules:
        return names
    members = {normalize_generation(member) for group in rules["groups"].values() for member in group}
    # Older source workbooks omit the conventional summary suffix in sheet names.
    names.update(name.removesuffix("汇总").strip() for name in tuple(names)
                 if name.endswith("汇总") and name.removesuffix("汇总").strip() not in members)
    return names


def is_summary_generation(value, rules=None):
    return normalize_generation(value) in summary_names(rules or load_merge_rules())


def is_summary_product(product, rules=None):
    rules = rules or load_merge_rules()
    generations = _generations(product)
    return bool(generations) and all(is_summary_generation(value, rules) for value in generations)


def select_generation_sources(data, mode="detail", rules=None, excluded_ids=None):
    """Filter a copy by one exclusive view. Ungrouped and manual products remain."""
    if not isinstance(mode, str) or mode not in MODES:
        raise MergeRuleError("代际视图只能选择单代际或汇总代际。")
    rules = rules or load_merge_rules()
    groups = rules["groups"]
    blocked = ({normalize_generation(value) for value in rules["_excluded_generations"]} if "_excluded_generations" in rules else summary_names(rules)) if mode == "detail" else {normalize_generation(member) for members in groups.values() for member in members}
    removed = set(excluded_ids or ())
    removed.update(product["id"] for product in data.get("products", [])
                   if _generations(product) and all(normalize_generation(g) in blocked for g in _generations(product)))
    result = dict(data)
    if "products" in data:
        products = []
        for product in data["products"]:
            if product["id"] in removed:
                continue
            item = dict(product)
            actual = [g for g in _generations(product) if normalize_generation(g) not in blocked]
            if "source_generations" in item:
                item["source_generations"] = [g for g in item["source_generations"] if normalize_generation(g) not in blocked]
            for field in ("generation", "source_generation"):
                if normalize_generation(item.get(field)) in blocked and actual:
                    item[field] = actual[0]
            products.append(item)
        result["products"] = products
    for field in ("sales", "model_sales"):
        if field in data:
            result[field] = [row for row in data[field]
                             if row.get("product_id") not in removed and normalize_generation(row.get("generation")) not in blocked]
    if "sources" in data:
        result["sources"] = [source for source in data["sources"] if not isinstance(source, dict)
                             or normalize_generation(str(source.get("sheet", "")).removesuffix("by月")) not in blocked]
    for field in ("reference", "version_reference"):
        if isinstance(data.get(field), dict):
            result[field] = select_generation_sources(data[field], mode, rules, removed)
    return result


def exclude_summary_sources(data, excluded_ids=None):
    """Compatibility entry point for callers requesting the single-generation view."""
    return select_generation_sources(data, "detail", excluded_ids=excluded_ids)


def _sum_known(values):
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def order_source_view(data, rules):
    """Keep current order subjects, including their own aggregate observations."""
    subjects = rules["subjects"]
    removed = set()
    products = []
    for product in data.get("products", []):
        name = product.get("generation") or product.get("source_generation")
        if (product.get("source_backed") and (name not in subjects or not product.get("source_present", True))
                or name and "beta" in name.casefold()):
            removed.add(product["id"])
            continue
        if product.get("subject_id") and name:
            # A persisted plan may still reference an old spelling of the same source.
            product = {**product, "source_generations": [name]}
        products.append(product)
    result = (select_generation_sources(data, rules={"groups": {}, "_excluded_generations": ()}, excluded_ids=removed)
              if removed else dict(data))
    result["products"] = products
    if "option_mix_sheets" in result:
        result["option_mix_sheets"] = {name: sheet for name, sheet in result["option_mix_sheets"].items()
                                       if name in subjects}
    if "model_sales" in result:
        result["model_sales"] = [row for row in result["model_sales"] if row.get("generation") in subjects]
    return result


def _order_summary(result, raw, groups, owners, products):
    """Use the combined subject's own versions and quantities, even when members differ."""
    versions = defaultdict(list)
    for product in products:
        if product["id"] in owners:
            label = product.get("configuration") or product["version"]
            versions[owners[product["id"]], label].append(product["id"])
    ids = set()
    for item in raw.get("products", []):
        name = item.get("generation")
        if name not in groups or item.get("summary_generation"):
            continue
        label = item.get("configuration") or item["version"]
        ids.add(item["id"])
        result["products"].append({**item, "read_only": True, "summary_generation": name,
                                   "member_generations": groups[name], "member_product_ids": versions[name, label]})
    result["sales"].extend(row for row in raw.get("sales", []) if row["product_id"] in ids)
    result["model_sales"].extend(row for row in raw.get("model_sales", []) if row.get("generation") in groups)
    for field in ("reference", "version_reference"):
        if isinstance(raw.get(field), dict):
            result[field] = {**raw[field], "sales": [row for row in raw[field].get("sales", [])
                                                     if row.get("product_id") not in owners]}
    return result, []


def project_generation_sources(data, mode, rules, known_summaries=()):
    """Project current lock subjects, or derive summaries for pre-order snapshots."""
    from .plan_scope import is_model_plan
    if not isinstance(mode, str) or mode not in MODES:
        raise MergeRuleError("代际视图只能选择单代际或汇总代际。")
    if "subjects" in rules:
        data = order_source_view(data, rules)
        known_summaries = ()
    # History only remembers known summary identities, never old memberships.
    # Current membership always comes from the newly read shared file.
    current_members = {normalize_generation(member) for members in rules["groups"].values() for member in members}
    excluded = summary_names(rules) | ({normalize_generation(name) for name in known_summaries} - current_members)
    augmented = {**rules, "_excluded_generations": excluded}
    detail = _display_labels(select_generation_sources(data, "detail", augmented))
    groups = rules["groups"]
    warnings = []
    if mode == "detail":
        return detail, warnings
    products = detail.get("products", [])
    owners = {}
    normalized_groups = {name: {normalize_generation(member) for member in members} for name, members in groups.items()}
    member_owners = {member: name for name, members in normalized_groups.items() for member in members}
    for product in products:
        matches = _group_candidates(product, member_owners)
        if len(matches) > 1:
            raise MergeRuleError(f"版本跨多个汇总组关联，无法避免重复合计：{product.get('model', '')} {product.get('version', '')}")
        if matches:
            owners[product["id"]] = next(iter(matches))
    model_owners = {}
    for index, row in enumerate(detail.get("model_sales", [])):
        matches = _group_candidates(row, member_owners)
        if len(matches) > 1:
            raise MergeRuleError(f"车型锁单跨多个汇总组关联，无法避免重复合计：{row.get('generation') or row.get('model', '')}")
        if matches:
            model_owners[index] = next(iter(matches))
    result = dict(detail)
    result["products"] = [p for p in products if p["id"] not in owners]
    result["sales"] = [row for row in detail.get("sales", []) if row.get("product_id") not in owners]
    result["model_sales"] = [row for index, row in enumerate(detail.get("model_sales", [])) if index not in model_owners]
    if "subjects" in rules:
        return _order_summary(result, _display_labels(data), groups, owners, products)
    by_id = {p["id"]: p for p in products}
    for summary, members in groups.items():
        selected = [p for p in products if owners.get(p["id"]) == summary]
        present = {generation for product in selected for generation in _declared_generations(product)}
        missing = [member for member in members if normalize_generation(member) not in present]
        if missing:
            warnings.append(f"{summary} 缺少单代际目录：{'、'.join(missing)}；未补0。")
        versions = defaultdict(list)
        for product in selected:
            versions[product.get("version", "未命名版本")].append(product["id"])
        brand = normalize_generation(summary).partition(" ")[0]
        model = generation_display_model(summary)
        for version, ids in versions.items():
            pid = "group_" + hashlib.sha256((summary + "\x1f" + version).encode()).hexdigest()[:20]
            result["products"].append({"id": pid, "brand": brand, "model": model, "version": version,
                "name": f"{brand} {model} {version}", "generation": summary, "source_generation": summary,
                "source_generations": [summary], "source_ids": [], "source_backed": False,
                "source_present": any(by_id[item].get("source_present", True) for item in ids),
                "active": any(by_id[item].get("active", True) for item in ids), "revision": 0,
                "read_only": True, "member_product_ids": ids, "summary_generation": summary,
                "member_generations": list(members), "missing_member_generations": missing,
                "start_month": None, "end_month": None})
            if all(is_model_plan(by_id[item]) for item in ids):
                result["products"][-1].update(plan_level="model", model_member_product_ids=[p["id"] for p in selected])
            grouped = defaultdict(list)
            for row in detail.get("sales", []):
                if row.get("product_id") in ids:
                    grouped[(row["month"], row["metric"])].append(row.get("value"))
            for (month, metric), values in grouped.items():
                result["sales"].append({"product_id": pid, "month": month, "metric": metric,
                                        "value": _sum_known(values), "derived": True})
        model_rows = defaultdict(list)
        for index, row in enumerate(detail.get("model_sales", [])):
            if model_owners.get(index) == summary:
                # BETA and standard source rows are distinct contributions.
                # Never key quantities by a normalized label and overwrite one.
                model_rows[(row["month"], row["metric"])].append(row)
        for (month, metric), rows in model_rows.items():
            known = {generation for row in rows if row.get("value") is not None
                     for generation in _declared_generations(row)}
            result["model_sales"].append({"brand": brand, "model": model, "generation": summary,
                "month": month, "metric": metric, "value": _sum_known(row.get("value") for row in rows), "derived": True,
                "known_generations": sum(normalize_generation(member) in known for member in members),
                "total_generations": len(members)})
    # Reference drilldowns follow the same scope and cannot reintroduce members.
    for field in ("reference", "version_reference"):
        if isinstance(result.get(field), dict):
            result[field] = {**result[field], "sales": [row for row in result[field].get("sales", [])
                                                       if row.get("product_id") not in owners]}
    return result, warnings


def project_generation_hierarchy(data, rules, known_summaries=()):
    """Keep one summary layer and expose its single-generation members separately."""
    from .plan_scope import is_model_plan
    parents = {p["summary_generation"]: p for p in data.get("products", [])
               if p.get("summary_generation") in rules["groups"] and not p.get("read_only")}
    base = {**data, "products": [p for p in data.get("products", []) if not p.get("summary_generation")]}
    detail, _ = project_generation_sources(base, "detail", rules, known_summaries)
    result, warnings = project_generation_sources(base, "summary", rules, known_summaries)
    owners = {normalize_generation(member): name for name, members in rules["groups"].items() for member in members}
    grouped = {name: [] for name in rules["groups"]}
    members = []
    for product in detail.get("products", []):
        matches = _group_candidates(product, owners)
        if len(matches) > 1:
            raise MergeRuleError("一个版本不能同时属于多个汇总代际。")
        if matches:
            name = next(iter(matches))
            item = {**product, "parent_generation": name}
            grouped[name].append(item)
            members.append(item)
    result["products"] = [p for p in result.get("products", []) if not (p.get("read_only") and is_model_plan(p))]
    groups = []
    for name, configured_members in rules["groups"].items():
        if name not in parents:
            continue
        parent = dict(parents[name])
        ids = [p["id"] for p in grouped[name]]
        present = {generation for product in grouped[name] for generation in _declared_generations(product)}
        missing = [generation for generation in configured_members if normalize_generation(generation) not in present]
        if "subjects" in rules:
            parent["subject_id"] = rules["subjects"][name]["id"]
        parent.update(summary_member_product_ids=ids, member_generations=list(configured_members),
                      missing_member_generations=missing, identity_read_only=True, read_only=False)
        result["products"].append(parent)
        groups.append({"summary_generation": name, "parent_product_id": parent["id"],
                       "member_product_ids": ids, "brand": parent["brand"], "model": parent["model"]})
    member_ids = {p["id"] for p in members}
    model_rows = []
    for row in detail.get("model_sales", []):
        matches = _group_candidates(row, owners)
        if len(matches) == 1:
            model_rows.append({**row, "parent_generation": next(iter(matches))})
    result["generation_members"] = {"products": members,
        "sales": [row for row in detail.get("sales", []) if row.get("product_id") in member_ids],
        "model_sales": model_rows, "groups": groups}
    # A configured parent can be maintained before any member is planned/launched.
    # Missing lock references remain explicit on their rows; no plan warning is needed.
    return result, [warning for warning in warnings if "缺少单代际目录" not in warning]


def generation_parent(product, rules):
    owners = {normalize_generation(member): name for name, members in rules["groups"].items() for member in members}
    matches = _group_candidates(product, owners)
    if len(matches) > 1:
        raise MergeRuleError("一个版本不能同时属于多个汇总代际。")
    return next(iter(matches), None)
