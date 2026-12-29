"""Модель прогноза: качество на вымышленных данных и отсутствие утечки будущего."""
import json

import pytest

from clinicops import db, mis, model, scheduler, synth

from .conftest import NOW


def rows_from_synth(cfg, n=4000):
    mis.import_csv(cfg, synth.generate(n, now=NOW.astimezone(cfg.tz)))
    with db.connect(cfg.db_path) as c:
        return c.execute("SELECT * FROM appointments").fetchall()


def test_train_save_load_score(cfg):
    m = model.train(rows_from_synth(cfg), cfg.tz)
    assert m["usable"] and m["metrics"]["auc"] > 0.62
    assert m["metrics"]["noshow_rate_top20"] > m["metrics"]["noshow_rate_test"]
    model.save(m, cfg.model_path)
    assert scheduler.score(cfg, NOW) > 0
    print("synthetic metrics:", json.dumps(m["metrics"]))


def test_no_future_leak(cfg):
    base = {"patient_ref": "x", "booked_at": "2027-01-01T00:00:00Z",
            "starts_at": "2027-01-05T08:00:00Z", "source": "phone", "payment": "cash"}
    past = [{"patient_ref": "x", "starts_at": "2026-12-01T08:00:00Z", "status": "completed"}]
    future = past + [{"patient_ref": "x", "starts_at": "2027-01-03T08:00:00Z",
                      "status": "noshow"}]
    f = lambda h: model.features(base, model.history_index(h), cfg.tz)
    assert f(past) == f(future)


def test_refuses_small_data(cfg):
    with pytest.raises(ValueError, match="мало данных"):
        model.train(rows_from_synth(cfg, 200), cfg.tz)


def test_random_data_is_not_usable(cfg):
    import random
    rows = [dict(r) for r in rows_from_synth(cfg)]
    rng = random.Random(1)
    for r in rows:
        if r["status"] in ("completed", "noshow"):
            r["status"] = "noshow" if rng.random() < 0.15 else "completed"
    assert not model.train(rows, cfg.tz)["usable"]


def test_tampered_model_rejected(cfg):
    with open(cfg.model_path, "w") as f:
        json.dump({"features": ["x"]}, f)
    with pytest.raises(ValueError):
        model.load(cfg.model_path)
