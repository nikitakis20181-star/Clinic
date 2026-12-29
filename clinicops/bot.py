"""Обработка событий MAX. Любые входные данные считаются недоверенными."""
import json
import re
import secrets
from datetime import datetime, timedelta

from . import audit, db, scheduler
from .config import Config
from .crypto import encrypt, pseudonym, token_hash

CALLBACK_RE = re.compile(r"(confirm|cancel|accept|decline):([0-9]{1,12})"
                         r"|consent:([A-Za-z0-9_-]{20,64})")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,64}")


def make_link(cfg: Config, mis_patient_id: str, actor: str) -> str:
    """Одноразовая ссылка. Регистратор выдаёт её ПОСЛЕ подписания согласия на бумаге."""
    ref = pseudonym(cfg.hmac_key, "patient", mis_patient_id)
    token = secrets.token_urlsafe(24)
    with db.tx(cfg.db_path) as c:
        if not c.execute("SELECT 1 FROM patients WHERE ref=?", (ref,)).fetchone():
            raise LookupError("пациент не найден: сначала загрузите расписание")
        c.execute("DELETE FROM link_tokens WHERE patient_ref=?", (ref,))
        c.execute("INSERT INTO link_tokens(token_hash,patient_ref,expires_at) VALUES(?,?,?)",
                  (token_hash(token), ref, db.iso(db.now() + timedelta(hours=24))))
        audit.log(c, cfg.hmac_key, actor, "link_issued", ref[:12])
    return f"https://max.ru/{cfg.bot_name}?start={token}"


def handle(cfg: Config, client, update: object, at: datetime | None = None) -> None:
    if not isinstance(update, dict):
        return
    at = at or db.now()
    kind = update.get("update_type")
    try:
        user = update["message"]["sender"] if kind == "message_created" else update["user"]
        uid = user["user_id"]
        if type(uid) is not int or not 0 < uid < 2**63:
            return
    except (KeyError, TypeError):
        return
    uid = str(uid)

    # защита от повторной доставки и повторного воспроизведения запроса
    key = token_hash(json.dumps(update, sort_keys=True))
    with db.tx(cfg.db_path) as c:
        if not c.execute("INSERT OR IGNORE INTO seen_updates VALUES(?,?)",
                         (key, db.iso(at))).rowcount:
            return

    try:
        _dispatch(cfg, client, kind, uid, update, at)
    except Exception:
        # не получилось обработать: разрешаем MAX доставить событие повторно
        with db.tx(cfg.db_path) as c:
            c.execute("DELETE FROM seen_updates WHERE key=?", (key,))
        raise


def _dispatch(cfg, client, kind, uid, update, at) -> None:
    if kind == "bot_started":
        _start(cfg, client, uid, update.get("payload"), at)
    elif kind == "message_callback":
        _callback(cfg, client, uid, update.get("payload"), at)
    elif kind == "message_created":
        body = update["message"].get("body")
        text = body.get("text") if isinstance(body, dict) else None
        if isinstance(text, str) and text.strip().lower() in ("стоп", "/stop", "stop"):
            forget(cfg, uid)
            client.send(uid, "Напоминания отключены, связь с этим аккаунтом удалена.")
        else:
            # свободный текст не сохраняем: там могут быть жалобы и диагнозы
            client.send(uid, "Бот только напоминает о записи и не консультирует. "
                             f"Телефон клиники: {cfg.clinic_phone}. "
                             "Отключить сообщения: напишите «стоп».")


def _start(cfg, client, uid, token, at) -> None:
    ok = False
    if isinstance(token, str) and TOKEN_RE.fullmatch(token):
        with db.tx(cfg.db_path) as c:
            ok = c.execute(
                "UPDATE link_tokens SET claimed_by=? WHERE token_hash=? AND used_at IS NULL "
                "AND expires_at>? AND (claimed_by IS NULL OR claimed_by=?)",
                (pseudonym(cfg.hmac_key, "max", uid), token_hash(token), db.iso(at),
                 pseudonym(cfg.hmac_key, "max", uid))).rowcount == 1
    if ok:
        client.send(uid, f"{cfg.clinic_name}: хотите получать напоминания о записи и "
                         "предложения свободного времени? Нажимая «Согласен», вы разрешаете "
                         "клинике писать вам сюда. Отключить: напишите «стоп».",
                    [("Согласен", f"consent:{token}")])
    else:
        client.send(uid, "Ссылка недействительна. Попросите новую в регистратуре.")


def _callback(cfg, client, uid, payload, at) -> None:
    match = CALLBACK_RE.fullmatch(payload) if isinstance(payload, str) else None
    if not match:
        return
    user_hash = pseudonym(cfg.hmac_key, "max", uid)
    reply = "Действие недоступно. Позвоните в клинику: " + cfg.clinic_phone
    with db.tx(cfg.db_path) as c:
        if match[3]:
            row = c.execute(
                "SELECT patient_ref FROM link_tokens WHERE token_hash=? AND claimed_by=? "
                "AND used_at IS NULL AND expires_at>?",
                (token_hash(match[3]), user_hash, db.iso(at))).fetchone()
            if row:
                ref = row["patient_ref"]
                c.execute("UPDATE patients SET max_hash=NULL,max_enc=NULL WHERE max_hash=?",
                          (user_hash,))
                c.execute("UPDATE patients SET max_hash=?,max_enc=?,consent_at=? WHERE ref=?",
                          (user_hash, encrypt(cfg.data_key, "max:" + ref, uid), db.iso(at), ref))
                c.execute("UPDATE link_tokens SET used_at=? WHERE token_hash=?",
                          (db.iso(at), token_hash(match[3])))
                audit.log(c, cfg.hmac_key, "patient", "consent", ref[:12])
                reply = "Готово! Напомним о записи заранее."
        else:
            # владелец определяется по аккаунту отправителя, а не по содержимому кнопки
            me = c.execute("SELECT ref FROM patients WHERE max_hash=?", (user_hash,)).fetchone()
            if me:
                reply = _action(cfg, c, me["ref"], match[1], int(match[2]), at) or reply
    client.send(uid, reply)


def _action(cfg, c, ref, action, obj_id, at) -> str | None:
    if action in ("confirm", "cancel"):
        status = "confirmed" if action == "confirm" else "cancelled"
        done = c.execute(
            "UPDATE appointments SET status=? WHERE id=? AND patient_ref=? AND starts_at>? "
            "AND status IN ('scheduled','confirmed')",
            (status, obj_id, ref, db.iso(at))).rowcount
        if not done:
            return None
        audit.log(c, cfg.hmac_key, "patient", action, f"appt={obj_id}")
        return ("Спасибо, ждём вас!" if action == "confirm" else
                "Запись отменена. Чтобы выбрать другое время, позвоните: " + cfg.clinic_phone)

    offer = c.execute("SELECT * FROM offers WHERE id=? AND patient_ref=? AND status='sent' "
                      "AND expires_at>?", (obj_id, ref, db.iso(at))).fetchone()
    if not offer:
        return None
    if action == "decline":
        c.execute("UPDATE offers SET status='declined' WHERE id=?", (obj_id,))
        return "Хорошо, это время предложим другим."
    slot = c.execute("SELECT * FROM appointments WHERE id=? AND status='cancelled' AND "
                     "starts_at>?", (offer["slot_id"], db.iso(at))).fetchone()
    if not slot or scheduler.slot_taken(c, slot):
        c.execute("UPDATE offers SET status='lost' WHERE id=?", (obj_id,))
        return "К сожалению, это время уже занято."
    c.execute("UPDATE offers SET status='accepted' WHERE id=?", (obj_id,))
    c.execute("UPDATE waitlist SET active=0 WHERE id=?", (offer["waitlist_id"],))
    c.execute(
        "INSERT INTO appointments(ext_hash,patient_ref,resource,starts_at,duration_min,"
        "booked_at,source,payment,status) VALUES(?,?,?,?,?,?,'other','other',"
        "'pending_registrar')",
        (f"offer-{obj_id}", ref, slot["resource"], slot["starts_at"], slot["duration_min"],
         db.iso(at)))
    audit.log(c, cfg.hmac_key, "patient", "accept", f"offer={obj_id}")
    return "Заявка принята. Регистратор внесёт запись и свяжется, если будут вопросы."


def forget(cfg: Config, uid: str) -> None:
    """Отзыв согласия."""
    user_hash = pseudonym(cfg.hmac_key, "max", uid)
    with db.tx(cfg.db_path) as c:
        row = c.execute("SELECT ref FROM patients WHERE max_hash=?", (user_hash,)).fetchone()
        if not row:
            return
        ref = row["ref"]
        c.execute("UPDATE patients SET max_hash=NULL,max_enc=NULL,consent_at=NULL WHERE ref=?",
                  (ref,))
        c.execute("DELETE FROM link_tokens WHERE patient_ref=?", (ref,))
        c.execute("UPDATE waitlist SET active=0 WHERE patient_ref=?", (ref,))
        c.execute("UPDATE offers SET status='declined' WHERE patient_ref=? AND status='sent'",
                  (ref,))
        audit.log(c, cfg.hmac_key, "patient", "withdraw", ref[:12])
