"""SMART parsing and collection. Fixtures stand in for smartctl."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from homelab_status.cli import main
from homelab_status.collect import collect
from homelab_status.config import load_config
from homelab_status.evaluate import evaluate
from homelab_status.models import DiskInfo, Report, SmartDevice
from homelab_status.parse import parse_smartctl, parse_smartctl_scan
from homelab_status.render import disk_health_lines
from homelab_status.sources import CommandResult
from tests.fakes import QUIET_CONFIG, healthy_sources
from tests.test_evaluate import _config

ROOT = Path(__file__).resolve().parent / "fixtures" / "smart"
NOW = datetime(2026, 12, 15, 8, 0, tzinfo=ZoneInfo("Europe/Rome"))
GIB = 1024**3


def _fixture(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _parsed(name: str, device: str) -> SmartDevice:
    return parse_smartctl(_fixture(name), device)


def test_sata_and_nvme_fixtures_keep_health_and_attributes():
    healthy = _parsed("sata_healthy.json", "/dev/sda")
    assert healthy.status == "passed"
    assert healthy.protocol == "ATA"
    assert healthy.model == "Samsung SSD 870 EVO 1TB"
    assert healthy.reallocated_sectors == 0
    assert healthy.pending_sectors == 0
    assert healthy.percentage_used is None
    assert healthy.temperature_celsius == 31

    failing = _parsed("sata_failing.json", "/dev/sda")
    assert failing.status == "failed"
    assert failing.reallocated_sectors == 12
    assert failing.pending_sectors == 3
    assert failing.temperature_celsius == 41

    nvme = _parsed("nvme_healthy.json", "/dev/nvme0")
    assert nvme.status == "passed"
    assert nvme.protocol == "NVMe"
    assert nvme.percentage_used == 3
    assert nvme.media_errors == 0
    assert nvme.temperature_celsius == 34
    assert nvme.reallocated_sectors is None

    worn = _parsed("nvme_failing.json", "/dev/nvme0")
    assert worn.status == "failed"
    assert worn.percentage_used == 86
    assert worn.media_errors == 4
    assert worn.temperature_celsius == 71


def test_scan_json_lists_device_names_and_skips_odd_paths():
    names = parse_smartctl_scan(_fixture("scan.json"))
    assert names == ["/dev/sda", "/dev/nvme0"]
    extra = json.loads(_fixture("scan.json"))
    extra["devices"].append({"name": "sda"})
    extra["devices"].append({"name": "/dev/../etc/passwd"})
    assert parse_smartctl_scan(json.dumps(extra)) == ["/dev/sda", "/dev/nvme0"]


def test_missing_smart_status_and_bad_json():
    body = {
        "smartctl": {"exit_status": 2, "messages": [{"string": "Permission denied"}]},
        "device": {"name": "/dev/sda", "protocol": "ATA"},
    }
    device = parse_smartctl(json.dumps(body), "/dev/sda")
    assert device.status == "unavailable"
    assert device.error == "Permission denied"
    with pytest.raises(ValueError, match="not JSON"):
        parse_smartctl("not-json", "/dev/sda")


def test_nvme_kelvin_temperature_converts_to_celsius():
    body = {
        "smart_status": {"passed": True},
        "device": {"protocol": "NVMe"},
        "nvme_smart_health_information_log": {"temperature": 307, "percentage_used": 1},
    }
    device = parse_smartctl(json.dumps(body), "/dev/nvme0")
    assert device.temperature_celsius == 34


def test_thresholds_for_failed_health_wear_and_sectors():
    sata = _parsed("sata_failing.json", "/dev/sda")
    report = Report(
        generated_at=NOW,
        host_label="example-host",
        disk=DiskInfo(mounts=[], devices=[sata], smart_enabled=True),
    )
    findings = {item.key: item for item in evaluate(report, _config())}
    assert findings["smart:/dev/sda:health"].severity == "high"
    assert findings["smart:/dev/sda:reallocated"].severity == "warning"
    assert findings["smart:/dev/sda:pending"].severity == "warning"

    nvme = _parsed("nvme_failing.json", "/dev/nvme0")
    report.disk = DiskInfo(mounts=[], devices=[nvme], smart_enabled=True)
    nvme_findings = {item.key: item for item in evaluate(report, _config())}
    assert nvme_findings["smart:/dev/nvme0:health"].severity == "high"
    assert nvme_findings["smart:/dev/nvme0:wear"].severity == "warning"
    assert "smart:/dev/nvme0:media" not in nvme_findings

    under = SmartDevice(device="/dev/nvme0", status="passed", percentage_used=79, media_errors=9)
    at = SmartDevice(device="/dev/nvme0", status="passed", percentage_used=80)
    quiet = Report(
        generated_at=NOW,
        host_label="example-host",
        disk=DiskInfo(devices=[under], smart_enabled=True),
    )
    assert evaluate(quiet, _config()) == []
    quiet.disk = DiskInfo(devices=[at], smart_enabled=True)
    wear = evaluate(quiet, _config())
    assert wear[0].key == "smart:/dev/nvme0:wear"
    assert wear[0].severity == "warning"


def test_unavailable_smartctl_does_not_alert_or_crash(tmp_path):
    path = _write_config(tmp_path, devices=["/dev/sda"])
    sources = healthy_sources()
    config = load_config(path, {})
    report = collect(config, sources, now=NOW, cpu_sample=None)
    assert report.disk is not None
    assert report.disk.devices[0].status == "unavailable"
    assert report.disk.devices[0].error == "smartctl is not installed"
    assert evaluate(report, config) == []

    sources.commands[("smartctl", "--json", "-H", "-A", "/dev/sda")] = CommandResult(
        2, "", "smartctl: Permission denied\n", None
    )
    denied = collect(config, sources, now=NOW, cpu_sample=None)
    assert denied.disk is not None
    assert denied.disk.devices[0].status == "unavailable"
    assert "Permission denied" in (denied.disk.devices[0].error or "")
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary", "--no-notify"],
            sources=sources,
            now=NOW,
            env={},
        )
        == 0
    )

    sources.commands[("smartctl", "--json", "-H", "-A", "/dev/sda")] = CommandResult(
        1, "not-json", "", None
    )
    broken = collect(config, sources, now=NOW, cpu_sample=None)
    assert broken.disk is not None
    assert broken.disk.devices[0].status == "unavailable"
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary", "--no-notify"],
            sources=sources,
            now=NOW,
            env={},
        )
        == 0
    )


def test_nonzero_exit_with_failing_json_still_alerts(tmp_path):
    path = _write_config(tmp_path, devices=["/dev/sda"])
    sources = healthy_sources()
    sources.commands[("smartctl", "--json", "-H", "-A", "/dev/sda")] = CommandResult(
        8, _fixture("sata_failing.json"), "", None
    )
    code = main(
        ["health", "--config", str(path), "--format", "summary", "--no-notify"],
        sources=sources,
        now=NOW,
        env={},
    )
    assert code == 0
    document = json.loads((tmp_path / "state" / "status.json").read_text(encoding="utf-8"))
    keys = {alert["key"] for alert in document["alerts"]}
    assert "smart:/dev/sda:health" in keys
    device = document["checks"]["disk"]["devices"][0]
    assert device["status"] == "failed"
    assert device["reallocated_sectors"] == 12


def test_scan_discovers_devices_when_the_list_is_empty(tmp_path):
    path = _write_config(tmp_path, devices=[])
    sources = healthy_sources()
    sources.commands[("smartctl", "--scan", "--json")] = CommandResult(
        0, _fixture("scan.json"), "", None
    )
    sources.commands[("smartctl", "--json", "-H", "-A", "/dev/sda")] = CommandResult(
        0, _fixture("sata_healthy.json"), "", None
    )
    sources.commands[("smartctl", "--json", "-H", "-A", "/dev/nvme0")] = CommandResult(
        0, _fixture("nvme_healthy.json"), "", None
    )
    config = load_config(path, {})
    report = collect(config, sources, now=NOW, cpu_sample=None)
    assert report.disk is not None
    assert [device.device for device in report.disk.devices] == ["/dev/sda", "/dev/nvme0"]
    assert [device.status for device in report.disk.devices] == ["passed", "passed"]
    assert evaluate(report, config) == []


def test_smart_alert_fires_repeats_and_recovers(tmp_path):
    path = _write_config(tmp_path, devices=["/dev/sda"], notify=True)
    sources = healthy_sources()
    sources.http["https://ntfy.homelab.example/"] = _ok_http()
    failing = _health_json(False)
    passing = _health_json(True)
    key = ("smartctl", "--json", "-H", "-A", "/dev/sda")
    sources.commands[key] = CommandResult(8, failing, "", None)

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
    assert body["title"] == "example-host: /dev/sda SMART health failed"
    assert body["priority"] == 4
    assert body["message"] == "overall health failed\nsmart:/dev/sda:health"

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

    sources.commands[key] = CommandResult(0, passing, "", None)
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
    assert resolved["title"] == "example-host: /dev/sda SMART health failed - recovered"
    log = (tmp_path / "state" / "alerts.jsonl").read_text(encoding="utf-8")
    assert "smart:/dev/sda:health" in log
    assert "firing" in log
    assert "renotify" in log
    assert "resolved" in log


def test_free_space_trend_alerts_through_the_health_command(tmp_path):
    path = _write_config(tmp_path, devices=None, notify=True)
    sources = healthy_sources()
    sources.http["https://ntfy.homelab.example/"] = _ok_http()
    sources.disks["/"] = (1000, 100, 900)
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW,
            env={},
        )
        == 0
    )
    assert _publishes(sources) == []
    history = json.loads((tmp_path / "state" / "disk-history.json").read_text(encoding="utf-8"))
    assert history["schema"] == 1
    assert history["mounts"]["/"][0]["free_bytes"] == 900
    assert (tmp_path / "state" / "disk-history.json").stat().st_mode & 0o777 == 0o600

    sources.disks["/"] = (1000, 700, 300)
    sources.http_calls.clear()
    later = NOW + timedelta(days=10)
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=later,
            env={},
        )
        == 0
    )
    sent = _publishes(sources)
    assert len(sent) == 1
    body = json.loads(sent[0]["data"])
    assert body["title"] == "example-host: / full in 5.0 days"
    assert "disk.trend:/" in body["message"]
    assert body["priority"] == 4

    sources.disks["/"] = (1000, 50, 950)
    sources.http_calls.clear()
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary"],
            sources=sources,
            now=NOW + timedelta(days=20),
            env={},
        )
        == 0
    )
    resolved = json.loads(_publishes(sources)[0]["data"])
    assert resolved["title"] == "example-host: / full in 5.0 days - recovered"


def test_corrupt_history_does_not_fail_the_run(tmp_path):
    path = _write_config(tmp_path, devices=None)
    state = tmp_path / "state"
    state.mkdir()
    (state / "disk-history.json").write_text("{", encoding="utf-8")
    assert (
        main(
            ["health", "--config", str(path), "--format", "summary", "--no-notify"],
            sources=healthy_sources(),
            now=NOW,
            env={},
        )
        == 0
    )
    loaded = json.loads((state / "disk-history.json").read_text(encoding="utf-8"))
    assert loaded["schema"] == 1


def test_disk_health_section_renders_trend_and_smart():
    lines = disk_health_lines(
        {
            "checks": {
                "disk": {
                    "enabled": True,
                    "smart_enabled": True,
                    "mounts": [
                        {
                            "path": "/",
                            "free_bytes": 10 * GIB,
                            "use_percent": 80.0,
                            "free_bytes_per_day": -(GIB),
                            "days_until_full": 10.0,
                            "trend": "filling",
                        },
                        {
                            "path": "/var",
                            "free_bytes": 2 * GIB,
                            "use_percent": 50.0,
                            "trend": "flat",
                        },
                        {
                            "path": "/home",
                            "free_bytes": 4 * GIB,
                            "use_percent": 20.0,
                            "trend": "freeing",
                        },
                    ],
                    "devices": [
                        {
                            "device": "/dev/sda",
                            "status": "passed",
                            "reallocated_sectors": 0,
                            "pending_sectors": 0,
                            "temperature_celsius": 31,
                        },
                        {
                            "device": "/dev/nvme0",
                            "status": "failed",
                            "percentage_used": 86,
                            "media_errors": 4,
                            "temperature_celsius": 71,
                        },
                        {
                            "device": "/dev/sdb",
                            "status": "unavailable",
                            "error": "Permission denied",
                        },
                    ],
                }
            }
        }
    )
    assert lines == [
        "Disk health:",
        "  /: 10.0 GiB free, 80.0% used, filling 1.0 GiB/day, full in 10.0 days",
        "  /var: 2.0 GiB free, 50.0% used, trend flat",
        "  /home: 4.0 GiB free, 20.0% used, free space growing, no eta",
        "  /dev/sda: passed, reallocated 0, pending 0, 31°C",
        "  /dev/nvme0: failed, wear 86%, media errors 4, 71°C",
        "  /dev/sdb: unavailable, Permission denied",
    ]


def _health_json(passed: bool) -> str:
    return json.dumps(
        {
            "device": {"name": "/dev/sda", "protocol": "ATA"},
            "model_name": "Example SSD",
            "smart_status": {"passed": passed},
            "temperature": {"current": 30},
            "ata_smart_attributes": {
                "table": [
                    {"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": 0, "string": "0"}},
                    {
                        "id": 197,
                        "name": "Current_Pending_Sector",
                        "raw": {"value": 0, "string": "0"},
                    },
                ]
            },
        }
    )


def _write_config(tmp_path: Path, *, devices: list[str] | None, notify: bool = False) -> Path:
    text = QUIET_CONFIG.format(state=tmp_path / "state")
    if devices is not None:
        if devices:
            rendered = "\n".join(f"        - {device}" for device in devices)
            block = f"    smart:\n      enabled: true\n      devices:\n{rendered}\n"
        else:
            block = "    smart:\n      enabled: true\n      devices: []\n"
        needle = "        use_percent_max: 85\n"
        text = text.replace(needle, needle + block, 1)
    if notify:
        text = text.replace(
            "ntfy:\n  enabled: false\n",
            "ntfy:\n  enabled: true\n  token: example-token\n",
            1,
        )
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _ok_http():
    from homelab_status.sources import HttpResponse

    return HttpResponse(200, b"{}", None, 1)


def _publishes(sources):
    return [call for call in sources.http_calls if call["url"] == "https://ntfy.homelab.example/"]
