"""Regression tests for end-to-end data linkage across receipts, lock progress,
option split, model rename/delete, committee corrections, and reconciliation."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import openpyxl

from sop import committee, corrections, demand, history_entry, weekly_maintenance
from sop.backup import SnapshotBackup
from sop.committee_adjustments import adjustment_report
from sop.committee_delete import delete_decision
from sop.lock_progress_plans import current_plans, current_scope, historical_plans
from sop.model_delete import delete_model
from sop.option_mix import SOURCE_NAME, read_option_mix
from sop.receipt_actuals import actuals, combined, receipt_indexes
from sop.reconcile import Reconciliation
from sop.reconcile_baseline import capture_baseline
from sop.reconcile_engine import reconcile
from sop.snapshot_plans import snapshot_brand_totals
from sop.store import SOPStore, TZ
from sop.workbook_quantities import WorkbookQuantities
from tests import test_committee_decisions as fixtures, write_rules
from tests.test_snapshot_backup import fixture_writer


class DataLinkageRegressionTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CommitteeDecisionsTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.store

    def test_combined_preserves_pending_when_child_quantity_is_none(self):
        rows = [
            {"quantity": None, "status": "pending", "revision": 10, "source": "SP"},
            {"quantity": 200, "status": "settled", "revision": 8, "source": "IoC"},
        ]
        merged = combined(rows)
        self.assertIsNone(merged["quantity"])
        self.assertEqual(merged["status"], "pending")
        self.assertEqual(merged["revision"], 10)
        self.assertEqual(merged["source"], "IoC / SP")

    def test_newer_version_receipt_supersedes_older_model_receipt_and_pending_export(self):
        f, store = self.f, self.store
        f.now = datetime(2027, 1, 10, 12, tzinfo=TZ)
        month = "2026-12"
        store.save_receipts({
            "scope": "model", "owner": "录入员",
            "changes": [{"model_key": f.older_r7, "month": month, "quantity": 100, "revision": 0, "status": "settled"}],
        })
        sales = store.read_sales()
        self.assertEqual(actuals(store, sales)[f.older_r7, month]["quantity"], 100)

        # Newer version-level receipts supersede the older model-scope receipt.
        rev_pro = store.db.execute("SELECT revision FROM plans WHERE product_id='r7-pro' AND month=?", (month,)).fetchone()[0]
        rev_max = store.db.execute("SELECT revision FROM plans WHERE product_id='r7-max' AND month=?", (month,)).fetchone()[0]
        store.save_grid_batch(f.body(
            historical_receipt_correction="2027-01",
            changes=[
                {"product_id": "r7-pro", "month": month, "sop": 60, "revision": rev_pro},
                {"product_id": "r7-max", "month": month, "sop": 70, "revision": rev_max},
            ],
        ))
        sales = store.read_sales()
        self.assertEqual(actuals(store, sales)[f.older_r7, month]["quantity"], 130)

        # Superseding a settled SOP receipt correction with a pending receipt must not export old SOP as settled.
        cur_rev = actuals(store, sales)[f.older_r7, month]["revision"]
        store.save_receipts({
            "scope": "model", "owner": "复核员",
            "changes": [{"model_key": f.older_r7, "month": month, "quantity": 125, "revision": cur_rev, "status": "pending"}],
        })
        sales = store.read_sales()
        record = actuals(store, sales)[f.older_r7, month]
        self.assertEqual((record["quantity"], record["status"]), (125, "pending"))
        plans = {(p["product_id"], p["month"]): p for p in store.view_plans(sales)}
        wq = WorkbookQuantities(store, sales, plans, "2027-01")
        r7_group = [p for p in sales["products"] if p["brand"] == "智界" and p["model"] == "R7 2026款"]
        self.assertIsNone(wq.amount(r7_group, month))

    def test_snapshot_baseline_and_brand_totals_include_frozen_receipts(self):
        f, store = self.f, self.store
        f.now = datetime(2027, 1, 10, 12, tzinfo=TZ)
        store.save_receipts({
            "scope": "model", "owner": "入库员",
            "changes": [{"model_key": f.s9, "month": "2026-12", "quantity": 555, "revision": 0, "status": "settled"}],
        })
        snap = store.manual_snapshot("含入库实绩快照")
        totals = snapshot_brand_totals(snap)
        xiangjie = next(row for row in totals if row["brand"] == "享界" and row["month"] == "2026-12")
        self.assertEqual(xiangjie["actual_receipt"], 555)
        baseline = capture_baseline(store, "2026-12", "2026-12", snapshot_id=snap["snapshot"]["id"])
        inbound = [r for r in baseline["records"] if r["metric"] == "inbound_actual" and "S9" in r["model"]]
        self.assertEqual([r["quantity"] for r in inbound], [555])

    def test_deleted_model_receipt_does_not_crash_receipt_indexes(self):
        f, store = self.f, self.store
        f.now = datetime(2027, 1, 10, 12, tzinfo=TZ)
        store.save_receipts({
            "scope": "model", "owner": "入库员",
            "changes": [{"model_key": f.s9, "month": "2026-12", "quantity": 75, "revision": 0, "status": "settled"}],
        })
        rev = store.db.execute("SELECT revision FROM product_catalog WHERE id='s9'").fetchone()[0]
        store.db.execute("BEGIN IMMEDIATE")
        delete_model(store, [{"id": "s9", "revision": rev}], "管理员", operation_id=uuid.uuid4().hex)
        # Re-insert deleted id as if a historical correction revived it.
        store.db.execute("""INSERT INTO product_catalog
            (id,source_json,overrides_json,active,source_present,revision,created_at,updated_at,start_month)
            VALUES ('s9','{}','{"brand":"享界","model":"S9 2026款","version":"Max"}',1,0,1,'2027-01-10','2027-01-10','2027-01')""")
        store.db.execute("COMMIT")
        sales = store.read_sales()
        models, versions = receipt_indexes(store, sales)
        self.assertIsNotNone(models)
        self.assertIsNotNone(versions)

    def test_option_mix_retains_older_model_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rules = root / "rules.sqlite3"
            write_rules(rules, {})
            book = openpyxl.Workbook()
            book.remove(book.active)
            for gen, share in (("问界 M9 2025款", 0.3), ("问界 M9 2026款", 0.7)):
                sheet = book.create_sheet(gen + "by天")
                sheet.append(["指标", "统计类型", "分类", datetime(2026, 8, 18), "近28天", "总计"])
                sheet.append(["交车锁单", "数量", "数量", 10, 10, 10])
                sheet.append(["动力", "占比", "增程", share, share, share])
            book.save(root / SOURCE_NAME)
            with patch("sop.source_rules.RULES_DB_PATH", rules):
                result = read_option_mix(root)
            gens = {row["generation"] for row in result["rows"]}
            self.assertEqual(gens, {"问界 M9 2025款", "问界 M9 2026款"})

    def test_lock_progress_historical_plans_matches_v2_summary_subject(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        if True:
            root = Path(tmp.name)
            source = root / "sales.json"
            data = {
                "meta": {
                    "source_schema_version": 2,
                    "order_subjects": {
                        "问界 M9&M9U 2026款": {"id": "generation_agg", "brand": "问界", "model": "M9&M9U",
                                             "year": "2026款", "is_aggregate": True,
                                             "members": ["问界 M9 2026款", "问界 M9U 2026款"]},
                        "问界 M9 2026款": {"id": "generation_m9", "brand": "问界", "model": "M9",
                                          "year": "2026款", "is_aggregate": False, "members": []},
                        "问界 M9U 2026款": {"id": "generation_m9u", "brand": "问界", "model": "M9U",
                                           "year": "2026款", "is_aggregate": False, "members": []},
                    },
                },
                "products": [
                    {"id": "m9", "brand": "问界", "model": "M9 2026款", "version": "Max", "generation": "问界 M9 2026款"},
                    {"id": "m9u", "brand": "问界", "model": "M9U 2026款", "version": "Ultra", "generation": "问界 M9U 2026款"},
                ],
                "sales": [],
            }
            source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            now = datetime(2026, 6, 15, 9, tzinfo=TZ)
            store = SOPStore(root / "plans.sqlite3", source, lambda: now)
            self.addCleanup(store.close)
            store.update_settings({"generation_mode": "summary"})
            store.read_sales()
            store.save_plans({"owner": "测试", "changes": [
                {"product_id": "m9", "month": "2026-06", "sop": 300, "forecast": None, "revision": 0},
                {"product_id": "m9u", "month": "2026-06", "sop": 200, "forecast": None, "revision": 0},
            ]})
            targets = current_plans(store, "2026-06", current_scope(store))
            summary_targets = {k: v for k, v in targets.items() if v["level"] == "summary"}
            self.assertEqual(len(summary_targets), 1)
            tid = next(iter(summary_targets))
            history = historical_plans(store, {datetime(2026, 6, 15).date()}, summary_targets)
            self.assertEqual(history[tid], {datetime(2026, 6, 15).date(): 500})

    def test_custom_metric_uses_time_slices(self):
        from sop.reconcile_engine import FORMULAS, METRICS
        labels = {**METRICS, "custom_prod": "工厂排产"}
        records = [
            {"id": "1", "source_id": "s1", "source_ref": "表1", "target_id": "t1", "model": "M",
             "period": "2026-12", "granularity": "month", "metric": "custom_prod", "quantity": 500,
             "location": "", "batch": "", "scope": "total", "status": "confirmed", "as_of": "2026-12-01"},
            {"id": "2", "source_id": "s2", "source_ref": "表2", "target_id": "t1", "model": "M",
             "period": "2026-12", "granularity": "month", "metric": "custom_prod", "quantity": 600,
             "location": "", "batch": "", "scope": "total", "status": "confirmed", "as_of": "2026-12-15"},
        ]
        result = reconcile(records, labels, FORMULAS, as_of="2026-12-20", time_slices=True)
        group = result["groups"][0]
        self.assertEqual(group["values"]["custom_prod"], 600)
        self.assertFalse(group["conflicts"])

    def test_model_rename_propagates_to_demand_committee_and_reconcile(self):
        f, store = self.f, self.store
        key_old = demand.model_key("享界", "S9 2026款")
        store.db.execute("INSERT INTO demand_plans VALUES (?,?,?,?,?,?,?,?)",
                         (key_old, "享界", "S9 2026款", f.target, 180, 1, "导入人", "2026-11-09 12:00:00"))
        f.now = datetime(2026, 11, 9, 12, 5, tzinfo=TZ)
        did = f.dated("2026-11-09", [], scope="models", models=[f.s9], end_month=f.target)["committee"]["id"]
        service = Reconciliation(store, f.root)
        service.detail("workspace")
        old_target = next(t for t in service.detail("workspace")["targets"] if t["label"] == "享界 S9 2026款")
        store.db.execute("INSERT INTO reconcile_sources VALUES ('src1','workspace','测试','text','2026-11-09 12:00:00','2026-11-09','测试',NULL,'fp1','',NULL,NULL)")
        rec = {"id": "rec1", "source_id": "src1", "source_ref": "原文", "original_text": "",
               "target_id": old_target["id"], "model": "享界 S9 2026款", "period": f.target,
               "granularity": "month", "metric": "supply_plan", "quantity": 90,
               "location": "", "batch": "", "scope": "total", "status": "confirmed"}
        store.db.execute("INSERT INTO reconcile_records VALUES ('rec1','workspace','src1','fp1',?)", (json.dumps(rec, ensure_ascii=False),))

        rev = store.db.execute("SELECT revision FROM product_catalog WHERE id='s9'").fetchone()[0]
        store.save_products({"owner": "管理员", "changes": [
            {"id": "s9", "revision": rev, "brand": "享界", "model": "S9 Pro 2026款", "version": "Max", "active": True}
        ]}, can_manage_models=True)
        # Demand plan migrated.
        migrated = store.db.execute("SELECT brand, model, quantity FROM demand_plans WHERE month=?", (f.target,)).fetchall()
        self.assertEqual([(r["brand"], r["model"], r["quantity"]) for r in migrated], [("享界", "S9 Pro 2026款", 180)])
        # Committee state maps renamed model to current_model_key.
        amounts = store.state()["committee"]["amounts"]
        s9_entry = next(a for a in amounts if a["model_key"] == f.s9 and a["month"] == f.target)
        self.assertEqual(s9_entry.get("current_model_key"), "享界|S9 Pro 2026款")
        # Reconcile record remapped to new target_id.
        new_target = next(t for t in service.detail("workspace")["targets"] if t["label"] == "享界 S9 Pro 2026款")
        stored_rec = json.loads(store.db.execute("SELECT payload FROM reconcile_records WHERE id='rec1'").fetchone()[0])
        self.assertEqual(stored_rec["target_id"], new_target["id"])
        # Correction on renamed model updates live plans cleanly (not identity_skipped).
        preview = corrections.preview(store, "committee", did, "管理员", admin=True)
        res = corrections.save(store, {
            "kind": "committee", "id": did, "action": "edit", "reason": "改名后核对",
            "base_revision": preview["base_revision"],
            "changes": [{"index": 0, "sop": 99}],
        }, "管理员", admin=True)
        self.assertEqual(res["identity_skipped"], 0)
        self.assertEqual(res["live_count"], 1)
        sales = store.read_sales()
        s9_total_ids = {p["id"] for p in sales["products"]
                        if p["brand"] == "享界" and p["model"] == "S9 Pro 2026款" and p.get("plan_level") == "model"}
        total_plan = [p["sop"] for p in store.view_plans(sales) if p["product_id"] in s9_total_ids and p["month"] == f.target]
        self.assertEqual(total_plan, [99])

    def test_observation_history_invalidates_on_weekly_overwrite(self):
        f, store = self.f, self.store
        f.now = datetime(2026, 11, 20, 16, 0, tzinfo=TZ)
        service = Reconciliation(store, f.root)
        service.ensure_weekly()
        first = service.observation_history("s9", "", f.target, "sop_plan")["observations"]
        self.assertEqual(first[0]["quantity"], 75)
        f.now = datetime(2026, 11, 20, 16, 30, tzinfo=TZ)
        store.save_grid_batch(f.body(changes=[f.edit("s9", 210)]))
        service.ensure_weekly()
        updated = service.observation_history("s9", "", f.target, "sop_plan")["observations"]
        self.assertEqual(updated[0]["quantity"], 210)

    def test_month_end_weekend_weekly_report_keeps_both_months_openings(self):
        f, store = self.f, self.store
        f.now = datetime(2027, 4, 30, 23, 0, tzinfo=TZ)
        store.ensure_daily_snapshots()
        store.save_grid_batch(f.body(changes=[f.edit("s9", 111, "2027-04"), f.edit("s9", 222, "2027-05")]))
        f.now = datetime(2027, 5, 1, 10, 0, tzinfo=TZ)
        store.ensure_daily_snapshots()
        service = Reconciliation(store, f.root)
        service.ensure_weekly()
        weekly = service.weekly("latest")
        self.assertEqual(weekly["week_of"], "2027-04-30")
        self.assertIn("2027-05", weekly["months"])
        may_s9 = next((g for g in weekly["result"]["groups"] if g["period"] == "2027-05" and "S9" in g["model"]), None)
        self.assertIsNotNone(may_s9)
        self.assertNotEqual(may_s9["opening"].get("reason"), "缺少月初快照")


if __name__ == "__main__":
    unittest.main()
