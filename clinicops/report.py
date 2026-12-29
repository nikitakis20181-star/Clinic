"""Цифры для дашборда и честный замер эффекта (опытная группа против контрольной)."""
import math
from datetime import datetime, timedelta

from . import db, scheduler
from .config import Config


def wilson(k: int, n: int) -> tuple[float, float]:
    """95% доверительный интервал доли."""
    if n == 0:
        return (0.0, 1.0)
    z, p = 1.96, k / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, mid - half), min(1.0, mid + half))


def effect(cfg: Config, since: str) -> dict:
    """Сравнение только среди подключивших бота. Отмены считаются отдельно."""
    out = {g: {"visits": 0, "noshow": 0, "cancelled": 0} for g in ("test", "control")}
    with db.connect(cfg.db_path) as c:
        rows = c.execute(
            "SELECT a.patient_ref, a.status FROM appointments a JOIN patients p "
            "ON p.ref=a.patient_ref WHERE p.consent_at IS NOT NULL AND a.starts_at>=? "
            "AND a.starts_at<? AND a.starts_at>=p.consent_at", (since, db.iso(db.now())))
        for r in rows:
            g = out["control" if scheduler.in_control(cfg, r["patient_ref"]) else "test"]
            if r["status"] in ("completed", "noshow"):
                g["visits"] += 1
                g["noshow"] += r["status"] == "noshow"
            elif r["status"] == "cancelled":
                g["cancelled"] += 1
    for g in out.values():
        g["rate"] = g["noshow"] / g["visits"] if g["visits"] else None
        g["ci"] = wilson(g["noshow"], g["visits"])
    return out


def upcoming(cfg: Config, at: datetime | None = None, days: int = 3) -> list:
    at = at or db.now()
    with db.connect(cfg.db_path) as c:
        return c.execute(
            "SELECT a.*, p.mis_id_enc FROM appointments a JOIN patients p "
            "ON p.ref=a.patient_ref WHERE a.starts_at>? AND (a.starts_at<=? "
            "OR a.status='pending_registrar') "
            "ORDER BY a.starts_at LIMIT 500",
            (db.iso(at), db.iso(at + timedelta(days=days)))).fetchall()


def expected_empty(cfg: Config, rows) -> dict:
    """Прогноз: сколько приёмов ожидаемо сорвётся по дням и аппаратам."""
    out: dict = {}
    for r in rows:
        if r["status"] in ("scheduled", "confirmed") and r["risk"] is not None:
            # дата, а не текст "дд.мм": иначе 01.01 окажется раньше 29.12
            key = (db.parse(r["starts_at"]).astimezone(cfg.tz).date(), r["resource"])
            n, s = out.get(key, (0, 0.0))
            out[key] = (n + 1, s + r["risk"])
    return out
