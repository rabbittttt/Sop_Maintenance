"""Publish sales only after the actual source files remain stable for a minute."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

from .paths import PROJECT_ROOT, order_workbook, source_directory, runtime_data_directory
from .order_source import Report
from .order_identity import campaign_path
from .store import ValidationError

LOGGER = logging.getLogger("sop")


SOURCE_FILES = ("鸿蒙智行锁单选配比例分析.xlsx",)


def calculation_revision(root):
    digest = hashlib.sha256()
    for name in ("sop/data.py", "sop/order_source.py", "sop/order_reports.py", "sop/report_lock.py",
                 "sop/order_identity.py", "sop/option_mix.py", "sop/paths.py", "sop/source_rules.py", "requirements.txt"):
        digest.update(hashlib.sha256((root / name).read_bytes()).digest())
    return digest.hexdigest()


def read_sales(*, output_path):
    # Import the calculator and its helpers in a fresh process for every stable batch.
    subprocess.run([sys.executable, "-B", "-m", "sop.data", "--output", str(output_path.resolve())],
                   cwd=PROJECT_ROOT, check=True, stdout=subprocess.DEVNULL)
    return json.loads(output_path.read_text(encoding="utf-8"))


class SalesRefresh:
    def __init__(self, store, *, root=None, reader=None,
                 interval=60, stable_seconds=60, clock=time.monotonic):
        self.store = store
        self.root = Path(root or PROJECT_ROOT)
        self.reader = reader or read_sales
        self.interval, self.stable_seconds, self.clock = interval, stable_seconds, clock
        self.lock = threading.RLock()
        self.observed = self.applied = None
        self.observed_at = None
        self.next_check = 0
        self._status = {"status": "watching", "message": "自动检查原始文件；保存稳定后读取", "last_refresh": None}

    def status(self):
        # Writers replace the whole dict. Page requests never wait for source I/O.
        return dict(self._status)

    def fingerprint(self):
        source = source_directory(self.root)
        paths = [order_workbook(source, name) for name in SOURCE_FILES]
        campaign = campaign_path(source)
        if campaign.is_file() or campaign.suffix.lower() != ".xlsx":
            paths.append(campaign)
            if campaign.suffix.lower() not in (".xlsx", ".json"):
                paths.append(Path(str(campaign) + "-wal"))
        paths.append(runtime_data_directory(self.root) / "source_settings.json")
        result = []
        for path in paths:
            if isinstance(path, Report):
                result.append((str(path.db), path.name, path.report_id, path.revision))
                continue
            try:
                stat = path.stat()
                result.append((str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            except FileNotFoundError:
                result.append((str(path), None, None, None))
        return tuple(result)

    def _snapshot(self):
        return self.fingerprint(), calculation_revision(PROJECT_ROOT)

    def refresh(self, *, expected=None):
        with self.lock:
            before = self._snapshot()
            if expected is not None and before != expected:
                raise ValidationError("来源文件或计算代码正在更新，稍后将自动重试。")
            with self.store.lock:
                self.store.ensure_daily_snapshots()
                pending = self.store.sales_path.with_name(f".sales-{uuid.uuid4().hex}.pending.json")
                previous = self.store.sales_path.read_bytes() if self.store.sales_path.exists() else None
                published = False
                try:
                    candidate = self.reader(output_path=pending)
                    if self._snapshot() != before:
                        raise ValidationError("原始文件正在更新，稍后将自动重试。")
                    self.store.validate_source_data(candidate)
                    os.replace(pending, self.store.sales_path)
                    published = True
                    data = self.store.record_sales()
                except Exception:
                    if published and previous is None:
                        self.store.sales_path.unlink(missing_ok=True)
                    elif published:
                        pending.write_bytes(previous)
                        os.replace(pending, self.store.sales_path)
                    raise
                finally:
                    pending.unlink(missing_ok=True)
                    pending.with_suffix(pending.suffix + ".tmp").unlink(missing_ok=True)
            self.applied = self.observed = before
            self.observed_at = self.clock()
            self._status = {"status": "synced", "message": "原始文件自动读取已开启", "last_refresh": datetime.now(timezone.utc).isoformat()}
            result = {"ok": True, "meta": data.get("meta", {}), "product_count": len(data["products"]), "sales_count": len(data["sales"])}
            return result

    def poll(self, *, force=False):
        with self.lock:
            now = self.clock()
            if not force and now < self.next_check:
                return None
            try:
                current = self._snapshot()
                if current == self.applied:
                    self.observed = current
                    self.observed_at = None
                    self.next_check = now + self.interval
                    if self._status["status"] in {"waiting", "error"}:
                        self._status = {**self._status, "status": "synced", "message": "来源文件没有新修改。"}
                    return {"ok": True, "status": "unchanged", "message": "来源文件没有新修改。"}
                if current != self.observed:
                    self.observed = current
                    self.observed_at = now
                    self.next_check = now + self.stable_seconds
                    self._status = {**self._status, "status": "waiting", "message": "检测到来源文件或计算代码变化，等待稳定1分钟后更新。"}
                    return {"ok": False, "status": "waiting", "message": self._status["message"]}
                if self.observed_at is None or now - self.observed_at < self.stable_seconds:
                    self.next_check = (self.observed_at if self.observed_at is not None else now) + self.stable_seconds
                    return {"ok": False, "status": "waiting", "message": self._status["message"]}
                result = self.refresh(expected=current)
                self.next_check = self.clock() + self.interval
                return {**result, "status": "synced"}
            except Exception as error:
                self._status = {**self._status, "status": "error",
                                "message": "原始文件尚未更新，保留上次数据；将自动重试。" + str(error)}
                self.next_check = self.clock() + self.stable_seconds
                cause = error.__cause__
                if isinstance(cause, sqlite3.Error):
                    LOGGER.warning("Sales refresh deferred: %s [%s] %s", error,
                                   getattr(cause, "sqlite_errorname", type(cause).__name__), cause)
                else:
                    LOGGER.warning("Sales refresh deferred: %s", error)
                if force:
                    raise
                return {"ok": False, "status": "error", "message": self._status["message"]}
