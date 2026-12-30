"""Pure-Python OpenXML (.docx / .pptx) generator for committee meeting minutes."""
from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from .store import ValidationError

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

MAX_MONTHS = 24
MAX_MODELS = 200
MAX_BRANDS = 40
MAX_LINES = 100
MAX_TEXT = 2000


def _x(value) -> str:
    """XML-escape text for both element bodies and attribute values."""
    return escape(str("" if value is None else value), {'"': "&quot;", "'": "&apos;"})


def _safe_str(value, limit=MAX_TEXT, default="") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text[:limit]


def _safe_num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return int(value) if float(value).is_integer() else round(float(value), 2)
    return None


def _fmt(value) -> str:
    n = _safe_num(value)
    if n is None:
        return "—"
    return f"{int(n):,}" if isinstance(n, int) else f"{n:,.2f}"


def _signed(value) -> str:
    n = _safe_num(value)
    if n is None:
        return "—"
    if n == 0:
        return "0"
    return f"+{_fmt(n)}" if n > 0 else _fmt(n)


def _pct(delta, base) -> str:
    d, b = _safe_num(delta), _safe_num(base)
    if d is None or b is None or b == 0:
        return "—"
    val = (d * 100.0) / b
    return f"{'+' if val > 0 else ''}{val:.1f}%"


def _month_label(month: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}", month or ""):
        return f"{month[:4]}.{month[5:]}"
    return _safe_str(month, 20)


def _month_range_text(months: list[str]) -> str:
    if not months:
        return "无"
    if len(months) == 1:
        return _month_label(months[0])
    return f"{_month_label(months[0])} — {_month_label(months[-1])}（{len(months)}个月）"


def _sanitize_filename(title: str, ext: str) -> str:
    fallback = "三级计委会会议纪要" if ext == "docx" else "一级计委会会议纪要"
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (title or "").strip()).strip(" .")
    if not name:
        name = fallback
    name = name[:100]
    if not name.lower().endswith(f".{ext}"):
        name = f"{name}.{ext}"
    return name


def _validate_model(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError("纪要数据格式无效。")
    period_months = raw.get("periodMonths")
    if not isinstance(period_months, list) or len(period_months) > MAX_MONTHS:
        raise ValidationError(f"覆盖月份须为列表且不超过 {MAX_MONTHS} 个月。")
    months = [_safe_str(m, 20) for m in period_months]

    raw_brands = raw.get("brandRows") or []
    if not isinstance(raw_brands, list) or len(raw_brands) > MAX_BRANDS:
        raise ValidationError("品牌数据超出上限。")
    raw_models_total = 0
    brand_rows = []
    for b in raw_brands:
        if not isinstance(b, dict):
            continue
        b_models_raw = b.get("models") or []
        if not isinstance(b_models_raw, list):
            raise ValidationError("车型数据格式无效。")
        raw_models_total += len(b_models_raw)
        if raw_models_total > MAX_MODELS:
            raise ValidationError(f"车型数量超过上限（{MAX_MODELS} 款）。")
        b_models = []
        for m in b_models_raw:
            if not isinstance(m, dict):
                continue
            versions = []
            for v in (m.get("versions") or [])[:60]:
                if isinstance(v, dict):
                    versions.append({
                        "version": _safe_str(v.get("version"), 120),
                        "monthly": {mo: _safe_num((v.get("monthly") or {}).get(mo)) for mo in months},
                        "total": _safe_num(v.get("total")),
                        "delta": _safe_num(v.get("delta")),
                    })
            peaks = []
            for pk in (m.get("peaks") or [])[:5]:
                if isinstance(pk, dict):
                    peaks.append({"month": _safe_str(pk.get("month"), 20), "delta": _safe_num(pk.get("delta"))})
            b_models.append({
                "brand": _safe_str(m.get("brand"), 80),
                "model": _safe_str(m.get("model"), 120),
                "label": _safe_str(m.get("label"), 160),
                "isRoot": m.get("isRoot") is not False,
                "monthly": {mo: _safe_num((m.get("monthly") or {}).get(mo)) for mo in months},
                "total": _safe_num(m.get("total")),
                "baseTotal": _safe_num(m.get("baseTotal")),
                "delta": _safe_num(m.get("delta")),
                "peaks": peaks,
                "versions": versions,
            })
        brand_rows.append({
            "brand": _safe_str(b.get("brand"), 80),
            "models": b_models,
            "monthly": {mo: _safe_num((b.get("monthly") or {}).get(mo)) for mo in months},
            "total": _safe_num(b.get("total")),
            "baseTotal": _safe_num(b.get("baseTotal")),
            "delta": _safe_num(b.get("delta")),
        })

    top_changes = []
    for m in (raw.get("topChanges") or [])[:MAX_MODELS]:
        if not isinstance(m, dict):
            continue
        peaks = [{"month": _safe_str(pk.get("month"), 20), "delta": _safe_num(pk.get("delta"))}
                 for pk in (m.get("peaks") or [])[:5] if isinstance(pk, dict)]
        top_changes.append({
            "label": _safe_str(m.get("label"), 160),
            "baseTotal": _safe_num(m.get("baseTotal")),
            "total": _safe_num(m.get("total")),
            "delta": _safe_num(m.get("delta")),
            "peaks": peaks,
        })

    highlights = []
    for h in (raw.get("highlights") or [])[:20]:
        if isinstance(h, dict):
            highlights.append({
                "tag": _safe_str(h.get("tag"), 30),
                "text": _safe_str(h.get("text"), 600),
                "warn": bool(h.get("warn")),
            })

    resolutions = [_safe_str(x, 500) for x in (raw.get("resolutions") or [])[:MAX_LINES] if _safe_str(x, 500)]
    actions = []
    for a in (raw.get("actions") or [])[:MAX_LINES]:
        if isinstance(a, dict):
            task = _safe_str(a.get("task"), 300)
            if task:
                actions.append({
                    "task": task,
                    "owner": _safe_str(a.get("owner"), 80, "—"),
                    "due": _safe_str(a.get("due"), 60, "—"),
                })

    sec_raw = raw.get("sections") or {}
    sections = {
        "kpis": sec_raw.get("kpis") is not False,
        "highlights": sec_raw.get("highlights") is not False,
        "brandSummary": sec_raw.get("brandSummary") is not False,
        "topChanges": sec_raw.get("topChanges") is not False,
        "monthlyTable": sec_raw.get("monthlyTable") is not False,
        "resolutions": sec_raw.get("resolutions") is not False,
        "actions": sec_raw.get("actions") is not False,
    }

    lock_raw = raw.get("lockRef")
    lock_ref = None
    if isinstance(lock_raw, dict) and _safe_num(lock_raw.get("value")) is not None:
        lock_ref = {"month": _safe_str(lock_raw.get("month"), 20), "value": _safe_num(lock_raw.get("value"))}

    grand_months = [_safe_num(v) for v in (raw.get("grandMonths") or [])]
    if len(grand_months) < len(months):
        grand_months.extend([None] * (len(months) - len(grand_months)))
    grand_months = grand_months[:len(months)]

    model_count = _safe_num(raw.get("modelCount"))
    if model_count is None:
        model_count = sum(sum(1 for m in b["models"] if m["isRoot"]) for b in brand_rows)

    return {
        "theme": "redhead" if raw.get("theme") == "redhead" else "executive",
        "title": _safe_str(raw.get("title"), 120) or "计委会会议纪要",
        "levelLabel": _safe_str(raw.get("levelLabel"), 60) or "计委",
        "period": _safe_str(raw.get("period"), 20),
        "meetingNo": _safe_num(raw.get("meetingNo")) or 1,
        "meetingDate": _safe_str(raw.get("meetingDate"), 30),
        "host": _safe_str(raw.get("host"), 80),
        "author": _safe_str(raw.get("author"), 80),
        "scopeLabel": _safe_str(raw.get("scopeLabel"), 120),
        "periodMonths": months,
        "brandRows": brand_rows,
        "modelCount": int(model_count),
        "grandMonths": grand_months,
        "grandTotal": _safe_num(raw.get("grandTotal")),
        "grandBase": _safe_num(raw.get("grandBase")),
        "grandDelta": _safe_num(raw.get("grandDelta")),
        "hasBaseline": bool(raw.get("hasBaseline")),
        "baselineLabel": _safe_str(raw.get("baselineLabel"), 60),
        "upCount": int(_safe_num(raw.get("upCount")) or 0),
        "downCount": int(_safe_num(raw.get("downCount")) or 0),
        "flatCount": int(_safe_num(raw.get("flatCount")) or 0),
        "missingModels": int(_safe_num(raw.get("missingModels")) or 0),
        "lockRef": lock_ref,
        "topChanges": top_changes,
        "highlights": highlights,
        "resolutions": resolutions,
        "actions": actions,
        "sections": sections,
        "includeVersions": bool(raw.get("includeVersions")),
        "salesThrough": _safe_str(raw.get("salesThrough"), 60),
        "planEndLabel": _safe_str(raw.get("planEndLabel"), 30),
        "generatedAt": _safe_str(raw.get("generatedAt"), 60),
        "recordId": _safe_str(raw.get("recordId"), 30),
        "isDraftPreview": bool(raw.get("isDraftPreview")),
    }


def _palette(theme: str) -> dict:
    if theme == "redhead":
        return {
            "is_red": True,
            "primary": "B42323",
            "lead": "17458F",
            "title": "B42323",
            "ink": "1C2A3F",
            "muted": "64748B",
            "header_bg": "F2F4F7",
            "header_fg": "243041",
            "brand_bg": "F3F5F8",
            "total_bg": "E8ECF2",
            "version_bg": "FAFCFF",
            "kpi_bg": "F6F7F9",
            "meta_bg": "F6F7F9",
            "callout_bg": "F5F7FA",
            "callout_accent": "17458F",
            "border": "CFD5DE",
            "tag_bg": "E6ECF5",
            "tag_fg": "17458F",
            "cover_panel": "FFFFFF",
            "cover_fg": "1C2A3F",
            "up": "14764A",
            "down": "B42323",
            "flat": "64748B",
            "warn_bg": "FFF3D6",
            "warn_fg": "8A5607",
        }
    return {
        "is_red": False,
        "primary": "2859F5",
        "lead": "13346B",
        "title": "0F2447",
        "ink": "1C2A3F",
        "muted": "64748B",
        "header_bg": "EEF4FC",
        "header_fg": "1E3A63",
        "brand_bg": "EDF4FD",
        "total_bg": "E1ECFA",
        "version_bg": "FAFCFF",
        "kpi_bg": "F8FBFF",
        "meta_bg": "F4F7FC",
        "callout_bg": "F8FAFF",
        "callout_accent": "2859F5",
        "border": "DCE5F2",
        "tag_bg": "E6EEFF",
        "tag_fg": "1E46B8",
        "cover_panel": "102A56",
        "cover_fg": "FFFFFF",
        "up": "14764A",
        "down": "B42323",
        "flat": "64748B",
        "warn_bg": "FFF3D6",
        "warn_fg": "8A5607",
    }


def _delta_color(value, pal: dict) -> str:
    n = _safe_num(value)
    if n is None or n == 0:
        return pal["flat"]
    return pal["up"] if n > 0 else pal["down"]


# ---------------------------------------------------------------------------
# Pure-Python DOCX builder (三级计委 Word 纪要)
# ---------------------------------------------------------------------------

def _w_run(text: str, *, size: int = 20, bold: bool = False, color: str = "1C2A3F") -> str:
    """Create a Word run (<w:r>). size is in half-points (20 = 10pt)."""
    b = "<w:b/><w:bCs/>" if bold else ""
    return (
        "<w:r><w:rPr>"
        '<w:rFonts w:ascii="Microsoft YaHei" w:hAnsi="Microsoft YaHei" w:eastAsia="Microsoft YaHei"/>'
        f'{b}<w:color w:val="{color}"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        f'</w:rPr><w:t xml:space="preserve">{_x(text)}</w:t></w:r>'
    )


def _w_p(runs: str, *, align: str = "left", before: int = 0, after: int = 60,
         line: int = 276, indent: int = 0, border_bottom: str = "", keep_next: bool = False) -> str:
    kn = "<w:keepNext/>" if keep_next else ""
    pbdr = f"<w:pBdr>{border_bottom}</w:pBdr>" if border_bottom else ""
    ind = f'<w:ind w:left="{indent}"/>' if indent else ""
    jc = f'<w:jc w:val="{align}"/>' if align != "left" else ""
    return (
        f"<w:p><w:pPr>{kn}{pbdr}"
        f'<w:spacing w:before="{before}" w:after="{after}" w:line="{line}" w:lineRule="auto"/>'
        f"{ind}{jc}</w:pPr>{runs}</w:p>"
    )


def _w_cell(paragraphs: str, width: int, *, fill: str = "", borders: str = "",
            valign: str = "center", pad_tb: int = 90, pad_lr: int = 120) -> str:
    tc_bdr = f"<w:tcBorders>{borders}</w:tcBorders>" if borders else ""
    shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{tc_bdr}{shd}'
        f'<w:tcMar><w:top w:w="{pad_tb}" w:type="dxa"/><w:left w:w="{pad_lr}" w:type="dxa"/>'
        f'<w:bottom w:w="{pad_tb}" w:type="dxa"/><w:right w:w="{pad_lr}" w:type="dxa"/></w:tcMar>'
        f'<w:vAlign w:val="{valign}"/></w:tcPr>{paragraphs}</w:tc>'
    )


def _w_borders(color: str, sz: int = 4, outer_none: bool = False) -> str:
    if outer_none:
        return (
            '<w:top w:val="none"/><w:left w:val="none"/>'
            '<w:bottom w:val="none"/><w:right w:val="none"/>'
            '<w:insideH w:val="none"/><w:insideV w:val="none"/>'
        )
    return (
        f'<w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
    )


def _w_table(rows_xml: list[str], col_widths: list[int], *, border_color: str = "DCE5F2",
             borderless: bool = False) -> str:
    total = sum(col_widths)
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in col_widths)
    tbl_bdr = _w_borders(border_color, sz=4, outer_none=borderless)
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="{total}" w:type="dxa"/>'
        f"<w:tblBorders>{tbl_bdr}</w:tblBorders>"
        '<w:tblLayout w:type="fixed"/>'
        f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(rows_xml)}</w:tbl>"
    )


def _w_row(cells: list[str], *, header: bool = False) -> str:
    trpr = "<w:cantSplit/><w:tblHeader/>" if header else "<w:cantSplit/>"
    return f"<w:tr><w:trPr>{trpr}</w:trPr>{''.join(cells)}</w:tr>"


def build_docx(model: dict) -> bytes:
    """Build a valid OOXML .docx meeting minutes document."""
    pal = _palette(model["theme"])
    months = model["periodMonths"]
    landscape = len(months) >= 8
    page_w, page_h = (16838, 11906) if landscape else (11906, 16838)
    margin = 907 if landscape else 1080
    usable = page_w - margin * 2

    parts: list[str] = []

    # Header block
    level_badge = model["levelLabel"] + (" · 维护预览稿" if model["isDraftPreview"] else "")
    title_align = "center" if pal["is_red"] else "left"
    parts.append(_w_p(_w_run(level_badge, size=18, bold=True, color=pal["primary"]), align=title_align, after=40))
    header_bdr = (
        f'<w:bottom w:val="double" w:sz="18" w:space="6" w:color="{pal["primary"]}"/>'
        if pal["is_red"]
        else f'<w:bottom w:val="single" w:sz="12" w:space="6" w:color="{pal["primary"]}"/>'
    )
    parts.append(_w_p(_w_run(model["title"], size=34 if not pal["is_red"] else 36, bold=True, color=pal["title"]),
                      align=title_align, before=20, after=80, border_bottom=header_bdr))
    subtitle = f"{model['scopeLabel']} · 计划覆盖 {_month_range_text(months)}"
    if model["recordId"]:
        subtitle += f" · 档案 {model['recordId']}"
    parts.append(_w_p(_w_run(subtitle, size=19, color=pal["muted"]), align=title_align, before=40, after=120))

    # Metadata 4-col bar
    mw = [usable // 4] * 3
    mw.append(usable - sum(mw))
    meta_items = [
        ("决议日期", model["meetingDate"] or "待补填"),
        ("会议期次", f"{model['period']} 第 {model['meetingNo']} 次"),
        ("统计范围", model["scopeLabel"] or "—"),
        ("主持人 / 整理", " / ".join(x for x in (model["host"], model["author"]) if x) or "—"),
    ]
    meta_cells = [
        _w_cell(
            _w_p(_w_run(k, size=16, color=pal["muted"]), after=20, line=220)
            + _w_p(_w_run(v, size=19, bold=True, color=pal["ink"]), after=0, line=240),
            mw[i], fill=pal["meta_bg"], pad_tb=85, pad_lr=110,
        )
        for i, (k, v) in enumerate(meta_items)
    ]
    parts.append(_w_table([_w_row(meta_cells)], mw, border_color=pal["border"]))
    parts.append(_w_p("", after=80, line=180))

    # KPI 4-col cards
    if model["sections"]["kpis"]:
        avg_m = round(model["grandTotal"] / len(months)) if model["grandTotal"] is not None and months else None
        kpis = [
            ("SOP计划总量", f"{_fmt(model['grandTotal'])} 辆" if model["grandTotal"] is not None else "—",
             f"{_signed(model['grandDelta'])} 辆（{_pct(model['grandDelta'], model['grandBase'])}）"
             if model["hasBaseline"] and model["grandDelta"] is not None else f"{len(months)} 个月累计",
             _delta_color(model["grandDelta"], pal) if model["hasBaseline"] else pal["muted"]),
            ("覆盖车型 / 品牌", f"{model['modelCount']} 款",
             f"{len(model['brandRows'])} 个品牌" + (f" · {model['missingModels']}款待补填" if model["missingModels"] else " · 覆盖完整"),
             pal["muted"]),
        ]
        if model["hasBaseline"]:
            kpis.append((
                f"较{model['baselineLabel']}",
                f"{_signed(model['grandDelta'])} 辆" if model["grandDelta"] is not None else "—",
                f"上调 {model['upCount']} / 下调 {model['downCount']} / 持平 {model['flatCount']}",
                _delta_color(model["grandDelta"], pal),
            ))
        else:
            kpis.append((
                "月均计划量",
                f"{_fmt(avg_m)} 辆" if avg_m is not None else "—",
                f"{_month_label(months[0])} 起" if months else "—",
                pal["muted"],
            ))
        if model["lockRef"]:
            kpis.append((
                "最新月交车锁单",
                f"{_fmt(model['lockRef']['value'])} 辆",
                f"{_month_label(model['lockRef']['month'])} 锁单参考",
                pal["muted"],
            ))
        else:
            kpis.append((
                "重点调量车型",
                f"{len(model['topChanges'])} 款",
                f"档案 {model['recordId']}" if model["recordId"] else "本次决议范围",
                pal["muted"],
            ))
        top_bdr = f'<w:top w:val="single" w:sz="16" w:space="0" w:color="{pal["primary"]}"/>' if pal["is_red"] else f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{pal["border"]}"/>'
        card_bdr = (
            top_bdr
            + f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{pal["border"]}"/>'
            + f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{pal["border"]}"/>'
            + f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{pal["border"]}"/>'
        )
        kpi_cells = [
            _w_cell(
                _w_p(_w_run(lbl, size=16, bold=True, color=pal["muted"]), after=25, line=210)
                + _w_p(_w_run(val, size=28, bold=True, color=pal["title"]), after=20, line=260)
                + _w_p(_w_run(sub, size=16, bold=True, color=sc), after=0, line=200),
                mw[i], fill=pal["kpi_bg"], borders=card_bdr, pad_tb=100, pad_lr=110,
            )
            for i, (lbl, val, sub, sc) in enumerate(kpis)
        ]
        parts.append(_w_table([_w_row(kpi_cells)], mw, border_color=pal["border"]))
        parts.append(_w_p("", after=80, line=180))

    # Highlights callout box
    if model["sections"]["highlights"] and model["highlights"]:
        hl_paras = [_w_p(_w_run("核心结论速览", size=20, bold=True, color=pal["callout_accent"]), after=50, line=240)]
        for item in model["highlights"]:
            tc = pal["warn_fg"] if item["warn"] else pal["tag_fg"]
            hl_paras.append(_w_p(
                _w_run(f"【{item['tag']}】 ", size=18, bold=True, color=tc)
                + _w_run(item["text"], size=18, color=pal["ink"]),
                after=35, line=260,
            ))
        hl_bdr = (
            f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{pal["border"]}"/>'
            f'<w:left w:val="single" w:sz="20" w:space="0" w:color="{pal["callout_accent"]}"/>'
            f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{pal["border"]}"/>'
            f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{pal["border"]}"/>'
        )
        parts.append(_w_table([_w_row([_w_cell("".join(hl_paras), usable, fill=pal["callout_bg"], borders=hl_bdr, pad_tb=110, pad_lr=160)])], [usable]))
        parts.append(_w_p("", after=60, line=160))

    sec_no = 0

    def section_heading(title: str, note: str = ""):
        nonlocal sec_no
        sec_no += 1
        runs = (
            _w_run(f"{sec_no:02d} ", size=22, bold=True, color=pal["primary"])
            + _w_run(title, size=23, bold=True, color=pal["title"])
        )
        if note:
            runs += _w_run(f"    {note}", size=16, color=pal["muted"])
        parts.append(_w_p(runs, before=140, after=80, keep_next=True,
                          border_bottom=f'<w:bottom w:val="single" w:sz="8" w:space="3" w:color="{pal["border"]}"/>'))

    # Brand summary table
    if model["sections"]["brandSummary"] and model["brandRows"]:
        section_heading("品牌汇总总览", "单位：辆")
        has_base = model["hasBaseline"]
        if has_base:
            cw = [int(usable * r) for r in (0.18, 0.10, 0.16, 0.11, 0.16, 0.15)]
        else:
            cw = [int(usable * r) for r in (0.34, 0.16, 0.28)]
        cw.append(usable - sum(cw))
        headers = ["品牌", "车型数", "计划合计", "占比"] + (["基准合计", "净调整", "增减幅"] if has_base else [])
        rows = [_w_row([
            _w_cell(_w_p(_w_run(h, size=18, bold=True, color=pal["header_fg"]), align="left" if i == 0 else "right", after=0),
                    cw[i], fill=pal["header_bg"], pad_tb=80, pad_lr=90)
            for i, h in enumerate(headers)
        ], header=True)]
        denom = model["grandTotal"] if model["grandTotal"] and model["grandTotal"] > 0 else 0
        for b in model["brandRows"]:
            root_n = sum(1 for m in b["models"] if m["isRoot"])
            share = f"{(b['total'] * 100.0 / denom):.1f}%" if denom and b["total"] is not None else "—"
            vals = [b["brand"], str(root_n), _fmt(b["total"]), share]
            colors = [pal["ink"], pal["ink"], pal["ink"], pal["ink"]]
            if has_base:
                dc = _delta_color(b["delta"], pal)
                vals += [_fmt(b["baseTotal"]), _signed(b["delta"]), _pct(b["delta"], b["baseTotal"])]
                colors += [pal["ink"], dc, dc]
            rows.append(_w_row([
                _w_cell(_w_p(_w_run(v, size=18, bold=i in (0, 2, 5), color=colors[i]), align="left" if i == 0 else "right", after=0),
                        cw[i], pad_tb=70, pad_lr=90)
                for i, v in enumerate(vals)
            ]))
        t_vals = ["合计", str(model["modelCount"]), _fmt(model["grandTotal"]), "100.0%" if denom else "—"]
        t_cols = [pal["title"], pal["title"], pal["title"], pal["title"]]
        if has_base:
            dc = _delta_color(model["grandDelta"], pal)
            t_vals += [_fmt(model["grandBase"]), _signed(model["grandDelta"]), _pct(model["grandDelta"], model["grandBase"])]
            t_cols += [pal["title"], dc, dc]
        rows.append(_w_row([
            _w_cell(_w_p(_w_run(v, size=18, bold=True, color=t_cols[i]), align="left" if i == 0 else "right", after=0),
                    cw[i], fill=pal["total_bg"], pad_tb=80, pad_lr=90)
            for i, v in enumerate(t_vals)
        ]))
        parts.append(_w_table(rows, cw, border_color=pal["border"]))

    # Top adjustments table
    if model["sections"]["topChanges"] and model["hasBaseline"]:
        section_heading("重点调量车型", f"对比基准：{model['baselineLabel']}")
        if not model["topChanges"]:
            parts.append(_w_p(_w_run("所选周期内各车型计划量较基准无变动。", size=18, color=pal["muted"]), after=60))
        else:
            cw = [int(usable * r) for r in (0.24, 0.14, 0.14, 0.13)]
            cw.append(usable - sum(cw))
            headers = ["车型", "基准合计", "本期合计", "净调整", "主要变动月份"]
            rows = [_w_row([
                _w_cell(_w_p(_w_run(h, size=18, bold=True, color=pal["header_fg"]), align="right" if i in (1, 2, 3) else "left", after=0),
                        cw[i], fill=pal["header_bg"], pad_tb=75, pad_lr=85)
                for i, h in enumerate(headers)
            ], header=True)]
            for m in model["topChanges"][:15]:
                peaks = "、".join(f"{_month_label(pk['month'])} {_signed(pk['delta'])}" for pk in m["peaks"]) or "—"
                dc = _delta_color(m["delta"], pal)
                vals = [m["label"], _fmt(m["baseTotal"]), _fmt(m["total"]), _signed(m["delta"]), peaks]
                cols = [pal["ink"], pal["ink"], pal["ink"], dc, pal["muted"]]
                rows.append(_w_row([
                    _w_cell(_w_p(_w_run(v, size=17, bold=i in (0, 2, 3), color=cols[i]), align="right" if i in (1, 2, 3) else "left", after=0),
                            cw[i], pad_tb=65, pad_lr=85)
                    for i, v in enumerate(vals)
                ]))
            parts.append(_w_table(rows, cw, border_color=pal["border"]))

    # Monthly SOP table
    if model["sections"]["monthlyTable"] and months:
        section_heading("分月SOP计划明细", "单位：辆")
        has_base = model["hasBaseline"]
        num_cols = len(months) + 1 + (1 if has_base else 0)
        name_w = int(usable * (0.22 if len(months) <= 7 else 0.18))
        each_w = max(560, (usable - name_w) // num_cols)
        cw = [usable - each_w * num_cols] + [each_w] * num_cols
        fsize = 15 if len(months) >= 10 else 16 if len(months) >= 7 else 17
        headers = [f"品牌 / 车型{' / 版本' if model['includeVersions'] else ''}"] + [_month_label(m) for m in months] + ["合计"] + (["较基准"] if has_base else [])
        rows = [_w_row([
            _w_cell(_w_p(_w_run(h, size=fsize, bold=True, color=pal["header_fg"]), align="left" if i == 0 else "right", after=0, line=200),
                    cw[i], fill=pal["header_bg"], pad_tb=70, pad_lr=60)
            for i, h in enumerate(headers)
        ], header=True)]
        for b in model["brandRows"]:
            vals = [b["brand"]] + [_fmt(b["monthly"].get(m)) for m in months] + [_fmt(b["total"])] + ([_signed(b["delta"])] if has_base else [])
            rows.append(_w_row([
                _w_cell(_w_p(_w_run(v, size=fsize, bold=True,
                                    color=_delta_color(b["delta"], pal) if has_base and i == len(vals) - 1 else pal["title"]),
                             align="left" if i == 0 else "right", after=0, line=200),
                        cw[i], fill=pal["brand_bg"], pad_tb=62, pad_lr=60)
                for i, v in enumerate(vals)
            ]))
            for m in b["models"]:
                mvals = [m["model"]] + [_fmt(m["monthly"].get(mo)) for mo in months] + [_fmt(m["total"])] + ([_signed(m["delta"])] if has_base else [])
                rows.append(_w_row([
                    _w_cell(_w_p(_w_run(v, size=fsize, bold=i == len(months) + 1,
                                        color=_delta_color(m["delta"], pal) if has_base and i == len(mvals) - 1 else pal["ink"]),
                                 align="left" if i == 0 else "right", indent=160 if i == 0 else 0, after=0, line=200),
                            cw[i], pad_tb=55, pad_lr=60)
                    for i, v in enumerate(mvals)
                ]))
                if model["includeVersions"]:
                    for vrow in m["versions"]:
                        vvals = [vrow["version"]] + [_fmt(vrow["monthly"].get(mo)) for mo in months] + [_fmt(vrow["total"])] + ([_signed(vrow["delta"])] if has_base else [])
                        rows.append(_w_row([
                            _w_cell(_w_p(_w_run(v, size=max(13, fsize - 1),
                                                color=_delta_color(vrow["delta"], pal) if has_base and i == len(vvals) - 1 else pal["muted"]),
                                         align="left" if i == 0 else "right", indent=320 if i == 0 else 0, after=0, line=190),
                                    cw[i], fill=pal["version_bg"], pad_tb=48, pad_lr=60)
                            for i, v in enumerate(vvals)
                        ]))
        gvals = ["合计"] + [_fmt(v) for v in model["grandMonths"]] + [_fmt(model["grandTotal"])] + ([_signed(model["grandDelta"])] if has_base else [])
        rows.append(_w_row([
            _w_cell(_w_p(_w_run(v, size=fsize, bold=True,
                                color=_delta_color(model["grandDelta"], pal) if has_base and i == len(gvals) - 1 else pal["title"]),
                         align="left" if i == 0 else "right", after=0, line=200),
                    cw[i], fill=pal["total_bg"], pad_tb=70, pad_lr=60)
            for i, v in enumerate(gvals)
        ]))
        parts.append(_w_table(rows, cw, border_color=pal["border"]))

    # Resolutions
    if model["sections"]["resolutions"] and model["resolutions"]:
        section_heading("会议决议事项")
        for idx, line in enumerate(model["resolutions"], 1):
            parts.append(_w_p(
                _w_run(f"{idx}. ", size=19, bold=True, color=pal["primary"])
                + _w_run(line, size=19, color=pal["ink"]),
                before=30, after=55, indent=120, line=280,
            ))

    # Action Items
    if model["sections"]["actions"] and model["actions"]:
        section_heading("后续待办跟踪")
        cw = [usable - 3200, 1700, 1500]
        headers = ["待办事项", "责任人", "截止日期"]
        rows = [_w_row([
            _w_cell(_w_p(_w_run(h, size=18, bold=True, color=pal["header_fg"]), after=0), cw[i], fill=pal["header_bg"], pad_tb=75, pad_lr=100)
            for i, h in enumerate(headers)
        ], header=True)]
        for a in model["actions"]:
            rows.append(_w_row([
                _w_cell(_w_p(_w_run(a["task"], size=18, color=pal["ink"]), after=0), cw[0], pad_tb=68, pad_lr=100),
                _w_cell(_w_p(_w_run(a["owner"], size=18, color=pal["ink"]), after=0), cw[1], pad_tb=68, pad_lr=100),
                _w_cell(_w_p(_w_run(a["due"], size=18, color=pal["muted"]), after=0), cw[2], pad_tb=68, pad_lr=100),
            ]))
        parts.append(_w_table(rows, cw, border_color=pal["border"]))

    # Provenance footer paragraph
    foot_items = [
        f"销量截至：{model['salesThrough']}" if model["salesThrough"] else "",
        f"计划至：{model['planEndLabel']}" if model["planEndLabel"] else "",
        f"生成时间：{model['generatedAt']}" if model["generatedAt"] else "",
        f"整理人：{model['author']}" if model["author"] else "",
    ]
    parts.append(_w_p(
        _w_run(" · ".join(x for x in foot_items if x), size=16, color=pal["muted"]),
        before=220, after=0,
        border_bottom="",
    ))

    orient = ' w:orient="landscape"' if landscape else ""
    sect_pr = (
        f'<w:sectPr><w:pgSz w:w="{page_w}" w:h="{page_h}"{orient}/>'
        f'<w:pgMar w:top="{margin}" w:right="{margin}" w:bottom="{margin}" w:left="{margin}" '
        'w:header="450" w:footer="450" w:gutter="0"/></w:sectPr>'
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(parts)}{sect_pr}</w:body></w:document>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Microsoft YaHei" w:hAnsi="Microsoft YaHei" w:eastAsia="Microsoft YaHei"/>'
        '<w:sz w:val="20"/><w:szCs w:val="20"/>'
        '</w:rPr></w:rPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        "</w:styles>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", doc_rels.encode("utf-8"))
        zf.writestr("word/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Pure-Python PPTX builder (一级计委 16:9 汇报 PPT)
# ---------------------------------------------------------------------------

SLIDE_W = 12192000  # 13.333 in
SLIDE_H = 6858000   # 7.5 in
EMU_PT = 12700      # 1 pt = 12700 EMU (font sz in hundredths of a point)


class _SlideBuilder:
    def __init__(self, bg: str = "FFFFFF"):
        self.bg = bg
        self.shapes: list[str] = []
        self._id = 1

    def next_id(self) -> int:
        self._id += 1
        return self._id

    def rect(self, x: int, y: int, w: int, h: int, fill: str, *, line: str = "", line_w: int = 9525, radius: bool = False):
        sid = self.next_id()
        geom = "roundRect" if radius else "rect"
        ln = (f'<a:ln w="{line_w}"><a:solidFill><a:srgbClr val="{line}"/></a:solidFill></a:ln>'
              if line else "<a:ln><a:noFill/></a:ln>")
        avlst = '<a:avLst><a:gd name="adj" fmla="val 6000"/></a:avLst>' if radius else "<a:avLst/>"
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Rect{sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            f'<a:prstGeom prst="{geom}">{avlst}</a:prstGeom>'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>{ln}</p:spPr>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>'
        )

    def textbox(self, x: int, y: int, w: int, h: int, paragraphs: list[dict], *, anchor: str = "t",
                l_ins: int = 40000, r_ins: int = 40000, t_ins: int = 20000, b_ins: int = 20000):
        """paragraphs: list of {runs: [(text, sz_pt, bold, color)], align: 'l'|'ctr'|'r', spc_after: pt}."""
        sid = self.next_id()
        p_xml = []
        for p in paragraphs:
            align = p.get("align", "l")
            spc = int(p.get("spc_after", 0) * 100)
            ppr = f'<a:pPr algn="{align}">' + (f'<a:spcAft><a:spcPts val="{spc}"/></a:spcAft>' if spc else "") + "</a:pPr>"
            r_xml = []
            for text, sz_pt, bold, color in p.get("runs", []):
                sz = int(round(sz_pt * 100))
                b = ' b="1"' if bold else ""
                r_xml.append(
                    f'<a:r><a:rPr lang="zh-CN" sz="{sz}"{b} dirty="0">'
                    f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
                    '<a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/>'
                    f"</a:rPr><a:t>{_x(text)}</a:t></a:r>"
                )
            p_xml.append(f"<a:p>{ppr}{''.join(r_xml)}</a:p>")
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Text{sid}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" anchor="{anchor}" lIns="{l_ins}" rIns="{r_ins}" tIns="{t_ins}" bIns="{b_ins}"/>'
            f"<a:lstStyle/>{''.join(p_xml)}</p:txBody></p:sp>"
        )

    def table(self, x: int, y: int, col_widths: list[int], row_heights: list[int],
              cells_data: list[list[dict]], *, border_color: str = "DCE5F2"):
        """Native editable PPTX table (<a:tbl>).
        Each cell dict: {text, size, bold, color, fill, align, pad_lr, indent}."""
        sid = self.next_id()
        total_w = sum(col_widths)
        total_h = sum(row_heights)
        grid = "".join(f'<a:gridCol w="{w}"/>' for w in col_widths)
        bdr_xml = (
            f'<a:lnL w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:lnL>'
            f'<a:lnR w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:lnR>'
            f'<a:lnT w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:lnT>'
            f'<a:lnB w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:lnB>'
        )
        tr_xml = []
        for r_idx, row in enumerate(cells_data):
            rh = row_heights[r_idx]
            tc_xml = []
            for cell in row:
                sz = int(round(cell.get("size", 10) * 100))
                b = ' b="1"' if cell.get("bold") else ""
                color = cell.get("color", "1C2A3F")
                fill = cell.get("fill", "FFFFFF")
                align = cell.get("align", "l")
                pad_lr = cell.get("pad_lr", 65000)
                prefix = cell.get("prefix", "")
                text = prefix + str(cell.get("text", ""))
                tc_xml.append(
                    "<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>"
                    f'<a:p><a:pPr algn="{align}"/>'
                    f'<a:r><a:rPr lang="zh-CN" sz="{sz}"{b} dirty="0">'
                    f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
                    '<a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/>'
                    f"</a:rPr><a:t>{_x(text)}</a:t></a:r></a:p></a:txBody>"
                    f'<a:tcPr marL="{pad_lr}" marR="{pad_lr}" marT="30000" marB="30000" anchor="ctr">'
                    f"{bdr_xml}<a:solidFill><a:srgbClr val=\"{fill}\"/></a:solidFill></a:tcPr></a:tc>"
                )
            tr_xml.append(f'<a:tr h="{rh}">{"".join(tc_xml)}</a:tr>')
        self.shapes.append(
            "<p:graphicFrame><p:nvGraphicFramePr>"
            f'<p:cNvPr id="{sid}" name="Table{sid}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr>'
            "<p:nvPr/></p:nvGraphicFramePr>"
            f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{total_w}" cy="{total_h}"/></p:xfrm>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
            f"<a:tbl><a:tblPr/><a:tblGrid>{grid}</a:tblGrid>{''.join(tr_xml)}</a:tbl>"
            "</a:graphicData></a:graphic></p:graphicFrame>"
        )

    def to_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld>"
            f'<p:bg><p:bgPr><a:solidFill><a:srgbClr val="{self.bg}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
            "<p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            f"{''.join(self.shapes)}</p:spTree></p:cSld>"
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
        )


def _ppt_header(slide: _SlideBuilder, pal: dict, title: str, subtitle: str = "", badge: str = ""):
    slide.rect(0, 0, SLIDE_W, 90000, pal["primary"])
    slide.rect(500000, 310000, 70000, 370000, pal["primary"])
    slide.textbox(640000, 270000, 8600000, 440000, [
        {"runs": [(title, 20, True, pal["title"])], "align": "l"}
    ], anchor="ctr", l_ins=0, t_ins=0, b_ins=0)
    if subtitle:
        slide.textbox(640000, 690000, 9200000, 260000, [
            {"runs": [(subtitle, 10, False, pal["muted"])], "align": "l"}
        ], anchor="t", l_ins=0, t_ins=0, b_ins=0)
    if badge:
        slide.rect(SLIDE_W - 2200000, 330000, 1700000, 310000, pal["tag_bg"], line=pal["border"], radius=True)
        slide.textbox(SLIDE_W - 2200000, 330000, 1700000, 310000, [
            {"runs": [(badge, 10, True, pal["tag_fg"])], "align": "ctr"}
        ], anchor="ctr", l_ins=20000, r_ins=20000, t_ins=0, b_ins=0)
    slide.rect(500000, 990000, SLIDE_W - 1000000, 16000, pal["border"])


def _ppt_footer(slide: _SlideBuilder, pal: dict, model: dict, page_num: int, total_pages: int):
    slide.rect(500000, SLIDE_H - 490000, SLIDE_W - 1000000, 12000, pal["border"])
    left_text = " · ".join(x for x in (
        f"销量截至 {model['salesThrough']}" if model["salesThrough"] else "",
        f"计划至 {model['planEndLabel']}" if model["planEndLabel"] else "",
        f"{model['scopeLabel']}" if model["scopeLabel"] else "",
    ) if x)
    slide.textbox(500000, SLIDE_H - 430000, 9200000, 280000, [
        {"runs": [(left_text, 8.5, False, pal["muted"])], "align": "l"}
    ], anchor="ctr", l_ins=0, t_ins=0, b_ins=0)
    slide.textbox(SLIDE_W - 1800000, SLIDE_H - 430000, 1300000, 280000, [
        {"runs": [(f"{page_num:02d} / {total_pages:02d}", 9, True, pal["muted"])], "align": "r"}
    ], anchor="ctr", r_ins=0, t_ins=0, b_ins=0)


def _ppt_kpi_strip(slide: _SlideBuilder, pal: dict, model: dict, y: int, h: int):
    months = model["periodMonths"]
    avg_m = round(model["grandTotal"] / len(months)) if model["grandTotal"] is not None and months else None
    kpis = [
        ("SOP计划总量", f"{_fmt(model['grandTotal'])} 辆" if model["grandTotal"] is not None else "—",
         f"{_signed(model['grandDelta'])} 辆（{_pct(model['grandDelta'], model['grandBase'])}）"
         if model["hasBaseline"] and model["grandDelta"] is not None else f"{len(months)} 个月合计",
         _delta_color(model["grandDelta"], pal) if model["hasBaseline"] else pal["muted"]),
        ("覆盖车型 / 品牌", f"{model['modelCount']} 款",
         f"{len(model['brandRows'])} 个品牌" + (f" · {model['missingModels']}款待补填" if model["missingModels"] else " · 覆盖完整"),
         pal["muted"]),
    ]
    if model["hasBaseline"]:
        kpis.append((
            f"较{model['baselineLabel']}",
            f"{_signed(model['grandDelta'])} 辆" if model["grandDelta"] is not None else "—",
            f"上调 {model['upCount']} · 下调 {model['downCount']} · 持平 {model['flatCount']}",
            _delta_color(model["grandDelta"], pal),
        ))
    else:
        kpis.append((
            "月均计划量",
            f"{_fmt(avg_m)} 辆" if avg_m is not None else "—",
            f"{_month_label(months[0])} 起" if months else "—",
            pal["muted"],
        ))
    if model["lockRef"]:
        kpis.append((
            "最新月交车锁单",
            f"{_fmt(model['lockRef']['value'])} 辆",
            f"{_month_label(model['lockRef']['month'])} 锁单参考",
            pal["muted"],
        ))
    else:
        kpis.append((
            "重点调量车型",
            f"{len(model['topChanges'])} 款",
            f"档案 {model['recordId']}" if model["recordId"] else "本次决议范围",
            pal["muted"],
        ))
    gap = 180000
    card_w = (SLIDE_W - 1000000 - gap * 3) // 4
    for i, (lbl, val, sub, sc) in enumerate(kpis):
        x = 500000 + i * (card_w + gap)
        slide.rect(x, y, card_w, h, pal["kpi_bg"], line=pal["border"], radius=not pal["is_red"])
        if pal["is_red"]:
            slide.rect(x, y, card_w, 45000, pal["primary"])
        else:
            slide.rect(x, y, 52000, h, pal["primary"])
        slide.textbox(x + 150000, y + 110000, card_w - 220000, h - 180000, [
            {"runs": [(lbl, 10, True, pal["muted"])], "align": "l", "spc_after": 6},
            {"runs": [(val, 22, True, pal["title"])], "align": "l", "spc_after": 5},
            {"runs": [(sub, 9.5, True, sc)], "align": "l"},
        ], anchor="ctr", l_ins=0, r_ins=0, t_ins=0, b_ins=0)


def build_pptx(model: dict) -> bytes:
    """Build a valid 16:9 widescreen OOXML .pptx briefing deck."""
    pal = _palette(model["theme"])
    months = model["periodMonths"]
    slides: list[_SlideBuilder] = []

    # ---- Slide 1: Cover Slide ----
    cover = _SlideBuilder("FFFFFF")
    if pal["is_red"]:
        cover.rect(0, 0, SLIDE_W, 130000, pal["primary"])
        cover.rect(0, SLIDE_H - 130000, SLIDE_W, 130000, pal["primary"])
        cover.rect(700000, 1280000, 1800000, 380000, pal["primary"])
        cover.textbox(700000, 1280000, 1800000, 380000, [
            {"runs": [(model["levelLabel"], 12, True, "FFFFFF")], "align": "ctr"}
        ], anchor="ctr")
        cover.textbox(700000, 1900000, SLIDE_W - 1400000, 1500000, [
            {"runs": [(model["title"], 34, True, pal["title"])], "align": "l", "spc_after": 12},
            {"runs": [(f"{model['scopeLabel']} · 计划覆盖 {_month_range_text(months)}", 15, False, pal["muted"])], "align": "l"},
        ], anchor="t", l_ins=0)
        cover.rect(700000, 3650000, SLIDE_W - 1400000, 36000, pal["primary"])
        cover.rect(700000, 3725000, SLIDE_W - 1400000, 14000, pal["primary"])
        meta_fg, meta_lbl = pal["ink"], pal["muted"]
    else:
        cover.rect(0, 0, 4150000, SLIDE_H, pal["cover_panel"])
        cover.rect(4150000, 0, 65000, SLIDE_H, pal["primary"])
        cover.textbox(600000, 1100000, 3000000, 4600000, [
            {"runs": [("SOP 计委会", 14, True, "93B4F8")], "align": "l", "spc_after": 16},
            {"runs": [("会议纪要", 32, True, "FFFFFF")], "align": "l", "spc_after": 8},
            {"runs": [("汇报胶片", 24, False, "DCE7FC")], "align": "l", "spc_after": 28},
            {"runs": [(f"总计划：{ _fmt(model['grandTotal']) } 辆" if model["grandTotal"] is not None else "实时计划口径", 13, True, "FFFFFF")], "align": "l", "spc_after": 8},
            {"runs": [(f"{len(model['brandRows'])} 个品牌 · {model['modelCount']} 款车型", 11.5, False, "C4D7FA")], "align": "l"},
        ], anchor="ctr", l_ins=0)
        cover.rect(4900000, 1400000, 1900000, 360000, pal["tag_bg"], line=pal["border"], radius=True)
        cover.textbox(4900000, 1400000, 1900000, 360000, [
            {"runs": [(model["levelLabel"], 11.5, True, pal["tag_fg"])], "align": "ctr"}
        ], anchor="ctr")
        cover.textbox(4900000, 2000000, 6600000, 1800000, [
            {"runs": [(model["title"], 29, True, pal["title"])], "align": "l", "spc_after": 14},
            {"runs": [(f"{model['scopeLabel']} · 计划覆盖 {_month_range_text(months)}", 13.5, False, pal["muted"])], "align": "l"},
        ], anchor="t", l_ins=0)
        meta_fg, meta_lbl = pal["ink"], pal["muted"]

    mx, mw_total = (700000, SLIDE_W - 1400000) if pal["is_red"] else (4900000, 6600000)
    col_w = mw_total // 4
    cover.rect(mx, 4420000, mw_total, 960000, pal["meta_bg"], line=pal["border"], radius=not pal["is_red"])
    meta_pairs = [
        ("决议日期", model["meetingDate"] or "待补填"),
        ("会议期次", f"{model['period']} 第{model['meetingNo']}次"),
        ("主持人", model["host"] or "—"),
        ("纪要整理", model["author"] or "—"),
    ]
    for i, (k, v) in enumerate(meta_pairs):
        cover.textbox(mx + i * col_w + 150000, 4560000, col_w - 220000, 680000, [
            {"runs": [(k, 10, False, meta_lbl)], "align": "l", "spc_after": 6},
            {"runs": [(v, 13, True, meta_fg)], "align": "l"},
        ], anchor="ctr", l_ins=0, r_ins=0)
    cover.textbox(mx, 5750000, mw_total, 360000, [
        {"runs": [(f"销量截至 {model['salesThrough']}   ·   生成时间 {model['generatedAt']}", 10, False, pal["muted"])], "align": "l"}
    ], anchor="ctr", l_ins=0)
    slides.append(cover)

    # ---- Slide 2: Overview KPIs + Highlights + Brand Summary ----
    if model["sections"]["kpis"] or model["sections"]["highlights"] or model["sections"]["brandSummary"]:
        ov = _SlideBuilder("FFFFFF")
        _ppt_header(ov, pal, "全盘总览与品牌结构", f"计划周期：{_month_range_text(months)}", "单位：辆")
        top_y = 1220000
        if model["sections"]["kpis"]:
            _ppt_kpi_strip(ov, pal, model, top_y, 1140000)
            top_y += 1360000
        body_h = SLIDE_H - 640000 - top_y

        # Left column: highlights card
        show_hl = model["sections"]["highlights"] and bool(model["highlights"])
        show_br = model["sections"]["brandSummary"] and bool(model["brandRows"])
        if show_hl:
            hx, hw = 500000, (5150000 if show_br else SLIDE_W - 1000000)
            ov.rect(hx, top_y, hw, min(body_h, 3450000), pal["callout_bg"], line=pal["border"], radius=not pal["is_red"])
            ov.rect(hx, top_y, 65000, min(body_h, 3450000), pal["callout_accent"])
            hl_ps = [{"runs": [("核心结论速览", 13.5, True, pal["callout_accent"])], "align": "l", "spc_after": 12}]
            for item in model["highlights"][:6]:
                tc = pal["warn_fg"] if item["warn"] else pal["tag_fg"]
                hl_ps.append({
                    "runs": [(f"【{item['tag']}】 ", 10.5, True, tc), (item["text"], 10.5, False, pal["ink"])],
                    "align": "l", "spc_after": 10,
                })
            ov.textbox(hx + 180000, top_y + 150000, hw - 280000, min(body_h, 3450000) - 260000, hl_ps, anchor="t", l_ins=0)

        # Right column: brand summary table
        if show_br:
            bx = 5900000 if show_hl else 500000
            bw = SLIDE_W - 500000 - bx
            has_base = model["hasBaseline"]
            if has_base:
                cw = [int(bw * r) for r in (0.19, 0.11, 0.20, 0.14, 0.18)]
            else:
                cw = [int(bw * r) for r in (0.34, 0.16, 0.28)]
            cw.append(bw - sum(cw))
            headers = ["品牌", "车型", "计划合计", "占比"] + (["净调整", "增减幅"] if has_base else [])
            data = [[{"text": h, "size": 9.5, "bold": True, "color": pal["header_fg"], "fill": pal["header_bg"],
                      "align": "l" if i == 0 else "r"} for i, h in enumerate(headers)]]
            denom = model["grandTotal"] if model["grandTotal"] and model["grandTotal"] > 0 else 0
            for b in model["brandRows"][:10]:
                root_n = sum(1 for m in b["models"] if m["isRoot"])
                share = f"{(b['total'] * 100.0 / denom):.1f}%" if denom and b["total"] is not None else "—"
                row = [
                    {"text": b["brand"], "size": 9.5, "bold": True, "color": pal["ink"], "fill": "FFFFFF", "align": "l"},
                    {"text": str(root_n), "size": 9.5, "color": pal["ink"], "fill": "FFFFFF", "align": "r"},
                    {"text": _fmt(b["total"]), "size": 9.5, "bold": True, "color": pal["ink"], "fill": "FFFFFF", "align": "r"},
                    {"text": share, "size": 9.5, "color": pal["muted"], "fill": "FFFFFF", "align": "r"},
                ]
                if has_base:
                    dc = _delta_color(b["delta"], pal)
                    row += [
                        {"text": _signed(b["delta"]), "size": 9.5, "bold": True, "color": dc, "fill": "FFFFFF", "align": "r"},
                        {"text": _pct(b["delta"], b["baseTotal"]), "size": 9.5, "color": dc, "fill": "FFFFFF", "align": "r"},
                    ]
                data.append(row)
            t_row = [
                {"text": "合计", "size": 9.5, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "l"},
                {"text": str(model["modelCount"]), "size": 9.5, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "r"},
                {"text": _fmt(model["grandTotal"]), "size": 9.5, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "r"},
                {"text": "100.0%" if denom else "—", "size": 9.5, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "r"},
            ]
            if has_base:
                dc = _delta_color(model["grandDelta"], pal)
                t_row += [
                    {"text": _signed(model["grandDelta"]), "size": 9.5, "bold": True, "color": dc, "fill": pal["total_bg"], "align": "r"},
                    {"text": _pct(model["grandDelta"], model["grandBase"]), "size": 9.5, "bold": True, "color": dc, "fill": pal["total_bg"], "align": "r"},
                ]
            data.append(t_row)
            rh = [380000] + [min(390000, max(280000, (min(body_h, 3450000) - 380000) // max(1, len(data) - 1)))] * (len(data) - 1)
            ov.table(bx, top_y, cw, rh, data, border_color=pal["border"])
        slides.append(ov)

    # ---- Slide 3: Top Adjustments ----
    if model["sections"]["topChanges"] and model["hasBaseline"] and model["topChanges"]:
        ch = _SlideBuilder("FFFFFF")
        _ppt_header(ch, pal, "重点调量车型排行", f"对比基准：{model['baselineLabel']}",
                    f"上调{model['upCount']} · 下调{model['downCount']} · 持平{model['flatCount']}")
        tw = SLIDE_W - 1000000
        cw = [int(tw * r) for r in (0.24, 0.14, 0.14, 0.13)]
        cw.append(tw - sum(cw))
        headers = ["车型", "基准合计", "本期合计", "净调整", "主要变动月份"]
        data = [[{"text": h, "size": 10, "bold": True, "color": pal["header_fg"], "fill": pal["header_bg"],
                  "align": "r" if i in (1, 2, 3) else "l"} for i, h in enumerate(headers)]]
        for m in model["topChanges"][:11]:
            peaks = "、".join(f"{_month_label(pk['month'])} {_signed(pk['delta'])}" for pk in m["peaks"]) or "—"
            dc = _delta_color(m["delta"], pal)
            data.append([
                {"text": m["label"], "size": 10, "bold": True, "color": pal["ink"], "fill": "FFFFFF", "align": "l"},
                {"text": _fmt(m["baseTotal"]), "size": 10, "color": pal["ink"], "fill": "FFFFFF", "align": "r"},
                {"text": _fmt(m["total"]), "size": 10, "bold": True, "color": pal["ink"], "fill": "FFFFFF", "align": "r"},
                {"text": _signed(m["delta"]), "size": 10, "bold": True, "color": dc, "fill": "FFFFFF", "align": "r"},
                {"text": peaks, "size": 9.5, "color": pal["muted"], "fill": "FFFFFF", "align": "l"},
            ])
        rh = [400000] + [min(400000, max(310000, 4550000 // max(1, len(data) - 1)))] * (len(data) - 1)
        ch.table(500000, 1250000, cw, rh, data, border_color=pal["border"])
        slides.append(ch)

    # ---- Slide 4+: Monthly SOP Plan Table (auto-paginated at 11 rows per slide) ----
    if model["sections"]["monthlyTable"] and months:
        has_base = model["hasBaseline"]
        body_rows: list[list[dict]] = []
        fsize = 8.0 if len(months) >= 10 else 8.5 if len(months) >= 7 else 9.5
        for b in model["brandRows"]:
            dc = _delta_color(b["delta"], pal)
            b_cells = [{"text": b["brand"], "size": fsize, "bold": True, "color": pal["title"], "fill": pal["brand_bg"], "align": "l"}]
            b_cells += [{"text": _fmt(b["monthly"].get(mo)), "size": fsize, "bold": True, "color": pal["title"], "fill": pal["brand_bg"], "align": "r"} for mo in months]
            b_cells.append({"text": _fmt(b["total"]), "size": fsize, "bold": True, "color": pal["title"], "fill": pal["brand_bg"], "align": "r"})
            if has_base:
                b_cells.append({"text": _signed(b["delta"]), "size": fsize, "bold": True, "color": dc, "fill": pal["brand_bg"], "align": "r"})
            body_rows.append(b_cells)
            for m in b["models"]:
                dc = _delta_color(m["delta"], pal)
                m_cells = [{"text": m["model"], "size": fsize, "color": pal["ink"], "fill": "FFFFFF", "align": "l", "prefix": "  "}]
                m_cells += [{"text": _fmt(m["monthly"].get(mo)), "size": fsize, "color": pal["ink"], "fill": "FFFFFF", "align": "r"} for mo in months]
                m_cells.append({"text": _fmt(m["total"]), "size": fsize, "bold": True, "color": pal["ink"], "fill": "FFFFFF", "align": "r"})
                if has_base:
                    m_cells.append({"text": _signed(m["delta"]), "size": fsize, "bold": True, "color": dc, "fill": "FFFFFF", "align": "r"})
                body_rows.append(m_cells)
                if model["includeVersions"]:
                    for v in m["versions"]:
                        dc = _delta_color(v["delta"], pal)
                        v_cells = [{"text": v["version"], "size": max(7.0, fsize - 0.5), "color": pal["muted"], "fill": pal["version_bg"], "align": "l", "prefix": "    "}]
                        v_cells += [{"text": _fmt(v["monthly"].get(mo)), "size": max(7.0, fsize - 0.5), "color": pal["muted"], "fill": pal["version_bg"], "align": "r"} for mo in months]
                        v_cells.append({"text": _fmt(v["total"]), "size": max(7.0, fsize - 0.5), "color": pal["muted"], "fill": pal["version_bg"], "align": "r"})
                        if has_base:
                            v_cells.append({"text": _signed(v["delta"]), "size": max(7.0, fsize - 0.5), "color": dc, "fill": pal["version_bg"], "align": "r"})
                        body_rows.append(v_cells)

        g_dc = _delta_color(model["grandDelta"], pal)
        total_row = [{"text": "合计", "size": fsize, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "l"}]
        total_row += [{"text": _fmt(v), "size": fsize, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "r"} for v in model["grandMonths"]]
        total_row.append({"text": _fmt(model["grandTotal"]), "size": fsize, "bold": True, "color": pal["title"], "fill": pal["total_bg"], "align": "r"})
        if has_base:
            total_row.append({"text": _signed(model["grandDelta"]), "size": fsize, "bold": True, "color": g_dc, "fill": pal["total_bg"], "align": "r"})

        per_page = 11
        chunks = [body_rows[i:i + per_page] for i in range(0, len(body_rows), per_page)] or [[]]
        if len(chunks[-1]) < per_page:
            chunks[-1].append(total_row)
        else:
            chunks.append([total_row])

        tw = SLIDE_W - 1000000
        num_cols = len(months) + 1 + (1 if has_base else 0)
        name_w = int(tw * (0.20 if len(months) <= 7 else 0.16))
        each_w = max(560000, (tw - name_w) // num_cols)
        cw = [tw - each_w * num_cols] + [each_w] * num_cols
        headers = [f"品牌 / 车型{' / 版本' if model['includeVersions'] else ''}"] + [_month_label(m) for m in months] + ["合计"] + (["较基准"] if has_base else [])
        header_row = [{"text": h, "size": fsize, "bold": True, "color": pal["header_fg"], "fill": pal["header_bg"],
                       "align": "l" if i == 0 else "r", "pad_lr": 35000} for i, h in enumerate(headers)]
        for c_idx, chunk in enumerate(chunks):
            sl = _SlideBuilder("FFFFFF")
            label = "分月SOP计划明细" + ("（续）" if c_idx > 0 else "")
            _ppt_header(sl, pal, label, f"覆盖周期：{_month_range_text(months)}", f"单位：辆 · {c_idx + 1}/{len(chunks)}")
            normalized = [[{**cell, "pad_lr": 35000} for cell in row] for row in chunk]
            data = [header_row] + normalized
            rh = [380000] + [min(390000, max(310000, 4450000 // max(1, len(chunk))))] * len(chunk)
            sl.table(500000, 1210000, cw, rh, data, border_color=pal["border"])
            slides.append(sl)

    # ---- Last Slide: Resolutions & Actions ----
    has_res = model["sections"]["resolutions"] and bool(model["resolutions"])
    has_act = model["sections"]["actions"] and bool(model["actions"])
    if has_res or has_act:
        ra = _SlideBuilder("FFFFFF")
        _ppt_header(ra, pal, "会议决议与后续待办", f"{model['period']} · 第 {model['meetingNo']} 次", model["levelLabel"])
        if has_res:
            rw = 5200000 if has_act else SLIDE_W - 1000000
            ra.rect(500000, 1260000, rw, 4650000, pal["callout_bg"], line=pal["border"], radius=not pal["is_red"])
            res_ps = [{"runs": [("会议决议事项", 13.5, True, pal["title"])], "align": "l", "spc_after": 12}]
            for i, line in enumerate(model["resolutions"][:12], 1):
                res_ps.append({
                    "runs": [(f"{i}. ", 11, True, pal["primary"]), (line, 11, False, pal["ink"])],
                    "align": "l", "spc_after": 9,
                })
            ra.textbox(690000, 1440000, rw - 380000, 4300000, res_ps, anchor="t", l_ins=0)
        if has_act:
            ax = 5950000 if has_res else 500000
            aw = SLIDE_W - 500000 - ax
            cw = [aw - 2450000, 1250000, 1200000]
            headers = ["待办事项", "责任人", "截止日期"]
            data = [[{"text": h, "size": 10, "bold": True, "color": pal["header_fg"], "fill": pal["header_bg"], "align": "l"} for h in headers]]
            for a in model["actions"][:12]:
                data.append([
                    {"text": a["task"], "size": 10, "color": pal["ink"], "fill": "FFFFFF", "align": "l"},
                    {"text": a["owner"], "size": 10, "color": pal["ink"], "fill": "FFFFFF", "align": "l"},
                    {"text": a["due"], "size": 9.5, "color": pal["muted"], "fill": "FFFFFF", "align": "l"},
                ])
            rh = [390000] + [min(390000, max(300000, 4250000 // max(1, len(data) - 1)))] * (len(data) - 1)
            ra.table(ax, 1260000, cw, rh, data, border_color=pal["border"])
        slides.append(ra)

    total_pages = len(slides)
    for idx, sl in enumerate(slides, 1):
        if idx > 1:
            _ppt_footer(sl, pal, model, idx, total_pages)

    # Assemble valid OOXML PPTX ZIP package
    sld_ids = "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, total_pages + 1))
    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f"<p:sldIdLst>{sld_ids}</p:sldIdLst>"
        f'<p:sldSz cx="{SLIDE_W}" cy="{SLIDE_H}" type="screen16x9"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        "</p:presentation>"
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        + "".join(
            f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
            for i in range(1, total_pages + 1)
        )
        + f'<Relationship Id="rId{total_pages + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>'
        "</Relationships>"
    )
    slide_master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        "</p:spTree></p:cSld>"
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
        'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        "</p:sldMaster>"
    )
    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        "</Relationships>"
    )
    slide_layout_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank" preserve="1">'
        '<p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        "</p:spTree></p:cSld>"
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )
    layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        "</Relationships>"
    )
    theme_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="SOPTheme">'
        '<a:themeElements>'
        '<a:clrScheme name="SOP">'
        '<a:dk1><a:srgbClr val="1C2A3F"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="0F2447"/></a:dk2><a:lt2><a:srgbClr val="F4F7FC"/></a:lt2>'
        '<a:accent1><a:srgbClr val="2859F5"/></a:accent1><a:accent2><a:srgbClr val="14764A"/></a:accent2>'
        '<a:accent3><a:srgbClr val="B42323"/></a:accent3><a:accent4><a:srgbClr val="D97706"/></a:accent4>'
        '<a:accent5><a:srgbClr val="475569"/></a:accent5><a:accent6><a:srgbClr val="0EA5E9"/></a:accent6>'
        '<a:hlink><a:srgbClr val="2859F5"/></a:hlink><a:folHlink><a:srgbClr val="64748B"/></a:folHlink>'
        "</a:clrScheme>"
        '<a:fontScheme name="SOP"><a:majorFont><a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface="Microsoft YaHei"/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface="Microsoft YaHei"/></a:minorFont></a:fontScheme>'
        '<a:fmtScheme name="SOP"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="6350"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="12700"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        "</a:fmtScheme></a:themeElements></a:theme>"
    )
    slide_overrides = "".join(
        f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        for i in range(1, total_pages + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        f"{slide_overrides}</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        "</Relationships>"
    )
    slide_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("ppt/presentation.xml", presentation_xml.encode("utf-8"))
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels.encode("utf-8"))
        zf.writestr("ppt/slideMasters/slideMaster1.xml", slide_master_xml.encode("utf-8"))
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", slide_layout_xml.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", layout_rels.encode("utf-8"))
        zf.writestr("ppt/theme/theme1.xml", theme_xml.encode("utf-8"))
        for idx, sl in enumerate(slides, 1):
            zf.writestr(f"ppt/slides/slide{idx}.xml", sl.to_xml().encode("utf-8"))
            zf.writestr(f"ppt/slides/_rels/slide{idx}.xml.rels", slide_rels.encode("utf-8"))
    return buf.getvalue()


def export_minutes(body) -> tuple[bytes, str, str]:
    """Validate payload and return (content_bytes, filename, media_type)."""
    if not isinstance(body, dict):
        raise ValidationError("请求格式无效。")
    fmt_name = body.get("format")
    if fmt_name not in {"docx", "pptx"}:
        raise ValidationError("纪要导出格式仅支持 Word (.docx) 或 PPT (.pptx)。")
    model = _validate_model(body.get("model"))
    filename = _sanitize_filename(model["title"], fmt_name)
    if fmt_name == "docx":
        return build_docx(model), filename, DOCX_MIME
    return build_pptx(model), filename, PPTX_MIME
