"""Настройки. Все секреты берутся только из переменных окружения."""
import base64
import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Config:
    db_path: str
    data_key: bytes          # 32 байта: шифрование идентификаторов (AES-256-GCM)
    hmac_key: bytes          # 32 байта: псевдонимы и цепочка аудита
    webhook_secret: str      # заголовок X-Max-Bot-Api-Secret
    max_token: str
    bot_name: str
    clinic_name: str
    clinic_phone: str
    tz: ZoneInfo
    model_path: str
    secure_cookies: bool = True
    max_api: str = "https://platform-api2.max.ru"
    ca_bundle: str | None = None   # сертификат Минцифры, если системе он неизвестен
    control_share: int = 20        # % пациентов в контрольной группе (замер эффекта)

    @staticmethod
    def from_env(env=None) -> "Config":
        env = os.environ if env is None else env

        def need(name: str) -> str:
            value = env.get(name, "")
            if not value:
                raise RuntimeError(f"Не задана переменная окружения {name}")
            return value

        def key(name: str) -> bytes:
            raw = base64.urlsafe_b64decode(need(name))
            if len(raw) != 32:
                raise RuntimeError(f"{name}: нужен ключ ровно 32 байта в base64")
            return raw

        data_key, hmac_key = key("CO_DATA_KEY"), key("CO_HMAC_KEY")
        if data_key == hmac_key:
            raise RuntimeError("CO_DATA_KEY и CO_HMAC_KEY должны различаться")
        secret = need("CO_WEBHOOK_SECRET")
        if len(secret) < 32 or not all(c.isascii() and (c.isalnum() or c == "-") for c in secret):
            raise RuntimeError("CO_WEBHOOK_SECRET: минимум 32 символа A-Z a-z 0-9 -")
        api = env.get("CO_MAX_API", "https://platform-api2.max.ru")
        if not api.startswith("https://"):
            raise RuntimeError("CO_MAX_API должен начинаться с https://")
        return Config(
            db_path=env.get("CO_DB", "clinicops.db"),
            data_key=data_key,
            hmac_key=hmac_key,
            webhook_secret=secret,
            max_token=need("CO_MAX_TOKEN"),
            bot_name=need("CO_BOT_NAME"),
            clinic_name=env.get("CO_CLINIC_NAME", "Клиника"),
            clinic_phone=env.get("CO_CLINIC_PHONE", ""),
            tz=ZoneInfo(env.get("CO_TZ", "Europe/Saratov")),
            model_path=env.get("CO_MODEL", "model.json"),
            secure_cookies=env.get("CO_INSECURE_COOKIES") != "1",
            max_api=api,
            ca_bundle=env.get("CO_CA_BUNDLE") or None,
            control_share=int(env.get("CO_CONTROL_SHARE", "20")),
        )
