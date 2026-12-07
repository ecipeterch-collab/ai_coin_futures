"""Telegram alerts with the standard library only (never raises)."""

from __future__ import annotations

import json
import urllib.request


class Notifier:
    def __init__(self, enabled: bool = False, token: str = "", chat_id: str = "") -> None:
        self.enabled = enabled
        self.token = token
        self.chat_id = chat_id

    @classmethod
    def from_settings(cls, settings) -> "Notifier":
        return cls(settings.telegram_enabled, settings.telegram_token, settings.telegram_chat_id)

    def send(self, text: str) -> bool:
        if not (self.enabled and self.token and self.chat_id):
            return False
        try:
            data = json.dumps({"chat_id": self.chat_id, "text": text}).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                data=data,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=15) as res:
                return res.status == 200
        except Exception:
            return False
