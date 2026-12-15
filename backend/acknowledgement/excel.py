# backend/acknowledgement/excel.py
"""Excel workbooks: one tab's requests, and the ID Card Form joined with the ID Card acknowledgement."""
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


def _norm_code(value) -> str:
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum())


def _created(doc):
    return doc.get("created_at") or datetime.min


def _progress(form, ack) -> str:
    """Where this person's ID card stands, from the form and the acknowledgement."""
    if form and form.get("status") != "submitted":
        return "ID card form sent, not filled yet"
    if not ack:
        return "ID card form filled, acknowledgement not sent" if form else ""
    return {"pending": "Waiting for acknowledgement", "received": "ID card received",
            "not_received": "ID card NOT received"}.get(ack.get("status"), "")


def combine(forms: list, acks: list, in_range) -> list:
    """One row per person. Records are the same person when they share an e-mail or an employee code.
    A person is listed when any of their requests is in range (`in_range(doc)`), and each side shows their
    latest request, even if it was sent outside the range, so a form from December can show the January
    acknowledgement. -> [(form or None, ack or None)]"""
    docs = [("form", d) for d in forms] + [("ack", d) for d in acks]
    parent = list(range(len(docs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    seen = {}
    for i, (_, d) in enumerate(docs):
        for key in ("e:" + (d.get("email") or "").strip().lower(), "c:" + _norm_code(d.get("emp_code"))):
            if key in ("e:", "c:"):
                continue
            if key in seen:
                parent[find(i)] = find(seen[key])
            else:
                seen[key] = i
    groups = {}
    for i, item in enumerate(docs):
        groups.setdefault(find(i), []).append(item)
    rows = []
    for members in groups.values():
        if not any(in_range(d) for _, d in members):
            continue
        latest = lambda side: max((d for s, d in members if s == side), key=_created, default=None)
        rows.append((latest("form"), latest("ack")))
    rows.sort(key=lambda r: _created(r[0] or r[1]))
    return rows


def build_combined(rows: list) -> bytes:
    """rows from combine(): the ID Card Form details followed by the acknowledgement of the same person."""
    def pick(form, ack, key):
        return (form or {}).get(key) or (ack or {}).get(key) or ""
    cols = [
        ("Employee code", lambda f, a: pick(f, a, "emp_code"), 14, None),
        ("Name", lambda f, a: (f or {}).get("name") or "", 26, None),
        ("Reporting partner", lambda f, a: pick(f, a, "reporting_partner"), 24, None),
        ("Form e-mail", lambda f, a: (f or {}).get("email") or "", 32, None),
        ("Phone number", lambda f, a: (f or {}).get("phone") or "", 16, "@"),
        ("Date of joining", lambda f, a: _day((f or {}).get("date_of_joining")), 16, "dd-mmm-yyyy"),
        ("Emergency contact number", lambda f, a: (f or {}).get("emergency_contact") or "", 24, "@"),
        ("Blood group", lambda f, a: (f or {}).get("blood_group") or "", 12, None),
        ("Photo file", lambda f, a: (f or {}).get("photo_name") or "", 24, None),
        ("Form status", lambda f, a: STATUS.get((f or {}).get("status"), "Not sent") if f else "Not sent", 14, None),
        ("Form sent on", lambda f, a: _when((f or {}).get("created_at")), 20, "dd-mmm-yyyy hh:mm"),
        ("Form filled on", lambda f, a: _when((f or {}).get("responded_at")), 20, "dd-mmm-yyyy hh:mm"),
        ("Acknowledgement e-mail", lambda f, a: (a or {}).get("email") or "", 32, None),
        ("Acknowledgement status", lambda f, a: STATUS.get((a or {}).get("status"), "Not sent") if a else "Not sent", 22, None),
        ("Date received", lambda f, a: _day((a or {}).get("received_date")), 16, "dd-mmm-yyyy"),
        ("Acknowledged on", lambda f, a: _when((a or {}).get("responded_at")), 20, "dd-mmm-yyyy hh:mm"),
        ("Acknowledgement sent on", lambda f, a: _when((a or {}).get("created_at")), 22, "dd-mmm-yyyy hh:mm"),
        ("Progress", _progress, 40, None),
    ]
    return _workbook("ID Card tracking", cols, rows, lambda row, c: c[1](*row))


def build(title: str, docs: list, is_form: bool) -> bytes:
    return _workbook(title, _columns(is_form), docs, lambda doc, c: c[1](doc))


def _workbook(title: str, cols: list, items: list, value) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append([c[0] for c in cols])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2C3E50")
        cell.alignment = Alignment(vertical="center")
    for item in items:
        ws.append([value(item, c) for c in cols])
        for i, c in enumerate(cols, 1):
            cell = ws.cell(row=ws.max_row, column=i)
            if c[3]:
                cell.number_format = c[3]
            if isinstance(cell.value, str) and cell.value and cell.value[0] in "=+-@":
                cell.value = " " + cell.value                      # never let a typed answer run as a formula
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = c[2]
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
