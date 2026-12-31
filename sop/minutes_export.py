"""Pure-Python OpenXML (.docx / .pptx) generator for committee meeting minutes.

- Word (.docx): Formal official document (正式公文), strictly 宋体 (SimSun),
  headings 小四 (12pt) bold, body content 五号 (10.5pt), preserving Image 1
  forecast table shading (#E7E6E6 past/上期, #FCE4E4 forecast/合计) and exact
  2+K option-mix layout (horizontal 版本 + vertical other dimensions).
  - Level 3 (二级授权): single brand, includes per-model option mix tables, no all-models total chapter.
  - Level 2 (二级计委): all brands combined, no option mix tables, includes all-models total chapter.
- PowerPoint (.pptx): 16:9 Huawei-style briefing deck (纯白整页、红标题、蓝导语、微软雅黑).
  - Order: Cover -> optional Lock Overview (2×4 mini charts) -> Per-Model slides
           (dual-axis combo chart + year-split S&OP table) -> Brand-Grouped Summary slides
           (2 brands/page, year-split columns) -> optional Resolutions/Actions.
"""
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
MAX_DIMS = 15
MAX_DIM_ITEMS = 40
MAX_TREND_WEEKS = 36
MAX_TREND_SERIES = 10
MAX_MINI_MONTHS = 14

PPT_FONT = "微软雅黑"
MIX_BAR_PALETTE = ("FFF2CC", "E2F0D9", "C8E8E8", "A8D8EA", "A0C1E8", "DCC5ED", "F0C8C8", "F8D8B0")

_CN_DIGITS = "〇一二三四五六七八九"

# Shared colors matching user reference screenshots 1:1
C_RED = "C00000"
C_BLUE = "0070C0"
C_BLACK = "000000"
C_INK = "1F1F1F"
C_BODY = "333333"
C_MUTED = "595959"
C_BASE_BAR = "929AA5"
C_WHITE = "FFFFFF"
C_WARM = "FFF2CC"
C_PINK = "FCE4E4"
C_SKY = "DDEBF7"
C_GRAY_PAST = "E7E6E6"
C_GRAY_PREV = "F2F2F2"
C_GRAY_TOTAL = "D9D9D9"
C_BORDER_PPT = "595959"
C_BORDER_LIGHT = "D9DDE3"
C_GRID = "E5E7EB"
C_GRID_MINI = "F2F2F2"
C_MINI_LOCK = "9DC3E6"
C_MINI_PLAN = "F8CBAD"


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


def _safe_float(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return float(value)
    return None


def _fmt(value) -> str:
    n = _safe_num(value)
    if n is None:
        return "—"
    return f"{int(n):,}" if isinstance(n, int) else f"{n:,.2f}"


def _fmt_wan_short(value) -> str:
    n = _safe_num(value)
    if n is None:
        return "—"
    if abs(n) >= 10000:
        return f"{n / 10000.0:.2f}".rstrip("0").rstrip(".") + "万"
    return f"{n / 10000.0:.2f}万" if abs(n) >= 1000 else _fmt(n)


def _fmt_wan_or_tai(value) -> str:
    n = _safe_num(value)
    if n is None:
        return "—"
    if abs(n) >= 10000:
        wan = n / 10000.0
        txt = f"{wan:.2f}".rstrip("0").rstrip(".")
        return f"{txt}万台"
    return f"{_fmt(n)}台"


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


def _cn_num(n: int) -> str:
    n = int(n)
    if n <= 0:
        return "零"
    chars = "零一二三四五六七八九"
    if n < 10:
        return chars[n]
    if n == 10:
        return "十"
    if n < 20:
        return "十" + chars[n % 10]
    if n < 100:
        tens, ones = divmod(n, 10)
        return chars[tens] + "十" + (chars[ones] if ones else "")
    return str(n)


def _cn_date(iso_date: str) -> str:
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", (iso_date or "").strip())
    if not m:
        return ""
    y_str, mo_str, d_str = m.groups()
    y_cn = "".join(_CN_DIGITS[int(ch)] for ch in y_str)
    return f"{y_cn}年{_cn_num(int(mo_str))}月{_cn_num(int(d_str))}日"


def _month_label(month: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}", month or ""):
        return f"{month[:4]}.{month[5:]}"
    return _safe_str(month, 20)


def _month_short_cn(month: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}", month or ""):
        return f"{int(month[5:7])}月"
    return _safe_str(month, 20)


def _short_month_headers(months: list[str]) -> list[str]:
    years = {m[:4] for m in months if re.fullmatch(r"\d{4}-\d{2}", m or "")}
    multi_year = len(years) > 1
    out: list[str] = []
    prev_year = None
    for m in months:
        if re.fullmatch(r"\d{4}-\d{2}", m or ""):
            yr, mo = m[:4], int(m[5:7])
            if multi_year and (prev_year is None or yr != prev_year):
                out.append(f"{yr[2:]}年{mo}月")
            else:
                out.append(f"{mo}月")
            prev_year = yr
        else:
            out.append(_safe_str(m, 20))
    return out


def _split_year_blocks(months: list[str]) -> list[dict]:
    """Group YYYY-MM months into calendar-year blocks for PPT year-split tables."""
    if not months:
        return []
    raw_groups: list[tuple[str, list[str]]] = []
    for mo in months:
        yr = mo[:4] if re.fullmatch(r"\d{4}-\d{2}", mo or "") else ""
        if not raw_groups or raw_groups[-1][0] != yr:
            raw_groups.append((yr, [mo]))
        else:
            raw_groups[-1][1].append(mo)

    multi = len(raw_groups) > 1
    blocks: list[dict] = []
    for idx, (yr, group_months) in enumerate(raw_groups):
        yy = yr[2:] if len(yr) == 4 else ""
        if not yr:
            total_lbl, base_lbl, delta_lbl = "合计", "上期", "变化"
            headers = [_safe_str(m, 20) for m in group_months]
        else:
            m1, m2 = int(group_months[0][5:7]), int(group_months[-1][5:7])
            if len(group_months) == 12 or idx == 0:
                total_lbl = f"{yy}年合计"
                base_lbl = f"{yy}年上期"
                delta_lbl = f"{yy}年变化"
            else:
                rng = f"{m1}-{m2}月" if m1 != m2 else f"{m1}月"
                total_lbl = f"{rng}合计"
                base_lbl = f"{rng}上期"
                delta_lbl = "变化"
            headers = []
            for j, m in enumerate(group_months):
                mo_n = int(m[5:7])
                if multi and idx > 0 and j == 0:
                    headers.append(f"{yy}年{mo_n}月")
                else:
                    headers.append(f"{mo_n}月")
        blocks.append({
            "year": yr,
            "months": group_months,
            "headers": headers,
            "totalLabel": total_lbl,
            "baseLabel": base_lbl,
            "deltaLabel": delta_lbl,
        })
    return blocks


def _sum_months(monthly_map: dict, ms: list[str]):
    vals = [monthly_map.get(m) for m in ms if monthly_map.get(m) is not None]
    if not vals:
        return None
    s = sum(vals)
    return int(s) if isinstance(s, int) or float(s).is_integer() else round(float(s), 2)


def _month_range_short(months: list[str]) -> str:
    if not months:
        return ""
    if len(months) == 1:
        m = months[0]
        if re.fullmatch(r"\d{4}-\d{2}", m or ""):
            return f"{m[2:4]}年{int(m[5:7])}月"
        return _safe_str(m, 20)
    a, b = months[0], months[-1]
    if re.fullmatch(r"\d{4}-\d{2}", a or "") and re.fullmatch(r"\d{4}-\d{2}", b or ""):
        if a[:4] == b[:4]:
            return f"{a[2:4]}年{int(a[5:7])}-{int(b[5:7])}月"
        return f"{a[2:4]}年{int(a[5:7])}月-{b[2:4]}年{int(b[5:7])}月"
    return f"{a}-{b}"


def _month_range_text(months: list[str]) -> str:
    if not months:
        return "无"
    if len(months) == 1:
        return _month_label(months[0])
    return f"{_month_label(months[0])}—{_month_label(months[-1])}（{len(months)}个月）"


def _format_meeting_time(meeting_time: str, meeting_date: str) -> str:
    if meeting_time:
        return meeting_time
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", (meeting_date or "").strip())
    if m:
        return f"{int(m.group(1))}/{int(m.group(2))}/{int(m.group(3))}"
    return meeting_date or ""


def _sanitize_filename(title: str, ext: str, level: int = 2) -> str:
    fallback = "一级计委会议纪要" if ext == "pptx" else ("三级计委计划授权会议纪要" if level == 3 else "二级计委会议纪要")
    raw = (title or "").replace("\r", " ").replace("\n", " ").strip()
    name = re.sub(r'[\\/:*?"<>|\t]+', "_", raw).strip(" .")
    if not name:
        name = fallback
    name = name[:100]
    if not name.lower().endswith(f".{ext}"):
        name = f"{name}.{ext}"
    return name


def _default_doc_title_lines(model: dict) -> tuple[str, str]:
    level = model["level"]
    custom = (model["title"] or "").strip()
    period_m = re.match(r"^(\d{4})-(\d{1,2})", model["period"] or "")
    period_cn = f"{period_m.group(1)[2:]}年{int(period_m.group(2))}月" if period_m else (model["period"] or "")
    meeting_no_cn = _cn_num(model["meetingNo"] or 1)
    if level == 3:
        line1 = "智选车二级计委计划授权会议"
        brand_prefix = model["brandRows"][0]["brand"] if len(model["brandRows"]) == 1 else (model["scopeLabel"] or "")
        default_l2 = f"{brand_prefix}项目{period_cn}第{meeting_no_cn}次会议纪要"
    else:
        line1 = "智选车二级计委会会议"
        default_l2 = f"鸿蒙智行{period_cn}第{meeting_no_cn}次会议纪要"
    if custom:
        parts = [p.strip() for p in re.split(r"\r?\n", custom) if p.strip()]
        if len(parts) >= 2:
            return parts[0], parts[1]
        return line1, parts[0]
    return line1, default_l2


def _validate_option_mix(raw_mix) -> list[dict]:
    if not isinstance(raw_mix, list):
        return []
    out = []
    for d in raw_mix[:MAX_DIMS]:
        if not isinstance(d, dict):
            continue
        dim = _safe_str(d.get("dimension"), 60)
        if not dim:
            continue
        items = []
        for it in (d.get("items") or [])[:MAX_DIM_ITEMS]:
            if not isinstance(it, dict):
                continue
            opt = _safe_str(it.get("option"), 120)
            if not opt:
                continue
            share = _safe_float(it.get("share"))
            share_text = _safe_str(it.get("shareText"), 30)
            if not share_text and share is not None:
                share_text = f"{share * 100:.2f}%" if share <= 1 else f"{share:.2f}%"
            items.append({"option": opt, "share": share, "shareText": share_text or "—"})
        if items:
            out.append({"dimension": dim, "items": items})
    return out


def _validate_weekly_trend(raw_trend) -> dict | None:
    if not isinstance(raw_trend, dict):
        return None
    periods = [_safe_str(p, 20) for p in (raw_trend.get("periods") or [])[:MAX_TREND_WEEKS] if _safe_str(p, 20)]
    if not periods:
        return None
    n = len(periods)
    totals = [_safe_float(v) or 0.0 for v in (raw_trend.get("totals") or [])]
    if len(totals) < n:
        totals.extend([0.0] * (n - len(totals)))
    totals = totals[:n]
    series = []
    for s in (raw_trend.get("series") or [])[:MAX_TREND_SERIES]:
        if not isinstance(s, dict):
            continue
        name = _safe_str(s.get("name"), 80)
        if not name:
            continue
        vals = [_safe_float(v) or 0.0 for v in (s.get("values") or [])]
        if len(vals) < n:
            vals.extend([0.0] * (n - len(vals)))
        vals = [max(0.0, v) for v in vals[:n]]
        series.append({"name": name, "values": vals})
    return {
        "title": _safe_str(raw_trend.get("title"), 120),
        "periods": periods,
        "totals": totals,
        "series": series,
    }


def _validate_model(raw, *, default_level: int = 2) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError("纪要数据格式无效。")
    period_months = raw.get("periodMonths")
    if not isinstance(period_months, list) or len(period_months) > MAX_MONTHS:
        raise ValidationError(f"覆盖月份须为列表且不超过 {MAX_MONTHS} 个月。")
    months = [_safe_str(m, 20) for m in period_months]

    raw_level = _safe_num(raw.get("level"))
    level = int(raw_level) if raw_level in (1, 2, 3) else default_level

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
                        "baseMonthly": {mo: _safe_num((v.get("baseMonthly") or {}).get(mo)) for mo in months},
                        "total": _safe_num(v.get("total")),
                        "delta": _safe_num(v.get("delta")),
                    })
            peaks = [
                {"month": _safe_str(pk.get("month"), 20), "delta": _safe_num(pk.get("delta"))}
                for pk in (m.get("peaks") or [])[:5] if isinstance(pk, dict)
            ]
            rl_raw = m.get("recentLock")
            recent_lock = (
                {"month": _safe_str(rl_raw.get("month"), 20), "value": _safe_num(rl_raw.get("value"))}
                if isinstance(rl_raw, dict) and _safe_num(rl_raw.get("value")) is not None else None
            )
            ls_raw = m.get("latestStock")
            latest_stock = (
                {"month": _safe_str(ls_raw.get("month"), 20), "value": _safe_num(ls_raw.get("value"))}
                if isinstance(ls_raw, dict) and _safe_num(ls_raw.get("value")) is not None else None
            )
            milestones = [
                {"month": _safe_str(ms.get("month"), 20), "label": _safe_str(ms.get("label"), 60)}
                for ms in (m.get("stageMilestones") or [])[:2]
                if isinstance(ms, dict) and _safe_str(ms.get("month"), 20) and _safe_str(ms.get("label"), 60)
            ]
            b_models.append({
                "brand": _safe_str(m.get("brand"), 80),
                "model": _safe_str(m.get("model"), 120),
                "label": _safe_str(m.get("label"), 160),
                "isRoot": m.get("isRoot") is not False,
                "monthly": {mo: _safe_num((m.get("monthly") or {}).get(mo)) for mo in months},
                "baseMonthly": {mo: _safe_num((m.get("baseMonthly") or {}).get(mo)) for mo in months},
                "lockMonthly": {mo: _safe_num((m.get("lockMonthly") or {}).get(mo)) for mo in months},
                "total": _safe_num(m.get("total")),
                "baseTotal": _safe_num(m.get("baseTotal")),
                "delta": _safe_num(m.get("delta")),
                "peaks": peaks,
                "versions": versions,
                "recentLock": recent_lock,
                "latestStock": latest_stock,
                "optionMix": _validate_option_mix(m.get("optionMix")) if level == 3 else [],
                "weeklyLockTrend": _validate_weekly_trend(m.get("weeklyLockTrend")),
                "stageMilestones": milestones,
            })
        brand_rows.append({
            "brand": _safe_str(b.get("brand"), 80),
            "models": b_models,
            "monthly": {mo: _safe_num((b.get("monthly") or {}).get(mo)) for mo in months},
            "baseMonthly": {mo: _safe_num((b.get("baseMonthly") or {}).get(mo)) for mo in months},
            "total": _safe_num(b.get("total")),
            "baseTotal": _safe_num(b.get("baseTotal")),
            "delta": _safe_num(b.get("delta")),
        })

    resolutions = [_safe_str(x, 500) for x in (raw.get("resolutions") or [])[:MAX_LINES] if _safe_str(x, 500)]
    actions = []
    for a in (raw.get("actions") or [])[:MAX_LINES]:
        if isinstance(a, dict):
            task = _safe_str(a.get("task"), 300)
            if task:
                actions.append({
                    "task": task,
                    "owner": _safe_str(a.get("owner"), 80, ""),
                    "due": _safe_str(a.get("due"), 60, ""),
                })

    sec_raw = raw.get("sections") or {}
    sections = {
        "monthlyTable": sec_raw.get("monthlyTable") is not False,
        "optionMix": (sec_raw.get("optionMix") is not False) if level == 3 else False,
        "grandTotal": (sec_raw.get("grandTotal") is not False) if level == 2 else False,
        "lockOverview": sec_raw.get("lockOverview") is not False,
        "modelSlides": sec_raw.get("modelSlides") is not False,
        "summarySlides": sec_raw.get("summarySlides", sec_raw.get("brandSummary", True)) is not False,
        "resolutions": sec_raw.get("resolutions") is not False,
        "actions": sec_raw.get("actions") is not False,
    }

    grand_months = [_safe_num(v) for v in (raw.get("grandMonths") or [])]
    if len(grand_months) < len(months):
        grand_months.extend([None] * (len(months) - len(grand_months)))
    grand_months = grand_months[:len(months)]

    grand_base_months = [_safe_num(v) for v in (raw.get("grandBaseMonths") or [])]
    if not grand_base_months:
        grand_base_months = [
            _sum_months({str(i): b["baseMonthly"].get(mo) for i, b in enumerate(brand_rows)},
                        [str(i) for i in range(len(brand_rows))])
            for mo in months
        ]
    else:
        if len(grand_base_months) < len(months):
            grand_base_months.extend([None] * (len(months) - len(grand_base_months)))
        grand_base_months = grand_base_months[:len(months)]

    lock_ov_raw = raw.get("lockOverview")
    lock_overview = None
    if isinstance(lock_ov_raw, dict) and isinstance(lock_ov_raw.get("items"), list):
        items = []
        for it in lock_ov_raw["items"][:20]:
            if not isinstance(it, dict):
                continue
            mdl = _safe_str(it.get("model"), 120)
            if not mdl:
                continue
            t_months = [_safe_str(tm, 20) for tm in (it.get("trendMonths") or [])[:MAX_MINI_MONTHS] if _safe_str(tm, 20)]
            n_t = len(t_months)
            t_locks = [_safe_num(v) for v in (it.get("trendLocks") or [])][:n_t]
            t_plans = [_safe_num(v) for v in (it.get("trendPlans") or [])][:n_t]
            if len(t_locks) < n_t:
                t_locks.extend([None] * (n_t - len(t_locks)))
            if len(t_plans) < n_t:
                t_plans.extend([None] * (n_t - len(t_plans)))
            items.append({
                "brand": _safe_str(it.get("brand"), 80),
                "model": mdl,
                "lock": _safe_num(it.get("lock")),
                "currentPlan": _safe_num(it.get("currentPlan")),
                "periodTotal": _safe_num(it.get("periodTotal")),
                "trendMonths": t_months,
                "trendLocks": t_locks,
                "trendPlans": t_plans,
            })
        monthly_totals = [
            {"month": _safe_str(mt.get("month"), 20), "total": _safe_num(mt.get("total"))}
            for mt in (lock_ov_raw.get("monthlyTotals") or [])[:MAX_MONTHS]
            if isinstance(mt, dict) and _safe_str(mt.get("month"), 20)
        ]
        if items:
            lock_overview = {
                "latestMonth": _safe_str(lock_ov_raw.get("latestMonth"), 20),
                "totalLock": _safe_num(lock_ov_raw.get("totalLock")),
                "monthlyTotals": monthly_totals,
                "items": items,
            }

    model_count = _safe_num(raw.get("modelCount"))
    if model_count is None:
        model_count = sum(sum(1 for m in b["models"] if m["isRoot"]) for b in brand_rows)

    cc_raw = raw.get("ccTo")
    cc_to = _safe_str(cc_raw, 300) if cc_raw is not None else "二级计委成员"
    period_str = _safe_str(raw.get("period"), 20)
    current_month = _safe_str(raw.get("currentMonth"), 20) or period_str

    return {
        "level": level,
        "title": _safe_str(raw.get("title"), 160),
        "levelLabel": _safe_str(raw.get("levelLabel"), 60) or ("一级计委" if level == 1 else "三级计委" if level == 3 else "二级计委"),
        "period": period_str,
        "currentMonth": current_month,
        "meetingNo": int(_safe_num(raw.get("meetingNo")) or 1),
        "meetingDate": _safe_str(raw.get("meetingDate"), 30),
        "meetingTime": _safe_str(raw.get("meetingTime"), 100),
        "location": _safe_str(raw.get("location"), 160),
        "attendees": _safe_str(raw.get("attendees"), 600),
        "host": _safe_str(raw.get("host"), 120),
        "author": _safe_str(raw.get("author"), 120),
        "reviewer": _safe_str(raw.get("reviewer"), 120),
        "reportTo": _safe_str(raw.get("reportTo"), 200),
        "mainTo": _safe_str(raw.get("mainTo"), 400),
        "ccTo": cc_to,
        "scopeLabel": _safe_str(raw.get("scopeLabel"), 120),
        "periodMonths": months,
        "brandRows": brand_rows,
        "modelCount": int(model_count),
        "grandMonths": grand_months,
        "grandBaseMonths": grand_base_months,
        "grandTotal": _safe_num(raw.get("grandTotal")),
        "grandBase": _safe_num(raw.get("grandBase")),
        "grandDelta": _safe_num(raw.get("grandDelta")),
        "hasBaseline": bool(raw.get("hasBaseline")),
        "baselineLabel": _safe_str(raw.get("baselineLabel"), 60) or "上期",
        "optionMixBasisLabel": _safe_str(raw.get("optionMixBasisLabel"), 100),
        "lockOverview": lock_overview,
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


def _baseline_short_label(label: str) -> str:
    txt = (label or "上期").strip()
    return "上期" if txt.startswith("上期") else txt[:8]


# ---------------------------------------------------------------------------
# Pure-Python DOCX builder (正式公文：全宋体、标题小四、内容五号、保留预测表色)
# ---------------------------------------------------------------------------

def _w_run(text: str, *, size: int = 21, bold: bool = False, color: str = C_BLACK) -> str:
    """Create a Word run (<w:r>) strictly in SimSun (宋体). size in half-points (21=五号, 24=小四)."""
    b = "<w:b/><w:bCs/>" if bold else ""
    return (
        "<w:r><w:rPr>"
        '<w:rFonts w:ascii="SimSun" w:hAnsi="SimSun" w:eastAsia="SimSun" w:cs="SimSun"/>'
        f'{b}<w:color w:val="{color}"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        f'</w:rPr><w:t xml:space="preserve">{_x(text)}</w:t></w:r>'
    )


def _w_field_run(field_name: str, *, size: int = 18, color: str = C_MUTED) -> str:
    rpr = (
        "<w:rPr>"
        '<w:rFonts w:ascii="SimSun" w:hAnsi="SimSun" w:eastAsia="SimSun" w:cs="SimSun"/>'
        f'<w:color w:val="{color}"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        "</w:rPr>"
    )
    return (
        f'<w:r>{rpr}<w:fldChar w:fldCharType="begin"/></w:r>'
        f'<w:r>{rpr}<w:instrText xml:space="preserve"> {field_name} </w:instrText></w:r>'
        f'<w:r>{rpr}<w:fldChar w:fldCharType="separate"/></w:r>'
        f'<w:r>{rpr}<w:t>1</w:t></w:r>'
        f'<w:r>{rpr}<w:fldChar w:fldCharType="end"/></w:r>'
    )


def _w_p(runs: str, *, align: str = "left", before: int = 0, after: int = 60,
         line: int = 300, first_line_chars: int = 0, keep_next: bool = False) -> str:
    kn = "<w:keepNext/>" if keep_next else ""
    ind = f'<w:ind w:firstLineChars="{first_line_chars}" w:firstLine="{first_line_chars * 2}"/>' if first_line_chars else ""
    jc = f'<w:jc w:val="{align}"/>' if align != "left" else ""
    return (
        f"<w:p><w:pPr>{kn}"
        f'<w:spacing w:before="{before}" w:after="{after}" w:line="{line}" w:lineRule="auto"/>'
        f"{ind}{jc}</w:pPr>{runs}</w:p>"
    )


def _w_cell(paragraphs: str, width: int, *, fill: str = C_WHITE, grid_span: int = 1,
            v_merge: str = "", valign: str = "center", pad_tb: int = 60, pad_lr: int = 45) -> str:
    gs = f'<w:gridSpan w:val="{grid_span}"/>' if grid_span > 1 else ""
    if v_merge == "restart":
        vm = '<w:vMerge w:val="restart"/>'
    elif v_merge == "continue":
        vm = "<w:vMerge/>"
    else:
        vm = ""
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{gs}{vm}'
        f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>'
        f'<w:tcMar><w:top w:w="{pad_tb}" w:type="dxa"/><w:left w:w="{pad_lr}" w:type="dxa"/>'
        f'<w:bottom w:w="{pad_tb}" w:type="dxa"/><w:right w:w="{pad_lr}" w:type="dxa"/></w:tcMar>'
        f'<w:vAlign w:val="{valign}"/></w:tcPr>{paragraphs}</w:tc>'
    )


def _w_table(rows_xml: list[str], col_widths: list[int], *, top_sz: int = 12,
             bottom_sz: int = 12, side_sz: int = 4, inside_h: int = 4, inside_v: int = 4) -> str:
    total = sum(col_widths)
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in col_widths)
    side_xml = (
        f'<w:left w:val="single" w:sz="{side_sz}" w:space="0" w:color="000000"/>'
        if side_sz > 0 else '<w:left w:val="none"/>'
    )
    right_xml = (
        f'<w:right w:val="single" w:sz="{side_sz}" w:space="0" w:color="000000"/>'
        if side_sz > 0 else '<w:right w:val="none"/>'
    )
    iv_xml = (
        f'<w:insideV w:val="single" w:sz="{inside_v}" w:space="0" w:color="000000"/>'
        if inside_v > 0 else '<w:insideV w:val="none"/>'
    )
    tbl_bdr = (
        f'<w:top w:val="single" w:sz="{top_sz}" w:space="0" w:color="000000"/>'
        f"{side_xml}"
        f'<w:bottom w:val="single" w:sz="{bottom_sz}" w:space="0" w:color="000000"/>'
        f"{right_xml}"
        f'<w:insideH w:val="single" w:sz="{inside_h}" w:space="0" w:color="000000"/>'
        f"{iv_xml}"
    )
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="{total}" w:type="dxa"/>'
        f"<w:tblBorders>{tbl_bdr}</w:tblBorders>"
        '<w:tblLayout w:type="fixed"/>'
        f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(rows_xml)}</w:tbl>"
    )


def _w_row(cells: list[str], *, header: bool = False, min_height: int = 0) -> str:
    trpr = ["<w:cantSplit/>"]
    if header:
        trpr.append("<w:tblHeader/>")
    if min_height > 0:
        trpr.append(f'<w:trHeight w:val="{min_height}" w:hRule="atLeast"/>')
    return f"<w:tr><w:trPr>{''.join(trpr)}</w:trPr>{''.join(cells)}</w:tr>"


def _conclusion_sentence(label: str, months: list[str], total, base_total, delta, baseline_label: str) -> str:
    rng = _month_range_short(months)
    total_txt = f"{_fmt(total)}台" if total is not None else "待定"
    base_short = _baseline_short_label(baseline_label)
    if delta is not None and base_total is not None:
        if delta > 0:
            diff_txt = f"，较{base_short}增加{_fmt(delta)}台（{_pct(delta, base_total)}）"
        elif delta < 0:
            diff_txt = f"，较{base_short}减少{_fmt(abs(delta))}台（{_pct(delta, base_total)}）"
        else:
            diff_txt = f"，较{base_short}持平"
    else:
        diff_txt = ""
    return f"经讨论，本期建议{label}（{rng}）预测总量{total_txt}{diff_txt}。"


def _option_mix_word_table(option_mix: list[dict], usable: int) -> str:
    """Exact 2+K option-mix table matching media_1798686341347_e62923e8.jpg.

    - Header: [配置选项 (gridSpan=2)] | [比例 (gridSpan=K)]
    - 版本 (horizontal): [版本 (gridSpan=2, vMerge)] | [ver1 | ver2 | ...] / [pct1 | pct2 | ...]
    - Other dims (vertical): [dim (vMerge)] | [option] | [pct (gridSpan=K)]
    """
    ver_dim = next((d for d in option_mix if d["dimension"] == "版本"), None)
    other_dims = [d for d in option_mix if d["dimension"] != "版本"]

    k_cols = min(5, len(ver_dim["items"])) if ver_dim else 1
    k_cols = max(1, k_cols)

    c0_w = int(usable * 0.16)
    c1_w = int(usable * 0.28)
    rem_w = usable - c0_w - c1_w
    each_w = rem_w // k_cols
    col_widths = [c0_w, c1_w] + [each_w] * (k_cols - 1) + [rem_w - each_w * (k_cols - 1)]
    right_span_w = sum(col_widths[2:])

    rows = [
        _w_row([
            _w_cell(_w_p(_w_run("配置选项", size=19, bold=True), align="center", after=0, line=240, keep_next=True),
                    c0_w + c1_w, grid_span=2, pad_tb=62, pad_lr=40),
            _w_cell(_w_p(_w_run("比例", size=19, bold=True), align="center", after=0, line=240, keep_next=True),
                    right_span_w, grid_span=k_cols, pad_tb=62, pad_lr=40),
        ], header=True)
    ]

    # 1. Horizontal 版本 block
    if ver_dim:
        items = ver_dim["items"]
        chunks = [items[i:i + k_cols] for i in range(0, len(items), k_cols)]
        for ci, chunk in enumerate(chunks):
            name_cells = [
                _w_cell(
                    _w_p(_w_run("版本", size=18, bold=True), align="center", after=0, line=240) if ci == 0 else _w_p("", after=0, line=220),
                    c0_w + c1_w, grid_span=2, v_merge="restart" if ci == 0 else "continue", pad_tb=55, pad_lr=40,
                )
            ]
            val_cells = [
                _w_cell(_w_p("", after=0, line=220), c0_w + c1_w, grid_span=2, v_merge="continue", pad_tb=50, pad_lr=40)
            ]
            for j in range(k_cols):
                if j < len(chunk):
                    it = chunk[j]
                    name_cells.append(_w_cell(
                        _w_p(_w_run(it["option"], size=17, bold=True), align="center", after=0, line=220),
                        col_widths[2 + j], pad_tb=52, pad_lr=28,
                    ))
                    val_cells.append(_w_cell(
                        _w_p(_w_run(it["shareText"], size=17), align="center", after=0, line=220),
                        col_widths[2 + j], pad_tb=52, pad_lr=28,
                    ))
                else:
                    name_cells.append(_w_cell(_w_p("", after=0, line=220), col_widths[2 + j], pad_tb=45, pad_lr=28))
                    val_cells.append(_w_cell(_w_p("", after=0, line=220), col_widths[2 + j], pad_tb=45, pad_lr=28))
            rows.append(_w_row(name_cells))
            rows.append(_w_row(val_cells))

    # 2. Vertical other dimensions (1 option per row; keep_next keeps each dimension together across pages)
    for d in other_dims:
        dim_len = len(d["items"])
        for idx, it in enumerate(d["items"]):
            kn = idx < dim_len - 1
            rows.append(_w_row([
                _w_cell(
                    _w_p(_w_run(d["dimension"], size=18, bold=True), align="center", after=0, line=230, keep_next=kn) if idx == 0 else _w_p("", after=0, line=220, keep_next=kn),
                    c0_w, v_merge="restart" if idx == 0 else "continue", pad_tb=52, pad_lr=36,
                ),
                _w_cell(
                    _w_p(_w_run(it["option"], size=18, bold=True), align="center", after=0, line=230, keep_next=kn),
                    c1_w, pad_tb=52, pad_lr=36,
                ),
                _w_cell(
                    _w_p(_w_run(it["shareText"], size=18), align="center", after=0, line=230, keep_next=kn),
                    right_span_w, grid_span=k_cols, pad_tb=52, pad_lr=36,
                ),
            ]))

    return _w_table(rows, col_widths, top_sz=12, bottom_sz=12, side_sz=4, inside_h=4, inside_v=4)


def _forecast_word_table(m: dict, months: list[str], short_hdrs: list[str], usable: int,
                         has_base: bool, include_versions: bool, current_month: str) -> str:
    """Forecast table preserving Image 1 shading: #E7E6E6 past/上期, #FCE4E4 forecast/合计, #C00000 total."""
    num_cols = len(months) + 1
    name_w = int(usable * (0.14 if len(months) <= 12 else 0.12))
    each_w = max(500, (usable - name_w) // num_cols)
    cw = [usable - each_w * num_cols] + [each_w] * num_cols
    fsize = 16 if len(months) >= 11 else 17 if len(months) >= 8 else 18

    headers = ["车型"] + short_hdrs + ["合计"]
    rows = [_w_row([
        _w_cell(_w_p(_w_run(h, size=fsize, bold=True), align="center", after=0, line=220, keep_next=True),
                cw[i], fill=C_WHITE, pad_tb=58, pad_lr=30)
        for i, h in enumerate(headers)
    ], header=True)]

    cur_cells = [
        _w_cell(_w_p(_w_run(m["model"], size=fsize, bold=True), align="center", after=0, line=220),
                cw[0], fill=C_WHITE, pad_tb=56, pad_lr=28)
    ]
    for i, mo in enumerate(months):
        is_past = bool(current_month and re.fullmatch(r"\d{4}-\d{2}", mo) and mo < current_month)
        cur_cells.append(_w_cell(
            _w_p(_w_run(_fmt(m["monthly"].get(mo)), size=fsize), align="center", after=0, line=220),
            cw[1 + i], fill=C_GRAY_PAST if is_past else C_PINK, pad_tb=56, pad_lr=26,
        ))
    tot_color = C_RED if m["total"] is not None else C_BLACK
    cur_cells.append(_w_cell(
        _w_p(_w_run(_fmt(m["total"]), size=fsize, bold=True, color=tot_color), align="center", after=0, line=220),
        cw[-1], fill=C_PINK, pad_tb=56, pad_lr=26,
    ))
    rows.append(_w_row(cur_cells))

    if include_versions:
        for vrow in m["versions"]:
            v_vals = [vrow["version"]] + [_fmt(vrow["monthly"].get(mo)) for mo in months] + [_fmt(vrow["total"])]
            rows.append(_w_row([
                _w_cell(_w_p(_w_run(v, size=max(14, fsize - 1)), align="left" if i == 0 else "center", after=0, line=210),
                        cw[i], fill=C_WHITE, pad_tb=46, pad_lr=28)
                for i, v in enumerate(v_vals)
            ]))

    has_model_base = has_base and any(m["baseMonthly"].get(mo) is not None for mo in months)
    if has_model_base:
        b_cells = [
            _w_cell(_w_p(_w_run("上期", size=fsize, bold=True), align="center", after=0, line=220),
                    cw[0], fill=C_WHITE, pad_tb=56, pad_lr=28)
        ]
        for i, mo in enumerate(months):
            b_cells.append(_w_cell(
                _w_p(_w_run(_fmt(m["baseMonthly"].get(mo)), size=fsize), align="center", after=0, line=220),
                cw[1 + i], fill=C_GRAY_PAST, pad_tb=56, pad_lr=26,
            ))
        b_cells.append(_w_cell(
            _w_p(_w_run(_fmt(m["baseTotal"]), size=fsize), align="center", after=0, line=220),
            cw[-1], fill=C_GRAY_PAST, pad_tb=56, pad_lr=26,
        ))
        rows.append(_w_row(b_cells))

    return _w_table(rows, cw, top_sz=12, bottom_sz=12, side_sz=4, inside_h=4, inside_v=4)


def _grand_total_word_table(model: dict, months: list[str], short_hdrs: list[str], usable: int) -> str:
    num_cols = len(months) + 1
    brand_w = int(usable * 0.085)
    model_w = int(usable * 0.125)
    each_w = max(460, (usable - brand_w - model_w) // num_cols)
    cw = [brand_w, usable - brand_w - each_w * num_cols] + [each_w] * num_cols
    fsize = 15 if len(months) >= 11 else 16 if len(months) >= 8 else 17
    has_base = model["hasBaseline"]
    cur_mo = model["currentMonth"]

    headers = ["品牌", "车型"] + short_hdrs + ["合计"]
    rows = [_w_row([
        _w_cell(_w_p(_w_run(h, size=fsize, bold=True), align="center", after=0, line=210, keep_next=True),
                cw[i], fill=C_WHITE, pad_tb=56, pad_lr=26)
        for i, h in enumerate(headers)
    ], header=True)]

    for b in model["brandRows"]:
        for r_i, m in enumerate(b["models"]):
            cells = [
                _w_cell(
                    _w_p(_w_run(b["brand"], size=fsize, bold=True), align="center", after=0, line=210) if r_i == 0 else _w_p("", after=0, line=200),
                    cw[0], fill=C_WHITE, v_merge="restart" if r_i == 0 else "continue", pad_tb=48, pad_lr=22,
                ),
                _w_cell(_w_p(_w_run(m["model"], size=fsize), align="center", after=0, line=210),
                        cw[1], fill=C_WHITE, pad_tb=48, pad_lr=24),
            ]
            for j, mo in enumerate(months):
                is_past = bool(cur_mo and re.fullmatch(r"\d{4}-\d{2}", mo) and mo < cur_mo)
                cells.append(_w_cell(
                    _w_p(_w_run(_fmt(m["monthly"].get(mo)), size=fsize), align="center", after=0, line=210),
                    cw[2 + j], fill=C_GRAY_PAST if is_past else C_WHITE, pad_tb=48, pad_lr=22,
                ))
            cells.append(_w_cell(
                _w_p(_w_run(_fmt(m["total"]), size=fsize, bold=True), align="center", after=0, line=210),
                cw[-1], fill=C_WHITE, pad_tb=48, pad_lr=22,
            ))
            rows.append(_w_row(cells))

        sub_cells = [
            _w_cell(_w_p("", after=0, line=200), cw[0], fill=C_WHITE, v_merge="continue", pad_tb=40, pad_lr=22),
            _w_cell(_w_p(_w_run("小计", size=fsize, bold=True), align="center", after=0, line=210),
                    cw[1], fill=C_WHITE, pad_tb=48, pad_lr=24),
        ]
        for j, mo in enumerate(months):
            is_past = bool(cur_mo and re.fullmatch(r"\d{4}-\d{2}", mo) and mo < cur_mo)
            sub_cells.append(_w_cell(
                _w_p(_w_run(_fmt(b["monthly"].get(mo)), size=fsize, bold=True), align="center", after=0, line=210),
                cw[2 + j], fill=C_GRAY_PAST if is_past else C_PINK, pad_tb=48, pad_lr=22,
            ))
        sub_cells.append(_w_cell(
            _w_p(_w_run(_fmt(b["total"]), size=fsize, bold=True, color=C_RED), align="center", after=0, line=210),
            cw[-1], fill=C_PINK, pad_tb=48, pad_lr=22,
        ))
        rows.append(_w_row(sub_cells))

    # 所有车型总计
    gt_cells = [_w_cell(_w_p(_w_run("所有车型总计", size=fsize, bold=True), align="center", after=0, line=210),
                        cw[0] + cw[1], fill=C_WHITE, grid_span=2, pad_tb=54, pad_lr=24)]
    for j, mo in enumerate(months):
        is_past = bool(cur_mo and re.fullmatch(r"\d{4}-\d{2}", mo) and mo < cur_mo)
        gt_cells.append(_w_cell(
            _w_p(_w_run(_fmt(model["grandMonths"][j]), size=fsize, bold=True, color=C_RED), align="center", after=0, line=210),
            cw[2 + j], fill=C_GRAY_PAST if is_past else C_PINK, pad_tb=54, pad_lr=22,
        ))
    gt_cells.append(_w_cell(
        _w_p(_w_run(_fmt(model["grandTotal"]), size=fsize, bold=True, color=C_RED), align="center", after=0, line=210),
        cw[-1], fill=C_PINK, pad_tb=54, pad_lr=22,
    ))
    rows.append(_w_row(gt_cells))

    if has_base:
        gb_cells = [_w_cell(_w_p(_w_run("上期总计", size=fsize, bold=True), align="center", after=0, line=210),
                            cw[0] + cw[1], fill=C_WHITE, grid_span=2, pad_tb=52, pad_lr=24)]
        for j in range(len(months)):
            gb_cells.append(_w_cell(
                _w_p(_w_run(_fmt(model["grandBaseMonths"][j]), size=fsize), align="center", after=0, line=210),
                cw[2 + j], fill=C_GRAY_PAST, pad_tb=52, pad_lr=22,
            ))
        gb_cells.append(_w_cell(
            _w_p(_w_run(_fmt(model["grandBase"]), size=fsize), align="center", after=0, line=210),
            cw[-1], fill=C_GRAY_PAST, pad_tb=52, pad_lr=22,
        ))
        rows.append(_w_row(gb_cells))

        gd_cells = [_w_cell(_w_p(_w_run("较上期变化", size=fsize, bold=True), align="center", after=0, line=210),
                            cw[0] + cw[1], fill=C_WHITE, grid_span=2, pad_tb=52, pad_lr=24)]
        for j in range(len(months)):
            cur, prev = model["grandMonths"][j], model["grandBaseMonths"][j]
            d = (cur - prev) if cur is not None and prev is not None else None
            gd_cells.append(_w_cell(
                _w_p(_w_run(_signed(d), size=fsize, bold=bool(d), color=C_RED if d else C_BLACK), align="center", after=0, line=210),
                cw[2 + j], fill=C_WHITE, pad_tb=52, pad_lr=22,
            ))
        gd_cells.append(_w_cell(
            _w_p(_w_run(_signed(model["grandDelta"]), size=fsize, bold=bool(model["grandDelta"]),
                        color=C_RED if model["grandDelta"] else C_BLACK), align="center", after=0, line=210),
            cw[-1], fill=C_WHITE, pad_tb=52, pad_lr=22,
        ))
        rows.append(_w_row(gd_cells))

    return _w_table(rows, cw, top_sz=12, bottom_sz=12, side_sz=4, inside_h=4, inside_v=4)


def build_docx(model: dict) -> bytes:
    """Build a formal official-document .docx strictly in 宋体 (SimSun)."""
    level = model["level"]
    months = model["periodMonths"]
    short_hdrs = _short_month_headers(months)
    landscape = len(months) > 13
    page_w, page_h = (16838, 11906) if landscape else (11906, 16838)
    margin = 1020 if not landscape else 907
    usable = page_w - margin * 2

    line1, line2 = _default_doc_title_lines(model)
    header_title = f"{line1}{line2}" if line1 not in line2 else line2
    flat_models = [m for b in model["brandRows"] for m in b["models"]]

    agenda_items: list[str] = []
    if model["sections"]["monthlyTable"]:
        for m in flat_models:
            has_mix = level == 3 and model["sections"]["optionMix"] and bool(m["optionMix"])
            if level == 3:
                agenda_items.append(f"{m['model']}销售预测、选配项审视" if has_mix else f"{m['model']}销售预测审视")
            else:
                agenda_items.append(f"{m['brand']} {m['model']}销售预测审视")
    if level == 2 and model["sections"]["grandTotal"] and flat_models:
        agenda_items.append("所有车型销售预测合计")

    parts: list[str] = []

    # 1. Centered 2-line formal title (SimSun 22pt regular, black)
    parts.append(_w_p(_w_run(line1, size=44, bold=False), align="center", before=40, after=80, line=320))
    parts.append(_w_p(_w_run(line2, size=44, bold=False), align="center", before=20, after=200, line=320))

    # 2. Metadata 2-column table (top border 18, distributed SimSun bold labels)
    meta_col0 = int(usable * 0.18)
    meta_cw = [meta_col0, usable - meta_col0]
    time_text = _format_meeting_time(model["meetingTime"], model["meetingDate"])
    agenda_paras = "".join(
        _w_p(_w_run(f"{i}. {txt}", size=21), after=30 if i < len(agenda_items) else 0, line=285)
        for i, txt in enumerate(agenda_items, 1)
    ) if agenda_items else _w_p(_w_run("—", size=21), after=0, line=285)

    meta_rows = [
        ("时间", _w_p(_w_run(time_text, size=21), after=0, line=275), 0),
        ("地点", _w_p(_w_run(model["location"], size=21), after=0, line=275), 0),
        ("召集人", _w_p(_w_run(model["host"], size=21), after=0, line=275), 0),
        ("出席情况", _w_p(_w_run(model["attendees"], size=21), after=0, line=285), 760),
        ("纪要整理", _w_p(_w_run(model["author"], size=21), after=0, line=275), 0),
        ("纪要审核", _w_p(_w_run(model["reviewer"], size=21), after=0, line=275), 0),
        ("议题", agenda_paras, 0),
    ]
    meta_xml_rows = [
        _w_row([
            _w_cell(
                _w_p(_w_run(lbl, size=21, bold=True), align="distribute", after=0, line=275),
                meta_cw[0], pad_tb=72, pad_lr=140,
            ),
            _w_cell(val_xml, meta_cw[1], pad_tb=72, pad_lr=110),
        ], min_height=min_h)
        for lbl, val_xml, min_h in meta_rows
    ]
    parts.append(_w_table(meta_xml_rows, meta_cw, top_sz=18, bottom_sz=4, side_sz=4, inside_h=4, inside_v=4))
    parts.append(_w_p("", after=90, line=180))

    # 3. Body Sections (一、... = 小四 12pt bold SimSun; content = 五号 10.5pt SimSun)
    sec_no = 0

    def h1(title: str):
        nonlocal sec_no
        sec_no += 1
        parts.append(_w_p(
            _w_run(f"{_cn_num(sec_no)}、{title}", size=24, bold=True),
            before=180, after=85, line=310, keep_next=True,
        ))

    def h2(title: str):
        parts.append(_w_p(
            _w_run(title, size=21, bold=False),
            before=100, after=60, line=290, keep_next=True,
        ))

    if model["sections"]["monthlyTable"] and months:
        for m in flat_models:
            has_mix = level == 3 and model["sections"]["optionMix"] and bool(m["optionMix"])
            if level == 3:
                h1(f"{m['model']}销售预测、选配比例审视" if has_mix else f"{m['model']}销售预测审视")
                if has_mix:
                    h2(f"1、{m['model']}销售预测：")
                disp_label = m["model"]
            else:
                h1(f"{m['brand']} {m['model']}销售预测审视")
                disp_label = f"{m['brand']} {m['model']}"

            parts.append(_w_p(
                _w_run(_conclusion_sentence(disp_label, months, m["total"], m["baseTotal"], m["delta"], model["baselineLabel"]), size=21),
                before=10, after=75, line=300, first_line_chars=200, keep_next=True,
            ))
            parts.append(_forecast_word_table(
                m, months, short_hdrs, usable, model["hasBaseline"], model["includeVersions"], model["currentMonth"],
            ))
            parts.append(_w_p("", after=50, line=150))

            if has_mix:
                h2(f"2、{m['model']}选配比例审视：")
                basis = f"（{model['optionMixBasisLabel']}）" if model["optionMixBasisLabel"] else ""
                # Flush left (no indent), exact match to media_1798686341347_e62923e8.jpg
                parts.append(_w_p(
                    _w_run(f"{m['model']}选配比例参考近期锁单情况{basis}整理如下表。", size=21),
                    before=10, after=65, line=290, first_line_chars=0, keep_next=True,
                ))
                parts.append(_option_mix_word_table(m["optionMix"], usable))
                parts.append(_w_p("", after=50, line=150))

    if level == 2 and model["sections"]["grandTotal"] and months and flat_models:
        h1("所有车型销售预测合计")
        total_txt = f"{_fmt(model['grandTotal'])}台" if model["grandTotal"] is not None else "待定"
        brand_parts = [f"{b['brand']}{_fmt(b['total'])}台" for b in model["brandRows"] if b["total"] is not None]
        b_summary = f"其中，{'，'.join(brand_parts)}。" if brand_parts else ""
        base_short = _baseline_short_label(model["baselineLabel"])
        delta_txt = ""
        if model["hasBaseline"] and model["grandDelta"] is not None and model["grandBase"] is not None:
            if model["grandDelta"] > 0:
                delta_txt = f"，较{base_short}增加{_fmt(model['grandDelta'])}台（{_pct(model['grandDelta'], model['grandBase'])}）"
            elif model["grandDelta"] < 0:
                delta_txt = f"，较{base_short}减少{_fmt(abs(model['grandDelta']))}台（{_pct(model['grandDelta'], model['grandBase'])}）"
            else:
                delta_txt = f"，较{base_short}持平"
        parts.append(_w_p(
            _w_run(f"汇总全部{len(model['brandRows'])}个品牌、{len(flat_models)}款车型，本期（{_month_range_short(months)}）预测总量合计{total_txt}{delta_txt}。{b_summary}", size=21),
            before=10, after=75, line=300, first_line_chars=200, keep_next=True,
        ))
        parts.append(_grand_total_word_table(model, months, short_hdrs, usable))
        parts.append(_w_p("", after=50, line=150))

    if model["sections"]["resolutions"] and model["resolutions"]:
        h1("会议决议事项")
        for idx, line in enumerate(model["resolutions"], 1):
            parts.append(_w_p(_w_run(f"{idx}、{line}", size=21), before=10, after=55, line=300, first_line_chars=200))

    if model["sections"]["actions"]:
        h1("遗留问题")
        cw = [int(usable * 0.10), int(usable * 0.56), int(usable * 0.16)]
        cw.append(usable - sum(cw))
        headers = ["序号", "问题描述", "责任人", "建议完成时间"]
        a_rows = [_w_row([
            _w_cell(_w_p(_w_run(h, size=21, bold=True), align="center", after=0, line=260, keep_next=True),
                    cw[i], fill=C_WHITE, pad_tb=68, pad_lr=45)
            for i, h in enumerate(headers)
        ], header=True)]
        action_list = model["actions"] if model["actions"] else [{"task": "", "owner": "", "due": ""}]
        for idx, a in enumerate(action_list, 1):
            a_rows.append(_w_row([
                _w_cell(_w_p(_w_run(str(idx), size=21), align="center", after=0, line=260), cw[0], pad_tb=66, pad_lr=45),
                _w_cell(_w_p(_w_run(a["task"], size=21), align="left", after=0, line=270), cw[1], pad_tb=66, pad_lr=70),
                _w_cell(_w_p(_w_run(a["owner"], size=21), align="center", after=0, line=260), cw[2], pad_tb=66, pad_lr=45),
                _w_cell(_w_p(_w_run(a["due"], size=21), align="center", after=0, line=260), cw[3], pad_tb=66, pad_lr=45),
            ]))
        parts.append(_w_table(a_rows, cw, top_sz=12, bottom_sz=12, side_sz=4, inside_h=4, inside_v=4))

    # 4. Formal Sign-Off Block (1-column table with 4 crisp horizontal rules, borderless sides)
    parts.append(_w_p("", after=180, line=180))
    sign_rows = [
        _w_row([_w_cell(_w_p(_w_run(f"报送：{model['reportTo']}", size=21), after=0, line=290, keep_next=True),
                        usable, pad_tb=80, pad_lr=40)]),
        _w_row([_w_cell(_w_p(_w_run(f"主送：{model['mainTo']}", size=21), after=0, line=290, keep_next=True),
                        usable, valign="top", pad_tb=80, pad_lr=40)], min_height=920),
        _w_row([_w_cell(_w_p(_w_run(f"抄送：{model['ccTo']}", size=21), after=0, line=290, keep_next=True),
                        usable, pad_tb=80, pad_lr=40)]),
    ]
    parts.append(_w_table(sign_rows, [usable], top_sz=6, bottom_sz=6, side_sz=0, inside_h=6, inside_v=0))

    cn_dt = _cn_date(model["meetingDate"] or (model["generatedAt"][:10] if model["generatedAt"] else ""))
    if cn_dt:
        parts.append(_w_p(_w_run(cn_dt, size=21), align="right", before=120, after=0, line=300))

    header_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:p><w:pPr>'
        '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="4" w:color="8C8C8C"/></w:pBdr>'
        '<w:spacing w:before="0" w:after="40" w:line="220" w:lineRule="auto"/>'
        '<w:jc w:val="center"/></w:pPr>'
        + _w_run(header_title, size=18, color=C_MUTED)
        + "</w:p></w:hdr>"
    )
    footer_date = model["meetingDate"] or (model["generatedAt"][:10] if model["generatedAt"] else "")
    footer_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:p><w:pPr>'
        '<w:pBdr><w:top w:val="single" w:sz="4" w:space="4" w:color="8C8C8C"/></w:pBdr>'
        f'<w:tabs><w:tab w:val="right" w:pos="{usable}"/></w:tabs>'
        '<w:spacing w:before="40" w:after="0" w:line="220" w:lineRule="auto"/>'
        '</w:pPr>'
        + _w_run(footer_date, size=18, color=C_MUTED)
        + '<w:r><w:tab/></w:r>'
        + _w_run("第", size=18, color=C_MUTED)
        + _w_field_run("PAGE", size=18, color=C_MUTED)
        + _w_run("页 共", size=18, color=C_MUTED)
        + _w_field_run("NUMPAGES", size=18, color=C_MUTED)
        + _w_run("页", size=18, color=C_MUTED)
        + "</w:p></w:ftr>"
    )

    orient = ' w:orient="landscape"' if landscape else ""
    sect_pr = (
        '<w:sectPr>'
        '<w:headerReference w:type="default" r:id="rId2"/>'
        '<w:footerReference w:type="default" r:id="rId3"/>'
        f'<w:pgSz w:w="{page_w}" w:h="{page_h}"{orient}/>'
        f'<w:pgMar w:top="{margin}" w:right="{margin}" w:bottom="{margin}" w:left="{margin}" '
        'w:header="480" w:footer="480" w:gutter="0"/></w:sectPr>'
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<w:body>{''.join(parts)}{sect_pr}</w:body></w:document>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="SimSun" w:hAnsi="SimSun" w:eastAsia="SimSun" w:cs="SimSun"/>'
        '<w:color w:val="000000"/><w:sz w:val="21"/><w:szCs w:val="21"/>'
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
        '<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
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
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", doc_rels.encode("utf-8"))
        zf.writestr("word/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("word/header1.xml", header_xml.encode("utf-8"))
        zf.writestr("word/footer1.xml", footer_xml.encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Pure-Python PPTX builder (华为风格 16:9 1:1 复刻)
# ---------------------------------------------------------------------------

SLIDE_W = 12192000  # 13.333 in
SLIDE_H = 6858000   # 7.5 in


def _font_xml(tag: str = "a:rPr", *, sz: int | None = None, bold: bool = False,
              italic: bool = False, color: str | None = None, lang: str = "zh-CN") -> str:
    attrs = [f'lang="{lang}"']
    if sz is not None:
        attrs.append(f'sz="{sz}"')
    if bold:
        attrs.append('b="1"')
    if italic:
        attrs.append('i="1"')
    if tag == "a:rPr":
        attrs.append('dirty="0"')
    fill = f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>' if color else ""
    return (
        f'<{tag} {" ".join(attrs)}>{fill}'
        f'<a:latin typeface="{PPT_FONT}"/>'
        f'<a:ea typeface="{PPT_FONT}"/>'
        f'<a:cs typeface="{PPT_FONT}"/>'
        f"</{tag}>"
    )


def _str_lit(values: list[str]) -> str:
    pts = "".join(f'<c:pt idx="{i}"><c:v>{_x(v)}</c:v></c:pt>' for i, v in enumerate(values))
    return f'<c:strLit><c:ptCount val="{len(values)}"/>{pts}</c:strLit>'


def _num_lit(values: list[float], fmt: str = "General") -> str:
    pts = "".join(f'<c:pt idx="{i}"><c:v>{v:.6g}</c:v></c:pt>' for i, v in enumerate(values))
    return f'<c:numLit><c:formatCode>{_x(fmt)}</c:formatCode><c:ptCount val="{len(values)}"/>{pts}</c:numLit>'


def _chart_txpr(sz_pt: float, color: str = C_MUTED, bold: bool = False) -> str:
    sz = int(round(sz_pt * 100))
    return (
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p>'
        f'<a:pPr>{_font_xml("a:defRPr", sz=sz, bold=bold, color=color)}</a:pPr>'
        f'{_font_xml("a:endParaRPr", sz=sz, bold=bold, color=color)}'
        "</a:p></c:txPr>"
    )


def _chart_title_xml(title: str, sz_pt: float = 12.5, color: str = C_BODY) -> str:
    sz = int(round(sz_pt * 100))
    return (
        "<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr>"
        f'{_font_xml("a:defRPr", sz=sz, bold=True, color=color)}'
        f"</a:pPr><a:r>{_font_xml('a:rPr', sz=sz, bold=True, color=color)}"
        f"<a:t>{_x(title)}</a:t></a:r>"
        f'{_font_xml("a:endParaRPr", sz=sz, bold=True, color=color)}'
        '</a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
    )


def _build_mini_dual_bar_chart_xml(model_title: str, categories: list[str],
                                   locks: list[float], plans: list[float]) -> str:
    """Small-multiples mini dual-bar chart matching Image 4 (#9DC3E6 锁单 / #F8CBAD 预测)."""
    all_vals = list(locks) + list(plans)
    axis_max = max(10.0, (max(all_vals) if all_vals else 100.0) * 1.15)
    no_lbls = (
        '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
        '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
    )
    sers = (
        f'<c:ser><c:idx val="0"/><c:order val="0"/><c:tx><c:v>锁单</c:v></c:tx>'
        f'<c:spPr><a:solidFill><a:srgbClr val="{C_MINI_LOCK}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
        f'<c:invertIfNegative val="0"/>{no_lbls}'
        f"<c:cat>{_str_lit(categories)}</c:cat><c:val>{_num_lit(locks, '#,##0')}</c:val></c:ser>"
        f'<c:ser><c:idx val="1"/><c:order val="1"/><c:tx><c:v>预测</c:v></c:tx>'
        f'<c:spPr><a:solidFill><a:srgbClr val="{C_MINI_PLAN}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
        f'<c:invertIfNegative val="0"/>{no_lbls}'
        f"<c:cat>{_str_lit(categories)}</c:cat><c:val>{_num_lit(plans, '#,##0')}</c:val></c:ser>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<c:date1904 val="0"/><c:lang val="zh-CN"/><c:roundedCorners val="0"/>'
        f'<c:chart>{_chart_title_xml(model_title, 10.0, color=C_RED)}<c:autoTitleDeleted val="0"/>'
        '<c:plotArea><c:layout/>'
        '<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:varyColors val="0"/>'
        f"{sers}{no_lbls}"
        '<c:gapWidth val="80"/><c:overlap val="-15"/>'
        '<c:axId val="1001"/><c:axId val="2001"/></c:barChart>'
        '<c:catAx><c:axId val="1001"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="b"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/>'
        '<c:tickLblPos val="nextTo"/>'
        f'<c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="{C_BORDER_LIGHT}"/></a:solidFill></a:ln></c:spPr>'
        + _chart_txpr(7.5, C_MUTED)
        + '<c:crossAx val="2001"/><c:crosses val="autoZero"/><c:auto val="1"/>'
        '<c:lblAlgn val="ctr"/><c:lblOffset val="80"/><c:noMultiLvlLbl val="1"/></c:catAx>'
        '<c:valAx><c:axId val="2001"/>'
        f'<c:scaling><c:orientation val="minMax"/><c:max val="{axis_max:.2f}"/><c:min val="0"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="l"/>'
        f'<c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="{C_GRID_MINI}"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
        '<c:numFmt formatCode="#,##0" sourceLinked="0"/>'
        '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
        '<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>'
        + _chart_txpr(7.5, C_MUTED)
        + '<c:crossAx val="1001"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>'
        '<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
        '</c:plotArea>'
        '<c:legend><c:legendPos val="t"/><c:overlay val="0"/>'
        + _chart_txpr(8.0, C_MUTED)
        + '</c:legend>'
        '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
        f'<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
        f'<a:ln w="6350"><a:solidFill><a:srgbClr val="{C_GRID}"/></a:solidFill></a:ln></c:spPr>'
        + _chart_txpr(8.0, C_BODY)
        + '</c:chartSpace>'
    )


def _build_clustered_bar_chart_xml(title: str, categories: list[str],
                                   series_list: list[tuple[str, list[float], str]],
                                   *, show_labels: bool = True, border_color: str = C_BORDER_LIGHT) -> str:
    sers_xml = []
    for idx, (name, vals, color) in enumerate(series_list):
        lbl_xml = (
            "<c:dLbls>"
            '<c:numFmt formatCode="#,##0" sourceLinked="0"/>'
            + _chart_txpr(8.5, C_BODY if idx == 0 else C_MUTED, bold=(idx == 0))
            + '<c:dLblPos val="outEnd"/>'
            '<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/>'
            '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
            if show_labels else
            '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
            '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
        )
        sers_xml.append(
            f'<c:ser><c:idx val="{idx}"/><c:order val="{idx}"/>'
            f'<c:tx><c:v>{_x(name)}</c:v></c:tx>'
            f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
            f'<c:invertIfNegative val="0"/>{lbl_xml}'
            f"<c:cat>{_str_lit(categories)}</c:cat><c:val>{_num_lit(vals, '#,##0')}</c:val></c:ser>"
        )
    all_vals = [v for _, vs, _ in series_list for v in vs]
    axis_max = max(10.0, (max(all_vals) if all_vals else 100.0) * 1.22)
    outer_ln = (
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:ln>'
        if border_color else "<a:ln><a:noFill/></a:ln>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<c:date1904 val="0"/><c:lang val="zh-CN"/><c:roundedCorners val="0"/>'
        f'<c:chart>{_chart_title_xml(title, 12.0) if title else ""}<c:autoTitleDeleted val="{"0" if title else "1"}"/>'
        '<c:plotArea><c:layout/>'
        '<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:varyColors val="0"/>'
        + "".join(sers_xml)
        + '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
        '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
        '<c:gapWidth val="90"/><c:overlap val="-15"/>'
        '<c:axId val="1001"/><c:axId val="2001"/></c:barChart>'
        '<c:catAx><c:axId val="1001"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="b"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/>'
        '<c:tickLblPos val="nextTo"/>'
        f'<c:spPr><a:ln w="9525"><a:solidFill><a:srgbClr val="{C_BORDER_LIGHT}"/></a:solidFill></a:ln></c:spPr>'
        + _chart_txpr(9.5, C_MUTED)
        + '<c:crossAx val="2001"/><c:crosses val="autoZero"/><c:auto val="1"/>'
        '<c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="1"/></c:catAx>'
        '<c:valAx><c:axId val="2001"/>'
        f'<c:scaling><c:orientation val="minMax"/><c:max val="{axis_max:.2f}"/><c:min val="0"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="l"/>'
        f'<c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="{C_GRID}"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
        '<c:numFmt formatCode="#,##0" sourceLinked="0"/>'
        '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
        '<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>'
        + _chart_txpr(9.0, C_MUTED)
        + '<c:crossAx val="1001"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>'
        '<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
        '</c:plotArea>'
        '<c:legend><c:legendPos val="b"/><c:overlay val="0"/>'
        + _chart_txpr(9.5, C_BODY)
        + '</c:legend>'
        '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
        f'<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>{outer_ln}</c:spPr>'
        + _chart_txpr(9.5, C_BODY)
        + '</c:chartSpace>'
    )


def _build_combo_trend_chart_xml(title: str, periods: list[str], totals: list[float],
                                 mix_series: list[dict], *, border_color: str = C_BORDER_LIGHT) -> str:
    """Dual-axis combo chart matching per-model reference screenshot (gapWidth=165, majorUnit=0.2)."""
    has_mix = bool(mix_series)
    max_total = max(totals) if totals else 100.0
    axis_max = max(10.0, max_total * 1.25)
    # Keep stacked mix bars label-free so red total-line labels never collide with bar % text
    show_mix_lbls = False

    bar_block = ""
    sec_axes = ""
    if has_mix:
        bar_sers = []
        for idx, s in enumerate(mix_series):
            color = MIX_BAR_PALETTE[idx % len(MIX_BAR_PALETTE)]
            vals = [max(0.0, min(1.0, float(v))) for v in s["values"]]
            bar_dlbls = (
                '<c:dLbls><c:numFmt formatCode="0%" sourceLinked="0"/>'
                + _chart_txpr(7.5, C_MUTED)
                + '<c:dLblPos val="ctr"/>'
                '<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/>'
                '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
                if show_mix_lbls else
                '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
                '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
            )
            bar_sers.append(
                f'<c:ser><c:idx val="{idx}"/><c:order val="{idx}"/>'
                f'<c:tx><c:v>{_x(s["name"])}</c:v></c:tx>'
                f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
                f'<c:invertIfNegative val="0"/>{bar_dlbls}'
                f"<c:cat>{_str_lit(periods)}</c:cat><c:val>{_num_lit(vals, '0%')}</c:val></c:ser>"
            )
        bar_block = (
            '<c:barChart><c:barDir val="col"/><c:grouping val="stacked"/><c:varyColors val="0"/>'
            + "".join(bar_sers)
            + '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
            '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
            '<c:gapWidth val="165"/><c:overlap val="100"/>'
            '<c:axId val="1002"/><c:axId val="2002"/></c:barChart>'
        )
        sec_axes = (
            '<c:valAx><c:axId val="2002"/>'
            '<c:scaling><c:orientation val="minMax"/><c:max val="1"/><c:min val="0"/></c:scaling>'
            '<c:delete val="0"/><c:axPos val="r"/>'
            '<c:numFmt formatCode="0%" sourceLinked="0"/>'
            '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="high"/>'
            '<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>'
            + _chart_txpr(8.5, C_MUTED)
            + '<c:crossAx val="1002"/><c:crosses val="autoZero"/><c:crossBetween val="between"/>'
            '<c:majorUnit val="0.2"/></c:valAx>'
            '<c:catAx><c:axId val="1002"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
            '<c:delete val="1"/><c:axPos val="t"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/>'
            '<c:tickLblPos val="none"/><c:crossAx val="2002"/><c:crosses val="max"/>'
            '<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="1"/></c:catAx>'
        )

    line_idx = len(mix_series)
    line_block = (
        '<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>'
        f'<c:ser><c:idx val="{line_idx}"/><c:order val="{line_idx}"/>'
        '<c:tx><c:v>总计</c:v></c:tx>'
        f'<c:spPr><a:ln w="25400"><a:solidFill><a:srgbClr val="{C_BLUE}"/></a:solidFill></a:ln></c:spPr>'
        '<c:marker><c:symbol val="none"/></c:marker>'
        '<c:dLbls><c:numFmt formatCode="#,##0" sourceLinked="0"/>'
        + _chart_txpr(8.0, C_RED, bold=True)
        + '<c:dLblPos val="t"/>'
        '<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/>'
        '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
        f"<c:cat>{_str_lit(periods)}</c:cat><c:val>{_num_lit(totals, '#,##0')}</c:val>"
        '<c:smooth val="0"/></c:ser>'
        '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
        '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
        '<c:marker val="0"/><c:smooth val="0"/>'
        '<c:axId val="1001"/><c:axId val="2001"/></c:lineChart>'
    )
    outer_ln = (
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:ln>'
        if border_color else "<a:ln><a:noFill/></a:ln>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<c:date1904 val="0"/><c:lang val="zh-CN"/><c:roundedCorners val="0"/>'
        f'<c:chart>{_chart_title_xml(title, 12.0) if title else ""}<c:autoTitleDeleted val="{"0" if title else "1"}"/>'
        f'<c:plotArea><c:layout/>{bar_block}{line_block}'
        '<c:catAx><c:axId val="1001"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="b"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/>'
        '<c:tickLblPos val="nextTo"/>'
        f'<c:spPr><a:ln w="9525"><a:solidFill><a:srgbClr val="{C_BORDER_LIGHT}"/></a:solidFill></a:ln></c:spPr>'
        + _chart_txpr(8.0, C_MUTED)
        + '<c:crossAx val="2001"/><c:crosses val="autoZero"/><c:auto val="1"/>'
        '<c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="1"/></c:catAx>'
        '<c:valAx><c:axId val="2001"/>'
        f'<c:scaling><c:orientation val="minMax"/><c:max val="{axis_max:.2f}"/><c:min val="0"/></c:scaling>'
        '<c:delete val="0"/><c:axPos val="l"/>'
        f'<c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="{C_GRID}"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
        '<c:numFmt formatCode="#,##0" sourceLinked="0"/>'
        '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
        '<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>'
        + _chart_txpr(8.5, C_MUTED)
        + '<c:crossAx val="1001"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>'
        f"{sec_axes}"
        '<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
        '</c:plotArea>'
        '<c:legend><c:legendPos val="b"/><c:overlay val="0"/>'
        + _chart_txpr(9.0, C_BODY)
        + '</c:legend>'
        '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
        f'<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>{outer_ln}</c:spPr>'
        + _chart_txpr(9.0, C_BODY)
        + '</c:chartSpace>'
    )


class _SlideBuilder:
    def __init__(self, bg: str = C_WHITE):
        self.bg = bg
        self.shapes: list[str] = []
        self.chart_refs: list[tuple[str, str]] = []
        self._id = 1

    def next_id(self) -> int:
        self._id += 1
        return self._id

    def rect(self, x: int, y: int, w: int, h: int, fill: str, *, line: str = "", line_w: int = 9525):
        sid = self.next_id()
        ln = (f'<a:ln w="{line_w}"><a:solidFill><a:srgbClr val="{line}"/></a:solidFill></a:ln>'
              if line else "<a:ln><a:noFill/></a:ln>")
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Rect{sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>{ln}</p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p>{_font_xml("a:endParaRPr", sz=1000, color=C_BODY)}</a:p></p:txBody></p:sp>'
        )

    def triangle_down(self, x: int, y: int, w: int, h: int, fill: str = C_RED):
        sid = self.next_id()
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Tri{sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm rot="10800000"><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            '<a:prstGeom prst="triangle"><a:avLst/></a:prstGeom>'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p>{_font_xml("a:endParaRPr", sz=1000, color=C_BODY)}</a:p></p:txBody></p:sp>'
        )

    def textbox(self, x: int, y: int, w: int, h: int, paragraphs: list[dict], *, anchor: str = "t",
                l_ins: int = 0, r_ins: int = 0, t_ins: int = 0, b_ins: int = 0):
        sid = self.next_id()
        p_xml = []
        for p in paragraphs:
            align = p.get("align", "l")
            spc = int(p.get("spc_after", 0) * 100)
            ln_spc = p.get("line_spc")
            ln_xml = f'<a:lnSpc><a:spcPct val="{int(ln_spc * 100000)}"/></a:lnSpc>' if ln_spc else ""
            spc_xml = f'<a:spcAft><a:spcPts val="{spc}"/></a:spcAft>' if spc else ""
            ppr = f'<a:pPr algn="{align}">{ln_xml}{spc_xml}</a:pPr>'
            r_xml = []
            last_sz = 1100
            for item in p.get("runs", []):
                text, sz_pt, bold, color = item[:4]
                italic = item[4] if len(item) > 4 else False
                sz = int(round(sz_pt * 100))
                last_sz = sz
                r_xml.append(
                    f'<a:r>{_font_xml("a:rPr", sz=sz, bold=bold, italic=italic, color=color)}'
                    f"<a:t>{_x(text)}</a:t></a:r>"
                )
            p_xml.append(f"<a:p>{ppr}{''.join(r_xml)}{_font_xml('a:endParaRPr', sz=last_sz, color=C_BODY)}</a:p>")
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Text{sid}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" anchor="{anchor}" lIns="{l_ins}" rIns="{r_ins}" tIns="{t_ins}" bIns="{b_ins}"/>'
            f"<a:lstStyle/>{''.join(p_xml)}</p:txBody></p:sp>"
        )

    def chart(self, x: int, y: int, w: int, h: int, chart_index: int):
        sid = self.next_id()
        rid = f"rId{len(self.chart_refs) + 2}"
        self.chart_refs.append((rid, f"../charts/chart{chart_index}.xml"))
        self.shapes.append(
            "<p:graphicFrame><p:nvGraphicFramePr>"
            f'<p:cNvPr id="{sid}" name="Chart{sid}"/>'
            '<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr>'
            "<p:nvPr/></p:nvGraphicFramePr>"
            f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></p:xfrm>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            f'r:id="{rid}"/>'
            "</a:graphicData></a:graphic></p:graphicFrame>"
        )

    def table(self, x: int, y: int, col_widths: list[int], row_heights: list[int],
              cells_data: list[list[dict]], *, border_color: str = C_BORDER_PPT):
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
                tc_attrs = []
                if cell.get("rowSpan", 1) > 1:
                    tc_attrs.append(f'rowSpan="{cell["rowSpan"]}"')
                if cell.get("vMerge"):
                    tc_attrs.append('vMerge="1"')
                if cell.get("gridSpan", 1) > 1:
                    tc_attrs.append(f'gridSpan="{cell["gridSpan"]}"')
                if cell.get("hMerge"):
                    tc_attrs.append('hMerge="1"')
                attr_str = (" " + " ".join(tc_attrs)) if tc_attrs else ""

                sz = int(round(cell.get("size", 9.0) * 100))
                bold = bool(cell.get("bold"))
                color = cell.get("color", C_INK)
                fill = cell.get("fill", C_WHITE)
                align = cell.get("align", "ctr")
                pad_lr = cell.get("pad_lr", 26000)
                pad_tb = cell.get("pad_tb", 20000)

                if cell.get("vMerge") or cell.get("hMerge"):
                    tx_body = f"<a:txBody><a:bodyPr/><a:lstStyle/><a:p>{_font_xml('a:endParaRPr', sz=sz, color=color)}</a:p></a:txBody>"
                else:
                    lines = str(cell.get("text", "")).split("\n")
                    p_parts = [
                        f'<a:p><a:pPr algn="{align}"/>'
                        f'<a:r>{_font_xml("a:rPr", sz=sz, bold=bold, color=color)}'
                        f"<a:t>{_x(ln)}</a:t></a:r>"
                        f'{_font_xml("a:endParaRPr", sz=sz, bold=bold, color=color)}</a:p>'
                        for ln in lines
                    ]
                    tx_body = f"<a:txBody><a:bodyPr/><a:lstStyle/>{''.join(p_parts)}</a:txBody>"

                tc_xml.append(
                    f"<a:tc{attr_str}>{tx_body}"
                    f'<a:tcPr marL="{pad_lr}" marR="{pad_lr}" marT="{pad_tb}" marB="{pad_tb}" anchor="ctr">'
                    f'{bdr_xml}<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill></a:tcPr></a:tc>'
                )
            tr_xml.append(f'<a:tr h="{rh}">{"".join(tc_xml)}</a:tr>')

        self.shapes.append(
            "<p:graphicFrame><p:nvGraphicFramePr>"
            f'<p:cNvPr id="{sid}" name="Table{sid}"/>'
            '<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr>'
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

    def rels_xml(self) -> str:
        chart_rels = "".join(
            f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="{target}"/>'
            for rid, target in self.chart_refs
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
            f"{chart_rels}</Relationships>"
        )


def _ppt_footer(slide: _SlideBuilder, model: dict, page_num: int, extra: str = ""):
    parts = [str(page_num)]
    if extra:
        parts.append(extra)
    elif model["salesThrough"]:
        parts.append(f"销量截至 {model['salesThrough']}")
    slide.textbox(400000, SLIDE_H - 350000, 9600000, 250000, [
        {"runs": [("    ".join(parts), 9.0, False, C_MUTED)], "align": "l"}
    ], anchor="ctr")


def _ppt_paginate_brands(brand_rows: list[dict], max_brands: int = 2, max_data_rows: int = 12) -> list[list[dict]]:
    pages: list[list[dict]] = []
    cur: list[dict] = []
    cur_rows = 0
    for b in brand_rows:
        b_rows = len(b["models"]) + 1
        if cur and (len(cur) >= max_brands or cur_rows + b_rows > max_data_rows):
            pages.append(cur)
            cur = []
            cur_rows = 0
        cur.append(b)
        cur_rows += b_rows
    if cur:
        pages.append(cur)
    return pages


def _trend_dir_word(delta) -> str:
    if delta is None or delta == 0:
        return "维持"
    return "上调" if delta > 0 else "下调"


def build_pptx(model: dict) -> bytes:
    """Build a 16:9 Huawei-style OOXML .pptx closely replicating all 5 PPT reference screenshots."""
    months = model["periodMonths"]
    short_hdrs = _short_month_headers(months)
    year_blocks = _split_year_blocks(months)
    period_short = _month_range_short(months)
    has_base = model["hasBaseline"]
    base_short = _baseline_short_label(model["baselineLabel"])
    slides: list[_SlideBuilder] = []
    charts: list[str] = []

    def add_chart(xml: str) -> int:
        charts.append(xml)
        return len(charts)

    # ---- Slide 1: Clean Part Divider (Image 3) ----
    cover = _SlideBuilder(C_WHITE)
    cover_title = (model["title"] or "").strip() or f"{model['scopeLabel'] or '鸿蒙智行'}{period_short}销售预测审视"
    if not cover_title.startswith("Part"):
        cover_title = f"Part 1、{cover_title}"
    cover.textbox(500000, 2650000, SLIDE_W - 1000000, 1200000, [
        {"runs": [(cover_title, 38, True, C_RED)], "align": "ctr"}
    ], anchor="ctr")
    cover_foot = " · ".join(x for x in (
        model["scopeLabel"],
        f"覆盖 {_month_range_text(months)}" if months else "",
        model["meetingDate"],
        f"召集人：{model['host']}" if model["host"] else "",
    ) if x)
    slides.append(cover)

    # ---- Slide 2: 锁单及计划趋势总览 + 2×4 Small-Multiples Mini Charts (Image 4) ----
    lock_ov = model["lockOverview"]
    if model["sections"]["lockOverview"] and lock_ov and lock_ov["items"]:
        sl = _SlideBuilder(C_WHITE)
        ov_items = lock_ov["items"][:11]
        lm_short = _month_short_cn(lock_ov["latestMonth"]) if lock_ov["latestMonth"] else "最新月"
        sl.textbox(380000, 170000, SLIDE_W - 760000, 440000, [
            {"runs": [(f"{model['scopeLabel'] or '智选车'}锁单及计划趋势：", 22, True, C_RED)], "align": "l"}
        ], anchor="ctr")

        lead_p1 = [
            (f"截至 {lm_short}，合计锁单 ", 13.0, True, C_BLUE),
            (_fmt_wan_or_tai(lock_ov["totalLock"]), 13.0, True, C_RED),
            (f"；本次覆盖周期（{period_short}）预测总计 ", 13.0, True, C_BLUE),
            (_fmt_wan_or_tai(model["grandTotal"]), 13.0, True, C_RED),
            ("。", 13.0, True, C_BLUE),
        ]
        lead_ps = [{"runs": lead_p1, "align": "l", "spc_after": 2, "line_spc": 1.2}]
        mt_list = lock_ov["monthlyTotals"] or [{"month": mo, "total": model["grandMonths"][i]} for i, mo in enumerate(months)]
        mt_parts = [f"{_month_short_cn(mt['month'])} {_fmt_wan_short(mt['total'])}" for mt in mt_list if mt["total"] is not None]
        if mt_parts:
            lead_ps.append({
                "runs": [(f"（{'、'.join(mt_parts)}）", 12.5, True, C_RED)],
                "align": "l", "line_spc": 1.2,
            })
        sl.textbox(380000, 620000, SLIDE_W - 760000, 620000, lead_ps, anchor="t")

        # Top summary table (#0070C0 header, blank top-left, #DDEBF7 lock row, #FCE4E4 plan/total rows)
        tw = SLIDE_W - 760000
        col_count = 2 + len(ov_items)
        lbl_w = 1360000
        each_w = (tw - lbl_w) // (col_count - 1)
        cw = [tw - each_w * (col_count - 1)] + [each_w] * (col_count - 1)
        lock_vals = [it["lock"] for it in ov_items]
        plan_vals = [it["currentPlan"] for it in ov_items]
        period_vals = [it["periodTotal"] for it in ov_items]
        plan_sum = sum(v for v in plan_vals if v is not None) if any(v is not None for v in plan_vals) else None
        period_sum = sum(v for v in period_vals if v is not None) if any(v is not None for v in period_vals) else None
        fsize = 8.0 if len(ov_items) >= 9 else 8.5 if len(ov_items) >= 7 else 9.5

        t_headers = ["", "合计"] + [it["model"] for it in ov_items]
        t_rows = [
            [{"text": h, "size": fsize, "bold": True, "color": C_WHITE, "fill": C_BLUE, "align": "ctr"} for h in t_headers],
            [{"text": f"{lm_short}新增锁单", "size": fsize, "bold": True, "color": C_INK, "fill": C_WHITE, "align": "ctr"},
             {"text": _fmt(lock_ov["totalLock"]), "size": fsize, "bold": True, "color": C_INK, "fill": C_SKY, "align": "ctr"}]
            + [{"text": _fmt(v), "size": fsize, "bold": True, "color": C_INK, "fill": C_SKY, "align": "ctr"} for v in lock_vals],
            [{"text": "当月预测", "size": fsize, "bold": True, "color": C_INK, "fill": C_WHITE, "align": "ctr"},
             {"text": _fmt(plan_sum), "size": fsize, "bold": True, "color": C_RED, "fill": C_PINK, "align": "ctr"}]
            + [{"text": _fmt(v), "size": fsize, "bold": True, "color": C_RED, "fill": C_PINK, "align": "ctr"} for v in plan_vals],
            [{"text": "覆盖期预测合计", "size": fsize, "bold": True, "color": C_INK, "fill": C_WHITE, "align": "ctr"},
             {"text": _fmt(period_sum), "size": fsize, "bold": True, "color": C_RED, "fill": C_PINK, "align": "ctr"}]
            + [{"text": _fmt(v), "size": fsize, "bold": True, "color": C_INK, "fill": C_PINK, "align": "ctr"} for v in period_vals],
        ]
        sl.table(380000, 1280000, cw, [390000, 380000, 380000, 380000], t_rows)

        # Bottom small-multiples grid (up to 8 models with trendMonths)
        mini_items = [it for it in ov_items if it["trendMonths"]][:8]
        if mini_items:
            n_m = len(mini_items)
            cols = n_m if n_m <= 4 else (3 if n_m <= 6 else 4)
            rows_n = 1 if n_m <= 4 else 2
            gx, gy = 380000, 2940000
            gw, gh = SLIDE_W - 760000, 3480000
            gap_x, gap_y = 110000, 110000
            cell_w = (gw - gap_x * (cols - 1)) // cols
            cell_h = (gh - gap_y * (rows_n - 1)) // rows_n
            for idx, it in enumerate(mini_items):
                r_i, c_i = divmod(idx, cols)
                cx = gx + c_i * (cell_w + gap_x)
                cy = gy + r_i * (cell_h + gap_y)
                cats = [_month_short_cn(mo) for mo in it["trendMonths"]]
                c_idx = add_chart(_build_mini_dual_bar_chart_xml(
                    it["model"],
                    cats,
                    [float(v or 0) for v in it["trendLocks"]],
                    [float(v or 0) for v in it["trendPlans"]],
                ))
                sl.chart(cx, cy, cell_w, cell_h, c_idx)
        else:
            c_idx = add_chart(_build_clustered_bar_chart_xml(
                f"各车型{lm_short}锁单与当月预测对比",
                [it["model"] for it in ov_items],
                [
                    (f"{lm_short}锁单", [float(it["lock"] or 0) for it in ov_items], C_MINI_LOCK),
                    ("当月预测", [float(it["currentPlan"] or 0) for it in ov_items], C_MINI_PLAN),
                ],
                show_labels=True,
            ))
            sl.chart(380000, 2960000, tw, 3440000, c_idx)
        slides.append(sl)

    # ---- Slides 3..M: 分车型销售预测审视页 (media_1798682937795_3720cccd.jpg) ----
    flat_models = [m for b in model["brandRows"] for m in b["models"]]
    if model["sections"]["modelSlides"] and flat_models:
        for m_idx, m in enumerate(flat_models, 1):
            sl = _SlideBuilder(C_WHITE)
            full_name = f"{m['brand']}{m['model']}" if m["brand"] else m["model"]
            if has_base and m["delta"] is not None:
                dir_w = _trend_dir_word(m["delta"])
                if m["delta"] == 0:
                    m_title = f"{m_idx}、{full_name}：建议{period_short}总量维持约 {_fmt_wan_or_tai(m['total'])}"
                else:
                    m_title = f"{m_idx}、{full_name}：建议{period_short}总量{dir_w}至约 {_fmt_wan_or_tai(m['total'])}"
            else:
                m_title = f"{m_idx}、{full_name}：{period_short}销售预测约 {_fmt_wan_or_tai(m['total'])}"

            sl.textbox(380000, 160000, SLIDE_W - 760000, 450000, [
                {"runs": [(m_title, 22, True, C_RED)], "align": "l"}
            ], anchor="ctr")

            wt = m["weeklyLockTrend"]
            if wt and wt["periods"]:
                c_idx = add_chart(_build_combo_trend_chart_xml(
                    wt["title"] or f"{m['model']}周度锁单趋势",
                    wt["periods"], wt["totals"], wt["series"], border_color=C_BORDER_LIGHT,
                ))
            else:
                pair = []
                if has_base and any(m["baseMonthly"].get(mo) is not None for mo in months):
                    pair.append((f"{base_short}预测", [float(m["baseMonthly"].get(mo) or 0) for mo in months], C_BASE_BAR))
                pair.append(("本期预测", [float(m["monthly"].get(mo) or 0) for mo in months], C_BLUE))
                c_idx = add_chart(_build_clustered_bar_chart_xml(
                    f"{m['model']}分月销售预测对比", short_hdrs, pair, show_labels=True, border_color=C_BORDER_LIGHT,
                ))
            sl.chart(380000, 680000, SLIDE_W - 760000, 2960000, c_idx)

            # Commentary: Line 1 entire sentence bold #0070C0 (lock count red); Line 2 entire sentence bold #C00000
            if m["recentLock"]:
                rl_mo = _month_short_cn(m["recentLock"]["month"])
                cutoff = f"截止 {model['salesThrough']}，" if model["salesThrough"] else ""
                progress_runs = [
                    (f"当前进展：{cutoff}{m['model']} {rl_mo}锁单 ", 12.5, True, C_BLUE),
                    (f"{_fmt(m['recentLock']['value'])}台", 12.5, True, C_RED),
                    ("。", 12.5, True, C_BLUE),
                ]
                if m["latestStock"]:
                    progress_runs.append((f"最新{_month_short_cn(m['latestStock']['month'])}末库存约 {_fmt(m['latestStock']['value'])}台。", 12.5, True, C_BLUE))
            else:
                avg_v = round(m["total"] / len(months)) if m["total"] is not None and months else None
                progress_runs = [(f"当前进展：覆盖期月均预测约 {_fmt(avg_v)}台。" if avg_v is not None else "当前进展：暂无近期锁单与预测明细。", 12.5, True, C_BLUE)]

            if has_base and m["delta"] is not None:
                dir_w = _trend_dir_word(m["delta"])
                pk_parts = [f"{_month_short_cn(pk['month'])} {_signed(pk['delta'])}" for pk in m["peaks"][:3]]
                pk_txt = f" 主要变动月份：{'、'.join(pk_parts)}。" if pk_parts else ""
                if m["delta"] == 0:
                    s_txt = f"本期建议：建议{period_short}总量维持约 {_fmt_wan_or_tai(m['total'])}。{pk_txt}"
                else:
                    pct_part = f"，{_pct(m['delta'], m['baseTotal'])}" if m["baseTotal"] else ""
                    s_txt = f"本期建议：建议{period_short}总量{dir_w}至约 {_fmt_wan_or_tai(m['total'])}（较{base_short} {_signed(m['delta'])}台{pct_part}）。{pk_txt}"
            else:
                s_txt = f"本期建议：{period_short}预测总量约 {_fmt_wan_or_tai(m['total'])}。"

            sl.textbox(380000, 3790000, SLIDE_W - 760000, 740000, [
                {"runs": progress_runs, "align": "l", "spc_after": 6, "line_spc": 1.25},
                {"runs": [(s_txt, 12.5, True, C_RED)], "align": "l", "line_spc": 1.25},
            ], anchor="t")

            # Year-split S&OP Forecast Table matching media_1798682937795_3720cccd.jpg
            has_m_base = has_base and any(m["baseMonthly"].get(mo) is not None for mo in months)
            col_specs: list[tuple[str, str, dict, str]] = []  # (kind, key_or_label, block, header_text)
            for blk in year_blocks:
                for mo, hdr in zip(blk["months"], blk["headers"]):
                    col_specs.append(("month", mo, blk, hdr))
                col_specs.append(("total", blk["totalLabel"], blk, blk["totalLabel"]))
                if has_base:
                    col_specs.append(("delta", blk["deltaLabel"], blk, blk["deltaLabel"]))

            tw = SLIDE_W - 760000
            c0_w, c1_w = 980000, 1140000
            n_data = len(col_specs)
            each_w = max(440000, (tw - c0_w - c1_w) // max(1, n_data))
            cw = [c0_w, tw - c0_w - each_w * n_data] + [each_w] * n_data
            tbl_x, tbl_y = 380000, 4960000
            fsize = 7.8 if n_data >= 13 else 8.5 if n_data >= 9 else 9.0

            # Milestone triangle callout above exact month column
            for ms in (m["stageMilestones"] or [])[:2]:
                match_idx = next((i for i, (k, key, _, _) in enumerate(col_specs) if k == "month" and key == ms["month"]), None)
                if match_idx is not None:
                    ci = 2 + match_idx
                    cx = tbl_x + sum(cw[:ci]) + cw[ci] // 2
                    sl.textbox(cx - 560000, tbl_y - 430000, 1120000, 290000, [
                        {"runs": [(ms["label"], 8.5, False, C_BLUE, True)], "align": "ctr"}
                    ], anchor="b")
                    sl.triangle_down(cx - 55000, tbl_y - 125000, 110000, 100000, C_RED)

            h_row = [
                {"text": m["model"], "size": fsize + 0.5, "bold": True, "color": C_WHITE, "fill": C_BLUE, "align": "ctr", "gridSpan": 2},
                {"text": "", "hMerge": True, "fill": C_BLUE},
            ]
            for kind, _, _, hdr in col_specs:
                h_row.append({
                    "text": hdr, "size": fsize, "bold": True,
                    "color": C_BLACK if kind == "delta" else C_WHITE,
                    "fill": C_WHITE if kind == "delta" else C_BLUE,
                    "align": "ctr",
                })

            cur_row = [
                {"text": "销售预测\n(S&OP)", "size": fsize, "bold": True, "color": C_BLACK, "fill": C_WHITE, "align": "ctr", "rowSpan": 2 if has_m_base else 1},
                {"text": f"{m['model']}合计", "size": fsize, "bold": True, "color": C_BLACK, "fill": C_WHITE, "align": "ctr"},
            ]
            base_row = [
                {"text": "", "vMerge": True, "fill": C_WHITE},
                {"text": base_short, "size": fsize, "bold": True, "color": C_INK, "fill": C_WHITE, "align": "ctr"},
            ]
            for kind, key, blk, _ in col_specs:
                if kind == "month":
                    cur_row.append({"text": _fmt(m["monthly"].get(key)), "size": fsize, "bold": True, "color": C_RED, "fill": C_WARM, "align": "ctr"})
                    base_row.append({"text": _fmt(m["baseMonthly"].get(key)), "size": fsize, "bold": True, "color": C_INK, "fill": C_GRAY_PAST, "align": "ctr"})
                elif kind == "total":
                    bt = _sum_months(m["monthly"], blk["months"])
                    bp = _sum_months(m["baseMonthly"], blk["months"])
                    cur_row.append({"text": _fmt(bt), "size": fsize, "bold": True, "color": C_RED, "fill": C_WARM, "align": "ctr"})
                    base_row.append({"text": _fmt(bp), "size": fsize, "bold": True, "color": C_INK, "fill": C_GRAY_PAST, "align": "ctr"})
                else:
                    bt = _sum_months(m["monthly"], blk["months"])
                    bp = _sum_months(m["baseMonthly"], blk["months"])
                    d = (bt - bp) if bt is not None and bp is not None else None
                    cur_row.append({"text": _signed(d), "size": fsize, "bold": True, "color": C_RED if d else C_MUTED, "fill": C_WHITE, "align": "ctr"})
                    base_row.append({"text": "", "size": fsize, "fill": C_WHITE, "align": "ctr"})

            t_rows = [h_row, cur_row] + ([base_row] if has_m_base else [])
            row_hs = [390000, 440000] + ([410000] if has_m_base else [])
            sl.table(tbl_x, tbl_y, cw, row_hs, t_rows)
            slides.append(sl)

    # ---- Slides M+1..M+K: 分品牌预测汇总页 (Images 5 & 6 1:1) ----
    if model["sections"]["summarySlides"] and model["brandRows"] and months:
        brand_pages = _ppt_paginate_brands(model["brandRows"], max_brands=2, max_data_rows=12)
        col_specs: list[tuple[str, str, dict, str]] = []
        for blk in year_blocks:
            for mo, hdr in zip(blk["months"], blk["headers"]):
                col_specs.append(("month", mo, blk, hdr))
            col_specs.append(("total", blk["totalLabel"], blk, blk["totalLabel"]))
            if has_base:
                col_specs.append(("base", blk["baseLabel"], blk, blk["baseLabel"]))
                col_specs.append(("delta", blk["deltaLabel"], blk, "变化"))

        brand_seq = 0
        for p_idx, page_brands in enumerate(brand_pages):
            is_last = p_idx == len(brand_pages) - 1
            sl = _SlideBuilder(C_WHITE)

            page_suffix = f"（{p_idx + 1}）" if len(brand_pages) > 1 else ""
            title_parts = [f"{b['brand']} {_fmt_wan_or_tai(_sum_months(b['monthly'], year_blocks[0]['months']))}" for b in page_brands]
            sl.textbox(380000, 160000, SLIDE_W - 760000, 450000, [
                {"runs": [(f"{period_short}预测汇总{page_suffix}：{'；'.join(title_parts)}", 22, True, C_RED)], "align": "l"}
            ], anchor="ctr")

            lead_ps = []
            if p_idx == 0:
                lead_ps.append({"runs": [("经讨论，本期建议各车型预测如下表。其中，", 12.5, True, C_BLUE)], "align": "l", "spc_after": 2, "line_spc": 1.18})
            for b in page_brands:
                brand_seq += 1
                m_parts = "；".join(f"{m['model']} {_fmt_wan_or_tai(_sum_months(m['monthly'], year_blocks[0]['months']))}" for m in b["models"][:6])
                if len(b["models"]) > 6:
                    m_parts += " 等"
                b_runs = [
                    (f"{brand_seq}）{b['brand']}：", 12.0, True, C_BLUE),
                    (f"{m_parts}；", 12.0, True, C_BLUE),
                    (f"合计 {_fmt_wan_or_tai(_sum_months(b['monthly'], year_blocks[0]['months']))}", 12.0, True, C_RED),
                ]
                for blk in year_blocks[1:]:
                    b_runs.append((f"。{blk['totalLabel']} {_fmt_wan_or_tai(_sum_months(b['monthly'], blk['months']))}", 12.0, True, C_RED))
                b_runs.append(("。", 12.0, True, C_BLUE))
                lead_ps.append({"runs": b_runs, "align": "l", "spc_after": 2, "line_spc": 1.18})
            if is_last:
                g_map = {mo: model["grandMonths"][i] for i, mo in enumerate(months)}
                first_tot = _fmt_wan_or_tai(_sum_months(g_map, year_blocks[0]["months"]))
                if len(year_blocks) > 1:
                    rest = "。".join(f"{blk['totalLabel']} {_fmt_wan_or_tai(_sum_months(g_map, blk['months']))}" for blk in year_blocks[1:])
                    g_txt = f"综上，{year_blocks[0]['totalLabel']}总计 {first_tot}。{rest}。"
                else:
                    g_txt = f"综上，本期全盘预测总计 {first_tot}。"
                lead_ps.append({"runs": [(g_txt, 12.5, True, C_RED)], "align": "l", "line_spc": 1.18})

            lead_y = 630000
            lead_h = 1040000 if len(lead_ps) >= 3 else 780000
            sl.textbox(380000, lead_y, SLIDE_W - 760000, lead_h, lead_ps, anchor="t")

            tw = SLIDE_W - 760000
            brand_w = 720000
            model_w = 1060000
            n_data = len(col_specs)
            each_w = max(360000, (tw - brand_w - model_w) // max(1, n_data))
            cw = [brand_w, tw - brand_w - each_w * n_data] + [each_w] * n_data
            fsize = 7.2 if n_data >= 14 else 7.8 if n_data >= 10 else 8.5

            h_row = [
                {"text": "品牌", "size": fsize, "bold": True, "color": C_WHITE, "fill": C_BLUE, "align": "ctr"},
                {"text": "车型", "size": fsize, "bold": True, "color": C_WHITE, "fill": C_BLUE, "align": "ctr"},
            ]
            for kind, _, _, hdr in col_specs:
                h_row.append({
                    "text": hdr, "size": fsize, "bold": True,
                    "color": C_BLACK if kind in ("base", "delta") else C_WHITE,
                    "fill": C_WHITE if kind in ("base", "delta") else C_BLUE,
                    "align": "ctr",
                })

            t_rows = [h_row]
            for b in page_brands:
                span = len(b["models"]) + 1
                for r_i, m in enumerate(b["models"]):
                    row = [
                        {"text": b["brand"], "size": fsize, "bold": True, "color": C_BLACK, "fill": C_WHITE, "align": "ctr", "rowSpan": span}
                        if r_i == 0 else {"text": "", "vMerge": True, "fill": C_WHITE},
                        {"text": m["model"], "size": fsize, "bold": True, "color": C_INK, "fill": C_WHITE, "align": "ctr"},
                    ]
                    for kind, key, blk, _ in col_specs:
                        if kind == "month":
                            row.append({"text": _fmt(m["monthly"].get(key)), "size": fsize, "color": C_INK, "fill": C_WHITE, "align": "ctr"})
                        elif kind == "total":
                            row.append({"text": _fmt(_sum_months(m["monthly"], blk["months"])), "size": fsize, "bold": True, "color": C_RED, "fill": C_WHITE, "align": "ctr"})
                        elif kind == "base":
                            row.append({"text": _fmt(_sum_months(m["baseMonthly"], blk["months"])), "size": fsize, "color": C_INK, "fill": C_GRAY_PREV, "align": "ctr"})
                        else:
                            bt = _sum_months(m["monthly"], blk["months"])
                            bp = _sum_months(m["baseMonthly"], blk["months"])
                            d = (bt - bp) if bt is not None and bp is not None else None
                            row.append({"text": _signed(d), "size": fsize, "bold": bool(d), "color": C_RED if d else C_MUTED, "fill": C_WHITE, "align": "ctr"})
                    t_rows.append(row)

                sub_row = [
                    {"text": "", "vMerge": True, "fill": C_WHITE},
                    {"text": "合计", "size": fsize, "bold": True, "color": C_BLACK, "fill": C_WHITE, "align": "ctr"},
                ]
                for kind, key, blk, _ in col_specs:
                    if kind == "month":
                        sub_row.append({"text": _fmt(b["monthly"].get(key)), "size": fsize, "bold": True, "color": C_RED, "fill": C_WHITE, "align": "ctr"})
                    elif kind == "total":
                        sub_row.append({"text": _fmt(_sum_months(b["monthly"], blk["months"])), "size": fsize, "bold": True, "color": C_RED, "fill": C_WARM, "align": "ctr"})
                    elif kind == "base":
                        sub_row.append({"text": _fmt(_sum_months(b["baseMonthly"], blk["months"])), "size": fsize, "bold": True, "color": C_INK, "fill": C_GRAY_PAST, "align": "ctr"})
                    else:
                        bt = _sum_months(b["monthly"], blk["months"])
                        bp = _sum_months(b["baseMonthly"], blk["months"])
                        d = (bt - bp) if bt is not None and bp is not None else None
                        sub_row.append({"text": _signed(d), "size": fsize, "bold": True, "color": C_RED if d else C_MUTED, "fill": C_WHITE, "align": "ctr"})
                t_rows.append(sub_row)

            if is_last:
                g_map = {mo: model["grandMonths"][i] for i, mo in enumerate(months)}
                gb_map = {mo: model["grandBaseMonths"][i] for i, mo in enumerate(months)}
                g_row = [
                    {"text": "本期总计", "size": fsize, "bold": True, "color": C_BLACK, "fill": C_WHITE, "align": "ctr", "gridSpan": 2},
                    {"text": "", "hMerge": True, "fill": C_WHITE},
                ]
                gb_row = [
                    {"text": "上期总计", "size": fsize, "bold": True, "color": C_BLACK, "fill": C_WHITE, "align": "ctr", "gridSpan": 2},
                    {"text": "", "hMerge": True, "fill": C_WHITE},
                ]
                for kind, key, blk, _ in col_specs:
                    if kind == "month":
                        g_row.append({"text": _fmt(g_map.get(key)), "size": fsize, "bold": True, "color": C_RED, "fill": C_PINK, "align": "ctr"})
                        gb_row.append({"text": _fmt(gb_map.get(key)), "size": fsize, "bold": True, "color": C_INK, "fill": C_GRAY_TOTAL, "align": "ctr"})
                    elif kind == "total":
                        g_row.append({"text": _fmt(_sum_months(g_map, blk["months"])), "size": fsize, "bold": True, "color": C_RED, "fill": C_WARM, "align": "ctr"})
                        gb_row.append({"text": _fmt(_sum_months(gb_map, blk["months"])), "size": fsize, "bold": True, "color": C_INK, "fill": C_GRAY_TOTAL, "align": "ctr"})
                    elif kind == "base":
                        g_row.append({"text": _fmt(_sum_months(gb_map, blk["months"])), "size": fsize, "bold": True, "color": C_INK, "fill": C_GRAY_TOTAL, "align": "ctr"})
                        gb_row.append({"text": "", "size": fsize, "fill": C_WHITE, "align": "ctr"})
                    else:
                        bt = _sum_months(g_map, blk["months"])
                        bp = _sum_months(gb_map, blk["months"])
                        d = (bt - bp) if bt is not None and bp is not None else None
                        g_row.append({"text": _signed(d), "size": fsize, "bold": True, "color": C_RED if d else C_MUTED, "fill": C_PINK, "align": "ctr"})
                        gb_row.append({"text": "", "size": fsize, "fill": C_WHITE, "align": "ctr"})
                t_rows.append(g_row)
                if has_base:
                    t_rows.append(gb_row)

            tbl_y = lead_y + lead_h + 90000
            avail_h = SLIDE_H - 520000 - tbl_y
            data_n = len(t_rows) - 1
            data_rh = min(400000, max(255000, (avail_h - 380000) // max(1, data_n)))
            sl.table(380000, tbl_y, cw, [380000] + [data_rh] * data_n, t_rows)
            slides.append(sl)

    # ---- Optional Final Slide: 会议决议与遗留问题 ----
    has_res = model["sections"]["resolutions"] and bool(model["resolutions"])
    has_act = model["sections"]["actions"] and bool(model["actions"])
    if has_res or has_act:
        ra = _SlideBuilder(C_WHITE)
        ra.textbox(380000, 200000, SLIDE_W - 760000, 480000, [
            {"runs": [("会议决议与遗留问题", 24, True, C_RED)], "align": "l"}
        ], anchor="ctr")
        ra.textbox(380000, 720000, SLIDE_W - 760000, 340000, [
            {"runs": [(f"{model['period']} 第 {model['meetingNo']} 次 · {model['scopeLabel'] or '全部范围'}", 13.0, True, C_BLUE)], "align": "l"}
        ], anchor="t")
        if has_res:
            rw = 4800000 if has_act else SLIDE_W - 760000
            ra.rect(380000, 1220000, rw, 4650000, "FAFAFA", line=C_BORDER_LIGHT)
            res_ps = [{"runs": [("会议决议事项", 14, True, C_INK)], "align": "l", "spc_after": 12}]
            for i, line in enumerate(model["resolutions"][:12], 1):
                res_ps.append({
                    "runs": [(f"{i}、", 12, True, C_RED), (line, 12, False, C_BODY)],
                    "align": "l", "spc_after": 9, "line_spc": 1.3,
                })
            ra.textbox(580000, 1420000, rw - 400000, 4250000, res_ps, anchor="t")
        if has_act:
            ax = 5460000 if has_res else 380000
            aw = SLIDE_W - 380000 - ax
            cw = [560000, aw - 2780000, 1120000, 1100000]
            headers = ["序号", "问题描述", "责任人", "建议完成时间"]
            t_rows = [[{"text": h, "size": 9.5, "bold": True, "color": C_WHITE, "fill": C_BLUE, "align": "ctr"} for h in headers]]
            for idx, a in enumerate(model["actions"][:12], 1):
                t_rows.append([
                    {"text": str(idx), "size": 9.5, "color": C_BODY, "fill": C_WHITE, "align": "ctr"},
                    {"text": a["task"], "size": 9.5, "color": C_INK, "fill": C_WHITE, "align": "l"},
                    {"text": a["owner"], "size": 9.5, "color": C_BODY, "fill": C_WHITE, "align": "ctr"},
                    {"text": a["due"], "size": 9.5, "color": C_MUTED, "fill": C_WHITE, "align": "ctr"},
                ])
            rh = [390000] + [min(390000, max(300000, 4250000 // max(1, len(t_rows) - 1)))] * (len(t_rows) - 1)
            ra.table(ax, 1220000, cw, rh, t_rows)
        slides.append(ra)

    total_pages = len(slides)
    for idx, sl in enumerate(slides, 1):
        _ppt_footer(sl, model, idx, extra=cover_foot if idx == 1 else "")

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
        '<p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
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
        '<p:cSld name="Blank"><p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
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
        '<a:dk1><a:srgbClr val="1F1F1F"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="333333"/></a:dk2><a:lt2><a:srgbClr val="F4F5F7"/></a:lt2>'
        '<a:accent1><a:srgbClr val="0070C0"/></a:accent1><a:accent2><a:srgbClr val="C00000"/></a:accent2>'
        '<a:accent3><a:srgbClr val="929AA5"/></a:accent3><a:accent4><a:srgbClr val="595959"/></a:accent4>'
        '<a:accent5><a:srgbClr val="D9DDE3"/></a:accent5><a:accent6><a:srgbClr val="FFF2CC"/></a:accent6>'
        '<a:hlink><a:srgbClr val="0070C0"/></a:hlink><a:folHlink><a:srgbClr val="595959"/></a:folHlink>'
        "</a:clrScheme>"
        '<a:fontScheme name="SOP">'
        f'<a:majorFont><a:latin typeface="{PPT_FONT}"/><a:ea typeface="{PPT_FONT}"/><a:cs typeface="{PPT_FONT}"/></a:majorFont>'
        f'<a:minorFont><a:latin typeface="{PPT_FONT}"/><a:ea typeface="{PPT_FONT}"/><a:cs typeface="{PPT_FONT}"/></a:minorFont>'
        '</a:fontScheme>'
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
    chart_overrides = "".join(
        f'<Override PartName="/ppt/charts/chart{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
        for i in range(1, len(charts) + 1)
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
        f"{slide_overrides}{chart_overrides}</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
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
        for idx, c_xml in enumerate(charts, 1):
            zf.writestr(f"ppt/charts/chart{idx}.xml", c_xml.encode("utf-8"))
        for idx, sl in enumerate(slides, 1):
            zf.writestr(f"ppt/slides/slide{idx}.xml", sl.to_xml().encode("utf-8"))
            zf.writestr(f"ppt/slides/_rels/slide{idx}.xml.rels", sl.rels_xml().encode("utf-8"))
    return buf.getvalue()


def export_minutes(body) -> tuple[bytes, str, str]:
    """Validate payload and return (content_bytes, filename, media_type)."""
    if not isinstance(body, dict):
        raise ValidationError("请求格式无效。")
    fmt_name = body.get("format")
    if fmt_name not in {"docx", "pptx"}:
        raise ValidationError("纪要导出格式仅支持 Word (.docx) 或 PPT (.pptx)。")
    default_level = 1 if fmt_name == "pptx" else 2
    model = _validate_model(body.get("model"), default_level=default_level)
    if fmt_name == "docx":
        line1, line2 = _default_doc_title_lines(model)
        filename = _sanitize_filename(line2 or line1, fmt_name, level=model["level"])
        return build_docx(model), filename, DOCX_MIME
    filename = _sanitize_filename(
        model["title"] or f"{model['scopeLabel'] or '鸿蒙智行'}{_month_range_short(model['periodMonths'])}预测审视",
        fmt_name,
        level=model["level"],
    )
    return build_pptx(model), filename, PPTX_MIME
