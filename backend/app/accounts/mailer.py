"""Outgoing email for password reset. Modes (MDA_EMAIL_MODE):

- resend:  the only live provider. Sends through Resend's HTTPS API with an API key (MDA_RESEND_API_KEY) from the
           verified sending domain. Resend answers with a message id when it queues the message; that is not proof of
           delivery, so the result is reported as accepted, never as delivered.
- capture: writes each message to MDA_EMAIL_CAPTURE_DIR as a JSON file. Local development and the e2e stack only.
- off:     sends nothing. Callers keep answering neutrally, and the failure is logged without any secret.

The Resend key is read from settings only and is never logged or returned.
"""
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from app.core.config import get_settings

log = logging.getLogger("mda.mailer")
RESEND_URL = "https://api.resend.com/emails"


class MailNotConfigured(RuntimeError):
    pass


@dataclass(frozen=True)
class SendResult:
    mode: str
    status: str  # "accepted" (Resend queued it) or "captured" (written to the local folder)


def _resend_message_id(r) -> str:
    """The id Resend returns for a queued message, or "" if the body is not what we expect."""
    try:
        message_id = r.json()["id"]
    except (ValueError, KeyError, TypeError):
        return ""
    return message_id if isinstance(message_id, str) else ""


def send(to: str, subject: str, text: str, html: str) -> SendResult:
    s = get_settings()
    if s.email_mode == "resend":
        if not (s.resend_api_key and s.email_from_address):
            raise MailNotConfigured("resend: MDA_RESEND_API_KEY or MDA_EMAIL_FROM_ADDRESS is not set")
        payload = {
            "from": f"{s.email_from_name} <{s.email_from_address}>",
            "to": [to],
            "subject": subject,
            "text": text,
            "html": html,
        }
        try:
            r = httpx.post(RESEND_URL, json=payload, timeout=10,
                           headers={"Authorization": f"Bearer {s.resend_api_key}"})
        except httpx.HTTPError as exc:
            raise MailNotConfigured(f"resend unreachable: {type(exc).__name__}") from None
        message_id = _resend_message_id(r) if r.status_code == 200 else ""
        if not message_id:
            raise MailNotConfigured(f"resend refused the message (HTTP {r.status_code})")
        log.info("resend queued message id=%s (queued is not delivered)", message_id)
        return SendResult(mode="resend", status="accepted")
    if s.email_mode == "capture":
        if not s.email_capture_allowed:
            raise MailNotConfigured("capture mode needs MDA_EMAIL_CAPTURE_ALLOWED=true (local and e2e only)")
        folder = Path(s.email_capture_dir or Path.home() / "mda-local-data" / "outbox")
        folder.mkdir(parents=True, exist_ok=True)
        item = {"to": to, "subject": subject, "text": text, "html": html, "at": datetime.now().isoformat()}
        (folder / f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}.json").write_text(
            json.dumps(item, ensure_ascii=False, indent=2))
        return SendResult(mode="capture", status="captured")
    raise MailNotConfigured("email is off (MDA_EMAIL_MODE=off)")
