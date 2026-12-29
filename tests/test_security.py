"""Безопасность: вебхук, чужие записи, вход, CSRF, XSS, инъекции, перебор мусором."""
import json
import random
import re
import string
import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from clinicops import audit, auth, bot, db, mis, scheduler
from clinicops.config import Config
from clinicops.web import create_app

from .conftest import NOW, SECRET, appt, link_patient, load, make_csv, one, press, status

PASSWORD = "correct-horse-battery"
H = {"X-Max-Bot-Api-Secret": SECRET}


@pytest.fixture
def web(cfg, client):
    auth.create_user(cfg, "reg", PASSWORD, "registrar")
    auth.create_user(cfg, "boss", PASSWORD, "admin")
    return TestClient(create_app(cfg, client), base_url="https://testserver",
                      follow_redirects=False)


def sign_in(web, name="reg"):
    assert web.post("/login", data={"username": name, "password": PASSWORD}).status_code == 303
    return re.search(r"name=csrf value='([^']+)'", web.get("/").text).group(1)


# --- вебхук ---
@pytest.mark.parametrize("secret", [None, "", "wrong", SECRET[:-1], SECRET + "x"])
def test_webhook_secret_required(web, client, secret):
    headers = {} if secret is None else {"X-Max-Bot-Api-Secret": secret}
    assert web.post("/webhook", json={}, headers=headers).status_code == 401
    assert not client.sent


@pytest.mark.parametrize("body,code", [(b"x" * 70000, 413), (b"{bad", 400),
                                       (b"[" * 60000, 400), (b"null", 200), (b"[1]", 200)])
def test_webhook_bad_bodies(web, body, code):
    assert web.post("/webhook", content=body, headers=H).status_code == code


def test_fuzz_updates_never_crash(cfg, client, web):
    rng = random.Random(0)
    atoms = [None, True, -1, 0, 2**70, 1.5, "", "consent:", "confirm:9" * 30, "a" * 5000,
             "confirm:1\n", "accept:-1", "'; DROP TABLE patients;--", [], {}]
    keys = ["update_type", "user", "user_id", "payload", "message", "sender", "body", "text"]

    def junk(depth=0):
        if depth > 3 or rng.random() < 0.4:
            return rng.choice(atoms + ["bot_started", "message_callback", "message_created"])
        return {rng.choice(keys): junk(depth + 1) for _ in range(rng.randint(1, 5))}

    for _ in range(1500):
        u = {"update_type": rng.choice(["bot_started", "message_callback", "message_created"]),
             "user": rng.choice([junk(), {"user_id": 7}]), "message": junk(), "payload": junk()}
        assert web.post("/webhook", content=json.dumps(u), headers=H).status_code == 200
    assert one(cfg, "SELECT COUNT(*) FROM patients") is not None


# --- чужие записи и ссылки ---
def test_cannot_touch_someone_elses_appointment(cfg, client):
    load(cfg, appt(), appt("A2", "P2", 26))
    link_patient(cfg, client, "P1", 100)
    link_patient(cfg, client, "P2", 200)
    press(cfg, client, 200, "cancel:1")
    press(cfg, client, 999, "cancel:1")
    assert status(cfg) == "scheduled"


def test_cannot_accept_someone_elses_offer(cfg, client):
    load(cfg, appt(status="cancelled"), appt("A2", "P2", 100), appt("A3", "P3", 101))
    link_patient(cfg, client, "P2", 200)
    link_patient(cfg, client, "P3", 300)
    with db.tx(cfg.db_path) as c:
        ref = c.execute("SELECT patient_ref FROM appointments WHERE id=2").fetchone()[0]
        c.execute("INSERT INTO waitlist(patient_ref,resource,earliest,latest,created_at) "
                  "VALUES(?,?,?,?,?)", (ref, "MRT-1", db.iso(NOW),
                                        db.iso(NOW + timedelta(days=7)), db.iso(NOW)))
    scheduler.offer_free_slots(cfg, client, NOW)
    press(cfg, client, 300, "accept:1")
    assert one(cfg, "SELECT status FROM offers")[0] == "sent"


def test_link_is_single_use_and_bound(cfg, client):
    load(cfg, appt())
    token = bot.make_link(cfg, "P1", "t").split("start=")[1]
    press(cfg, client, 100, token, kind="bot_started")
    press(cfg, client, 666, token, kind="bot_started")     # перехваченная ссылка
    press(cfg, client, 666, "consent:" + token)
    assert one(cfg, "SELECT consent_at FROM patients")[0] is None
    press(cfg, client, 100, "consent:" + token)
    press(cfg, client, 666, token, kind="bot_started")
    assert "недействительна" in client.sent[-1][1]


def test_link_expires(cfg, client):
    load(cfg, appt())
    token = bot.make_link(cfg, "P1", "t").split("start=")[1]
    press(cfg, client, 100, token, at=NOW + timedelta(hours=25), kind="bot_started")
    assert "недействительна" in client.sent[-1][1]


def test_replay_is_ignored(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    upd = {"update_type": "message_callback", "timestamp": 1, "user": {"user_id": 100},
           "payload": "confirm:1"}
    bot.handle(cfg, client, upd, NOW)
    n = len(client.sent)
    bot.handle(cfg, client, upd, NOW)
    assert len(client.sent) == n


def test_parallel_accept_creates_one_booking(cfg, client):
    load(cfg, appt(status="cancelled"), appt("A2", "P2", 100))
    link_patient(cfg, client, "P2", 200)
    with db.tx(cfg.db_path) as c:
        ref = c.execute("SELECT patient_ref FROM appointments WHERE id=2").fetchone()[0]
        c.execute("INSERT INTO waitlist(patient_ref,resource,earliest,latest,created_at) "
                  "VALUES(?,?,?,?,?)", (ref, "MRT-1", db.iso(NOW),
                                        db.iso(NOW + timedelta(days=7)), db.iso(NOW)))
    scheduler.offer_free_slots(cfg, client, NOW)
    threads = [threading.Thread(target=press, args=(cfg, client, 200, "accept:1",
                                                    NOW + timedelta(seconds=i)))
               for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert one(cfg, "SELECT COUNT(*) FROM appointments WHERE status='pending_registrar'")[0] == 1


# --- панель ---
def test_dashboard_requires_login(web):
    assert web.get("/").status_code == 303
    web.cookies.set("co_session", "forged")
    assert web.get("/").status_code == 303
    assert web.post("/link", data={"patient_id": "P1"}).status_code == 403


def test_cookie_and_headers(web):
    r = web.post("/login", data={"username": "reg", "password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict"))
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    for path in ("/docs", "/openapi.json", "/redoc"):
        assert web.get(path).status_code == 404


def test_csrf(cfg, web):
    load(cfg, appt())
    good = sign_in(web)
    for bad in ("", "x", good[:-1], "ключ"):
        assert web.post("/link", data={"patient_id": "P1", "csrf": bad}).status_code == 403
        assert web.post("/waitlist", data={"patient_id": "P1", "csrf": bad}).status_code == 403
    assert web.post("/link", data={"patient_id": "P1", "csrf": good}).status_code == 200


def test_logout_and_expiry(cfg, web, monkeypatch):
    csrf = sign_in(web)
    token = web.cookies["co_session"]
    web.post("/logout", data={"csrf": csrf})
    assert auth.session(cfg, token) is None
    web.cookies.clear()
    sign_in(web)
    monkeypatch.setattr(db, "now", lambda: NOW + timedelta(hours=9))
    assert web.get("/").status_code == 303


def test_lockout_and_rate_limit(cfg, web, monkeypatch):
    for _ in range(5):
        assert web.post("/login", data={"username": "reg", "password": "no"}).status_code == 401
    assert web.post("/login", data={"username": "reg", "password": PASSWORD}).status_code == 401
    codes = [web.post("/login", data={"username": "ghost", "password": "no"}).status_code
             for _ in range(8)]
    assert 429 in codes
    monkeypatch.setattr(db, "now", lambda: NOW + timedelta(minutes=16))
    assert auth.login(cfg, "reg", PASSWORD)


@pytest.mark.parametrize("name", ["' OR '1'='1", "reg'--", "x" * 9000, ""])
def test_login_injection(cfg, web, name):
    assert auth.login(cfg, name, PASSWORD) is None


def test_role_separation(web):
    sign_in(web, "reg")
    assert "Эффект за 90 дней" not in web.get("/").text
    web.cookies.clear()
    sign_in(web, "boss")
    assert "Эффект за 90 дней" in web.get("/").text


def test_xss_escaped(cfg, web):
    load(cfg, appt())
    with db.tx(cfg.db_path) as c:       # даже если мусор попал в базу в обход импорта
        c.execute("UPDATE appointments SET resource='<script>alert(1)</script>'")
    sign_in(web)
    html = web.get("/").text
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_error_reveals_nothing(cfg, web, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("секрет TEST-TOKEN-VALUE P1")
    monkeypatch.setattr(bot, "handle", boom)
    r = web.post("/webhook", json={}, headers=H)
    assert r.status_code == 500 and r.text == "internal error"
    assert "TEST-TOKEN-VALUE" not in caplog.text


# --- импорт ---
@pytest.mark.parametrize("col,value", [(0, "=1+1"), (1, "Иванов Иван"), (1, "+79170000000"),
                                       (1, "89170000000"), (2, "<img>"), (4, 100000),
                                       (3, "вчера"), (8, "deleted")])
def test_import_rejects_and_hides_values(cfg, col, value):
    row = appt()
    row[col] = value
    with pytest.raises(mis.ImportRejected) as e:
        load(cfg, appt("A0", "P0"), row)
    assert str(value) not in str(e.value)
    assert one(cfg, "SELECT COUNT(*) FROM appointments")[0] == 0     # всё или ничего


@pytest.mark.parametrize("column", ["fio", "phone", "diagnosis", "service"])
def test_import_rejects_extra_personal_columns(cfg, column):
    text = make_csv([appt()]).splitlines()
    text = f"{text[0]},{column}\n{text[1]},x\n"
    with pytest.raises(mis.ImportRejected):
        mis.import_csv(cfg, text)


def test_import_fuzz(cfg):
    rng = random.Random(3)
    for _ in range(500):
        junk = "".join(rng.choice(string.printable + "ЯЖ\x00") for _ in range(rng.randint(0, 200)))
        with pytest.raises(mis.ImportRejected):
            mis.import_csv(cfg, ",".join(mis.COLUMNS) + "\n" + junk + ",zz")


# --- конфигурация и журнал ---
def test_config_rejects_weak_settings():
    import base64
    k = lambda b: base64.urlsafe_b64encode(b * 32).decode()
    env = {"CO_DATA_KEY": k(b"a"), "CO_HMAC_KEY": k(b"b"), "CO_WEBHOOK_SECRET": "x" * 40,
           "CO_MAX_TOKEN": "t", "CO_BOT_NAME": "b"}
    Config.from_env(env)
    for bad in ({"CO_DATA_KEY": ""}, {"CO_HMAC_KEY": k(b"a")}, {"CO_WEBHOOK_SECRET": "short"},
                {"CO_MAX_API": "http://x"}):
        with pytest.raises(RuntimeError):
            Config.from_env({**env, **bad})


def test_audit_detects_tampering(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    assert audit.verify(cfg.db_path, cfg.hmac_key)
    with db.tx(cfg.db_path) as c:
        c.execute("UPDATE audit SET actor='someone' WHERE id=2")
    assert not audit.verify(cfg.db_path, cfg.hmac_key)
