"""Tests for pure-Python OpenXML .docx (正式公文) and .pptx (华为风格 16:9) meeting minutes export."""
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
                {"option": "EVR四驱Ultra", "share": 0.25, "shareText": "25.00%"},
                {"option": "EVR后驱Ultra", "share": 0.20, "shareText": "20.00%"},
                {"option": "EV后驱Ultra", "share": 0.15, "shareText": "15.00%"},
                {"option": "EVR后驱Max", "share": 0.15, "shareText": "15.00%"},
                {"option": "EV后驱Max", "share": 0.15, "shareText": "15.00%"},
                {"option": "EVR后驱Pro", "share": 0.06, "shareText": "6.00%"},
                {"option": "EV后驱Pro", "share": 0.04, "shareText": "4.00%"},
            ],
        },
        {
            "dimension": "动力",
            "items": [
                {"option": "增程 <EVR>", "share": 0.66, "shareText": "66.00%"},
                {"option": "纯电 & \"EV\"", "share": 0.34, "shareText": "34.00%"},
            ],
        },
    ]
    m1 = _make_model("智界", "R7", months, 1400, 1500, option_mix=opt_mix)
    m2 = _make_model("智界", "S7", months, 900, 800)
    return {
        "level": 3,
        "theme": "executive",  # legacy field should be ignored gracefully
        "title": "",
        "levelLabel": "智界三级计委",
        "period": "2026-07",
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
    months = months or ["2026-10", "2026-11", "2026-12", "2027-01", "2027-02"]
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
    def _mk_combo(model_name):
        return {
            "title": f"{model_name}周度锁单趋势",
            "periods": weeks,
            "totals": [620, 540, 480, 510, 590, 720, 680, 490, 530, 560, 610, 640],
            "series": [
                {"name": "纯电", "values": [0.42, 0.45, 0.48, 0.50, 0.47, 0.44, 0.46, 0.49, 0.52, 0.51, 0.50, 0.48]},
                {"name": "增程", "values": [0.58, 0.55, 0.52, 0.50, 0.53, 0.56, 0.54, 0.51, 0.48, 0.49, 0.50, 0.52]},
            ],
        }
    brand_rows = []
    for brand, items in [
        ("智界", [("R7", 2000, 2200, _mk_combo("R7")), ("V9", 1100, 1000, None)]),
        ("享界", [("S9", 900, 950, None)]),
        ("尊界", [("S800", 400, 450, None)]),
        ("尚界", [("H5", 1500, 1300, _mk_combo("H5"))]),
    ]:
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
    return {
        "level": 1,
        "title": "智选车M+6销售预测审视",
        "levelLabel": "一级计委",
        "period": "2026-10",
        "meetingNo": 1,
        "meetingDate": "2026-10-20",
        "host": "召集人",
        "author": "整理人",
        "scopeLabel": "鸿蒙智行",
        "periodMonths": months,
        "brandRows": brand_rows,
        "modelCount": 5,
        "grandMonths": [sum(b["monthly"][mo] for b in brand_rows) for mo in months],
        "grandBaseMonths": [sum(b["baseMonthly"][mo] for b in brand_rows) for mo in months],
        "grandTotal": sum(b["total"] for b in brand_rows),
        "grandBase": sum(b["baseTotal"] for b in brand_rows),
        "grandDelta": sum(b["delta"] for b in brand_rows),
        "hasBaseline": True,
        "baselineLabel": "上期一级计委",
        "lockOverview": {
            "latestMonth": "2026-09",
            "totalLock": 5500,
            "items": [
                {"brand": m["brand"], "model": m["model"], "lock": m["recentLock"]["value"],
                 "currentPlan": m["monthly"][months[0]], "periodTotal": m["total"]}
                for b in brand_rows for m in b["models"]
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
    def test_l3_word_pure_bw_formal_doc_with_option_mix(self):
        data, filename, mime = export_minutes({"format": "docx", "model": _sample_l3_model()})
        self.assertEqual(mime, DOCX_MIME)
        self.assertTrue(filename.endswith(".docx"))
        with _assert_valid_zip_xml(data) as zf:
            names = set(zf.namelist())
            self.assertIn("word/header1.xml", names)
            self.assertIn("word/footer1.xml", names)
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("智选车二级计委计划授权会议", doc_xml)
            self.assertIn("智界项目26年7月第一次会议纪要", doc_xml)
            self.assertIn("选配比例审视", doc_xml)
            self.assertIn("配置选项", doc_xml)
            self.assertIn("增程 &lt;EVR&gt;", doc_xml)
            self.assertIn("纯电 &amp; &quot;EV&quot;", doc_xml)
            self.assertIn("确认产能 &lt;Q4&gt; &amp; 交付", doc_xml)
            self.assertIn("遗留问题", doc_xml)
            self.assertIn("报送：汪某", doc_xml)
            self.assertIn("抄送：二级计委成员", doc_xml)
            self.assertIn("二〇二六年七月二十三日", doc_xml)
            # L3 MUST NOT include all-models total chapter
            self.assertNotIn("所有车型销售预测合计", doc_xml)
            # Portrait A4 for 12 months
            self.assertNotIn('w:orient="landscape"', doc_xml)
            # Pure B&W check: body document.xml only uses 000000 and FFFFFF
            colors = set(re.findall(r'w:val="([0-9A-Fa-f]{6})"', doc_xml))
            fills = set(re.findall(r'w:fill="([0-9A-Fa-f]{6})"', doc_xml))
            color_attrs = set(re.findall(r'w:color="([0-9A-Fa-f]{6})"', doc_xml))
            self.assertTrue(colors <= {"000000"}, f"Unexpected text colors in L3 docx: {colors}")
            self.assertTrue(fills <= {"FFFFFF"}, f"Unexpected cell fills in L3 docx: {fills}")
            self.assertTrue(color_attrs <= {"000000"}, f"Unexpected border colors in L3 docx: {color_attrs}")
            # No Huawei branding or confidential stamp
            all_text = doc_xml + zf.read("word/header1.xml").decode("utf-8") + zf.read("word/footer1.xml").decode("utf-8")
            self.assertNotIn("HUAWEI", all_text.upper())
            self.assertNotIn("华为机密", all_text)

            # Verify >5 option items chunked cleanly with exact grid column counts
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

    def test_l2_word_all_brands_has_grand_total_no_option_mix(self):
        data, filename, mime = export_minutes({"format": "docx", "model": _sample_l2_model()})
        self.assertEqual(mime, DOCX_MIME)
        self.assertTrue(filename.endswith(".docx"))
        with _assert_valid_zip_xml(data) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("智选车二级计委会会议", doc_xml)
            self.assertIn("鸿蒙智行26年10月第二次会议纪要", doc_xml)
            self.assertIn("所有车型销售预测合计", doc_xml)
            self.assertIn("所有车型总计", doc_xml)
            self.assertIn("上期总计", doc_xml)
            self.assertIn("w:vMerge", doc_xml)
            self.assertNotIn("选配比例审视", doc_xml)
            self.assertNotIn("配置选项", doc_xml)
            # All 4 brands appear
            for b in ("智界", "享界", "尊界", "尚界"):
                self.assertIn(b, doc_xml)

    def test_l2_word_landscape_only_over_13_months(self):
        wide_months = [f"2026-{i:02d}" for i in range(1, 13)] + ["2027-01", "2027-02"]
        data, _, _ = export_minutes({"format": "docx", "model": _sample_l2_model(months=wide_months)})
        with _assert_valid_zip_xml(data) as zf:
            self.assertIn('w:orient="landscape"', zf.read("word/document.xml").decode("utf-8"))

    def test_l1_ppt_huawei_style_order_charts_fonts_and_merges(self):
        data, filename, mime = export_minutes({"format": "pptx", "model": _sample_l1_ppt_model()})
        self.assertEqual(mime, PPTX_MIME)
        self.assertTrue(filename.endswith(".pptx"))
        p_ns = {
            "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
            "r": "http://schemas.openxmlformats.org/package/2006/relationships",
        }
        with _assert_valid_zip_xml(data) as zf:
            names = set(zf.namelist())
            pres = ET.fromstring(zf.read("ppt/presentation.xml"))
            sld_sz = pres.find("p:sldSz", p_ns)
            self.assertEqual(sld_sz.attrib["cx"], "12192000")
            self.assertEqual(sld_sz.attrib["cy"], "6858000")

            # Slide count: Cover (1) + Lock Overview (1) + 5 Per-Model + 2 Brand Summary (4 brands / 2 per page) + Resolutions (1) = 10
            slides = sorted(
                (n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                key=lambda s: int(re.search(r"(\d+)", s).group(1)),
            )
            self.assertEqual(len(slides), 10, f"Expected 10 slides, got {len(slides)}: {slides}")

            # Verify slide order: Cover -> Lock Overview -> Per-Model BEFORE Summary -> Resolutions
            slide_texts = [zf.read(s).decode("utf-8") for s in slides]
            self.assertIn("Part 1、", slide_texts[0])
            self.assertIn("锁单及计划趋势", slide_texts[1])
            self.assertIn("智界R7", slide_texts[2])
            self.assertIn("尚界H5", slide_texts[6])
            self.assertIn("预测汇总（1）", slide_texts[7])
            self.assertIn("预测汇总（2）", slide_texts[8])
            self.assertIn("本期总计", slide_texts[8])
            self.assertIn("上期总计", slide_texts[8])
            self.assertIn("会议决议与遗留问题", slide_texts[9])

            # Pure white background on every slide, unique IDs, exact table cell counts
            for sname, stxt in zip(slides, slide_texts):
                self.assertIn('val="FFFFFF"', stxt)
                self.assertNotIn("HUAWEI", stxt.upper())
                self.assertNotIn("华为机密", stxt)
                self.assertNotIn("Confidential", stxt)
                root = ET.fromstring(stxt)
                ids = [el.attrib["id"] for el in root.findall(".//p:cNvPr", p_ns)]
                self.assertEqual(len(ids), len(set(ids)), f"Duplicate shape ID in {sname}")
                for tbl in root.findall(".//a:tbl", p_ns):
                    ncol = len(tbl.findall("a:tblGrid/a:gridCol", p_ns))
                    for tr in tbl.findall("a:tr", p_ns):
                        self.assertEqual(len(tr.findall("a:tc", p_ns)), ncol, f"Table cell mismatch in {sname}")

            # Verify native charts (1 lock overview + 5 per-model = 6 charts), including dual-axis combo chart
            chart_files = sorted(n for n in names if n.startswith("ppt/charts/chart") and n.endswith(".xml"))
            self.assertEqual(len(chart_files), 6)
            ct_xml = zf.read("[Content_Types].xml").decode("utf-8")
            combo_found = False
            for cf in chart_files:
                self.assertIn(f"/{cf}", ct_xml)
                c_xml = zf.read(cf).decode("utf-8")
                self.assertNotIn("externalData", c_xml)
                if "<c:barChart>" in c_xml and "<c:lineChart>" in c_xml:
                    combo_found = True
            self.assertTrue(combo_found, "Expected at least one dual-axis combo chart (barChart + lineChart)")

            # Strict Huawei skill font audit: EVERY typeface across ALL XML files must be 微软雅黑
            all_typefaces = set()
            for name in names:
                if name.endswith(".xml"):
                    txt = zf.read(name).decode("utf-8")
                    all_typefaces.update(re.findall(r'typeface="([^"]+)"', txt))
            self.assertEqual(all_typefaces, {"微软雅黑"}, f"Non-微软雅黑 fonts found: {all_typefaces}")

    def test_validation_rejects_bad_inputs(self):
        with self.assertRaises(ValidationError):
            export_minutes({"format": "pdf", "model": _sample_l2_model()})
        with self.assertRaises(ValidationError):
            export_minutes({"format": "docx", "model": "bad"})
        with self.assertRaises(ValidationError):
            export_minutes({"format": "docx", "model": {**_sample_l2_model(), "periodMonths": ["2026-01"] * 30}})

    def test_empty_actions_emits_blank_template_row(self):
        m = _sample_l3_model()
        m["actions"] = []
        data, _, _ = export_minutes({"format": "docx", "model": m})
        with _assert_valid_zip_xml(data) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("遗留问题", doc_xml)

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
                        self.assertIn(f".{fmt}", resp.getheader("Content-Disposition") or "")
                        _assert_valid_zip_xml(body).close()
                finally:
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
