"""SQLite. Только параметризованные запросы."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients(
  ref TEXT PRIMARY KEY, mis_id_enc BLOB NOT NULL,
  max_hash TEXT UNIQUE, max_enc BLOB, consent_at TEXT);
CREATE TABLE IF NOT EXISTS appointments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ext_hash TEXT UNIQUE NOT NULL,
  patient_ref TEXT NOT NULL REFERENCES patients(ref),
  resource TEXT NOT NULL, starts_at TEXT NOT NULL, duration_min INTEGER NOT NULL,
  booked_at TEXT NOT NULL, source TEXT NOT NULL, payment TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN
    ('scheduled','confirmed','cancelled','completed','noshow','pending_registrar')),
  risk REAL, reminded_at TEXT, reminded2_at TEXT);
CREATE INDEX IF NOT EXISTS ix_appt_start ON appointments(starts_at);
CREATE INDEX IF NOT EXISTS ix_appt_patient ON appointments(patient_ref);
CREATE TABLE IF NOT EXISTS link_tokens(
  token_hash TEXT PRIMARY KEY, patient_ref TEXT NOT NULL, expires_at TEXT NOT NULL,
  used_at TEXT, claimed_by TEXT);
CREATE TABLE IF NOT EXISTS waitlist(
  id INTEGER PRIMARY KEY, patient_ref TEXT NOT NULL, resource TEXT NOT NULL,
  earliest TEXT NOT NULL, latest TEXT NOT NULL, created_at TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS offers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, slot_id INTEGER NOT NULL, waitlist_id INTEGER NOT NULL,
  patient_ref TEXT NOT NULL, status TEXT NOT NULL, expires_at TEXT NOT NULL,
  UNIQUE(slot_id, waitlist_id));
CREATE TABLE IF NOT EXISTS users(
  username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','registrar')),
  failed INTEGER NOT NULL DEFAULT 0, locked_until TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, csrf TEXT NOT NULL,
  expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, object TEXT NOT NULL, prev TEXT NOT NULL, mac TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seen_updates(key TEXT PRIMARY KEY, ts TEXT NOT NULL);
"""


def iso(dt: datetime) -> str:
    """Единый формат времени в базе: UTC, чтобы строки сравнивались корректно."""
    if dt.tzinfo is None:
        raise ValueError("нужно время с часовым поясом")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def init(path: str) -> None:
    if not os.path.exists(path):
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    with connect(path) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)


@contextmanager
def connect(path: str):
    c = sqlite3.connect(path, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA secure_delete=ON")
    try:
        yield c
    finally:
        c.close()


@contextmanager
def tx(path: str):
    """Транзакция с блокировкой на запись (защита от гонок)."""
    with connect(path) as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")
