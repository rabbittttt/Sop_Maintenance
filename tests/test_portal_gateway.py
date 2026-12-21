"""Gateway transport tests use isolated data and never touch a production workbook."""
import base64
from contextlib import contextmanager
from email.message import Message
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote, urljoin

from server import make_handler
from sop.gateway import GatewayConfig, GatewayError, canonical_origin
from sop.store import ValidationError


KEY = "x" * 48
PRINCIPAL = "portal-alice"
ORIGIN = "https://data.example.test"


class StoreStub:
    def __init__(self):
        self.saved = []

    def save_plans(self, body):
        self.saved.append(body)
        return {"ok": True}

    def list_products(self):
        return {"items": []}


class RefreshStub:
    def status(self):
        return {"status": "watching"}


class RoundtripStub:
    def __init__(self):
        self.actors = []

    def import_content(self, content, choice=None, *, actor=None, can_manage_models=False):
        self.actors.append(actor)
        return {"ok": True}


@contextmanager
def running(*, writes=False, gateway_mode=True, console_user=None, web_root=None):
    with tempfile.TemporaryDirectory() as temporary:
        root = web_root or Path(temporary)
        (root / "index.html").write_text("<h1>isolated SOP</h1>", encoding="utf-8")
        store, roundtrip = StoreStub(), RoundtripStub()
        server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        cfg = GatewayConfig("/sop", ORIGIN, KEY, writes) if gateway_mode else None
        server.RequestHandlerClass = make_handler(store, root, server.server_port,
            source_refresh=RefreshStub(), plan_roundtrip=roundtrip, gateway=cfg, console_user=console_user)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        thread.start()
        try:
            yield server, store, roundtrip
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()


def frame_headers(account=PRINCIPAL):
    if account is None:
        return {"Sop-Frame-Identity": None}
    identity = {"account": account, "roleCode": "0", "roleName": "计划员"}
    return {"Sop-Frame-Identity": quote(json.dumps(identity, ensure_ascii=False))}


def request(server, path="/sop/", *, method="GET", body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    request_headers = {"X-SOP-Proxy-Key": KEY}
    if path.startswith("/sop/"):
        request_headers.update(frame_headers())
    if method == "POST":
        request_headers.update({"Content-Type": "application/json", "Origin": ORIGIN})
    if headers:
        for key, value in headers.items():
            if value is None:
                request_headers.pop(key, None)
            else:
                request_headers[key] = value
    connection.request(method, path, json.dumps(body if body is not None else {}) if method == "POST" else None,
                       request_headers)
    response = connection.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    connection.close()
    return result


class GatewayHTTPTest(unittest.TestCase):
    def test_verified_short_account_requires_live_portal_grant(self):
        with tempfile.TemporaryDirectory() as directory, running(writes=True) as (server, store, _):
            store.db_path = Path(directory) / "sop.sqlite3"
            (store.db_path.parent / "model_admins.json").write_text('["staff001"]', encoding="utf-8")
            headers = {**frame_headers("staff001"), "X-SOP-User": "staff001"}
            for role in (None, "0"):
                _, _, body = request(server, "/sop/api/session", headers={**headers, "X-SOP-Admin": role})
                self.assertFalse(json.loads(body)["canManageModels"])
            headers["X-SOP-Admin"] = "1"
            status, _, body = request(server, "/sop/api/session", headers=headers)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["canManageModels"])
            for verified in ("staff002", None):
                status, _, body = request(server, "/sop/api/session", headers={**headers, "X-SOP-User": verified})
                self.assertEqual(status, 200)
                session = json.loads(body)
                self.assertFalse(session["canManageModels"])
                self.assertTrue(session["canWrite"])

    def test_assets_ignore_incorrect_windows_mime_associations(self):
        assets = {
            "index.html": "text/html", "styles.css": "text/css", "app.js": "text/javascript",
            "reconcile.mjs": "text/javascript", "sop-icon.png": "image/png", "favicon.ico": "image/x-icon",
            "logo.svg": "image/svg+xml", "languages.json": "application/json", "font.woff2": "font/woff2",
        }
        with tempfile.TemporaryDirectory() as directory, patch("mimetypes.guess_type", return_value=("text/plain", None)):
            root = Path(directory)
            with running(web_root=root) as (server, _, _):
                for name, expected in assets.items():
                    with self.subTest(asset=name):
                        (root / name).write_bytes(b"fixture")
                        code, headers, body = request(server, "/sop/" + name + "?v=1")
                        self.assertEqual((code, body), (200, b"fixture"))
                        self.assertEqual(headers["Content-Type"].split(";")[0], expected)
                        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_reload_reads_current_frontend_files_in_running_portal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with running(web_root=root) as (server, _, _):
                for filename in ("index.html", "styles.css", "app.js", "reconcile.mjs"):
                    route = "/sop/" if filename == "index.html" else "/sop/" + filename
                    for content in (b"first version", b"second version"):
                        (root / filename).write_bytes(content)
                        status, headers, body = request(server, route)
                        self.assertEqual(status, 200)
                        self.assertEqual(headers["Cache-Control"], "no-store")
                        self.assertEqual(body, content)

    def test_rejected_post_drains_a_delayed_small_body_before_returning_403(self):
        with running(writes=True) as (server, store, _):
            # Send the headers ahead of the body: rejecting/closing immediately
            # used to race these unread bytes and reset the response on Windows.
            body = json.dumps({"owner": "forged", "notes": "x" * 4096}).encode()
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            connection.putrequest("POST", "/sop/api/plans")
            for name, value in {"X-SOP-Proxy-Key": KEY, "X-SOP-User": PRINCIPAL,
                                "Origin": "https://untrusted.example", "Content-Type": "application/json",
                                "Content-Length": str(len(body))}.items():
                connection.putheader(name, value)
            connection.endheaders()
            time.sleep(.05)
            connection.send(body)
            response = connection.getresponse()
            self.assertEqual(response.status, 403)
            self.assertIn("error", json.loads(response.read()))
            connection.close()
            self.assertEqual(store.saved, [])

    def test_rejected_post_does_not_wait_indefinitely_for_an_absent_body(self):
        with running(writes=False) as (server, store, _):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            connection.putrequest("POST", "/sop/api/plans")
            for name, value in {"X-SOP-Proxy-Key": KEY, "X-SOP-User": PRINCIPAL, "Origin": ORIGIN,
                                "Content-Type": "application/json", "Content-Length": "64"}.items():
                connection.putheader(name, value)
            start = time.monotonic()
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 403)
            self.assertIn("error", json.loads(response.read()))
            self.assertLess(time.monotonic() - start, 2)
            connection.close()
            self.assertEqual(store.saved, [])

    def test_prefixed_page_can_embed_and_root_cannot_bypass_prefix(self):
        with running() as (server, store, _):
            code, headers, body = request(server)
            self.assertEqual(code, 200)
            self.assertIn(b"isolated SOP", body)
            self.assertNotIn("X-Frame-Options", headers)
            self.assertNotIn("frame-ancestors", headers.get("Content-Security-Policy", ""))
            self.assertEqual(request(server, "/api/products")[0], 404)
            self.assertEqual(request(server, "/sop-other/api/products")[0], 404)
            for method, query in (("GET", ""), ("HEAD", "?view=a%2Fb&month=26-12")):
                code, headers, _ = request(server, "/sop" + query, method=method)
                self.assertEqual(code, 308)
                for prefix in ("", "/outer/hima-apps/session"):
                    self.assertEqual(urljoin(ORIGIN + prefix + "/sop" + query, headers["Location"]),
                                     ORIGIN + prefix + "/sop/" + query)
            code, headers, body = request(server, method="HEAD")
            self.assertEqual(code, 200)
            self.assertEqual(body, b"")

    def test_proxy_secret_and_allowed_host_are_mandatory(self):
        with running() as (server, _, _):
            for headers in ({"X-SOP-Proxy-Key": None}, {"X-SOP-Proxy-Key": "forged"},
                            {"Host": "external.example"}):
                with self.subTest(headers=headers):
                    self.assertEqual(request(server, headers=headers)[0], 403)
            self.assertEqual(request(server, headers={"Host": "data.example.test"})[0], 200)

    def test_iframe_identity_controls_session_and_writes(self):
        account = "计划员023"
        with running(writes=True) as (server, store, imports):
            headers = {**frame_headers(account), "X-SOP-User": "old-windows-account"}
            status, _, data = request(server, "/sop/api/session", headers=headers)
            self.assertEqual(status, 200)
            session = json.loads(data)
            self.assertEqual((session["account"], session["user"], session["roleCode"], session["roleName"]),
                             (account, account, "0", "计划员"))
            self.assertEqual(request(server, "/sop/api/plans", method="POST", headers=headers,
                                     body={"owner": "别人", "changes": []})[0], 200)
            self.assertEqual(store.saved[0]["owner"], account)
            self.assertEqual(request(server, "/sop/api/plans/import-xlsx", method="POST", headers=headers,
                                     body={"filename": "plan.xlsx", "content_base64": "YQ=="})[0], 200)
            self.assertEqual(imports.actors, [account])
            for override in (frame_headers(None), {"X-SOP-Proxy-Key": None},
                             {"Sop-Frame-Identity": quote('{"account":"alice"}')},
                             frame_headers("alice\nexample")):
                invalid = {**headers, **override}
                self.assertEqual(request(server, "/sop/api/user-views", headers=invalid)[0], 403)
                self.assertEqual(request(server, "/sop/api/plans", method="POST", headers=invalid)[0], 403)
            self.assertEqual(len(store.saved), 1)

    def test_origin_is_explicit_and_writes_fail_closed(self):
        with running() as (server, store, _):
            code, _, body = request(server, "/sop/api/session")
            self.assertEqual(json.loads(body), {"mode": "gateway", "user": PRINCIPAL, "account": PRINCIPAL,
                                               "roleCode": "0", "roleName": "计划员", "canWrite": False, "canManageModels": False})
            self.assertEqual(request(server, "/sop/api/write-access", method="POST")[0], 403)
            self.assertEqual(request(server, "/sop/api/plans", method="POST", body={"owner": "forged"})[0], 403)
            self.assertEqual(request(server, headers={"Origin": "https://other.example"})[0], 403)
            self.assertEqual(store.saved, [])
        with running(writes=True) as (server, store, _):
            for origin in (None, "null", "http://data.example.test", ORIGIN + "/", ORIGIN + "@evil.example"):
                self.assertEqual(request(server, "/sop/api/plans", method="POST", headers={"Origin": origin})[0], 403)
            self.assertEqual(request(server, "/sop/api/write-access", method="POST")[0], 200)
            self.assertEqual(store.saved, [])

    def test_department_members_share_writes_and_keep_distinct_audit_owners(self):
        with running(writes=True) as (server, store, _):
            for principal in ("EXAMPLE\\alice", "EXAMPLE\\bob"):
                headers = frame_headers(principal)
                code, _, body = request(server, "/sop/api/session", headers=headers)
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)["canWrite"])
                self.assertEqual(request(server, "/sop/api/write-access", method="POST", headers=headers)[0], 200)
                self.assertEqual(request(server, "/sop/api/plans", method="POST", body={"owner": "forged", "changes": []}, headers=headers)[0], 200)
            self.assertEqual([row["owner"] for row in store.saved], ["EXAMPLE\\alice", "EXAMPLE\\bob"])

    def test_owner_is_server_attributed_and_audited(self):
        with running(writes=True) as (server, store, _):
            payload = {"owner": "forged", "changes": [{"owner": "forged too", "sop": 7}]}
            with self.assertLogs("sop", level="INFO") as messages:
                code, _, _ = request(server, "/sop/api/plans", method="POST", body=payload)
            self.assertEqual(code, 200)
            self.assertEqual(store.saved, [{"owner": PRINCIPAL, "changes": [{"owner": PRINCIPAL, "sop": 7}]}])
            audit = next(line for line in messages.output if "sop_audit" in line)
            self.assertIn("alice", audit)
            self.assertIn('"status": 200', audit)
            self.assertNotIn(KEY, audit)
            self.assertNotIn("forged", audit)

    def test_import_receives_trusted_actor_and_server_open_is_disabled(self):
        with running(writes=True) as (server, _, roundtrip):
            payload = {"filename": "plan.xlsx", "content_base64": base64.b64encode(b"fixture").decode()}
            self.assertEqual(request(server, "/sop/api/plans/import-xlsx", method="POST", body=payload)[0], 200)
            self.assertEqual(roundtrip.actors, [PRINCIPAL])
            self.assertEqual(request(server, "/sop/api/plan-workbook/open", method="POST")[0], 404)

    def test_import_actor_reaches_committed_plan_audit_rows(self):
        from tests.test_roundtrip import RoundtripTest
        fixture = RoundtripTest()
        fixture.setUp()
        try:
            fixture.save("a", "2026-10", 4)
            fixture.export()
            fixture.change("a", "2026-10", 9)
            result = fixture.service.import_content(fixture.path.read_bytes(), actor=PRINCIPAL)
            self.assertTrue(result["ok"])
            self.assertEqual(fixture.value(field="owner"), PRINCIPAL)
            self.assertEqual(fixture.store.db.execute("SELECT owner FROM events ORDER BY id DESC LIMIT 1").fetchone()[0], PRINCIPAL)
        finally:
            fixture.tearDown()

    def test_unsafe_paths_are_rejected_before_static_lookup(self):
        with running() as (server, _, _):
            for path in ("/sop/../index.html", "/sop/%2e%2e/index.html", "/sop/%252e%252e/index.html",
                         "/sop/%2fapi/products", "/sop/%5capi/products", "/sop//api/products",
                         "/sop/%00", "/sop/index.html:stream"):
                with self.subTest(path=path):
                    self.assertEqual(request(server, path)[0], 400)

    def test_duplicate_headers_are_rejected(self):
        with running(writes=True) as (server, _, _):
            for duplicated in ("Host", "X-SOP-Proxy-Key", "Sop-Frame-Identity", "Origin", "Content-Length"):
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                connection.putrequest("POST", "/sop/api/write-access", skip_host=True)
                values = {"Host": f"127.0.0.1:{server.server_port}", "X-SOP-Proxy-Key": KEY,
                          **frame_headers(), "Origin": ORIGIN, "Content-Length": "0", "Content-Type": "application/json"}
                for name, value in values.items():
                    connection.putheader(name, value)
                    if name == duplicated:
                        connection.putheader(name, value)
                connection.endheaders()
                response = connection.getresponse()
                self.assertIn(response.status, {400, 403})
                response.read()
                connection.close()

    def test_health_does_not_disclose_server_paths_or_pid(self):
        with running() as (server, _, _):
            code, _, body = request(server, "/sop/api/health")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body), {"app_id": "hima-sop", "launch_mode": "gateway"})

    def test_console_behavior_remains_explicit_and_cannot_embed(self):
        with running(gateway_mode=False) as (server, _, _):
            code, headers, body = request(server, "/api/session")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body), {"mode": "console", "user": None, "canWrite": True, "canManageModels": False})
            self.assertNotIn("X-Frame-Options", headers)
            self.assertNotIn("frame-ancestors", headers.get("Content-Security-Policy", ""))
            self.assertEqual(request(server, "/api/session", headers={"Origin": ORIGIN})[0], 403)

    def test_windows_console_uses_the_same_account_for_display_and_writes(self):
        local_user = "DESKTOP\\李晓"
        with running(gateway_mode=False, console_user=local_user) as (server, store, roundtrip):
            code, _, body = request(server, "/api/session")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["user"], local_user)
            headers = {"Origin": f"http://127.0.0.1:{server.server_port}"}
            code, _, _ = request(server, "/api/plans", method="POST", headers=headers,
                                 body={"owner": "old-browser-owner", "changes": []})
            self.assertEqual(code, 200)
            self.assertEqual(store.saved[0]["owner"], local_user)
            code, _, _ = request(server, "/api/plans/import-xlsx", method="POST", headers=headers,
                                 body={"filename": "SOP计划.xlsx", "content_base64": "dGVzdA=="})
            self.assertEqual(code, 200)
            self.assertEqual(roundtrip.actors, [local_user])


class GatewayConfigTest(unittest.TestCase):
    def test_configuration_is_explicit_and_secrets_are_environment_only(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"TEST_SOP_PROXY_KEY": KEY}):
            file = Path(temporary) / "gateway.json"
            raw = {"base_path": "/sop", "public_origin": ORIGIN, "proxy_secret_env": "TEST_SOP_PROXY_KEY"}
            file.write_text(json.dumps(raw), encoding="utf-8")
            config = GatewayConfig.load(file)
            self.assertFalse(config.allow_writes)
            self.assertNotIn(KEY, repr(config))
            self.assertEqual(config.public_origin, ORIGIN)
            for updates in ({"base_path": "/"}, {"base_path": "/sop/"}, {"allow_writes": "false"},
                            {"public_origin": "https://host/path"}, {"public_origin": "https://user:pass@host"},
                            {"proxy_secret_env": "MISSING_SOP_KEY"}, {"proxy_secret": KEY}, {"data_dir": "relative"}):
                file.write_text(json.dumps({**raw, **updates}), encoding="utf-8")
                with self.subTest(updates=updates), self.assertRaises(ValueError):
                    GatewayConfig.load(file)
            self.assertEqual(canonical_origin("HTTPS://DATA.EXAMPLE.TEST:443"), ORIGIN)

    def test_loopback_is_not_enough_without_proxy_authentication(self):
        headers = Message()
        for name, value in {"Host": "data.example.test", "X-SOP-Proxy-Key": KEY, "X-SOP-User": PRINCIPAL}.items():
            headers[name] = value
        config = GatewayConfig("/sop", ORIGIN, KEY)
        with self.assertRaises(GatewayError):
            config.authorize(headers, "192.0.2.10", 8876, "GET")


if __name__ == "__main__":
    unittest.main()
