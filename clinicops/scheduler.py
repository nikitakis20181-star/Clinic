"""Оценка риска, напоминания и лист ожидания."""
from datetime import datetime, timedelta

from . import audit, db, model
from .config import Config
from .crypto import decrypt, pseudonym

ACTIVE = ("scheduled", "confirmed")
OFFER_TTL = timedelta(minutes=30)
# готовые запросы вместо сборки SQL из строк
CLAIM = {
    "reminded_at": "UPDATE appointments SET reminded_at=? WHERE id=? AND reminded_at IS NULL",
    "reminded2_at": "UPDATE appointments SET reminded2_at=? WHERE id=? AND reminded2_at IS NULL",
}
RELEASE = {
    "reminded_at": "UPDATE appointments SET reminded_at=NULL WHERE id=?",
    "reminded2_at": "UPDATE appointments SET reminded2_at=NULL WHERE id=?",
}


def in_control(cfg: Config, patient_ref: str) -> bool:
    """Постоянная случайная группа: получает только обычное напоминание."""
    return int(pseudonym(cfg.hmac_key, "ab", patient_ref)[:8], 16) % 100 < cfg.control_share


def quiet(cfg: Config, at: datetime) -> bool:
    return not 9 <= at.astimezone(cfg.tz).hour < 21


def when(cfg: Config, iso_value: str) -> str:
    return db.parse(iso_value).astimezone(cfg.tz).strftime("%d.%m в %H:%M")


def score(cfg: Config, at: datetime | None = None) -> int:
    m = model.load(cfg.model_path)
    if not m or not m["usable"]:
        return 0
    at = at or db.now()
    with db.tx(cfg.db_path) as c:
        hist = model.history_index(c.execute(
            "SELECT patient_ref,starts_at,status FROM appointments "
            "WHERE status IN ('completed','noshow')"))
        rows = c.execute("SELECT * FROM appointments WHERE status IN (?,?) AND starts_at>?",
                         (*ACTIVE, db.iso(at))).fetchall()
        for r in rows:
            c.execute("UPDATE appointments SET risk=? WHERE id=?",
                      (model.predict(m, model.features(r, hist, cfg.tz)), r["id"]))
    return len(rows)


def max_id(cfg: Config, row) -> str:
    return decrypt(cfg.data_key, "max:" + row["patient_ref"], row["max_enc"])


def send_reminders(cfg: Config, client, at: datetime | None = None) -> int:
    """Все получают напоминание за сутки-двое. Высокий риск (вне контрольной группы) —
    второе за 3-5 часов, если визит не подтверждён."""
    at = at or db.now()
    if quiet(cfg, at):
        return 0
    m = model.load(cfg.model_path)
    threshold = m["high_threshold"] if m and m["usable"] else None
    with db.connect(cfg.db_path) as c:
        rows = c.execute(
            "SELECT a.*, p.max_enc FROM appointments a JOIN patients p ON p.ref=a.patient_ref "
            "WHERE p.max_enc IS NOT NULL AND a.status IN (?,?) AND a.starts_at>? "
            "AND a.starts_at<=?",
            (*ACTIVE, db.iso(at), db.iso(at + timedelta(hours=48)))).fetchall()
    sent = 0
    for r in rows:
        left = db.parse(r["starts_at"]) - at
        if r["reminded_at"] is None:
            column = "reminded_at"
        elif (r["reminded2_at"] is None and r["status"] == "scheduled" and threshold is not None
              and r["risk"] is not None and r["risk"] >= threshold
              and timedelta(hours=1) < left <= timedelta(hours=5)
              and at - db.parse(r["reminded_at"]) >= timedelta(hours=3)
              and not in_control(cfg, r["patient_ref"])):
            column = "reminded2_at"
        else:
            continue
        # без названия услуги, врача и диагноза: сообщение может увидеть посторонний
        text = (f"{cfg.clinic_name}: у вас запись {when(cfg, r['starts_at'])}. "
                "Пожалуйста, подтвердите или отмените визит.")
        buttons = [("Приду", f"confirm:{r['id']}"), ("Отменить запись", f"cancel:{r['id']}")]
        # сначала «занимаем» отправку, чтобы два процесса не отправили дважды
        with db.tx(cfg.db_path) as c:
            claimed = c.execute(CLAIM[column], (db.iso(at), r["id"])).rowcount
        if not claimed:
            continue
        if client.send(max_id(cfg, r), text, buttons):
            sent += 1
        else:
            with db.tx(cfg.db_path) as c:
                c.execute(RELEASE[column], (r["id"],))
    return sent


def offer_free_slots(cfg: Config, client, at: datetime | None = None) -> int:
    """Освободившийся слот предлагается по одному человеку: первый в очереди — первый."""
    at = at or db.now()
    if quiet(cfg, at):
        return 0
    to_send = []
    with db.tx(cfg.db_path) as c:
        c.execute("UPDATE offers SET status='expired' WHERE status='sent' AND expires_at<=?",
                  (db.iso(at),))
        slots = c.execute(
            "SELECT * FROM appointments WHERE status='cancelled' AND starts_at>?",
            (db.iso(at + timedelta(hours=2)),)).fetchall()
        for s in slots:
            if slot_taken(c, s) or c.execute(
                    "SELECT 1 FROM offers WHERE slot_id=? AND status='sent'",
                    (s["id"],)).fetchone():
                continue
            cand = c.execute(
                """SELECT w.id, w.patient_ref, p.max_enc FROM waitlist w
                   JOIN patients p ON p.ref=w.patient_ref
                   WHERE w.active=1 AND w.resource=? AND w.earliest<=? AND w.latest>=?
                     AND w.patient_ref<>? AND p.max_enc IS NOT NULL
                     AND NOT EXISTS(SELECT 1 FROM offers o WHERE o.slot_id=?
                                    AND o.waitlist_id=w.id)
                     AND NOT EXISTS(SELECT 1 FROM offers o WHERE o.patient_ref=w.patient_ref
                                    AND o.status='sent')
                   ORDER BY w.created_at, w.id LIMIT 1""",
                (s["resource"], s["starts_at"], s["starts_at"], s["patient_ref"],
                 s["id"])).fetchone()
            if cand:
                oid = c.execute(
                    "INSERT INTO offers(slot_id,waitlist_id,patient_ref,status,expires_at) "
                    "VALUES(?,?,?,'sent',?)",
                    (s["id"], cand["id"], cand["patient_ref"],
                     db.iso(at + OFFER_TTL))).lastrowid
                audit.log(c, cfg.hmac_key, "system", "offer", f"offer={oid}")
                to_send.append((oid, cand, s["starts_at"]))
    sent = 0
    for oid, cand, starts in to_send:
        ok = client.send(
            max_id(cfg, cand),
            f"{cfg.clinic_name}: освободилось время {when(cfg, starts)}. Записать вас? "
            "Предложение действует 30 минут.",
            [("Да, записать", f"accept:{oid}"), ("Нет", f"decline:{oid}")])
        if ok:
            sent += 1
        else:
            with db.tx(cfg.db_path) as c:
                # недоставленное не повторяем: иначе один человек заблокирует всю очередь
                c.execute("UPDATE offers SET status='failed' WHERE id=?", (oid,))
    return sent


def slot_taken(c, slot) -> bool:
    """Занято ли время на этом аппарате (с учётом пересечения интервалов)."""
    start = db.parse(slot["starts_at"])
    end = start + timedelta(minutes=slot["duration_min"])
    others = c.execute(
        "SELECT starts_at,duration_min FROM appointments WHERE resource=? AND starts_at<? "
        "AND starts_at>? AND status IN ('scheduled','confirmed','pending_registrar',"
        "'completed')",
        (slot["resource"], db.iso(end), db.iso(start - timedelta(hours=8))))
    return any(db.parse(o["starts_at"]) + timedelta(minutes=o["duration_min"]) > start
               for o in others)


def purge(cfg: Config, keep_days: int = 730, at: datetime | None = None) -> None:
    """Удаление старых данных (срок хранения задаёт клиника)."""
    at = at or db.now()
    old = db.iso(at - timedelta(days=keep_days))
    with db.tx(cfg.db_path) as c:
        c.execute("DELETE FROM offers WHERE expires_at<?", (old,))
        c.execute("DELETE FROM waitlist WHERE latest<?", (old,))
        c.execute("DELETE FROM appointments WHERE starts_at<?", (old,))
        c.execute("DELETE FROM link_tokens WHERE expires_at<?", (db.iso(at),))
        c.execute("DELETE FROM sessions WHERE expires_at<?", (db.iso(at),))
        c.execute("DELETE FROM seen_updates WHERE ts<?", (db.iso(at - timedelta(days=7)),))
        c.execute("DELETE FROM patients WHERE ref NOT IN "
                  "(SELECT patient_ref FROM appointments) AND ref NOT IN "
                  "(SELECT patient_ref FROM waitlist)")
        audit.log(c, cfg.hmac_key, "system", "purge", f"keep_days={keep_days}")
    with db.connect(cfg.db_path) as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
