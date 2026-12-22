"""Export one selected reconciliation source on demand, never during refresh."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from .order_reports import iter_series
from .order_source import report_snapshot


def export_report(ref):
    # Freeze business fields before constructing the download. The database
    # read transaction must not be held while serializing a large workbook.
    with report_snapshot([ref]) as (db, current):
        series = list(iter_series(db, current[ref.name]))
    book = Workbook(write_only=True)
    sheets = {}

    def cell(sheet, value):
        if isinstance(value, str):
            literal = WriteOnlyCell(sheet, value=value)
            literal.data_type = "s"
            return literal
        return value

    def append(name, row):
        if name not in sheets:
            sheet = sheets[name] = book.create_sheet(name)
            sheet.append(list(row))
        sheet = sheets[name]
        sheet.append([cell(sheet, v) for v in row.values()])

    append("op2_report", current[ref.name])
    for item in series:
        info = {key: value for key, value in item.items() if not isinstance(value, list)}
        append("op2_series", info)
        periods = {p["period_no"]: p["period_key"] for p in item["period"]}
        for table, rows in item.items():
            if not isinstance(rows, list):
                continue
            for row in rows:
                context = {"主体": item["name"], "粒度": item["grain"], "期次": item["phase"]}
                if "period_no" in row and "period_key" not in row:
                    context["周期"] = periods[row["period_no"]]
                append("op2_" + table, {**context, **row})
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
