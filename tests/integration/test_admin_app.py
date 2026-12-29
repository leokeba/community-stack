"""Authentication, CSRF, and publishing integration tests for the admin application."""

import re
import sqlite3
from pathlib import Path

import community_stack.admin.app as admin_app_module
from community_stack.admin.app import LOGIN_IP_LIMIT, AdminStore, create_app
from community_stack.announcements.adapters.matrix_room import MatrixRoomAdapter
from community_stack.continuity.service import DEFAULT_ENGLISH_TEMPLATE
from fastapi.testclient import TestClient


def extract_csrf(response) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match is not None
    return match.group(1)


def make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    feed_dir = tmp_path / "feed"
    app = create_app(
        db_path=tmp_path / "announcements.db",
        feed_dir=feed_dir,
        config_path=tmp_path / "no-config.yaml",
        setup_token="one-time-secret",
    )
    return TestClient(app, base_url="https://community.test", follow_redirects=False), feed_dir


def setup_admin(client: TestClient) -> None:
    setup_page = client.get("/admin/setup")
    assert setup_page.status_code == 200
    csrf_token = extract_csrf(setup_page)
    response = client.post(
        "/admin/setup",
        data={
            "csrf_token": csrf_token,
            "setup_token": "one-time-secret",
            "username": "organizer",
            "password": "a-long-safe-test-password",
        },
    )
    assert response.status_code == 303
    assert "secure" in response.headers["set-cookie"].lower()


def test_admin_setup_auth_csrf_and_publish_flow(tmp_path):
    client, feed_dir = make_client(tmp_path)
    assert client.get("/admin").status_code == 303

    setup_admin(client)
    dashboard = client.get("/admin")
    assert dashboard.status_code == 200
    assert "Needs attention" in dashboard.text
    csrf_token = extract_csrf(dashboard)

    new_page = client.get("/admin/announcements/new")
    create_response = client.post(
        "/admin/announcements/new",
        data={
            "csrf_token": extract_csrf(new_page),
            "title": "Community update",
            "body": "Bring supplies.\nMeet at the library.",
            "author": "Organizers",
        },
    )
    assert create_response.status_code == 303
    detail_url = create_response.headers["location"]
    draft_id = detail_url.rsplit("/", 1)[-1]
    detail = client.get(detail_url)
    assert "Draft" in detail.text
    assert "Public web feed" in detail.text
    assert "Edits change the published post." in detail.text
    assert "Bring supplies." in detail.text
    assert not (feed_dir / "announcements.html").exists()

    blocked = client.post(f"{detail_url}/publish", data={"confirm": "publish"})
    assert blocked.status_code == 403
    not_confirmed = client.post(
        f"{detail_url}/publish",
        data={"csrf_token": csrf_token},
    )
    assert not_confirmed.status_code == 400
    published = client.post(
        f"{detail_url}/publish",
        data={"csrf_token": csrf_token, "confirm": "publish"},
    )
    assert published.status_code == 303
    assert f"/feed/announcements/{draft_id}/" in (feed_dir / "announcements.html").read_text(
        encoding="utf-8"
    )

    edit_page = client.get(f"{detail_url}/edit")
    edit_response = client.post(
        f"{detail_url}/update",
        data={
            "csrf_token": csrf_token,
            "title": "Community update revised",
            "body": "Bring supplies tomorrow.",
            "author": "Organizers",
        },
    )
    assert edit_page.status_code == 200
    assert edit_response.status_code == 303
    assert "Community update revised" in (feed_dir / "announcements.html").read_text(
        encoding="utf-8"
    )

    public_page = feed_dir / "announcements" / draft_id / "index.html"
    assert public_page.is_file()
    withdrawn = client.post(
        f"{detail_url}/withdraw",
        data={"csrf_token": csrf_token, "confirm": "withdraw"},
    )
    assert withdrawn.status_code == 303
    assert not public_page.exists()
    assert "Community update revised" not in (feed_dir / "feed.json").read_text(encoding="utf-8")

    logout = client.post("/admin/logout", data={"csrf_token": csrf_token})
    assert logout.status_code == 303
    assert client.get("/admin/announcements").status_code == 303

    login_page = client.get("/admin/login")
    login = client.post(
        "/admin/login",
        data={
            "csrf_token": extract_csrf(login_page),
            "username": "organizer",
            "password": "a-long-safe-test-password",
        },
    )
    assert login.status_code == 303
    assert client.get("/admin").status_code == 200


def test_login_rate_limit_and_single_admin_bootstrap(tmp_path):
    db_path = tmp_path / "announcements.db"
    auth_store = AdminStore(db_path)
    auth_store.create_admin("organizer", "a-long-safe-test-password")
    client = TestClient(
        create_app(
            db_path=db_path,
            feed_dir=tmp_path / "feed",
            config_path=tmp_path / "missing.yaml",
            setup_token="unused",
        ),
        base_url="https://community.test",
        follow_redirects=False,
    )
    login_page = client.get("/admin/login")
    csrf_token = extract_csrf(login_page)
    for attempt in range(5):
        response = client.post(
            "/admin/login",
            data={
                "csrf_token": csrf_token,
                "username": "organizer",
                "password": f"wrong-password-{attempt}",
            },
        )
        assert response.status_code == 401
    limited = client.post(
        "/admin/login",
        data={"csrf_token": csrf_token, "username": "organizer", "password": "wrong"},
    )
    assert limited.status_code == 429

    setup_page = client.get("/admin/setup")
    assert setup_page.status_code == 303


def test_destination_settings_are_csrf_protected_and_rebuild_from_sqlite(tmp_path):
    client, feed_dir = make_client(tmp_path)
    setup_admin(client)
    csrf_token = extract_csrf(client.get("/admin"))

    settings_page = client.get("/admin/settings")
    assert client.post("/admin/settings", data={"enabled_channel": "web_feed"}).status_code == 403
    disabled = client.post("/admin/settings", data={"csrf_token": csrf_token})
    assert settings_page.status_code == 200
    assert disabled.status_code == 303

    response = client.post(
        "/admin/announcements/new",
        data={
            "csrf_token": csrf_token,
            "title": "Stored while feed is off",
            "body": "Canonical content.",
        },
    )
    announcement_url = response.headers["location"]
    announcement_id = announcement_url.rsplit("/", 1)[-1]
    client.post(
        f"{announcement_url}/publish",
        data={"csrf_token": csrf_token, "confirm": "publish"},
    )
    assert not (feed_dir / "announcements.html").exists()

    enabled = client.post(
        "/admin/settings",
        data={"csrf_token": csrf_token, "enabled_channel": "web_feed"},
    )
    assert enabled.status_code == 303
    assert announcement_id in (feed_dir / "feed.json").read_text(encoding="utf-8")


def test_delivery_error_and_safe_retry_are_visible_to_admin(tmp_path):
    app = create_app(
        db_path=tmp_path / "announcements.db",
        feed_dir=tmp_path / "feed",
        config_path=tmp_path / "missing.yaml",
        setup_token="one-time-secret",
    )
    attempts = []

    def transport(method, path, headers, payload):
        attempts.append(path)
        if len(attempts) == 1:
            return 503, {"error": "temporary Matrix outage"}
        return 200, {"event_id": "$recovered"}

    app.state.publisher.adapters.append(MatrixRoomAdapter(transport=transport))
    client = TestClient(app, base_url="https://community.test", follow_redirects=False)
    setup_admin(client)
    csrf_token = extract_csrf(client.get("/admin"))
    editor = client.get("/admin/announcements/new")
    created = client.post(
        "/admin/announcements/new",
        data={
            "csrf_token": extract_csrf(editor),
            "title": "Public alert",
            "body": "A test alert.",
        },
    )
    detail_url = created.headers["location"]
    client.post(
        f"{detail_url}/publish",
        data={"csrf_token": csrf_token, "confirm": "publish"},
    )
    failed_detail = client.get(detail_url)
    assert "temporary Matrix outage" in failed_detail.text
    assert "Retry safe, idempotent failed deliveries" in failed_detail.text
    assert "Scheduled deliveries" in failed_detail.text
    assert "1 of 5" in failed_detail.text

    retried = client.post(f"{detail_url}/retry", data={"csrf_token": csrf_token})
    assert retried.status_code == 303
    assert len(attempts) == 2
    healthy_detail = client.get(detail_url)
    assert "temporary Matrix outage" in healthy_detail.text
    assert "Published" in healthy_detail.text
    assert "Delivery attempt history" in healthy_detail.text


def test_unauthenticated_pages_do_not_create_sessions(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    for _ in range(3):
        assert client.get("/admin/login").status_code == 200
        client.cookies.clear()
    with sqlite3.connect(tmp_path / "announcements.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0] == 0


def test_login_rate_limit_applies_per_client_across_usernames(tmp_path):
    db_path = tmp_path / "announcements.db"
    AdminStore(db_path).create_admin("organizer", "a-long-safe-test-password")
    client = TestClient(
        create_app(
            db_path=db_path,
            feed_dir=tmp_path / "feed",
            config_path=tmp_path / "missing.yaml",
            setup_token="unused",
        ),
        base_url="https://community.test",
        follow_redirects=False,
    )
    csrf_token = extract_csrf(client.get("/admin/login"))
    for attempt in range(LOGIN_IP_LIMIT):
        response = client.post(
            "/admin/login",
            data={"csrf_token": csrf_token, "username": f"guess-{attempt}", "password": "x"},
        )
        assert response.status_code == 401
    limited = client.post(
        "/admin/login",
        data={
            "csrf_token": csrf_token,
            "username": "organizer",
            "password": "a-long-safe-test-password",
        },
    )
    assert limited.status_code == 429


def test_concurrent_login_burst_cannot_exceed_the_rate_limit(tmp_path):
    """Attempts are counted before hashing, so a burst cannot all pass the check at once."""
    import asyncio

    import httpx
    from community_stack.admin.store import LOGIN_LIMIT

    db_path = tmp_path / "announcements.db"
    AdminStore(db_path).create_admin("organizer", "a-long-safe-test-password")
    app = create_app(
        db_path=db_path,
        feed_dir=tmp_path / "feed",
        config_path=tmp_path / "missing.yaml",
        setup_token="unused",
        run_worker=False,
    )

    async def burst() -> list[int]:
        transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 4444))
        async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
            csrf_token = extract_csrf(await client.get("/admin/login"))

            async def attempt(index: int) -> int:
                response = await client.post(
                    "/admin/login",
                    data={
                        "csrf_token": csrf_token,
                        "username": "organizer",
                        "password": f"wrong-{index}",
                    },
                )
                return response.status_code

            return await asyncio.gather(*(attempt(index) for index in range(40)))

    codes = asyncio.run(burst())
    assert codes.count(401) <= LOGIN_LIMIT
    assert set(codes) <= {401, 429, 503}


def test_password_hashing_is_capped_and_attempts_are_released_on_success(tmp_path):
    import asyncio

    from community_stack.admin.password_checks import PasswordChecks
    from fastapi import HTTPException

    store = AdminStore(tmp_path / "announcements.db")
    store.create_admin("organizer", "a-long-safe-test-password")
    checks = PasswordChecks(store, max_concurrent=1)

    async def run() -> None:
        first = asyncio.create_task(
            checks.login("198.51.100.1", "organizer", "a-long-safe-test-password")
        )
        await asyncio.sleep(0)  # the first check now holds the only slot
        try:
            await checks.login("198.51.100.2", "organizer", "wrong")
        except HTTPException as exc:
            assert exc.status_code == 503
        else:
            raise AssertionError("a second concurrent hash should have been refused")
        assert await first is True

    asyncio.run(run())
    # Neither the refused request nor the successful login counts against any limit.
    for host in ("198.51.100.1", "198.51.100.2"):
        assert not store.is_rate_limited(host, "\0any", 1)


def test_password_reconfirmation_is_limited_per_account(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    setup_admin(client)
    for _ in range(5):
        csrf_token = extract_csrf(client.get("/admin/account"))
        wrong = client.post(
            "/admin/account",
            data={
                "csrf_token": csrf_token,
                "current_password": "not-the-password",
                "new_password": "another-long-safe-password",
            },
        )
        assert wrong.status_code == 400
    csrf_token = extract_csrf(client.get("/admin/account"))
    limited = client.post(
        "/admin/account",
        data={
            "csrf_token": csrf_token,
            "current_password": "a-long-safe-test-password",
            "new_password": "another-long-safe-password",
        },
    )
    assert limited.status_code == 429


def test_setup_rejects_non_ascii_token_without_server_error(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    csrf_token = extract_csrf(client.get("/admin/setup"))
    response = client.post(
        "/admin/setup",
        data={
            "csrf_token": csrf_token,
            "setup_token": "jeton-é",
            "username": "organizer",
            "password": "a-long-safe-test-password",
        },
    )
    assert response.status_code == 403


def test_console_errors_are_pages_and_public_errors_stay_json(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    setup_admin(client)
    csrf_token = extract_csrf(client.get("/admin"))

    refused = client.post(
        "/admin/announcements/missing/publish",
        data={"csrf_token": csrf_token, "confirm": "publish"},
    )
    assert refused.status_code == 404
    assert refused.headers["content-type"].startswith("text/html")
    assert "Announcement not found." in refused.text
    assert 'aria-label="Administration"' in refused.text

    unknown = client.get("/admin/no-such-page")
    assert unknown.status_code == 404
    assert "This page does not exist." in unknown.text

    assert client.get("/ap/notes/missing").headers["content-type"] == "application/json"


def test_action_results_are_shown_once_on_the_next_page(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    setup_admin(client)
    assert "Welcome, organizer." in client.get("/admin").text

    page = client.get("/admin/accounts")
    created = client.post(
        "/admin/accounts/create",
        data={
            "csrf_token": extract_csrf(page),
            "username": "camille",
            "password": "another-long-password",
            "role": "publisher",
            "current_password": "a-long-safe-test-password",
        },
    )
    assert created.status_code == 303
    assert created.headers["location"] == "/admin/accounts"
    assert "Created the account camille." in client.get("/admin/accounts").text
    assert "Created the account camille." not in client.get("/admin/accounts").text

    refused = client.post(
        "/admin/accounts/create",
        data={
            "csrf_token": extract_csrf(page),
            "username": "sami",
            "password": "short",
            "role": "publisher",
            "current_password": "a-long-safe-test-password",
        },
    )
    assert refused.status_code == 400
    assert 'class="toast toast-error"' in refused.text


def test_signed_out_pages_use_the_full_width_layout(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    for path in ("/admin/setup", "/admin/login"):
        page = client.get(path)
        assert 'class="auth-shell"' in page.text
        assert 'aria-label="Administration"' not in page.text
        assert "data-console" not in page.text


def test_sessions_from_before_messages_existed_gain_the_column(tmp_path):
    db_path = tmp_path / "announcements.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE admin_sessions (token_hash TEXT PRIMARY KEY, username TEXT,"
            " csrf_token TEXT NOT NULL, expires_at TEXT NOT NULL)"
        )
    store = AdminStore(db_path)
    token, _ = store.new_session(None)
    store.set_flash(token, {"tone": "success", "text": "Saved."})
    assert store.pop_flash(token) == {"tone": "success", "text": "Saved."}
    assert store.pop_flash(token) is None


def test_console_pages_load_nothing_from_other_sites(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    login = client.get("/admin/login")
    assert "default-src 'self'" in login.headers["content-security-policy"]
    csrf_cookie = login.headers["set-cookie"]
    assert "__Host-community_admin_csrf=" in csrf_cookie
    assert "path=/" in csrf_cookie.lower()
    assert "secure" in csrf_cookie.lower()
    assert "style=" not in login.text
    setup_admin(client)
    dashboard = client.get("/admin")
    assert "script-src 'self'" in dashboard.headers["content-security-policy"]
    assert "<style" not in dashboard.text and "style=" not in dashboard.text
    font = client.get("/admin/static/fonts/source-sans-3-latin.woff2")
    assert font.status_code == 200
    assert font.headers["content-type"] == "font/woff2"
    assert "content-security-policy" not in client.get("/health").headers


def test_public_html_has_frame_protection_and_https_hsts(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    response = client.get("/subscribe")

    assert response.status_code == 200
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert response.headers["strict-transport-security"] == "max-age=31536000"


def test_forwarded_client_ip_is_trusted_only_from_caddy(tmp_path, monkeypatch):
    caddy_ip = "172.20.0.2"
    monkeypatch.setattr(
        admin_app_module.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", (caddy_ip, 0))],
    )
    admin_app_module._caddy_addresses.cache_clear()
    app = create_app(
        db_path=tmp_path / "announcements.db",
        feed_dir=tmp_path / "feed",
        config_path=tmp_path / "no-config.yaml",
        setup_token="unused",
    )

    def failed_login(peer, forwarded_ip):
        client = TestClient(
            app, base_url="https://community.test", client=(peer, 12345), follow_redirects=False
        )
        page = client.get("/admin/login")
        client.post(
            "/admin/login",
            data={
                "csrf_token": extract_csrf(page),
                "username": "missing",
                "password": "incorrect",
            },
            headers={"x-forwarded-for": forwarded_ip},
        )
        return app.state.auth_store.list_events()[0]["client"]

    assert failed_login(caddy_ip, "203.0.113.7") == "203.0.113.7"
    assert failed_login("172.20.0.3", "198.51.100.4") == "172.20.0.3"


def test_announcement_list_filters_by_status(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    setup_admin(client)
    for title in ("Water outage", "Assembly"):
        page = client.get("/admin/announcements/new")
        client.post(
            "/admin/announcements/new",
            data={"csrf_token": extract_csrf(page), "title": title, "body": "Details."},
        )
    drafts = client.get("/admin/announcements?status=draft")
    assert "Water outage" in drafts.text and "Assembly" in drafts.text
    published = client.get("/admin/announcements?status=published")
    assert "Water outage" not in published.text
    assert "No announcements with this status." in published.text
    assert "Water outage" in client.get("/admin/announcements?status=nonsense").text


def test_continuity_console_is_authenticated_and_renders_channel_controls(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    assert client.get("/admin/continuity").status_code == 303

    setup_admin(client)
    response = client.get("/admin/continuity")

    assert response.status_code == 200
    assert "Plan a migration" in response.text
    assert "Preview plan" in response.text
    assert "Activate continuity mode" in response.text
    assert 'name="password"' in response.text
    assert "Channel status" in response.text


def test_continuity_console_reconfirms_password_and_audits_activation_and_deactivation(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    setup_admin(client)
    page = client.get("/admin/continuity")
    csrf_token = extract_csrf(page)
    form = {
        "csrf_token": csrf_token,
        "reason": "Our Instagram account is unavailable.",
        "affected": "instagram",
        "title:en": DEFAULT_ENGLISH_TEMPLATE["title"],
        "body_template:en": DEFAULT_ENGLISH_TEMPLATE["body_template"],
        "what_happened:en": DEFAULT_ENGLISH_TEMPLATE["what_happened"],
        "join_instructions:en": DEFAULT_ENGLISH_TEMPLATE["join_instructions"],
    }

    rejected = client.post(
        "/admin/continuity/activate",
        data={**form, "password": "incorrect-password"},
    )
    assert rejected.status_code == 403
    assert client.app.state.continuity.status()["current"] is None

    activated = client.post(
        "/admin/continuity/activate",
        data={**form, "password": "a-long-safe-test-password"},
    )
    assert activated.status_code == 303
    assert client.app.state.continuity.status()["current"]["active"] is True

    deactivated = client.post(
        "/admin/continuity/deactivate",
        data={
            "csrf_token": csrf_token,
            "reason": "Normal service has resumed.",
            "password": "a-long-safe-test-password",
        },
    )
    assert deactivated.status_code == 303
    assert client.app.state.continuity.status()["current"]["active"] is False
    actions = [event["action"] for event in client.app.state.auth_store.list_events()]
    assert "continuity.activated" in actions
    assert "continuity.deactivated" in actions


def test_continuity_password_confirmations_are_rate_limited(tmp_path):
    client, _feed_dir = make_client(tmp_path)
    setup_admin(client)
    csrf_token = extract_csrf(client.get("/admin/continuity/readiness"))
    paths = ("activate", "deactivate", "channel", "drill/start", "drill/review")
    codes = [
        client.post(
            f"/admin/continuity/{path}", data={"csrf_token": csrf_token, "password": "wrong"}
        ).status_code
        for path in paths
    ]
    assert codes == [403] * 5
    limited = client.post(
        "/admin/continuity/deactivate",
        data={"csrf_token": csrf_token, "password": "a-long-safe-test-password"},
    )
    assert limited.status_code == 429


def test_readiness_console_drill_is_labeled_and_never_activates_continuity(tmp_path):
    client, feed_dir = make_client(tmp_path)
    setup_admin(client)
    page = client.get("/admin/continuity/readiness")
    assert page.status_code == 200
    csrf_token = extract_csrf(page)
    states_before = client.app.state.continuity.store.list_channel_states()

    started = client.post(
        "/admin/continuity/drill/start",
        data={
            "csrf_token": csrf_token,
            "scenario": "The community website is being tested.",
            "channel": "website",
            "password": "a-long-safe-test-password",
        },
    )
    assert started.status_code == 303
    [exercise] = client.app.state.continuity.store.list_exercises()
    report_page = client.get("/admin/continuity/readiness")
    assert report_page.status_code == 200
    assert exercise["exercise_id"] in report_page.text
    assert "Choose outcome" in report_page.text
    label = "[SIMULATION EXERCISE - NOT A REAL EMERGENCY]"
    assert label in (feed_dir / "announcements.html").read_text(encoding="utf-8")
    assert client.app.state.continuity.store.list_channel_states() == states_before
    assert client.app.state.continuity.store.active_notice() is None

    reviewed = client.post(
        "/admin/continuity/drill/review",
        data={
            "csrf_token": csrf_token,
            "exercise_id": exercise["exercise_id"],
            "access_verified": "yes",
            "problems": "",
            "password": "a-long-safe-test-password",
        },
    )
    assert reviewed.status_code == 303
    assert client.app.state.continuity.store.get_exercise(exercise["exercise_id"])["status"] == (
        "verified"
    )
    actions = [event["action"] for event in client.app.state.auth_store.list_events()]
    assert "continuity.drill_started" in actions
    assert "continuity.drill_reviewed" in actions
