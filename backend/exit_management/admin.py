# backend/exit_management/admin.py
"""Control Panel > Employee Exit Management (all under /api/exit-management/admin).

    Dashboard               total exits, abscond count, exit forms per Partner and per Reporting Manager
    Employee Exit Details   employees whose whole exit process (Reporting Manager, IT, HR) is complete
    Abscond Details         employees HR recorded as absconded, with a remark (collection `exit_abscond`)

Everything is shown one PAYROLL at a time (21st - 20th, named by the month it ends in, as in the timesheet): a record belongs
to the payroll of its Last Working Date (without one: the Resignation Date, then the day it was submitted / added).

Open to the employees who hold the "exit_management" Control Panel module (granted in Manage Module Access; as for the
other admin modules, access managers and super admins have it automatically). Employee and timesheet data is only read.
"""
import io
import logging
import re
from datetime import date, datetime, timedelta
from typing import Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from backend.access_manager.router import has_admin_module
from backend.auth import get_current_user
from backend.date_range import IST
from backend.exit_management import repository as repo
from backend.exit_management.utils import aware, to_iso_date, utcnow
from backend.timesheet import rules      # pure payroll rules (no database access)

log = logging.getLogger("exit_management")

MODULE_KEY = "exit_management"
NOT_SPECIFIED = "Not specified"
PREVIOUS_PAYROLLS = 11      # earlier payrolls always offered in the drop-down (older ones appear when they have records)
COLUMNS = [("empid", "EMP CODE"), ("name", "EMP NAME"), ("reporting_manager", "REPORTING MANAGER"), ("partner", "PARTNER"),
           ("resignation_date", "RESIGNATION DATE"), ("last_working_date", "LAST WORKING DATE")]
ABSCOND_COLUMNS = [c for c in COLUMNS if c[0] not in ("resignation_date", "last_working_date")] + [("joining_date", "JOINING DATE"), ("abscond_date", "ABSCOND DATE"), ("remark", "REMARK")]

router = APIRouter(prefix="/admin")


def is_admin(empid: str) -> bool:
    return has_admin_module((empid or "").strip().upper(), MODULE_KEY)


def require_admin(current_user: str = Depends(get_current_user)) -> str:
    if not is_admin(current_user):
        raise HTTPException(403, "Employee Exit Management admin access required")
    return current_user.strip().upper()


def _text(value) -> str:
    text = str(value or "").strip()
    return "" if text == "-" else text


def _code(value: str) -> str:
    return _text(value).upper()


# ── payroll periods ──────────────────────────────────────────────────────────
def today() -> date:
    return (utcnow() + IST).date()


def payroll_of(day: date) -> str:
    """'2026-12' for any date from 21 Nov to 20 Dec 2026."""
    return rules.payroll_id_for_cycle(rules.cycle_for(day).id)


def current_payroll() -> str:
    return payroll_of(today())


def record_payroll(last_working_date, resignation_date, stamp) -> str:
    for value in (last_working_date, resignation_date):
        try:
            return payroll_of(date.fromisoformat(value))
        except (TypeError, ValueError):
            continue
    return payroll_of((stamp + IST).date()) if isinstance(stamp, datetime) else ""


def selected_payroll(value: Optional[str] = None) -> str:
    """The `?payroll=` of a request; the current payroll when it is not given."""
    if not value:
        return current_payroll()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise HTTPException(422, "Payroll must look like 2026-12")
    return value


def _previous(payroll_id: str) -> str:
    year, month = (int(x) for x in payroll_id.split("-"))
    return payroll_of(date(year, month, 1) - timedelta(days=15))     # mid previous month = previous payroll


def payroll_options() -> dict:
    """The drop-down: the current payroll, the ones before it, and any other payroll that has records."""
    current = current_payroll()
    ids, pid = {current}, current
    for _ in range(PREVIOUS_PAYROLLS):
        pid = _previous(pid)
        ids.add(pid)
    ids |= {r["payroll"] for r in _submitted_forms()} | {r["payroll"] for r in abscond_rows()}
    ids.discard("")
    return {"current": current, "payrolls": [{"id": i, "label": rules.payroll_label(i), "current": i == current}
                                             for i in sorted(ids, reverse=True)]}


def _in_payroll(rows: list, payroll: Optional[str]) -> list:
    return rows if payroll is None else [r for r in rows if r["payroll"] == payroll]


# ── exit forms ───────────────────────────────────────────────────────────────
def _submitted_forms(extra: Optional[dict] = None, payroll: Optional[str] = None) -> list:
    """One row per submitted exit form. Name / manager / partner come from Employee_details; when the employee is no longer
    there, from the details stored with the form."""
    docs = list(repo.collection.find({"status": "submitted", **(extra or {})},
                                     {"employee_id": 1, "employee_name": 1, "employee_details": 1, "submitted_at": 1}).sort("submitted_at", -1))
    people = repo.find_employees([d.get("employee_id") for d in docs])
    rows = []
    for d in docs:
        det, emp = d.get("employee_details") or {}, people.get(d.get("employee_id")) or {}
        rows.append({
            "empid": d.get("employee_id") or "",
            "name": _text(emp.get("Emp Name")) or _text(d.get("employee_name")),
            "reporting_manager": _text(emp.get("ReportingEmpName")) or _text(det.get("reporting_to")),
            "reporting_code": _code(emp.get("ReportingEmpCode") or det.get("reporting_code")),
            "partner": _text(emp.get("Partner")) or _text(det.get("partner")),
            "resignation_date": det.get("resignation_date") or "",
            "last_working_date": det.get("last_working_date") or "",
            "payroll": record_payroll(det.get("last_working_date"), det.get("resignation_date"), d.get("submitted_at")),
        })
    return _in_payroll(rows, payroll)


def completed_exits(payroll: Optional[str] = None) -> list:
    return _submitted_forms({"approval.current_stage": "complete"}, payroll)


def dashboard(payroll: Optional[str] = None) -> dict:
    forms = _submitted_forms(payroll=payroll)
    partners = {}
    for row in forms:
        partner = partners.setdefault(row["partner"] or NOT_SPECIFIED, {"count": 0, "managers": {}})
        partner["count"] += 1
        name = row["reporting_manager"] or NOT_SPECIFIED
        key = row["reporting_code"] or name
        manager = partner["managers"].setdefault(key, {"code": row["reporting_code"], "name": name, "count": 0, "employees": []})
        manager["count"] += 1
        manager["employees"].append({"empid": row["empid"], "name": row["name"]})

    def ranked(items):
        return sorted(items, key=lambda x: (-x["count"], x["name"].lower()))

    return {
        "payroll": payroll,
        "total_exits": len(forms),
        "abscond_count": len(abscond_rows(payroll)),
        "partners": ranked([{"name": name, "count": p["count"], "managers": ranked(p["managers"].values())}
                            for name, p in partners.items()]),
    }


EXIT_FORM_FILLED = "{} has already submitted the exit form, so they cannot be added to the Abscond list"


# ── abscond ──────────────────────────────────────────────────────────────────
def lookup(empid: str) -> dict:
    """What the database already knows about an employee code (to pre-fill the Add Abscond form)."""
    code = _code(empid)
    if not code:
        raise HTTPException(422, "Enter the employee code")
    emp = repo.find_employee(code) or {}
    sheet = {} if emp else (repo.find_timesheet_employee(code) or {})
    fields = {
        "name": _text(emp.get("Emp Name")) or _text(sheet.get("employeeName")),
        "reporting_manager": _text(emp.get("ReportingEmpName")) or _text(sheet.get("reportingManager")),
        "partner": _text(emp.get("Partner")) or _text(sheet.get("partner")),
    }
    return {"found": bool(fields["name"]), "empid": code, **fields,
            "joining_date": to_iso_date(emp.get("Date of Joining")),            # known employees: filled from the records
            "already_added": repo.abscond.count_documents({"empid": code}, limit=1) > 0,
            # someone who filled the exit form is serving a notice period with a last working day: not an abscond
            "exit_form_filled": repo.collection.count_documents({"employee_id": code, "status": "submitted"}, limit=1) > 0}


def _abscond_row(doc: dict) -> dict:
    row = {key: doc.get(key) or "" for key, _ in ABSCOND_COLUMNS}
    row.update(id=str(doc["_id"]), remark=doc.get("remark") or "", from_records=bool(doc.get("from_records")),
               added_by=doc.get("added_by") or "", added_at=aware(doc.get("added_at")),
               payroll=record_payroll(doc.get("abscond_date"), None, doc.get("added_at")))   # the payroll of the abscond date (else of the day it was added)
    return row


def abscond_rows(payroll: Optional[str] = None) -> list:
    return _in_payroll([_abscond_row(d) for d in repo.abscond.find({}).sort("added_at", -1)], payroll)


class AbscondIn(BaseModel):
    empid: str = Field(min_length=1, max_length=30)
    name: str = Field("", max_length=150)
    reporting_manager: str = Field("", max_length=150)
    partner: str = Field("", max_length=150)
    joining_date: Optional[str] = Field("", max_length=10)
    abscond_date: Optional[str] = Field("", max_length=10)
    remark: str = Field("", max_length=1000)


class RemarkIn(BaseModel):
    remark: str = Field("", max_length=1000)


def _date(value, label: str) -> str:
    text = _text(value)
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise HTTPException(422, f"{label} is not a valid date")


def add_abscond(me: str, body: AbscondIn) -> dict:
    """Save one absconded employee. Name / manager / partner found in the database always win over what the browser sent."""
    repo.ensure_indexes()
    known = lookup(body.empid)
    if known["exit_form_filled"]:
        raise HTTPException(409, EXIT_FORM_FILLED.format(known["empid"]))
    if known["already_added"]:
        raise HTTPException(409, f"{known['empid']} is already in the Abscond list")
    record = {key: known[key] or _text(getattr(body, key)) for key in ("name", "reporting_manager", "partner")}
    if not record["name"]:
        raise HTTPException(422, "Employee name is required")
    remark = body.remark.strip()
    if not remark:
        raise HTTPException(422, "Remark is required")
    joining = known["joining_date"] or _date(body.joining_date, "Joining Date")      # the record's date wins; otherwise typed by the admin
    absconded = _date(body.abscond_date, "Abscond Date")
    if joining and absconded and absconded < joining:
        raise HTTPException(422, "Abscond Date cannot be before the Joining Date")
    doc = {"empid": known["empid"], **record, "joining_date": joining, "abscond_date": absconded, "remark": remark,
           "from_records": known["found"], "added_by": me, "added_at": utcnow()}
    try:
        doc["_id"] = repo.abscond.insert_one(doc).inserted_id
    except DuplicateKeyError:
        raise HTTPException(409, f"{known['empid']} is already in the Abscond list")
    log.info("abscond record %s added by %s", known["empid"], me)
    return _abscond_row(doc)


def update_remark(me: str, record_id: str, remark: str) -> dict:
    remark = remark.strip()
    if not remark:
        raise HTTPException(422, "Remark is required")
    try:
        oid = ObjectId(record_id)
    except (InvalidId, TypeError):
        raise HTTPException(404, "Abscond record not found")
    doc = repo.abscond.find_one_and_update({"_id": oid}, {"$set": {"remark": remark, "updated_by": me, "updated_at": utcnow()}},
                                           return_document=True)
    if not doc:
        raise HTTPException(404, "Abscond record not found")
    return _abscond_row(doc)


# ── Excel ────────────────────────────────────────────────────────────────────
def _display_date(value: str) -> str:
    try:
        return date.fromisoformat(value).strftime("%d-%m-%Y")
    except (TypeError, ValueError):
        return value or ""


def _fill_sheet(ws, rows: list, columns: list) -> None:
    ws.append([label for _, label in columns])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2C3E50")
        cell.alignment = Alignment(vertical="center")
    for n, row in enumerate(rows, start=2):
        for col, (key, _) in enumerate(columns, start=1):
            value = row.get(key) or ""
            if key.endswith("_date"):
                value = _display_date(value)
            cell = ws.cell(row=n, column=col, value=str(value))
            cell.data_type = "s"                       # always text: a value starting with "=" must never run as a formula
            cell.alignment = Alignment(vertical="top", wrap_text=key == "remark")
    wide = {"remark": 50, "name": 28, "reporting_manager": 28, "partner": 28, "payroll_label": 24}
    for col, (key, label) in enumerate(columns, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = wide.get(key) or max(16, len(label) + 4)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def workbook(*sheets, dashboard_data: Optional[tuple] = None) -> bytes:
    """An .xlsx file with one sheet per (title, rows, columns); `dashboard_data` = (exit forms, abscond rows) adds a first sheet with the counts."""
    wb = Workbook()
    wb.remove(wb.active)
    if dashboard_data:
        _dashboard_sheet(wb.create_sheet("Dashboard"), *dashboard_data)
    for title, rows, columns in sheets:
        _fill_sheet(wb.create_sheet(title[:31]), rows, columns)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _dashboard_sheet(ws, forms: list, absconded: list) -> None:
    """The dashboard numbers for every payroll: the two counts per payroll (with a total), then the chart's figures."""
    def line(values, header=False):
        row = ws.max_row + 1 if ws.max_row > 1 or ws["A1"].value is not None else 1
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=value)
            if isinstance(value, str):
                cell.data_type = "s"                   # text, never a formula
            if header:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="2C3E50")
        return row

    def title(text):
        if ws["A1"].value is not None:
            ws.append([])
            ws.append([text])
        else:
            ws["A1"] = text
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=13)

    def label(pid):
        return rules.payroll_label(pid) if pid else NOT_SPECIFIED

    payrolls = sorted({r["payroll"] for r in forms} | {r["payroll"] for r in absconded} | {current_payroll()}, reverse=True)
    title("Counts by Payroll")
    line(["PAYROLL", "TOTAL EMPLOYEE EXIT", "ABSCOND COUNT"], header=True)
    for pid in payrolls:
        line([label(pid), sum(r["payroll"] == pid for r in forms), sum(r["payroll"] == pid for r in absconded)])
    total = line(["TOTAL", len(forms), len(absconded)])
    for col in range(1, 4):
        ws.cell(row=total, column=col).font = Font(bold=True)

    title("Resignations by Partner and Reporting Manager")
    line(["PAYROLL", "PARTNER", "REPORTING MANAGER", "EMPLOYEES"], header=True)
    for pid in payrolls:
        groups = {}
        for r in forms:
            if r["payroll"] == pid:
                key = (r["partner"] or NOT_SPECIFIED, r["reporting_manager"] or NOT_SPECIFIED, r["reporting_code"])
                groups[key] = groups.get(key, 0) + 1
        for (partner, manager, _), count in sorted(groups.items(), key=lambda g: (g[0][0].lower(), -g[1], g[0][1].lower())):
            line([label(pid), partner, manager, count])
    for col, width in zip("ABCD", (26, 28, 28, 14)):
        ws.column_dimensions[col].width = width


def _download(data: bytes, filename: str) -> StreamingResponse:
    return StreamingResponse(io.BytesIO(data), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})


def master_workbook() -> bytes:
    """Every payroll in one file: the dashboard counts, all completed exits and all abscond records (newest payroll first)."""
    def prepared(rows):
        ordered = sorted(rows, key=lambda r: r["payroll"], reverse=True)       # stable: keeps the newest-first order inside a payroll
        return [{**r, "payroll_label": rules.payroll_label(r["payroll"]) if r["payroll"] else ""} for r in ordered]

    first = [("payroll_label", "PAYROLL")]
    absconded = abscond_rows()
    return workbook(("Employee Exit Details", prepared(completed_exits()), first + COLUMNS),
                    ("Abscond Details", prepared(absconded), first + ABSCOND_COLUMNS),
                    dashboard_data=(_submitted_forms(), absconded))


# ── routes ───────────────────────────────────────────────────────────────────
@router.get("/access-check")
def access_check(current_user: str = Depends(get_current_user)):
    return {"is_admin": is_admin(current_user)}


@router.get("/payrolls")
def get_payrolls(_: str = Depends(require_admin)):
    return payroll_options()


@router.get("/dashboard")
def get_dashboard(payroll: Optional[str] = None, _: str = Depends(require_admin)):
    return dashboard(selected_payroll(payroll))


@router.get("/exits")
def get_exits(payroll: Optional[str] = None, _: str = Depends(require_admin)):
    return {"rows": completed_exits(selected_payroll(payroll))}


@router.get("/exits/excel")
def exits_excel(payroll: Optional[str] = None, _: str = Depends(require_admin)):
    pid = selected_payroll(payroll)
    return _download(workbook(("Employee Exit Details", completed_exits(pid), COLUMNS)), f"Employee_Exit_Details_{pid}.xlsx")


@router.get("/abscond")
def get_abscond(payroll: Optional[str] = None, _: str = Depends(require_admin)):
    return {"rows": abscond_rows(selected_payroll(payroll))}


@router.get("/abscond/excel")
def abscond_excel(payroll: Optional[str] = None, _: str = Depends(require_admin)):
    pid = selected_payroll(payroll)
    return _download(workbook(("Abscond Details", abscond_rows(pid), ABSCOND_COLUMNS)), f"Abscond_Details_{pid}.xlsx")


@router.get("/master/excel")
def master_excel(_: str = Depends(require_admin)):
    return _download(master_workbook(), f"Exit_Management_Master_{today().isoformat()}.xlsx")


@router.get("/abscond/lookup/{empid}")
def abscond_lookup(empid: str, _: str = Depends(require_admin)):
    return lookup(empid)


@router.post("/abscond", status_code=201)
def abscond_add(body: AbscondIn, me: str = Depends(require_admin)):
    return add_abscond(me, body)


@router.put("/abscond/{record_id}")
def abscond_remark(record_id: str, body: RemarkIn, me: str = Depends(require_admin)):
    return update_remark(me, record_id, body.remark)
