# backend/acknowledgement/excel.py
"""Excel workbooks: one tab's requests, and one workbook with the ID Card Form and the ID Card acknowledgement on two sheets."""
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


def _linked_status(forms: list, acks: list):
    """Records belong to the same person when they share an e-mail or an employee code. Returns two dicts, keyed by
    the record's _id: for each form, the status of that person's latest acknowledgement, and for each acknowledgement,
    the status of their latest ID Card Form ("Not sent" when there is none)."""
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
    label = lambda d: STATUS.get(d.get("status"), "Not sent") if d else "Not sent"
    on_form, on_ack = {}, {}
    for members in groups.values():
        latest = lambda side: max((d for s, d in members if s == side), key=_created, default=None)
        form, ack = latest("form"), latest("ack")
        for side, d in members:
            (on_form if side == "form" else on_ack)[d["_id"]] = label(ack if side == "form" else form)
    return on_form, on_ack


def build_two_sheets(forms: list, acks: list, all_forms: list, all_acks: list) -> bytes:
    """Sheet 1: the ID Card Form requests in `forms`. Sheet 2: the ID Card acknowledgements in `acks`. Each sheet keeps
    its own columns, plus one column saying where the same person stands on the other sheet (matched over all_forms and
    all_acks, so a form from December still finds the acknowledgement that went out in January)."""
    on_form, on_ack = _linked_status(all_forms, all_acks)
    wb = Workbook()
    sheets = (
        (wb.active, "ID Card Form", _columns(True) + [("ID Card acknowledgement (same person)", lambda d: on_form.get(d["_id"], "Not sent"), 34, None)], forms),
        (wb.create_sheet(), "ID Card Acknowledgement", _columns(False) + [("ID Card Form (same person)", lambda d: on_ack.get(d["_id"], "Not sent"), 28, None)], acks))
    for ws, title, cols, items in sheets:
        ws.title = title
        _fill(ws, cols, items, lambda doc, c: c[1](doc))
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def build(title: str, docs: list, is_form: bool) -> bytes:
    return _workbook(title, _columns(is_form), docs, lambda doc, c: c[1](doc))


def _workbook(title: str, cols: list, items: list, value) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    _fill(ws, cols, items, value)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _fill(ws, cols: list, items: list, value) -> None:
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
