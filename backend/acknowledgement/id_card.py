# backend/acknowledgement/id_card.py
"""
The virtual ID card made from a filled ID Card Form: a two page PDF (front, back) in the firm's card layout, 84.9 x 54 mm.
Front: logo, a blue panel with the photo, name, employee code, blood group, contact numbers and date of joining, and the
office address. Back: the four rules of use between two red bands. Built with fpdf2's standard fonts, which cover Latin
text only: another script in a name shows as "?". PNG previews are rendered from that PDF.
"""
import os
import threading
from datetime import date
from io import BytesIO
from typing import Optional

from fpdf import FPDF
from PIL import Image, ImageOps

W, H = 240.75, 153.0                        # points, the size of the card
BLUE, RED, WHITE = (32, 89, 133), (203, 25, 68), (255, 255, 255)
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "jhs_logo.png")
PHOTO = (15.25, 35.25, 54.25, 64.25)        # x, y, width, height of the photo box
ADDRESS = ["JHS Office",
           "B Wing 4th Floor, Unit No 406 to 410, Navkar Chambers, A K Road, Nr. Marol Naka Metro Station, Andheri East,",
           "Mumbai 400 059. Phone Nos. 8097093034/8097095059"]
RULES = [["This card must always be displayed & produced on demand for", "inspection."],
         ["This card should be returned to the HR department on cessation of", "employment."],
         ["Loss or theft of card must be immediately reported to HR."],
         ["If found, please return it to the Office Address."]]


def _t(value) -> str:
    return str(value or "").encode("latin-1", "replace").decode("latin-1")


def blood_group(value: str) -> str:
    """B+ -> B+ve, as the card prints it."""
    value = (value or "").strip()
    return value + "ve" if value[-1:] in "+-" and value else value


def ordinal(day: int) -> str:
    return "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def prepare_photo(data: Optional[bytes]) -> Optional[bytes]:
    """The photo cropped to the card's photo box, as a JPEG; None when the file is not an image Pillow reads
    (HEIC, PDF, Word): the card then shows an empty box."""
    if not data:
        return None
    try:
        img = ImageOps.exif_transpose(Image.open(BytesIO(data)))
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            img = Image.new("RGB", rgba.size, "white")
            img.paste(rgba, mask=rgba.split()[3])
        img = ImageOps.fit(img.convert("RGB"), (int(PHOTO[2] * 8), int(PHOTO[3] * 8)), Image.LANCZOS, centering=(0.5, 0.3))
        out = BytesIO()
        img.save(out, "JPEG", quality=92)
        return out.getvalue()
    except Exception:
        return None


def _fit(pdf: FPDF, text: str, size: float, width: float) -> float:
    """Largest size up to `size` at which the bold text is no wider than `width`."""
    pdf.set_font("Helvetica", "B", size)
    w = pdf.get_string_width(text)
    if w > width:
        size = size * width / w
        pdf.set_font("Helvetica", "B", size)          # the font stays set, so the caller can measure the text
    return size


def _text(pdf: FPDF, x: float, centre_y: float, text: str, size: float) -> float:
    pdf.set_font("Helvetica", "B", size)
    pdf.text(x, centre_y + size * 0.35, text)
    return x + pdf.get_string_width(text)


def build_pdf(data: dict, photo: Optional[bytes]) -> bytes:
    """data: name, emp_code, blood_group, phone, emergency_contact, date_of_joining (YYYY-MM-DD)."""
    pdf = FPDF(unit="pt", format=(W, H))
    pdf.set_auto_page_break(False)
    pdf.set_margins(0, 0, 0)
    pdf.set_title(_t(f"ID Card - {data.get('name')} ({data.get('emp_code')})"))

    # ── front ──
    pdf.add_page()
    pdf.image(LOGO, x=65.5, y=1.0, w=111)
    pdf.set_fill_color(*BLUE)
    pdf.rect(1, 24, W - 1, 101.75, "F")
    pdf.set_fill_color(*WHITE)
    pdf.rect(*PHOTO, "F")
    jpg = prepare_photo(photo)
    if jpg:
        pdf.image(BytesIO(jpg), x=PHOTO[0], y=PHOTO[1], w=PHOTO[2], h=PHOTO[3])
    pdf.set_text_color(*WHITE)
    centre = PHOTO[0] + PHOTO[2] / 2
    for line, y in ((_t(data.get("name")), 106.75), (_t(f"Emp Code : {data.get('emp_code')}"), 115.5)):
        size = _fit(pdf, line, 8.2, 70)
        _text(pdf, centre - pdf.get_string_width(line) / 2, y, line, size)

    label_size = _fit(pdf, "Emergency Contact No :", 8.4, 69.25)
    value_size = label_size
    pdf.set_draw_color(*WHITE)
    pdf.set_line_width(0.5)
    rows = [("Blood Group :", _t(blood_group(data.get("blood_group"))), 44, 135.75),
            ("Personal Contact No :", _t(data.get("phone")), 65.25, 160),
            ("Emergency Contact No :", _t(data.get("emergency_contact")), 85, 168.75)]
    for label, value, y, vx in rows:
        _text(pdf, 87.5, y, label, label_size)
        _text(pdf, vx, y, value, value_size)
    for y in (55.75, 75, 97.5):
        pdf.line(87, y, 221.75, y)
    _text(pdf, 87.5, 107.5, "Date of Joining :", label_size)
    try:
        d = date.fromisoformat(data.get("date_of_joining") or "")
        x = _text(pdf, 145.5, 107.5, str(d.day), value_size)
        x = _text(pdf, x + 0.3, 107.5 - value_size * 0.3, ordinal(d.day), value_size * 0.6)
        _text(pdf, x + 0.5, 107.5, d.strftime("%b %Y"), value_size)
    except ValueError:
        pass
    pdf.set_text_color(*BLUE)
    for line, y in zip(ADDRESS, (133.25, 139.5, 144.75)):
        size = _fit(pdf, line, 4.3, 232)
        _text(pdf, W / 2 - pdf.get_string_width(line) / 2, y, line, size)

    # ── back ──
    pdf.add_page()
    pdf.set_fill_color(*RED)
    pdf.rect(0, 0, W, 25.75, "F")
    pdf.rect(0, 127.75, W, H - 127.75, "F")
    pdf.set_text_color(*BLUE)
    size = min(_fit(pdf, line, 7.8, 213) for lines in RULES for line in lines)
    y = 50.75
    for lines in RULES:
        pdf.set_fill_color(*BLUE)
        pdf.ellipse(9.6, y - 0.9, 1.8, 1.8, "F")
        for line in lines:
            _text(pdf, 18.75, y, line, size)
            y += 9.9
    return bytes(pdf.output())


# pdfium is not thread-safe: two renders at once (the admin preview asks for both sides together, and the
# server runs requests in parallel threads) crash the whole process. One render at a time.
_RENDER = threading.Lock()


def render_png(pdf_bytes: bytes, page: int = 0, scale: float = 4) -> bytes:
    """One side of the card as a PNG (scale 4 = 963 x 612 pixels)."""
    import pypdfium2 as pdfium          # imported here so a server without it still starts; only the preview image needs it
    with _RENDER:
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            out = BytesIO()
            doc[page].render(scale=scale).to_pil().convert("RGB").save(out, "PNG")
            return out.getvalue()
        finally:
            doc.close()
