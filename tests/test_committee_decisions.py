"""Scoped committee confirmations freeze the plan saved by each grid batch."""
import copy
import json
import os
import sqlite3
import tempfile
import unittest
from tests import write_rules
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from sop.store import ConflictError, SOPStore, TZ, ValidationError


class CommitteeDecisionsTest(unittest.TestCase):
    target = "2026-12"
    next_target = "2027-01"
    previous = "2026-10"
    current = "2026-11"
    older_r7 = "智界|R7 2026款"
    newer_r7 = "智界|R7 2027款"
    s7 = "智界|S7 2026款"
    s9 = "享界|S9 2026款"
    group = "问界 合并 2026款汇总"
    parent_model = "问界|合并 2026款"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sop-committee-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.rules = self.root / "rules.sqlite3"
        write_rules(self.rules, {self.group: ["问界 A 2026款", "问界 B 2026款"]})
        environment = patch.dict(os.environ, {"SOP_VEHICLE_RULES_DB": str(self.rules)})
        environment.start()
        self.addCleanup(environment.stop)
        self.source = self.root / "sales.json"
        products = [
            ("r7-pro", "智界", "R7", 2026, "Pro"),
            ("r7-max", "智界", "R7", 2026, "Max"),
            ("r7-new", "智界", "R7", 2027, "Max"),
            ("s7", "智界", "S7", 2026, "Max"),
            ("s9", "享界", "S9", 2026, "Max"),
            ("member-a", "问界", "A", 2026, "Max"),
            ("member-b", "问界", "B", 2026, "Max"),
        ]
        self.source.write_text(json.dumps({"meta": {}, "sales": [], "products": [
            {"id": pid, "brand": brand, "model": model, "generation": f"{brand} {model} {year}款", "version": version}
            for pid, brand, model, year, version in products
        ]}, ensure_ascii=False), encoding="utf-8")
        self.now = datetime(2026, 11, 9, 12, tzinfo=TZ)
        self.db_path = self.root / "test.sqlite3"
        self.store = SOPStore(self.db_path, self.source, lambda: self.now)
        self.addCleanup(lambda: self.store.close())
        quantities = [("r7-pro", self.target, 80), ("r7-max", self.target, 20),
                      ("r7-new", self.target, 40), ("s7", self.target, 0),
                      ("s9", self.target, 75), ("r7-pro", self.next_target, 110),
                      ("member-a", self.target, 12), ("member-b", self.target, 18)]
        self.store.save_plans({"owner": "原维护人", "changes": [
            {"product_id": pid, "month": month, "sop": value, "forecast": None, "revision": 0}
            for pid, month, value in quantities
        ]})

    def body(self, **fields):
        view = self.store.generation_view()
        return {"request_id": str(uuid.uuid4()), "owner": "计委记录人", "generation_mode": view["mode"],
                "generation_rule_signature": view["rule_signature"], "changes": [], "catalog_changes": [],
                "entries": [], **fields}

    def confirm(self, level=1, period=None, scope="all", *, brands=None, models=None,
                start_month=None, end_month=None, **fields):
        committee = {"level": level, "period": period or self.previous, "scope": scope,
                     "start_month": start_month or self.target, "end_month": end_month or self.next_target,
                     "base_revision": self.store.state()["committee"]["base_revision"]}
        if brands is not None:
            committee["brands"] = brands
        if models is not None:
            committee["model_keys"] = models
        return self.body(committee=committee, **fields)

    def edit(self, pid, sop, month=None):
        month = month or self.target
        row = self.store.db.execute("SELECT revision FROM plans WHERE product_id=? AND month=?", (pid, month)).fetchone()
        return {"product_id": pid, "month": month, "sop": sop, "revision": row["revision"] if row else 0}

    def amounts(self):
        return {(row["level"], row["model_key"], row["month"]): row["sop"]
                for row in self.store.state()["committee"]["amounts"]}

    def dated(self, day, changes, **fields):
        body = self.confirm(period=day[:7], changes=changes, **fields)
        body["committee"]["meeting_date"] = day
        return self.store.save_grid_batch(body)

    def daily(self, day):
        snapshot = self.store.db.execute("SELECT id FROM snapshots WHERE business_date=? AND kind IN ('daily','sunday')",
                                         (day,)).fetchone()
        return self.store.get_snapshot(snapshot["id"])

    def daily_plan(self, day, pid="s9", month=None):
        return next((r["sop"] for r in self.daily(day)["plans"]
                     if r["product_id"] == pid and r["month"] == (month or self.target)), None)

    def test_late_decision_only_changes_the_gap_before_the_next_save(self):
        self.now = datetime(2026, 12, 15, 12, tzinfo=TZ)
        manual = self.store.manual_snapshot()
        self.now = datetime(2026, 12, 20, 12, tzinfo=TZ)
        self.store.save_grid_batch(self.body(changes=[self.edit("s9", 500)]))
        self.now = datetime(2026, 12, 25, 12, tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        raw = self.store.db.execute("SELECT payload FROM snapshots WHERE business_date='2026-12-10'").fetchone()[0]
        live = self.store.history("s9", self.target)["items"]
        request = self.confirm(period=self.target, scope="models", models=[self.s9], end_month=self.target,
                               changes=[self.edit("s9", 400)])
        request["committee"]["meeting_date"] = "2026-12-10"
        result = self.store.save_grid_batch(request)
        self.assertEqual(self.saved_plan("s9"), 500)
        self.assertEqual(self.store.history("s9", self.target)["items"], live)
        self.assertEqual(self.amounts()[(1, self.s9, self.target)], 400)
        self.assertEqual(self.store.save_grid_batch(request), result)
        self.assertEqual(result["historical_count"], 1)
        self.assertEqual([self.daily_plan(f"2026-12-{n:02d}") for n in range(9, 22)], [75] + [400]*10 + [500]*2)
        self.assertEqual(self.store.db.execute("SELECT payload FROM snapshots WHERE business_date='2026-12-10'").fetchone()[0], raw)
        self.assertEqual(self.store.get_snapshot(manual["snapshot"]["id"])["plans"], manual["plans"])
        self.assertEqual(self.daily("2026-12-10")["snapshot"]["plan_revision"], result["committee"]["id"])
        self.assertNotIn("plan_revision", self.daily("2026-12-20")["snapshot"])

    def test_effective_order_is_per_model_and_month_and_survives_reopening(self):
        self.now = datetime(2026, 12, 20, 8, tzinfo=TZ)
        self.store.save_grid_batch(self.body(changes=[self.edit("s9", 500)]))
        self.now = datetime(2026, 12, 26, 8, tzinfo=TZ)
        result = self.dated("2026-12-10", [self.edit("s9", 400), self.edit("r7-pro", 101),
                                          self.edit("s9", 201, self.next_target)])
        self.assertEqual((result["saved_count"], result["historical_count"]), (2, 1))
        self.assertEqual((self.saved_plan("s9"), self.saved_plan("r7-pro")), (500, 101))
        self.assertEqual(self.daily_plan("2026-12-20", "s9", self.next_target), 201)
        self.dated("2026-12-15", [self.edit("s9", 0), self.edit("r7-pro", 102)])
        self.dated("2026-12-12", [self.edit("s9", 410), self.edit("r7-pro", 130)])
        self.store.close()
        self.store = SOPStore(self.db_path, self.source, lambda: self.now)
        self.assertEqual((self.saved_plan("s9"), self.saved_plan("r7-pro")), (500, 102))
        days = ("10", "12", "14", "15", "19", "20", "25")
        self.assertEqual([self.daily_plan("2026-12-" + n) for n in days], [400, 410, 410, 0, 0, 500, 500])
        self.assertEqual([self.daily_plan("2026-12-" + n, "r7-pro") for n in days], [101, 130, 130, 102, 102, 102, 102])

    def test_prior_month_cannot_mask_newer_versions_with_a_new_model_total(self):
        self.now = datetime(2026, 12, 5, 12, tzinfo=TZ)
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 120)]))
        self.now = datetime(2026, 12, 8, 12, tzinfo=TZ)
        result = self.dated("2026-11-26", [], scope="models", models=[self.older_r7], entries=[{
            "brand": "智界", "model": "R7 2026款", "plan_level": "model", "client_id": "total",
            "plans": [{"month": self.target, "sop": 300}]}])
        pid = result["entry_ids"]["total"]
        self.assertEqual(result["saved_count"], 0)
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 300)
        self.assertEqual(self.daily_plan("2026-11-26", pid), 300)
        revised = self.daily("2026-11-30")
        self.assertIn(pid, {p["id"] for p in revised["products"]})
        listing = next(s for s in self.store.snapshots()["items"] if s["id"] == revised["snapshot"]["id"])
        self.assertEqual(listing["plan_count"], len(revised["plans"]))
        self.assertIsNone(self.daily_plan("2026-12-05", pid))
        self.assertIsNone(self.store.db.execute("SELECT sop FROM plans WHERE product_id=?", (pid,)).fetchone())

    def test_late_version_uses_its_days_siblings_and_preserves_an_unchanged_confirmation(self):
        self.now = datetime(2026, 12, 18, 12, tzinfo=TZ)
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-max", 90)]))
        self.now = datetime(2026, 12, 20, 12, tzinfo=TZ)
        self.dated("2026-12-20", [], scope="models", models=[self.s9], end_month=self.target)
        self.now = datetime(2026, 12, 25, 12, tzinfo=TZ)
        stale = self.confirm(changes=[self.edit("s9", 222)])
        stale["committee"]["meeting_date"] = "2026-12-10"
        result = self.dated("2026-12-10", [self.edit("s9", 400), self.edit("r7-pro", 100)])
        self.assertEqual(result["historical_count"], 2)
        self.assertEqual((self.saved_plan("s9"), self.saved_plan("r7-pro")), (75, 80))
        self.assertEqual((self.daily_plan("2026-12-19"), self.daily_plan("2026-12-20")), (400, 75))
        self.assertEqual(self.daily_plan("2026-12-17", "r7-pro"), 100)
        self.assertEqual(self.daily_plan("2026-12-18", "r7-pro"), 80)
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 120)
        self.assertEqual(self.amounts()[(1, self.s9, self.target)], 75)
        with self.assertRaises(ConflictError):
            self.store.save_grid_batch(stale)

    def test_dated_edit_keeps_the_original_excel_and_revises_the_affected_export(self):
        import zipfile
        from sop.backup import SnapshotBackup
        from tests.test_snapshot_backup import fixture_writer

        self.now = datetime(2026, 12, 20, 12, tzinfo=TZ)
        self.store.save_grid_batch(self.body(changes=[self.edit("s9", 500)]))
        self.now = datetime(2026, 12, 25, 12, tzinfo=TZ)
        self.store.ensure_daily_snapshots()
        original = self.daily("2026-12-13")["snapshot"]
        backup = SnapshotBackup(self.store, writer=fixture_writer)
        old = Path(backup.ensure(original["id"])["path"])
        contents = old.read_bytes()
        self.dated("2026-12-10", [self.edit("s9", 400)])
        listing = next(s for s in self.store.snapshots()["items"] if s["id"] == original["id"])
        new = Path(backup.ensure(original["id"])["path"])
        self.assertEqual(backup.path_for(listing), new)
        self.assertNotEqual(old, new)
        self.assertEqual(old.read_bytes(), contents)
        with zipfile.ZipFile(new) as archive:
            frozen = json.loads(archive.read("test_payload.json"))
        self.assertEqual(next(r["sop"] for r in frozen["plans"] if r["product_id"] == "s9"), 400)

    def test_backfill_from_original_brand_save_ignores_later_edits(self):
        from sop.committee_backfill import preview, confirm
        from sop.operations import list_operations

        # Same clock, different transactions. One changed cell, several untouched models.
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 81)]))
        source = list_operations(self.store, "plan")["items"][0]["plan_event"]
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 300), self.edit("r7-max", 250)]))
        view = preview(self.store, source)
        self.assertEqual(next(p for p in view["models"] if p["value"] == self.older_r7)["amounts"][self.target], 101)
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 390)]))
        request = self.confirm(3, scope="brands", brands=["智界"], end_month=self.target)["committee"]
        request.update(meeting_date="2026-10-28", meeting_no=2, base_revision=view["base_revision"])
        body = {"event": source, "owner": "伪造", "committee": request}
        before = [tuple(row) for row in self.store.db.execute("SELECT * FROM plans")]
        tagged = confirm(self.store, body, "补标人")["committee"]
        self.assertEqual(tagged["owner"], "补标人")
        self.assertEqual([tuple(row) for row in self.store.db.execute("SELECT * FROM plans")], before)
        self.assertEqual(self.amounts(), {(3,self.older_r7,self.target):101, (3,self.newer_r7,self.target):40,
                                          (3,self.s7,self.target):0})
        item = list_operations(self.store, "plan")["items"][2]
        self.assertEqual(item["decision"]["id"], tagged["id"])
        self.assertEqual(item["owner"], "计委记录人")
        self.assertNotIn("plan_event", item)
        audit = list_operations(self.store, "committee")["items"][0]
        self.assertEqual((audit["owner"],audit["action"]), ("补标人","补标计委决策"))
        with self.assertRaisesRegex(ValidationError, "已有计委标签"):
            confirm(self.store, body, "另一人")
        self.assertEqual(len(self.store.committee_decisions()["items"]),1)

    def test_backfill_uses_original_generation_and_rejects_forged_inputs(self):
        from sop.committee_backfill import preview, confirm
        from sop.operations import list_operations

        event = list_operations(self.store,"plan")["items"][0]["plan_event"]
        self.store.save_grid_batch(self.body(changes=[self.edit("member-a", 90)]))
        write_rules(self.rules,{})
        self.store.read_sales()
        request = self.confirm(2,scope="models",models=[self.parent_model])["committee"]
        request.update(meeting_date="2026-10-28",base_revision=preview(self.store,event)["base_revision"])
        body = {"event":event, "committee":request}
        with self.assertRaises(ConflictError):
            confirm(self.store,{**body,"committee":dict(request,base_revision="other")},"补标人")
        with self.assertRaises(ValidationError):
            confirm(self.store,{**body,"plans":[]},"补标人")
        with self.assertRaises(ValidationError):
            preview(self.store,event-1)
        self.assertFalse(self.store.committee_decisions()["items"])
        confirm(self.store,body,"补标人")
        self.assertEqual(self.amounts(),{(2,self.parent_model,self.target):30,(2,self.parent_model,self.next_target):None})

    def test_backfill_older_save_and_already_tagged_batch(self):
        from sop.committee_backfill import preview
        from sop.operations import list_operations

        self.now = self.now.replace(hour=13)
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro",95)]))
        event = list_operations(self.store,"plan")["items"][0]["plan_event"]
        self.store.db.execute("DELETE FROM plan_save_versions")
        self.now = self.now.replace(hour=14)
        self.store.save_grid_batch(self.confirm(changes=[self.edit("r7-pro",120)]))
        models = preview(self.store,event)["models"]
        self.assertEqual(next(p for p in models if p["value"]==self.older_r7)["amounts"][self.target],115)
        row = list_operations(self.store,"plan")["items"][0]
        self.assertNotIn("plan_event",row)
        self.assertEqual(row["decision"]["level"],1)
        with self.assertRaises(ValidationError):
            preview(self.store,event+1)

    def test_meeting_batches_keep_separate_rounds_and_legacy_rows(self):
        from sop.committee import create_schema

        def record(meeting_no=None, **options):
            request = self.confirm(**options)
            if meeting_no is not None:
                request["committee"]["meeting_no"] = meeting_no
            return self.store.save_grid_batch(request)["committee"]

        first = record(level=3, scope="brands", brands=["智界"])
        # Simulate an existing database before meeting numbers were introduced.
        self.store.db.execute("DROP INDEX committee_batch")
        self.store.db.execute("ALTER TABLE committee_decisions DROP COLUMN meeting_no")
        create_schema(self.store.db)
        another = record(1, level=3, scope="models", models=[self.older_r7],
                         changes=[self.edit("r7-pro", 95)])
        second = record(2, level=3, scope="brands", brands=["智界"])
        other_brand = record(1, level=3, scope="brands", brands=["享界"])
        record(1, level=2)
        record(1, level=3, period=self.current, scope="brands", brands=["智界"])
        batch = self.store.get_committee_decision(first["id"])
        self.assertEqual(batch["decision"]["meeting_no"], 1)
        self.assertEqual(batch["decision"]["brand"], "智界")
        self.assertEqual({r["decision_id"] for r in batch["batch_amounts"]}, {first["id"], another["id"]})
        self.assertEqual([r["sop"] for r in batch["batch_amounts"]
                          if r["model_key"] == self.older_r7 and r["month"] == self.target], [100, 115])
        self.assertEqual(self.store.get_committee_decision(second["id"])["decision"]["meeting_no"], 2)
        other_batch = self.store.get_committee_decision(other_brand["id"])
        self.assertEqual(other_batch["decision"]["brand"], "享界")
        self.assertEqual({r["decision_id"] for r in other_batch["batch_amounts"]}, {other_brand["id"]})
        for invalid in (0, -1, 1.5, True, "2"):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                record(invalid)

    def history(self):
        return self.store.committee_decisions()["items"]

    def test_history_orders_by_revised_decision_date_before_entry_time(self):
        from sop.committee import save_meeting_date

        latest = self.dated("2026-10-20", [], level=1)["committee"]
        same_day = self.dated("2026-10-20", [], level=2)["committee"]
        self.now = self.now.replace(hour=13)
        backfill = self.dated("2026-10-03", [], level=3, scope="brands", brands=["智界"])["committee"]
        undated = self.store.save_grid_batch(self.confirm(period=self.current))["committee"]

        def ids():
            return [item["id"] for item in self.history()]

        self.assertEqual(ids(), [same_day["id"], latest["id"], backfill["id"], undated["id"]])
        save_meeting_date(self.store, {"id": backfill["id"], "date_revision": backfill["date_revision"],
                                       "meeting_date": "2026-10-25", "owner": "更正人"})
        self.assertEqual(ids(), [backfill["id"], same_day["id"], latest["id"], undated["id"]])

    def saved_plan(self, pid):
        return self.store.db.execute("SELECT sop FROM plans WHERE product_id=? AND month=?", (pid, self.target)).fetchone()["sop"]

    def test_matching_carries_only_scoped_confirmations_across_elapsed_sundays(self):
        def weeks(**scope):
            return {r["business_date"]: r for r in self.store.matching(self.target, **scope)["rows"]}

        initial = self.store.save_grid_batch(self.confirm(scope="brands", brands=["智界"]))["committee"]["id"]
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 280)]))
        self.now = datetime(2026, 11, 16, 0, tzinfo=TZ)
        first = weeks(brand="智界")
        self.assertEqual(first["2026-11-08"]["status"], "missing_decision")
        self.assertEqual(first["2026-11-15"]["plan"], 140)
        self.assertEqual(first["2026-11-22"]["status"], "future")
        self.assertIsNone(first["2026-11-22"]["plan"])
        revised = self.store.save_grid_batch(self.confirm(level=2, scope="models", models=[self.older_r7],
                                                          end_month=self.target))["committee"]["id"]
        self.now = datetime(2026, 11, 23, 0, tzinfo=TZ)
        self.store.save_grid_batch(self.confirm(level=3, scope="models", models=[self.older_r7],
                                               start_month=self.next_target, end_month=self.next_target))
        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        rows = weeks(brand="智界")
        self.assertEqual(rows["2026-11-15"]["decision_ids"], [initial])
        for day in ("2026-11-22", "2026-11-29"):
            self.assertEqual((rows[day]["plan"], rows[day]["decision_ids"]), (340, [initial, revised]))
        legacy_scope = weeks(product_id="r7-pro")
        self.assertEqual([legacy_scope[d]["plan"] for d in ("2026-11-15", "2026-11-22")], [100, 300])
        self.assertIsNone(weeks(brand="享界")["2026-11-29"]["plan"])

    def test_annual_matching_uses_each_monthly_scope_before_scoring(self):
        first = self.confirm()
        first["committee"]["meeting_date"] = "2026-08-08"
        self.store.save_grid_batch(first)
        self.store.save_grid_batch(self.confirm(level=2, scope="models", models=[self.older_r7],
                                                changes=[self.edit("r7-pro", 100)]))
        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        quantities = {self.older_r7: 80, self.newer_r7: 70, self.s7: 5, self.s9: 75, self.parent_model: 30}
        self.store.save_receipts({"scope": "model", "owner": "Test", "changes": [
            {"model_key": key, "month": self.target, "quantity": quantity, "revision": 0, "status": "settled"}
            for key, quantity in quantities.items()]})

        report = self.store.annual_matching("2026")
        self.assertEqual(report["months"], [f"2026-{m:02d}" for m in range(1, 13)])
        rows = report["rows"]
        self.assertEqual(rows[-1]["kind"], "total")
        self.assertCountEqual([f'{r["brand"]}|{r["model"]}' for r in rows if r["kind"] == "model"], quantities)
        self.assertCountEqual([r["brand"] for r in rows if r["kind"] == "brand"], ["智界", "享界", "问界"])
        for row in rows:
            with self.subTest(kind=row["kind"], brand=row["brand"], model=row["model"]):
                monthly = self.store.matching(self.target, brand=row["brand"], model=row["model"])
                self.assertEqual(row["scores"][:11], [None] * 11)
                self.assertAlmostEqual(row["scores"][11], monthly["score"])
                self.assertEqual(row["actuals"][11], monthly["actual"])
        # R7 versions share one model score, and brand volumes differ.
        zhijie = next(r for r in rows if r["kind"] == "brand" and r["brand"] == "智界")
        # The second meeting changed R7 only for W2, W1 and W0 (40% combined).
        r7_score = (80 / 100 * .60 + 80 / 120 * .40) * 100
        weighted = r7_score * 80 + (40 / 70 * 100) * 70 + 0 * 5
        self.assertAlmostEqual(zhijie["scores"][11], weighted / 155)
        self.assertAlmostEqual(rows[-1]["annual_score"], (weighted + 100 * (75 + 30)) / 260)
        # A confirmed zero plan against positive receipts has a real zero score.
        self.assertEqual(next(r["scores"][11] for r in rows if r["model"] == "S7 2026款"), 0)
        weeks = {row["business_date"]: row["plans"][11] for row in report["weeks"]}
        self.assertEqual(weeks["2026-08-09"], 245)  # Visible before the 14-week scoring window.
        self.assertEqual(weeks["2026-11-15"], 265)

    def test_annual_matching_cross_year_weeks_respect_scope_and_cutoff(self):
        initial = self.store.save_grid_batch(self.confirm(scope="models", models=[self.older_r7]))["committee"]
        self.now = datetime(2026, 11, 16, tzinfo=TZ)
        revised = self.store.save_grid_batch(self.confirm(level=2, scope="models", models=[self.older_r7],
            changes=[self.edit("r7-pro", 125, self.next_target)]))["committee"]
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 900, self.next_target)]))
        self.now = datetime(2026, 11, 23, tzinfo=TZ)
        report = self.store.annual_matching("2027", brand="智界", model="R7 2026款")
        self.assertEqual([r["kind"] for r in report["rows"]], ["model", "brand", "total"])
        self.assertEqual(report["rows"][-1]["scores"], [None] * 12)
        monthly = self.store.matching(self.next_target, model="R7 2026款")
        self.assertEqual(report["decisions"], monthly["decisions"])
        self.assertEqual(set(report["decisions"]), {str(initial["id"]), str(revised["id"])})
        info = report["decisions"][str(initial["id"])]
        self.assertIsNone(info["meeting_date"])
        self.assertEqual(info["recorded_at"], initial["recorded_at"])
        self.assertEqual(report["weeks"][0]["business_date"], monthly["rows"][0]["business_date"])
        self.assertEqual(report["zero_weeks"][0], monthly["zero_week"])
        weeks = {r["business_date"]: r for r in report["weeks"]}
        self.assertIsNone(weeks["2026-11-08"]["plans"][0])
        self.assertEqual(weeks["2026-11-15"]["plans"], [110] + [None] * 11)
        self.assertEqual(weeks["2026-11-15"]["decision_ids"][0], [initial["id"]])
        self.assertEqual(weeks["2026-11-22"]["plans"][0], 125)
        self.assertEqual(weeks["2026-11-22"]["decision_ids"][0], [revised["id"]])
        self.assertIsNone(weeks["2026-11-29"]["plans"][0])
        # The matrix shows the confirmed subset, but it cannot supply an entire brand's score.
        brand = self.store.annual_matching("2027", brand="智界")
        brand_weeks = {r["business_date"]: r for r in brand["weeks"]}
        for day in ("2026-11-08", "2026-11-15", "2026-11-22", "2026-11-29"):
            self.assertEqual(brand_weeks[day]["plans"][0], weeks[day]["plans"][0])
        self.assertEqual(brand_weeks["2026-11-22"]["confirmed_counts"][0], 1)
        self.assertGreater(brand["model_counts"][0], 1)
        self.assertEqual(self.store.matching(self.next_target, brand="智界")["complete_weeks"], 0)

    def test_year_end_decision_updates_weekly_display_only(self):
        scope = {"brand": "智界", "model": "R7 2026款"}
        self.dated("2026-08-08", [], scope="models", models=[self.older_r7])
        self.now = datetime(2026, 12, 31, 12, tzinfo=TZ)
        revised = self.dated("2026-12-31", [self.edit("r7-pro", 130)], level=2,
                             scope="models", models=[self.older_r7])["committee"]
        weeks = self.store.annual_matching("2026", **scope)["weeks"]
        self.assertEqual(weeks[-1]["business_date"], "2027-01-03")  # Monday 2026-12-28.
        self.assertIsNone(weeks[-1]["plans"][-1])  # The week has not closed yet.
        self.assertEqual(weeks[-2]["plans"][-1], 100)

        self.now = datetime(2027, 1, 4, tzinfo=TZ)
        self.store.save_receipts({"scope": "model", "owner": "Test", "changes": [
            {"model_key": self.older_r7, "month": self.target, "quantity": 100, "revision": 0, "status": "settled"}]})
        report = self.store.annual_matching("2026", **scope)
        self.assertEqual(report["weeks"][-1]["plans"][-1], 150)
        self.assertEqual(report["weeks"][-1]["decision_ids"][-1], [revised["id"]])
        self.assertEqual(report["decisions"][str(revised["id"])]["meeting_date"], "2026-12-31")
        self.assertEqual(report["zero_weeks"][-1], "2026-11-29")
        monthly = self.store.matching(self.target, **scope)
        self.assertEqual([row["plan"] for row in monthly["rows"]], [100] * 14)
        self.assertAlmostEqual(monthly["score"], 100)
        self.assertAlmostEqual(report["rows"][-1]["scores"][-1], monthly["score"])

    def test_weekly_matrix_ends_in_week_containing_december_31(self):
        for year, sunday in (("2023", "2023-12-31"), ("2029", "2030-01-06")):
            with self.subTest(year=year):
                weeks = self.store.annual_matching(year)["weeks"]
                self.assertEqual(weeks[-1]["business_date"], sunday)

    def test_weekly_matrix_sums_known_models_without_relaxing_scoring(self):
        first = self.confirm(scope="models", models=[self.older_r7, self.s7])
        first["committee"]["meeting_date"] = "2026-09-18"
        a = self.store.save_grid_batch(first)["committee"]["id"]
        second = self.confirm(level=2, scope="models", models=[self.s9])
        second["committee"]["meeting_date"] = "2026-10-26"
        b = self.store.save_grid_batch(second)["committee"]["id"]
        self.now = datetime(2026, 12, 24, tzinfo=TZ)

        def weeks(year="2026", **scope):
            report = self.store.annual_matching(year, **scope)
            return {w["business_date"]: w for w in report["weeks"]}

        total = weeks()
        self.assertIsNone(total["2026-09-13"]["plans"][-1])
        self.assertEqual(total["2026-09-20"]["plans"][-1], 100)
        self.assertEqual(total["2026-11-22"]["plans"][-1], 175)
        self.assertEqual(total["2026-11-22"]["confirmed_counts"][-1], 3)
        self.assertEqual(total["2026-11-22"]["decision_ids"][-1], [a, b])
        self.assertEqual(weeks(brand="智界")["2026-11-22"]["plans"][-1], 100)
        self.assertEqual(weeks(brand="智界", model="S7 2026款")["2026-11-22"]["plans"][-1], 0)
        self.assertIsNone(weeks("2027", brand="享界")["2026-11-22"]["plans"][0])
        january = weeks("2027")["2026-11-22"]
        self.assertEqual((january["plans"][0], january["confirmed_counts"][0]), (110, 1))
        self.assertIsNone(weeks("2027")["2026-12-27"]["plans"][0])
        self.assertEqual(self.store.matching(self.target)["complete_weeks"], 0)

    def test_backfilled_october_decision_uses_meeting_sunday_and_keeps_original_record(self):
        from sop.committee import save_meeting_date

        month = "2026-10"
        self.now = datetime(2026, 10, 2, 12, tzinfo=TZ)
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 100, month)]))
        self.now = datetime(2026, 11, 9, 12, tzinfo=TZ)
        request = self.confirm(level=2, scope="models", models=[self.older_r7], start_month=month, end_month=month)
        decision = self.store.save_grid_batch(request)["committee"]
        def weeks():
            return self.store.matching(month, brand="智界", model="R7 2026款")["rows"]
        self.assertTrue(all(row["status"] == "missing_decision" for row in weeks()))
        patch = {"id":decision["id"], "meeting_date":"2026-10-04", "date_revision":0, "owner":"补录人"}
        detail = save_meeting_date(self.store, patch)
        self.assertEqual(detail["decision"]["recorded_at"], decision["recorded_at"])
        self.assertEqual(detail["decision"]["owner"], decision["owner"])
        self.assertEqual(weeks()[-1]["plan"], 100)
        self.assertIsNone(weeks()[-2]["plan"])
        scope = dict(brand="智界", model="R7 2026款")
        for report in (self.store.matching(month, **scope), self.store.annual_matching("2026", **scope)):
            self.assertEqual(report["decisions"][str(decision["id"])], {
                "level": 2, "period": decision["period"], "meeting_no": 1, "brand": "",
                "meeting_date": "2026-10-04", "recorded_at": decision["recorded_at"]})
        self.assertEqual(save_meeting_date(self.store, patch), detail)
        with self.assertRaises(ConflictError):
            save_meeting_date(self.store, {**patch, "meeting_date":"2026-09-27"})
        with self.assertRaises(ValidationError):
            save_meeting_date(self.store, {**patch, "meeting_date":"2026-11-10"})
        older = self.confirm(level=2, scope="models", models=[self.older_r7], start_month=month, end_month=month)
        older["committee"]["meeting_date"] = "2026-09-27"
        other = self.store.save_grid_batch(older)["committee"]
        self.assertEqual(weeks()[-2]["decision_ids"], [other["id"]])
        self.assertEqual(weeks()[-1]["decision_ids"], [decision["id"]])
        updated = save_meeting_date(self.store, {**patch, "meeting_date":"2026-10-05",
                                    "date_revision":detail["decision"]["date_revision"]})
        self.assertEqual(updated["amounts"], detail["amounts"])
        self.assertEqual(weeks()[-1]["decision_ids"], [other["id"]])
        self.assertEqual(set(self.store.matching(month, **scope)["decisions"]), {str(other["id"])})

    def test_annual_receipt_subtotals_include_only_known_models_without_scoring(self):
        self.dated("2026-08-08", [])
        self.now = datetime(2027, 1, 4, tzinfo=TZ)
        self.store.save_receipts({"scope": "model", "owner": "Test", "changes": [
            {"model_key": self.older_r7, "month": self.target, "quantity": 100, "revision": 0},
            {"model_key": self.newer_r7, "month": self.target, "quantity": 40, "revision": 0, "status": "pending"},
            {"model_key": self.s9, "month": self.target, "quantity": 75, "revision": 0},
            {"model_key": self.s7, "month": "2026-11", "quantity": 0, "revision": 0}]})

        report = self.store.annual_matching("2026")
        rows = {(r["kind"], r["brand"]): r for r in report["rows"] if r["kind"] != "model"}
        brand = rows["brand", "智界"]
        total = rows["total", ""]
        # The two versions of R7 2026 share one model receipt.
        self.assertEqual(brand["actuals"][-3:], [None, 0, 140])
        self.assertEqual(brand["partial_actuals"][self.target], {"filled": 2, "total": 3})
        self.assertEqual(total["actuals"][-3:], [None, 0, 215])
        self.assertEqual(total["partial_actuals"][self.target], {"filled": 3, "total": 5})
        self.assertEqual(rows["brand", "享界"]["partial_actuals"], {})
        self.assertIsNone(brand["scores"][-1])
        self.assertIsNone(total["annual_score"])
        self.assertIsNone(self.store.matching(self.target, brand="智界")["actual"])
        filtered = self.store.annual_matching("2026", brand="智界")["rows"][-1]
        self.assertEqual(filtered["actuals"], brand["actuals"])
        self.store.save_receipts({"scope": "model", "owner": "Test", "changes": [
            {"model_key": self.s7, "month": self.target, "quantity": 25, "revision": 0}]})
        updated = self.store.annual_matching("2026", brand="智界")["rows"][-1]
        self.assertEqual(updated["actuals"][-1], 165)
        self.assertNotIn(self.target, updated["partial_actuals"])
        self.assertIsNone(updated["scores"][-1])  # Still pending settlement.

    def test_receipt_batch_without_sources_preserves_legacy_cells_only(self):
        def save(*rows):
            self.store.save_receipts({"scope": "model", "owner": "Test", "changes": list(rows)})

        def cells():
            return {(r["model_key"], r["month"]): r for r in self.store.state()["receipt_actuals"]}

        first = {"model_key": self.older_r7, "month": self.target, "quantity": 15}
        second = {**first, "model_key": self.s9}
        save({**first, "source": "IoC"}, {**second, "source": "SP"})
        before = cells()
        save({**first, "revision": before[self.older_r7, self.target]["revision"], "status": "corrected"},
             {**second, "revision": before[self.s9, self.target]["revision"], "quantity": 0},
             {**first, "month": "2026-10", "batch": "A1"})
        latest = cells()
        self.assertEqual(latest[self.older_r7, self.target]["source"], "IoC")
        self.assertEqual(latest[self.older_r7, self.target]["status"], "settled")
        self.assertEqual(latest[self.s9, self.target]["source"], "SP")
        self.assertEqual(latest[self.s9, self.target]["quantity"], 0)
        self.assertEqual(latest[self.older_r7, "2026-10"]["source"], "")
        self.assertEqual(latest[self.older_r7, "2026-10"]["batch"], "A1")

    def test_receipt_import_and_sop_receipt_share_model_month(self):
        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        model = "R7 2026款"
        def row():
            return next(r for r in self.store.state()["receipt_actuals"]
                        if (r["model_key"], r["month"]) == (self.older_r7, self.target))

        self.assertIsNone(self.store.matching(self.target, model=model)["actual"])
        self.store.save_grid_batch(self.body(historical_receipt_correction="2027-01", entries=[{
            "client_id":"total", "brand":"智界", "model":model, "plan_level":"model",
            "plans":[{"month":self.target,"sop":120}]}]))
        self.assertEqual((row()["quantity"], row()["source"], row()["status"]), (120, "SOP入库", "settled"))
        self.assertEqual(self.store.matching(self.target, model=model)["actual"], 120)
        change = {"model_key":self.older_r7, "month":self.target, "revision":row()["revision"],
                  "quantity":0, "source":"IoC", "status":"settled", "batch":"Dec"}
        another = {**change, "model_key":self.s9, "quantity":17, "revision":0}
        body = {"scope":"model","owner":"Test","changes":[change,another]}
        self.assertEqual(self.store.save_receipts(body)["saved_count"], 2)
        self.assertEqual(row()["quantity"], 0)
        self.assertEqual(self.store.matching(self.target, model=model)["actual"], 0)
        with self.assertRaises(ConflictError):
            self.store.save_receipts({**body, "changes":[{**another,"revision":next(r["revision"] for r in
                self.store.state()["receipt_actuals"] if r["model_key"]==self.s9),"quantity":777},change]})
        self.assertEqual(self.store.matching(self.target, model="S9 2026款")["actual"], 17)

    def test_version_receipt_can_be_corrected_to_original_sop_after_a_concurrent_receipt(self):
        from sop.import_guard import snapshot as import_snapshot
        from sop.reconcile_baseline import capture_baseline

        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        pid = "r7-pro"
        period = self.target
        change = {"product_id": pid, "month": period, "quantity": 0, "status": "settled", "revision": 0}
        preview = import_snapshot(self.store)
        self.store.save_receipts({"owner": "test", "changes": [change]})
        self.assertNotEqual(preview, import_snapshot(self.store))
        state = self.store.state()
        record = next(r for r in state["version_receipt_actuals"] if r["product_id"] == pid)
        self.assertEqual((record["quantity"], record["status"]), (0, "settled"))

        def reconciled():
            return next(r["quantity"] for r in capture_baseline(self.store, period, period)["records"]
                        if r["metric"] == "inbound_actual" and r["target_id"] == pid)

        self.assertEqual(reconciled(), 0)
        restore = {**self.edit(pid, self.saved_plan(pid)), "receipt_revision": 0}
        with self.assertRaises(ConflictError):
            self.store.save_grid_batch(self.body(changes=[restore], historical_receipt_correction="2027-01"))
        restore["receipt_revision"] = record["revision"]
        saved = self.store.save_grid_batch(self.body(changes=[restore], historical_receipt_correction="2027-01"))
        self.assertEqual(saved["saved_count"], 1)
        self.assertEqual(reconciled(), 80)

    def test_model_receipt_change_invalidates_a_virtual_model_correction(self):
        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        self.store.save_receipts({"scope": "model", "owner": "test", "changes": [{
            "model_key": self.older_r7, "month": self.target, "quantity": 45, "revision": 0}]})
        entry = {"client_id": "new", "plan_level": "model", "brand": "智界", "model": "R7 2026款",
                 "plans": [{"month": self.target, "sop": 55, "receipt_revision": 0}]}
        with self.assertRaises(ConflictError):
            self.store.save_grid_batch(self.body(entries=[entry], historical_receipt_correction="2027-01"))
        self.assertEqual(self.store.matching(self.target, model="R7 2026款")["actual"], 45)

    def test_level3_requires_single_brand_and_separates_batches_and_legacy(self):
        from sop.committee import save_meeting_date
        from sop.operations import list_operations

        for invalid in (
            dict(scope="all"),
            dict(scope="brands", brands=["智界", "享界"]),
            dict(scope="models", models=[self.older_r7, self.s9]),
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValidationError, "三级计委"):
                self.store.save_grid_batch(self.confirm(level=3, **invalid))

        zhijie = self.dated("2026-10-08", [], level=3, scope="brands", brands=["智界"])["committee"]
        xiangjie = self.dated("2026-10-09", [], level=3, scope="models", models=[self.s9])["committee"]
        self.assertEqual((zhijie["brand"], xiangjie["brand"]), ("智界", "享界"))
        zhijie_detail = self.store.get_committee_decision(zhijie["id"])
        xiangjie_detail = self.store.get_committee_decision(xiangjie["id"])
        self.assertEqual({r["decision_id"] for r in zhijie_detail["batch_amounts"]}, {zhijie["id"]})
        self.assertEqual({r["decision_id"] for r in xiangjie_detail["batch_amounts"]}, {xiangjie["id"]})

        # Legacy unbranded multi-brand level-3 record stays readable and isolated.
        legacy_id = self.store.db.execute("""INSERT INTO committee_decisions
            (period, level, meeting_no, scope, brands, model_keys, model_count, owner, recorded_at, payload, operation_id)
            VALUES (?, 3, 1, 'all', '[]', '[]', 0, '旧记录人', ?, ?, ?)""",
            ("2026-10", "2026-10-07T10:00:00+08:00", json.dumps({"products": [], "plans": []}), str(uuid.uuid4()))).lastrowid
        legacy = self.store.get_committee_decision(legacy_id)
        self.assertEqual(legacy["decision"]["brand"], "")
        self.assertEqual(legacy["batch_amounts"], [])
        self.assertEqual({r["decision_id"] for r in self.store.get_committee_decision(zhijie["id"])["batch_amounts"]}, {zhijie["id"]})

        # Verify model_aliases uses the 4-part key for level 3 (separate meeting with no duplicate spelling).
        spaced_key = "智界|R7  2026款"
        spaced_req = self.confirm(level=3, period="2026-10", scope="models", models=[self.s7])
        spaced_req["committee"]["meeting_no"] = 2
        spaced_did = self.store.save_grid_batch(spaced_req)["committee"]["id"]
        self.store.db.execute("""INSERT INTO committee_amounts
            (decision_id, model_key, brand, model, month, sop) VALUES (?, ?, '智界', 'R7  2026款', ?, 123)""",
            (spaced_did, spaced_key, self.target))
        aliases = self.store.state()["committee"]["model_aliases"]
        self.assertIn("2026-10|3|2|智界", aliases)
        self.assertEqual(aliases["2026-10|3|2|智界"][spaced_key], self.older_r7)
        self.assertNotIn("2026-10|3|2", aliases)

        # Verify operations feed & matching metadata distinguish level-3 brand.
        ops = {item["decision"]["id"]: item for item in list_operations(self.store, "committee")["items"] if item.get("decision")}
        self.assertEqual((ops[zhijie["id"]]["subject"], ops[zhijie["id"]]["decision"]["brand"]), ("智界三级计委", "智界"))
        self.assertEqual((ops[xiangjie["id"]]["subject"], ops[xiangjie["id"]]["decision"]["brand"]), ("享界三级计委", "享界"))
        self.assertEqual((ops[legacy_id]["subject"], ops[legacy_id]["decision"]["brand"]), ("三级计委", ""))

        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        matching = self.store.matching(self.target, brand="智界")
        self.assertEqual(matching["decisions"][str(zhijie["id"])]["brand"], "智界")
        save_meeting_date(self.store, {"id": zhijie["id"], "date_revision": zhijie["date_revision"],
                                       "meeting_date": "2026-10-08", "owner": "核对人"})

    def test_latest_scope_only_replaces_its_models_across_periods_at_the_same_level(self):
        state = self.store.state()["committee"]
        self.assertEqual(state["current_period"], self.current)
        self.assertEqual(state["amounts"], [])
        first = self.store.save_grid_batch(self.confirm(scope="brands", brands=["智界"]))
        self.assertEqual(first["saved_count"], 0)
        self.assertEqual((first["committee"]["scope"], first["committee"]["brands"]), ("brands", ["智界"]))
        self.assertEqual(first["committee"]["model_count"], 3)
        from sop.operations import list_operations
        event = list_operations(self.store, "committee")["items"][0]
        self.assertEqual((event["subject"], event["owner"]), ("一级计委", "计委记录人"))
        self.assertIn("智界 · 3 个车型", event["detail"])
        self.store.save_grid_batch(self.confirm(level=2, changes=[self.edit("r7-pro", 180)]))
        third = self.store.save_grid_batch(self.confirm(level=3, scope="models", models=[self.older_r7],
            changes=[self.edit("r7-new", 60)]))
        third_xiang = self.store.save_grid_batch(self.confirm(level=3, scope="models", models=[self.s9]))
        self.assertEqual(third["saved_count"], 1)
        self.assertEqual(third["committee"]["brand"], "智界")
        self.assertEqual(third_xiang["committee"]["brand"], "享界")
        self.assertEqual(self.saved_plan("r7-new"), 60)
        self.store.save_grid_batch(self.confirm(scope="models", models=[self.newer_r7], changes=[self.edit("r7-new", 50)]))
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 100)
        self.assertNotIn((1, self.s9, self.target), self.amounts())
        self.store.save_grid_batch(self.confirm(period="2026-09", scope="models", models=[self.older_r7],
                                               changes=[self.edit("r7-pro", 480)]))
        self.store.save_grid_batch(self.confirm(period=self.current, scope="brands", brands=["智界", "享界"],
                                               changes=[self.edit("r7-pro", 680)]))

        amounts = self.amounts()
        for level, model, month, value in (
            (1, self.older_r7, self.target, 700), (1, self.older_r7, self.next_target, 110),
            (1, self.newer_r7, self.target, 50), (1, self.s7, self.target, 0),
            (2, self.older_r7, self.target, 200), (2, self.newer_r7, self.target, 40),
            (2, self.s9, self.target, 75), (3, self.older_r7, self.target, 200), (3, self.s9, self.target, 75),
        ):
            with self.subTest(level=level, model=model, month=month):
                self.assertEqual(amounts[(level, model, month)], value)
        self.assertEqual(amounts[(1, self.s9, self.target)], 75)
        self.assertNotIn((3, self.newer_r7, self.target), amounts)
        self.assertEqual(len(self.history()), 7)
        detail = self.store.get_committee_decision(first["committee"]["id"])
        self.assertEqual(detail["decision"], first["committee"])
        self.assertEqual(detail["decision"]["owner"], "计委记录人")
        self.assertEqual({p["brand"] for p in detail["products"]}, {"智界"})
        self.assertEqual(next(row["sop"] for row in detail["plans"]
                              if (row["product_id"], row["month"]) == ("r7-pro", self.target)), 80)
        self.assertEqual(next(row["sop"] for row in detail["amounts"]
                              if (row["model_key"], row["month"]) == (self.newer_r7, self.target)), 40)

    def test_each_level_uses_latest_applicable_meeting_even_after_a_gap_or_late_entry(self):
        from sop.committee import save_meeting_date

        def meeting(level, day, quantity, number=1):
            body = self.confirm(level=level, period=day[:7], scope="models", models=[self.older_r7],
                                end_month=self.target, changes=[self.edit("r7-pro", quantity)])
            body["committee"].update(meeting_date=day, meeting_no=number)
            return self.store.save_grid_batch(body)["committee"]

        meeting(1, "2026-08-23", 90)
        meeting(2, "2026-10-18", 100)
        latest = meeting(3, "2026-11-02", 110, 2)
        meeting(3, "2026-11-02", 120, 1)
        meeting(3, "2026-09-11", 130)
        # The other version contributes 20. A later import of old material must not win.
        self.assertEqual(self.amounts(), {
            (1, self.older_r7, self.target): 110,
            (2, self.older_r7, self.target): 120,
            (3, self.older_r7, self.target): 130,
        })
        save_meeting_date(self.store, {"id": latest["id"], "owner": "更正人",
                                      "date_revision": latest["date_revision"], "meeting_date": "2026-11-01"})
        self.assertEqual(self.amounts()[(3, self.older_r7, self.target)], 140)

    def test_scoped_blank_masks_a_previous_value_and_zero_total_overrides_versions(self):
        self.store.save_grid_batch(self.confirm(scope="brands", brands=["智界"]))
        confirmed = self.store.save_grid_batch(self.confirm(scope="models", models=[self.older_r7, self.s7],
            changes=[self.edit("s7", None)], entries=[{
                "client_id": "model-total", "brand": "智界", "model": "R7 2026款", "plan_level": "model",
                "plans": [{"month": self.target, "sop": 0}],
            }]))
        model_id = confirmed["entry_ids"]["model-total"]
        self.assertEqual(confirmed["committee"]["model_count"], 2)
        self.assertEqual(self.store.committee_decisions()["filled_model_counts"][confirmed["committee"]["id"]], 1)
        amounts = self.amounts()
        self.assertEqual(amounts[(1, self.older_r7, self.target)], 0)
        self.assertEqual(amounts[(1, self.older_r7, self.next_target)], 110)
        self.assertIsNone(amounts.get((1, self.s7, self.target)))
        self.assertEqual(amounts[(1, self.newer_r7, self.target)], 40)
        self.assertEqual(self.saved_plan("r7-pro"), 80)
        self.store.save_grid_batch(self.confirm(scope="models", models=[self.older_r7],
                                               changes=[self.edit(model_id, None)]))
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 100)

    def test_summary_parent_and_single_generation_have_independent_confirmations(self):
        state = self.store.state()
        parent = next(p for p in state["products"] if p.get("summary_generation") == self.group and not p.get("read_only"))
        child_key = json.dumps(["member", self.group, "问界", "A 2026款"], ensure_ascii=False, separators=(",", ":"))
        first = self.store.save_grid_batch(self.confirm(scope="brands", brands=["问界"]))
        self.assertEqual(self.amounts()[(1, self.parent_model, self.target)], 30)
        self.assertEqual(self.amounts()[(1, child_key, self.target)], 12)
        self.store.save_grid_batch(self.confirm(scope="models", models=[self.parent_model], changes=[self.edit(parent["id"], 70)]))
        child = self.store.save_grid_batch(self.confirm(scope="models", models=[child_key], changes=[self.edit("member-a", 19)]))
        self.assertEqual(self.store.get_committee_decision(child["committee"]["id"])["summary_models"],
                         {self.group: self.parent_model})
        self.assertEqual(self.amounts()[(1, self.parent_model, self.target)], 70)
        self.assertEqual(self.amounts()[(1, child_key, self.target)], 19)
        original = self.store.get_committee_decision(first["committee"]["id"])["amounts"]
        self.assertEqual(next(row["sop"] for row in original
                              if (row["model_key"], row["month"]) == (self.parent_model, self.target)), 30)

    def test_committee_only_save_replays_after_restart_without_reconfirming(self):
        request = self.confirm(scope="models", models=[self.older_r7])
        saved = self.store.save_grid_batch(request)
        self.assertEqual(saved["saved_count"], 0)
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 250)]))
        self.store.close()
        self.store = SOPStore(self.db_path, self.source, lambda: self.now)
        self.assertEqual(self.store.save_grid_batch(copy.deepcopy(request)), saved)
        self.assertEqual(self.history(), [saved["committee"]])
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 100)
        self.assertEqual(self.saved_plan("r7-pro"), 250)
        request["committee"]["level"] = 2
        with self.assertRaises(ValidationError):
            self.store.save_grid_batch(request)
        self.assertEqual(len(self.history()), 1)

    def test_conflicts_and_invalid_scope_do_not_save_other_cells_or_confirmations(self):
        stale = self.confirm(changes=[self.edit("s9", 76)])
        self.store.save_grid_batch(self.body(changes=[self.edit("r7-pro", 81)]))
        with self.assertRaises(ConflictError):
            self.store.save_grid_batch(stale)
        cell_stale = self.confirm(changes=[{**self.edit("s9", 76), "revision": 0}])
        with self.assertRaises(ConflictError):
            self.store.save_grid_batch(cell_stale)
        invalid = self.confirm(scope="brands", brands=["不存在"], changes=[self.edit("s9", 76)])
        with self.assertRaises(ValidationError):
            self.store.save_grid_batch(invalid)
        self.assertEqual(self.saved_plan("s9"), 75)
        self.assertEqual(self.history(), [])
        self.assertEqual(self.amounts(), {})
        for request in (stale, cell_stale, invalid):
            self.assertIsNone(self.store.db.execute("SELECT 1 FROM grid_batch_requests WHERE request_id=?",
                                                   (request["request_id"],)).fetchone())

    def test_partial_month_scope_replaces_only_covered_amounts_and_freezes_only_its_plans(self):
        broad = self.store.save_grid_batch(self.confirm(period="2026-08", scope="brands", brands=["智界"]))
        revised = self.store.save_grid_batch(self.confirm(
            scope="models", models=[self.older_r7, self.s7], end_month=self.target,
            changes=[self.edit("r7-pro", 90), self.edit("r7-pro", 120, self.next_target), self.edit("s7", None)],
        ))
        amounts = self.amounts()
        self.assertEqual(amounts[(1, self.older_r7, self.target)], 110)
        self.assertEqual(amounts[(1, self.older_r7, self.next_target)], 110)
        self.assertEqual(amounts[(1, self.newer_r7, self.target)], 40)
        self.assertIsNone(amounts[(1, self.s7, self.target)])
        self.assertEqual(self.store.db.execute("SELECT sop FROM plans WHERE product_id=? AND month=?",
                                              ("r7-pro", self.next_target)).fetchone()["sop"], 120)
        first, second = broad["committee"], revised["committee"]
        self.assertEqual((first["start_month"], first["end_month"]), (self.target, self.next_target))
        self.assertEqual((second["start_month"], second["end_month"]), (self.target, self.target))
        self.assertEqual(self.history(), [second, first])
        detail = self.store.get_committee_decision(second["id"])
        self.assertEqual(detail["decision"], second)
        self.assertEqual({row["month"] for row in detail["plans"]}, {self.target})
        self.assertEqual({row["month"] for row in detail["amounts"]}, {self.target})

    def test_open_calendar_is_independent_of_the_rolling_view_and_validated_atomically(self):
        months = self.store.state()["committee"]["plan_months"]
        self.assertEqual((months[0], months[-1]), ("2026-01", "2027-12"))
        for bounds in (
            {"start_month": None}, {"end_month": ""}, {"start_month": "2026-1"},
            {"start_month": "2027-02"}, {"start_month": "2025-12"}, {"end_month": "2028-01"},
        ):
            with self.subTest(bounds=bounds):
                request = self.confirm(changes=[self.edit("r7-pro", 90)])
                request["committee"].update(bounds)
                with self.assertRaises(ValidationError):
                    self.store.save_grid_batch(request)
        self.assertEqual(self.saved_plan("r7-pro"), 80)
        self.assertEqual(self.history(), [])
        result = self.store.save_grid_batch(self.confirm(
            level=2, scope="models", models=[self.older_r7], start_month="2027-12", end_month="2027-12",
            changes=[self.edit("r7-pro", 321, "2027-12")],
        ))
        self.assertEqual(result["committee"]["end_month"], "2027-12")
        self.assertEqual(self.amounts(), {(2, self.older_r7, "2027-12"): 321})

    def test_history_preserves_the_months_of_existing_decisions_without_bounds_metadata(self):
        cursor = self.store.db.execute("""INSERT INTO committee_decisions
            (period, level, scope, brands, model_keys, model_count, owner, recorded_at, payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
            self.previous, 1, "models", "[]", json.dumps([self.older_r7]), 1, "旧记录", self.now.isoformat(),
            json.dumps({"products": [], "plans": []})))
        decision_id = cursor.lastrowid
        self.store.db.executemany("""INSERT INTO committee_amounts
            (decision_id, model_key, brand, model, month, sop) VALUES (?, ?, ?, ?, ?, ?)""", [
            (decision_id, self.older_r7, "智界", "R7 2026款", self.target, 95),
            (decision_id, self.older_r7, "智界", "R7 2026款", self.next_target, 105),
        ])
        decision = self.history()[0]
        self.assertEqual((decision["start_month"], decision["end_month"]), (self.target, self.next_target))
        self.assertEqual(self.store.get_committee_decision(decision_id)["decision"], decision)
        self.store.save_grid_batch(self.confirm(scope="models", models=[self.older_r7], end_month=self.target))
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 100)
        self.assertEqual(self.amounts()[(1, self.older_r7, self.next_target)], 105)

    def test_committee_can_confirm_unchanged_amounts_in_a_closed_month(self):
        self.now = datetime(2027, 1, 1, tzinfo=TZ)
        old_plan = self.saved_plan("r7-pro")
        result = self.store.save_grid_batch(self.confirm(
            period=self.target, scope="models", models=[self.older_r7], end_month=self.target,
        ))
        self.assertEqual(result["saved_count"], 0)
        self.assertEqual(self.saved_plan("r7-pro"), old_plan)
        self.assertEqual(self.amounts(), {(1, self.older_r7, self.target): 100})

    def test_receipt_failure_rolls_back_confirmation_and_plan_in_the_same_transaction(self):
        request = self.confirm(changes=[self.edit("r7-pro", 90)])
        self.store.db.execute("""CREATE TEMP TRIGGER reject_committee_receipt BEFORE INSERT ON grid_batch_requests
            BEGIN SELECT RAISE(ABORT, 'simulated receipt failure'); END;""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated receipt failure"):
            self.store.save_grid_batch(request)
        self.assertEqual(self.saved_plan("r7-pro"), 80)
        self.assertEqual(self.history(), [])
        self.assertEqual(self.amounts(), {})
        self.store.db.execute("DROP TRIGGER reject_committee_receipt")
        result = self.store.save_grid_batch(request)
        self.assertEqual(self.saved_plan("r7-pro"), 90)
        self.assertEqual(self.amounts()[(1, self.older_r7, self.target)], 110)
        self.assertEqual(self.history(), [result["committee"]])
