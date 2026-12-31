"""Tests for 1:1 replicated OpenXML .docx (全宋体正式公文) and .pptx (华为风格 16:9) meeting minutes."""
from __future__ import annotations

import io
import json
import re
import unittest
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from xml.etree import ElementTree as ET

import server
from sop.minutes_export import DOCX_MIME, PPTX_MIME, export_minutes
from sop.store import SOPStore, ValidationError


def _make_model(brand, model, months, base_val, cur_val, *, option_mix=None, weekly_trend=None, recent_lock=None, stock=None, milestones=None):
    monthly = {m: cur_val for m in months}
    base_monthly = {m: base_val for m in months}
    total = cur_val * len(months)
    base_total = base_val * len(months)
    delta = total - base_total
    return {
        "brand": brand,
        "model": model,
        "label": f"{brand} {model}",
        "isRoot": True,
        "monthly": monthly,
        "baseMonthly": base_monthly,
        "lockMonthly": {m: base_val for m in months},
        "total": total,
        "baseTotal": base_total,
        "delta": delta,
        "peaks": [{"month": months[0], "delta": cur_val - base_val}] if delta else [],
        "versions": [],
        "recentLock": recent_lock,
        "latestStock": stock,
        "optionMix": option_mix or [],
        "weeklyLockTrend": weekly_trend,
        "stageMilestones": milestones or [],
    }


def _sample_l3_model(months=None):
    months = months or [f"2026-{i:02d}" for i in range(1, 13)]
    opt_mix = [
        {
            "dimension": "版本",
            "items": [
                {"option": "EVR四驱Ultra", "share": 0.45, "shareText": "45.00%"},
                {"option": "EVR后驱Ultra", "share": 0.35, "shareText": "35.00%"},
                {"option": "EV后驱Ultra", "share": 0.20, "shareText": "20.00%"},
            ],
        },
        {
            "dimension": "外饰",
            "items": [
                {"option": "大溪地灰", "share": 0.25, "shareText": "25.00%"},
                {"option": "幻影紫", "share": 0.15, "shareText": "15.00%"},
                {"option": "暖云白", "share": 0.20, "shareText": "20.00%"},
                {"option": "跃影红", "share": 0.10, "shareText": "10.00%"},
                {"option": "鎏金黑", "share": 0.18, "shareText": "18.00%"},
                {"option": "零度白", "share": 0.12, "shareText": "12.00%"},
            ],
        },
        {
            "dimension": "内饰",
            "items": [
                {"option": "赤茶橘", "share": 0.40, "shareText": "40.00%"},
                {"option": "雀羽红", "share": 0.25, "shareText": "25.00%"},
                {"option": "韶华杏", "share": 0.35, "shareText": "35.00%"},
            ],
        },
        {
            "dimension": "轮毂",
            "items": [
                {"option": "19英寸双五辐运动轮毂", "share": 0.50, "shareText": "50.00%"},
                {"option": "20英寸双五辐运动轮毂", "share": 0.30, "shareText": "30.00%"},
                {"option": "20英寸黑曜运动轮毂", "share": 0.20, "shareText": "20.00%"},
            ],
        },
        {
            "dimension": "动力",
            "items": [
                {"option": "增程 <EVR>", "share": 0.80, "shareText": "80.00%"},
                {"option": "纯电 & \"EV\"", "share": 0.20, "shareText": "20.00%"},
            ],
        },
    ]
    m1 = _make_model("智界", "M5", months, 1400, 1500, option_mix=opt_mix)
    m2 = _make_model("智界", "M7", months, 900, 800)
    return {
        "level": 3,
        "theme": "executive",
        "title": "",
        "levelLabel": "智界三级计委",
        "period": "2026-07",
        "currentMonth": "2026-07",
        "meetingNo": 1,
        "meetingDate": "2026-07-23",
        "meetingTime": "2026/7/23 14:30-16:00",
        "location": "F5-1F-A10R/线上会议",
        "attendees": "张三、李四",
        "host": "王五",
        "author": "整理人",
        "reviewer": "审核人",
        "reportTo": "汪某",
        "mainTo": "智界项目组",
        "ccTo": "二级计委成员",
        "scopeLabel": "智界",
        "periodMonths": months,
        "brandRows": [{
            "brand": "智界",
            "models": [m1, m2],
            "monthly": {mo: m1["monthly"][mo] + m2["monthly"][mo] for mo in months},
            "baseMonthly": {mo: m1["baseMonthly"][mo] + m2["baseMonthly"][mo] for mo in months},
            "total": m1["total"] + m2["total"],
            "baseTotal": m1["baseTotal"] + m2["baseTotal"],
            "delta": m1["delta"] + m2["delta"],
        }],
        "modelCount": 2,
        "grandMonths": [m1["monthly"][mo] + m2["monthly"][mo] for mo in months],
        "grandBaseMonths": [m1["baseMonthly"][mo] + m2["baseMonthly"][mo] for mo in months],
        "grandTotal": m1["total"] + m2["total"],
        "grandBase": m1["baseTotal"] + m2["baseTotal"],
        "grandDelta": m1["delta"] + m2["delta"],
        "hasBaseline": True,
        "baselineLabel": "上期三级计委",
        "optionMixBasisLabel": "近28天，截至 2026-07-22",
        "resolutions": [],
        "actions": [{"task": "确认产能 <Q4> & 交付", "owner": "张三", "due": "7月31日"}],
        "sections": {"monthlyTable": True, "optionMix": True, "grandTotal": True, "actions": True},
        "includeVersions": False,
        "salesThrough": "2026.06（月表）",
        "generatedAt": "2026-07-23 16:30",
    }


def _sample_l2_model(months=None):
    months = months or ["2026-09", "2026-10", "2026-11", "2026-12", "2027-01", "2027-02"]
    specs = [
        ("智界", [("R7", 1400, 1500), ("V9", 800, 900)]),
        ("享界", [("S9", 1000, 950)]),
        ("尊界", [("S800", 500, 600)]),
        ("尚界", [("H5", 1200, 1100)]),
    ]
    brand_rows = []
    for brand, items in specs:
        ms = [_make_model(brand, mn, months, bv, cv) for mn, bv, cv in items]
        brand_rows.append({
            "brand": brand,
            "models": ms,
            "monthly": {mo: sum(m["monthly"][mo] for m in ms) for mo in months},
            "baseMonthly": {mo: sum(m["baseMonthly"][mo] for m in ms) for mo in months},
            "total": sum(m["total"] for m in ms),
            "baseTotal": sum(m["baseTotal"] for m in ms),
            "delta": sum(m["delta"] for m in ms),
        })
    return {
        "level": 2,
        "title": "",
        "levelLabel": "二级计委",
        "period": "2026-10",
        "currentMonth": "2026-10",
        "meetingNo": 2,
        "meetingDate": "2026-10-20",
        "meetingTime": "2026/10/20 14:00-15:30",
        "location": "线上会议",
        "host": "召集人",
        "author": "整理人",
        "reviewer": "审核人",
        "ccTo": "二级计委成员",
        "scopeLabel": "鸿蒙智行",
        "periodMonths": months,
        "brandRows": brand_rows,
        "modelCount": sum(len(b["models"]) for b in brand_rows),
        "grandMonths": [sum(b["monthly"][mo] for b in brand_rows) for mo in months],
        "grandBaseMonths": [sum(b["baseMonthly"][mo] for b in brand_rows) for mo in months],
        "grandTotal": sum(b["total"] for b in brand_rows),
        "grandBase": sum(b["baseTotal"] for b in brand_rows),
        "grandDelta": sum(b["delta"] for b in brand_rows),
        "hasBaseline": True,
        "baselineLabel": "上期二级计委",
        "resolutions": ["各品牌按本期预测执行排产。"],
        "actions": [{"task": "跟进电池供应", "owner": "李四", "due": "11月5日"}],
        "sections": {"monthlyTable": True, "optionMix": True, "grandTotal": True, "resolutions": True, "actions": True},
        "includeVersions": False,
        "salesThrough": "2026.09（月表）",
        "generatedAt": "2026-10-20 16:00",
    }


def _sample_l1_ppt_model():
    months = ["2026-10", "2026-11", "2026-12", "2027-01", "2027-02", "2027-03"]
    weeks = [f"WK{w}" for w in range(35, 47)]

    def _mk_combo(name):
        return {
            "title": f"{name}周度锁单趋势",
            "periods": weeks,
            "totals": [620, 540, 480, 510, 590, 720, 680, 490, 530, 560, 610, 640],
            "series": [
                {"name": "纯电", "values": [0.42, 0.45, 0.48, 0.50, 0.47, 0.44, 0.46, 0.49, 0.52, 0.51, 0.50, 0.48]},
                {"name": "增程", "values": [0.58, 0.55, 0.52, 0.50, 0.53, 0.56, 0.54, 0.51, 0.48, 0.49, 0.50, 0.52]},
            ],
        }

    specs = [
        ("智界", [("R7", 2000, 2200, _mk_combo("R7")), ("V9", 1100, 1000, None)]),
        ("享界", [("S9", 900, 950, None), ("G9", 700, 800, None)]),
        ("尊界", [("S800", 400, 450, None), ("V800", 600, 650, None)]),
        ("尚界", [("H5", 1500, 1300, _mk_combo("H5")), ("Z7", 800, 900, None)]),
    ]
    brand_rows = []
    for brand, items in specs:
        ms = [
            _make_model(
                brand, mn, months, bv, cv,
                weekly_trend=wt,
                recent_lock={"month": "2026-09", "value": bv - 80},
                stock={"month": "2026-09", "value": 320} if mn == "H5" else None,
                milestones=[{"month": "2027-01", "label": "1/15\n改款上市"}] if mn == "H5" else [],
            )
            for mn, bv, cv, wt in items
        ]
        brand_rows.append({
            "brand": brand,
            "models": ms,
            "monthly": {mo: sum(m["monthly"][mo] for m in ms) for mo in months},
            "baseMonthly": {mo: sum(m["baseMonthly"][mo] for m in ms) for mo in months},
            "total": sum(m["total"] for m in ms),
            "baseTotal": sum(m["baseTotal"] for m in ms),
            "delta": sum(m["delta"] for m in ms),
        })
    trend_months = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    all_models = [m for b in brand_rows for m in b["models"]]
    grand_months = [sum(b["monthly"][mo] for b in brand_rows) for mo in months]
    return {
        "level": 1,
        "title": "智选车M+6销售预测审视",
        "levelLabel": "一级计委",
        "period": "2026-10",
        "currentMonth": "2026-10",
        "meetingNo": 1,
        "meetingDate": "2026-10-20",
        "host": "召集人",
        "author": "整理人",
        "scopeLabel": "鸿蒙智行",
        "periodMonths": months,
        "brandRows": brand_rows,
        "modelCount": len(all_models),
        "grandMonths": grand_months,
        "grandBaseMonths": [sum(b["baseMonthly"][mo] for b in brand_rows) for mo in months],
        "grandTotal": sum(b["total"] for b in brand_rows),
        "grandBase": sum(b["baseTotal"] for b in brand_rows),
        "grandDelta": sum(b["delta"] for b in brand_rows),
        "hasBaseline": True,
        "baselineLabel": "上期一级计委",
        "lockOverview": {
            "latestMonth": "2026-09",
            "totalLock": sum(m["recentLock"]["value"] for m in all_models),
            "monthlyTotals": [{"month": mo, "total": grand_months[i]} for i, mo in enumerate(months)],
            "items": [
                {
                    "brand": m["brand"], "model": m["model"],
                    "lock": m["recentLock"]["value"],
                    "currentPlan": m["monthly"][months[0]],
                    "periodTotal": m["total"],
                    "trendMonths": trend_months,
                    "trendLocks": [int(m["recentLock"]["value"] * f) for f in (0.85, 0.92, 0.96, 1.0, 0.0, 0.0)],
                    "trendPlans": [int(m["monthly"][months[0]] * f) for f in (0.80, 0.90, 0.95, 0.98, 1.0, 1.05)],
                }
                for m in all_models
            ],
        },
        "resolutions": ["同意各品牌按本期预测执行"],
        "actions": [{"task": "确认电池包交期", "owner": "王五", "due": "11月1日"}],
        "sections": {"lockOverview": True, "modelSlides": True, "summarySlides": True, "resolutions": True, "actions": True},
        "includeVersions": False,
        "salesThrough": "2026.09（月表）",
        "generatedAt": "2026-10-20 16:00",
    }


def _assert_valid_zip_xml(payload: bytes) -> zipfile.ZipFile:
    zf = zipfile.ZipFile(io.BytesIO(payload))
    for name in zf.namelist():
        if name.endswith((".xml", ".rels")):
            ET.fromstring(zf.read(name))
    return zf


class TestMinutesExport(unittest.TestCase):
    def test_l3_word_simsun_only_colors_and_exact_option_mix_layout(self):
        data, filename, mime = export_minutes({"format": "docx", "model": _sample_l3_model()})
        self.assertEqual(mime, DOCX_MIME)
        self.assertTrue(filename.endswith(".docx"))
        with _assert_valid_zip_xml(data) as zf:
            names = set(zf.namelist())
            self.assertIn("word/header1.xml", names)
            self.assertIn("word/footer1.xml", names)
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            # Strictly SimSun across ALL Word XML files
            for xml_name in ("word/document.xml", "word/styles.xml", "word/header1.xml", "word/footer1.xml"):
                txt = zf.read(xml_name).decode("utf-8")
                fonts = set(re.findall(r'w:(?:ascii|hAnsi|eastAsia|cs)="([^"]+)"', txt))
                self.assertEqual(fonts, {"SimSun"}, f"Non-SimSun font in {xml_name}: {fonts}")
            # Heading sizes 小四 (sz=24), content 五号 (sz=21)
            self.assertIn('w:sz w:val="24"', doc_xml)
            self.assertIn('w:sz w:val="21"', doc_xml)
            # Distributed metadata labels
            self.assertIn('w:jc w:val="distribute"', doc_xml)
            # Forecast table shading preserved (#E7E6E6 past/上期, #FCE4E4 forecast/合计, #C00000 total)
            self.assertIn('w:fill="E7E6E6"', doc_xml)
            self.assertIn('w:fill="FCE4E4"', doc_xml)
            self.assertIn('w:color w:val="C00000"', doc_xml)
            # Exact option-mix content & escaping
            for token in ("配置选项", "比例", "版本", "外饰", "大溪地灰", "内饰", "轮毂", "增程 &lt;EVR&gt;", "纯电 &amp; &quot;EV&quot;", "确认产能 &lt;Q4&gt; &amp; 交付"):
                self.assertIn(token, doc_xml)
            # Sign-off table with 4 horizontal rules and borderless sides
            self.assertIn("报送：汪某", doc_xml)
            self.assertIn("抄送：二级计委成员", doc_xml)
            self.assertIn('<w:left w:val="none"/>', doc_xml)
            self.assertIn("二〇二六年七月二十三日", doc_xml)
            self.assertNotIn("所有车型销售预测合计", doc_xml)
            self.assertNotIn("HUAWEI", doc_xml.upper())
            self.assertNotIn("华为机密", doc_xml)
            # Verify EVERY table row sums to exact tblGrid column count
            w_ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            root = ET.fromstring(doc_xml)
            for tbl in root.findall(".//w:tbl", w_ns):
                grid_n = len(tbl.findall("w:tblGrid/w:gridCol", w_ns))
                for tr in tbl.findall("w:tr", w_ns):
                    span_sum = 0
                    for tc in tr.findall("w:tc", w_ns):
                        gs = tc.find("w:tcPr/w:gridSpan", w_ns)
                        span_sum += int(gs.attrib[f"{{{w_ns['w']}}}val"]) if gs is not None else 1
                    self.assertEqual(span_sum, grid_n, "Table row gridSpan sum does not match tblGrid!")

    def test_l2_word_all_brands_grand_total_and_colors(self):
        data, filename, mime = export_minutes({"format": "docx", "model": _sample_l2_model()})
        self.assertEqual(mime, DOCX_MIME)
        self.assertTrue(filename.endswith(".docx"))
        with _assert_valid_zip_xml(data) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("智选车二级计委会会议", doc_xml)
            self.assertIn("所有车型销售预测合计", doc_xml)
            self.assertIn("所有车型总计", doc_xml)
            self.assertIn("上期总计", doc_xml)
            self.assertIn("较上期变化", doc_xml)
            self.assertIn('w:fill="E7E6E6"', doc_xml)
            self.assertIn('w:fill="FCE4E4"', doc_xml)
            self.assertIn("w:vMerge", doc_xml)
            self.assertNotIn("选配比例审视", doc_xml)

    def test_l1_ppt_1to1_mini_charts_year_splits_colors_and_fonts(self):
        data, filename, mime = export_minutes({"format": "pptx", "model": _sample_l1_ppt_model()})
        self.assertEqual(mime, PPTX_MIME)
        self.assertTrue(filename.endswith(".pptx"))
        p_ns = {
            "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        }
        with _assert_valid_zip_xml(data) as zf:
            names = set(zf.namelist())
            pres = ET.fromstring(zf.read("ppt/presentation.xml"))
            sld_sz = pres.find("p:sldSz", p_ns)
            self.assertEqual(sld_sz.attrib["cx"], "12192000")
            self.assertEqual(sld_sz.attrib["cy"], "6858000")

            # Cover(1) + LockOverview(1) + 8 Per-Model + 2 Summary (4 brands/2 per page) + Resolutions(1) = 13 slides
            slides = sorted(
                (n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                key=lambda s: int(re.search(r"(\d+)", s).group(1)),
            )
            self.assertEqual(len(slides), 13)
            slide_texts = [zf.read(s).decode("utf-8") for s in slides]
            # Slide 2 has #DDEBF7 lock row & #FCE4E4 plan/total rows + monthly breakdown
            self.assertIn('val="DDEBF7"', slide_texts[1])
            self.assertIn('val="FCE4E4"', slide_texts[1])
            self.assertIn("新增锁单", slide_texts[1])
            # Per-model slides have year-split columns (26年合计, 26年变化, 1-3月合计) & #FFF2CC / #E7E6E6
            self.assertIn("26年合计", slide_texts[2])
            self.assertIn("26年变化", slide_texts[2])
            self.assertIn("1-3月合计", slide_texts[2])
            self.assertIn('val="FFF2CC"', slide_texts[2])
            self.assertIn('val="E7E6E6"', slide_texts[2])
            # Summary slides (last 2 before Resolutions) have exact colors & year-split columns
            self.assertIn("26年上期", slide_texts[10])
            self.assertIn("1-3月上期", slide_texts[11])
            self.assertIn('val="F2F2F2"', slide_texts[10])
            self.assertIn('val="D9D9D9"', slide_texts[11])
            self.assertIn('val="FCE4E4"', slide_texts[11])
            self.assertIn("本期总计", slide_texts[11])
            self.assertIn("上期总计", slide_texts[11])

            # Chart checks: 8 mini charts + 8 per-model charts = 16 charts
            chart_files = sorted(n for n in names if n.startswith("ppt/charts/chart") and n.endswith(".xml"))
            self.assertEqual(len(chart_files), 16)
            combo_ok = False
            mini_ok = False
            for cf in chart_files:
                c_xml = zf.read(cf).decode("utf-8")
                self.assertNotIn("externalData", c_xml)
                if "<c:barChart>" in c_xml and "<c:lineChart>" in c_xml and 'majorUnit val="0.2"' in c_xml:
                    combo_ok = True
                if 'val="9DC3E6"' in c_xml and 'val="F8CBAD"' in c_xml:
                    mini_ok = True
            self.assertTrue(combo_ok, "Expected combo chart with majorUnit=0.2")
            self.assertTrue(mini_ok, "Expected Slide 2 mini dual-bar charts (#9DC3E6 / #F8CBAD)")

            # Unique shape IDs & exact table cell counts
            for sname, stxt in zip(slides, slide_texts):
                self.assertNotIn("HUAWEI", stxt.upper())
                self.assertNotIn("华为机密", stxt)
                root = ET.fromstring(stxt)
                ids = [el.attrib["id"] for el in root.findall(".//p:cNvPr", p_ns)]
                self.assertEqual(len(ids), len(set(ids)), f"Duplicate shape ID in {sname}")
                for tbl in root.findall(".//a:tbl", p_ns):
                    ncol = len(tbl.findall("a:tblGrid/a:gridCol", p_ns))
                    for tr in tbl.findall("a:tr", p_ns):
                        self.assertEqual(len(tr.findall("a:tc", p_ns)), ncol, f"Table cell mismatch in {sname}")

            # Strict Huawei skill font audit: ONLY 微软雅黑 across ALL XML in ZIP
            all_typefaces = set()
            for name in names:
                if name.endswith(".xml"):
                    all_typefaces.update(re.findall(r'typeface="([^"]+)"', zf.read(name).decode("utf-8")))
            self.assertEqual(all_typefaces, {"微软雅黑"}, f"Non-微软雅黑 fonts found: {all_typefaces}")

    def test_validation_rejects_bad_inputs(self):
        with self.assertRaises(ValidationError):
            export_minutes({"format": "pdf", "model": _sample_l2_model()})
        with self.assertRaises(ValidationError):
            export_minutes({"format": "docx", "model": "bad"})
        with self.assertRaises(ValidationError):
            export_minutes({"format": "docx", "model": {**_sample_l2_model(), "periodMonths": ["2026-01"] * 30}})

    def test_http_endpoint_returns_valid_docx_and_pptx(self):
        with TemporaryDirectory() as tmp:
            sales_path = Path(tmp) / "sales.json"
            sales_path.write_text('{"products":[],"sales":[],"model_sales":[],"meta":{}}', encoding="utf-8")
            store = SOPStore(Path(tmp) / "sop.db", sales_path)
            try:
                httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), None)
                port = httpd.server_address[1]
                httpd.RequestHandlerClass = server.make_handler(store, Path(server.ROOT) / "web", port)
                thread = Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    for fmt, mime, mdl in (
                        ("docx", DOCX_MIME, _sample_l3_model()),
                        ("docx", DOCX_MIME, _sample_l2_model()),
                        ("pptx", PPTX_MIME, _sample_l1_ppt_model()),
                    ):
                        conn = HTTPConnection("127.0.0.1", port, timeout=10)
                        payload = json.dumps({"format": fmt, "model": mdl}).encode("utf-8")
                        conn.request("POST", "/api/minutes/export", body=payload,
                                     headers={"Content-Type": "application/json", "Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        body = resp.read()
                        conn.close()
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.getheader("Content-Type"), mime)
                        _assert_valid_zip_xml(body).close()
                finally:
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
