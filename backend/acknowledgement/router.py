# backend/acknowledgement/router.py
"""
ID Card acknowledgement, Welcome Kit acknowledgement and the ID Card Form.

An admin enters an e-mail address (any domain) and clicks Send; that person gets a mail with their own link to
a public page. No login: the page asks for a one-time code mailed to that same address, so a forwarded link is
not enough. A link accepts one answer only and never shows the answer back.

  Database "Acknowledgement": collections "ID_acknowledgement", "Welcomekit_acknowledgement", "ID_card_form"
  (photos of the ID Card Form in GridFS "ID_card_photos")
  One document per request: {email, token, status, responded_at, created_at, created_by, sent_at, sent_by}
    acknowledgements: status "pending" | "received" | "not_received", emp_code, received_date
    ID card form:     status "pending" | "submitted", name, reporting_partner, phone, date_of_joining,
                      emergency_contact, emp_code, blood_group, photo_id, photo_name
"""
import hashlib
import hmac
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

import gridfs
from bson import ObjectId
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel

from backend.access_manager.router import has_admin_module
from backend.acknowledgement import mailer
from backend.auth import get_current_user
from backend.database import acknowledgement_db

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


CODE_MINUTES = 10          # a mailed code works this long
CODE_WAIT_SECONDS = 60     # between two codes
CODE_TRIES = 5             # wrong guesses per code
CODES_PER_DAY = 10         # per link; "Send again" by an admin starts the count afresh
ACCESS_HOURS = 2           # after the right code, time to fill in the form


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _masked(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:2]}{'*' * max(len(name) - 2, 3)}@{domain}"


def _require_access(doc, key: str) -> None:
    """The submit needs the key handed out for the right code."""
    expires = doc.get("access_expires")
    if expires and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if not (key and doc.get("access_hash") and hmac.compare_digest(_hash(key), doc["access_hash"])
            and expires and expires > datetime.now(timezone.utc)):
        raise HTTPException(401, "Please enter the one-time code again")


def _emp_code(value: Optional[str]) -> str:
    code = " ".join((value or "").split()).upper()
    if not EMP_CODE_RE.match(code):
        raise HTTPException(400, "Enter your employee code (for example JHS1234)")
    return code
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


@router.get("/admin/{kind}")
def list_requests(kind: str, _: str = Depends(require_admin)):
    _, coll = _kind(kind)
    return {"rows": [{
        "email": d.get("email", ""), "status": d.get("status", "pending"),
        "received_date": d.get("received_date") or "",
        "id": str(d["_id"]), "emp_code": d.get("emp_code", ""),
        **({k: d.get(k, "") for k in ("name", "reporting_partner", "phone", "date_of_joining",
                                      "emergency_contact", "blood_group", "photo_name")} if kind == FORM else {}),
        "sent_at": _iso(d.get("sent_at")), "sent_by": d.get("sent_by", ""),
        "responded_at": _iso(d.get("responded_at")),
    } for d in coll.find({}).sort("sent_at", -1)]}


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
        {"$set": {"sent_at": now, "sent_by": who, "codes_today": 0},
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
    return {"item": item, "email": _masked(doc.get("email", "")), "status": doc.get("status", "pending"),
            "blood_groups": BLOOD_GROUPS, "today": datetime.now(_IST).date().isoformat()}


@router.post("/form/{kind}/{token}/code")
def request_code(kind: str, token: str):
    item, coll, doc = _request_doc(kind, token)
    if doc.get("status") != "pending":
        raise HTTPException(409, "Your answer has already been recorded")
    now = datetime.now(timezone.utc)
    today = datetime.now(_IST).date().isoformat()
    used = doc.get("codes_today", 0) if doc.get("codes_day") == today else 0
    if used >= CODES_PER_DAY:
        raise HTTPException(429, "Too many codes today. Try again tomorrow or ask HR to send the link again.")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    # Claiming the slot in the update itself stops two clicks sending two codes.
    claimed = coll.update_one(
        {"token": token, "$or": [{"code_sent_at": None},
                                 {"code_sent_at": {"$lte": now - timedelta(seconds=CODE_WAIT_SECONDS)}}]},
        {"$set": {"code_sent_at": now, "code_hash": _hash(token + code), "code_tries": 0,
                  "code_expires": now + timedelta(minutes=CODE_MINUTES), "codes_day": today, "codes_today": used + 1}})
    if not claimed.matched_count:
        raise HTTPException(429, "A code was just sent. Wait a minute before asking for another.")
    error = mailer.send_code(doc["email"], item, code, CODE_MINUTES)
    if error:
        coll.update_one({"token": token}, {"$set": {"code_sent_at": None, "code_hash": None, "codes_today": used}})
        raise HTTPException(502, "The code could not be mailed. Please try again.")
    return {"success": True, "email": _masked(doc["email"])}


class CodeBody(BaseModel):
    code: str


@router.post("/form/{kind}/{token}/verify")
def verify_code(kind: str, token: str, body: CodeBody):
    _, coll, _doc = _request_doc(kind, token)
    now = datetime.now(timezone.utc)
    live = {"token": token, "status": "pending", "code_expires": {"$gt": now}, "code_tries": {"$lt": CODE_TRIES}}
    # Count the try before comparing, so parallel guesses cannot get past the limit.
    if not coll.update_one(live, {"$inc": {"code_tries": 1}}).matched_count:
        raise HTTPException(400, "That code has expired. Ask for a new one.")
    stored = (coll.find_one({"token": token}) or {}).get("code_hash") or ""
    if not hmac.compare_digest(_hash(token + body.code.strip()), stored):
        raise HTTPException(400, "Wrong code")
    key = secrets.token_urlsafe(32)
    coll.update_one({"token": token}, {"$set": {
        "access_hash": _hash(key), "access_expires": now + timedelta(hours=ACCESS_HOURS),
        "code_hash": None, "code_expires": None}})
    return {"key": key}


@router.post("/form/id-card-form/{token}")
def submit_id_card_form(token: str,
                        name: str = Form(""), reporting_partner: str = Form(""), phone: str = Form(""),
                        date_of_joining: str = Form(""), emergency_contact: str = Form(""),
                        emp_code: str = Form(""), blood_group: str = Form(""),
                        photo: Optional[UploadFile] = File(None),
                        x_access_key: str = Header("")):
    _, coll, doc = _request_doc(FORM, token)
    if doc.get("status") != "pending":
        raise HTTPException(409, "Your answer has already been recorded")
    _require_access(doc, x_access_key)

    values = {"name": " ".join(name.split()), "reporting_partner": " ".join(reporting_partner.split())}
    for key, label in (("name", "your name"), ("reporting_partner", "your reporting partner")):
        if not values[key] or len(values[key]) > 100:
            raise HTTPException(400, f"Enter {label}")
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
    result = coll.update_one(
        {"token": token, "status": "pending"},
        {"$set": {**values, "status": "submitted", "photo_id": photo_id, "photo_name": filename,
                  "responded_at": datetime.now(timezone.utc)}})
    if not result.matched_count:                      # two submissions at once: the first one wins
        _photos().delete(photo_id)
        raise HTTPException(409, "Your answer has already been recorded")
    return {"success": True}


class AnswerBody(BaseModel):
    received: bool
    emp_code: str = ""
    received_date: Optional[str] = None        # YYYY-MM-DD, required when received


@router.post("/form/{kind}/{token}")
def submit_form(kind: str, token: str, body: AnswerBody, x_access_key: str = Header("")):
    _, coll, doc = _request_doc(kind, token)
    if kind == FORM:
        raise HTTPException(400, "Fill in the whole ID card form")
    if doc.get("status") != "pending":
        raise HTTPException(409, "Your answer has already been recorded")
    _require_access(doc, x_access_key)
    emp_code = _emp_code(body.emp_code)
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
                  "received_date": received_date, "emp_code": emp_code, "responded_at": datetime.now(timezone.utc)}})
    if not result.matched_count:
        raise HTTPException(409, "Your answer has already been recorded")
    return {"success": True}
