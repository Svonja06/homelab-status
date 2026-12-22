"""Turn measurements into threshold findings. This module does not touch the host."""

from homelab_status.config import Config
from homelab_status.docker_health import restart_findings
from homelab_status.models import (
    ContainerInfo,
    CpuInfo,
    DiskInfo,
    DockerInfo,
    Finding,
    HttpInfo,
    MemoryInfo,
    MountInfo,
    NetworkInfo,
    PowerInfo,
    Report,
    SmartDevice,
    TemperatureInfo,
)


def evaluate(report: Report, config: Config) -> list[Finding]:
    findings: list[Finding] = []
    if report.cpu is not None:
        findings.extend(_cpu(report.cpu, config))
    if report.memory is not None:
        findings.extend(_memory(report.memory, config))
    if report.disk is not None:
        findings.extend(_disk(report.disk, config))
    if report.temperature is not None:
        findings.extend(_temperature(report.temperature, config))
    if report.power is not None:
        findings.extend(_power(report.power, config))
    if report.docker is not None:
        findings.extend(_docker(report.docker, config))
    if report.http is not None:
        findings.extend(_http(report.http))
    if report.network is not None:
        findings.extend(_network(report.network))
    return findings


def _cpu(info: CpuInfo, config: Config) -> list[Finding]:
    if info.error:
        return [_failed("cpu.error", "cpu", info.error)]
    findings: list[Finding] = []
    if info.load1 is not None and info.cores:
        limit = config.cpu.load_per_cpu * info.cores
        if info.load1 > limit:
            findings.append(
                Finding(
                    key="cpu.load",
                    check="cpu",
                    severity="warning",
                    summary=f"load {info.load1:.2f} on {info.cores} cores",
                    details=f"threshold {config.cpu.load_per_cpu:.2f} per core ({limit:.2f})",
                )
            )
    if info.usage_percent is not None and info.usage_percent >= config.cpu.usage_percent:
        findings.append(
            Finding(
                key="cpu.usage",
                check="cpu",
                severity="warning",
                summary=f"cpu usage {info.usage_percent:.1f}%",
                details=f"threshold {config.cpu.usage_percent:.0f}%",
            )
        )
    return findings


def _memory(info: MemoryInfo, config: Config) -> list[Finding]:
    if info.error:
        return [_failed("memory.error", "memory", info.error)]
    if info.available_percent is None:
        return []
    minimum = config.memory.available_percent_min
    if info.available_percent > minimum:
        return []
    critical_at = min(minimum / 2, 5)
    severity = "critical" if info.available_percent <= critical_at else "warning"
    return [
        Finding(
            key="memory.available",
            check="memory",
            severity=severity,
            summary=f"available memory {info.available_percent:.1f}%",
            details=f"threshold {minimum:.0f}%",
        )
    ]


def _disk(info: DiskInfo, config: Config) -> list[Finding]:
    findings: list[Finding] = []
    if info.error:
        findings.append(_failed("disk.error", "disk", info.error))
    limits = {mount.path: mount.use_percent_max for mount in config.disk.mounts}
    for mount in info.mounts:
        if mount.error or mount.use_percent is None:
            findings.append(
                _failed(f"disk:{mount.path}", "disk", mount.error or "disk usage is unavailable")
            )
            continue
        limit = limits.get(mount.path, 85)
        if mount.use_percent >= limit:
            severity = "critical" if mount.use_percent >= 95 else "warning"
            findings.append(
                Finding(
                    key=f"disk:{mount.path}",
                    check="disk",
                    severity=severity,
                    summary=f"{mount.path} is {mount.use_percent:.1f}% full",
                    details=f"threshold {limit:.0f}%",
                )
            )
        findings.extend(_forecast(mount, config))
    for device in info.devices:
        findings.extend(_smart_device(device, config))
    return findings


def _forecast(mount: MountInfo, config: Config) -> list[Finding]:
    days = mount.days_until_full
    if days is None:
        return []
    high = config.disk.trend.high_days
    warn = config.disk.trend.warn_days
    if days <= high:
        severity = "high"
    elif days <= warn:
        severity = "warning"
    else:
        return []
    return [
        Finding(
            key=f"disk.trend:{mount.path}",
            check="disk",
            severity=severity,
            summary=f"{mount.path} full in {days:.1f} days",
            details=f"warn {warn:g} days, high {high:g} days",
        )
    ]


def _smart_device(device: SmartDevice, config: Config) -> list[Finding]:
    if device.status == "unavailable" or not device.device:
        return []
    findings: list[Finding] = []
    name = device.device
    if device.status == "failed":
        findings.append(
            Finding(
                key=f"smart:{name}:health",
                check="disk",
                severity="high",
                summary=f"{name} SMART health failed",
                details="overall health failed",
            )
        )
    if device.reallocated_sectors is not None and device.reallocated_sectors > 0:
        findings.append(
            Finding(
                key=f"smart:{name}:reallocated",
                check="disk",
                severity="warning",
                summary=f"{name} has {device.reallocated_sectors} reallocated sectors",
                details="threshold 0",
            )
        )
    if device.pending_sectors is not None and device.pending_sectors > 0:
        findings.append(
            Finding(
                key=f"smart:{name}:pending",
                check="disk",
                severity="warning",
                summary=f"{name} has {device.pending_sectors} pending sectors",
                details="threshold 0",
            )
        )
    limit = config.disk.smart.percentage_used_warn
    if device.percentage_used is not None and device.percentage_used >= limit:
        findings.append(
            Finding(
                key=f"smart:{name}:wear",
                check="disk",
                severity="warning",
                summary=f"{name} is {device.percentage_used}% worn",
                details=f"threshold {limit:g}%",
            )
        )
    return findings


def _temperature(info: TemperatureInfo, config: Config) -> list[Finding]:
    if info.error:
        return [_failed("temperature.error", "temperature", info.error)]
    findings: list[Finding] = []
    for zone in info.zones:
        if zone.celsius >= config.temperature.critical_celsius:
            severity = "critical"
        elif zone.celsius >= config.temperature.warn_celsius:
            severity = "warning"
        else:
            continue
        findings.append(
            Finding(
                key=f"temperature:{zone.name}",
                check="temperature",
                severity=severity,
                summary=f"{zone.kind} is {zone.celsius:.1f}C",
                details=(
                    f"warn {config.temperature.warn_celsius:.0f}C, "
                    f"critical {config.temperature.critical_celsius:.0f}C"
                ),
            )
        )
    return findings


def _power(info: PowerInfo, config: Config) -> list[Finding]:
    if info.error:
        return [_failed("power.error", "power", info.error)]
    findings: list[Finding] = []
    if config.power.alert_when_not_on_ac and info.on_ac is False:
        findings.append(
            Finding(
                key="power.ac",
                check="power",
                severity="warning",
                summary="running on battery",
                details="AC supply is offline",
            )
        )
    minimum = config.power.battery_percent_min
    for battery in info.batteries:
        if battery.percent is None or battery.status.lower() != "discharging":
            continue
        if battery.percent > minimum:
            continue
        severity = "critical" if battery.percent <= minimum / 2 else "warning"
        findings.append(
            Finding(
                key=f"power.battery:{battery.name}",
                check="power",
                severity=severity,
                summary=f"{battery.name} at {battery.percent:.0f}% while discharging",
                details=f"threshold {minimum:.0f}%",
            )
        )
    return findings


def _docker(info: DockerInfo, config: Config) -> list[Finding]:
    if info.error:
        return [
            Finding(
                key="docker.daemon",
                check="docker",
                severity="critical",
                summary="docker is unreachable",
                details=info.error,
            )
        ]
    findings: list[Finding] = []
    for container in info.containers:
        findings.extend(_docker_container(container))
        findings.extend(restart_findings(container, config.docker))
    return findings


def _docker_container(container: ContainerInfo) -> list[Finding]:
    if container.error or container.state is None:
        return [
            Finding(
                key=f"docker:{container.name}",
                check="docker",
                severity="critical",
                summary=f"{container.name} is not running",
                details=container.error or "container not found",
            )
        ]
    if container.restarting or container.state == "restarting":
        return [
            Finding(
                key=f"docker:{container.name}",
                check="docker",
                severity="critical",
                summary=f"{container.name} is restarting",
                details=container.status or "restart loop",
            )
        ]
    if container.state != "running":
        return [
            Finding(
                key=f"docker:{container.name}",
                check="docker",
                severity="critical",
                summary=f"{container.name} is {container.state}",
                details=container.status or container.state,
            )
        ]
    if container.expect == "running" or container.health in {None, "healthy"}:
        return []
    severity = "warning" if container.health == "starting" else "critical"
    return [
        Finding(
            key=f"docker:{container.name}",
            check="docker",
            severity=severity,
            summary=f"{container.name} health is {container.health}",
            details=container.status or container.health or "unhealthy",
        )
    ]


def _http(info: HttpInfo) -> list[Finding]:
    findings: list[Finding] = []
    if info.error:
        findings.append(_failed("http.error", "http", info.error))
    for endpoint in info.endpoints:
        if endpoint.error or endpoint.status is None:
            findings.append(
                Finding(
                    key=f"http:{endpoint.name}",
                    check="http",
                    severity="critical",
                    summary=f"{endpoint.name} request failed",
                    details=endpoint.error or "no status",
                )
            )
            continue
        if endpoint.status != endpoint.expect_status:
            findings.append(
                Finding(
                    key=f"http:{endpoint.name}",
                    check="http",
                    severity="critical",
                    summary=f"{endpoint.name} returned {endpoint.status}",
                    details=f"expected {endpoint.expect_status}",
                )
            )
    return findings


def _network(info: NetworkInfo) -> list[Finding]:
    findings: list[Finding] = []
    if info.error:
        findings.append(_failed("network.error", "network", info.error))
    if info.ping_enabled:
        if info.gateway_reachable is False:
            details = (
                "no default route" if info.gateway_error == "no default route" else "ping failed"
            )
            if info.gateway and info.gateway_error != "no default route":
                details = f"ping failed for {info.gateway}"
            findings.append(
                Finding(
                    key="network.gateway",
                    check="network",
                    severity="critical",
                    summary="default route is unreachable",
                    details=details,
                )
            )
        elif info.gateway_reachable is None and info.gateway_error:
            findings.append(
                Finding(
                    key="network.gateway",
                    check="network",
                    severity="warning",
                    summary="default route could not be checked",
                    details=info.gateway_error,
                )
            )
    if info.public_ip_enabled and info.public_ip_error:
        findings.append(
            Finding(
                key="network.public_ip",
                check="network",
                severity="warning",
                summary="public address lookup failed",
                details=info.public_ip_error,
            )
        )
    if info.tailscale_enabled and info.tailscale_error:
        findings.append(
            Finding(
                key="network.tailscale",
                check="network",
                severity="warning",
                summary="tailscale address lookup failed",
                details=info.tailscale_error,
            )
        )
    for host in info.hosts:
        if host.reachable:
            continue
        findings.append(
            Finding(
                key=f"network.host:{host.name}",
                check="network",
                severity="warning",
                summary=f"{host.name} is unreachable",
                details=host.error or "tcp connect failed",
            )
        )
    return findings


def _failed(key: str, check: str, details: str) -> Finding:
    return Finding(
        key=key,
        check=check,
        severity="warning",
        summary=f"{check} check failed",
        details=details,
    )
