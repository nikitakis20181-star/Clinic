import csv
import io
from datetime import datetime, timedelta, timezone

import pytest

from clinicops import bot, db, mis
from clinicops.config import Config

# фиксированное время: полдень в Саратове, чтобы тесты не зависели от часов
NOW = datetime(2027, 1, 12, 8, 0, tzinfo=timezone.utc)
SECRET = "s" * 40


class FakeMax:
    def __init__(self):
        self.sent, self.ok = [], True

    def send(self, user_id, text, buttons=()):
        if self.ok:
            self.sent.append((user_id, text, list(buttons)))
        return self.ok


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: NOW)
    c = Config(db_path=str(tmp_path / "t.db"), data_key=b"d" * 32, hmac_key=b"h" * 32,
               webhook_secret=SECRET, max_token="TEST-TOKEN-VALUE", bot_name="testbot",
               clinic_name="Клиника Тест", clinic_phone="+7 8452 00-00-00",
               tz=__import__("zoneinfo").ZoneInfo("Europe/Saratov"),
               model_path=str(tmp_path / "model.json"), control_share=0)
    db.init(c.db_path)
    return c


@pytest.fixture
def client():
    return FakeMax()


def make_csv(rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(mis.COLUMNS)
    w.writerows(rows)
    return out.getvalue()


def appt(aid="A1", pid="P1", hours=24, status="scheduled", resource="MRT-1"):
    start = NOW + timedelta(hours=hours)
    return [aid, pid, resource, start.isoformat(), 30,
            (NOW - timedelta(days=3)).isoformat(), "phone", "cash", status]


def load(cfg, *rows):
    mis.import_csv(cfg, make_csv(rows))


_seq = [0]


def press(cfg, client, uid, payload, at=NOW, kind="message_callback"):
    _seq[0] += 1
    bot.handle(cfg, client, {"update_type": kind, "timestamp": _seq[0],
                             "user": {"user_id": uid}, "payload": payload}, at)


def link_patient(cfg, client, pid, uid):
    token = bot.make_link(cfg, pid, "test").split("start=")[1]
    press(cfg, client, uid, token, kind="bot_started")
    press(cfg, client, uid, "consent:" + token)
    return token


def one(cfg, sql, *args):
    with db.connect(cfg.db_path) as c:
        return c.execute(sql, args).fetchone()


def status(cfg, i=1):
    return one(cfg, "SELECT status FROM appointments WHERE id=?", i)[0]
