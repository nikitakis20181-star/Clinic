"""Конфиденциальность."""
import logging
import os
import stat
from datetime import timedelta

import httpx
import pytest
from cryptography.exceptions import InvalidTag

from clinicops import crypto, db, scheduler
from clinicops.maxapi import MaxClient

from .conftest import NOW, appt, link_patient, load, one, press

UID = 987654321012
PID = "PATIENT-SECRET-77"


def raw_files(cfg):
    return b"".join(open(p, "rb").read() for p in
                    (cfg.db_path, cfg.db_path + "-wal") if os.path.exists(p))


def test_no_identifiers_in_database_files(cfg, client):
    load(cfg, appt("VISIT-SECRET-55", PID))
    token = link_patient(cfg, client, PID, UID)
    data = raw_files(cfg)
    for secret in (PID, str(UID), "VISIT-SECRET-55", token):
        assert secret.encode() not in data


@pytest.mark.skipif(os.name == "nt", reason="права доступа Windows устроены иначе")
def test_db_file_permissions(cfg):
    assert stat.S_IMODE(os.stat(cfg.db_path).st_mode) == 0o600


def test_messages_have_no_medical_details(cfg, client):
    load(cfg, appt(resource="MRT-1"))
    link_patient(cfg, client, "P1", UID)
    scheduler.send_reminders(cfg, client, NOW)
    text = client.sent[-1][1].lower()
    assert all(w not in text for w in ("мрт", "mrt", "диагноз", "p1"))


def test_encryption_is_bound_to_row():
    blob = crypto.encrypt(b"k" * 32, "max:a", "123")
    assert crypto.decrypt(b"k" * 32, "max:a", blob) == "123"
    for key, ctx in ((b"k" * 32, "max:b"), (b"z" * 32, "max:a")):
        with pytest.raises(InvalidTag):
            crypto.decrypt(key, ctx, blob)
    assert blob != crypto.encrypt(b"k" * 32, "max:a", "123")


def test_withdrawal_removes_contact_and_stops_messages(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", UID)
    from clinicops import bot
    bot.handle(cfg, client, {"update_type": "message_created", "timestamp": 1, "message": {
        "sender": {"user_id": UID}, "body": {"text": " СТОП "}}}, NOW)
    assert tuple(one(cfg, "SELECT max_hash,max_enc,consent_at FROM patients")) == (None,) * 3
    assert scheduler.send_reminders(cfg, client, NOW) == 0


def test_purge(cfg, client):
    load(cfg, appt(status="completed", hours=-24 * 800))
    scheduler.purge(cfg, keep_days=730, at=NOW)
    assert one(cfg, "SELECT COUNT(*) FROM appointments")[0] == 0
    assert one(cfg, "SELECT COUNT(*) FROM patients")[0] == 0


def test_send_failure_log_has_no_secrets(cfg, caplog):
    mc = MaxClient(cfg, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with caplog.at_level(logging.DEBUG, logger="clinicops"):
        assert mc.send(str(UID), "СЕКРЕТНЫЙ ТЕКСТ") is False
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name == "clinicops")
    assert not any(s in ours for s in (str(UID), "СЕКРЕТНЫЙ", cfg.max_token))


def test_max_request_shape(cfg):
    seen = []
    mc = MaxClient(cfg, transport=httpx.MockTransport(
        lambda r: (seen.append(r), httpx.Response(200, json={}))[1]))
    assert mc.send("5", "t", [("Да", "confirm:1")])
    r = seen[0]
    assert r.headers["authorization"] == cfg.max_token          # без "Bearer"
    assert cfg.max_token not in str(r.url)
    assert str(r.url) == "https://platform-api2.max.ru/messages?user_id=5"
