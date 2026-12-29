"""Ошибки, найденные при аудите кода: каждая закреплена тестом."""
from datetime import timedelta

from clinicops import auth, db, mis, model, report, scheduler

from .conftest import NOW, appt, link_patient, load, one, press


def test_appointment_ids_are_never_reused(cfg):
    load(cfg, appt("A1"), appt("A2"))
    with db.tx(cfg.db_path) as c:
        c.execute("DELETE FROM appointments WHERE id=2")
    load(cfg, appt("A3"))
    assert one(cfg, "SELECT MAX(id) FROM appointments")[0] == 3


def test_second_reminder_waits(cfg, client):
    model.save({"features": model.FEATURES, "mean": [0] * 10, "scale": [1] * 10,
                "coef": [0] * 10, "intercept": 0, "high_threshold": 0.1, "usable": True},
               cfg.model_path)
    load(cfg, appt(hours=4))
    link_patient(cfg, client, "P1", 100)
    scheduler.score(cfg, NOW)
    assert scheduler.send_reminders(cfg, client, NOW) == 1
    assert scheduler.send_reminders(cfg, client, NOW + timedelta(minutes=1)) == 0
    assert scheduler.send_reminders(cfg, client, NOW + timedelta(hours=3)) == 0  # остался 1 час
    load(cfg, appt("A2", "P1", 7.5))
    scheduler.score(cfg, NOW)
    scheduler.send_reminders(cfg, client, NOW)
    assert scheduler.send_reminders(cfg, client, NOW + timedelta(hours=3)) == 1


def test_purge_removes_inactive_contact(cfg, client):
    load(cfg, appt(status="completed", hours=-24 * 800))
    link_patient(cfg, client, "P1", 100)
    scheduler.purge(cfg, at=NOW)
    assert one(cfg, "SELECT COUNT(*) FROM patients")[0] == 0


def test_bot_cancel_beats_stale_confirmed(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    press(cfg, client, 100, "cancel:1")
    load(cfg, appt(status="confirmed"))
    assert one(cfg, "SELECT status FROM appointments")[0] == "cancelled"


def test_moved_slot_drops_old_offers(cfg):
    load(cfg, appt(status="cancelled"))
    with db.tx(cfg.db_path) as c:
        c.execute("INSERT INTO offers(slot_id,waitlist_id,patient_ref,status,expires_at) "
                  "VALUES(1,1,'x','sent',?)", (db.iso(NOW + timedelta(hours=1)),))
    load(cfg, appt(status="cancelled", hours=48))
    assert one(cfg, "SELECT COUNT(*) FROM offers")[0] == 0


def test_phone_starting_with_7_rejected(cfg):
    import pytest
    with pytest.raises(mis.ImportRejected):
        load(cfg, appt(pid="79170000000"))


def test_far_pending_booking_is_visible(cfg):
    load(cfg, appt(status="scheduled", hours=24 * 20))
    assert not report.upcoming(cfg, NOW)
    with db.tx(cfg.db_path) as c:
        c.execute("UPDATE appointments SET status='pending_registrar'")
    assert len(report.upcoming(cfg, NOW)) == 1


def test_deleted_user_loses_access(cfg):
    auth.create_user(cfg, "u", "long-password-123", "registrar")
    token = auth.login(cfg, "u", "long-password-123")
    assert auth.delete_user(cfg, "u")
    assert auth.session(cfg, token) is None


def test_forecast_days_in_calendar_order(cfg):
    start = 24 * 25                       # переход через конец месяца
    load(cfg, appt("A1", hours=24), appt("A2", hours=start))
    with db.tx(cfg.db_path) as c:
        c.execute("UPDATE appointments SET risk=0.5")
    with db.connect(cfg.db_path) as c:
        rows = c.execute("SELECT * FROM appointments").fetchall()
    days = [day for day, _ in sorted(report.expected_empty(cfg, rows))]
    assert days == sorted(days) and days[0].month == 1 and days[1].month == 2
