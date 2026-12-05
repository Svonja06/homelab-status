import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from homelab_status.cli import main
from homelab_status.sources import HttpResponse
from tests.fakes import QUIET_CONFIG, healthy_sources

NOW = datetime(2026, 12, 5, 7, 0, tzinfo=ZoneInfo("Europe/Rome"))
ROOT = Path(__file__).resolve().parents[1]


def _write_config(tmp_path: Path, *, notify: bool) -> Path:
    path = tmp_path / "config.yaml"
    text = QUIET_CONFIG.format(state=tmp_path / "state")
    if notify:
        text = text.replace(
            "ntfy:\n  enabled: false\n",
            "ntfy:\n  enabled: true\n  token: example-token\n",
        )
    path.write_text(text, encoding="utf-8")
    return path


def _publishes(sources):
    return [call for call in sources.http_calls if call["url"] == "https://ntfy.homelab.example/"]


def test_check_and_missing_status(tmp_path, capsys):
    path = _write_config(tmp_path, notify=False)
    assert main(["check", "--config", str(path)], env={}) == 0
    assert "example-host" in capsys.readouterr().out
    assert main(["status", "--config", str(path)], env={}) == 1
    assert "no status snapshot" in capsys.readouterr().err


def test_health_writes_snapshot_without_the_gateway_address(tmp_path, capsys):
    path = _write_config(tmp_path, notify=False)
    sources = healthy_sources()
    code = main(
        ["health", "--config", str(path), "--format", "json"],
        sources=sources,
        now=NOW,
        env={},
    )
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert document["schema"] == 1
    assert document["host_label"] == "example-host"
    assert document["alerts"] == []
    assert "192.0.2.1" not in json.dumps(document)
    status = tmp_path / "state" / "status.json"
    assert status.is_file()
    assert status.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "state").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "state" / "status.md").is_file()
    again = main(
        ["status", "--config", str(path), "--format", "text"],
        sources=sources,
        now=NOW,
        env={},
    )
    assert again == 0
    assert "example-host" in capsys.readouterr().out


def test_no_write_does_not_create_state(tmp_path):
    path = _write_config(tmp_path, notify=False)
    code = main(
        ["health", "--config", str(path), "--no-write", "--format", "summary"],
        sources=healthy_sources(),
        now=NOW,
        env={},
    )
    assert code == 0
    assert not (tmp_path / "state").exists()


def test_alert_fires_once_then_repeats_and_recovers(tmp_path):
    path = _write_config(tmp_path, notify=True)
    sources = healthy_sources()
    sources.disks["/"] = (100, 91, 9)
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(200, b"{}", None, 1)

    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW,
            env={},
        )
        == 0
    )
    sent = _publishes(sources)
    assert len(sent) == 1
    body = json.loads(sent[0]["data"])
    assert body["title"] == "example-host: / is 91.0% full"
    assert body["message"] == "threshold 85%\ndisk:/"
    assert body["priority"] == 4
    assert sent[0]["headers"]["Authorization"] == "Bearer example-token"
    assert "example-token" not in sent[0]["data"].decode()

    sources.http_calls.clear()
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW + timedelta(minutes=15),
            env={},
        )
        == 0
    )
    assert _publishes(sources) == []

    sources.http_calls.clear()
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW + timedelta(seconds=3600),
            env={},
        )
        == 0
    )
    repeated = _publishes(sources)
    assert len(repeated) == 1
    assert json.loads(repeated[0]["data"])["message"].startswith("still alerting\n")

    sources.disks["/"] = (100, 50, 50)
    sources.http_calls.clear()
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW + timedelta(hours=2),
            env={},
        )
        == 0
    )
    resolved = json.loads(_publishes(sources)[0]["data"])
    assert resolved["title"] == "example-host: / is 91.0% full - recovered"
    log = (tmp_path / "state" / "alerts.jsonl").read_text(encoding="utf-8")
    assert "firing" in log
    assert "renotify" in log
    assert "resolved" in log


def test_digest_sends_the_morning_message(tmp_path, capsys):
    path = _write_config(tmp_path, notify=True)
    sources = healthy_sources()
    sources.http["https://ntfy.homelab.example/"] = HttpResponse(200, b"{}", None, 1)
    moment = datetime(2026, 12, 5, 7, 45, tzinfo=ZoneInfo("Europe/Rome"))
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=moment,
            env={},
        )
        == 0
    )
    capsys.readouterr()
    sources.http_calls.clear()
    morning = datetime(2026, 12, 5, 8, 0, tzinfo=ZoneInfo("Europe/Rome"))
    code = main(
        ["digest", "--config", str(path), "--format", "summary"],
        sources=sources,
        now=morning,
        env={},
    )
    assert code == 0
    assert capsys.readouterr().out.strip() == "example-host digest, open 0"
    sent = _publishes(sources)
    assert len(sent) == 1
    body = json.loads(sent[0]["data"])
    assert body["title"] == "example-host daily digest"
    assert body["priority"] == 3
    assert "example-host daily digest" in body["message"]
    assert (tmp_path / "state" / "digest.md").is_file()


def test_cpu_sample_is_remembered(tmp_path):
    path = _write_config(tmp_path, notify=False)
    sources = healthy_sources()
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW,
            env={},
        )
        == 0
    )
    # The second sample is far enough ahead of the first /proc/stat snapshot to be 11% busy.
    sources.files["/proc/stat"] = "cpu  4400 0 0 35600 0 0 0 0 0 0\n"
    # First sample total is 20000 with idle 17800. This sample totals 40000 with idle 35600.
    code = main(
        ["health", "--config", str(path), "--format", "json"],
        sources=sources,
        now=NOW + timedelta(minutes=15),
        env={},
    )
    assert code == 0
    # json went to stdout; read the file so capsys is irrelevant
    document = json.loads((tmp_path / "state" / "status.json").read_text(encoding="utf-8"))
    assert document["checks"]["cpu"]["usage_percent"] == 11.0
