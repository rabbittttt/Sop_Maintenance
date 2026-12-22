"""Read order-preprocess workbooks without changing the shared input directory.

The five applications ship independently. This module has no sibling-project
dependencies. Published reports use op2_current. Legacy files use the cell table.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from .order_reports import catalog, open_source
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile

APP_ID = "sop"
ORDER_FILES = tuple(f"鸿蒙智行{name}.xlsx" for name in (
    "小订选配比例分析", "大定选配比例分析", "锁单选配比例分析", "小订退订分析",
    "选配金统计", "首销期订单节奏", "SKU收敛度报告", "订单7级转化报表",
))
_NAMES = {name.casefold(): name for name in ORDER_FILES}
_NAMES["鸿蒙智行首销订单节奏.xlsx"] = ORDER_FILES[5]
_NAMES.update({key.removeprefix("鸿蒙智行"): value for key, value in _NAMES.items()})


class SourceError(RuntimeError):
    """No usable snapshot. The caller must not replace published data."""


@dataclass(frozen=True)
class Report:
    """A catalog pin. This source never resolves to an intermediate workbook."""
    db: Path
    name: str
    report_id: int
    revision: str
    data_as_of: str
    saved_at: str

    @classmethod
    def from_record(cls, db, record):
        return cls(db, record["file_name"], record["report_id"], record["revision"],
                   record["data_as_of"], record["saved_at"])


@contextmanager
def report_snapshot(reports):
    """Read all selected reports inside one transaction, rejecting a stale selection."""
    try:
        with open_source(reports[0].db) as conn:
            current = catalog(conn) or {}
            for ref in reports:
                if (ref.name not in current or ref.db != reports[0].db
                        or Report.from_record(ref.db, current[ref.name]) != ref):
                    raise SourceError(f"{ref.name} 在读取期间已更新，请重试")
            yield conn, current
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
        raise SourceError(f"订单报表读取失败，请检查已发布版本（{type(exc).__name__}）") from exc


def mode():
    value = os.getenv("ORDER_SOURCE_MODE", "auto").strip().lower() or "auto"
    if value not in ("auto", "sqlite", "excel"):
        raise SourceError("ORDER_SOURCE_MODE 必须是 auto、sqlite 或 excel")
    return value


def database_path(directory):
    base = Path(directory).resolve().parent.parent
    configured = os.getenv("ORDER_PREPROCESS_DB", "").strip()
    if configured:
        return (base / Path(configured).expanduser()).resolve()
    return base / "database" / "order-preprocess" / "order-preprocess.sqlite3"


def family(name):
    return _NAMES.get(re.sub(r"_[0-9]{4}(?:-[0-9]{4})?(?=\.xlsx$)", "", name.casefold()))


def is_order_file(name):
    return family(name) is not None


def missing_names(paths, required=ORDER_FILES):
    """Archives never satisfy a request for a current workbook."""
    found = {_NAMES.get(Path(path).name.casefold()) for path in paths}
    return [key for key in required if key not in found]


def _latest(conn, families):
    result = {}
    for row in conn.execute("""
        SELECT file_name, run_id, file_id, saved_at, sheets, rows, cells
        FROM run_file ORDER BY saved_at DESC, run_id DESC, file_id DESC
    """):
        name = row[0]
        if family(name) in families:
            result.setdefault(name.casefold(), row)
    return result


def _write(conn, record, target):
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    filename, run, parent, saved_at, count, _, _ = record
    key = (run, parent)
    sheets = conn.execute("""
        SELECT sheet_key, name, rows, cols, freeze, state FROM sheet
        WHERE run_id=? AND parent_key=? ORDER BY ordinal
    """, key).fetchall()
    if not sheets or len(sheets) != count:
        raise SourceError(f"{filename} 工作表未写完整，请稍后重试")
    book = Workbook()
    book.remove(book.active)
    nonempty = False
    for skey, name, rows, cols, freeze, state in sheets:
        if not (0 <= rows <= 1048576 and 0 <= cols <= 16384):
            raise SourceError(f"{filename} 工作表尺寸无效")
        sheet = book.create_sheet(name)
        if sheet.title != name or state not in ("visible", "hidden", "veryHidden"):
            raise SourceError(f"{filename} 工作表名称或状态无效")
        sheet.sheet_state = state
        if freeze:
            sheet.freeze_panes = freeze
        args = (*key, skey)
        for r, c, number, fmt, kind, text in conn.execute("""
            SELECT row, col, number, number_format, data_type, text FROM cell
            WHERE run_id=? AND parent_key=? AND sheet_key=? ORDER BY row,col
        """, args):
            if not (1 <= r <= rows and 1 <= c <= cols):
                raise SourceError(f"{filename} 工作表坐标超出范围")
            dest = sheet.cell(r, c)
            if kind == "n" and number is not None:
                if not math.isfinite(number):
                    raise SourceError(f"{filename} 数值无效")
                # Downstream consumers expect an Excel ratio under a % format.
                dest.value = number / 100 if "%" in fmt and abs(number) > 1.5 else number
            elif kind in ("s", "f", "n"):
                if text is None:
                    continue
                # Formula text must survive data_only=True, never execute it.
                dest.value = text
                dest.data_type = "s"
            else:
                raise SourceError(f"{filename} 未知单元格类型 {kind}")
            dest.number_format = fmt or "General"
            nonempty = True
        for r, c, last_r, last_c in conn.execute("""
            SELECT min_row,min_col,max_row,max_col FROM "merge"
            WHERE run_id=? AND parent_key=? AND sheet_key=?
        """, args):
            if not (1 <= r <= last_r <= rows and 1 <= c <= last_c <= cols):
                raise SourceError(f"{filename} 合并范围无效")
            # No synthetic values or formatting in covered cells.
            sheet.merged_cells.add(f"{get_column_letter(c)}{r}:{get_column_letter(last_c)}{last_r}")
        if rows and cols:
            sheet.cell(rows, cols)
    if not nonempty:
        raise SourceError(f"{filename} 缺数据，工作簿为空")
    book.save(target)


def _materialize(conn, db, record, cache):
    # saved_at changes even for an overwrite within the same run.
    identity = json.dumps([2, str(db), record], ensure_ascii=False)
    revision = hashlib.sha256(identity.encode()).hexdigest()
    dest = cache / revision / record[0]
    if dest.is_file() and dest.stat().st_size:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".tmp", delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        _write(conn, record, temp)
        # Freshness displays should reflect upstream saved_at, not cache creation.
        try:
            saved = datetime.fromisoformat(record[3])
        except ValueError:
            pass  # Older imports may have non-ISO revision labels.
        else:
            if saved.tzinfo is None:
                saved = saved.replace(tzinfo=timezone(timedelta(hours=8)))
            modified = saved.timestamp()
            os.utime(temp, (modified, modified))
        if not dest.exists() or not dest.stat().st_size:
            os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    return dest


def resolve_files(directory, *, required=(), cache_dir=None, only=None):
    """Select each logical filename independently in one read transaction.

    Non-order workbooks remain ordinary inputs. required is a list of report
    families needed by this particular consumer in strict SQLite mode.
    only requests exact current filenames, excluding dated archives.
    """
    directory = Path(directory)
    selected = mode()
    families = set(ORDER_FILES if only is None else only)
    exact = None if only is None else {name.casefold() for name in families}
    try:
        try:
            paths = [] if selected == "sqlite" and only is not None else list(directory.iterdir())
        except FileNotFoundError:
            paths = []
        files = {p.name.casefold(): p for p in paths if (exact is None or p.name.casefold() in exact)
                 and not p.name.startswith("~$")
                 and p.suffix.lower() == ".xlsx"
                 and (selected != "sqlite" or not is_order_file(p.name)) and p.is_file()}
        if selected != "excel":
            db = database_path(directory)
            try:
                db.stat()
            except FileNotFoundError:
                if selected == "sqlite":
                    raise SourceError("缺数据：未找到 order-preprocess.sqlite3") from None
            else:
                if cache_dir is None:
                    base = db.parent.parent if db.parent.name == "order-preprocess" else db.parent
                    data = os.getenv("PLANHUB_APP_DATA_DIR") or base / APP_ID
                    cache_dir = Path(data) / ".order-source"
                with open_source(db) as conn:
                    current = catalog(conn)
                    if current is not None:
                        if selected == "sqlite":
                            missing = missing_names(current, required)
                            if missing:
                                raise SourceError("缺数据：" + "、".join(missing))
                        # A published report already covers all its periods. Do not
                        # combine an older Excel archive or an alias with it.
                        covered = set(current) & families
                        files = {k: p for k, p in files.items() if family(p.name) not in covered}
                        for name in covered:
                            files[name.casefold()] = Report.from_record(db, current[name])
                        return sorted(files.values(), key=lambda p: p.name)
                    records = _latest(conn, families)
                    if exact is not None:
                        records = {key: row for key, row in records.items() if key in exact}
                    if selected == "sqlite":
                        missing = missing_names(records, required)
                        if missing:
                            raise SourceError("缺数据：" + "、".join(missing))
                    for key, record in records.items():
                        files[key] = _materialize(conn, db, record, Path(cache_dir))
        return sorted(files.values(), key=lambda p: p.name)
    except SourceError:
        raise
    except Exception as exc:
        # Includes workbook validation/encoding failures from openpyxl.
        raise SourceError(f"订单预处理数据读取失败，请稍后重试（{type(exc).__name__}）") from exc
