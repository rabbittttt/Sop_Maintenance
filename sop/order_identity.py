"""Lock subjects compatible with 订单分析 core/{excel,discovery,model_identity}.

The applications ship separately. Keep the workbook and report adapters on the
same identity contract, without importing another application's runtime.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from .paths import PROJECT_ROOT, project_path, source_directory


YEAR = re.compile(r"20\d{2}\s*款")
BRAND = r"[\u4e00-\u9fff]{1,3}界"
CODE = r"[A-Za-z0-9]+(?:[&+/][A-Za-z0-9]+)*(?:[\u4e00-\u9fff]{1,8})?"
GRAINS = {"天": "day", "周": "week", "月": "month"}


def clean_text(value):
    return " ".join(str(value if value is not None else "").replace("\u2011", "-").split())


def compact_text(value):
    return clean_text(value).replace(" ", "")


def subject_id(name):
    return "generation_" + hashlib.sha1(compact_text(name).encode()).hexdigest()[:10]


def version_id(name, label):
    # Order analysis identifies a version by its option label within a subject.
    # Keep the two components distinct even for labels containing delimiters.
    return subject_id(name) + "_" + clean_text(label).encode().hex()


def brand_of(name):
    match = re.match(BRAND, compact_text(name))
    return match.group() if match else clean_text(name).partition(" ")[0]


def model_year(name, brand):
    text = clean_text(name)
    match = re.match(r"\s*".join(map(re.escape, compact_text(brand))), text)
    rest = text[match.end():].strip() if match else text
    years = YEAR.findall(rest)
    model = clean_text(YEAR.sub("", rest))
    return model or text, max((x[:4] + "款" for x in years), default="未标年款")


def sheet_generation(title, secondary=()):
    """Only period tables can supply lock quantities. Exclude brand/group/chart tabs."""
    text = clean_text(title)
    match = re.search(r"by([天周月])(?:第\s*\d+\s*期)?$", text, flags=re.I)
    if not match or "图表" in text:
        return None
    name = clean_text(text[:match.start()].rstrip("_"))
    # Check before generic sheet suffixes can turn "Model-BETA" into "Model".
    if not eligible(name, secondary):
        return None
    name = re.sub(r"_(SKU|组合|日度退订|选配退订|小订分时退订|选配渗透率排名|付费选配占比|选配渗透率)$", "", name, flags=re.I)
    for pattern in (r"^(.+?20\d{2}\s*款(?:\s*(?:总计|汇总|合计))?)\s*[_\-—]\s*.+$",
                    rf"^({BRAND}\s*[A-Za-z0-9]+(?:\s*[&+/]\s*[A-Za-z0-9]+)*(?:\s*20\d{{2}}\s*款)?(?:\s*(?:总计|汇总|合计))?)\s*[_\-—]\s*.+$"):
        prefix = re.match(pattern, name, flags=re.I)
        if prefix:
            name = clean_text(prefix[1])
            break
    if not re.fullmatch(BRAND + r"(?:.+20\d{2}款(?:总计|汇总|合计)?|" + CODE + ")", compact_text(name)):
        return None
    return name, GRAINS[match[1]]


def aggregate_members(name):
    value = re.sub(r"(?:汇总|总计)$", "", name.strip()).strip()
    match = re.fullmatch(r"(\S+?界)\s*(.+?)(?:\s*(20\d{2}\s*款))?", value)
    if not match:
        return []
    brand, models, year = match.groups()
    legacy = {("问界", "F2N"): "M9&M9U", ("尊界", "X6M"): "V680&V800",
              ("尚界", "SHB"): "Z7&Z7T", ("享界", "X4"): "S9&S9T"}
    pair = legacy.get((brand, models), models).split("&")
    if len(pair) != 2 or not all(part.strip() for part in pair):
        return []
    members = []
    for part in pair:
        model = part.strip()
        if brand == "问界" and model == "M9U":
            model = "M9 Ultimate"
        members.append(" ".join(filter(None, (brand, model, year))))
    return members


def model_key(name):
    text = re.sub(r"鸿蒙智行|车型|款|总计|汇总|合计", "", str(name or "").strip().lower())
    return re.sub(r"[\s()（）/\\_\-&]+", "", text)


def campaign_path(directory):
    root = project_path(PROJECT_ROOT, os.environ.get("PLANHUB_DATA_ROOT") or "../工作台数据")
    shared = project_path(PROJECT_ROOT, os.environ.get("SHARED_DATA_ROOT") or root / "shared")
    directory = Path(directory).resolve()
    if directory == (shared / "订单汇总").resolve():
        for key in ("VEHICLE_CONFIG_CAMPAIGN_SNAPSHOT", "VEHICLE_CONFIG_CAMPAIGN_DB"):
            if os.environ.get(key):
                return project_path(PROJECT_ROOT, os.environ[key])
        db = root / "database/vehicle-config/campaigns/campaigns.sqlite3"
        if db.is_file():
            return db
    pinned = directory / "小订首销发布.json"
    return pinned if pinned.is_file() else directory / "小订及首销数据整理.xlsx"


def secondary_keys(directory):
    """A secondary campaign is never a lock source for its primary generation."""
    path = campaign_path(directory)
    if path.suffix.lower() == ".xlsx":
        if not path.is_file():
            return set()
        from openpyxl import load_workbook
        with closing(load_workbook(path, read_only=True, data_only=True)) as book:
            rows = list(book.worksheets[0].iter_rows(values_only=True))
    else:
        if path.suffix.lower() == ".json":
            edition = json.loads(path.read_bytes())
            if edition.get("schemaVersion") != 1 or not edition.get("revision"):
                raise ValueError("小订与首销发布数据的版本无效")
        else:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT p.data FROM publications p JOIN draft d "
                                 "ON d.published_revision=p.revision WHERE d.id=1 AND p.revision>0").fetchone()
            if not row:
                raise ValueError("小订与首销尚未发布")
            edition = json.loads(row[0])
        sheets = {sheet["name"]: sheet["rows"] for sheet in edition["sheets"]}
        rows = sheets.get("阶段汇总", sheets.get("车型汇总"))
        if not rows or "代际名" not in rows[0]:
            raise ValueError("小订与首销发布数据缺少有效的阶段汇总")
    primary_keys, secondary = set(), set()
    if rows:
        header = [str(x or "").strip() for x in rows[0]]
        for row in rows[1:]:
            record = dict(zip(header, row))
            primary = str(record.get("代际名") or "").strip()
            if primary:
                primary_keys.add(model_key(primary))
                if record.get("二级代际名"):
                    secondary.add(model_key(record["二级代际名"]))
    return secondary - primary_keys


def eligible(name, secondary=()):
    return "beta" not in name.casefold() and model_key(name) not in secondary


def subject_names(names, secondary):
    selected = {}
    for raw in names:
        if not eligible(raw, secondary):
            continue
        name = clean_text(raw)
        key = compact_text(name)
        if key not in selected or (" " in name and " " not in selected[key]):
            selected[key] = name
    return {raw: selected[compact_text(raw)] for raw in names if compact_text(raw) in selected}


def workbook_subjects(titles, secondary):
    parsed = {title: pair for title in titles if (pair := sheet_generation(title, secondary))}
    names = subject_names([name for name, _ in parsed.values()], secondary)
    result, seen = {}, set()
    for title, (raw, grain) in parsed.items():
        if raw not in names or any(not eligible(m, secondary) for m in aggregate_members(raw)):
            continue
        key = names[raw], grain
        if key in seen:
            raise ValueError(f"锁单报表存在重复代际和周期：{title}")
        result[title] = key
        seen.add(key)
    return result


def subjects_from_sheets(sheets):
    names = {compact_text(name): name for name in sheets}
    subjects = {}
    for name, info in sheets.items():
        tables = info.get("tables", {})
        table = tables.get("month") or next(iter(tables.values()), {})
        if "scope" in table:
            aggregate = table["scope"] == "combined"
            members = table.get("members", [])
        else:
            aggregate = "&" in name or name.endswith(("总计", "汇总", "合计"))
            members = aggregate_members(name)
        subjects[name] = {"id": subject_id(name), "brand": table.get("brand") or brand_of(name),
                          "is_aggregate": aggregate,
                          "members": [names.get(compact_text(m), m) for m in members]}
    return subjects


def latest_subjects(subjects, *, all_years=False):
    """Match latestQuickGenerations in 订单分析/templates/dashboard.js."""
    candidates, newest = {}, {}
    for name, info in subjects.items():
        if re.search("beta|预订|直订|盲订", name, re.I):
            continue
        year = max((int(x[:4]) for x in YEAR.findall(name)), default=0)
        model = re.sub(r"总计|汇总|合计|\s+", "", YEAR.sub("", name)).lower()
        family = re.sub("增程|纯电|智驾版|标准版", "", model)
        newest[family] = max(newest.get(family, 0), year)
        candidates[name] = (family, year, (model, info["is_aggregate"]))
    winners = {}
    for name, (family, year, key) in candidates.items():
        key = (key, year)
        if (all_years or year == newest[family]) and (key not in winners or name < winners[key]):
            winners[key] = name
    return {name: subjects[name] for name in winners.values()}


def publication_subjects(data):
    """An existing lock cache can be opened before the first refreshed batch."""
    meta = data.get("meta", {})
    if "order_subjects" in meta:
        return meta["order_subjects"]
    if meta.get("source_schema_version") != 2:
        return None
    sheets = dict(data.get("option_mix_sheets", {}))
    for product in data.get("products", []) + data.get("model_sales", []):
        if product.get("generation"):
            sheets.setdefault(product["generation"], {})
    secondary = secondary_keys(source_directory(PROJECT_ROOT))
    return {name: info for name, info in subjects_from_sheets(sheets).items()
            if eligible(name, secondary) and all(eligible(member, secondary) for member in info["members"])}


def order_rules(subjects, *, all_years=False):
    active = latest_subjects(subjects, all_years=all_years)
    groups = {name: info["members"] for name, info in active.items()
              if info["is_aggregate"] or info["members"]}
    signature = hashlib.sha256(json.dumps(active, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {"groups": groups, "subjects": active, "signature": signature, "config_path": "锁单选配比例"}
