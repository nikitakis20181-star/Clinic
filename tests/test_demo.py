"""Демо: весь сценарий из инструкции проходит кнопками."""
import re

from fastapi.testclient import TestClient

import demo
from clinicops import scheduler


def test_demo_scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "quiet", scheduler.quiet)   # вернуть после теста
    app, _, chats = demo.build(tmp_path / "d", rows=1200)
    web = TestClient(app, base_url="http://127.0.0.1:8000")
    for p in ("IVAN", "PETR"):
        web.post("/demo/connect", data={"p": p})
        uid = str(demo.PATIENTS[p])
        web.post("/demo/press", data={"p": p, "payload": chats.chats[uid][-1][1][0][1]})
    web.post("/demo/run")
    cancel = chats.chats["101"][-1][1][1][1]
    assert cancel.startswith("cancel:")
    web.post("/demo/press", data={"p": "IVAN", "payload": cancel})
    web.post("/demo/run")
    accept = chats.chats["102"][-1][1][0][1]
    assert accept.startswith("accept:")
    web.post("/demo/press", data={"p": "PETR", "payload": accept})

    assert web.post("/login", data={"username": demo.LOGIN, "password": demo.PASSWORD},
                    follow_redirects=False).status_code == 303
    assert "ВНЕСТИ В МИС" in web.get("/").text
    assert re.search("Да, записать", web.get("/demo").text)


def test_demo_rejects_foreign_origin_and_host(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "quiet", scheduler.quiet)
    app, _, chats = demo.build(tmp_path / "d", rows=1200)
    web = TestClient(app, base_url="http://127.0.0.1:8000")
    r = web.post("/demo/connect", data={"p": "IVAN"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and not chats.chats["101"]
    assert web.get("/demo", headers={"Host": "evil.example"}).status_code == 400
