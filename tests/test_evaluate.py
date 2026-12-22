from datetime import datetime
from zoneinfo import ZoneInfo

from homelab_status.config import (
    Config,
    CpuCheck,
    DiskCheck,
    DiskMount,
    DockerCheck,
    DockerContainer,
    HttpCheck,
    HttpEndpoint,
    MemoryCheck,
    NetworkCheck,
    PowerCheck,
    TemperatureCheck,
)
from homelab_status.evaluate import evaluate
from homelab_status.models import (
    BatteryInfo,
    ContainerInfo,
    CpuInfo,
    DiskInfo,
    DockerInfo,
    EndpointInfo,
    HostProbeInfo,
    HttpInfo,
    MemoryInfo,
    MountInfo,
    NetworkInfo,
    PowerInfo,
    Report,
    TemperatureInfo,
    TempZone,
)

NOW = datetime(2026, 12, 5, 7, 0, tzinfo=ZoneInfo("Europe/Rome"))


def _config() -> Config:
    from pathlib import Path

    from homelab_status.config import AlertConfig, DigestConfig, NtfyConfig, OutputConfig

    return Config(
        host_label="example-host",
        timezone="Europe/Rome",
        output=OutputConfig(Path("/tmp/homelab-status-test")),
        cpu=CpuCheck(),
        memory=MemoryCheck(),
        disk=DiskCheck(mounts=[DiskMount("/", 85)]),
        temperature=TemperatureCheck(),
        power=PowerCheck(),
        docker=DockerCheck(
            enabled=True,
            containers=[DockerContainer("caddy", "healthy"), DockerContainer("ntfy", "running")],
        ),
        http=HttpCheck(
            enabled=True,
            endpoints=[HttpEndpoint("homepage", "http://127.0.0.1:8080/")],
        ),
        network=NetworkCheck(),
        alerts=AlertConfig(),
        ntfy=NtfyConfig(),
        digest=DigestConfig(),
    )


def _report(**kwargs) -> Report:
    return Report(generated_at=NOW, host_label="example-host", **kwargs)


def _keys(report: Report) -> set[str]:
    return {item.key for item in evaluate(report, _config())}


def test_quiet_report_has_no_findings():
    report = _report(
        cpu=CpuInfo(cores=8, load1=0.4, load5=0.3, load15=0.2, usage_percent=11),
        memory=MemoryInfo(total_bytes=100, available_bytes=50, available_percent=50),
        disk=DiskInfo(mounts=[MountInfo("/", 100, 40, 60, 40)]),
        temperature=TemperatureInfo(zones=[TempZone("thermal_zone0", "x86_pkg_temp", 47)]),
        power=PowerInfo(on_ac=True, batteries=[BatteryInfo("BAT0", 80, "Charging")]),
    )
    assert _keys(report) == set()


def test_load_alerts_only_above_the_per_core_limit():
    under = _report(cpu=CpuInfo(cores=8, load1=16.0, load5=1, load15=1, usage_percent=10))
    over = _report(cpu=CpuInfo(cores=8, load1=16.1, load5=1, load15=1, usage_percent=10))
    assert "cpu.load" not in _keys(under)
    assert "cpu.load" in _keys(over)


def test_usage_alerts_at_the_threshold():
    assert "cpu.usage" not in _keys(
        _report(cpu=CpuInfo(cores=2, load1=0.1, load5=0.1, load15=0.1, usage_percent=89.9))
    )
    finding = evaluate(
        _report(cpu=CpuInfo(cores=2, load1=0.1, load5=0.1, load15=0.1, usage_percent=90)),
        _config(),
    )
    assert finding[0].key == "cpu.usage"


def test_memory_severity():
    warning = evaluate(
        _report(memory=MemoryInfo(total_bytes=100, available_bytes=6, available_percent=6)),
        _config(),
    )[0]
    critical = evaluate(
        _report(memory=MemoryInfo(total_bytes=100, available_bytes=5, available_percent=5)),
        _config(),
    )[0]
    assert warning.severity == "warning"
    assert critical.severity == "critical"
    assert "memory.available" not in _keys(
        _report(memory=MemoryInfo(total_bytes=100, available_bytes=11, available_percent=11))
    )


def test_disk_warning_and_critical():
    warning = evaluate(
        _report(disk=DiskInfo(mounts=[MountInfo("/", 100, 91, 9, 91)])),
        _config(),
    )[0]
    critical = evaluate(
        _report(disk=DiskInfo(mounts=[MountInfo("/", 100, 96, 4, 96)])),
        _config(),
    )[0]
    assert warning.summary == "/ is 91.0% full"
    assert warning.severity == "warning"
    assert critical.severity == "critical"
    assert "disk:/" not in _keys(_report(disk=DiskInfo(mounts=[MountInfo("/", 100, 84, 16, 84.9)])))


def test_temperature_thresholds():
    warm = evaluate(
        _report(temperature=TemperatureInfo(zones=[TempZone("thermal_zone0", "cpu", 80)])),
        _config(),
    )[0]
    hot = evaluate(
        _report(temperature=TemperatureInfo(zones=[TempZone("thermal_zone0", "cpu", 90)])),
        _config(),
    )[0]
    assert warm.severity == "warning"
    assert hot.severity == "critical"
    assert (
        _keys(_report(temperature=TemperatureInfo(zones=[TempZone("thermal_zone0", "cpu", 79.9)])))
        == set()
    )


def test_battery_alerts_only_while_discharging():
    low_charging = _report(
        power=PowerInfo(on_ac=True, batteries=[BatteryInfo("BAT0", 10, "Charging")])
    )
    low_idle = _report(
        power=PowerInfo(on_ac=True, batteries=[BatteryInfo("BAT0", 10, "Not charging")])
    )
    low_discharging = evaluate(
        _report(power=PowerInfo(on_ac=False, batteries=[BatteryInfo("BAT0", 20, "Discharging")])),
        _config(),
    )[0]
    critical = evaluate(
        _report(power=PowerInfo(on_ac=False, batteries=[BatteryInfo("BAT0", 10, "discharging")])),
        _config(),
    )[0]
    assert _keys(low_charging) == set()
    assert _keys(low_idle) == set()
    assert low_discharging.severity == "warning"
    assert critical.severity == "critical"


def test_optional_ac_alert_is_separate_from_the_battery_threshold():
    config = _config()
    config.power.alert_when_not_on_ac = True
    findings = evaluate(
        _report(power=PowerInfo(on_ac=False, batteries=[BatteryInfo("BAT0", 80, "Discharging")])),
        config,
    )
    assert {item.key for item in findings} == {"power.ac"}


def test_docker_states():
    missing = _report(
        docker=DockerInfo(
            containers=[ContainerInfo("caddy", "healthy", error="container not found")]
        )
    )
    stopped = _report(
        docker=DockerInfo(
            containers=[ContainerInfo("caddy", "healthy", state="exited", status="Exited")]
        )
    )
    starting = _report(
        docker=DockerInfo(
            containers=[
                ContainerInfo(
                    "caddy", "healthy", state="running", health="starting", status="starting"
                )
            ]
        )
    )
    unhealthy = _report(
        docker=DockerInfo(
            containers=[
                ContainerInfo(
                    "caddy", "healthy", state="running", health="unhealthy", status="unhealthy"
                )
            ]
        )
    )
    running_without_healthcheck = _report(
        docker=DockerInfo(
            containers=[ContainerInfo("ntfy", "running", state="running", health=None, status="Up")]
        )
    )
    assert evaluate(missing, _config())[0].severity == "critical"
    assert evaluate(stopped, _config())[0].summary == "caddy is exited"
    assert evaluate(starting, _config())[0].severity == "warning"
    assert evaluate(unhealthy, _config())[0].severity == "critical"
    assert evaluate(running_without_healthcheck, _config()) == []
    assert (
        evaluate(_report(docker=DockerInfo(error="docker is not installed")), _config())[0].key
        == "docker.daemon"
    )
    restarting = evaluate(
        _report(
            docker=DockerInfo(
                containers=[
                    ContainerInfo(
                        "caddy",
                        "healthy",
                        state="restarting",
                        status="Restarting",
                        restarting=True,
                    )
                ]
            )
        ),
        _config(),
    )[0]
    assert restarting.severity == "critical"
    assert restarting.summary == "caddy is restarting"
    restarts = evaluate(
        _report(
            docker=DockerInfo(
                containers=[
                    ContainerInfo(
                        "caddy",
                        "healthy",
                        state="running",
                        health="healthy",
                        restart_count=4,
                    )
                ]
            )
        ),
        _config(),
    )[0]
    assert restarts.key == "docker:caddy:restarts"
    assert restarts.summary == "caddy restarted 4 times"


def test_http_and_network():
    failed = _report(http=HttpInfo(endpoints=[EndpointInfo("homepage", 200, error="timed out")]))
    wrong = _report(
        http=HttpInfo(endpoints=[EndpointInfo("homepage", 200, status=503, latency_ms=4)])
    )
    ok = _report(http=HttpInfo(endpoints=[EndpointInfo("homepage", 200, status=200, latency_ms=4)]))
    assert evaluate(failed, _config())[0].key == "http:homepage"
    assert evaluate(wrong, _config())[0].summary == "homepage returned 503"
    assert evaluate(ok, _config()) == []

    down = _report(
        network=NetworkInfo(
            ping_enabled=True,
            public_ip_enabled=False,
            tailscale_enabled=False,
            gateway_reachable=False,
            gateway_error="ping failed",
        )
    )
    hidden = evaluate(down, _config())[0]
    assert hidden.key == "network.gateway"
    assert hidden.severity == "critical"
    assert "192.0.2.1" not in hidden.details

    shown = _report(
        network=NetworkInfo(
            ping_enabled=True,
            public_ip_enabled=False,
            tailscale_enabled=False,
            gateway_reachable=False,
            gateway="192.0.2.1",
            gateway_error="ping failed",
        )
    )
    assert "192.0.2.1" in evaluate(shown, _config())[0].details

    host = _report(
        network=NetworkInfo(
            ping_enabled=False,
            public_ip_enabled=False,
            tailscale_enabled=False,
            hosts=[HostProbeInfo("media-player", reachable=False, error="unreachable")],
        )
    )
    assert evaluate(host, _config())[0].key == "network.host:media-player"
