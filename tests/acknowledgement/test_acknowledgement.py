"""Acknowledgement module: mongomock (see tests/conftest.py), Microsoft Graph replaced by a recorder."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.acknowledgement import mailer, router as ack
from backend.auth import get_current_user


CARD_MAILS = []      # (to, name, pdf, file name) of every "your ID card is ready" mail


@pytest.fixture
def env(monkeypatch):
    for _, coll in ack.KINDS.values():
        coll.delete_many({})
    sent = []
    CARD_MAILS.clear()
    monkeypatch.setattr(mailer, "send", lambda to, item, url: sent.append((to, item, url)) or "")
    monkeypatch.setattr(mailer, "send_card", lambda to, name, pdf, filename: CARD_MAILS.append((to, name, pdf, filename)) or "")
    monkeypatch.setattr(ack, "has_admin_module", lambda empid, key: empid == "JHS1")
    monkeypatch.delenv("ACK_BASE_URL", raising=False)
    monkeypatch.setenv("APP_BASE_URL", "https://production.test")       # must be ignored
    app = FastAPI()
    app.include_router(ack.router)
    app.dependency_overrides[get_current_user] = lambda: "JHS1"
    return TestClient(app, headers={"Origin": "https://example.test"}), sent, app


@pytest.mark.parametrize("kind,collection", [("id-card", "ID_acknowledgement"),
                                             ("welcome-kit", "Welcomekit_acknowledgement")])
def test_send_and_answer(env, kind, collection):
    client, sent, _ = env
    assert client.post(f"/acknowledgement/admin/{kind}/send", json={"email": "A@Gmail.com"}).status_code == 200
    assert client.post(f"/acknowledgement/admin/{kind}/send", json={"email": "a@gmail.com"}).status_code == 200
    coll = ack.KINDS[kind][1]
    assert coll.name == collection and coll.database.name == "Acknowledgement"
    assert coll.count_documents({}) == 1                       # pending request is re-used
    assert sent[0][2] == sent[1][2] and sent[0][2].startswith(f"https://example.test/acknowledge/{kind}/")

    url = f"/acknowledgement/form/{kind}/{sent[0][2].rsplit('/', 1)[1]}"
    assert client.get(url).json()["status"] == "pending"
    assert client.post(url, json={"received": True, "emp_code": "JHS9", "reporting_partner": "Amit More"}).status_code == 400
    assert client.post(url, json={"received": True, "received_date": "2999-01-01", "emp_code": "JHS9", "reporting_partner": "Amit More"}).status_code == 400
    for bad in ("", "Talent Acquisition Specialist"):
        assert client.post(url, json={"received": True, "received_date": "2026-01-05", "emp_code": bad, "reporting_partner": "Amit More"}).status_code == 400
    assert client.post(url, json={"received": True, "received_date": "2026-01-05", "emp_code": "jhs9", "reporting_partner": "Amit More"}).status_code == 200
    assert client.post(url, json={"received": False, "emp_code": "JHS9", "reporting_partner": "Amit More"}).status_code == 409
    row = client.get(f"/acknowledgement/admin/{kind}").json()["rows"][0]
    assert (row["email"], row["status"], row["received_date"], row["emp_code"], row["reporting_partner"]) == ("a@gmail.com", "received", "2026-01-05", "JHS9", "Amit More")


def test_no_answer_stores_no_date(env):
    client, sent, _ = env
    client.post("/acknowledgement/admin/id-card/send", json={"email": "b@other.org"})
    url = f"/acknowledgement/form/id-card/{sent[0][2].rsplit('/', 1)[1]}"
    assert client.post(url, json={"received": False, "received_date": "2026-01-05", "emp_code": "JHS9", "reporting_partner": "Amit More"}).status_code == 200
    doc = ack.KINDS["id-card"][1].find_one({})
    assert doc["status"] == "not_received" and doc["received_date"] is None


def test_refusals(env, monkeypatch):
    client, _, app = env
    assert client.post("/acknowledgement/admin/id-card/send", json={"email": "nope"}).status_code == 400
    assert client.get("/acknowledgement/form/id-card/wrong").status_code == 404
    monkeypatch.setattr(mailer, "send", lambda *a: "refused")
    assert client.post("/acknowledgement/admin/id-card/send", json={"email": "c@x.com"}).status_code == 502
    assert ack.KINDS["id-card"][1].count_documents({}) == 0     # nothing recorded if the mail did not go
    app.dependency_overrides[get_current_user] = lambda: "JHS2"
    assert client.get("/acknowledgement/admin/id-card").status_code == 403


def test_id_card_form(env):
    client, sent, _ = env
    assert client.post("/acknowledgement/admin/id-card-form/send", json={"email": "new@joiner.com"}).status_code == 200
    url = f"/acknowledgement/form/id-card-form/{sent[0][2].rsplit('/', 1)[1]}"
    assert client.get(url).json()["blood_groups"][4] == "B+"
    data = {"name": "Test Person", "reporting_partner": "Huzefa Unwala", "phone": "98765 43210",
            "date_of_joining": "2026-12-01", "emergency_contact": "9123456780", "emp_code": "JHS77",
            "blood_group": "B+"}
    jpg = {"photo": ("me.jpg", b"\xff\xd8\xff" + b"x" * 20, "image/jpeg")}
    assert client.post(url, data=data).status_code == 400                                   # no photo
    assert client.post(url, data=data, files={"photo": ("me.jpg", b"<html>")}).status_code == 400
    assert client.post(url, data=data, files={"photo": ("me.html", b"<html>")}).status_code == 400
    assert client.post(url, data={**data, "phone": "123"}, files=jpg).status_code == 400
    assert client.post(url, data={**data, "emp_code": "Specialist"}, files=jpg).status_code == 400
    assert client.post(url, data=data, files=jpg).status_code == 200
    assert client.post(url, data=data, files=jpg).status_code == 409
    coll = ack.KINDS["id-card-form"][1]
    assert coll.name == "ID_card_form" and coll.count_documents({}) == 1
    row = client.get("/acknowledgement/admin/id-card-form").json()["rows"][0]
    assert (row["status"], row["phone"], row["emp_code"], row["photo_name"]) == ("submitted", "9876543210", "JHS77", "me.jpg")
    photo = client.get(f"/acknowledgement/admin/id-card-form/photo/{row['id']}")
    assert photo.content == jpg["photo"][1] and "attachment" in photo.headers["content-disposition"]
    form = client.get(f"/acknowledgement/admin/id-card-form/pdf/{row['id']}")
    assert form.content.startswith(b"%PDF") and "attachment" in form.headers["content-disposition"]
    assert client.get("/acknowledgement/admin/id-card-form/pdf/nope").status_code == 404
    assert "name" not in client.get(url).json()                       # the link never shows the details back


@pytest.mark.parametrize("item", ["ID Card", "Welcome Kit", "ID Card Form"])
def test_link_mail_has_button_but_no_written_link(item):
    url = "https://example.test/acknowledge/x/abc123"
    body = mailer.build_html(item, url)
    assert body.count(url) == 2 and body.count(f'href="{url}"') == 2      # Outlook button + other clients
    assert "copy this link" not in body
    assert "one-time code" not in body


def test_partner_must_come_from_the_list(env):
    client, sent, _ = env
    client.post("/acknowledgement/admin/welcome-kit/send", json={"email": "p@x.com"})
    url = f"/acknowledgement/form/welcome-kit/{sent[0][2].rsplit('/', 1)[1]}"
    assert "Huzefa Unwala" in client.get(url).json()["partners"]
    body = {"received": False, "emp_code": "JHS9"}
    assert client.post(url, json=body).status_code == 400
    assert client.post(url, json={**body, "reporting_partner": "Someone Else"}).status_code == 400
    assert client.post(url, json={**body, "reporting_partner": "Sahil Shah"}).status_code == 200


def _sheet(client, path):
    from io import BytesIO
    from openpyxl import load_workbook
    r = client.get(path)
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"], r.text
    return list(load_workbook(BytesIO(r.content)).active.values)


def _sent_at(kind, email, when):
    ack.KINDS[kind][1].update_one({"email": email}, {"$set": {"created_at": when}})


def test_excel_date_range_and_overall(env):
    from datetime import datetime, timezone
    client, sent, _ = env
    for kind in ("id-card", "id-card-form"):
        for mail in ("a@x.com", "b@x.com"):
            client.post(f"/acknowledgement/admin/{kind}/send", json={"email": mail})
        # 1 Nov 00:10 India time is still 31 Oct in UTC
        _sent_at(kind, "b@x.com", datetime(2026, 10, 31, 18, 40, tzinfo=timezone.utc))
    emails = lambda path: [row[0] for row in _sheet(client, path)[1:]]
    base = "/acknowledgement/admin/id-card/excel"
    assert emails(base) == ["b@x.com", "a@x.com"]                                         # no dates: everything, oldest first
    assert emails(base + "?start=2026-11-01&end=2026-11-30") == ["b@x.com"]
    assert emails(base + "?start=2026-11-02") == ["a@x.com"]                                # open ended
    assert emails(base + "?end=2026-10-31") == []
    assert "Reporting partner" in _sheet(client, base)[0] and "Photo file" in _sheet(client, "/acknowledgement/admin/id-card-form/excel")[0]
    for bad in ("?start=nope", "?start=2026-11-05&end=2026-11-01"):
        assert client.get(base + bad).status_code == 400
    assert client.get("/acknowledgement/admin/bogus/excel").status_code == 404


def test_combined_excel_has_two_sheets_with_their_own_columns(env):
    from datetime import datetime, timezone
    from io import BytesIO
    from openpyxl import load_workbook
    client, sent, _ = env
    forms, acks = ack.KINDS["id-card-form"][1], ack.KINDS["id-card"][1]
    day = lambda d: datetime(2026, 12, d, 6, 0, tzinfo=timezone.utc)
    forms.insert_many([
        {"email": "anna@home.com", "token": "f1", "status": "submitted", "name": "Anna", "emp_code": "JHS10", "created_at": day(1)},
        {"email": "ben@home.com", "token": "f2", "status": "pending", "created_at": day(2)},
        {"email": "cara@home.com", "token": "f3", "status": "submitted", "name": "Cara", "emp_code": "JHS30", "created_at": day(3)}])
    acks.insert_many([
        # Anna by employee code (typed with a space), sent to another address, a month later
        {"email": "anna@work.com", "token": "a1", "status": "received", "emp_code": "jhs 10", "created_at": datetime(2027, 1, 5, tzinfo=timezone.utc)},
        {"email": "BEN@home.com", "token": "a2", "status": "pending", "created_at": day(5)},      # Ben by e-mail
        {"email": "eve@x.com", "token": "a3", "status": "not_received", "emp_code": "JHS50", "created_at": day(6)}])

    def sheets(path):
        r = client.get(path)
        assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"], r.text
        wb = load_workbook(BytesIO(r.content))
        return {ws.title: [list(row) for row in ws.values] for ws in wb.worksheets}
    book = sheets("/acknowledgement/admin/combined/excel")
    assert list(book) == ["ID Card Form", "ID Card Acknowledgement"]
    form, ackn = book["ID Card Form"], book["ID Card Acknowledgement"]
    assert "Name" in form[0] and "Name" not in ackn[0] and "Date received" in ackn[0] and "Date received" not in form[0]   # columns are not mixed
    assert len(form) == 1 + 3 and len(ackn) == 1 + 3
    other = lambda sheet: {row[0]: row[-1] for row in sheet[1:]}
    assert other(form) == {"anna@home.com": "Received", "ben@home.com": "Pending", "cara@home.com": "Not sent"}
    assert other(ackn) == {"anna@work.com": "Submitted", "BEN@home.com": "Pending", "eve@x.com": "Not sent"}
    assert all(c != " " for sheet in book.values() for row in sheet for c in row)          # empty cells stay empty

    # a range limits each sheet to its own requests; the other-sheet column still looks at everything
    book = sheets("/acknowledgement/admin/combined/excel?start=2026-12-01&end=2026-12-01")
    assert [r[0] for r in book["ID Card Form"][1:]] == ["anna@home.com"] and book["ID Card Form"][1][-1] == "Received"
    assert book["ID Card Acknowledgement"][1:] == []
    assert client.get("/acknowledgement/admin/combined/excel?end=bad").status_code == 400


def _png(colour=(120, 60, 200), size=(90, 110)):
    from io import BytesIO
    from PIL import Image
    out = BytesIO()
    Image.new("RGBA", size, colour + (255,)).save(out, "PNG")
    return out.getvalue()


def test_id_card_is_made_stored_and_shown(env):
    import base64
    from io import BytesIO
    from pypdf import PdfReader
    from backend.acknowledgement import id_card
    client, sent, _ = env
    client.post("/acknowledgement/admin/id-card-form/send", json={"email": "card@x.com"})
    url = f"/acknowledgement/form/id-card-form/{sent[0][2].rsplit('/', 1)[1]}"
    data = {"name": "Anjali Maurya", "reporting_partner": "Amit More", "phone": "9320889850", "date_of_joining": "2026-09-28",
            "emergency_contact": "9320053376", "emp_code": "JHS1603", "blood_group": "O+"}
    r = client.post(url, data=data, files={"photo": ("me.png", _png(), "image/png")})
    assert r.status_code == 200
    assert base64.b64decode(r.json()["card"]["front"].split(",")[1]).startswith(b"\x89PNG")      # shown to the person once
    (to, name, pdf, filename), = CARD_MAILS                                                      # and mailed to who filled the form
    assert (to, name, filename) == ("card@x.com", "Anjali Maurya", "IDCard_JHS1603_Anjali_Maurya.pdf") and pdf.startswith(b"%PDF")
    assert ack.KINDS["id-card-form"][1].find_one({}).get("card_mailed_at")
    doc = ack.KINDS["id-card-form"][1].find_one({})
    stored = ack._cards().get(doc["card_id"])                                                    # kept in GridFS
    assert stored.filename == "IDCard_JHS1603_Anjali_Maurya.pdf" and len(PdfReader(BytesIO(stored.read())).pages) == 2
    assert "card" not in client.get(url).json()                                                  # not available again by the link

    rid = doc["_id"]
    assert client.get(f"/acknowledgement/admin/id-card-form/card/{rid}").content.startswith(b"%PDF")
    for side in ("front", "back"):
        assert client.get(f"/acknowledgement/admin/id-card-form/card/{rid}/image/{side}").content.startswith(b"\x89PNG")
    assert client.get(f"/acknowledgement/admin/id-card-form/card/{rid}/image/side").status_code == 404
    assert client.get("/acknowledgement/admin/id-card-form/card/nope").status_code == 404

    # a form filled in before cards existed gets its card the first time it is asked for
    ack.KINDS["id-card-form"][1].update_one({"_id": rid}, {"$unset": {"card_id": ""}})
    assert client.get(f"/acknowledgement/admin/id-card-form/card/{rid}").status_code == 200
    assert ack.KINDS["id-card-form"][1].find_one({"_id": rid}).get("card_id")


def test_card_details():
    from backend.acknowledgement import id_card
    assert [id_card.blood_group(v) for v in ("O+", "AB-", "")] == ["O+ve", "AB-ve", ""]
    assert [id_card.ordinal(d) for d in (1, 2, 3, 4, 11, 12, 13, 21, 22, 28)] == ["st", "nd", "rd", "th", "th", "th", "th", "st", "nd", "th"]
    assert id_card.prepare_photo(_png()) and id_card.prepare_photo(b"%PDF-1.4 not an image") is None and id_card.prepare_photo(None) is None
    # a very long name and a card without a usable photo still give a card
    pdf = id_card.build_pdf({"name": "A" * 60, "emp_code": "JHS1", "blood_group": "B+", "phone": "1", "emergency_contact": "2",
                             "date_of_joining": "bad"}, b"not an image")
    assert pdf.startswith(b"%PDF") and id_card.render_png(pdf, 1, 1).startswith(b"\x89PNG")


def test_card_images_can_be_rendered_at_the_same_time():
    """pdfium kills the whole process when two renders overlap; the admin preview asks for both sides at once."""
    import threading
    from backend.acknowledgement import id_card
    pdf = id_card.build_pdf({"name": "A", "emp_code": "JHS1", "blood_group": "B+", "phone": "1", "emergency_contact": "2",
                             "date_of_joining": "2026-01-01"}, None)
    done = []
    def work(side):
        for _ in range(15):
            assert id_card.render_png(pdf, side, 1).startswith(b"\x89PNG")
        done.append(side)
    threads = [threading.Thread(target=work, args=(i % 2,)) for i in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(done) == 6


def test_card_mail_body_and_attachment(monkeypatch):
    import base64
    posted = {}
    monkeypatch.setenv("TENANT_AP", "t"); monkeypatch.setenv("CLIENT_AP", "c"); monkeypatch.setenv("CLIENT_SECRET_AP", "s"); monkeypatch.setenv("SENDER_AP", "hr@x.com")

    class Resp:
        def __init__(self, code, data=None): self.status_code, self._d = code, data or {}
        def json(self): return self._d
    def fake_post(url, **kw):
        if "oauth2" in url:
            return Resp(200, {"access_token": "tok"})
        posted.update(kw["json"]["message"]); return Resp(202)
    monkeypatch.setattr(mailer.requests, "post", fake_post)
    assert mailer.send_card("a@x.com", "Anjali <b>", b"%PDF-1.4 x", "IDCard_J1.pdf") == ""
    body = posted["body"]["content"]
    assert "virtual ID card" in body and "contact HR" in body and "Anjali &lt;b&gt;" in body        # name is escaped
    att, = posted["attachments"]
    assert att["name"] == "IDCard_J1.pdf" and base64.b64decode(att["contentBytes"]) == b"%PDF-1.4 x"
    assert posted["toRecipients"][0]["emailAddress"]["address"] == "a@x.com"
