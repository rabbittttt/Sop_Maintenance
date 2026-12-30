"""Tests for pure-Python OpenXML .docx (三级计委) and .pptx (一级计委) meeting minutes export."""
from __future__ import annotations

import io
import json
import unittest
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from xml.etree import ElementTree as ET

import server
from sop.minutes_export import DOCX_MIME, PPTX_MIME, build_docx, build_pptx, export_minutes
from sop.store import SOPStore, ValidationError


def _sample_model(*, theme="executive", months=None, model_count=2, include_versions=False):
    months = months or ["2026-10", "2026-11", "2026-12"]
    brand_rows = []
    if model_count <= 2:
        models_z = [{
            "brand": "智界", "model": "R7 2027款", "label": "智界 R7 2027款", "isRoot": True,
            "monthly": {m: 1500 for m in months}, "total": 1500 * len(months),
            "baseTotal": 1400 * len(months), "delta": 100 * len(months),
            "peaks": [{"month": months[0], "delta": 100}],
            "versions": [
                {"version": "Pro <Max>", "monthly": {m: 900 for m in months}, "total": 900 * len(months), "delta": 50 * len(months)},
                {"version": "Ultra & \"RS\"", "monthly": {m: 600 for m in months}, "total": 600 * len(months), "delta": 50 * len(months)},
            ] if include_versions else [],
        }]
        models_x = [{
            "brand": "享界", "model": "S9 2026款", "label": "享界 S9 2026款", "isRoot": True,
            "monthly": {m: 800 for m in months}, "total": 800 * len(months),
            "baseTotal": 900 * len(months), "delta": -100 * len(months),
            "peaks": [{"month": months[0], "delta": -100}],
            "versions": [],
        }]
        brand_rows = [
            {"brand": "智界", "models": models_z, "monthly": {m: 1500 for m in months},
             "total": 1500 * len(months), "baseTotal": 1400 * len(months), "delta": 100 * len(months)},
            {"brand": "享界", "models": models_x, "monthly": {m: 800 for m in months},
             "total": 800 * len(months), "baseTotal": 900 * len(months), "delta": -100 * len(months)},
        ]
    else:
        models = [{
            "brand": "智界", "model": f"M{i} 2027款", "label": f"智界 M{i} 2027款", "isRoot": True,
            "monthly": {m: 500 + i for m in months}, "total": (500 + i) * len(months),
            "baseTotal": 500 * len(months), "delta": i * len(months),
            "peaks": [{"month": months[0], "delta": i}], "versions": [],
        } for i in range(1, model_count + 1)]
        brand_rows = [{
            "brand": "智界", "models": models,
            "monthly": {m: sum(x["monthly"][m] for x in models) for m in months},
            "total": sum(x["total"] for x in models),
            "baseTotal": sum(x["baseTotal"] for x in models),
            "delta": sum(x["delta"] for x in models),
        }]
    grand_months = [sum(b["monthly"][m] for b in brand_rows) for m in months]
    grand_total = sum(grand_months)
    grand_base = sum(b["baseTotal"] for b in brand_rows)
    return {
        "theme": theme,
        "title": "2026.10 计委会议纪要 <A&B> \"测试\" '1'",
        "levelLabel": "三级计委" if theme == "redhead" else "一级计委",
        "period": "2026-10",
        "meetingNo": 2,
        "meetingDate": "2026-10-20",
        "host": "主持人 <X&Y>",
        "author": "整理人",
        "scopeLabel": "全部品牌",
        "periodMonths": months,
        "brandRows": brand_rows,
        "modelCount": model_count,
        "grandMonths": grand_months,
        "grandTotal": grand_total,
        "grandBase": grand_base,
        "grandDelta": grand_total - grand_base,
        "hasBaseline": True,
        "baselineLabel": "上期一级计委",
        "upCount": 1,
        "downCount": 1,
        "flatCount": 0,
        "missingModels": 0,
        "lockRef": {"month": "2026-09", "value": 1400},
        "topChanges": [{"label": "智界 R7 2027款", "baseTotal": 4200, "total": 4500, "delta": 300,
                        "peaks": [{"month": months[0], "delta": 100}]}],
        "highlights": [{"tag": "总体盘子", "text": "涵盖 <全部> & 重点车型。", "warn": False}],
        "resolutions": ["同意智界 R7 增产 & 稳产", "保持享界节奏"],
        "actions": [{"task": "确认产能 <Q4>", "owner": "张三", "due": "2026-10-30"}],
        "sections": {k: True for k in ("kpis", "highlights", "brandSummary", "topChanges", "monthlyTable", "resolutions", "actions")},
        "includeVersions": include_versions,
        "salesThrough": "2026.09（月表）",
        "planEndLabel": "2027.12",
        "generatedAt": "2026-10-20 10:00",
        "recordId": "#12",
        "isDraftPreview": False,
    }


def _assert_valid_zip_xml(payload: bytes) -> zipfile.ZipFile:
    zf = zipfile.ZipFile(io.BytesIO(payload))
    for name in zf.namelist():
        if name.endswith((".xml", ".rels")):
            ET.fromstring(zf.read(name))
    return zf


class TestMinutesExport(unittest.TestCase):
    def test_docx_portrait_and_landscape_and_themes(self):
        for theme in ("executive", "redhead"):
            data, filename, mime = export_minutes({"format": "docx", "model": _sample_model(theme=theme, include_versions=True)})
            self.assertEqual(mime, DOCX_MIME)
            self.assertTrue(filename.endswith(".docx"))
            self.assertNotIn("<", filename)
            with _assert_valid_zip_xml(data) as zf:
                self.assertIn("[Content_Types].xml", zf.namelist())
                self.assertIn("word/document.xml", zf.namelist())
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                self.assertIn("智界", doc_xml)
                self.assertIn("Pro &lt;Max&gt;", doc_xml)
                self.assertIn("确认产能 &lt;Q4&gt;", doc_xml)
                self.assertNotIn('w:orient="landscape"', doc_xml)

        wide, _, _ = export_minutes({"format": "docx", "model": _sample_model(months=[f"2026-{i:02d}" for i in range(1, 10)])})
        with _assert_valid_zip_xml(wide) as zf:
            self.assertIn('w:orient="landscape"', zf.read("word/document.xml").decode("utf-8"))

    def test_pptx_16x9_pagination_and_rels_and_unique_ids(self):
        p_ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
                "r": "http://schemas.openxmlformats.org/package/2006/relationships"}
        for theme in ("executive", "redhead"):
            data, filename, mime = export_minutes({"format": "pptx", "model": _sample_model(theme=theme, model_count=14)})
            self.assertEqual(mime, PPTX_MIME)
            self.assertTrue(filename.endswith(".pptx"))
            with _assert_valid_zip_xml(data) as zf:
                names = set(zf.namelist())
                pres = ET.fromstring(zf.read("ppt/presentation.xml"))
                sld_sz = pres.find("p:sldSz", p_ns)
                self.assertEqual(sld_sz.attrib["cx"], "12192000")
                self.assertEqual(sld_sz.attrib["cy"], "6858000")
                slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
                # Cover + Overview + Top Changes + 2 monthly table pages (15 body rows + total) + Resolutions/Actions = 6 slides
                self.assertGreaterEqual(len(slides), 6)
                pres_rels = ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
                for rel in pres_rels.findall("r:Relationship", p_ns):
                    self.assertIn("ppt/" + rel.attrib["Target"], names)
                for slide_name in slides:
                    root = ET.fromstring(zf.read(slide_name))
                    ids = [el.attrib["id"] for el in root.findall(".//p:cNvPr", p_ns)]
                    self.assertEqual(len(ids), len(set(ids)), f"Duplicate shape ID in {slide_name}: {ids}")

    def test_validation_rejects_bad_inputs(self):
        with self.assertRaises(ValidationError):
            export_minutes({"format": "pdf", "model": _sample_model()})
        with self.assertRaises(ValidationError):
            export_minutes({"format": "docx", "model": "bad"})
        with self.assertRaises(ValidationError):
            export_minutes({"format": "docx", "model": {**_sample_model(), "periodMonths": [f"2026-01"] * 30}})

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
                    for fmt, mime in (("docx", DOCX_MIME), ("pptx", PPTX_MIME)):
                        conn = HTTPConnection("127.0.0.1", port, timeout=10)
                        payload = json.dumps({"format": fmt, "model": _sample_model()}).encode("utf-8")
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
