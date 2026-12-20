"""Alert transports for email, JSON webhooks and Telegram."""
from __future__ import annotations

import json
import os
import smtplib
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any


@dataclass
class AlertConfig:
    email: str = ""
    webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""


def _result(sent: bool, detail: str, *, skipped: bool = False) -> dict[str, Any]:
    return {"sent": sent, "skipped": skipped, "detail": detail}


def _send_email(config: AlertConfig, subject: str, body: str) -> dict[str, Any]:
    if not config.email:
        return _result(False, "not configured", skipped=True)
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        return _result(False, "SMTP_HOST is not configured")
    port = int(os.environ.get("SMTP_PORT", "587") or 587)
    user = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASSWORD", "")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = user or f"diskpulse@{host}"
    message["To"] = config.email
    message.set_content(body)
    server = None
    try:
        server = smtplib.SMTP(host, port, timeout=10)
        if hasattr(server, "starttls"):
            server.starttls()
        if user and hasattr(server, "login"):
            server.login(user, password)
        if hasattr(server, "send_message"):
            server.send_message(message)
        else:
            server.sendmail(message["From"], [config.email], message.as_string())
        return _result(True, "sent")
    except Exception as exc:
        return _result(False, str(exc))
    finally:
        if server is not None and hasattr(server, "quit"):
            try:
                server.quit()
            except Exception:
                pass


def _post_json(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    response = urllib.request.urlopen(request, timeout=10)
    try:
        status = getattr(response, "status", 200)
        if hasattr(response, "read"):
            response.read()
    finally:
        if hasattr(response, "close"):
            response.close()
    if not 200 <= int(status) < 300:
        return _result(False, f"HTTP {status}")
    return _result(True, "sent")


def _send_webhook(config: AlertConfig, subject: str, body: str) -> dict[str, Any]:
    if not config.webhook_url:
        return _result(False, "not configured", skipped=True)
    try:
        return _post_json(config.webhook_url, {"subject": subject, "body": body})
    except Exception as exc:
        return _result(False, str(exc))


def _send_telegram(config: AlertConfig, subject: str, body: str) -> dict[str, Any]:
    if not config.telegram_bot_token or not config.telegram_chat_id:
        return _result(False, "not configured", skipped=True)
    url = f"https://api.telegram.org/bot{config.telegram_bot_token}/sendMessage"
    try:
        return _post_json(url, {
            "chat_id": config.telegram_chat_id,
            "text": f"{subject}\n\n{body}",
        })
    except Exception as exc:
        return _result(False, str(exc))


def send_alert(config: AlertConfig, subject: str, body: str) -> dict[str, Any]:
    """Send an alert through every configured transport and report each result."""
    return {
        "email": _send_email(config, subject, body),
        "webhook": _send_webhook(config, subject, body),
        "telegram": _send_telegram(config, subject, body),
    }
