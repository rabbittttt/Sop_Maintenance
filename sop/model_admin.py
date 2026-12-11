"""Model administration uses the authenticated gateway subject and a private allowlist."""

import base64
import json
from pathlib import Path
import re


ADMIN_FILE = "model_admins.json"
_ACCOUNT = r"[A-Za-z0-9][A-Za-z0-9_.+-]*"
_REALM = r"[A-Za-z0-9][A-Za-z0-9_.-]*"


def _employee_id(login):
    if not isinstance(login, str) or len(login) > 100:
        return None
    match = re.fullmatch(rf"(?:{_REALM}\\(?P<sam>{_ACCOUNT})|(?P<upn>{_ACCOUNT})@{_REALM}|(?P<bare>{_ACCOUNT}))", login)
    return next(value.lower() for value in match.groups() if value) if match else None


def can_manage_models(data_dir, headers, frame_account):
    """Call only after transport authentication and the service write check."""
    employee = _employee_id(frame_account)
    if not employee or data_dir is None:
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
    if _employee_id(principal) != employee:
        return False
    try:
        accounts = json.loads((Path(data_dir) / ADMIN_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(accounts, list) or not all(isinstance(item, str) and re.fullmatch(_ACCOUNT, item) for item in accounts):
        return False
    return employee in {item.lower() for item in accounts}
