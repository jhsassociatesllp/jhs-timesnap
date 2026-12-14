"""Acknowledgement module: mongomock (see tests/conftest.py), Microsoft Graph replaced by a recorder."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.acknowledgement import mailer, router as ack
from backend.auth import get_current_user


CODES = []


def unlock(client, url):
    """Pass the one-time code step for a link -> the header its submit needs."""
    assert client.post(url + "/code").status_code == 200
    r = client.post(url + "/verify", json={"code": CODES[0][-1]})
    assert r.status_code == 200
    return {"X-Access-Key": r.json()["key"]}


@pytest.fixture
def env(monkeypatch):
    for _, coll in ack.KINDS.values():
        coll.delete_many({})
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, item, url: sent.append((to, item, url)) or "")
    codes = []
    monkeypatch.setattr(mailer, "send_code", lambda to, item, code, minutes: codes.append(code) or "")
    CODES[:] = [codes]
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
    assert client.post(url, json={"received": True, "received_date": "2026-01-05", "emp_code": "JHS9"}).status_code == 401
    client.headers.update(unlock(client, url))
    assert client.post(url, json={"received": True, "emp_code": "JHS9"}).status_code == 400
    assert client.post(url, json={"received": True, "received_date": "2999-01-01", "emp_code": "JHS9"}).status_code == 400
    for bad in ("", "Talent Acquisition Specialist"):
        assert client.post(url, json={"received": True, "received_date": "2026-01-05", "emp_code": bad}).status_code == 400
    assert client.post(url, json={"received": True, "received_date": "2026-01-05", "emp_code": "jhs9"}).status_code == 200
    assert client.post(url, json={"received": False, "emp_code": "JHS9"}).status_code == 409
    row = client.get(f"/acknowledgement/admin/{kind}").json()["rows"][0]
    assert (row["email"], row["status"], row["received_date"], row["emp_code"]) == ("a@gmail.com", "received", "2026-01-05", "JHS9")


def test_no_answer_stores_no_date(env):
    client, sent, _ = env
    client.post("/acknowledgement/admin/id-card/send", json={"email": "b@other.org"})
    url = f"/acknowledgement/form/id-card/{sent[0][2].rsplit('/', 1)[1]}"
    client.headers.update(unlock(client, url))
    assert client.post(url, json={"received": False, "received_date": "2026-01-05", "emp_code": "JHS9"}).status_code == 200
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
    data = {"name": "Test Person", "reporting_partner": "A Partner", "phone": "98765 43210",
            "date_of_joining": "2026-12-01", "emergency_contact": "9123456780", "emp_code": "JHS77",
            "blood_group": "B+"}
    jpg = {"photo": ("me.jpg", b"\xff\xd8\xff" + b"x" * 20, "image/jpeg")}
    assert client.post(url, data=data, files=jpg).status_code == 401                        # no code yet
    client.headers.update(unlock(client, url))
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
    assert "name" not in client.get(url).json()                       # the link never shows the details back


def test_code_limits(env):
    client, sent, _ = env
    client.post("/acknowledgement/admin/id-card/send", json={"email": "someone@x.com"})
    url = f"/acknowledgement/form/id-card/{sent[0][2].rsplit('/', 1)[1]}"
    assert client.get(url).json()["email"] == "so*****@x.com"
    assert client.post(url + "/verify", json={"code": "000000"}).status_code == 400       # nothing sent yet
    assert client.post(url + "/code").status_code == 200
    assert client.post(url + "/code").status_code == 429                                  # too soon
    code = CODES[0][-1]
    wrong = "111111" if code != "111111" else "222222"
    for _ in range(ack.CODE_TRIES):
        assert client.post(url + "/verify", json={"code": wrong}).status_code == 400
    assert client.post(url + "/verify", json={"code": code}).status_code == 400           # locked
    coll = ack.KINDS["id-card"][1]
    coll.update_one({}, {"$set": {"code_sent_at": None, "codes_today": ack.CODES_PER_DAY}})
    assert client.post(url + "/code").status_code == 429                                  # daily cap
    client.post("/acknowledgement/admin/id-card/send", json={"email": "someone@x.com"})   # admin resets it
    headers = unlock(client, url)
    assert client.post(url + "/verify", json={"code": CODES[0][-1]}).status_code == 400   # single use
    coll.update_one({}, {"$set": {"access_expires": None}})
    assert client.post(url, json={"received": False, "emp_code": "JHS9"}, headers=headers).status_code == 401


@pytest.mark.parametrize("item", ["ID Card", "Welcome Kit", "ID Card Form"])
def test_link_mail_has_button_but_no_written_link(item):
    url = "https://example.test/acknowledge/x/abc123"
    body = mailer.build_html(item, url)
    assert body.count(url) == 2 and body.count(f'href="{url}"') == 2      # Outlook button + other clients
    assert "copy this link" not in body
    assert "246810" in mailer.build_code_html(item, "246810", 10)
