# backend/acknowledgement/router.py
"""
ID Card acknowledgement, Welcome Kit acknowledgement and the ID Card Form.

An admin enters an e-mail address (any domain) and clicks Send; that person gets a mail with their own link to
a public page. No login: the long random token in the link is the key, a link accepts one answer only, and it
never shows the answer back.

  Database "Acknowledgement": collections "ID_acknowledgement", "Welcomekit_acknowledgement", "ID_card_form"
  (photos of the ID Card Form in GridFS "ID_card_photos", the virtual ID cards made from them in "ID_cards")
  One document per request: {email, token, status, responded_at, created_at, created_by, sent_at, sent_by}
    acknowledgements: status "pending" | "received" | "not_received", emp_code, reporting_partner, received_date
    ID card form:     status "pending" | "submitted", name, reporting_partner, phone, date_of_joining,
                      emergency_contact, emp_code, blood_group, photo_id, photo_name
"""
import base64
import logging
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

import gridfs
from bson import ObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel

from backend.access_manager.router import has_admin_module
from backend.acknowledgement import excel, form_pdf, id_card, mailer
from backend.auth import get_current_user
from backend.database import acknowledgement_db
from backend.kyc_form.router import PARTNERS      # the firm's partners, as on the KYC form

log = logging.getLogger("acknowledgement")
router = APIRouter(prefix="/acknowledgement", tags=["Acknowledgement"])

# URL key -> (name shown to people, collection)
KINDS = {
    "id-card":     ("ID Card",     acknowledgement_db["ID_acknowledgement"]),
    "welcome-kit": ("Welcome Kit", acknowledgement_db["Welcomekit_acknowledgement"]),
    "id-card-form": ("ID Card Form", acknowledgement_db["ID_card_form"]),
}
FORM = "id-card-form"
BLOOD_GROUPS = ["O+", "O-", "AB+", "AB-", "B+", "B-", "A+", "A-"]
# A code such as JHS1485: letters / digits with at least one digit, so a designation typed here is refused.
EMP_CODE_RE = re.compile(r"^(?=.*\d)[A-Z0-9][A-Z0-9 /_-]{1,19}$")
PHONE_RE = re.compile(r"^\+?\d{10,15}$")
MAX_PHOTO = 10 * 1024 * 1024
# extension -> (content type, how the file must start)
PHOTO_TYPES = {
    "jpg": ("image/jpeg", (b"\xff\xd8\xff",)), "jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
    "png": ("image/png", (b"\x89PNG",)), "webp": ("image/webp", (b"RIFF",)),
    "heic": ("image/heic", ()), "pdf": ("application/pdf", (b"%PDF",)),
    "doc": ("application/msword", (b"\xd0\xcf\x11\xe0",)),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", (b"PK",)),
}


def _photos():
    return gridfs.GridFS(acknowledgement_db, collection="ID_card_photos")


def _cards():
    return gridfs.GridFS(acknowledgement_db, collection="ID_cards")


def _store_card(values: dict, photo: Optional[bytes]):
    """Make the virtual ID card from the form's answers and keep the PDF in GridFS -> (file id, pdf) or (None, None).
    A card that cannot be made never stops the form from being saved: the admin can make it again later."""
    try:
        pdf = id_card.build_pdf(values, photo)
        name = "IDCard_" + re.sub(r"[^A-Za-z0-9]+", "_", f"{values.get('emp_code')}_{values.get('name')}") + ".pdf"
        return _cards().put(pdf, filename=name, contentType="application/pdf"), pdf
    except Exception:
        log.exception("ID card could not be made")
        return None, None


def _card_pdf(doc) -> bytes:
    """The stored card of a submitted form; made now (and kept) when it is missing, as for forms filled in before cards existed."""
    if doc.get("card_id"):
        try:
            return _cards().get(doc["card_id"]).read()
        except gridfs.errors.NoFile:
            pass
    photo = None
    if doc.get("photo_id"):
        try:
            photo = _photos().get(doc["photo_id"]).read()
        except gridfs.errors.NoFile:
            pass
    card_id, pdf = _store_card(doc, photo)
    if not pdf:
        raise HTTPException(500, "The ID card could not be made")
    KINDS[FORM][1].update_one({"_id": doc["_id"]}, {"$set": {"card_id": card_id}})
    return pdf


def _submitted(request_id: str):
    doc = KINDS[FORM][1].find_one({"_id": ObjectId(request_id)}) if ObjectId.is_valid(request_id) else None
    if not doc or doc.get("status") != "submitted":
        raise HTTPException(404, "ID card not found")
    return doc


def _partner(value: Optional[str]) -> str:
    value = " ".join((value or "").split())
    if value not in PARTNERS:
        raise HTTPException(400, "Choose your reporting partner")
    return value


def _emp_code(value: Optional[str]) -> str:
    code = " ".join((value or "").split()).upper()
    if not EMP_CODE_RE.match(code):
        raise HTTPException(400, "Enter your employee code (for example JHS1234)")
    return code
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
_IST = timezone(timedelta(hours=5, minutes=30))


def _kind(kind: str):
    if kind not in KINDS:
        raise HTTPException(404, "Unknown acknowledgement type")
    return KINDS[kind]


def is_acknowledgement_admin(empid: str) -> bool:
    return has_admin_module(empid, "acknowledgement")


def require_admin(current_user: str = Depends(get_current_user)) -> str:
    if not is_acknowledgement_admin(current_user):
        raise HTTPException(403, "Acknowledgement admin access required")
    return current_user.strip().upper()


def _iso(value) -> str:
    """Mongo gives back naive UTC datetimes; mark them so the browser shows local time."""
    return value.replace(tzinfo=timezone.utc).isoformat() if value else ""


# ── admin ────────────────────────────────────────────────────────────────────

@router.get("/admin/access-check")
def access_check(current_user: str = Depends(get_current_user)):
    return {"is_admin": is_acknowledgement_admin(current_user)}


def _range(start: Optional[str], end: Optional[str]):
    """The chosen days (both included, India time) as UTC times; either end may be left open."""
    try:
        first = date.fromisoformat(start) if start else None
        last = date.fromisoformat(end) if end else None
    except ValueError:
        raise HTTPException(400, "Choose valid dates")
    if first and last and last < first:
        raise HTTPException(400, "The end date is before the start date")
    low = datetime(first.year, first.month, first.day, tzinfo=_IST).astimezone(timezone.utc) if first else None
    nxt = last + timedelta(days=1) if last else None
    high = datetime(nxt.year, nxt.month, nxt.day, tzinfo=_IST).astimezone(timezone.utc) if nxt else None
    return low, high


def _label(start: Optional[str], end: Optional[str]) -> str:
    return f"{start or 'start'}_to_{end or 'today'}" if (start or end) else "All"


def _sent_between(low, high):
    """Mongo filter on the day a request was first sent."""
    span = {**({"$gte": low} if low else {}), **({"$lt": high} if high else {})}
    return {"created_at": span} if span else {}


@router.get("/admin/combined/excel")
def download_combined(start: Optional[str] = None, end: Optional[str] = None, _: str = Depends(require_admin)):
    """One workbook, two sheets: the ID Card Form requests and the ID Card acknowledgements, each with its own columns."""
    low, high = _range(start, end)
    form_coll, ack_coll = KINDS[FORM][1], KINDS["id-card"][1]
    query = _sent_between(low, high)
    data = excel.build_two_sheets(list(form_coll.find(query).sort("created_at", 1)), list(ack_coll.find(query).sort("created_at", 1)),
                                  list(form_coll.find({})), list(ack_coll.find({})))
    return Response(data, media_type=XLSX, headers={
        "Content-Disposition": f"attachment; filename=ID_Card_Form_and_Acknowledgement_{_label(start, end)}.xlsx"})


@router.get("/admin/{kind}/excel")
def download_excel(kind: str, start: Optional[str] = None, end: Optional[str] = None, _: str = Depends(require_admin)):
    """Every request of the tab, or only those first sent from `start` to `end` (YYYY-MM-DD, both included)."""
    item, coll = _kind(kind)
    data = excel.build(item, list(coll.find(_sent_between(*_range(start, end))).sort("created_at", 1)), kind == FORM)
    label = item.replace(" ", "_") + ("_Acknowledgement" if kind != FORM else "") + "_" + _label(start, end)
    return Response(data, media_type=XLSX, headers={"Content-Disposition": f"attachment; filename={label}.xlsx"})


@router.get("/admin/{kind}")
def list_requests(kind: str, _: str = Depends(require_admin)):
    _, coll = _kind(kind)
    return {"rows": [{
        "email": d.get("email", ""), "status": d.get("status", "pending"),
        "received_date": d.get("received_date") or "",
        "id": str(d["_id"]), "emp_code": d.get("emp_code", ""), "reporting_partner": d.get("reporting_partner", ""),
        **({k: d.get(k, "") for k in ("name", "phone", "date_of_joining",
                                      "emergency_contact", "blood_group", "photo_name")} if kind == FORM else {}),
        "sent_at": _iso(d.get("sent_at")), "sent_by": d.get("sent_by", ""),
        "responded_at": _iso(d.get("responded_at")),
    } for d in coll.find({}).sort("sent_at", -1)]}


@router.get("/admin/id-card-form/card/{request_id}")
def download_card(request_id: str, _: str = Depends(require_admin)):
    doc = _submitted(request_id)
    name = "IDCard_" + re.sub(r"[^A-Za-z0-9]+", "_", f"{doc.get('emp_code')}_{doc.get('name')}")
    return Response(_card_pdf(doc), media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename={name}.pdf"})


@router.get("/admin/id-card-form/card/{request_id}/image/{side}")
def card_image(request_id: str, side: str, _: str = Depends(require_admin)):
    if side not in ("front", "back"):
        raise HTTPException(404, "ID card not found")
    return Response(id_card.render_png(_card_pdf(_submitted(request_id)), 0 if side == "front" else 1),
                    media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/admin/id-card-form/photo/{request_id}")
def download_photo(request_id: str, _: str = Depends(require_admin)):
    doc = KINDS[FORM][1].find_one({"_id": ObjectId(request_id)}) if ObjectId.is_valid(request_id) else None
    if not doc or not doc.get("photo_id"):
        raise HTTPException(404, "Photo not found")
    name = doc.get("photo_name") or "photo"
    ctype = PHOTO_TYPES.get(name.rsplit(".", 1)[-1].lower(), ("application/octet-stream",))[0]
    return Response(_photos().get(doc["photo_id"]).read(), media_type=ctype, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        "X-Content-Type-Options": "nosniff"})


def _site(request: Request) -> str:
    """The site the link must open: the one the admin is sending from, because the request is only saved in
    that site's database. APP_BASE_URL is not used: staging and production share it. ACK_BASE_URL overrides."""
    fixed = os.getenv("ACK_BASE_URL", "").strip().rstrip("/")
    origin = request.headers.get("origin", "").strip().rstrip("/")
    if fixed:
        return fixed
    if re.match(r"^https?://[A-Za-z0-9.-]+(:\d+)?$", origin):
        return origin
    return str(request.base_url).rstrip("/")


@router.get("/admin/id-card-form/pdf/{request_id}")
def download_form(request_id: str, _: str = Depends(require_admin)):
    doc = KINDS[FORM][1].find_one({"_id": ObjectId(request_id)}) if ObjectId.is_valid(request_id) else None
    if not doc or doc.get("status") != "submitted":
        raise HTTPException(404, "Form not found")
    return Response(form_pdf.build_pdf(doc), media_type="application/pdf",
                    headers={"Content-Disposition": "attachment; filename=id-card-form.pdf"})


class SendBody(BaseModel):
    email: str


@router.post("/admin/{kind}/send")
def send_request(kind: str, body: SendBody, request: Request, who: str = Depends(require_admin)):
    item, coll = _kind(kind)
    email = body.email.strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid e-mail address")

    # Sending again before an answer re-uses the same request and link; after an answer it starts a new one.
    doc = coll.find_one({"email": email, "status": "pending"})
    token = doc["token"] if doc else secrets.token_urlsafe(32)
    base = _site(request)
    error = mailer.send(email, item, f"{base}/acknowledge/{kind}/{token}")
    if error:
        raise HTTPException(502, error)

    now = datetime.now(timezone.utc)
    coll.update_one(
        {"token": token},
        {"$set": {"sent_at": now, "sent_by": who},
         "$setOnInsert": {"email": email, "status": "pending", "created_at": now, "created_by": who}},
        upsert=True)
    return {"success": True, "email": email}


# ── public (the link in the mail) ────────────────────────────────────────────

def _request_doc(kind: str, token: str):
    item, coll = _kind(kind)
    doc = coll.find_one({"token": token})
    if not doc:
        raise HTTPException(404, "This link is not valid")
    return item, coll, doc


@router.get("/form/{kind}/{token}")
def get_form(kind: str, token: str):
    item, _, doc = _request_doc(kind, token)
    return {"item": item, "email": doc.get("email", ""), "status": doc.get("status", "pending"),
            "blood_groups": BLOOD_GROUPS, "partners": PARTNERS, "today": datetime.now(_IST).date().isoformat()}


@router.post("/form/id-card-form/{token}")
def submit_id_card_form(token: str,
                        name: str = Form(""), reporting_partner: str = Form(""), phone: str = Form(""),
                        date_of_joining: str = Form(""), emergency_contact: str = Form(""),
                        emp_code: str = Form(""), blood_group: str = Form(""),
                        photo: Optional[UploadFile] = File(None)):
    _, coll, doc = _request_doc(FORM, token)
    if doc.get("status") != "pending":
        raise HTTPException(409, "Your answer has already been recorded")

    values = {"name": " ".join(name.split()), "reporting_partner": _partner(reporting_partner)}
    if not values["name"] or len(values["name"]) > 100:
        raise HTTPException(400, "Enter your name")
    for key, raw, label in (("phone", phone, "phone number"), ("emergency_contact", emergency_contact,
                                                               "emergency contact number")):
        values[key] = re.sub(r"[\s()-]", "", raw)
        if not PHONE_RE.match(values[key]):
            raise HTTPException(400, f"Enter a valid {label}")
    try:
        values["date_of_joining"] = date.fromisoformat(date_of_joining).isoformat()
    except ValueError:
        raise HTTPException(400, "Enter your date of joining")
    values["emp_code"] = _emp_code(emp_code)
    if blood_group not in BLOOD_GROUPS:
        raise HTTPException(400, "Choose your blood group")
    values["blood_group"] = blood_group

    filename = os.path.basename((photo.filename or "") if photo else "").replace("\\", "_")[-120:]
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in PHOTO_TYPES:
        raise HTTPException(400, "Upload your passport size photo (JPG, PNG, WEBP, HEIC, PDF or Word)")
    data = photo.file.read(MAX_PHOTO + 1)
    if len(data) > MAX_PHOTO:
        raise HTTPException(400, "The photo must be 10 MB or smaller")
    starts = PHOTO_TYPES[ext][1]
    if not data or (starts and not data.startswith(starts)):
        raise HTTPException(400, "That file does not look like a " + ext.upper() + " file")

    photo_id = _photos().put(data, filename=filename, contentType=PHOTO_TYPES[ext][0])
    card_id, card = _store_card(values, data)
    result = coll.update_one(
        {"token": token, "status": "pending"},
        {"$set": {**values, "status": "submitted", "photo_id": photo_id, "photo_name": filename, "card_id": card_id,
                  "responded_at": datetime.now(timezone.utc)}})
    if not result.matched_count:                      # two submissions at once: the first one wins
        _photos().delete(photo_id)
        if card_id:
            _cards().delete(card_id)
        raise HTTPException(409, "Your answer has already been recorded")
    # The card is mailed to the address the link was sent to. A mail problem never undoes the submission.
    if card:
        problem = mailer.send_card(doc["email"], values["name"], card, "IDCard_" + re.sub(r"[^A-Za-z0-9]+", "_", f"{values['emp_code']}_{values['name']}") + ".pdf")
        coll.update_one({"token": token}, {"$set": {"card_mailed_at": datetime.now(timezone.utc)} if not problem else {"card_mail_error": problem}})
    # The person sees the card they just made; it is not available again through the link.
    shown = {}
    if card:
        try:
            shown = {"card": {side: "data:image/png;base64," + base64.b64encode(id_card.render_png(card, i, 2.5)).decode()
                              for i, side in enumerate(("front", "back"))}}
        except Exception:
            log.exception("ID card preview could not be made")
    return {"success": True, **shown}


class AnswerBody(BaseModel):
    received: bool
    emp_code: str = ""
    reporting_partner: str = ""
    received_date: Optional[str] = None        # YYYY-MM-DD, required when received


@router.post("/form/{kind}/{token}")
def submit_form(kind: str, token: str, body: AnswerBody):
    _, coll, _doc = _request_doc(kind, token)
    if kind == FORM:
        raise HTTPException(400, "Fill in the whole ID card form")
    emp_code = _emp_code(body.emp_code)
    partner = _partner(body.reporting_partner)
    received_date = None
    if body.received:
        try:
            d = date.fromisoformat(body.received_date or "")
        except ValueError:
            raise HTTPException(400, "Enter the date you received it")
        if d > datetime.now(_IST).date():
            raise HTTPException(400, "The date received cannot be in the future")
        received_date = d.isoformat()
    # The status filter makes the first answer final, even if two arrive together.
    result = coll.update_one(
        {"token": token, "status": "pending"},
        {"$set": {"status": "received" if body.received else "not_received",
                  "received_date": received_date, "emp_code": emp_code, "reporting_partner": partner,
                  "responded_at": datetime.now(timezone.utc)}})
    if not result.matched_count:
        raise HTTPException(409, "Your answer has already been recorded")
    return {"success": True}
