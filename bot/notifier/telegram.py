"""Gửi thông báo và nhận lệnh điều khiển qua Telegram.

Chỉ chấp nhận lệnh từ đúng ``TELEGRAM_CHAT_ID``; tin nhắn từ chat khác bị bỏ qua.
Không có token thì chỉ ghi log (bot vẫn chạy bình thường).
"""

from __future__ import annotations

import logging

import requests

log = logging.getLogger(__name__)

COMMANDS = {"/status", "/pause", "/resume", "/closeall", "/help"}


class Notifier:
    """Giao diện tối thiểu: ``send(text)`` và ``poll_commands() -> list[str]``."""

    def send(self, text: str) -> None:
        log.info("THÔNG BÁO: %s", text.replace("\n", " | "))

    def poll_commands(self) -> list[str]:
        return []


class TelegramNotifier(Notifier):
    def __init__(self, token: str, chat_id: str, session: requests.Session | None = None, timeout: float = 10.0):
        if not token or not chat_id:
            raise ValueError("thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID")
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = str(chat_id)
        self.session = session or requests.Session()
        self.timeout = timeout
        self.offset: int | None = None

    def send(self, text: str) -> None:
        super().send(text)
        try:
            r = self.session.post(f"{self.base}/sendMessage",
                                  json={"chat_id": self.chat_id, "text": text[:4000],
                                        "disable_web_page_preview": True}, timeout=self.timeout)
            if r.status_code != 200:
                log.warning("Telegram sendMessage HTTP %s: %s", r.status_code, r.text[:200])
        except requests.RequestException as exc:
            log.warning("Telegram lỗi mạng: %s", exc)

    def poll_commands(self) -> list[str]:
        params = {"timeout": 0, "allowed_updates": '["message"]'}
        if self.offset is not None:
            params["offset"] = self.offset
        try:
            r = self.session.get(f"{self.base}/getUpdates", params=params, timeout=self.timeout)
            data = r.json()
        except (requests.RequestException, ValueError) as exc:
            log.warning("Telegram getUpdates lỗi: %s", exc)
            return []
        out = []
        for upd in data.get("result", []):
            self.offset = int(upd["update_id"]) + 1
            msg = upd.get("message") or {}
            if str(msg.get("chat", {}).get("id")) != self.chat_id:
                log.warning("Bỏ qua lệnh từ chat lạ %s", msg.get("chat", {}).get("id"))
                continue
            cmd = (msg.get("text") or "").strip().split()[0:1]
            if cmd:
                c = cmd[0].split("@")[0].lower()
                if c in COMMANDS:
                    out.append(c)
        return out
