"""Run the SOP dashboard at http://127.0.0.1:8876 using Python 3.10+."""
from __future__ import annotations

import argparse
import base64
import binascii
import gzip
import importlib
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
import signal
import socket
import sys
import threading
import time
import webbrowser
from functools import lru_cache
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from sop.paths import runtime_data_directory, service_log_directory, source_directory
from sop.store import ConflictError, ModelAdminRequired, SOPStore, ValidationError, stamp
from sop.corrections import CorrectionDenied
from sop.lock_progress import LockProgress
from sop.model_admin import can_manage_models
from sop.backup import SnapshotBackup
from sop.snapshot_plans import snapshot_brand_totals, snapshot_receipt_scope
from sop.export import ExportError, MAX_REQUEST_BYTES, PlanExport
from sop.refresh import SalesRefresh
from sop.source_rules import MergeRuleError
from sop.gateway import GatewayConfig, GatewayError, attributed_body, canonical_origin, frame_identity
from sop.order_source import SourceError
from sop.option_mix import OptionMixError, read_option_mix
from sop import user_views, weekly_maintenance

ROOT = Path(__file__).resolve().parent
LOGGER = logging.getLogger("sop")
# Keep browser assets independent of Windows registry file associations.
WEB_MIME_TYPES = {
    ".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript",
    ".json": "application/json", ".wasm": "application/wasm",
    ".ico": "image/x-icon", ".png": "image/png", ".svg": "image/svg+xml",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".woff": "font/woff", ".woff2": "font/woff2",
}
OCR_LANG_PATH = "reconcile_ingest/vendor/tesseract/lang/"
OCR_LANG_FILES = {"eng.traineddata", "chi_sim.traineddata"}


@lru_cache(maxsize=4)
def _ocr_language(web_root, name):
    bundle = web_root / OCR_LANG_PATH / "languages.json"
    if not bundle.is_file():
        return None
    package = json.loads(bundle.read_text(encoding="utf-8"))
    if package.get("encoding") != "gzip+base64":
        raise ValueError("Invalid packaged OCR language encoding")
    return gzip.decompress(base64.b64decode(package["files"][name], validate=True))


class WorkbenchHTTPServer(ThreadingHTTPServer):
    launch_mode = "console"
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # A second Windows console must not bind the same port and start
            # another writer for the same database and maintenance workbook.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def workbench_running(host, port):
    connection = HTTPConnection(host, port, timeout=2)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        health = json.loads(response.read(16384))
        return (response.status == 200 and isinstance(health, dict)
                and health.get("app_id") == "hima-sop"
                and health.get("workspace") == str(ROOT)
                and health.get("launch_mode") == "console")
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def open_workbench(url):
    try:
        if webbrowser.open(url, new=2):
            return
    except (OSError, webbrowser.Error):
        pass
    print(f"未能自动打开浏览器，请手动访问：{url}", flush=True)


def view_revisions(store):
    """Read-only refresh signals, separate from the optimistic checks on plan edits."""
    with store.lock:
        sales, snapshots = store.db.execute("""
            SELECT (SELECT COALESCE(MAX(id),0) FROM sales_versions),
                   (SELECT COALESCE(MAX(id),0) FROM snapshots)
        """).fetchone()
        # Reconciliation can be initialized lazily. Reading status must not create its tables.
        reconcile = (0, 0, 0)
        if store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reconcile_audit'").fetchone():
            reconcile = tuple(store.db.execute("""
                SELECT (SELECT COALESCE(MAX(rowid),0) FROM reconcile_audit),
                       (SELECT COALESCE(MAX(rowid),0) FROM reconcile_weekly_results),
                       (SELECT COALESCE(MAX(id),0) FROM reconcile_weekly_archive)
            """).fetchone())
        return {"sales": sales, "snapshots": snapshots, "reconcile": ":".join(map(str, reconcile))}


def make_handler(store, web_root, port, *, snapshot_backup=None, plan_export=None,
                 source_refresh=None, plan_roundtrip=None, gateway=None, console_user=None, reconciliation=None,
                 local_debug=False):
    plan_export = plan_export or PlanExport()
    debug_models = gateway.local_debug if gateway else local_debug
    frame_origin = os.environ.get("SOP_PARENT_ORIGIN", "")
    if frame_origin:
        frame_origin = canonical_origin(frame_origin)
    roundtrip_lock = threading.Lock()
    reconcile_service_instance = reconciliation
    lock_progress = reconciliation.lock_progress if reconciliation is not None else LockProgress(store)

    def reconcile_service():
        nonlocal reconcile_service_instance
        with store.lock:
            if reconcile_service_instance is None:
                from sop.reconcile import Reconciliation
                reconcile_service_instance = Reconciliation(store, getattr(source_refresh, "root", ROOT))
                reconcile_service_instance.lock_progress = lock_progress
            return reconcile_service_instance

    def roundtrip_service():
        nonlocal plan_roundtrip
        with roundtrip_lock:
            if plan_roundtrip is None:
                from sop.roundtrip import PlanRoundtrip
                plan_roundtrip = PlanRoundtrip(store)
            return plan_roundtrip
    source_refresh = source_refresh or SalesRefresh(store, root=ROOT,
        reader=lambda **kwargs: importlib.import_module("sop.data").refresh(**kwargs))
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if port == 80:
        allowed_hosts.update({"127.0.0.1", "localhost", "[::1]"})

    class Handler(BaseHTTPRequestHandler):
        server_version = "SOPLocal/1.0"
        timeout = 60  # Maximum socket inactivity while receiving a request.

        def send_response(self, code, message=None):
            super().send_response(code, message)
            if gateway and self.command not in {"GET", "HEAD"}:
                # JSON escaping prevents usernames/paths becoming log directives;
                # never log the proxy key, request body, or client-claimed owner.
                LOGGER.info("sop_audit %s", json.dumps({
                    "principal": getattr(self, "actor", None),
                    "method": self.command, "path": self.path.split("?", 1)[0], "status": code,
                }, ensure_ascii=True))

        def log_message(self, format, *args):
            LOGGER.info("%s %s", self.client_address[0], format % args)

        def _headers(self, code, content_type, length):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.end_headers()

        def _json(self, body, status=200):
            if status >= 400:
                self._discard_rejected_body()
            encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self._headers(status, "application/json; charset=utf-8", len(encoded))
            if self.command != "HEAD":
                self.wfile.write(encoded)

        def _reconcile_download(self, name, media_type, content):
            self.send_response(200)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name, safe=""))
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

        def _reconcile_get(self, path, query):
            service = reconcile_service()
            parts = path.removeprefix("/api/reconcile").strip("/").split("/") if path != "/api/reconcile" else []
            if not parts:
                self._json(service.index())
            elif parts == ["weekly", "latest"] and query.get("home") == "1":
                self._json(service.weekly_home())
            elif parts == ["workspace", "observations"]:
                self._json(service.observation_history(query.get("target", ""), query.get("location", ""),
                                                       query.get("period", ""), query.get("metric", "")))
            elif len(parts) >= 2 and parts[0] in {"weekly", "monthly", "manual"}:
                read_report = {"weekly": service.weekly, "monthly": service.monthly, "manual": service.manual}
                report = read_report[parts[0]](parts[1])
                if len(parts) == 2:
                    self._json(report)
                elif report and len(parts) == 3 and parts[2] in {"export", "summary"}:
                    self._reconcile_result_download(report, parts[2])
                elif report and len(parts) in (4, 5) and parts[2] == "sources" and (
                        len(parts) == 4 or parts[4] == "download") and any(s["id"] == parts[3] for s in report["sources"]):
                    if len(parts) == 4:
                        self._json(service.source("workspace", parts[3]))
                    else:
                        self._reconcile_download(*service.source("workspace", parts[3], download=True))
                else:
                    self._json({"error": "对账结果或资料不存在。"}, 404)
            elif parts == ["shared"]:
                self._json(service.shared())
            elif len(parts) == 2 and parts[0] == "shared":
                self._reconcile_download(*service.read_shared(parts[1]))
            elif len(parts) == 1:
                self._json(service.detail(parts[0]))
            elif len(parts) == 2 and parts[1] in {"export", "summary"}:
                detail = service.detail(parts[0], include_baseline=True)
                if parts == ["workspace", "export"]:
                    service.attach_history(detail["result"])
                self._reconcile_result_download(detail, parts[1])
            elif len(parts) in (3, 4) and parts[1] == "sources":
                if len(parts) == 3:
                    self._json(service.source(parts[0], parts[2]))
                elif parts[3] == "download":
                    self._reconcile_download(*service.source(parts[0], parts[2], download=True))
                else:
                    self._json({"error": "接口不存在。"}, 404)
            else:
                self._json({"error": "接口不存在。"}, 404)

        def _reconcile_result_download(self, detail, kind):
            from sop.reconcile_export import summary_bytes, workbook_bytes
            if kind == "export":
                self._reconcile_download("SOP资料对账.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                         workbook_bytes(detail))
            else:
                self._reconcile_download("SOP对账摘要.txt", "text/plain; charset=utf-8", summary_bytes(detail))

        def _reconcile_post(self, path, body):
            service = reconcile_service()
            if path == "/api/reconcile":
                self._json(service.create(body))
                return
            parts = path.removeprefix("/api/reconcile/").split("/")
            if parts == ["manual"]:
                self._json(service.create_manual(body))
                return
            if len(parts) == 3 and parts[0] == "monthly" and parts[2] == "finalize":
                self._json(service.finalize_monthly(parts[1], body))
                return
            if len(parts) == 2:
                round_id, action = parts
                result = None
                if action == "metrics":
                    result = service.update_rules(round_id, body)
                elif action == "baseline":
                    result = service.update_baseline(round_id, body)
                elif action in {"import", "restore"}:
                    result = service.import_sources(round_id, body, restore=action == "restore")
                elif action == "records":
                    result = service.update_records(round_id, body)
                if result is not None:
                    if round_id == "workspace" and action in {"metrics", "import", "restore", "records"}:
                        try:
                            service.ensure_weekly()
                        except Exception:
                            LOGGER.exception("Weekly reconciliation update pending; the worker will retry")
                    self._json(result)
                    return
            self._json({"error": "接口不存在。"}, 404)

        def _discard_rejected_body(self):
            """Keep a small rejected POST from resetting its own HTTP error.

            Closing a Windows socket with unread request bytes can discard the
            403 response via TCP RST. Drain only unambiguous small bodies, with
            a short timeout; never parse or execute the rejected operation.
            """
            if self.command != "POST" or getattr(self, "request_body_consumed", False):
                return
            self.request_body_consumed = True
            self.close_connection = True
            lengths = self.headers.get_all("Content-Length", [])
            if self.headers.get_all("Transfer-Encoding", []) or len(lengths) != 1:
                return
            raw_length = lengths[0]
            if (not raw_length.isascii() or not raw_length.isdigit() or len(raw_length) > 6
                    or not 0 < int(raw_length) <= 64 * 1024):
                return
            previous_timeout = self.connection.gettimeout()
            try:
                self.connection.settimeout(.25)
                self.rfile.read(int(raw_length))
            except (OSError, ValueError):
                # Missing/slow bodies are still denied, without an unbounded wait.
                pass
            finally:
                self.connection.settimeout(previous_timeout)

        def _local_request(self):
            try:
                self.identity = frame_identity(self.headers)
                self.actor = self.identity.get("account") or (None if gateway else console_user)
            except GatewayError as error:
                self._json({"error": str(error)}, error.status)
                return False
            if gateway:
                try:
                    gateway.authorize(self.headers, self.client_address[0], port, self.command)
                    self.application_path = gateway.route(self.path)
                    if self.application_path is None:
                        if self.command not in {"GET", "HEAD"}:
                            raise GatewayError("应用路径不存在。", 404)
                        self.send_response(308)
                        # Preserve any outer gateway prefix stripped by the portal.
                        target = gateway.base_path.rsplit("/", 1)[-1] + "/"
                        query = urlparse(self.path).query
                        self.send_header("Location", target + ("?" + query if query else ""))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return False
                    needs_account = self.application_path.startswith("/api/") and self.application_path not in {"/api/health", "/api/session"}
                    if (needs_account or self.command == "POST") and not self.actor:
                        raise GatewayError("尚未收到门户账号。")
                    if self.command == "POST" and not gateway.allow_writes:
                        raise GatewayError("当前服务暂停写入。")
                    return True
                except GatewayError as error:
                    self._json({"error": str(error)}, error.status)
                    return False
            host = self.headers.get("Host", "").lower()
            if host not in allowed_hosts:
                self._json({"error": "仅允许本机访问。"}, 403)
                return False
            origin = self.headers.get("Origin")
            if origin:
                parsed = urlparse(origin)
                if parsed.scheme != "http" or parsed.netloc.lower() != host or parsed.path not in {"", "/"}:
                    self._json({"error": "请求来源不允许。"}, 403)
                    return False
            return True

        def _body(self, max_bytes=8 * 1024 * 1024):
            if self.headers.get_content_type() != "application/json":
                raise ValidationError("请使用 application/json 请求。")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ValidationError("请求长度无效。")
            if length <= 0 or length > max_bytes:
                raise ValidationError(f"请求为空或超过 {max_bytes // (1024 * 1024)} MB。")
            try:
                encoded = self.rfile.read(length)
                self.request_body_consumed = True
                if len(encoded) != length:
                    raise ValidationError("请求内容不完整。")
                value = json.loads(encoded.decode("utf-8"))
            except TimeoutError:
                self.request_body_consumed = True
                self.close_connection = True
                raise GatewayError("读取请求超时。", 408)
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValidationError("JSON 格式无效。")
            if not isinstance(value, dict):
                raise ValidationError("请求内容必须为对象。")
            return value

        def _can_manage_models(self):
            if gateway and (not gateway.allow_writes or not self.actor):
                return False
            if debug_models:
                if gateway and self.headers.get_all("X-SOP-Admin", []) != ["1"]:
                    return False
                listener = ipaddress.ip_address(self.server.server_address[0])
                peer = ipaddress.ip_address(self.client_address[0])
                return listener.is_loopback and peer.is_loopback
            if not gateway:
                return False
            return can_manage_models(self.headers, self.identity.get("account"))

        def _handle_error(self, error):
            if isinstance(error, CorrectionDenied):
                self._json({"code":"correction_forbidden","error":"仅原维护人或管理员可以更正这笔记录。"}, 403)
            elif isinstance(error, ModelAdminRequired):
                self._json({"code": "model_admin_required", "error": str(error)}, 403)
            elif isinstance(error, GatewayError):
                self._json({"error": str(error)}, error.status)
            elif isinstance(error, ConflictError):
                self._json({"error": str(error), "conflicts": error.conflicts,
                            **({"source": error.source} if getattr(error, "source", None) else {})}, 409)
            elif isinstance(error, (ValidationError, MergeRuleError)):
                self._json({"error": str(error)}, 400)
            elif isinstance(error, ExportError):
                self._json({"error": str(error)}, error.status)
            elif isinstance(error, (OptionMixError, SourceError)):
                self._json({"error": str(error)}, 503)
            else:
                LOGGER.exception("Request failed")
                self._json({"error": "操作未完成，原有数据已保留。请查看本地服务日志。"}, 500)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._local_request():
                return
            parsed = urlparse(self.path)
            path = self.application_path if gateway else unquote(parsed.path)
            query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
            try:
                if path == "/api/session":
                    self._json({"mode": "gateway" if gateway else "console",
                                "user": self.actor, "canManageModels": self._can_manage_models(),
                                **self.identity, "canWrite": bool(self.actor and gateway.allow_writes) if gateway else True})
                elif path == "/api/user-views":
                    principal = self.actor
                    if principal:
                        self._json(user_views.get_views(store, principal))
                    else:
                        self._json({"error": "无法确认当前登录账号。"}, 403)
                elif path == "/api/health":
                    health = {"app_id": "hima-sop", "launch_mode": "gateway" if gateway else getattr(self.server, "launch_mode", None)}
                    if not gateway:
                        health.update(workspace=str(ROOT), port=port, pid=os.getpid())
                    self._json(health)
                elif path == "/api/state":
                    # Keep the poll revision tied to the returned values. A save
                    # between these reads must not make stale rows look current.
                    with store.lock:
                        state = store.state()
                        state["plan_metrics"] = reconcile_service().plan_metrics(state)
                        state["plan_metrics_revision"] = reconcile_service().plan_metrics_revision()
                        state["data_revision"] = store.data_revision()
                        state["view_revisions"] = view_revisions(store)
                        state["weekly_maintenance"] = weekly_maintenance.status(store)
                        state["database_directory"] = str(store.db_path.parent)
                    state["source_refresh"] = source_refresh.status()
                    if snapshot_backup:
                        state["snapshot_backup"] = {"last_export_at": snapshot_backup.last_export_at}
                    self._json(state)
                elif path == "/api/lock-trend":
                    from sop.lock_progress_source import trend_periods
                    with store.lock:
                        sheets = store._read_source_sales().get("option_mix_sheets") or {}
                        today = store.clock().date()
                    self._json(trend_periods(sheets, query.get("generation"), today))
                elif path == "/api/order-trend":
                    from sop.order_trend import read_order_trend
                    members_raw = query.get("members", "")
                    members = [m for m in members_raw.split(",") if m.strip()][:20]
                    src_dir = source_directory(getattr(source_refresh, "root", ROOT))
                    self._json(read_order_trend(src_dir, query.get("generation", ""), members))
                elif path == "/api/option-mix":
                    with store.lock:
                        published_sheets = store._read_source_sales().get("option_mix_sheets")
                    if published_sheets is None:
                        self._json({"error": "选配来源等待首次稳定刷新，请稍后重试。"}, 503)
                        return
                    self._json(read_option_mix(published_sheets=published_sheets, basis=query.get("basis", "near28")))
                elif path == "/api/reconcile/lock-progress":
                    self._json(lock_progress.report(query.get("month", "")))
                elif path == "/api/reconcile" or path.startswith("/api/reconcile/"):
                    self._reconcile_get(path, query)
                elif path == "/api/products":
                    self._json(store.list_products())
                elif path == "/api/status":
                    from sop import demand
                    with store.lock:
                        try:
                            generation_view = store.generation_view()
                        except (ValidationError, MergeRuleError) as error:
                            generation_view = {"error": str(error)}
                        now = store.clock()
                        status_payload = {
                            "data_revision": store.data_revision(),
                            "view_revisions": view_revisions(store),
                            "now": stamp(now),
                            "weekly_maintenance": weekly_maintenance.status(store, now),
                            "generation_view": generation_view,
                            "demand_revision": demand.revision(store),
                            "plan_metrics_revision": reconcile_service().plan_metrics_revision(),
                        }
                    status_payload["source_refresh"] = source_refresh.status()
                    if snapshot_backup:
                        status_payload["snapshot_backup"] = {"last_export_at": snapshot_backup.last_export_at}
                    self._json(status_payload)
                elif path == "/api/operations/committee":
                    from sop.committee_backfill import preview
                    self._json(preview(store, query.get("event")))
                elif path == "/api/corrections":
                    from sop.corrections import preview
                    self._json(preview(store, query.get("kind"), query.get("id"), self.actor, self._can_manage_models()))
                elif path == "/api/operations":
                    from sop.operations import list_operations
                    self._json(list_operations(store, query.get("entity"), query.get("cursor")))
                elif path == "/api/history":
                    self._json(store.history(query.get("product_id"), query.get("month"), query.get("entity")))
                elif path == "/api/backups/status" and snapshot_backup:
                    self._json(snapshot_backup.status())
                elif path == "/api/committee-decisions":
                    self._json(store.committee_decisions())
                elif path == "/api/committee-adjustments":
                    from sop.committee_adjustments import adjustment_report
                    self._json(adjustment_report(store))
                elif path.startswith("/api/committee-decisions/"):
                    self._json(store.get_committee_decision(path.removeprefix("/api/committee-decisions/")))
                elif path == "/api/snapshots":
                    self._json(snapshot_backup.snapshot_list() if snapshot_backup else store.snapshots())
                elif path.startswith("/api/snapshots/") and path.endswith("/excel") and snapshot_backup:
                    parts = path.strip("/").split("/")
                    if len(parts) != 4:
                        raise ValidationError("快照下载地址无效。")
                    backup = snapshot_backup.ensure(parts[2])
                    if backup["status"] != "ready":
                        self._json({"error": "快照已保留，Excel 备份暂未生成，请稍后重试。", "excel_backup": backup}, 503)
                        return
                    encoded = Path(backup["path"]).read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", f"attachment; filename=SOP-snapshot-{int(parts[2])}.xlsx")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(encoded)
                elif path.startswith("/api/snapshots/"):
                    snapshot_id = path.rsplit("/", 1)[-1]
                    if query.get("view") == "plans":
                        detail = store.get_snapshot(snapshot_id)
                        self._json({
                            "snapshot": detail["snapshot"], "plans": detail.get("plans", []),
                            "brand_totals": snapshot_brand_totals(detail),
                            "receipt_scope": snapshot_receipt_scope(detail),
                            "meta": {key: detail.get("meta", {}).get(key) for key in
                                     ("months", "data_through", "data_through_label", "sales_available_at_cutoff")},
                            "products": [{key: product.get(key) for key in ("id", "brand", "model", "version")}
                                         for product in detail.get("products", [])],
                        })
                    else:
                        self._json(snapshot_backup.get_snapshot(snapshot_id) if snapshot_backup else store.get_snapshot(snapshot_id))
                elif path == "/api/compare":
                    self._json(store.compare(query.get("left"), query.get("right")))
                elif path == "/api/matching":
                    brand, model = query.get("brand", ""), query.get("model", "")
                    if "year" in query:
                        self._json(store.annual_matching(query["year"], brand, model))
                    else:
                        self._json(store.matching(query.get("month", ""), brand, model,
                                                  query.get("product_id", ""), query.get("zero_week_date", "")))
                elif path.startswith("/api/"):
                    self._json({"error": "接口不存在。"}, 404)
                else:
                    relative = "index.html" if path == "/" else path.lstrip("/")
                    if relative.startswith(OCR_LANG_PATH) and relative.removeprefix(OCR_LANG_PATH) in OCR_LANG_FILES:
                        language = _ocr_language(web_root, relative.removeprefix(OCR_LANG_PATH))
                        if language is not None:
                            self._headers(200, "application/octet-stream", len(language))
                            if self.command != "HEAD":
                                self.wfile.write(language)
                            return
                    target = (web_root / relative).resolve()
                    if not target.is_relative_to(web_root.resolve()) or any(part.startswith(".") for part in Path(relative).parts) or not target.is_file():
                        self._json({"error": "页面不存在。"}, 404)
                        return
                    encoded = target.read_bytes()
                    if frame_origin and target == web_root.resolve() / "index.html":
                        # canonical_origin restricts the value to an ASCII HTTP(S) origin.
                        encoded = encoded.replace(b'name="sop-parent-origin" content=""',
                                                  f'name="sop-parent-origin" content="{frame_origin}"'.encode("ascii"))
                    content_type = (WEB_MIME_TYPES.get(target.suffix.lower()) or
                                    mimetypes.guess_type(target.name)[0] or "application/octet-stream")
                    if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
                        content_type += "; charset=utf-8"
                    self._headers(200, content_type, len(encoded))
                    if self.command != "HEAD":
                        self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as error:
                self._handle_error(error)

        def do_POST(self):
            # This route is outside the public /sop/ prefix. Only the authenticated
            # configuration service can hand off a workbook to the active store.
            if self.path == "/_vehicle-demand":
                try:
                    service = getattr(self.server, "demand_service", None)
                    if not service:
                        raise GatewayError("当前服务不接受要货计划更新。")
                    result = service.handle(self, store, gateway)
                    if result.get("ok") and reconcile_service_instance is not None:
                        try:
                            reconcile_service_instance.ensure_weekly()
                        except Exception:
                            LOGGER.exception("Weekly reconciliation update pending; the worker will retry")
                    self._json(result, 200 if result["ok"] else 409)
                except Exception as error:
                    self._handle_error(error)
                return
            if not self._local_request():
                return
            try:
                path = self.application_path if gateway else urlparse(self.path).path
                if path == "/api/user-views":
                    principal = self.actor
                    if principal:
                        self._json(user_views.update_views(store, principal, self._body(MAX_REQUEST_BYTES)))
                    else:
                        self._json({"error": "无法确认当前登录账号。"}, 403)
                    return
                if path == "/api/demand/import":
                    self._json({"error": "要货计划仅可在车型配置中更新。"}, 403)
                    return
                limit = 17 * 1024 * 1024 if path == "/api/plans/import-xlsx" else MAX_REQUEST_BYTES
                is_reconcile = path == "/api/reconcile" or path.startswith("/api/reconcile/")
                if is_reconcile and path.rsplit("/", 1)[-1] in {"import", "restore"}:
                    from sop.reconcile import MAX_IMPORT_BYTES
                    limit = MAX_IMPORT_BYTES
                body = self._body(limit)
                actor = self.actor
                if actor:
                    body = attributed_body(body, actor)
                    if is_reconcile or path in {"/api/plans", "/api/plans/batch-edit", "/api/products", "/api/receipts", "/api/shipments"}:
                        body["owner"] = actor
                if is_reconcile:
                    self._reconcile_post(path, body)
                    return
                elif path == "/api/write-access":
                    self._json({"canWrite": True})
                    return
                elif path == "/api/demand/export":
                    from sop import demand
                    encoded, filename = demand.export_content(store, body)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", f"attachment; filename=demand-plan.xlsx; filename*=UTF-8''{quote(filename, safe='')}")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                elif path == "/api/minutes/export":
                    from sop.minutes_export import export_minutes
                    encoded, filename, media_type = export_minutes(body)
                    ext = "pptx" if filename.endswith(".pptx") else "docx"
                    self.send_response(200)
                    self.send_header("Content-Type", media_type)
                    self.send_header("Content-Disposition", f"attachment; filename=committee-minutes.{ext}; filename*=UTF-8''{quote(filename, safe='')}")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                elif path == "/api/plans/export-xlsx":
                    if "row_product_ids" not in body:
                        raise ValidationError("当前页面的导出格式较旧，请按Ctrl+F5刷新看板后重试。无需勾选或填写版本明细。")
                    service = roundtrip_service()
                    body, context = service.prepare(body)
                    with plan_export.generate(body, roundtrip=context) as exported:
                        try:
                            service.register(exported.path, context)
                        except ValidationError as error:
                            raise ExportError("生成的计划表未通过回导校验，请更新并重启工作台后重试。") from error
                        encoded = exported.path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", f"attachment; filename=SOP-plan-export.xlsx; filename*=UTF-8''{quote(exported.filename, safe='')}")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                elif path == "/api/plans/import-xlsx":
                    if not {"filename", "content_base64"}.issubset(body) or set(body) - {"filename", "content_base64", "choice", "confirmation_token", "receipt_token", "skip_history"}:
                        raise ValidationError("请选择从本看板导出的 Excel 文件。")
                    filename, content = body["filename"], body["content_base64"]
                    if not isinstance(filename, str) or len(filename) > 255 or not filename.lower().endswith(".xlsx"):
                        raise ValidationError("仅支持 .xlsx 格式的计划表。")
                    if not isinstance(content, str) or len(content) > 16 * 1024 * 1024:
                        raise ValidationError("Excel 文件不能超过 12 MB。")
                    if body.get("choice") not in (None, "db", "workbook"):
                        raise ValidationError("请选择保留网页计划或使用表格计划。")
                    try:
                        decoded = base64.b64decode(content, validate=True)
                    except (ValueError, binascii.Error):
                        raise ValidationError("Excel 文件内容无效，请重新选择文件。")
                    if not decoded or len(decoded) > 12 * 1024 * 1024:
                        raise ValidationError("Excel 文件为空或超过 12 MB。")
                    result = roundtrip_service().import_content(decoded, choice=body.get("choice"),
                        can_manage_models=self._can_manage_models(),
                        **({"skip_history": body["skip_history"]} if "skip_history" in body else {}),
                        **({"receipt_token": body["receipt_token"]} if "receipt_token" in body else {}),
                        **({"confirmation_token": body["confirmation_token"]} if "confirmation_token" in body else {}),
                        **({"actor": actor} if actor else {}))
                    if not result.get("ok", False):
                        self._json(result, 409 if result.get("status") in {"conflict", "confirm_receipts"} else 400)
                        return
                elif path == "/api/plans":
                    result = store.save_plans(body)
                elif path == "/api/plans/batch-edit":
                    result = store.save_grid_batch(body, can_manage_models=self._can_manage_models())
                elif path == "/api/operations/committee":
                    from sop.committee_backfill import confirm
                    result = confirm(store, body, actor or body.get("owner"))
                elif path == "/api/corrections":
                    from sop.corrections import save
                    result = save(store, body, actor or ("本地调试" if local_debug else None), self._can_manage_models())
                elif path == "/api/weekly-maintenance/keep":
                    result = weekly_maintenance.keep(store, body, actor or body.get("owner"))
                elif path == "/api/history-entries":
                    from sop.history_entry import save
                    result = save(store, body, actor or ("本地调试" if local_debug else None),
                                  admin=self._can_manage_models())
                elif path == "/api/committee-decisions/meeting-date":
                    from sop.committee import save_meeting_date
                    result = save_meeting_date(store, {**body, "owner": actor or body.get("owner")})
                elif path == "/api/committee-decisions/delete":
                    from sop.committee_delete import delete_decision
                    result = delete_decision(store, body, actor or ("本地调试" if local_debug else None),
                                             admin=self._can_manage_models())
                elif path == "/api/products":
                    result = store.save_products(body, can_manage_models=self._can_manage_models())
                elif path in {"/api/receipts", "/api/shipments"}:
                    result = store.save_receipts(body)
                elif path == "/api/settings":
                    if body.get("generation_mode") == "detail":
                        # An old browser tab must not switch every new client
                        # back to the retired flat presentation.
                        self._json({"error": "车型已统一按汇总代际展示，请刷新页面并使用车型行的展开功能。"}, 409)
                        return
                    result = store.update_settings(body)
                elif path == "/api/snapshots":
                    result = store.manual_snapshot(body.get("label", ""))
                    result["brand_totals"] = snapshot_brand_totals(result)
                    result["receipt_scope"] = snapshot_receipt_scope(result)
                    if snapshot_backup:
                        result["excel_backup"] = snapshot_backup.ensure(result["snapshot"]["id"])
                elif path == "/api/refresh":
                    result = source_refresh.poll(force=True)
                else:
                    self._json({"error": "接口不存在。"}, 404)
                    return
                if reconcile_service_instance is not None and path in {
                        "/api/weekly-maintenance/keep", "/api/plans", "/api/plans/batch-edit",
                        "/api/plans/import-xlsx", "/api/corrections", "/api/receipts", "/api/shipments",
                        "/api/products", "/api/refresh",
                        "/api/operations/committee", "/api/history-entries", "/api/committee-decisions/delete",
                        "/api/committee-decisions/meeting-date"}:
                    # The plan is already committed. Reporting failures must not replay a user's save.
                    try:
                        reconcile_service_instance.ensure_weekly()
                    except Exception:
                        LOGGER.exception("Weekly reconciliation update pending; the worker will retry")
                        result["weekly_pending"] = True
                self._json(result)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as error:
                self._handle_error(error)

    return Handler


def runtime_options(argv=None):
    parser = argparse.ArgumentParser(description="SOP管理：保持窗口运行，关闭窗口即停止")
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "localhost"])
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--web-dir", type=Path, default=ROOT / "web")
    parser.add_argument("--plan-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--open-browser", action="store_true", help="就绪后自动打开工作台网页")
    parser.add_argument("--local-debug", action="store_true", help="本机独立调试时启用车型管理")
    parser.add_argument("--gateway-config", type=Path, help="IIS代理配置，显式启用子路径和可信身份模式")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须为 1 至 65535。")
    gateway = None
    if args.gateway_config:
        if args.local_debug:
            parser.error("--local-debug 仅用于本机独立调试。")
        try:
            gateway = GatewayConfig.load(args.gateway_config)
            gateway.configure_environment()
            if "data_dir" in gateway.paths:
                args.data_dir = gateway.paths["data_dir"]
            if "plan_file" in gateway.paths:
                args.plan_file = gateway.paths["plan_file"]
            # Validate a moved deployment's rules before creating or changing data.
            rules = importlib.import_module("sop.source_rules").load_merge_rules()
            args.vehicle_rules_db = Path(rules["config_path"])
        except (ValueError, OSError) as error:
            parser.error(f"代理配置无效：{error}")
        if args.open_browser:
            parser.error("代理服务不支持 --open-browser，请通过 IIS 入口访问。")
    if args.data_dir is None:
        args.data_dir = runtime_data_directory(ROOT)
    os.environ["SOP_DATA_DIR"] = str(args.data_dir.resolve())
    return args, gateway


def main():
    args, gateway = runtime_options()
    url = f"http://{args.host}:{args.port}"
    # Bind before touching persistent data, so a busy port cannot start a second writer.
    try:
        server = WorkbenchHTTPServer((args.host, args.port), BaseHTTPRequestHandler)
    except OSError as error:
        if not gateway and workbench_running(args.host, args.port):
            print("工作台已在另一个窗口运行；请保留原窗口，关闭原窗口即可停止。", flush=True)
            if args.open_browser:
                open_workbench(url)
            return 0
        print(f"无法启动工作台：端口 {args.port} 不可用（{error}）。其他服务未受影响。", flush=True)
        return 1

    # Ctrl+C and Ctrl+Break both follow the ordinary foreground shutdown path.
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    stop, workers, store = threading.Event(), [], None
    try:
        args.data_dir.mkdir(parents=True, exist_ok=True)
        log_file = service_log_directory(ROOT) / "service.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_file, maxBytes=10 * 1024 * 1024,
                                           backupCount=3, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                            handlers=[logging.StreamHandler(), file_handler], force=True)
        LOGGER.info("Initializing SOP store and daily snapshots")
        store = SOPStore(args.data_dir / "sop.sqlite3", args.data_dir / "sales.json")
        store.ensure_daily_snapshots()
        source_refresh = SalesRefresh(store, root=ROOT)
        snapshot_backup = SnapshotBackup(store)
        from sop.reconcile import Reconciliation
        reconciliation = Reconciliation(store, ROOT)

        def warm_history():
            # Let the portal's readiness probe and initial state request go first.
            if stop.wait(2):
                return
            try:
                snapshot_backup.status()
            except Exception:
                LOGGER.exception("Could not preload backup status")
            try:
                reconciliation.lock_progress.sync_versions(stop)
            except Exception:
                LOGGER.exception("Could not preload lock history")

        def reconciliation_worker():
            while not stop.is_set():
                started = store.clock()
                for ensure in (reconciliation.ensure_weekly, reconciliation.ensure_monthly):
                    try:
                        ensure()
                    except Exception:
                        LOGGER.exception("Reconciliation task %s failed; will retry", ensure.__name__)
                stop.wait(weekly_maintenance.next_check(started, store.clock()))

        def daily_worker():
            while not stop.wait(8):
                try:
                    store.ensure_daily_snapshots()
                except Exception:
                    LOGGER.exception("Daily snapshot failed; will retry")

        def sales_worker():
            # A cold order cache can take longer to build than the portal waits.
            while not stop.is_set():
                polled = source_refresh.poll()
                if isinstance(polled, dict) and polled.get("status") == "synced":
                    try:
                        reconciliation.ensure_weekly()
                    except Exception:
                        LOGGER.exception("Weekly reconciliation update pending; the worker will retry")
                stop.wait(8)

        def backup_worker():
            while not stop.is_set():
                try:
                    attempted = snapshot_backup.export_pending(limit=1)
                except Exception:
                    LOGGER.exception("Excel snapshot backup failed; will retry")
                    attempted = 0
                stop.wait(1 if attempted else 8)

        for name, target in (("daily-snapshot", daily_worker), ("sales-refresh", sales_worker),
                             ("snapshot-excel-backup", backup_worker),
                             ("scheduled-reconciliation", reconciliation_worker)):
            worker = threading.Thread(target=target, name=name, daemon=True)
            worker.start()
            workers.append(worker)
        if gateway and gateway.allow_writes:
            from sop.vehicle_demand import DemandService
            try:
                server.demand_service = DemandService(args.vehicle_rules_db, args.port)
            except OSError:
                LOGGER.exception("无法登记要货计划服务，请检查车型规则库目录权限。")
        server.launch_mode = "gateway" if gateway else "console"
        server.RequestHandlerClass = make_handler(store, args.web_dir, args.port,
                                                  snapshot_backup=snapshot_backup, source_refresh=source_refresh, gateway=gateway,
                                                  reconciliation=reconciliation, local_debug=args.local_debug)
        print(f"\nSOP管理已就绪：{url}\n保持此窗口打开；关闭窗口或按 Ctrl+C 即停止。\n关闭浏览器页面不会停止工作台。\n", flush=True)
        if args.open_browser:
            threading.Thread(target=open_workbench, args=(url,), name="open-browser", daemon=True).start()
        LOGGER.info("SOP ready on port %s", args.port)
        preload = threading.Thread(target=warm_history, name="history-preload", daemon=True)
        preload.start()
        workers.append(preload)
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    except Exception:
        LOGGER.exception("SOP服务启动或运行失败；请检查数据目录、原始锁单文件、共享规则及运行日志。")
        return 1
    finally:
        stop.set()
        if getattr(server, "demand_service", None):
            try:
                server.demand_service.close()
            except OSError:
                LOGGER.exception("未能清理要货计划服务登记。")
        server.server_close()
        for worker in workers:
            worker.join(timeout=2)
        if store is not None:
            store.close()
        print("SOP管理已停止。", flush=True)
    return 0


if __name__ == "__main__":
    # Redirected service logs must support Chinese on every Windows locale.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
