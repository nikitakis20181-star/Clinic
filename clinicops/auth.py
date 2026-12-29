"""Пароли, сессии, блокировка после неудачных попыток."""
import hashlib
import hmac
import secrets
from datetime import timedelta

from . import audit, db
from .config import Config
from .crypto import token_hash

SESSION_TTL = timedelta(hours=8)
MAX_FAILS, LOCK = 5, timedelta(minutes=15)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1,
                            maxmem=64 * 1024 * 1024)
    return salt.hex() + "$" + digest.hex()


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


_DUMMY = hash_password("no-such-user")


def create_user(cfg: Config, username: str, password: str, role: str) -> None:
    if len(password) < 12:
        raise ValueError("пароль должен быть не короче 12 символов")
    with db.tx(cfg.db_path) as c:
        c.execute("INSERT INTO users(username,pw_hash,role) VALUES(?,?,?)",
                  (username, hash_password(password), role))
        audit.log(c, cfg.hmac_key, "cli", "user_created", f"{username}:{role}")


def delete_user(cfg: Config, username: str) -> bool:
    with db.tx(cfg.db_path) as c:
        c.execute("DELETE FROM sessions WHERE username=?", (username,))
        done = c.execute("DELETE FROM users WHERE username=?", (username,)).rowcount == 1
        audit.log(c, cfg.hmac_key, "cli", "user_deleted", username)
    return done


def login(cfg: Config, username: str, password: str) -> str | None:
    username, password = username[:64], password[:256]
    now = db.now()
    with db.connect(cfg.db_path) as c:
        user = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    # хеш считается всегда: время ответа не выдаёт, есть ли такой пользователь
    good = check_password(password, user["pw_hash"] if user else _DUMMY) and user is not None
    with db.tx(cfg.db_path) as c:
        user = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            return None
        if user["locked_until"] and user["locked_until"] > db.iso(now):
            return None
        if not good:
            fails = user["failed"] + 1
            locked = db.iso(now + LOCK) if fails >= MAX_FAILS else None
            c.execute("UPDATE users SET failed=?, locked_until=? WHERE username=?",
                      (0 if locked else fails, locked, username))
            audit.log(c, cfg.hmac_key, username, "login_failed")
            return None
        token = secrets.token_urlsafe(32)
        c.execute("UPDATE users SET failed=0, locked_until=NULL WHERE username=?", (username,))
        c.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                  (token_hash(token), username, secrets.token_urlsafe(32),
                   db.iso(now + SESSION_TTL)))
        audit.log(c, cfg.hmac_key, username, "login")
    return token


def session(cfg: Config, token: str | None):
    if not token:
        return None
    with db.connect(cfg.db_path) as c:
        return c.execute(
            "SELECT s.username, s.csrf, u.role FROM sessions s JOIN users u USING(username) "
            "WHERE s.token_hash=? AND s.expires_at>?",
            (token_hash(token), db.iso(db.now()))).fetchone()


def logout(cfg: Config, token: str) -> None:
    with db.tx(cfg.db_path) as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
