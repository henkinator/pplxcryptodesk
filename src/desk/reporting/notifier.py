"""Outbound-only notification channels: Console, Telegram, Slack, Fanout.

SAFETY: every notifier in this module can only SEND messages. There is no
webhook server, no slash-command handler, and no code path that reads
inbound messages, updates, or commands from any of these services. Nothing
here can place, cancel, or modify an order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import requests

from desk.logging_setup import get_logger

logger = get_logger("reporting.notifier")


def _redact_error(exc: Exception, secrets: tuple[str, ...]) -> str:
    """Return ``str(exc)`` with any secret substrings removed.

    ``requests`` exception messages embed the full request URL, which for
    Telegram contains the bot token and for Slack is the webhook URL itself,
    so raw exception text must never reach the logs.
    """
    message = str(exc)
    for secret in secrets:
        if secret:
            message = message.replace(secret, "<redacted>")
    return message


class Notifier(Protocol):
    """Protocol for a strictly outbound notification channel."""

    name: str

    def send(self, text: str, blocks: dict[str, Any] | None = None) -> bool:
        """Send ``text`` (and optional rich ``blocks``). Returns True on success."""
        ...


@dataclass
class ConsoleNotifier:
    """Prints notifications to stdout. Always available; useful for local
    development and as a guaranteed fallback channel."""

    name: str = "console"

    def send(self, text: str, blocks: dict[str, Any] | None = None) -> bool:
        print(f"[notify:{self.name}] {text}")
        return True


@dataclass
class TelegramNotifier:
    """Sends outbound messages via the Telegram Bot API `sendMessage` call
    only. Never polls `getUpdates` and never registers a webhook."""

    bot_token: str
    chat_id: str
    name: str = "telegram"
    timeout_seconds: float = 10.0
    session: requests.Session = field(default_factory=requests.Session)

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send(self, text: str, blocks: dict[str, Any] | None = None) -> bool:
        if not self.is_configured:
            logger.warning("telegram_not_configured")
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            response = self.session.post(
                url,
                json={"chat_id": self.chat_id, "text": text, "parse_mode": "Markdown"},
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            return True
        except requests.RequestException as exc:
            logger.warning(
                "telegram_send_failed",
                extra={"extra_fields": {"error": _redact_error(exc, (self.bot_token,))}},
            )
            return False


@dataclass
class SlackNotifier:
    """Sends outbound Slack messages via either an incoming webhook URL or a
    bot token + `chat.postMessage`. Purely outbound — no event subscriptions,
    no slash commands, no interactivity endpoints are used anywhere."""

    webhook_url: str = ""
    bot_token: str = ""
    channel_id: str = ""
    name: str = "slack"
    timeout_seconds: float = 10.0
    session: requests.Session = field(default_factory=requests.Session)

    @property
    def is_configured(self) -> bool:
        return bool(self.webhook_url) or bool(self.bot_token and self.channel_id)

    def send(self, text: str, blocks: dict[str, Any] | None = None) -> bool:
        if not self.is_configured:
            logger.warning("slack_not_configured")
            return False
        payload: dict[str, Any] = blocks.copy() if blocks else {"text": text}
        payload.setdefault("text", text)

        if self.webhook_url:
            try:
                response = self.session.post(
                    self.webhook_url, json=payload, timeout=self.timeout_seconds
                )
                response.raise_for_status()
                return True
            except requests.RequestException as exc:
                logger.warning(
                    "slack_webhook_send_failed",
                    extra={"extra_fields": {"error": _redact_error(exc, (self.webhook_url,))}},
                )
                return False

        try:
            response = self.session.post(
                "https://slack.com/api/chat.postMessage",
                headers={"Authorization": f"Bearer {self.bot_token}"},
                json={**payload, "channel": self.channel_id},
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
            if not body.get("ok", False):
                logger.warning(
                    "slack_api_error", extra={"extra_fields": {"error": body.get("error")}}
                )
                return False
            return True
        except requests.RequestException as exc:
            logger.warning(
                "slack_bot_send_failed",
                extra={"extra_fields": {"error": _redact_error(exc, (self.bot_token,))}},
            )
            return False


@dataclass
class FanoutNotifier:
    """Sends to every configured notifier, collecting per-channel results."""

    notifiers: list[Notifier]
    name: str = "fanout"

    def send(self, text: str, blocks: dict[str, Any] | None = None) -> dict[str, bool]:
        """Send to all notifiers; returns a map of notifier name -> success."""
        results: dict[str, bool] = {}
        for notifier in self.notifiers:
            try:
                results[notifier.name] = bool(notifier.send(text, blocks))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "notifier_raised",
                    extra={"extra_fields": {"notifier": notifier.name, "error": str(exc)}},
                )
                results[notifier.name] = False
        return results


def build_default_fanout(settings: Any) -> FanoutNotifier:
    """Build a FanoutNotifier from Settings, including only channels that
    have their required configuration present. Console is always included."""
    notifiers: list[Notifier] = [ConsoleNotifier()]

    telegram = TelegramNotifier(
        bot_token=settings.telegram_bot_token, chat_id=settings.telegram_chat_id
    )
    if telegram.is_configured:
        notifiers.append(telegram)

    slack = SlackNotifier(
        webhook_url=settings.slack_webhook_url,
        bot_token=settings.slack_bot_token,
        channel_id=settings.slack_channel_id,
    )
    if slack.is_configured:
        notifiers.append(slack)

    return FanoutNotifier(notifiers=notifiers)
