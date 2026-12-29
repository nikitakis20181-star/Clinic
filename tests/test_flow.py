"""Рабочие сценарии."""
from datetime import timedelta

from clinicops import bot, db, report, scheduler

from .conftest import NOW, appt, link_patient, load, one, press, status


def test_reminder_confirm(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    assert scheduler.send_reminders(cfg, client, NOW) == 1
    assert scheduler.send_reminders(cfg, client, NOW) == 0          # без дублей
    press(cfg, client, 100, "confirm:1")
    assert status(cfg) == "confirmed"


def test_failed_send_is_retried(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    client.ok = False
    assert scheduler.send_reminders(cfg, client, NOW) == 0
    client.ok = True
    assert scheduler.send_reminders(cfg, client, NOW) == 1


def test_no_messages_at_night(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    night = NOW.replace(hour=19)                                     # 23:00 в Саратове
    assert scheduler.send_reminders(cfg, client, night) == 0


def test_cancel_then_waitlist_one_at_a_time(cfg, client):
    load(cfg, appt(), appt("A2", "P2", 100), appt("A3", "P3", 101))
    for pid, uid in (("P1", 100), ("P2", 200), ("P3", 300)):
        link_patient(cfg, client, pid, uid)
    with db.tx(cfg.db_path) as c:
        for row_id in (2, 3):
            ref = c.execute("SELECT patient_ref FROM appointments WHERE id=?",
                            (row_id,)).fetchone()[0]
            c.execute("INSERT INTO waitlist(patient_ref,resource,earliest,latest,created_at) "
                      "VALUES(?,?,?,?,?)", (ref, "MRT-1", db.iso(NOW),
                                            db.iso(NOW + timedelta(days=7)), db.iso(NOW)))
    press(cfg, client, 100, "cancel:1")
    assert scheduler.offer_free_slots(cfg, client, NOW) == 1
    assert scheduler.offer_free_slots(cfg, client, NOW) == 0         # второму пока не шлём
    later = NOW + timedelta(minutes=31)
    assert scheduler.offer_free_slots(cfg, client, later) == 1       # первый промолчал
    assert client.sent[-1][0] == "300"
    press(cfg, client, 200, "accept:1", later)                       # опоздавший
    assert one(cfg, "SELECT COUNT(*) FROM appointments WHERE status='pending_registrar'")[0] == 0
    press(cfg, client, 300, "accept:2", later)
    press(cfg, client, 300, "accept:2", later)                       # повторное нажатие
    assert one(cfg, "SELECT COUNT(*) FROM appointments WHERE status='pending_registrar'")[0] == 1


def test_import_keeps_bot_answers_and_resets_on_move(cfg, client):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    scheduler.send_reminders(cfg, client, NOW)
    press(cfg, client, 100, "cancel:1")
    load(cfg, appt())                                   # в МИС ещё не отменили
    assert status(cfg) == "cancelled"
    load(cfg, appt(hours=30))                           # перенесли на другое время
    assert status(cfg) == "scheduled"
    assert one(cfg, "SELECT reminded_at FROM appointments")[0] is None


def test_overlapping_slot_is_not_offered(cfg, client):
    load(cfg, appt(status="cancelled"), appt("A2", "P2", 24.25))
    with db.connect(cfg.db_path) as c:
        assert scheduler.slot_taken(c, c.execute("SELECT * FROM appointments WHERE id=1")
                                    .fetchone())


def test_ab_groups_stable_and_report(cfg, client):
    from dataclasses import replace
    half = replace(cfg, control_share=50)
    refs = [f"r{i}" for i in range(1000)]
    groups = [scheduler.in_control(half, r) for r in refs]
    assert groups == [scheduler.in_control(half, r) for r in refs]
    assert 400 < sum(groups) < 600
    assert report.wilson(0, 0) == (0.0, 1.0)
    low, high = report.wilson(10, 100)
    assert low < 0.1 < high


def test_free_text_gets_help_and_is_not_stored(cfg, client):
    bot.handle(cfg, client, {"update_type": "message_created", "timestamp": 1, "message": {
        "sender": {"user_id": 5}, "body": {"text": "у меня опухоль СЕКРЕТ"}}}, NOW)
    assert "не консультирует" in client.sent[-1][1]
    with db.connect(cfg.db_path) as c:
        assert "СЕКРЕТ" not in "\n".join(c.iterdump())


def test_redelivery_after_crash(cfg, client, monkeypatch):
    load(cfg, appt())
    link_patient(cfg, client, "P1", 100)
    upd = {"update_type": "message_callback", "timestamp": 9999,
           "user": {"user_id": 100}, "payload": "confirm:1"}
    real = bot._callback
    monkeypatch.setattr(bot, "_callback", lambda *a: (_ for _ in ()).throw(RuntimeError()))
    try:
        bot.handle(cfg, client, upd, NOW)
    except RuntimeError:
        pass
    monkeypatch.setattr(bot, "_callback", real)
    bot.handle(cfg, client, upd, NOW)
    assert status(cfg) == "confirmed"
