"""Демо на этом компьютере: панель регистратуры + имитация телефона пациента вместо MAX.

Только вымышленные данные, только 127.0.0.1. Для настоящей клиники не использовать.
"""
import os
import secrets
import shutil
import threading
import webbrowser
from datetime import timedelta
from html import escape
from pathlib import Path
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from clinicops import auth, bot, db, mis, model, scheduler, synth
from clinicops.config import Config
from clinicops.web import create_app, page

LOGIN, PASSWORD = "demo", "demo-password-123"
PATIENTS = {"IVAN": 101, "PETR": 102}     # ID в МИС -> выдуманный аккаунт MAX
TITLES = {"IVAN": "Иван (записан на завтра)", "PETR": "Пётр (ждёт свободное время)"}


class DemoMax:
    """Вместо мессенджера: сообщения складываются в память и показываются на странице."""

    def __init__(self):
        self.chats = {str(uid): [] for uid in PATIENTS.values()}

    def send(self, user_id, text, buttons=()):
        self.chats.setdefault(str(user_id), []).append((text, list(buttons)))
        return True


def build(folder: Path, port: int = 8000, rows: int = 3000):
    if folder.exists():
        shutil.rmtree(folder)              # каждый запуск начинается с чистого листа
    folder.mkdir(parents=True)
    cfg = Config(
        db_path=str(folder / "demo.db"), data_key=secrets.token_bytes(32),
        hmac_key=secrets.token_bytes(32), webhook_secret=secrets.token_hex(32),
        max_token="demo", bot_name="demo_bot", clinic_name="Демо-клиника",
        clinic_phone="+7 8452 00-00-00", tz=ZoneInfo("Europe/Saratov"),
        model_path=str(folder / "model.json"), secure_cookies=False, control_share=0)
    db.init(cfg.db_path)
    now = db.now()
    csv_text = synth.generate(rows, now=now.astimezone(cfg.tz))
    for pid, hours in (("IVAN", 20), ("PETR", 24 * 10)):
        start = (now + timedelta(hours=hours)).isoformat()
        booked = (now - timedelta(days=5)).isoformat()
        csv_text += f"D-{pid},{pid},DEMO-MRT,{start},30,{booked},phone,cash,scheduled\r\n"
    mis.import_csv(cfg, csv_text)
    with db.connect(cfg.db_path) as c:
        model.save(model.train(c.execute("SELECT * FROM appointments").fetchall(), cfg.tz),
                   cfg.model_path)
    scheduler.score(cfg)
    auth.create_user(cfg, LOGIN, PASSWORD, "admin")
    with db.tx(cfg.db_path) as c:
        ref = c.execute("SELECT patient_ref FROM appointments WHERE resource='DEMO-MRT' "
                        "ORDER BY starts_at DESC LIMIT 1").fetchone()[0]
        c.execute("INSERT INTO waitlist(patient_ref,resource,earliest,latest,created_at) "
                  "VALUES(?,?,?,?,?)", (ref, "DEMO-MRT", db.iso(now),
                                        db.iso(now + timedelta(days=30)), db.iso(now)))

    scheduler.quiet = lambda *_: False     # в демо можно проверять и ночью
    client = DemoMax()
    app = create_app(cfg, client)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    counter = [0]

    def event(kind, uid, payload=None, text=None):
        counter[0] += 1
        update = {"update_type": kind, "timestamp": counter[0],
                  "user": {"user_id": uid}, "payload": payload}
        if text is not None:
            update["message"] = {"sender": {"user_id": uid}, "body": {"text": text}}
        bot.handle(cfg, client, update)

    async def form(request: Request):
        # чужой сайт, открытый в том же браузере, не должен управлять демо
        origin = request.headers.get("origin")
        if origin not in (None, "null", *origins):
            return None
        data = parse_qs((await request.body())[:4096].decode("utf-8", "replace"))
        return {k: v[0] for k, v in data.items()}

    def button(action, label, **fields):
        hidden = "".join(f"<input type=hidden name={k} value='{escape(str(v))}'>"
                         for k, v in fields.items())
        return (f"<form method=post action=/demo/{action} style='display:inline'>{hidden}"
                f"<button>{escape(label)}</button></form> ")

    @app.get("/demo")
    def demo_page():
        parts = [
            "<p>Вымышленные данные. Вместо MAX — эта страница. Панель регистратуры: "
            f"<a href='/' target=_blank>открыть</a>, логин <b>{LOGIN}</b>, пароль "
            f"<b>{PASSWORD}</b>.</p><ol>"
            "<li>Нажмите «Подключить бота» у Ивана и Петра, затем «Согласен».</li>"
            "<li>«Запустить рассылку» — Иван получит напоминание.</li>"
            "<li>У Ивана нажмите «Отменить запись», потом снова «Запустить рассылку».</li>"
            "<li>У Петра нажмите «Да, записать».</li>"
            "<li>В панели (обновите страницу) появится «ВНЕСТИ В МИС».</li></ol>",
            "<p>" + button("run", "▶ Запустить рассылку") + "</p>",
            "<div style='display:flex;gap:2em;flex-wrap:wrap'>"]
        for pid, uid in PATIENTS.items():
            parts.append(f"<section style='flex:1;min-width:20em'><h2>{escape(TITLES[pid])}</h2>"
                         + button("connect", "Подключить бота", p=pid))
            for text, buttons in client.chats[str(uid)]:
                parts.append("<div style='border:1px solid #ccc;border-radius:10px;padding:8px;"
                             f"margin:8px 0'>{escape(text)}<br>")
                parts += [button("press", label, p=pid, payload=payload)
                          for label, payload in buttons]
                parts.append("</div>")
            parts.append(button("stop", "Написать «стоп»", p=pid) + "</section>")
        parts.append("</div>")
        return page("Демо: телефоны пациентов", "".join(parts))

    @app.post("/demo/{action}")
    async def demo_action(action: str, request: Request):
        data = await form(request)
        if data is None:
            return PlainTextResponse("forbidden", status_code=403)
        pid = data.get("p")
        if action == "run":
            scheduler.send_reminders(cfg, client)
            scheduler.offer_free_slots(cfg, client)
        elif pid in PATIENTS and action == "connect":
            token = bot.make_link(cfg, pid, "demo").split("start=")[1]
            event("bot_started", PATIENTS[pid], token)
        elif pid in PATIENTS and action == "press":
            event("message_callback", PATIENTS[pid], data.get("payload"))
        elif pid in PATIENTS and action == "stop":
            event("message_created", PATIENTS[pid], text="стоп")
        return RedirectResponse("/demo", status_code=303)

    return app, cfg, client


def main() -> None:
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    print("Готовлю вымышленные данные и обучаю модель...")
    app, _, _ = build(Path(__file__).with_name("demo_data"), port)
    url = f"http://127.0.0.1:{port}/demo"
    print(f"\nДемо: {url}\nОстановить: Ctrl+C или закрыть это окно\n")
    threading.Timer(1.5, webbrowser.open, (url,)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
