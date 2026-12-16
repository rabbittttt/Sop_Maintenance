import base64
from email.message import Message
import unittest

from sop.model_admin import can_manage_models


class ModelAdminIdentityTests(unittest.TestCase):
    def setUp(self):
        self.headers = Message()
        self.headers["X-SOP-Admin"] = "1"

    def set_principal(self, login):
        del self.headers["X-SOP-User"]
        self.headers["X-SOP-User"] = "b64:" + base64.b64encode(login.encode()).decode()

    def allowed(self, account="STAFF001"):
        return can_manage_models(self.headers, account)

    def test_verified_employee_id_matches_corporate_login_forms(self):
        for login in (r"COMPANY\Staff001", "staff001@example.test", "STAFF001"):
            with self.subTest(login=login):
                self.set_principal(login)
                self.assertTrue(self.allowed())
                self.assertFalse(self.allowed("staff002"))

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

    def test_missing_duplicate_and_revoked_roles_are_denied(self):
        self.set_principal("staff001")
        for roles in ([], ["0"], ["true"], ["1", "1"], ["1", "0"]):
            with self.subTest(roles=roles):
                del self.headers["X-SOP-Admin"]
                for value in roles:
                    self.headers["X-SOP-Admin"] = value
                self.assertFalse(self.allowed())
