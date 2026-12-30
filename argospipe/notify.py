import os
import smtplib
import sqlite3
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage

import keyring

from argospipe.config import NotifyConfig
from argospipe.core.models import RunMatch
from argospipe.credentials import SERVICE_NAME

PASSWORD_ENV = "ARGOSPIPE_SMTP_PASSWORD"
KEYRING_USERNAME = "smtp"
MAX_PER_RUN = 10
TIMEOUT_S = 30

Transport = Callable[[NotifyConfig, str, EmailMessage], None]


def get_smtp_password() -> str | None:
    env = os.environ.get(PASSWORD_ENV)
    if env:
        return env
    try:
        return keyring.get_password(SERVICE_NAME, KEYRING_USERNAME)
    except Exception:
        return None


def smtp_send(settings: NotifyConfig, password: str, message: EmailMessage) -> None:
    context = ssl.create_default_context()
    smtp: smtplib.SMTP
    if settings.port == smtplib.SMTP_SSL_PORT:
        smtp = smtplib.SMTP_SSL(settings.host, settings.port, timeout=TIMEOUT_S, context=context)
    else:
        smtp = smtplib.SMTP(settings.host, settings.port, timeout=TIMEOUT_S)
    with smtp:
        if settings.port != smtplib.SMTP_SSL_PORT:
            smtp.starttls(context=context)
        smtp.login(settings.user, password)
        smtp.send_message(message)


def build_message(settings: NotifyConfig, matches: list[RunMatch]) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = f"argospipe: {len(matches)} new offer(s)"
    message["From"] = settings.user
    message["To"] = settings.to
    message.set_content(
        "\n\n".join(
            f"{match.result.score} - {match.job.title} - {match.job.company}\n"
            f"{match.job.url or '(no link)'}"
            for match in matches
        )
    )
    return message


def notify_new(
    conn: sqlite3.Connection, settings: NotifyConfig, matches: list[RunMatch]
) -> str | None:
    """Mail the best matches not notified before. Return a warning when the mail fails.

    Offers over the cap, and offers of a failed mail, stay pending for the next run.
    """
    notified = {row[0] for row in conn.execute("SELECT fingerprint FROM notifications")}
    pending = [match for match in matches if match.job.fingerprint not in notified][:MAX_PER_RUN]
    if not pending:
        return None
    password = get_smtp_password()
    if not password:
        return (
            f"Notification mail skipped: no SMTP password. Set {PASSWORD_ENV} or store it in "
            f"the keychain ({SERVICE_NAME} / {KEYRING_USERNAME})."
        )
    try:
        smtp_send(settings, password, build_message(settings, pending))
    except (OSError, ValueError) as exc:
        # The server reply or the exception text can echo the credentials: report the type only.
        code = getattr(exc, "smtp_code", None)
        detail = f"{type(exc).__name__} {code}" if code else type(exc).__name__
        return f"Notification mail failed: {detail}."
    sent_at = datetime.now(UTC).isoformat(timespec="seconds")
    conn.executemany(
        "INSERT INTO notifications (fingerprint, notified_at) VALUES (?, ?)",
        [(match.job.fingerprint, sent_at) for match in pending],
    )
    conn.commit()
    return None
