# backend/acknowledgement/excel.py
"""Excel workbook of one tab's requests (what the admin page lists, plus the details of the ID Card Form)."""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

IST = timezone(timedelta(hours=5, minutes=30))
STATUS = {"pending": "Pending", "received": "Received", "not_received": "Not received", "submitted": "Submitted"}


def _when(value):
    """A stored UTC time as an IST date and time for the sheet."""
    if not isinstance(value, datetime):
        return ""
    return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(IST).replace(tzinfo=None)


def _day(value):
    try:
        return date.fromisoformat(value) if value else ""
    except ValueError:
        return value or ""


def _columns(is_form: bool):
    """[(heading, function(doc) -> cell, width, number format)]"""
    get = lambda key: (lambda d: d.get(key) or "")
    common_end = [("Status", lambda d: STATUS.get(d.get("status"), d.get("status") or ""), 14, None),
                  ("Answered on", lambda d: _when(d.get("responded_at")), 20, "dd-mmm-yyyy hh:mm"),
                  ("Sent on", lambda d: _when(d.get("created_at")), 20, "dd-mmm-yyyy hh:mm"),
                  ("Last sent", lambda d: _when(d.get("sent_at")), 20, "dd-mmm-yyyy hh:mm"),
                  ("Sent by", get("sent_by"), 12, None)]
    if is_form:
        return [("E-mail", get("email"), 34, None), ("Employee code", get("emp_code"), 14, None),
                ("Name", get("name"), 26, None), ("Reporting partner", get("reporting_partner"), 24, None),
                ("Phone number", get("phone"), 16, "@"), ("Date of joining", lambda d: _day(d.get("date_of_joining")), 16, "dd-mmm-yyyy"),
                ("Emergency contact number", get("emergency_contact"), 24, "@"), ("Blood group", get("blood_group"), 12, None),
                ("Photo file", get("photo_name"), 26, None)] + common_end
    return [("E-mail", get("email"), 34, None), ("Employee code", get("emp_code"), 14, None),
            ("Reporting partner", get("reporting_partner"), 24, None), ("Date received", lambda d: _day(d.get("received_date")), 16, "dd-mmm-yyyy")] + common_end


def build(title: str, docs: list, is_form: bool) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    cols = _columns(is_form)
    ws.append([c[0] for c in cols])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2C3E50")
        cell.alignment = Alignment(vertical="center")
    for doc in docs:
        ws.append([c[1](doc) for c in cols])
        for i, c in enumerate(cols, 1):
            cell = ws.cell(row=ws.max_row, column=i)
            if c[3]:
                cell.number_format = c[3]
            if isinstance(cell.value, str) and cell.value[:1] in "=+-@":
                cell.value = " " + cell.value                      # never let a typed answer run as a formula
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = c[2]
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
