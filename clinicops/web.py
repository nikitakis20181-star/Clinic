"""Вебхук MAX и панель регистратуры. HTML собирается с обязательным экранированием."""
import hmac
import json
import logging
import time
from collections import defaultdict, deque
from datetime import timedelta
from html import escape
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from . import audit, auth, bot, db, model, report, scheduler
from .config import Config
from .crypto import decrypt, pseudonym

log = logging.getLogger("clinicops")
COOKIE = "co_session"
MAX_BODY = 64 * 1024
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Strict-Transport-Security": "max-age=31536000",
}
STYLE = ("<style>body{font:15px system-ui;margin:2em;max-width:70em}table{border-collapse:"
         "collapse;width:100%}td,th{border:1px solid #ccc;padding:4px 8px;text-align:left}"
         ".high{background:#ffe1dc}input,select,button{font:inherit;padding:4px}</style>")


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><html lang=ru><meta charset=utf-8><title>"
                        f"{escape(title)}</title>{STYLE}<h1>{escape(title)}</h1>{body}",
                        status_code=status)


async def read_body(request: Request, limit: int = MAX_BODY) -> bytes | None:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return body


def create_app(cfg: Config, client) -> FastAPI:
    db.init(cfg.db_path)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    attempts: dict = defaultdict(deque)

    @app.middleware("http")
    async def security_headers(request, call_next):
        try:
            response = await call_next(request)
        except Exception as e:  # наружу и в лог — без содержимого ошибки
            log.error("внутренняя ошибка: %s", type(e).__name__)
            response = PlainTextResponse("internal error", status_code=500)
        response.headers.update(HEADERS)
        return response

    @app.post("/webhook")
    async def webhook(request: Request):
        given = request.headers.get("x-max-bot-api-secret", "")
        if not hmac.compare_digest(given.encode(), cfg.webhook_secret.encode()):
            return JSONResponse({"ok": False}, status_code=401)
        body = await read_body(request)
        if body is None:
            return JSONResponse({"ok": False}, status_code=413)
        try:
            update = json.loads(body)
        except (ValueError, RecursionError):
            return JSONResponse({"ok": False}, status_code=400)
        await run_in_threadpool(bot.handle, cfg, client, update)
        return {"ok": True}

    def user(request: Request):
        return auth.session(cfg, request.cookies.get(COOKIE))

    async def form(request: Request) -> dict | None:
        body = await read_body(request, 8192)
        if body is None:
            return None
        return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}

    async def checked_post(request: Request):
        """Сессия + CSRF-токен для каждого изменяющего действия."""
        s, data = user(request), await form(request)
        if not s or data is None or not hmac.compare_digest(
                data.get("csrf", "").encode(), s["csrf"].encode()):
            return None, None
        return s, data

    def login_page(error: str = "", status: int = 200):
        return page("Вход", f"<p>{escape(error)}</p><form method=post action=/login>"
                    "<input name=username placeholder=Логин required> "
                    "<input name=password type=password placeholder=Пароль required> "
                    "<button>Войти</button></form>", status)

    @app.get("/login")
    def login_form():
        return login_page()

    @app.post("/login")
    async def do_login(request: Request):
        ip = request.client.host if request.client else "?"
        queue, t = attempts[ip], time.monotonic()
        while queue and t - queue[0] > 60:
            queue.popleft()
        if len(queue) >= 10:
            return login_page("Слишком много попыток. Подождите минуту.", 429)
        queue.append(t)
        data = await form(request) or {}
        token = await run_in_threadpool(
            auth.login, cfg, data.get("username", ""), data.get("password", ""))
        if not token:
            return login_page("Не удалось войти.", 401)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, token, httponly=True, secure=cfg.secure_cookies,
                        samesite="strict", max_age=int(auth.SESSION_TTL.total_seconds()))
        return resp

    @app.post("/logout")
    async def do_logout(request: Request):
        s, _ = await checked_post(request)
        if s:
            auth.logout(cfg, request.cookies[COOKIE])
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    @app.get("/")
    def dashboard(request: Request):
        s = user(request)
        if not s:
            return RedirectResponse("/login", status_code=303)
        csrf = f"<input type=hidden name=csrf value='{escape(s['csrf'])}'>"
        rows = report.upcoming(cfg)
        m = model.load(cfg.model_path)
        threshold = m["high_threshold"] if m and m["usable"] else 2.0
        with db.tx(cfg.db_path) as c:   # просмотр идентификаторов пациентов фиксируется
            audit.log(c, cfg.hmac_key, s["username"], "view_dashboard", f"rows={len(rows)}")
        parts = [f"<form method=post action=/logout>{csrf}<button>Выйти</button></form>",
                 "<h2>Прогноз пустых окон</h2><table><tr><th>День<th>Аппарат<th>Записей"
                 "<th>Ожидаемо не придут</tr>"]
        for (day, res), (n, exp) in sorted(report.expected_empty(cfg, rows).items()):
            parts.append(f"<tr><td>{day:%d.%m}<td>{escape(res)}<td>{n}<td>{exp:.1f}")
        parts.append("</table><h2>Ближайшие записи</h2><table><tr><th>Время<th>Аппарат"
                     "<th>ID в МИС<th>Статус<th>Риск</tr>")
        labels = {"scheduled": "записан", "confirmed": "подтвердил", "cancelled": "отменил",
                  "pending_registrar": "ВНЕСТИ В МИС", "completed": "был", "noshow": "не был"}
        for r in rows:
            mis_id = decrypt(cfg.data_key, "mis:" + r["patient_ref"], r["mis_id_enc"])
            risk = "—" if r["risk"] is None else f"{r['risk']:.0%}"
            high = (r["risk"] or 0) >= threshold
            # по контрольной группе риск не показываем, чтобы не исказить замер эффекта
            if scheduler.in_control(cfg, r["patient_ref"]):
                risk, high = "контроль", False
            cls = " class=high" if high else ""
            parts.append(f"<tr{cls}><td>{escape(scheduler.when(cfg, r['starts_at']))}"
                         f"<td>{escape(r['resource'])}<td>{escape(mis_id)}"
                         f"<td>{labels.get(r['status'], '')}<td>{risk}")
        parts.append(
            "</table><h2>Подключить пациента (после подписи согласия)</h2>"
            f"<form method=post action=/link>{csrf}<input name=patient_id "
            "placeholder='ID пациента в МИС' required> <button>Выдать ссылку</button></form>"
            "<h2>Добавить в лист ожидания</h2>"
            f"<form method=post action=/waitlist>{csrf}<input name=patient_id "
            "placeholder='ID пациента в МИС' required> <input name=resource "
            "placeholder=Аппарат required> <input name=days type=number min=1 max=60 value=7> "
            "дней <button>Добавить</button></form>")
        if s["role"] == "admin":
            since = db.iso(db.now() - timedelta(days=90))
            parts.append("<h2>Эффект за 90 дней</h2><table><tr><th>Группа<th>Визитов<th>Неявок"
                         "<th>Доля (95% интервал)<th>Отмен</tr>")
            for name, g in report.effect(cfg, since).items():
                rate = "—" if g["rate"] is None else (
                    f"{g['rate']:.1%} ({g['ci'][0]:.1%}–{g['ci'][1]:.1%})")
                title = "с ИИ" if name == "test" else "контрольная"
                parts.append(f"<tr><td>{title}<td>{g['visits']}<td>{g['noshow']}<td>{rate}"
                             f"<td>{g['cancelled']}")
            parts.append("</table>")
        return page(f"{cfg.clinic_name}: диспетчер расписания", "".join(parts))

    @app.post("/link")
    async def link(request: Request):
        s, data = await checked_post(request)
        if not s:
            return PlainTextResponse("forbidden", status_code=403)
        try:
            url = bot.make_link(cfg, data.get("patient_id", "").strip(), s["username"])
        except LookupError:
            return page("Не найдено", "<p>Пациента нет в расписании.</p>", 404)
        return page("Ссылка для пациента (24 часа, одноразовая)",
                    f"<p><code>{escape(url)}</code></p><p><a href='/'>Назад</a></p>")

    @app.post("/waitlist")
    async def waitlist(request: Request):
        s, data = await checked_post(request)
        if not s:
            return PlainTextResponse("forbidden", status_code=403)
        ref = pseudonym(cfg.hmac_key, "patient", data.get("patient_id", "").strip())
        resource = data.get("resource", "").strip()[:40]
        try:
            days = int(data.get("days", "7"))
        except ValueError:
            days = 0
        with db.tx(cfg.db_path) as c:
            known = c.execute("SELECT 1 FROM patients WHERE ref=?", (ref,)).fetchone()
            real = c.execute("SELECT 1 FROM appointments WHERE resource=? LIMIT 1",
                             (resource,)).fetchone()
            if not known or not real or not 1 <= days <= 60:
                return page("Проверьте данные", "<p><a href='/'>Назад</a></p>", 400)
            now = db.now()
            c.execute("INSERT INTO waitlist(patient_ref,resource,earliest,latest,created_at) "
                      "VALUES(?,?,?,?,?)", (ref, resource, db.iso(now),
                                            db.iso(now + timedelta(days=days)), db.iso(now)))
            audit.log(c, cfg.hmac_key, s["username"], "waitlist_add", ref[:12])
        return RedirectResponse("/", status_code=303)

    return app


