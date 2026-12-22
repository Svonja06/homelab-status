"""JSON, plain text, and Markdown views of one snapshot."""

import json

from homelab_status import __version__
from homelab_status.models import (
    CpuInfo,
    DiskInfo,
    DockerInfo,
    Finding,
    HttpInfo,
    MemoryInfo,
    NetworkInfo,
    PowerInfo,
    Report,
    TemperatureInfo,
)

AGENT = f"homelab-status/{__version__}"
SCHEMA = 1


def report_document(
    report: Report,
    findings: list[Finding],
    *,
    since: dict[str, str] | None = None,
) -> dict[str, object]:
    moments = since or {}
    return {
        "agent": AGENT,
        "alerts": [
            {
                "check": item.check,
                "details": item.details,
                "key": item.key,
                "severity": item.severity,
                "since": moments.get(item.key),
                "summary": item.summary,
            }
            for item in sorted(findings, key=lambda item: item.key)
        ],
        "checks": {
            "cpu": _cpu_doc(report.cpu, findings),
            "disk": _disk_doc(report.disk, findings),
            "docker": _docker_doc(report.docker, findings),
            "http": _http_doc(report.http, findings),
            "memory": _memory_doc(report.memory, findings),
            "network": _network_doc(report.network, findings),
            "power": _power_doc(report.power, findings),
            "temperature": _temperature_doc(report.temperature, findings),
        },
        "generated_at": report.generated_at.isoformat(timespec="seconds"),
        "host_label": report.host_label,
        "kind": "status",
        "schema": SCHEMA,
        "uptime_seconds": report.uptime_seconds,
    }


def dumps(document: dict[str, object]) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def render_text(document: dict[str, object]) -> str:
    lines = [
        str(document["host_label"]),
        str(document["generated_at"]),
        *check_lines(document),
        "",
        *disk_health_lines(document),
        "",
        *docker_health_lines(document),
        *alert_lines(_as_list(document.get("alerts"))),
    ]
    return "\n".join(lines) + "\n"


def render_summary(document: dict[str, object]) -> str:
    alerts = _as_list(document.get("alerts"))
    host = document["host_label"]
    if not alerts:
        return f"{host} ok\n"
    keys = ", ".join(str(alert["key"]) for alert in alerts)
    return f"{host} alerts: {keys}\n"


def render_markdown(title: str, body: str) -> str:
    fenced = body.rstrip("\n")
    return f"# {title}\n\n~~~text\n{fenced}\n~~~\n"


def check_lines(document: dict[str, object]) -> list[str]:
    checks = document["checks"]
    assert isinstance(checks, dict)
    return [
        f"uptime: {format_uptime(_as_int(document.get('uptime_seconds')))}",
        _cpu_line(checks["cpu"]),
        _memory_line(checks["memory"]),
        _disk_line(checks["disk"]),
        _temperature_line(checks["temperature"]),
        _power_line(checks["power"]),
        _docker_line(checks["docker"]),
        _http_line(checks["http"]),
        _network_line(checks["network"]),
    ]


def docker_health_lines(document: dict[str, object]) -> list[str]:
    """Per-container health, restarting flag, and restart count."""

    checks = document.get("checks")
    if not isinstance(checks, dict):
        return ["Docker health:", "  no snapshot"]
    docker = checks.get("docker")
    if not isinstance(docker, dict) or not docker.get("enabled"):
        return ["Docker health:", "  docker: off"]
    if docker.get("error"):
        return ["Docker health:", f"  docker: error, {docker['error']}"]
    lines = ["Docker health:"]
    containers = docker.get("containers")
    rows = containers if isinstance(containers, list) else []
    parsed = [item for item in rows if isinstance(item, dict)]
    if not parsed:
        lines.append("  no containers")
    else:
        for container in parsed:
            lines.append(f"  {_docker_health(container)}")
    inspect_error = docker.get("inspect_error")
    if inspect_error:
        lines.append(f"  inspect: {inspect_error}")
    return lines


def disk_health_lines(document: dict[str, object]) -> list[str]:
    """SMART status per device and free space, trend, and days-until-full per mount."""

    checks = document.get("checks")
    if not isinstance(checks, dict):
        return ["Disk health:", "  no snapshot"]
    disk = checks.get("disk")
    if not isinstance(disk, dict) or not disk.get("enabled"):
        return ["Disk health:", "  disk: off"]
    lines = ["Disk health:"]
    mounts = disk.get("mounts")
    if not isinstance(mounts, list) or not mounts:
        lines.append("  no mounts")
    else:
        for mount in mounts:
            if isinstance(mount, dict):
                lines.append(f"  {_mount_health(mount)}")
    lines.extend(_smart_lines(disk))
    return lines


def alert_lines(alerts: list[dict[str, object]]) -> list[str]:
    lines = ["open alerts:"]
    if not alerts:
        lines.append("none")
        return lines
    for alert in alerts:
        lines.append(f"{alert['key']} {alert['severity']}: {alert['summary']}")
    return lines


def format_uptime(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    remaining = max(0, seconds)
    days, remaining = divmod(remaining, 86400)
    hours, remaining = divmod(remaining, 3600)
    minutes = remaining // 60
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def format_bytes(num: int | None) -> str:
    if num is None:
        return "n/a"
    value = float(max(0, num))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if value < 1024 or unit == "PiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} PiB"


def _mount_health(mount: dict[str, object]) -> str:
    path = mount.get("path", "/")
    if mount.get("error"):
        return f"{path}: error, {mount['error']}"
    free = format_bytes(_as_int(mount.get("free_bytes")))
    percent = mount.get("use_percent")
    percent_text = "used n/a" if percent is None else f"{float(percent):.1f}% used"
    trend = str(mount.get("trend") or "unknown")
    if trend == "filling" and isinstance(mount.get("days_until_full"), (int, float)):
        rate = _as_rate(mount.get("free_bytes_per_day"))
        days = float(mount["days_until_full"])
        return (
            f"{path}: {free} free, {percent_text}, filling {rate}/day, full in {days:.1f} days"
        )
    if trend == "flat":
        return f"{path}: {free} free, {percent_text}, trend flat"
    if trend == "freeing":
        return f"{path}: {free} free, {percent_text}, free space growing, no eta"
    return f"{path}: {free} free, {percent_text}, trend n/a"


def _smart_lines(disk: dict[str, object]) -> list[str]:
    devices = disk.get("devices")
    device_rows = devices if isinstance(devices, list) else []
    rows = [item for item in device_rows if isinstance(item, dict)]
    enabled = disk.get("smart_enabled")
    if enabled is False or (enabled is None and not rows):
        return ["  smart: off"]
    if not rows:
        return ["  smart: no devices"]
    return [f"  {_smart_health(device)}" for device in rows]


def _docker_health(container: dict[str, object]) -> str:
    name = str(container.get("name") or "container")
    if container.get("error"):
        return f"{name}: {container['error']}"
    if container.get("restarting") or container.get("state") == "restarting":
        state = "restarting"
    elif container.get("health"):
        state = str(container["health"])
    else:
        state = str(container.get("state") or "unknown")
    count = container.get("restart_count")
    restarts = "n/a" if count is None else str(count)
    return f"{name}: {state}, restarts {restarts}"


def _smart_health(device: dict[str, object]) -> str:
    name = str(device.get("device") or "smartctl")
    status = device.get("status")
    if status == "unavailable":
        return f"{name}: unavailable, {device.get('error') or 'unavailable'}"
    parts = [f"{name}: {status}"]
    if device.get("reallocated_sectors") is not None:
        parts.append(f"reallocated {device['reallocated_sectors']}")
    if device.get("pending_sectors") is not None:
        parts.append(f"pending {device['pending_sectors']}")
    if device.get("percentage_used") is not None:
        parts.append(f"wear {device['percentage_used']}%")
    if device.get("media_errors") is not None:
        parts.append(f"media errors {device['media_errors']}")
    if device.get("temperature_celsius") is not None:
        parts.append(f"{device['temperature_celsius']}°C")
    return ", ".join(parts)


def _as_rate(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "n/a"
    return format_bytes(abs(int(round(value))))


def _cpu_doc(info: CpuInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    load = None
    if (
        info is not None
        and info.load1 is not None
        and info.load5 is not None
        and info.load15 is not None
    ):
        load = [round(info.load1, 2), round(info.load5, 2), round(info.load15, 2)]
    return {
        "cores": None if info is None else info.cores,
        "enabled": enabled,
        "error": error,
        "load": load,
        "ok": _ok(enabled, error, findings, "cpu"),
        "usage_percent": None if info is None else _round(info.usage_percent, 1),
    }


def _memory_doc(info: MemoryInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    return {
        "available_bytes": None if info is None else info.available_bytes,
        "available_percent": None if info is None else _round(info.available_percent, 1),
        "enabled": enabled,
        "error": error,
        "ok": _ok(enabled, error, findings, "memory"),
        "total_bytes": None if info is None else info.total_bytes,
    }


def _disk_doc(info: DiskInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    mounts: list[dict[str, object]] = []
    devices: list[dict[str, object]] = []
    if info is not None:
        for mount in info.mounts:
            mounts.append(
                {
                    "days_until_full": _round(mount.days_until_full, 1),
                    "error": mount.error,
                    "free_bytes": mount.free_bytes,
                    "free_bytes_per_day": _round(mount.free_bytes_per_day, 1),
                    "path": mount.path,
                    "total_bytes": mount.total_bytes,
                    "trend": mount.trend,
                    "use_percent": _round(mount.use_percent, 1),
                    "used_bytes": mount.used_bytes,
                }
            )
        for device in info.devices:
            devices.append(
                {
                    "device": device.device,
                    "error": device.error,
                    "media_errors": device.media_errors,
                    "model": device.model,
                    "pending_sectors": device.pending_sectors,
                    "percentage_used": device.percentage_used,
                    "protocol": device.protocol,
                    "reallocated_sectors": device.reallocated_sectors,
                    "status": device.status,
                    "temperature_celsius": device.temperature_celsius,
                }
            )
    return {
        "devices": devices,
        "enabled": enabled,
        "error": error,
        "mounts": mounts,
        "ok": _ok(enabled, error, findings, "disk"),
        "smart_enabled": False if info is None else info.smart_enabled,
    }


def _temperature_doc(info: TemperatureInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    zones: list[dict[str, object]] = []
    if info is not None:
        for zone in info.zones:
            zones.append({"celsius": round(zone.celsius, 1), "kind": zone.kind, "name": zone.name})
    return {
        "enabled": enabled,
        "error": error,
        "ok": _ok(enabled, error, findings, "temperature"),
        "zones": zones,
    }


def _power_doc(info: PowerInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    batteries: list[dict[str, object]] = []
    if info is not None:
        for battery in info.batteries:
            batteries.append(
                {
                    "name": battery.name,
                    "percent": None if battery.percent is None else round(battery.percent, 1),
                    "status": battery.status,
                }
            )
    return {
        "batteries": batteries,
        "enabled": enabled,
        "error": error,
        "ok": _ok(enabled, error, findings, "power"),
        "on_ac": None if info is None else info.on_ac,
    }


def _docker_doc(info: DockerInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    containers: list[dict[str, object]] = []
    if info is not None:
        for container in info.containers:
            containers.append(
                {
                    "error": container.error,
                    "expect": container.expect,
                    "health": container.health,
                    "name": container.name,
                    "restart_count": container.restart_count,
                    "restarting": container.restarting,
                    "state": container.state,
                    "status": container.status,
                }
            )
    return {
        "containers": containers,
        "enabled": enabled,
        "error": error,
        "inspect_error": None if info is None else info.inspect_error,
        "ok": _ok(enabled, error, findings, "docker"),
    }


def _http_doc(info: HttpInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    endpoints: list[dict[str, object]] = []
    if info is not None:
        for endpoint in info.endpoints:
            endpoints.append(
                {
                    "error": endpoint.error,
                    "expect_status": endpoint.expect_status,
                    "latency_ms": endpoint.latency_ms,
                    "name": endpoint.name,
                    "status": endpoint.status,
                }
            )
    return {
        "enabled": enabled,
        "endpoints": endpoints,
        "error": error,
        "ok": _ok(enabled, error, findings, "http"),
    }


def _network_doc(info: NetworkInfo | None, findings: list[Finding]) -> dict[str, object]:
    enabled = info is not None
    error = None if info is None else info.error
    hosts: list[dict[str, object]] = []
    if info is not None:
        for host in info.hosts:
            hosts.append({"error": host.error, "name": host.name, "reachable": host.reachable})
    return {
        "enabled": enabled,
        "error": error,
        "gateway": None if info is None else info.gateway,
        "gateway_error": None if info is None else info.gateway_error,
        "gateway_reachable": None if info is None else info.gateway_reachable,
        "hosts": hosts,
        "ok": _ok(enabled, error, findings, "network"),
        "ping_enabled": False if info is None else info.ping_enabled,
        "public_ip": None if info is None else info.public_ip,
        "public_ip_enabled": False if info is None else info.public_ip_enabled,
        "public_ip_error": None if info is None else info.public_ip_error,
        "tailscale_enabled": False if info is None else info.tailscale_enabled,
        "tailscale_error": None if info is None else info.tailscale_error,
        "tailscale_ip": None if info is None else info.tailscale_ip,
    }


def _cpu_line(cpu: dict[str, object]) -> str:
    if not cpu["enabled"]:
        return "cpu: disabled"
    if cpu["error"]:
        return f"cpu: error, {cpu['error']}"
    state = "ok" if cpu["ok"] else "alert"
    load = cpu["load"]
    load_text = (
        "n/a" if not isinstance(load, list) else " ".join(f"{float(value):.2f}" for value in load)
    )
    if cpu["usage_percent"] is None:
        usage = "usage n/a"
    else:
        usage = f"usage {float(cpu['usage_percent']):.1f}%"
    return f"cpu: {state}, load {load_text} on {cpu['cores']} cores, {usage}"


def _memory_line(memory: dict[str, object]) -> str:
    if not memory["enabled"]:
        return "memory: disabled"
    if memory["error"]:
        return f"memory: error, {memory['error']}"
    state = "ok" if memory["ok"] else "alert"
    available = format_bytes(_as_int(memory.get("available_bytes")))
    total = format_bytes(_as_int(memory.get("total_bytes")))
    percent = memory["available_percent"]
    percent_text = "n/a" if percent is None else f"{float(percent):.1f}% available"
    return f"memory: {state}, {available} available of {total} ({percent_text})"


def _disk_line(disk: dict[str, object]) -> str:
    if not disk["enabled"]:
        return "disk: disabled"
    if disk["error"] and not disk["mounts"]:
        return f"disk: error, {disk['error']}"
    state = "ok" if disk["ok"] else "alert"
    parts: list[str] = []
    mounts = disk["mounts"]
    assert isinstance(mounts, list)
    for mount in mounts:
        if mount["error"] or mount["use_percent"] is None:
            parts.append(f"{mount['path']} error")
        else:
            parts.append(f"{mount['path']} {float(mount['use_percent']):.1f}%")
    detail = ", ".join(parts) if parts else "no mounts"
    return f"disk: {state}, {detail}"


def _temperature_line(temperature: dict[str, object]) -> str:
    if not temperature["enabled"]:
        return "temperature: disabled"
    if temperature["error"]:
        return f"temperature: error, {temperature['error']}"
    state = "ok" if temperature["ok"] else "alert"
    zones = temperature["zones"]
    assert isinstance(zones, list)
    if not zones:
        return f"temperature: {state}, no sensors"
    kinds = [str(zone["kind"]) for zone in zones]
    labels: list[str] = []
    for zone in zones:
        label = str(zone["kind"])
        if kinds.count(label) > 1:
            label = f"{label} ({zone['name']})"
        labels.append(f"{label} {float(zone['celsius']):.1f}°C")
    return f"temperature: {state}, {', '.join(labels)}"


def _power_line(power: dict[str, object]) -> str:
    if not power["enabled"]:
        return "power: disabled"
    if power["error"]:
        return f"power: error, {power['error']}"
    state = "ok" if power["ok"] else "alert"
    if power["on_ac"] is True:
        parts = ["AC online"]
    elif power["on_ac"] is False:
        parts = ["AC offline"]
    else:
        parts = ["AC unknown"]
    batteries = power["batteries"]
    assert isinstance(batteries, list)
    for battery in batteries:
        if battery["percent"] is None:
            parts.append(f"{battery['name']} {battery['status']}")
        else:
            parts.append(f"{battery['name']} {float(battery['percent']):.0f}% {battery['status']}")
    if len(parts) == 1 and parts[0].startswith("AC") and not batteries:
        if power["on_ac"] is None:
            parts = ["no battery or AC sensor"]
    return f"power: {state}, {', '.join(parts)}"


def _docker_line(docker: dict[str, object]) -> str:
    if not docker["enabled"]:
        return "docker: disabled"
    if docker["error"]:
        return f"docker: error, {docker['error']}"
    state = "ok" if docker["ok"] else "alert"
    containers = docker["containers"]
    assert isinstance(containers, list)
    labels: list[str] = []
    for container in containers:
        if container["error"]:
            labels.append(f"{container['name']} {container['error']}")
        elif container.get("restarting") or container.get("state") == "restarting":
            labels.append(f"{container['name']} restarting")
        elif container["health"]:
            labels.append(f"{container['name']} {container['health']}")
        else:
            labels.append(f"{container['name']} {container['state']}")
    detail = ", ".join(labels) if labels else "no containers"
    return f"docker: {state}, {detail}"


def _http_line(http: dict[str, object]) -> str:
    if not http["enabled"]:
        return "http: disabled"
    if http["error"] and not http["endpoints"]:
        return f"http: error, {http['error']}"
    state = "ok" if http["ok"] else "alert"
    endpoints = http["endpoints"]
    assert isinstance(endpoints, list)
    parts: list[str] = []
    for endpoint in endpoints:
        if endpoint["error"] or endpoint["status"] is None:
            parts.append(f"{endpoint['name']} failed")
        else:
            parts.append(f"{endpoint['name']} {endpoint['status']} in {endpoint['latency_ms']}ms")
    detail = ", ".join(parts) if parts else "no endpoints"
    return f"http: {state}, {detail}"


def _network_line(network: dict[str, object]) -> str:
    if not network["enabled"]:
        return "network: disabled"
    if network["error"]:
        return f"network: error, {network['error']}"
    state = "ok" if network["ok"] else "alert"
    parts: list[str] = []
    if network["ping_enabled"]:
        if network["gateway_reachable"] is True:
            if network["gateway"]:
                parts.append(f"gateway {network['gateway']} reachable")
            else:
                parts.append("gateway reachable")
        elif network["gateway_reachable"] is False:
            parts.append("gateway unreachable")
        else:
            parts.append("gateway check failed")
    if network["public_ip_enabled"]:
        if network["public_ip"]:
            parts.append(f"public ip {network['public_ip']}")
        else:
            parts.append("public ip failed")
    else:
        parts.append("public ip disabled")
    if network["tailscale_enabled"]:
        if network["tailscale_ip"]:
            parts.append(f"tailscale {network['tailscale_ip']}")
        else:
            parts.append("tailscale failed")
    else:
        parts.append("tailscale disabled")
    hosts = network["hosts"]
    assert isinstance(hosts, list)
    for host in hosts:
        word = "reachable" if host["reachable"] else "unreachable"
        parts.append(f"{host['name']} {word}")
    return f"network: {state}, {', '.join(parts)}"


def _ok(
    enabled: bool,
    error: str | None,
    findings: list[Finding],
    check: str,
) -> bool | None:
    if not enabled:
        return None
    if error or any(item.check == check for item in findings):
        return False
    return True


def _round(value: float | None, places: int) -> float | None:
    if value is None:
        return None
    return round(float(value), places)


def _as_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value
