"""Resolve shared sources, the database directory, and service logs."""

import os
from pathlib import Path

from .order_source import ORDER_FILES, SourceError, database_path, mode, resolve_files


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PLAN_WORKBOOK_NAME = "SOP计划维护.xlsx"


def project_path(root, value):
    """Resolve relative configuration against the project, not the launch cwd."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else (Path(root).resolve() / path).resolve()


def _shared_data_root(root):
    if os.environ.get("SHARED_DATA_ROOT"):
        return project_path(root, os.environ["SHARED_DATA_ROOT"])
    base = project_path(root, os.environ["PLANHUB_DATA_ROOT"]) if os.environ.get("PLANHUB_DATA_ROOT") else Path(root).resolve().parent / "工作台数据"
    shared_root = base / "shared"
    if shared_root.exists():
        if not shared_root.is_dir():
            raise NotADirectoryError(f"共享数据根路径不是目录：{shared_root}")
        return shared_root
    return None


def source_directory(root):
    if os.environ.get("SOP_SOURCE_DIR"):
        return project_path(root, os.environ["SOP_SOURCE_DIR"])
    shared_root = _shared_data_root(root)
    if shared_root is not None:
        return shared_root / "订单汇总"
    # A database-only installation need not create an empty Excel directory.
    candidate = project_path(root, os.environ.get("PLANHUB_DATA_ROOT") or "../工作台数据") / "shared" / "订单汇总"
    if mode() != "excel" and (mode() == "database" or database_path(candidate).exists()):
        return candidate
    return Path(root) / "input_file"


def order_workbook(directory, name=ORDER_FILES[2]):
    """SOP uses the current workbook, which includes historical monthly rows."""
    for path in resolve_files(directory, only=(name,), required=(name,)):
        if path.name.casefold() == name.casefold():
            return path
    if mode() == "database":
        raise SourceError(f"缺数据：{name}")
    return Path(directory) / name


def service_log_directory(root):
    if os.environ.get("SOP_LOG_DIR"):
        return project_path(root, os.environ["SOP_LOG_DIR"])
    base = project_path(root, os.environ.get("PLANHUB_DATA_ROOT") or "../工作台数据")
    return base / "logs" / "sop"


def runtime_data_directory(root):
    """Prefer SOP_DATA_DIR (relative to root if needed), then the central database directory."""
    return project_path(root, os.environ["SOP_DATA_DIR"]) if os.environ.get("SOP_DATA_DIR") else persistent_directory(root)



def sales_source_files(source_dir):
    """Return raw sales files; the editable SOP workbook is not a sales source."""
    return sorted(
        path for path in Path(source_dir).glob("*.xlsx")
        if not path.name.startswith("~$")
        and path.name.casefold() != PLAN_WORKBOOK_NAME.casefold()
        and not path.name.lower().endswith(".pending.xlsx")
    )


def persistent_directory(root):
    root = Path(root).resolve()
    value = os.environ.get("PLANHUB_DATA_ROOT", "").strip()
    base = (root / value).resolve() if value else root.parent / "工作台数据"
    destination = base / "database" / "sop"
    if not destination.exists() and (root / "data" / "sop.sqlite3").exists():
        raise RuntimeError("旧持久数据尚未迁移，请先停止服务并运行门户的数据迁移工具；不会创建空库。")
    return destination
