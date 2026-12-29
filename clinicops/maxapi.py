"""Минимальный клиент MAX Bot API (https://dev.max.ru/docs-api)."""
import logging
import ssl

import httpx

from .config import Config

log = logging.getLogger("clinicops")


class MaxClient:
    def __init__(self, cfg: Config, transport: httpx.BaseTransport | None = None):
        verify = ssl.create_default_context()
        if cfg.ca_bundle:
            verify.load_verify_locations(cfg.ca_bundle)
        self._http = httpx.Client(
            base_url=cfg.max_api, headers={"Authorization": cfg.max_token},
            timeout=10, verify=verify, transport=transport, follow_redirects=False)

    def send(self, user_id: str, text: str, buttons: list[tuple[str, str]] = ()) -> bool:
        body: dict = {"text": text[:4000]}
        if buttons:
            body["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": [
                [{"type": "callback", "text": t, "payload": p}] for t, p in buttons]}}]
        try:
            resp = self._http.post("/messages", params={"user_id": int(user_id)}, json=body)
            resp.raise_for_status()
            return True
        except httpx.HTTPError as e:
            # в лог — только тип ошибки: без токена, адресата и текста
            log.warning("MAX: сообщение не отправлено (%s)", type(e).__name__)
            return False
