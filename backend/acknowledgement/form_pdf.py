# backend/acknowledgement/form_pdf.py
"""
PDF of one person's filled ID Card Form, for HR to download. The photo is downloaded separately and is not inside.
Built with fpdf2's standard fonts,   which cover Latin text: any other character is shown as "?".
"""
from datetime import date, timedelta, timezone

from fpdf import FPDF
from fpdf.enums import XPos, YPos

IST = timezone(timedelta(hours=5, minutes=30))
FIELDS = [("name", "Name"), ("reporting_partner", "Reporting partner"), ("phone", "Phone number"),
          ("date_of_joining", "Date of joining"), ("emergency_contact", "Emergency contact number"),
          ("emp_code", "Employee code"), ("blood_group", "Blood group"), ("email", "E-mail")]


def _t(value) -> str:
    return str(value or "-").encode("latin-1", "replace").decode("latin-1")


def build_pdf(doc: dict) -> bytes:
    pdf = FPDF(format="A4")
    pdf.set_title(_t(f"ID Card Form - {doc.get('name')} ({doc.get('emp_code')})"))
    pdf.add_page()
    pdf.set_fill_color(79, 70, 229)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 14, "  JHS Associates - ID Card Form", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(5)

    pdf.set_draw_color(225, 232, 237)
    pdf.set_font("Helvetica", "", 11)
    with pdf.table(col_widths=(70, 120), text_align="LEFT", line_height=9, borders_layout="HORIZONTAL_LINES",
                   first_row_as_headings=False) as table:
        for key, label in FIELDS:
            value = doc.get(key)
            if key == "date_of_joining" and value:
                value = date.fromisoformat(value).strftime("%d %b %Y")
            row = table.row()
            pdf.set_text_color(107, 114, 128)
            row.cell(label)
            pdf.set_text_color(31, 41, 55)
            row.cell(_t(value))

    submitted = doc.get("responded_at")
    if submitted:
        if submitted.tzinfo is None:
            submitted = submitted.replace(tzinfo=timezone.utc)
        pdf.ln(5)
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(107, 114, 128)
        pdf.cell(0, 6, "Submitted " + submitted.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"))
    return bytes(pdf.output())
