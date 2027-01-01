"""Delivery. Telegram if configured, otherwise console. Never fails the scan."""
from __future__ import annotations

import os
from pathlib import Path

import requests


def _creds(cfg) -> tuple[str | None, str | None]:
    tg = cfg.raw.get("telegram", {})
    token = os.environ.get(tg.get("bot_token_env", "TELEGRAM_BOT_TOKEN"), "")
    chat = os.environ.get(tg.get("chat_id_env", "TELEGRAM_CHAT_ID"), "")
    return (token or None), (chat or None)


def send_text(cfg, text: str) -> bool:
    token, chat = _creds(cfg)
    if not token or not chat:
        print(text)
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text}, timeout=20)
        return r.ok
    except Exception as exc:
        print(f"[telegram] send failed: {exc}")
        print(text)
        return False


def send_photo(cfg, image: Path, caption: str) -> bool:
    token, chat = _creds(cfg)
    if not token or not chat:
        return False
    try:
        with open(image, "rb") as fh:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
                              data={"chat_id": chat, "caption": caption[:1000]},
                              files={"photo": fh}, timeout=40)
        return r.ok
    except Exception as exc:
        print(f"[telegram] photo failed: {exc}")
        return False
