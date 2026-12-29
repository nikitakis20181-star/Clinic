"""Команды: python -m clinicops <команда>. Справка: python -m clinicops -h"""
import argparse
import base64
import getpass
import json
import logging
import secrets
import time
from pathlib import Path

from . import audit, auth, db, mis, model, scheduler, synth
from .config import Config
from .maxapi import MaxClient


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="clinicops")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keys", help="сгенерировать ключи")
    sub.add_parser("init", help="создать базу")
    sub.add_parser("demo-data", help="вымышленный CSV").add_argument("file")
    sub.add_parser("import", help="загрузить CSV из МИС").add_argument("file")
    sub.add_parser("train", help="обучить модель")
    u = sub.add_parser("add-user")
    u.add_argument("username")
    u.add_argument("role", choices=["admin", "registrar"])
    sub.add_parser("del-user", help="удалить сотрудника").add_argument("username")
    sub.add_parser("serve", help="веб-сервер (за HTTPS-прокси)")
    sub.add_parser("worker", help="напоминания и лист ожидания")
    sub.add_parser("check-audit")
    args = ap.parse_args()

    if args.cmd == "keys":
        for name in ("CO_DATA_KEY", "CO_HMAC_KEY"):
            print(f"{name}={base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()}")
        print(f"CO_WEBHOOK_SECRET={secrets.token_hex(32)}")
        return
    if args.cmd == "demo-data":
        Path(args.file).write_text(synth.generate(), encoding="utf-8")
        return

    cfg = Config.from_env()
    db.init(cfg.db_path)
    if args.cmd == "import":
        print("загружено строк:", mis.import_csv(cfg, Path(args.file).read_text("utf-8-sig")))
    elif args.cmd == "train":
        with db.connect(cfg.db_path) as c:
            rows = c.execute("SELECT * FROM appointments").fetchall()
        m = model.train(rows, cfg.tz)
        model.save(m, cfg.model_path)
        print(json.dumps(m["metrics"], indent=2))
        print("модель включена" if m["usable"] else "модель НЕ лучше базовой и не используется")
        print("записей оценено:", scheduler.score(cfg))
    elif args.cmd == "add-user":
        auth.create_user(cfg, args.username, getpass.getpass("Пароль (от 12 символов): "),
                         args.role)
    elif args.cmd == "del-user":
        print("удалён" if auth.delete_user(cfg, args.username) else "нет такого пользователя")
    elif args.cmd == "serve":
        import uvicorn

        from .web import create_app
        # только localhost: наружу сервис выходит через HTTPS-прокси
        uvicorn.run(create_app(cfg, MaxClient(cfg)), host="127.0.0.1", port=8000,
                    access_log=False, proxy_headers=True, forwarded_allow_ips="127.0.0.1")
    elif args.cmd == "worker":
        client = MaxClient(cfg)
        last_purge = 0.0
        while True:
            try:
                scheduler.score(cfg)
                scheduler.send_reminders(cfg, client)
                scheduler.offer_free_slots(cfg, client)
                if time.monotonic() - last_purge > 86400 or not last_purge:
                    scheduler.purge(cfg)
                    last_purge = time.monotonic()
            except Exception as e:
                logging.error("worker: %s", type(e).__name__)
            time.sleep(60)
    elif args.cmd == "check-audit":
        ok = audit.verify(cfg.db_path, cfg.hmac_key)
        print("журнал цел" if ok else "ЖУРНАЛ ИЗМЕНЁН")
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
