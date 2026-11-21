"""Service settings through the agent: YAML edits, plan, apply, rollback, and the console."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest
import yaml
from community_stack.admin.app import create_app
from community_stack.admin.store import AdminStore
from community_stack.agent import service_catalogue
from community_stack.agent import settings as agent_settings
from community_stack.agent.operations import AgentContext
from community_stack.agent.server import AgentService, AgentSocketServer
from community_stack.backup import BackupError
from community_stack.config_edit import set_value, write_in_place
from fastapi.testclient import TestClient

PASSWORD = "a-long-safe-test-password"


class FakeDocker:
    """Stands in for docker compose: records calls and reports a chosen container state."""

    def __init__(self, state: str = "running", health: str = "healthy"):
        self.state = state
        self.health = health
        self.calls: list[tuple[str, list[str]]] = []
        self.running: dict[str, bool] = {}

    def run_compose(self, project_dir, args, env_file=None, capture_output=False):
        service = Path(project_dir).name
        self.calls.append((service, list(args)))
        if args[0] in ("up", "restart"):
            self.running[service] = True
        elif args[0] == "down":
            self.running[service] = False
        if args[0] == "ps":
            if not self.running.get(service):
                return subprocess.CompletedProcess(args, 0, "", "")
            row = {"Name": f"community_{service}", "State": self.state, "Health": self.health}
            return subprocess.CompletedProcess(args, 0, json.dumps(row) + "\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "stack"
    (root / "data" / "matrix").mkdir(parents=True)
    (root / "community-stack.yaml").write_text(
        Path("config/example.yaml")
        .read_text(encoding="utf-8")
        .replace('encryption: "restic"', 'encryption: "none"'),
        encoding="utf-8",
    )
    (root / ".env").write_text("RESTIC_PASSWORD=unused\n", encoding="utf-8")
    store = AdminStore(root / "data" / "announcements" / "announcements.db")
    store.create_admin("olga", PASSWORD)
    fake = FakeDocker()
    fake.running = {"element": True, "matrix": True}
    monkeypatch.setattr(agent_settings.docker, "run_compose", fake.run_compose)
    monkeypatch.setattr(agent_settings.docker, "ensure_network", lambda name: True)
    monkeypatch.setattr(agent_settings, "HEALTH_POLL_SECONDS", 0)
    return root, fake


def context(root: Path) -> AgentContext:
    return AgentContext(project_dir=root)


def test_yaml_edits_keep_comments_and_the_file_inode(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        'project:\n  name: "x" # keep me\n  profile: "starter"\n'
        "operations:\n  backups:\n    enabled: true # and me\n",
        encoding="utf-8",
    )
    inode = os.stat(path).st_ino
    text = set_value(path.read_text(encoding="utf-8"), ("project", "timezone"), "Europe/Paris")
    text = set_value(text, ("operations", "backups", "enabled"), False)
    write_in_place(path, text)

    assert os.stat(path).st_ino == inode
    assert "# keep me" in text and "enabled: false # and me" in text
    assert yaml.safe_load(text)["project"]["timezone"] == "Europe/Paris"
    # A service with no section yet gets one, and the rest of the file is unchanged.
    created = set_value(text, ("services", "element", "enabled"), True)
    assert yaml.safe_load(created)["services"]["element"] == {"enabled": True}
    assert "# keep me" in created and "enabled: false # and me" in created


def test_plan_shows_the_diff_without_changing_anything(project):
    root, fake = project
    before = (root / "community-stack.yaml").read_text(encoding="utf-8")

    plan = agent_settings.build_plan(
        context(root),
        {"project.timezone": "Europe/Paris", "operations.backups.retention_days": "14"},
    )

    assert [change["key"] for change in plan["changes"]] == ["project.timezone"]
    assert '+  timezone: "Europe/Paris"' in plan["diff"]
    assert not plan["needs_password"]
    assert (root / "community-stack.yaml").read_text(encoding="utf-8") == before
    assert fake.calls == []


def test_vikunja_can_be_enabled_from_a_legacy_configuration(project):
    root, _ = project
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["services"].pop("vikunja")
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    plan = agent_settings.build_plan(context(root), {"services.vikunja.enabled": "true"})
    proposed = yaml.safe_load(plan["_new_text"])

    assert proposed["services"]["vikunja"]["enabled"] is True
    assert proposed["services"]["vikunja"]["version"] == "2.7.1"
    assert "https://tasks.example.org/" in plan["warnings"][0]


def test_stale_agent_does_not_report_a_full_settings_form_as_too_many(project, monkeypatch):
    root, _ = project
    settings = dict(agent_settings.SETTINGS)
    settings.pop("services.vikunja.enabled")
    monkeypatch.setattr(agent_settings, "SETTINGS", settings)
    submitted = {
        "project.timezone": "UTC",
        "operations.backups.schedule": "daily",
        "operations.backups.retention_days": "14",
        "operations.backups.encryption": "none",
        "services.element.enabled": "true",
        "services.signal.enabled": "false",
        "services.whatsapp_bridge.enabled": "false",
        "services.matrix.enabled": "true",
        "services.vikunja.allow_registration": "false",
        "services.vikunja.enable_link_sharing": "false",
        "services.facilmap.enabled": "false",
        "services.facilmap.hostname": "maps.example.org",
        "services.vikunja.enabled": "false",
    }

    with pytest.raises(agent_settings.SettingsError, match="cannot be changed"):
        agent_settings.build_plan(context(root), submitted)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"project.timezone": "Mars/Olympus"}, "not a known time zone"),
        ({"operations.backups.retention_days": "0"}, "between 1 and 3650"),
        ({"services.matrix.allow_registration": "true"}, "cannot be changed"),
        ({"services.element.enabled": "maybe"}, "on or off"),
        ({}, "No changes"),
    ],
)
def test_invalid_changes_are_explained(project, changes, message):
    root, _ = project
    with pytest.raises(agent_settings.SettingsError, match=message):
        agent_settings.build_plan(context(root), changes)


def test_field_map_rejects_an_invalid_tile_template_and_git_ref(project):
    root, _ = project
    with pytest.raises(agent_settings.SettingsError, match="HTTPS tile URL"):
        agent_settings.build_plan(
            context(root), {"services.field_map.tile_url": "http://tiles.example.org/{z}/{x}/{y}"}
        )
    with pytest.raises(agent_settings.SettingsError, match="full lowercase Git commit SHA"):
        agent_settings.build_plan(context(root), {"services.field_map.version": "main"})


def test_field_map_cannot_share_a_hostname_with_enabled_facilmap(project):
    root, _ = project
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["services"]["facilmap"].update(enabled=True, hostname="maps.example.org")
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    with pytest.raises(agent_settings.SettingsError, match="FacilMap already uses it"):
        agent_settings.build_plan(
            context(root),
            {
                "services.field_map.enabled": "true",
                "services.field_map.hostname": "maps.example.org",
            },
        )


@pytest.mark.parametrize(
    ("hostname", "owner"),
    [("community.example.org", "community website"), ("MATRIX.example.org", "Matrix server")],
)
def test_app_hostnames_cannot_take_over_the_core_sites(project, hostname, owner):
    """Two Caddy sites for one host stop Caddy, and with it the website, Matrix and console."""
    root, _ = project
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["domain"].update(web="community.example.org", matrix="matrix.example.org")
    config["services"]["librebooking"]["enabled"] = True
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    with pytest.raises(agent_settings.SettingsError, match=f"the {owner} already uses it"):
        agent_settings.build_plan(context(root), {"services.librebooking.hostname": hostname})


def test_an_existing_hostname_clash_does_not_block_unrelated_changes(project):
    root, _ = project
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["domain"]["web"] = "community.example.org"
    config["services"]["facilmap"].update(enabled=True, hostname="community.example.org")
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    plan = agent_settings.build_plan(context(root), {"project.timezone": "Europe/Paris"})
    assert [change["key"] for change in plan["changes"]] == ["project.timezone"]


def test_a_route_caddy_rejects_is_restored_and_not_loaded(project, monkeypatch):
    root, fake = project
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["services"]["facilmap"]["enabled"] = True
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    route = root / "data" / "proxy" / "facilmap.caddy"
    route.parent.mkdir(parents=True)
    route.write_text("# FacilMap is disabled; no public route is configured.\n", encoding="utf-8")
    (root / ".env").write_text(
        "RESTIC_PASSWORD=unused\nCOMMUNITY_STACK_UID=999\nCOMMUNITY_STACK_GID=993\n"
        "FACILMAP_DB_PASSWORD=x\nFACILMAP_DB_ROOT_PASSWORD=y\n",
        encoding="utf-8",
    )
    calls = fake.run_compose

    def caddy_rejects(project_dir, args, env_file=None, capture_output=False):
        if args[:1] == ["run"]:
            fake.calls.append((Path(project_dir).name, list(args)))
            return subprocess.CompletedProcess(args, 1, "", "Error: ambiguous site definition")
        return calls(project_dir, args, env_file, capture_output)

    monkeypatch.setattr(agent_settings.docker, "run_compose", caddy_rejects)
    with pytest.raises(agent_settings.SettingsError, match="ambiguous site definition"):
        agent_settings.set_service(context(root), "facilmap", True)
    assert "disabled" in route.read_text(encoding="utf-8")
    assert not any(args[:1] in (["up"], ["restart"]) for _, args in fake.calls)


def test_caddy_must_come_back_healthy_after_a_route_change(project, monkeypatch):
    root, fake = project
    (root / ".env").write_text(
        "RESTIC_PASSWORD=unused\nCOMMUNITY_STACK_UID=999\nCOMMUNITY_STACK_GID=993\n"
        "FACILMAP_DB_PASSWORD=x\nFACILMAP_DB_ROOT_PASSWORD=y\n",
        encoding="utf-8",
    )
    waited = []
    real_wait = agent_settings.wait_for
    monkeypatch.setattr(
        agent_settings,
        "wait_for",
        lambda ctx, service, running: (waited.append(service), real_wait(ctx, service, running)),
    )
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["services"]["facilmap"]["enabled"] = True
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    agent_settings.set_service(context(root), "facilmap", True)

    assert ("proxy", ["restart", "caddy"]) in fake.calls
    assert waited[-1] == "proxy"


def test_restic_encryption_needs_restic_on_the_server(project, monkeypatch):
    root, _ = project
    monkeypatch.setattr(service_catalogue.shutil, "which", lambda name: None)
    with pytest.raises(agent_settings.SettingsError, match="Install restic"):
        agent_settings.build_plan(context(root), {"operations.backups.encryption": "restic"})


def test_whatsapp_enablement_is_confirmed_and_registers_safe_mode(project):
    root, _ = project

    plan = agent_settings.build_plan(context(root), {"services.whatsapp_bridge.enabled": "true"})

    assert plan["needs_password"]
    assert "bidirectional bridge" in plan["warnings"][0]
    assert 'mode: "announcements_only"' in plan["diff"]
    assert "WHATSAPP_AS_TOKEN" not in (root / ".env").read_text(encoding="utf-8")


def test_whatsapp_cannot_be_enabled_without_matrix(project):
    root, _ = project
    config_path = root / "community-stack.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["services"]["matrix"]["enabled"] = False
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    with pytest.raises(agent_settings.SettingsError, match="Enable the Matrix server"):
        agent_settings.build_plan(context(root), {"services.whatsapp_bridge.enabled": "true"})


def test_bridge_starts_only_after_synapse_reloads_its_registration(project, monkeypatch):
    root, fake = project
    monkeypatch.setattr(agent_settings, "prepare_service", lambda *args: None)

    agent_settings.set_service(context(root), "whatsapp_bridge", True)

    bridge_down = fake.calls.index(("whatsapp_bridge", ["down"]))
    synapse_restart = fake.calls.index(("matrix", ["restart", "synapse"]))
    bridge_up = fake.calls.index(("whatsapp_bridge", ["up", "-d", "--remove-orphans"]))
    assert bridge_down < synapse_restart < bridge_up


def test_apply_backs_up_saves_and_stops_the_service(project):
    root, fake = project

    result = agent_settings.apply_changes(context(root), {"services.element.enabled": "false"})

    assert result["applied"]
    assert result["steps"][0].startswith("Safety backup snap_")
    assert ("element", ["down"]) in fake.calls
    config = yaml.safe_load((root / "community-stack.yaml").read_text(encoding="utf-8"))
    assert config["services"]["element"]["enabled"] is False
    assert (root / "community-stack.yaml.previous").stat().st_mode & 0o777 == 0o600
    assert list((root / "backups").glob("snap_*.tar.gz"))


def test_unhealthy_service_rolls_back_settings_and_state(project):
    root, fake = project
    fake.running["element"] = False
    config_path = root / "community-stack.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "  element:\n    enabled: true", "  element:\n    enabled: false"
        ),
        encoding="utf-8",
    )
    before = config_path.read_text(encoding="utf-8")
    fake.state = "exited"

    with pytest.raises(agent_settings.SettingsError, match="previous configuration was restored"):
        agent_settings.apply_changes(context(root), {"services.element.enabled": "true"})

    assert config_path.read_text(encoding="utf-8") == before
    lifecycle = [call for call in fake.calls if call[1][0] in ("up", "down")]
    assert lifecycle == [("element", ["up", "-d", "--remove-orphans"]), ("element", ["down"])]


def test_failed_safety_backup_changes_nothing(project, monkeypatch):
    root, fake = project
    before = (root / "community-stack.yaml").read_text(encoding="utf-8")

    def broken(self):
        raise BackupError("disk full")

    monkeypatch.setattr("community_stack.backup.BackupEngine.create_snapshot", broken)
    with pytest.raises(agent_settings.SettingsError, match="nothing was changed: disk full"):
        agent_settings.apply_changes(context(root), {"project.timezone": "Europe/Paris"})
    assert (root / "community-stack.yaml").read_text(encoding="utf-8") == before
    assert fake.calls == []


def test_stopping_matrix_requires_the_password_at_the_agent(project):
    root, fake = project
    service = AgentService(context(root))
    request = {
        "op": "config.apply",
        "actor": "olga",
        "params": {"changes": {"services.matrix.enabled": "false"}},
    }
    assert "Password" in service.handle(request)["error"]
    assert fake.calls == []

    applied = service.handle({**request, "password": PASSWORD})
    assert applied["ok"], applied
    assert ("matrix", ["down"]) in fake.calls

    timezone = service.handle(
        {"op": "config.apply", "actor": "olga", "params": {"changes": {"project.timezone": "UTC"}}}
    )
    assert timezone["ok"], timezone


@pytest.fixture
def console(project):
    root, _ = project
    directory = Path(tempfile.mkdtemp(prefix="css-"))
    server = AgentSocketServer(directory / "agent.sock", AgentService(context(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = create_app(
        db_path=root / "data" / "announcements" / "announcements.db",
        feed_dir=root / "feed",
        config_path=root / "community-stack.yaml",
        setup_token="unused",
        run_worker=False,
        agent_socket=directory / "agent.sock",
    )
    client = TestClient(app, base_url="https://community.test", follow_redirects=False)
    page = client.get("/admin/login")
    client.post(
        "/admin/login", data={"csrf_token": csrf(page), "username": "olga", "password": PASSWORD}
    )
    yield root, client
    server.shutdown()
    server.server_close()
    shutil.rmtree(directory, ignore_errors=True)


def csrf(response) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text).group(1)


def card_values(page, key: str) -> dict[str, str]:
    """The fields one service's card would submit, the hidden service key included."""
    section = re.search(
        rf'<section[^>]*id="settings-{key}".*?</section>', page.text, re.DOTALL
    ).group(0)
    form = re.search(r'<form class="service-form".*?</form>', section, re.DOTALL).group(0)
    values = dict(re.findall(r'name="(setting:[^"]+|service)"[^>]*value="([^"]*)"', form))
    for name, body in re.findall(
        r'<select[^>]*name="(setting:[^"]+)">(.*?)</select>', form, re.DOTALL
    ):
        values[name] = re.search(r'value="([^"]+)" selected', body).group(1)
    return values


def hidden_values(review) -> dict[str, str]:
    return dict(
        re.findall(r'type="hidden" name="(setting:[^"]+|service)" value="([^"]*)"', review.text)
    )


def follow(client, response):
    assert response.status_code == 303, response.text
    return client.get(response.headers["location"])


def test_console_reviews_and_applies_a_change(console):
    root, client = console
    page = client.get("/admin/community")
    assert 'id="settings-general"' in page.text
    values = card_values(page, "general")
    assert values["service"] == "general"
    values["setting:project.timezone"] = "Europe/Paris"

    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})
    assert review.status_code == 200
    assert "Review changes to Time zone" in review.text
    assert "Europe/Paris" in review.text
    assert "Confirm with your password" not in review.text

    hidden = hidden_values(review)
    applied = client.post("/admin/services/apply", data={"csrf_token": csrf(review), **hidden})
    assert applied.headers["location"] == "/admin/community#settings-general"
    assert "Time zone: changes applied." in follow(client, applied).text
    config = yaml.safe_load((root / "community-stack.yaml").read_text(encoding="utf-8"))
    assert config["project"]["timezone"] == "Europe/Paris"

    unchanged = client.post("/admin/services/review", data={"csrf_token": csrf(page), **hidden})
    assert "Nothing was changed." in follow(client, unchanged).text


def test_each_card_reviews_only_its_own_settings(console):
    _, client = console
    page = client.get("/admin/services")
    for key in ("matrix", "element", "whatsapp_bridge", "vikunja", "facilmap", "librebooking"):
        assert f'id="settings-{key}"' in page.text
    # General settings live on their own pages, not in the services list.
    assert 'id="settings-general"' not in page.text
    assert 'id="settings-backups"' not in page.text
    values = {
        **card_values(page, "element"),
        "setting:services.element.enabled": "false",
        # A setting from another card is ignored rather than changed alongside.
        "setting:project.timezone": "Europe/Paris",
    }

    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})

    assert review.status_code == 200
    assert "Element web chat" in review.text
    assert "Europe/Paris" not in review.text
    assert set(hidden_values(review)) == {"service", "setting:services.element.enabled"}


def test_review_refuses_an_unknown_service(console):
    _, client = console
    page = client.get("/admin/services")
    review = client.post(
        "/admin/services/review",
        data={"csrf_token": csrf(page), "service": "nope", "setting:project.timezone": "UTC"},
    )
    assert review.status_code == 400


def test_backups_page_has_its_own_settings_card(console):
    _, client = console
    page = client.get("/admin/backups")
    values = card_values(page, "backups")
    assert values["service"] == "backups"
    assert values["setting:operations.backups.schedule"] == "daily"
    assert values["setting:operations.backups.retention_days"] == "14"


def test_console_warns_and_hides_settings_unsupported_by_a_stale_agent(console, monkeypatch):
    _, client = console
    current_settings = agent_settings.SETTINGS
    stale_settings = {
        key: setting
        for key, setting in current_settings.items()
        if key != "services.vikunja.enabled"
    }
    monkeypatch.setattr(agent_settings, "SETTINGS", stale_settings)

    page = client.get("/admin/services")

    assert page.status_code == 200
    assert "control agent is running older code" in page.text
    assert "Vikunja task management" not in page.text
    assert 'id="settings-matrix"' in page.text


def test_console_provisions_and_deploys_vikunja(console):
    root, client = console
    page = client.get("/admin/services")
    assert "Vikunja task management" in page.text
    values = {
        **card_values(page, "vikunja"),
        "setting:services.vikunja.enabled": "true",
        "setting:services.vikunja.allow_registration": "true",
        "setting:services.vikunja.enable_link_sharing": "true",
    }

    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})
    assert review.status_code == 200
    assert "https://tasks.example.org/" in review.text
    assert "Anyone can create a Vikunja account" in review.text
    assert "Read &amp; Write" in review.text
    assert "Confirm with your password" in review.text

    applied = client.post(
        "/admin/services/apply",
        data={"csrf_token": csrf(review), **hidden_values(review), "password": PASSWORD},
    )
    assert applied.headers["location"] == "/admin/services#settings-vikunja"
    settings_page = follow(client, applied)
    assert "Vikunja task management: changes applied." in settings_page.text

    config = yaml.safe_load((root / "community-stack.yaml").read_text(encoding="utf-8"))
    assert config["services"]["vikunja"]["enabled"] is True
    assert config["services"]["vikunja"]["allow_registration"] is True
    assert config["services"]["vikunja"]["enable_link_sharing"] is True
    env = (root / ".env").read_text(encoding="utf-8")
    assert "VIKUNJA_POSTGRES_PASSWORD=" in env
    assert "VIKUNJA_SERVICE_SECRET=" in env
    route = (root / "data" / "proxy" / "vikunja.caddy").read_text(encoding="utf-8")
    assert "tasks.example.org" in route

    assert 'href="https://tasks.example.org/"' in settings_page.text
    assert "Self-registration is on; public project sharing is on." in settings_page.text
    # The flash names the service, so its card comes back open.
    assert re.search(r'id="settings-vikunja"[^>]*>\s*<details open', settings_page.text)


def test_console_provisions_and_deploys_facilmap(console):
    root, client = console
    page = client.get("/admin/services")
    assert "FacilMap collaborative maps" in page.text
    values = {**card_values(page, "facilmap"), "setting:services.facilmap.enabled": "true"}

    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})
    assert review.status_code == 200
    assert "https://maps.example.org/" in review.text
    assert "bearer credentials" in review.text
    assert "Confirm with your password" in review.text

    applied = client.post(
        "/admin/services/apply",
        data={"csrf_token": csrf(review), **hidden_values(review), "password": PASSWORD},
    )
    settings_page = follow(client, applied)
    assert "changes applied" in settings_page.text

    config = yaml.safe_load((root / "community-stack.yaml").read_text(encoding="utf-8"))
    assert config["services"]["facilmap"]["enabled"] is True
    env = (root / ".env").read_text(encoding="utf-8")
    assert "FACILMAP_DB_PASSWORD=" in env
    assert "FACILMAP_DB_ROOT_PASSWORD=" in env
    route = (root / "data" / "proxy" / "facilmap.caddy").read_text(encoding="utf-8")
    assert "maps.example.org" in route

    assert 'href="https://maps.example.org/"' in settings_page.text
    assert "anyone who reaches the service can create maps" in settings_page.text


def test_console_provisions_and_deploys_field_map(console, project):
    root, client = console
    _, fake = project
    page = client.get("/admin/services")
    assert "Field Map mobile mapping" in page.text
    values = {
        **card_values(page, "field_map"),
        "setting:services.field_map.enabled": "true",
        "setting:services.field_map.hostname": "maps.example.org",
    }
    # The tile URL and source commit are under "Advanced" but still sent with the card.
    assert "setting:services.field_map.tile_url" in values

    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})
    assert review.status_code == 200
    assert "https://maps.example.org/" in review.text
    assert "bearer credentials" in review.text
    assert "anyone who can reach field map can create maps" in review.text.lower()
    assert "low-volume testing only" in review.text
    assert "Confirm with your password" in review.text

    applied = client.post(
        "/admin/services/apply",
        data={"csrf_token": csrf(review), **hidden_values(review), "password": PASSWORD},
    )
    settings_page = follow(client, applied)
    assert "changes applied" in settings_page.text

    config = yaml.safe_load((root / "community-stack.yaml").read_text(encoding="utf-8"))
    assert config["services"]["field_map"]["enabled"] is True
    assert config["services"]["field_map"]["anonymous_links_enabled"] is True
    env = (root / ".env").read_text(encoding="utf-8")
    assert "FIELD_MAP_DB_PASSWORD=" in env
    assert "FIELD_MAP_SOURCE_REF=c9646113b2817d838e340f649a6445d0381fb702" in env
    route = (root / "data/proxy/field_map.caddy").read_text(encoding="utf-8")
    assert "maps.example.org" in route

    assert 'href="https://maps.example.org/"' in settings_page.text
    assert "anonymous map creation is on" in settings_page.text.lower()
    assert any(service == "field_map" and "--build" in args for service, args in fake.calls)


def test_console_provisions_librebooking_and_shows_setup_secrets_once(console, project):
    root, client = console
    _, fake = project
    page = client.get("/admin/services")
    assert "LibreBooking space reservations" in page.text
    values = {
        **card_values(page, "librebooking"),
        "setting:services.librebooking.enabled": "true",
        "setting:services.librebooking.admin_email": "spaces@example.org",
    }

    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})
    assert review.status_code == 200
    assert "https://booking.example.org/Web/" in review.text
    assert "self-registration" in review.text
    assert "Confirm with your password" in review.text

    applied = client.post(
        "/admin/services/apply",
        data={"csrf_token": csrf(review), **hidden_values(review), "password": PASSWORD},
    )
    assert applied.status_code == 303
    config = yaml.safe_load((root / "community-stack.yaml").read_text(encoding="utf-8"))
    assert config["services"]["librebooking"]["enabled"] is True
    assert config["services"]["librebooking"]["version"] == "7.2.0-3.5.2"
    assert config["services"]["librebooking"]["admin_email"] == "spaces@example.org"

    env = (root / ".env").read_text(encoding="utf-8")
    assert "LIBREBOOKING_DB_PASSWORD=" in env
    assert "LIBREBOOKING_DB_ROOT_PASSWORD=" in env
    assert "LIBREBOOKING_INSTALL_PASSWORD=" in env
    route = (root / "data/proxy/librebooking.caddy").read_text(encoding="utf-8")
    assert "booking.example.org" in route

    setup_form_page = client.get("/admin/services")
    setup = client.post(
        "/admin/librebooking/setup",
        data={"csrf_token": csrf(setup_form_page), "password": PASSWORD},
    )
    assert setup.status_code == 200
    assert setup.headers["cache-control"] == "no-store, private"
    assert "spaces@example.org" in setup.text
    root_password = re.search(r"LIBREBOOKING_DB_ROOT_PASSWORD=(\S+)", env).group(1)
    install_password = re.search(r"LIBREBOOKING_INSTALL_PASSWORD=(\S+)", env).group(1)
    assert root_password not in setup.text
    assert install_password in setup.text
    assert "Community Stack already created a dedicated database and account" in setup.text
    audit_log = (root / "data/agent/audit.log").read_text(encoding="utf-8")
    assert install_password not in audit_log

    assert any(service == "librebooking" and "--build" in args for service, args in fake.calls)


def test_console_asks_for_the_password_before_stopping_matrix(console):
    _, client = console
    page = client.get("/admin/services")
    values = {**card_values(page, "matrix"), "setting:services.matrix.enabled": "false"}
    review = client.post("/admin/services/review", data={"csrf_token": csrf(page), **values})
    assert "Confirm with your password" in review.text

    refused = client.post(
        "/admin/services/apply",
        data={
            "csrf_token": csrf(review),
            "service": "matrix",
            "setting:services.matrix.enabled": "false",
        },
    )
    assert refused.status_code == 400
    assert "Password confirmation failed." in refused.text
    assert 'href="/admin/services#settings-matrix"' in refused.text


def test_get_started_checklist_tracks_progress(console):
    _, client = console
    dashboard = client.get("/admin")
    assert "Finish setting up" in dashboard.text
    start = client.get("/admin/start")
    # Owner account, the running agent, and the example's explicit time zone.
    assert "3 of 9 steps done." in start.text
    assert 'href="/admin/channels">Connect a publishing channel' in start.text
