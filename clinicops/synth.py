"""ВЫМЫШЛЕННЫЕ данные для демонстрации. Метрики на них ничего не говорят о реальной клинике."""
import csv
import io
import math
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .mis import COLUMNS


def generate(n: int = 4000, seed: int = 7, now: datetime | None = None) -> str:
    # генератор случайных чисел нужен только для демо-данных, не для защиты
    rng = random.Random(seed)  # nosec B311
    tz = ZoneInfo("Europe/Saratov")
    now = (now or datetime.now(tz)).replace(minute=0, second=0, microsecond=0)
    habit = {i: rng.betavariate(1.2, 8) for i in range(n // 4)}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COLUMNS)
    for i in range(n):
        p = rng.randrange(n // 4)
        day = now + timedelta(days=-365 + int(370 * i / n))
        start = day.replace(hour=rng.randrange(8, 20), minute=rng.choice((0, 30)))
        lead = rng.expovariate(1 / 6)
        source = rng.choice(("phone", "online", "desk"))
        z = -3.0 + 7 * habit[p] + 0.07 * min(lead, 30) + 0.5 * (source == "online") \
            + 0.4 * (start.hour < 10)
        missed = rng.random() < 1 / (1 + math.exp(-z))
        status = "scheduled" if start > now else ("noshow" if missed else "completed")
        booked = start - timedelta(days=lead)
        if start > now:
            booked = min(booked, now)
        w.writerow([f"A{i}", f"P{p}", rng.choice(("MRT-1", "CT-1", "USI-2")),
                    start.isoformat(), 30, booked.isoformat(), source,
                    rng.choice(("cash", "cash", "dms")), status])
    return out.getvalue()
