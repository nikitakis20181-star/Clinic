"""Загрузка расписания из CSV-выгрузки МИС.

CSV — самый безопасный старт: системе не нужен доступ в базу МИС.
Колонки ФИО, телефона, диагноза и названия услуги ЗАПРЕЩЕНЫ: файл отклоняется целиком.
"""
import csv
import io
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from . import audit, db
from .config import Config
from .crypto import encrypt, pseudonym

COLUMNS = ["appointment_id", "patient_id", "resource", "starts_at", "duration_min",
           "booked_at", "source", "payment", "status"]
STATUSES = {"scheduled", "confirmed", "cancelled", "completed", "noshow"}
SOURCES = {"phone", "online", "desk", "referral", "other"}
PAYMENTS = {"cash", "dms", "oms", "other"}
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
RESOURCE_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9 _-]{1,40}")
PHONE_LIKE = re.compile(r"(?:\+?7|8)\d{10}|9\d{9}")
MAX_BYTES, MAX_ROWS = 20_000_000, 100_000


class ImportRejected(ValueError):
    """Сообщение об ошибке не содержит значений из файла (чтобы ПДн не попали в логи)."""


def _time(value: str, tz: ZoneInfo) -> str:
    dt = datetime.fromisoformat(value)
    return db.iso(dt if dt.tzinfo else dt.replace(tzinfo=tz))


def _row(raw: dict, tz: ZoneInfo) -> dict:
    r = {k: (raw[k] or "").strip() for k in COLUMNS}
    for k in ("appointment_id", "patient_id"):
        if not ID_RE.fullmatch(r[k]) or PHONE_LIKE.fullmatch(r[k]):
            raise ValueError(k)
    if not RESOURCE_RE.fullmatch(r["resource"]):
        raise ValueError("resource")
    for k, allowed in (("status", STATUSES), ("source", SOURCES), ("payment", PAYMENTS)):
        if r[k] not in allowed:
            raise ValueError(k)
    r["duration_min"] = int(r["duration_min"])
    if not 5 <= r["duration_min"] <= 480:
        raise ValueError("duration_min")
    r["starts_at"], r["booked_at"] = _time(r["starts_at"], tz), _time(r["booked_at"], tz)
    return r


def import_csv(cfg: Config, text: str, actor: str = "import") -> int:
    if len(text.encode()) > MAX_BYTES:
        raise ImportRejected("файл слишком большой")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    try:
        header = reader.fieldnames
    except csv.Error:
        header = None
    if header is None or sorted(header) != sorted(COLUMNS):
        raise ImportRejected("нужны ровно колонки: " + ",".join(COLUMNS))
    rows = []
    line = 1
    try:
        for raw in reader:
            line += 1
            if len(rows) >= MAX_ROWS:
                raise ImportRejected("слишком много строк")
            if None in raw:
                raise ValueError("лишние поля")
            rows.append(_row(raw, cfg.tz))
    except ImportRejected:
        raise
    except (ValueError, TypeError, csv.Error, OverflowError):
        raise ImportRejected(f"ошибка в строке {line}") from None

    with db.tx(cfg.db_path) as c:           # всё или ничего
        for r in rows:
            ref = pseudonym(cfg.hmac_key, "patient", r["patient_id"])
            c.execute("INSERT OR IGNORE INTO patients(ref,mis_id_enc) VALUES(?,?)",
                      (ref, encrypt(cfg.data_key, "mis:" + ref, r["patient_id"])))
            # слот, принятый из листа ожидания, заменяется настоящей записью из МИС
            c.execute("DELETE FROM appointments WHERE status='pending_registrar' AND "
                      "patient_ref=? AND resource=? AND starts_at=?",
                      (ref, r["resource"], r["starts_at"]))
            ext = pseudonym(cfg.hmac_key, "appt", r["appointment_id"])
            c.execute("DELETE FROM offers WHERE slot_id IN (SELECT id FROM appointments "
                      "WHERE ext_hash=? AND (starts_at<>? OR resource<>?))",
                      (ext, r["starts_at"], r["resource"]))
            c.execute(
                """INSERT INTO appointments(ext_hash,patient_ref,resource,starts_at,
                     duration_min,booked_at,source,payment,status)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ext_hash) DO UPDATE SET
                     patient_ref=excluded.patient_ref, resource=excluded.resource,
                     duration_min=excluded.duration_min, payment=excluded.payment,
                     reminded_at=CASE WHEN starts_at=excluded.starts_at
                                      THEN reminded_at END,
                     reminded2_at=CASE WHEN starts_at=excluded.starts_at
                                       THEN reminded2_at END,
                     status=CASE
                       WHEN starts_at=excluded.starts_at AND status='cancelled'
                            AND excluded.status IN ('scheduled','confirmed') THEN status
                       WHEN starts_at=excluded.starts_at AND status='confirmed'
                            AND excluded.status='scheduled' THEN status
                       ELSE excluded.status END,
                     starts_at=excluded.starts_at""",
                (ext, ref, r["resource"],
                 r["starts_at"], r["duration_min"], r["booked_at"], r["source"],
                 r["payment"], r["status"]))
        audit.log(c, cfg.hmac_key, actor, "import", f"rows={len(rows)}")
    return len(rows)
