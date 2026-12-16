"""Authorize verified gateway identities for model administration."""

import base64
import re


_ACCOUNT = r"[A-Za-z0-9][A-Za-z0-9_.+-]*"
_REALM = r"[A-Za-z0-9][A-Za-z0-9_.-]*"


def _employee_id(login):
    if not isinstance(login, str) or len(login) > 100:
        return None
    match = re.fullmatch(rf"(?:{_REALM}\\(?P<sam>{_ACCOUNT})|(?P<upn>{_ACCOUNT})@{_REALM}|(?P<bare>{_ACCOUNT}))", login)
    return next(value.lower() for value in match.groups() if value) if match else None


def can_manage_models(headers, frame_account):
    """Require a portal grant and matching identities after gateway authentication."""
    if headers.get_all("X-SOP-Admin", []) != ["1"]:
        return False
    employee = _employee_id(frame_account)
    if not employee:
        return False
    values = headers.get_all("X-SOP-User", [])
    if len(values) != 1 or len(values[0]) > 550:
        return False
    principal = values[0]
    if principal.startswith("b64:"):
        try:
            principal = base64.b64decode(principal[4:], validate=True).decode("utf-8")
        except ValueError:
            return False
    return _employee_id(principal) == employee
