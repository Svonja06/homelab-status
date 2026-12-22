import base64
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from homelab_status.config import load_config
from homelab_status.docker_health import docker_alert_summary
from homelab_status.models import ContainerInfo, DockerInfo, Finding
from homelab_status.notify import NotifyError, alert_message, deliver, publish
from homelab_status.sources import HttpResponse
from homelab_status.state import reconcile
from tests.fakes import FakeSources

NOW = datetime(2026, 12, 5, 7, 0, tzinfo=ZoneInfo("Europe/Rome"))


def _config(tmp_path, token="example-token", username="", password=""):
    path = tmp_path / "config.yaml"
    path.write_text(
        "host_label: example-host\n"
        "timezone: Europe/Rome\n"
        "ntfy:\n"
        "  enabled: true\n"
        "  server: https://ntfy.homelab.example\n"
        "  topic: homelab-status-example\n"
        f"  username: {username}\n",
        encoding="utf-8",
    )
    env = {"HOMELAB_STATUS_NTFY_TOKEN": token}
    if password:
        env["HOMELAB_STATUS_NTFY_PASSWORD"] = password
        env["HOMELAB_STATUS_NTFY_TOKEN"] = ""
    return load_config(path, env)


def test_publish_puts_the_token_in_the_header_only(tmp_path):
    sources = FakeSources()
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(200, b"{}", None, 3)
    config = _config(tmp_path)
    publish(
        config.ntfy,
        sources,
        title="example-host: / is 91.0% full",
        message="threshold 85%\ndisk:/",
        priority="high",
        tags=["warning"],
    )
    call = sources.http_calls[0]
    assert call["url"] == "https://ntfy.homelab.example/"
    assert call["follow_redirects"] is False
    assert call["headers"]["Authorization"] == "Bearer example-token"
    body = json.loads(call["data"])
    assert body["topic"] == "homelab-status-example"
    assert body["priority"] == 4
    assert "example-token" not in call["data"].decode()
    assert "token" not in body


def test_basic_auth_is_used_only_without_a_token(tmp_path):
    sources = FakeSources()
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(200, b"{}", None, 1)
    config = _config(tmp_path, token="", username="example-user", password="example-password")
    publish(config.ntfy, sources, title="t", message="m", priority="default", tags=["newspaper"])
    header = sources.http_calls[0]["headers"]["Authorization"]
    decoded = base64.b64decode(header.removeprefix("Basic ")).decode()
    assert decoded == "example-user:example-password"


def test_errors_are_redacted(tmp_path):
    sources = FakeSources()
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(
        None, b"", "failed for example-token", 1
    )
    config = _config(tmp_path)
    try:
        publish(config.ntfy, sources, title="t", message="m", priority="high", tags=["warning"])
    except NotifyError as exc:
        assert "example-token" not in str(exc)
        assert "***" in str(exc)
    else:
        raise AssertionError("notify error was not raised")


def test_failed_send_keeps_the_alert_due(tmp_path):
    sources = FakeSources()
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(500, b"no", None, 1)
    config = _config(tmp_path)
    opened, events = reconcile(
        {},
        [Finding("disk:/", "disk", "warning", "/ is 91.0% full", "threshold 85%")],
        now=NOW,
        renotify_seconds=3600,
    )
    failures = deliver(config, sources, events, opened, {})
    assert failures
    assert opened["disk:/"].last_notified is None
    assert events[0].notified is False
    assert alert_message(events[0]) == "threshold 85%\ndisk:/"


def test_docker_alert_message_includes_the_health_summary(tmp_path):
    sources = FakeSources()
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(200, b"{}", None, 1)
    config = _config(tmp_path)
    docker = DockerInfo(
        containers=[
            ContainerInfo("caddy", "healthy", state="running", health="unhealthy", restart_count=2),
            ContainerInfo("loop", "running", state="restarting", restarting=True, restart_count=4),
        ]
    )
    opened, events = reconcile(
        {},
        [
            Finding(
                "docker:caddy",
                "docker",
                "critical",
                "caddy health is unhealthy",
                "unhealthy",
            )
        ],
        now=NOW,
        renotify_seconds=3600,
    )
    failures = deliver(config, sources, events, opened, {}, docker=docker)
    assert failures == []
    body = sources.http_calls[0]["data"].decode()
    assert "caddy unhealthy" in body
    assert "loop restarting" in body
    assert "example-token" not in body
    message = alert_message(events[0], docker_summary=docker_alert_summary(docker))
    assert message == (
        "unhealthy\n"
        "docker:caddy\n"
        "docker: caddy unhealthy; loop restarting"
    )
    assert len(message) < 3500
