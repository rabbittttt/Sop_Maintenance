import base64
from email.message import Message
import json
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sop.model_admin import ADMIN_FILE, can_manage_models


class ModelAdminIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.allowlist = self.directory / ADMIN_FILE
        self.allowlist.write_text(json.dumps(["staff001"]), encoding="utf-8")
        self.headers = Message()

    def set_principal(self, login):
        del self.headers["X-SOP-User"]
        self.headers["X-SOP-User"] = "b64:" + base64.b64encode(login.encode()).decode()

    def allowed(self, account="STAFF001"):
        return can_manage_models(self.directory, self.headers, account)

    def test_verified_employee_id_matches_corporate_login_forms(self):
        for login in (r"COMPANY\Staff001", "staff001@example.test", "STAFF001"):
            with self.subTest(login=login):
                self.set_principal(login)
                self.assertTrue(self.allowed())
                self.assertFalse(self.allowed("staff002"))
        self.allowlist.write_text("[]", encoding="utf-8")
        self.assertFalse(self.allowed())

    def test_plain_employee_number_from_authenticated_proxy(self):
        self.headers["X-SOP-User"] = "staff001"
        self.assertTrue(self.allowed("staff001"))
        self.assertFalse(self.allowed("other"))

    def test_declared_account_alone_or_malformed_identity_cannot_grant_access(self):
        self.assertFalse(self.allowed())
        for login in (r"COMPANY\other", r"A\B\staff001", "staff001@@example", " staff001", "ѕtaff001"):
            with self.subTest(login=login):
                self.set_principal(login)
                self.assertFalse(self.allowed())
        self.set_principal(r"COMPANY\staff001")
        self.headers["X-SOP-User"] = self.headers["X-SOP-User"]
        self.assertFalse(self.allowed())
        del self.headers["X-SOP-User"]
        self.headers["X-SOP-User"] = "b64:%"
        self.assertFalse(self.allowed())

    def test_default_applies_only_to_verified_account_without_local_override(self):
        self.allowlist.unlink()
        self.set_principal(r"COMPANY\staff001")
        with patch("sop.model_admin._DEFAULT_MODEL_ADMIN_DIGEST", sha256(b"staff001").hexdigest()):
            self.assertTrue(self.allowed())
            self.assertFalse(self.allowed("other"))
            self.set_principal("other")
            self.assertFalse(self.allowed())
            self.assertFalse(self.allowed("other"))
            self.set_principal("staff001@example.test")
            for contents in ("[]", '["other"]', "invalid"):
                self.allowlist.write_text(contents, encoding="utf-8")
                self.assertFalse(self.allowed())

    def test_unlisted_account_without_private_file_and_invalid_private_file(self):
        self.set_principal("staff001")
        self.allowlist.unlink()
        self.assertFalse(self.allowed())
        for invalid in ('{"account":"staff001"}', '["staff001",3]', '["*"]', 'invalid'):
            self.allowlist.write_text(invalid, encoding="utf-8")
            self.assertFalse(self.allowed())
