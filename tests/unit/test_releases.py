import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from app import __main__ as cli
from app import config, db, notify, releases, settings
from app import mailer
from app.web import create_app

from ..seed import ensure_agent

REAL_NEWEST_TAG = releases.newest_tag   # the unit conftest replaces it for every test; these tests need the real one


def store(conn, component, tag, error=None, checked_at=1_800_000_000.0):
    conn.execute(
        "INSERT INTO releases (component, url, latest_tag, checked_at, error) VALUES (?, 'https://x/y.git', ?, ?, ?) "
        "ON CONFLICT(component) DO UPDATE SET latest_tag = excluded.latest_tag, error = excluded.error", (
            component, tag, checked_at, error))


@pytest.fixture
def conn(home):
    db.init_db()
    connection = db.connect()
    yield connection
    connection.close()


@pytest.fixture
def cfg(home):
    return config.load_config()


class TestComponents:
    def test_the_built_in_components(self, cfg):
        found = releases.components(cfg)
        assert set(found) == {"dashboard", "agent", "dns"}
        assert found["dns"]["url"] == "https://github.com/lampapps/jabs-dns-backup-agent.git"
        assert found["dashboard"]["url"] == "https://github.com/lampapps/jabs_dashboard.git"
        assert [found[n]["agent_type"] for n in ("agent", "dns")] == ["Backup", "DNS Backup"]
        assert found["agent"]["url"] == "https://github.com/lampapps/jabs-agent.git"

    def test_a_url_can_be_replaced_and_a_custom_component_added(self, home):
        settings.CONFIG_PATH.write_text(
            "updates:\n  repos:\n"
            "    - {name: agent, url: 'https://github.com/me/fork.git'}\n"
            "    - {name: mine, url: 'https://github.com/me/mine.git', agent_type: My Agent}\n")
        found = releases.components(config.load_config())
        assert found["agent"]["url"] == "https://github.com/me/fork.git" and found["agent"]["agent_type"] == "Backup"
        assert found["mine"] == {"label": "mine", "url": "https://github.com/me/mine.git", "agent_type": "My Agent"}

    @pytest.mark.parametrize("repo, message", [
        ("{name: a, url: 'http://github.com/x/y.git'}", "https://"),
        ("{name: a, url: 'file:///etc/passwd'}", "https://"),
        ("{name: a, url: 'ext::sh -c id'}", "https://"),
        ("{name: a, url: 'https://x/y.git'}, {name: a, url: 'https://x/z.git'}", "unique"),
        ("{name: 'Bad Name', url: 'https://x/y.git'}", "name"),
    ])
    def test_unsafe_or_invalid_repositories_are_refused(self, home, repo, message):
        settings.CONFIG_PATH.write_text(f"updates:\n  repos: [{repo}]\n")
        with pytest.raises(config.ConfigError, match=message):
            config.load_config()

    def test_the_example_config_documents_the_section(self):
        import yaml
        from .conftest import REPO_ROOT

        data = yaml.safe_load((REPO_ROOT / "config" / "config.example.yaml").read_text())
        assert data["updates"]["check"] is True and data["updates"]["in_digest"] is True
        assert config.Config.model_validate(data).updates.repos == []


class TestNewestTag:
    def run_with(self, monkeypatch, **result):
        calls = []

        def fake(command, **kwargs):
            calls.append((command, kwargs))
            if "raises" in result:
                raise result["raises"]
            return subprocess.CompletedProcess(command, result.get("code", 0), result.get("out", ""), result.get("err", ""))

        monkeypatch.setattr(releases.subprocess, "run", fake)
        return calls

    def test_the_newest_release_tag_wins_and_only_https_is_allowed(self, monkeypatch):
        calls = self.run_with(monkeypatch, out="a\trefs/tags/v0.9.0\nb\trefs/tags/v0.10.0\nc\trefs/tags/nightly\n"
                                               "d\trefs/tags/v1.0\ne\trefs/tags/v0.2.0\n")
        assert REAL_NEWEST_TAG("https://github.com/x/y.git") == "v0.10.0"
        command, kwargs = calls[0]
        assert command[:5] == ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]
        assert "ls-remote" in command and command[-2:] == ["https://github.com/x/y.git", "v*"]
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0" and kwargs["timeout"] == releases.TIMEOUT_S

    def test_no_release_tags_is_not_an_error(self, monkeypatch):
        self.run_with(monkeypatch, out="a\trefs/tags/nightly\n")
        assert REAL_NEWEST_TAG("https://x/y.git") is None

    @pytest.mark.parametrize("failure, message", [
        ({"raises": FileNotFoundError()}, "git is not installed"),
        ({"raises": subprocess.TimeoutExpired("git", 20)}, "no answer"),
        ({"code": 128, "err": "fatal: unable to access\nfatal: repository not found"}, "repository not found"),
        ({"code": 1}, "status 1"),
    ])
    def test_failures_become_release_errors(self, monkeypatch, failure, message):
        self.run_with(monkeypatch, **failure)
        with pytest.raises(releases.ReleaseError, match=message):
            REAL_NEWEST_TAG("https://x/y.git")


class TestRefresh:
    def test_it_stores_the_newest_tag_of_every_component(self, conn, cfg, monkeypatch):
        monkeypatch.setattr(releases, "newest_tag", lambda url: "v1.2.3" if "jabs_dashboard" in url else None)
        outcome = releases.refresh(conn, cfg, now=1000.0)
        assert set(outcome) == {"dashboard", "agent", "dns"} and not any(outcome.values())
        rows = releases.stored(conn)
        assert rows["dashboard"]["latest_tag"] == "v1.2.3" and rows["dashboard"]["checked_at"] == 1000.0
        assert rows["agent"]["latest_tag"] is None and rows["agent"]["error"] is None

    def test_a_failure_is_recorded_and_keeps_the_previous_tag(self, conn, cfg, monkeypatch):
        monkeypatch.setattr(releases, "newest_tag", lambda url: "v1.0.0")
        releases.refresh(conn, cfg, now=1.0)

        def offline(_url):
            raise releases.ReleaseError("no answer")

        monkeypatch.setattr(releases, "newest_tag", offline)
        outcome = releases.refresh(conn, cfg, now=2.0)
        assert outcome["dns"] == "no answer"
        assert releases.stored(conn)["dns"] == {
            "component": "dns", "url": "https://github.com/lampapps/jabs-dns-backup-agent.git", "latest_tag": "v1.0.0",
            "checked_at": 2.0, "error": "no answer"}

    def test_one_failing_component_does_not_stop_the_others(self, conn, cfg, monkeypatch):
        def partly(url):
            if "jabs-agent" in url:
                raise releases.ReleaseError("boom")
            return "v1.0.0"

        monkeypatch.setattr(releases, "newest_tag", partly)
        outcome = releases.refresh(conn, cfg, now=1.0)
        assert outcome["agent"] == "boom" and outcome["dns"] is None
        assert releases.stored(conn)["dns"]["latest_tag"] == "v1.0.0"


class TestCheckTask:
    def test_it_looks_up_at_most_once_a_day(self, conn, cfg, monkeypatch):
        calls = []
        monkeypatch.setattr(releases, "newest_tag", lambda url: calls.append(url) or "v1.0.0")
        releases.check_task(conn, cfg, 1000.0)
        assert len(calls) == 3
        releases.check_task(conn, cfg, 1000.0 + releases.CHECK_INTERVAL_S - 1)
        assert len(calls) == 3
        releases.check_task(conn, cfg, 1000.0 + releases.CHECK_INTERVAL_S)
        assert len(calls) == 6

    def test_it_does_nothing_when_switched_off(self, conn, home, monkeypatch):
        settings.CONFIG_PATH.write_text("updates:\n  check: false\n")
        monkeypatch.setattr(releases, "newest_tag", lambda url: pytest.fail("must not look up"))
        releases.check_task(conn, config.load_config(), 1000.0)
        assert releases.stored(conn) == {}

    def test_failures_are_logged_not_raised_and_not_retried_every_tick(self, conn, cfg, caplog):
        with caplog.at_level("INFO"):
            releases.check_task(conn, cfg, 1000.0)   # the autouse fixture makes every look-up fail
        assert "release check for dashboard failed: no network in tests" in caplog.text
        assert releases.stored(conn)["dashboard"]["error"] == "no network in tests"
        assert db.get_meta(conn, releases.LAST_CHECK) == repr(1000.0)

    def test_the_tick_runs_it(self, home, monkeypatch, capsys):
        monkeypatch.setattr(releases, "newest_tag", lambda url: "v9.9.9")
        assert cli.main(["tick"]) == 0
        conn = db.connect()
        assert releases.stored(conn)["dashboard"]["latest_tag"] == "v9.9.9"
        conn.close()


class TestComparison:
    @pytest.mark.parametrize("installed, latest, expected", [
        ("0.9.0", "v0.9.1", True), ("0.9.1", "v0.9.1", False), ("0.10.0", "v0.9.1", False),
        ("0.9.9", "v0.10.0", True), ("1.0.0", "v0.9.1", False),
    ])
    def test_only_a_lower_installed_version_is_behind(self, installed, latest, expected):
        assert releases.compare(installed, latest) == {"installed": installed, "latest": latest, "available": expected}

    @pytest.mark.parametrize("installed, latest", [
        ("unknown", "v0.9.1"), (None, "v0.9.1"), ("0.9.0", None), ("0.9", "v0.9.1"), ("0.9.0", "nightly"), ("main", "v1.0.0")])
    def test_unusable_versions_give_no_judgement(self, installed, latest):
        assert releases.compare(installed, latest) is None

    def test_agents_are_matched_by_their_reported_type_ignoring_case(self, conn, cfg):
        store(conn, "agent", "v0.9.1")
        known = releases.stored(conn)
        assert releases.agent_notice(known, cfg, "Backup", "0.9.0")["available"] is True
        assert releases.agent_notice(known, cfg, " BACKUP ", "0.9.1")["available"] is False
        assert releases.agent_notice(known, cfg, "Something Else", "0.9.0") is None
        assert releases.agent_notice(known, cfg, None, "0.9.0") is None
        assert releases.agent_notice(known, cfg, "DNS Backup", "0.1.0") is None   # nothing stored for dns yet

    def test_a_database_without_the_table_just_shows_nothing(self, tmp_path):
        raw = sqlite3.connect(tmp_path / "old.sqlite")
        raw.row_factory = sqlite3.Row
        assert releases.stored(raw) == {}
        assert releases.dashboard_notice(raw) is None


class TestBehind:
    def test_only_registered_agents_that_are_behind_are_listed(self, conn, cfg, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.6.1")
        store(conn, "agent", "v0.9.1")
        store(conn, "dns", "v0.12.0")
        store(conn, "dashboard", "v0.7.0")
        ensure_agent(conn, "a-old", name="old-snap", version="0.9.0", agent_type="Backup")
        ensure_agent(conn, "a-new", name="new-snap", version="0.9.1", agent_type="Backup")
        ensure_agent(conn, "a-gone", name="removed", version="0.1.0", agent_type="DNS Backup")
        ensure_agent(conn, "a-main", name="main-sync", version="0.13.0", agent_type="DNS Backup")
        result = releases.behind(conn, cfg, ["a-old", "a-new", "a-main"])
        assert result["agents"] == [{"id": "a-old", "name": "old-snap", "agent_type": "Backup", "installed": "0.9.0",
                                     "latest": "v0.9.1"}]
        assert result["dashboard"] == {"installed": "0.6.1", "latest": "v0.7.0", "available": True}

    def test_a_dashboard_that_is_current_is_not_listed(self, conn, cfg, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.7.0")
        store(conn, "dashboard", "v0.7.0")
        assert releases.behind(conn, cfg, [])["dashboard"] is None

    def test_describe_lists_every_component_with_what_is_stored(self, conn, cfg):
        store(conn, "dns", None, error="no answer")
        rows = {row["component"]: row for row in releases.describe(conn, cfg)}
        assert rows["dns"]["error"] == "no answer" and rows["dashboard"]["checked_at"] is None
        assert [row["label"] for row in releases.describe(conn, cfg)][0] == "Dashboard"


@pytest.fixture
def web(home, capsys):
    """A client plus a registered snapshot agent (0.9.0) and a stored newest snapshot release."""
    cli.main(["agent", "add", "snap", "--host", "pi"])
    db.init_db()
    agent = config.load_agents()[0]
    connection = db.connect()
    ensure_agent(connection, agent.id, name="snap", version="0.9.0", agent_type="Backup", last_heartbeat=1_800_000_000.0)
    store(connection, "agent", "v0.9.1")
    connection.close()
    return SimpleNamespace(client=create_app(config.load_config()).test_client(), agent=agent)


class TestSurfaces:
    def test_an_agent_card_says_when_it_is_behind(self, web):
        body = web.client.get("/api/ui/agents").get_json()
        (card,) = body["agents"]
        assert card["update"] == {"installed": "0.9.0", "latest": "v0.9.1", "available": True}
        detail = web.client.get(f"/api/ui/agents/{web.agent.id}").get_json()
        assert detail["update"]["latest"] == "v0.9.1"

    def test_an_agent_without_a_known_release_has_no_update_field_value(self, web):
        conn = db.connect()
        conn.execute("DELETE FROM releases")
        conn.close()
        (card,) = web.client.get("/api/ui/agents").get_json()["agents"]
        assert card["update"] is None

    def test_the_overview_lists_what_is_behind(self, web, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.6.1")
        conn = db.connect()
        store(conn, "dashboard", "v0.7.0")
        conn.close()
        updates = web.client.get("/api/ui/overview").get_json()["updates"]
        assert updates["dashboard"]["latest"] == "v0.7.0"
        assert [a["name"] for a in updates["agents"]] == ["snap"]

    def test_the_health_endpoints_report_the_dashboards_own_notice(self, web, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.6.1")
        conn = db.connect()
        store(conn, "dashboard", "v0.7.0")
        conn.close()
        for path in ("/healthz", "/api/heartbeat"):
            body = web.client.get(path).get_json()
            assert body["latest_version"] == "v0.7.0" and body["update_available"] is True
        monkeypatch.setattr(settings, "VERSION", "0.7.0")
        assert web.client.get("/healthz").get_json()["update_available"] is False

    def test_health_endpoints_work_before_any_look_up(self, home):
        db.init_db()
        client = create_app(config.load_config()).test_client()
        body = client.get("/healthz").get_json()
        assert body["update_available"] is False and body["latest_version"] is None
        assert client.get("/api/heartbeat").get_json()["update_available"] is False

    def test_every_page_shows_the_update_badges_in_the_top_bar(self, web, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.6.1")
        conn = db.connect()
        store(conn, "dashboard", "v0.7.0")
        conn.close()
        for path in ("/", "/agents"):
            bar = web.client.get(path).get_data(as_text=True).split("topbar-right")[1].split("</header>")[0]
            assert bar.count("update-flag") == 1
            assert 'href="/agents"' in bar and "Dashboard update" in bar and "Agent updates available" in bar
        monkeypatch.setattr(settings, "VERSION", "0.7.0")
        bar = web.client.get("/").get_data(as_text=True).split("topbar-right")[1].split("</header>")[0]
        assert "Dashboard update" not in bar

    def test_a_page_still_renders_when_the_database_cannot_be_read(self, web, monkeypatch):
        def broken(*_a, **_k):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(db, "connect", broken)
        assert web.client.get("/agents").status_code == 200


class TestDigest:
    def build(self, conn, cfg):
        return notify.digest_data(conn, cfg, config.load_agents(), 0.0, 1_800_000_000.0)

    def test_it_lists_what_is_behind(self, web, conn, cfg, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.6.1")
        store(conn, "dashboard", "v0.7.0")
        data = self.build(conn, cfg)
        assert data["updates"] == [
            {"label": "Dashboard", "installed": "0.6.1", "latest": "v0.7.0"},
            {"label": "pi / snap", "installed": "0.9.0", "latest": "v0.9.1"}]
        text, html = mailer.render("digest", **data)
        assert "Updates available" in text and "pi / snap: v0.9.0 -> v0.9.1" in text
        assert "Updates available" in html and "v0.9.1" in html

    def test_it_can_be_switched_off(self, web, conn, home, monkeypatch):
        settings.CONFIG_PATH.write_text("updates:\n  in_digest: false\n")
        data = self.build(conn, config.load_config())
        assert data["updates"] == []
        text, _ = mailer.render("digest", **data)
        assert "Updates available" not in text

    def test_an_update_alone_does_not_cause_a_digest(self, web, conn, cfg, monkeypatch):
        monkeypatch.setattr(mailer, "send", lambda *a, **k: pytest.fail("must not send"))
        assert notify.send_digest(conn, cfg, 0.0, 1_800_000_000.0) is None


class TestReleasesCommand:
    def test_it_shows_what_is_stored_and_what_is_behind(self, web, capsys, monkeypatch):
        monkeypatch.setattr(settings, "VERSION", "0.6.1")
        capsys.readouterr()
        assert cli.main(["releases"]) == 0
        out = capsys.readouterr().out
        assert "agent\tv0.9.1\tchecked " in out and "dashboard\t-\tchecked never" in out
        assert "behind\tsnap\t0.9.0 -> v0.9.1" in out

    def test_refresh_looks_up_first(self, home, capsys, monkeypatch):
        monkeypatch.setattr(releases, "newest_tag", lambda url: "v0.1.0")
        assert cli.main(["releases", "--refresh"]) == 0
        assert "dashboard\tv0.1.0" in capsys.readouterr().out

    def test_a_failed_look_up_is_shown_not_fatal(self, home, capsys):
        assert cli.main(["releases", "--refresh"]) == 0
        assert "no network in tests" in capsys.readouterr().out
