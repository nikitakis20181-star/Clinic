"""Прогноз неявки: логистическая регрессия.

Модель хранится в JSON (а не pickle), поэтому подменённый файл не может выполнить код.
Признаки считаются только по тому, что было известно в момент записи.
"""
import bisect
import json
import math
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.preprocessing import StandardScaler

from . import db

FEATURES = ["lead_days", "hour_sin", "hour_cos", "weekend", "monday", "prior_visits",
            "prior_noshow_rate", "is_first", "online", "cash"]


def history_index(rows) -> dict:
    """patient_ref -> отсортированные (время приёма, была ли неявка)."""
    idx = defaultdict(list)
    for r in rows:
        if r["status"] in ("completed", "noshow"):
            idx[r["patient_ref"]].append((r["starts_at"], int(r["status"] == "noshow")))
    for v in idx.values():
        v.sort()
    return idx


def features(row, history: dict, tz: ZoneInfo) -> list[float]:
    past = history.get(row["patient_ref"], [])
    # строго приёмы, состоявшиеся ДО момента записи: исключает утечку будущего
    n = bisect.bisect_left(past, (row["booked_at"], -1))
    missed = sum(x for _, x in past[:n])
    start, booked = db.parse(row["starts_at"]), db.parse(row["booked_at"])
    local: datetime = start.astimezone(tz)
    angle = 2 * math.pi * (local.hour + local.minute / 60) / 24
    return [
        min(max((start - booked).total_seconds() / 86400, 0), 60),
        math.sin(angle), math.cos(angle),
        float(local.weekday() >= 5), float(local.weekday() == 0),
        float(min(n, 20)),
        (missed + 0.15 * 2) / (n + 2),       # сглаженная доля прошлых неявок
        float(n == 0),
        float(row["source"] == "online"),
        float(row["payment"] == "cash"),
    ]


def train(rows, tz: ZoneInfo, min_rows: int = 500) -> dict:
    """Обучение на прошлом, проверка на более позднем периоде (не случайное деление)."""
    done = sorted((r for r in rows if r["status"] in ("completed", "noshow")),
                  key=lambda r: r["starts_at"])
    if len(done) < min_rows:
        raise ValueError(f"мало данных: {len(done)} приёмов, нужно минимум {min_rows}")
    hist = history_index(done)
    x = np.array([features(r, hist, tz) for r in done])
    y = np.array([int(r["status"] == "noshow") for r in done])
    cut = int(len(done) * 0.75)
    if len(set(y[:cut])) < 2 or len(set(y[cut:])) < 2:
        raise ValueError("в обучающей или проверочной части нет обоих исходов")
    scaler = StandardScaler().fit(x[:cut])
    clf = LogisticRegression(C=0.5, max_iter=2000).fit(scaler.transform(x[:cut]), y[:cut])
    p = clf.predict_proba(scaler.transform(x[cut:]))[:, 1]
    base = np.full(len(p), y[:cut].mean())
    top = np.argsort(p)[::-1][: max(1, len(p) // 5)]
    metrics = {
        "train_n": cut, "test_n": len(done) - cut,
        "noshow_rate_test": float(y[cut:].mean()),
        "auc": float(roc_auc_score(y[cut:], p)),
        "brier": float(brier_score_loss(y[cut:], p)),
        "brier_baseline": float(brier_score_loss(y[cut:], base)),
        "noshow_rate_top20": float(y[cut:][top].mean()),
    }
    return {
        "features": FEATURES, "mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
        "coef": clf.coef_[0].tolist(), "intercept": float(clf.intercept_[0]),
        "high_threshold": float(np.quantile(p, 0.8)), "metrics": metrics,
        # модель используется, только если она заметно лучше «среднего по клинике»
        "usable": metrics["auc"] >= 0.60 and metrics["brier"] < metrics["brier_baseline"],
    }


def predict(model: dict, x: list[float]) -> float:
    z = model["intercept"] + sum(
        c * (v - m) / s for v, m, s, c in
        zip(x, model["mean"], model["scale"], model["coef"], strict=True))
    return 1 / (1 + math.exp(-max(min(z, 35), -35)))


def save(model: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(model, f, ensure_ascii=False, indent=2)


def load(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
    except FileNotFoundError:
        return None
    if m.get("features") != FEATURES or not all(
            len(m.get(k, [])) == len(FEATURES) for k in ("mean", "scale", "coef")):
        raise ValueError("файл модели не подходит к этой версии программы")
    return m
