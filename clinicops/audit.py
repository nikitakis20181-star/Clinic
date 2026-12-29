"""Журнал действий с HMAC-цепочкой: подмена или удаление записи обнаруживается."""
from . import db
from .crypto import pseudonym


def _mac(key: bytes, ts, actor, action, obj, prev) -> str:
    return pseudonym(key, "audit", "\x1f".join((ts, actor, action, obj, prev)))


def log(c, key: bytes, actor: str, action: str, obj: str = "") -> None:
    """Вызывать внутри транзакции db.tx."""
    last = c.execute("SELECT mac FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    prev = last["mac"] if last else ""
    ts = db.iso(db.now())
    c.execute("INSERT INTO audit(ts,actor,action,object,prev,mac) VALUES(?,?,?,?,?,?)",
              (ts, actor, action, obj, prev, _mac(key, ts, actor, action, obj, prev)))


def verify(path: str, key: bytes) -> bool:
    prev = ""
    with db.connect(path) as c:
        for r in c.execute("SELECT * FROM audit ORDER BY id"):
            expected = _mac(key, r["ts"], r["actor"], r["action"], r["object"], prev)
            if r["prev"] != prev or r["mac"] != expected:
                return False
            prev = r["mac"]
    return True
