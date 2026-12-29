"""Emails the operator when a Health check goes bad, so nobody has to watch the console."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from email.message import EmailMessage
from typing import Any

import yaml

from community_stack.agent import health
from community_stack.announcements.connectors import email_transport
from community_stack.config_edit import get_value
from community_stack.redact import redact_text
from community_stack.subscriptions.email_transport import TransportError

logger = logging.getLogger(__name__)

CHECK_EVERY_SECONDS = 900
RECIPIENT = ("operations", "monitoring", "alert_email")
LABELS = {health.WARNING: "Needs attention", health.PROBLEM: "Problem"}


class AlertError(Exception):
    """An alert could not be sent; the message is shown on the Health page."""


def _config(context) -> dict:
    return yaml.safe_load(context.config_path.read_text(encoding="utf-8")) or {}


def _email_connection(context) -> dict[str, str]:
    """The email channel connected in the console, which alerts are sent through."""
    row = None
    if context.admin_db_path.is_file():
        conn = sqlite3.connect(f"file:{context.admin_db_path}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT values_json FROM channel_connections WHERE kind = 'email'"
            ).fetchone()
        except sqlite3.Error as exc:
            raise AlertError("The email connection could not be read.") from exc
        finally:
            conn.close()
    if row is None:
        raise AlertError("Connect email on the Channels page first.")
    return json.loads(row[0])


def send(context, recipient: str, subject: str, body: str) -> None:
    values = _email_connection(context)
    message = EmailMessage()
    message["From"] = values["from_address"]
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    try:
        email_transport(values).send(message)
    except (TransportError, OSError, ValueError, KeyError) as exc:
        raise AlertError(f"The last alert could not be sent: {exc}") from exc


class HealthAlerts:
    """Compares each round of checks with what was already reported.

    A check is reported once it has been bad twice in a row, so a restart or a deployment
    does not send anything, and reported again only if a warning becomes a problem. It is
    kept in memory as well as on disk, so a full disk cannot cause an email every round.
    """

    def __init__(self, context) -> None:
        self.context = context
        self.state = health.read_alert_state(context)
        self.previous_bad: set[str] | None = None

    def run_once(self) -> None:
        config = _config(self.context)
        recipient = get_value(config, RECIPIENT, "") or ""
        if not recipient or not get_value(config, ("operations", "monitoring", "enabled"), True):
            return
        if self.state.get("recipient") != recipient:
            # A new address starts afresh, and gets a message that proves alerts arrive.
            self.state = {"recipient": recipient, "reported": {}, "confirmed": False}
        reported: dict[str, str] = dict(self.state["reported"])
        checks = {
            check["name"]: check
            for check in health.current_checks(self.context, config)
            if check["status"] != health.OK
        }
        previous_bad = self.previous_bad
        self.previous_bad = set(checks)
        if previous_bad is None:
            previous_bad = set()

        bad = [
            check
            for name, check in checks.items()
            if name in previous_bad
            and (
                name not in reported
                or (reported[name] == health.WARNING and check["status"] == health.PROBLEM)
            )
        ]
        cleared = [name for name in reported if name not in checks and name not in previous_bad]
        if not bad and not cleared and self.state.get("confirmed"):
            return
        try:
            self._report(config, recipient, bad, cleared)
        except AlertError as exc:
            self._save({**self.state, "last_error": str(exc)[:300]})
            raise
        for check in bad:
            reported[check["name"]] = check["status"]
        for name in cleared:
            del reported[name]
        self._save({"recipient": recipient, "reported": reported, "confirmed": True})

    def _report(self, config: dict, recipient: str, bad: list[dict], cleared: list[str]) -> None:
        site = get_value(config, ("domain", "web"), None) or "your server"
        secrets = health._known_secrets(self.context) if bad else []
        lines = []
        if not self.state.get("confirmed"):
            lines += [f"This address now receives health alerts for {site}.", ""]
        for check in bad:
            # Details can quote a tool's error output.
            details = redact_text(check["details"], secrets)
            lines.append(f"{LABELS[check['status']]}: {check['name']}. {details}")
        lines += [f"Back to normal: {name}." for name in cleared]
        if site != "your server":
            lines += ["", f"Details: https://{site}/admin/health"]
        if any(check["status"] == health.PROBLEM for check in bad):
            subject = f"Problem on {site}: {', '.join(check['name'] for check in bad)}"
        elif bad:
            subject = f"Needs attention on {site}: {', '.join(check['name'] for check in bad)}"
        elif cleared:
            subject = f"Back to normal on {site}: {', '.join(cleared)}"
        else:
            subject = f"Health alerts are on for {site}"
        send(self.context, recipient, subject[:200], "\n".join(lines) + "\n")

    def _save(self, state: dict[str, Any]) -> None:
        self.state = state
        path = health.alert_state_path(self.context)
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(state), encoding="utf-8")
            path.chmod(0o600)
        except OSError:
            logger.exception("Could not save the alert state.")


class AlertMonitor(threading.Thread):
    """Runs the checks every quarter of an hour."""

    def __init__(self, context) -> None:
        super().__init__(name="health-alerts", daemon=True)
        self.alerts = HealthAlerts(context)
        self.stopped = threading.Event()

    def run(self) -> None:
        while not self.stopped.wait(CHECK_EVERY_SECONDS):
            try:
                self.alerts.run_once()
            except AlertError as exc:
                logger.warning("%s", exc)
            except Exception:
                logger.exception("Health alert check failed.")
