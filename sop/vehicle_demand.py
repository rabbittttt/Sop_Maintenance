"""Private, loopback-only handoff from vehicle configuration to the running store."""
import base64
import hmac
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from . import demand
from .gateway import GatewayError
from .store import ValidationError


class DemandService:
    def __init__(self, rules_db, port):
        self.port = port
        self.key = secrets.token_bytes(32)
        self.path = Path(rules_db).with_name(".demand-service.json")
        self.registration = json.dumps({"port": port, "key": self.key.hex()})
        handle = tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf-8")
        try:
            with handle:
                handle.write(self.registration)
            os.replace(handle.name, self.path)
        finally:
            Path(handle.name).unlink(missing_ok=True)

    def close(self):
        try:
            if self.path.read_text("utf-8") == self.registration:
                self.path.unlink()
        except FileNotFoundError:
            pass

    def handle(self, request, store, gateway):
        headers = request.headers
        if (not gateway or not gateway.allow_writes or request.client_address[0] != "127.0.0.1"
                or headers.get_all("Host", []) != [f"127.0.0.1:{self.port}"]
                or any(header in headers for header in ("Origin", "Transfer-Encoding", "X-SOP-Proxy-Key"))
                or len(headers.get_all("Content-Length", [])) != 1
                or len(headers.get_all("X-Demand-Signature", [])) != 1):
            raise GatewayError("仅限车型配置服务刷新要货计划。")
        size = headers["Content-Length"]
        if not size.isascii() or not size.isdigit() or len(size) > 8 or not 0 < int(size) <= 17 * 1024 * 1024:
            raise ValidationError("要货计划请求大小无效。")
        raw = request.rfile.read(int(size))
        request.request_body_consumed = True
        signature = headers["X-Demand-Signature"]
        if (not signature.isascii() or len(raw) != int(size)
                or not hmac.compare_digest(signature, hmac.digest(self.key, raw, "sha256").hex())):
            raise GatewayError("要货计划服务凭据已失效，请重新核对。")
        body = json.loads(raw)
        if abs(time.time() - body["timestamp"]) > 90 or not (body["gateway"] or gateway.local_debug):
            raise GatewayError("请从计划工作台的车型配置刷新要货计划。")
        request.actor = body["owner"]
        if body["action"] == "state":
            return demand.editor_state(store)
        if body["action"] == "export":
            snapshot = demand.editor_state(store)
            content, _ = demand.export_content(store, {"months": snapshot["months"],
                                                       "models": snapshot["rows"], "include_inactive": True})
            return {"ok": True, "content": base64.b64encode(content).decode("ascii")}
        try:
            content = base64.b64decode(body["content"], validate=True)
        except ValueError:
            raise ValidationError("Excel 文件内容无效，请重新选择文件。") from None
        if body["action"] == "preview":
            return demand.preview_content(store, content)
        if body["action"] == "confirm":
            return demand.import_content(store, content, base_revision=body["revision"], owner=request.actor)
        raise ValidationError("要货计划操作无效。")
