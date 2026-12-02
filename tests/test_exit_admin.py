"""Control Panel > Employee Exit Management: dashboard, completed exit details, abscond list, Excel downloads.

Throwaway database (zz_exit_test); employee and timesheet lookups are stubbed.
"""
import io
from datetime import date, datetime

import pytest
from openpyxl import load_workbook

from backend.access_manager import router as access
from backend.exit_management import admin, repository as repo
from tests.test_exit_approvals import hr_pass, it_pass, manager_pass, submit_as  # noqa: F401
from tests.test_exit_hr_clearance import hr  # noqa: F401
from tests.test_exit_management import EMPLOYEES, U, api  # noqa: F401

A = f"{U}/admin"
EXTRA = {"T001": {"Partner": "Partner A"}, "T004": {"Partner": "Partner B"}, "T005": {"Partner": "Partner A"}}
SHEET = {"OLD1": {"employeeName": "Old Timer", "partner": "Partner C", "reportingManager": "Sheet Boss"}}


@pytest.fixture()
def adm(hr, monkeypatch):
    saved = {code: dict(EMPLOYEES[code]) for code in EXTRA}
    for code, more in EXTRA.items():
        EMPLOYEES[code].update(more)
    monkeypatch.setattr(admin, "today", lambda: date(2026, 12, 1))            # current payroll: 21 Nov - 20 Dec 2026
    monkeypatch.setattr(admin, "utcnow", lambda: datetime(2026, 12, 1, 5, 0))   # abscond records are added "today"
    monkeypatch.setattr(admin, "has_admin_module", lambda empid, key: empid == "ADM1" and key == "exit_management")
    monkeypatch.setattr(repo, "find_employees", lambda codes: {c: EMPLOYEES[c] for c in codes if c in EMPLOYEES})
    monkeypatch.setattr(repo, "find_timesheet_employee", lambda code: SHEET.get(code))
    monkeypatch.setattr(repo, "last_timesheet_date", lambda code: {"T005": "2026-10-20", "OLD1": "2026-09-30"}.get(code, ""))
    yield hr
    for code, original in saved.items():
        EMPLOYEES[code] = original


def get(client, path):
    client.as_user("ADM1")
    r = client.get(A + path)
    assert r.status_code == 200, r.text
    return r.json() if "json" in r.headers["content-type"] else r


def add(client, **body):
    client.as_user("ADM1")
    return client.post(f"{A}/abscond", json=body)


def test_only_the_exit_admin_can_use_the_screens(adm):
    for who in ("T001", "M001", "JHS1423", "JHS722"):
        adm.as_user(who)
        assert adm.get(f"{A}/access-check").json() == {"is_admin": False}
        for path in ("/dashboard", "/exits", "/exits/excel", "/abscond", "/abscond/excel", "/abscond/lookup/T001"):
            assert adm.get(A + path).status_code == 403, (who, path)
        assert adm.post(f"{A}/abscond", json={"empid": "T001", "remark": "x"}).status_code == 403
        assert adm.put(f"{A}/abscond/000000000000000000000000", json={"remark": "x"}).status_code == 403
    assert get(adm, "/access-check") == {"is_admin": True}
    assert access.MODULES["exit_management"] == "Employee Exit Management" and "exit_management" in access._COLLECTION_MODULES


def test_dashboard_counts_forms_by_partner_and_reporting_manager(adm):
    assert get(adm, "/dashboard") == {"payroll": "2026-12", "total_exits": 0, "abscond_count": 0, "partners": []}
    submit_as(adm, "T001")
    submit_as(adm, "T004")
    submit_as(adm, "T005")
    adm.as_user("T002")
    assert adm.post(f"{U}/draft", json={}).status_code == 200                      # a draft is not an exit
    d = get(adm, "/dashboard")
    assert d["total_exits"] == 3 and d["abscond_count"] == 0
    assert [(p["name"], p["count"]) for p in d["partners"]] == [("Partner A", 2), ("Partner B", 1)]
    (m,) = d["partners"][0]["managers"]
    assert (m["code"], m["name"], m["count"]) == ("M001", "Boss One", 2)
    assert sorted(e["empid"] for e in m["employees"]) == ["T001", "T005"]
    assert [(x["code"], x["name"], x["count"]) for x in d["partners"][1]["managers"]] == [("M002", "Manager Two", 1)]


def test_partner_comes_from_the_form_when_the_employee_record_is_gone(adm):
    submit_as(adm, "T004")
    assert adm.col.find_one({"employee_id": "T004"})["employee_details"]["partner"] == "Partner B"
    gone = EMPLOYEES.pop("T004")
    try:
        d = get(adm, "/dashboard")
        assert d["partners"][0]["name"] == "Partner B" and d["partners"][0]["managers"][0]["name"] == "Manager Two"
    finally:
        EMPLOYEES["T004"] = gone


def test_exit_details_fill_only_after_every_stage_is_complete(adm):
    fid = submit_as(adm, "T001")
    assert get(adm, "/exits") == {"rows": []}
    manager_pass(adm, fid)
    it_pass(adm, fid)
    assert get(adm, "/exits") == {"rows": []}                                      # HR still pending
    hr_pass(adm, fid)
    (row,) = get(adm, "/exits")["rows"]
    assert row == {"empid": "T001", "name": "Test One", "reporting_manager": "Boss One", "reporting_code": "M001",
                   "partner": "Partner A", "resignation_date": "2026-11-01", "last_working_date": "2026-12-01", "payroll": "2026-12"}
    r = get(adm, "/exits/excel")
    assert "attachment" in r.headers["content-disposition"] and r.headers["content-disposition"].endswith('.xlsx"')
    ws = load_workbook(io.BytesIO(r.content)).active
    assert [c.value for c in ws[1]] == ["EMP CODE", "EMP NAME", "REPORTING MANAGER", "PARTNER", "RESIGNATION DATE", "LAST WORKING DATE"]
    assert [c.value for c in ws[2]] == ["T001", "Test One", "Boss One", "Partner A", "01-11-2026", "01-12-2026"] and ws.max_row == 2


def test_abscond_known_employee_is_filled_from_the_records(adm):
    d = get(adm, "/abscond/lookup/t005")
    assert d["found"] and d["empid"] == "T005" and d["name"] == "Test Five" and d["partner"] == "Partner A"
    assert d["reporting_manager"] == "Boss One" and not d["already_added"] and "last_working_date" not in d
    r = add(adm, empid="T005", name="Wrong Name", partner="Wrong", reporting_manager="Wrong", remark="  Not reporting  ")
    assert r.status_code == 201, r.text
    row = r.json()
    assert (row["name"], row["partner"], row["reporting_manager"]) == ("Test Five", "Partner A", "Boss One")  # the database wins
    assert row["remark"] == "Not reporting" and row["from_records"] and "last_working_date" not in row
    assert add(adm, empid=" t005 ", remark="again").status_code == 409
    assert get(adm, "/abscond/lookup/T005")["already_added"]
    assert row["payroll"] == "2026-12"                                              # the payroll it was added in
    assert get(adm, "/dashboard")["abscond_count"] == 1 and get(adm, "/dashboard?payroll=2026-11")["abscond_count"] == 0


def test_abscond_employee_only_in_timesheet_data(adm):
    d = get(adm, "/abscond/lookup/OLD1")
    assert d["found"] and (d["name"], d["partner"], d["reporting_manager"]) == ("Old Timer", "Partner C", "Sheet Boss")


def test_abscond_unknown_employee_is_typed_in_by_hand(adm):
    d = get(adm, "/abscond/lookup/ZZ9")
    assert not d["found"] and d["name"] == ""
    assert add(adm, empid="ZZ9", remark="x").status_code == 422                     # name needed
    assert add(adm, empid="ZZ9", name="Manual Person").status_code == 422           # remark needed
    r = add(adm, empid="zz9", name="Manual Person", reporting_manager="Some Boss", partner="Partner Z",
            remark="=HYPERLINK(\"x\")")
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["empid"] == "ZZ9" and not row["from_records"]
    assert [x["empid"] for x in get(adm, "/abscond")["rows"]] == ["ZZ9"]
    ws = load_workbook(io.BytesIO(get(adm, "/abscond/excel").content)).active
    assert [c.value for c in ws[1]] == ["EMP CODE", "EMP NAME", "REPORTING MANAGER", "PARTNER", "JOINING DATE", "ABSCOND DATE", "REMARK"] and ws.max_row == 2
    remark = ws.cell(row=2, column=7)
    assert remark.value == '=HYPERLINK("x")' and remark.data_type == "s"           # kept as text, never a formula


def test_abscond_remark_can_be_edited_in_the_table(adm):
    rid = add(adm, empid="T005", remark="first").json()["id"]
    r = adm.put(f"{A}/abscond/{rid}", json={"remark": "second"})
    assert r.status_code == 200 and r.json()["remark"] == "second" and r.json()["name"] == "Test Five"
    assert adm.put(f"{A}/abscond/{rid}", json={"remark": "  "}).status_code == 422
    assert adm.put(f"{A}/abscond/not-an-id", json={"remark": "x"}).status_code == 404
    assert adm.put(f"{A}/abscond/000000000000000000000000", json={"remark": "x"}).status_code == 404
    assert get(adm, "/abscond")["rows"][0]["remark"] == "second"


def test_payroll_runs_from_the_21st_to_the_20th():
    assert admin.payroll_of(date(2026, 11, 20)) == "2026-11" and admin.payroll_of(date(2026, 11, 21)) == "2026-12"
    assert admin.payroll_of(date(2026, 12, 20)) == "2026-12" and admin.payroll_of(date(2026, 12, 21)) == "2027-01"
    assert admin.record_payroll("", "2026-11-25", None) == "2026-12" and admin.record_payroll("", "", None) == ""


def test_data_is_shown_one_payroll_at_a_time_current_by_default(adm):
    submit_as(adm, "T001")                                                          # last working date 1 Dec -> current payroll
    submit_as(adm, "T004")
    adm.col.update_one({"employee_id": "T004"}, {"$set": {"employee_details.last_working_date": "2026-11-10",
                                                         "approval.current_stage": "complete"}})
    p = get(adm, "/payrolls")
    assert p["current"] == "2026-12" and p["payrolls"][0] == {"id": "2026-12", "label": "21 Nov - 20 Dec 2026", "current": True}
    assert [x["id"] for x in p["payrolls"]][:3] == ["2026-12", "2026-11", "2026-10"] and len(p["payrolls"]) == 12
    now, before = get(adm, "/dashboard"), get(adm, "/dashboard?payroll=2026-11")
    assert now["total_exits"] == 1 and now["partners"][0]["name"] == "Partner A"
    assert before["total_exits"] == 1 and before["partners"][0]["name"] == "Partner B"
    assert get(adm, "/exits")["rows"] == [] and [r["empid"] for r in get(adm, "/exits?payroll=2026-11")["rows"]] == ["T004"]
    r = get(adm, "/exits/excel?payroll=2026-11")
    assert "Employee_Exit_Details_2026-11.xlsx" in r.headers["content-disposition"]
    assert load_workbook(io.BytesIO(r.content)).active.max_row == 2
    adm.col.update_one({"employee_id": "T001"}, {"$set": {"employee_details.last_working_date": "2025-01-05"}})
    assert get(adm, "/payrolls")["payrolls"][-1]["id"] == "2025-01"                  # an old payroll with a record stays selectable
    adm.as_user("ADM1")
    assert adm.get(f"{A}/dashboard?payroll=2026-13").status_code == 422


def test_abscond_cannot_be_added_for_anyone_who_filled_the_exit_form(adm):
    adm.as_user("T001")
    assert adm.post(f"{U}/draft", json={}).status_code == 200                        # a draft is not a submitted form
    assert get(adm, "/abscond/lookup/T001")["exit_form_filled"] is False
    fid = submit_as(adm, "T001")
    for stage in ("submitted", "reporting manager done", "it done", "complete"):     # blocked at every stage
        if stage == "reporting manager done":
            manager_pass(adm, fid)
        elif stage == "it done":
            it_pass(adm, fid)
        elif stage == "complete":
            hr_pass(adm, fid)
        assert get(adm, "/abscond/lookup/t001")["exit_form_filled"] is True, stage
        r = add(adm, empid=" t001 ", name="Anything", remark="x")
        assert r.status_code == 409 and "submitted the exit form" in r.json()["detail"], stage
    assert repo.abscond.count_documents({}) == 0
    assert add(adm, empid="T004", remark="x").status_code == 201                    # no exit form: can be added


def test_master_excel_has_every_payroll_in_two_sheets(adm):
    fid = submit_as(adm, "T001")
    manager_pass(adm, fid)
    it_pass(adm, fid)
    hr_pass(adm, fid)                                                               # completed, payroll 2026-12
    submit_as(adm, "T004")                                                          # not complete: not in the file
    assert add(adm, empid="T005", remark="gone").status_code == 201
    assert add(adm, empid="ZZ9", name="Manual", remark="y").status_code == 201
    for code, day in (("T005", datetime(2026, 10, 5)), ("ZZ9", datetime(2026, 11, 5))):   # added in earlier payrolls
        repo.abscond.update_one({"empid": code}, {"$set": {"added_at": day}})
    r = get(adm, "/master/excel")
    assert "Exit_Management_Master_2026-12-01.xlsx" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Dashboard", "Employee Exit Details", "Abscond Details"]
    board, exits, gone = ([[c.value for c in row] for row in wb[name].iter_rows()] for name in wb.sheetnames)
    assert board[0][0] == "Counts by Payroll" and board[1][:3] == ["PAYROLL", "TOTAL EMPLOYEE EXIT", "ABSCOND COUNT"]
    assert [r[:3] for r in board[2:6]] == [["21 Nov - 20 Dec 2026", 2, 0], ["21 Oct - 20 Nov 2026", 0, 1],
                                           ["21 Sep - 20 Oct 2026", 0, 1], ["TOTAL", 2, 2]]
    assert board[7][0] == "Resignations by Partner and Reporting Manager"
    assert board[8] == ["PAYROLL", "PARTNER", "REPORTING MANAGER", "EMPLOYEES"]
    assert board[9:] == [["21 Nov - 20 Dec 2026", "Partner A", "Boss One", 1], ["21 Nov - 20 Dec 2026", "Partner B", "Manager Two", 1]]
    assert exits[0] == ["PAYROLL", "EMP CODE", "EMP NAME", "REPORTING MANAGER", "PARTNER", "RESIGNATION DATE", "LAST WORKING DATE"]
    assert [x[:2] for x in exits[1:]] == [["21 Nov - 20 Dec 2026", "T001"]]
    assert gone[0] == ["PAYROLL", "EMP CODE", "EMP NAME", "REPORTING MANAGER", "PARTNER", "JOINING DATE", "ABSCOND DATE", "REMARK"]
    assert [(x[0], x[1], x[-1]) for x in gone[1:]] == [("21 Oct - 20 Nov 2026", "ZZ9", "y"), ("21 Sep - 20 Oct 2026", "T005", "gone")]
    adm.as_user("T001")
    assert adm.get(f"{A}/master/excel").status_code == 403


def test_abscond_date_is_typed_by_the_admin(adm):
    assert add(adm, empid="T005", joining_date="2025-01-10", abscond_date="2026-11-05", remark="gone").json()["payroll"] == "2026-11"
    assert add(adm, empid="T004", remark="gone").json()["payroll"] == "2026-12"      # no date: payroll of the day it was added
    assert add(adm, empid="ZZ9", name="M", abscond_date="31-31-2026", remark="x").status_code == 422
    assert add(adm, empid="ZZ9", name="M", joining_date="x", remark="x").status_code == 422
    assert add(adm, empid="ZZ9", name="M", joining_date="2026-11-10", abscond_date="2026-11-01", remark="x").status_code == 422
    (row,) = get(adm, "/abscond?payroll=2026-11")["rows"]
    assert row["empid"] == "T005" and row["abscond_date"] == "2026-11-05" and row["joining_date"] == "2024-06-15"   # from the record, not the typed date
    ws = load_workbook(io.BytesIO(get(adm, "/abscond/excel?payroll=2026-11").content)).active
    assert [c.value for c in ws[1]][-3:] == ["JOINING DATE", "ABSCOND DATE", "REMARK"] and ws.cell(row=2, column=6).value == "05-11-2026"


def test_joining_date_comes_from_the_records_or_is_typed(adm):
    EMPLOYEES["T005"]["Date of Joining"] = "15-03-2024"
    assert get(adm, "/abscond/lookup/T005")["joining_date"] == "2024-03-15"
    assert get(adm, "/abscond/lookup/ZZ9")["joining_date"] == ""
    assert add(adm, empid="T005", joining_date="2000-01-01", remark="x").json()["joining_date"] == "2024-03-15"   # the record wins
    assert add(adm, empid="ZZ9", name="M", joining_date="2026-02-03", remark="x").json()["joining_date"] == "2026-02-03"
