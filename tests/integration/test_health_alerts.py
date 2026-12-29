"""Email alerts sent by the control agent when Health checks go bad."""

from pathlib import Path

import pytest
import yaml
from community_stack.admin.store import AdminStore
from community_stack.agent import alerts, health, settings
from community_stack.agent.operations import AgentContext
from community_stack.announcements.storage import AnnouncementStorage
from community_stack.config_edit import set_value
from community_stack.subscriptions.email_transport import TransportError

EMAIL = {
    "provider": "mailgun",
    "from_address": "news@real.org",
    "public_url": "https://real.org",
    "mailgun_domain": "mg.real.org",
    "mailgun_api_key": "key-that-must-stay-secret",
    "mailgun_region": "eu",
}
DISK = "Disk space"


class World:
    """The project, the checks it reports, and the emails that went out."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.context = AgentContext(root)
        self.bad: dict[str, tuple[str, str]] = {}
        self.sent: list = []
        self.fail = False

    def checks(self, context, config):
        return [
            {"name": "Backups", "status": health.OK, "details": "Fine."},
            *(
                {"name": name, "status": status, "details": details}
                for name, (status, details) in self.bad.items()
            ),
        ]

    def send(self, message) -> None:
        if self.fail:
            raise TransportError("Mailgun rejected the message (HTTP 401).", retryable=False)
        self.sent.append(message)

    def recipient(self, address: str) -> None:
        path = self.context.config_path
        text = set_value(path.read_text(encoding="utf-8"), alerts.RECIPIENT, address)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "stack"
    root.mkdir()
    (root / "community-stack.yaml").write_text(
        Path("config/example.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (root / ".env").write_text("RESTIC_PASSWORD=correct-horse-battery\n", encoding="utf-8")
    db = root / "data" / "announcements" / "announcements.db"
    AdminStore(db)
    AnnouncementStorage(db).save_connection("email", EMAIL, None)
    world = World(root)
    world.recipient("ops@real.org")
    monkeypatch.setattr(health, "current_checks", world.checks)
    # World.send stands in for the transport's send.
    monkeypatch.setattr(alerts, "email_transport", lambda values: world)
    return world


def confirmed(world) -> alerts.HealthAlerts:
    monitor = alerts.HealthAlerts(world.context)
    monitor.run_once()
    world.sent.clear()
    return monitor


def test_a_new_address_gets_one_confirmation(world):
    monitor = alerts.HealthAlerts(world.context)
    monitor.run_once()
    monitor.run_once()
    [message] = world.sent
    assert message["To"] == "ops@real.org"
    assert message["Subject"].startswith("Health alerts are on")

    alerts.HealthAlerts(world.context).run_once()  # the agent restarted
    assert len(world.sent) == 1


def test_no_address_sends_nothing(world):
    world.recipient("")
    world.bad[DISK] = (health.PROBLEM, "1 GB free.")
    monitor = alerts.HealthAlerts(world.context)
    monitor.run_once()
    monitor.run_once()
    assert world.sent == []


def test_lasting_trouble_is_reported_once_then_when_worse_then_when_over(world):
    monitor = confirmed(world)
    world.bad[DISK] = (health.WARNING, "4 GB free.")
    monitor.run_once()
    assert world.sent == []  # could be a restart
    for _ in range(3):
        monitor.run_once()
    [warning] = world.sent
    assert warning["Subject"].startswith("Needs attention")
    assert "4 GB free." in warning.get_content()

    world.bad[DISK] = (health.PROBLEM, "1 GB free.")
    monitor.run_once()
    monitor.run_once()
    assert [m["Subject"].split(" on ")[0] for m in world.sent] == ["Needs attention", "Problem"]

    world.bad.clear()
    for _ in range(3):
        monitor.run_once()
    assert len(world.sent) == 3
    assert "Back to normal: Disk space." in world.sent[-1].get_content()


def test_a_blip_is_never_reported(world):
    monitor = confirmed(world)
    for _ in range(3):
        world.bad["synapse"] = (health.PROBLEM, "Exited")
        monitor.run_once()
        world.bad.clear()
        monitor.run_once()
    assert world.sent == []


def test_a_failed_email_is_retried_and_shown_on_the_health_page(world):
    monitor = confirmed(world)
    config = yaml.safe_load(world.context.config_path.read_text(encoding="utf-8"))
    world.bad[DISK] = (health.PROBLEM, "1 GB free.")
    world.fail = True
    monitor.run_once()
    with pytest.raises(alerts.AlertError):
        monitor.run_once()
    [row] = health.alert_check(world.context, config)
    assert row["status"] == health.WARNING
    assert "HTTP 401" in row["details"]

    world.fail = False
    monitor.run_once()
    assert len(world.sent) == 1
    assert health.alert_check(world.context, config)[0]["status"] == health.OK


def test_a_full_disk_does_not_cause_an_email_every_round(world, monkeypatch):
    monitor = confirmed(world)

    def full(self, *args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", full)
    world.bad[DISK] = (health.PROBLEM, "0 GB free.")
    for _ in range(4):
        monitor.run_once()
    assert len(world.sent) == 1


def test_secrets_in_error_details_are_removed(world):
    monitor = confirmed(world)
    world.bad["Backups "] = (
        health.PROBLEM,
        "failed with correct-horse-battery and key-that-must-stay-secret",
    )
    monitor.run_once()
    monitor.run_once()
    body = world.sent[0].get_content()
    assert "correct-horse-battery" not in body
    assert "key-that-must-stay-secret" not in body


def test_missing_email_connection_is_explained(world):
    AnnouncementStorage(world.context.admin_db_path).delete_connection("email")
    with pytest.raises(alerts.AlertError, match="Connect email"):
        alerts.HealthAlerts(world.context).run_once()


def test_the_address_is_a_console_setting_that_can_be_emptied(world):
    key = "operations.monitoring.alert_email"
    plan = settings.build_plan(world.context, {key: "someone@real.org"})
    assert plan["_effective"] == {key: "someone@real.org"}
    assert settings.build_plan(world.context, {key: ""})["_effective"] == {key: ""}
    with pytest.raises(settings.SettingsError, match="valid email"):
        settings.build_plan(world.context, {key: "a@b.org\nBcc: x@y.org"})
