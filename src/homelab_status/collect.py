"""Read the host once. Each check fails on its own; the run still finishes."""

import ipaddress
from datetime import datetime

from homelab_status.config import Config
from homelab_status.models import (
    BatteryInfo,
    ContainerInfo,
    CpuInfo,
    CpuSample,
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
    SmartDevice,
    TemperatureInfo,
    TempZone,
)
from homelab_status.parse import (
    docker_name,
    parse_default_gateway,
    parse_docker_health,
    parse_docker_ps,
    parse_loadavg,
    parse_meminfo,
    parse_millidegree,
    parse_proc_stat,
    parse_smartctl,
    parse_smartctl_scan,
    parse_uptime,
    usage_percent,
)
from homelab_status.sources import CommandResult, Sources
from homelab_status.util import clip


def collect(
    config: Config,
    sources: Sources,
    *,
    now: datetime,
    cpu_sample: CpuSample | None,
) -> Report:
    report = Report(
        generated_at=now,
        host_label=config.host_label,
        uptime_seconds=_uptime(sources),
    )
    if config.cpu.enabled:
        report.cpu = _guard(lambda: _cpu(sources, cpu_sample), CpuInfo)
    if config.memory.enabled:
        report.memory = _guard(lambda: _memory(sources), MemoryInfo)
    if config.disk.enabled:
        report.disk = _guard(lambda: _disk(config, sources), DiskInfo)
    if config.temperature.enabled:
        report.temperature = _guard(lambda: _temperature(config, sources), TemperatureInfo)
    if config.power.enabled:
        report.power = _guard(lambda: _power(sources), PowerInfo)
    if config.docker.enabled:
        report.docker = _guard(lambda: _docker(config, sources), DockerInfo)
    if config.http.enabled:
        report.http = _guard(lambda: _http(config, sources), HttpInfo)
    if config.network.enabled:
        report.network = _guard(lambda: _network(config, sources), _network_error)
    return report


def _guard(fn, factory):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one broken check must not abort the run
        return factory(error=clip(exc))


def _network_error(error: str) -> NetworkInfo:
    return NetworkInfo(
        ping_enabled=False,
        public_ip_enabled=False,
        tailscale_enabled=False,
        error=error,
    )


def _uptime(sources: Sources) -> int | None:
    try:
        return parse_uptime(sources.read_text("/proc/uptime"))
    except (OSError, ValueError):
        return None


def _cpu(sources: Sources, previous: CpuSample | None) -> CpuInfo:
    try:
        load1, load5, load15 = parse_loadavg(sources.read_text("/proc/loadavg"))
        sample = parse_proc_stat(sources.read_text("/proc/stat"))
    except (OSError, ValueError) as exc:
        return CpuInfo(error=clip(exc))
    return CpuInfo(
        cores=max(1, sources.cpu_count()),
        load1=load1,
        load5=load5,
        load15=load15,
        usage_percent=usage_percent(previous, sample),
        sample=sample,
    )


def _memory(sources: Sources) -> MemoryInfo:
    try:
        total, available = parse_meminfo(sources.read_text("/proc/meminfo"))
    except (OSError, ValueError) as exc:
        return MemoryInfo(error=clip(exc))
    if total <= 0:
        return MemoryInfo(error="memory total is zero")
    return MemoryInfo(
        total_bytes=total,
        available_bytes=available,
        available_percent=available / total * 100,
    )


def _disk(config: Config, sources: Sources) -> DiskInfo:
    mounts: list[MountInfo] = []
    for mount in config.disk.mounts:
        try:
            total, used, free = sources.disk_usage(mount.path)
        except OSError as exc:
            mounts.append(MountInfo(path=mount.path, error=clip(exc)))
            continue
        denominator = used + free
        percent = (used / denominator * 100) if denominator else 0.0
        mounts.append(
            MountInfo(
                path=mount.path,
                total_bytes=total,
                used_bytes=used,
                free_bytes=free,
                use_percent=percent,
            )
        )
    devices: list[SmartDevice] = []
    if config.disk.smart.enabled:
        devices = _smart(config, sources)
    return DiskInfo(mounts=mounts, devices=devices, smart_enabled=config.disk.smart.enabled)


def _smart(config: Config, sources: Sources) -> list[SmartDevice]:
    timeout = config.disk.smart.timeout_seconds
    names = list(config.disk.smart.devices)
    if not names:
        scan = sources.run(["smartctl", "--scan", "--json"], timeout=timeout)
        failure = _smart_failure(scan)
        if failure:
            return [SmartDevice(device="", status="unavailable", error=failure)]
        try:
            names = parse_smartctl_scan(scan.stdout)
        except ValueError as exc:
            return [SmartDevice(device="", status="unavailable", error=clip(exc))]
    devices: list[SmartDevice] = []
    for name in names:
        result = sources.run(["smartctl", "--json", "-H", "-A", name], timeout=timeout)
        devices.append(_one_smart(name, result))
    return devices


def _one_smart(name: str, result: CommandResult) -> SmartDevice:
    failure = _smart_failure(result)
    if failure:
        return SmartDevice(device=name, status="unavailable", error=failure)
    try:
        device = parse_smartctl(result.stdout, name)
    except ValueError as exc:
        return SmartDevice(device=name, status="unavailable", error=clip(exc))
    if device.error:
        device.error = clip(device.error)
    return device


def _smart_failure(result: CommandResult) -> str | None:
    if result.error == "not found":
        return "smartctl is not installed"
    if result.error:
        return clip(result.error)
    if not result.stdout.strip():
        return clip(result.stderr or f"exit {result.returncode}")
    return None


def _temperature(config: Config, sources: Sources) -> TemperatureInfo:
    try:
        names = sources.list_dir("/sys/class/thermal")
    except FileNotFoundError:
        return TemperatureInfo()
    except OSError as exc:
        return TemperatureInfo(error=clip(exc))
    wanted = set(config.temperature.include_types)
    zones: list[TempZone] = []
    for name in names:
        if not name.startswith("thermal_zone"):
            continue
        base = f"/sys/class/thermal/{name}"
        try:
            kind = sources.read_text(f"{base}/type").strip()
            raw = sources.read_text(f"{base}/temp")
        except OSError:
            continue
        if wanted and kind not in wanted:
            continue
        try:
            celsius = parse_millidegree(raw)
        except ValueError:
            continue
        zones.append(TempZone(name=name, kind=kind or name, celsius=celsius))
    return TemperatureInfo(zones=zones)


def _power(sources: Sources) -> PowerInfo:
    try:
        names = sources.list_dir("/sys/class/power_supply")
    except FileNotFoundError:
        return PowerInfo()
    except OSError as exc:
        return PowerInfo(error=clip(exc))
    batteries: list[BatteryInfo] = []
    mains_seen = False
    any_online = False
    for name in names:
        base = f"/sys/class/power_supply/{name}"
        try:
            kind = sources.read_text(f"{base}/type").strip().lower()
        except OSError:
            continue
        if kind == "battery":
            percent = _optional_number(sources, f"{base}/capacity")
            try:
                status = sources.read_text(f"{base}/status").strip() or "Unknown"
            except OSError:
                status = "Unknown"
            batteries.append(BatteryInfo(name=name, percent=percent, status=status))
        elif kind in {"mains", "usb"}:
            mains_seen = True
            try:
                online = sources.read_text(f"{base}/online").strip() == "1"
            except OSError:
                online = False
            any_online = any_online or online
    return PowerInfo(on_ac=_on_ac(mains_seen, any_online, batteries), batteries=batteries)


def _on_ac(mains_seen: bool, any_online: bool, batteries: list[BatteryInfo]) -> bool | None:
    if mains_seen:
        return any_online
    if not batteries:
        return None
    # A charge-limit hold often reports "Not charging" while the adapter is connected
    # and no separate mains supply is visible.
    statuses = {battery.status.lower() for battery in batteries}
    if "discharging" in statuses:
        return False
    if statuses & {"charging", "full", "not charging"}:
        return True
    return None


def _docker(config: Config, sources: Sources) -> DockerInfo:
    result = sources.run(["docker", "ps", "-a", "--format", "{{json .}}"], timeout=10)
    if result.error == "not found":
        return DockerInfo(error="docker is not installed")
    if result.error:
        return DockerInfo(error=result.error)
    if result.returncode != 0:
        return DockerInfo(error=clip(result.stderr or f"exit {result.returncode}"))
    try:
        rows = parse_docker_ps(result.stdout)
    except ValueError as exc:
        return DockerInfo(error=clip(exc))
    by_name: dict[str, dict[str, object]] = {}
    for row in rows:
        name = docker_name(row)
        if name and name not in by_name:
            by_name[name] = row
    containers: list[ContainerInfo] = []
    for wanted in config.docker.containers:
        row = by_name.get(wanted.name)
        if row is None:
            containers.append(
                ContainerInfo(name=wanted.name, expect=wanted.expect, error="container not found")
            )
            continue
        status = str(row.get("Status") or "")
        state = str(row.get("State") or "") or None
        containers.append(
            ContainerInfo(
                name=wanted.name,
                expect=wanted.expect,
                state=state,
                health=parse_docker_health(status),
                status=status,
            )
        )
    return DockerInfo(containers=containers)


def _http(config: Config, sources: Sources) -> HttpInfo:
    endpoints: list[EndpointInfo] = []
    for endpoint in config.http.endpoints:
        response = sources.http_request(
            endpoint.url,
            endpoint.timeout_seconds,
            verify_tls=endpoint.verify_tls,
            ca_file=endpoint.ca_file,
            follow_redirects=True,
        )
        if response.error or response.status is None:
            endpoints.append(
                EndpointInfo(
                    name=endpoint.name,
                    expect_status=endpoint.expect_status,
                    latency_ms=response.elapsed_ms,
                    error=response.error or "no status",
                )
            )
            continue
        endpoints.append(
            EndpointInfo(
                name=endpoint.name,
                expect_status=endpoint.expect_status,
                status=response.status,
                latency_ms=response.elapsed_ms,
            )
        )
    return HttpInfo(endpoints=endpoints)


def _network(config: Config, sources: Sources) -> NetworkInfo:
    info = NetworkInfo(
        ping_enabled=config.network.ping_default_route,
        public_ip_enabled=config.network.public_ip.enabled,
        tailscale_enabled=config.network.tailscale.enabled,
    )
    if config.network.ping_default_route:
        _gateway(config, sources, info)
    if config.network.public_ip.enabled:
        _public_ip(config, sources, info)
    if config.network.tailscale.enabled:
        _tailscale(config, sources, info)
    for host in config.network.hosts:
        reachable, error = sources.tcp_connect(host.address, host.port, host.timeout_seconds)
        info.hosts.append(
            HostProbeInfo(name=host.name, reachable=reachable, error=None if reachable else error)
        )
    return info


def _gateway(config: Config, sources: Sources, info: NetworkInfo) -> None:
    try:
        route = sources.read_text("/proc/net/route")
    except OSError as exc:
        info.gateway_error = clip(exc)
        return
    try:
        address = parse_default_gateway(route)
    except ValueError as exc:
        info.gateway_error = clip(exc)
        return
    if address is None:
        info.gateway_reachable = False
        info.gateway_error = "no default route"
        return
    # The address is used for the probe. It is stored only when the config asks.
    if config.network.include_gateway_address:
        info.gateway = address
    timeout = int(config.network.ping_timeout_seconds)
    result = sources.run(
        ["ping", "-n", "-c", "1", "-W", str(max(1, timeout)), "-4", address],
        timeout=timeout + 1,
    )
    if result.error == "not found":
        info.gateway_error = "ping is not installed"
        return
    if result.error:
        info.gateway_error = result.error
        return
    info.gateway_reachable = result.returncode == 0
    if not info.gateway_reachable:
        info.gateway_error = "ping failed"


def _public_ip(config: Config, sources: Sources, info: NetworkInfo) -> None:
    response = sources.http_request(
        config.network.public_ip.url,
        config.network.public_ip.timeout_seconds,
        follow_redirects=True,
    )
    if response.error or response.status is None:
        info.public_ip_error = response.error or "no status"
        return
    if response.status != 200:
        info.public_ip_error = f"HTTP {response.status}"
        return
    text = response.body.decode("utf-8", "replace").strip()
    try:
        info.public_ip = str(ipaddress.ip_address(text))
    except ValueError:
        info.public_ip_error = "response was not an IP address"


def _tailscale(config: Config, sources: Sources, info: NetworkInfo) -> None:
    result = sources.run(
        ["tailscale", "ip", "-4"], timeout=config.network.tailscale.timeout_seconds
    )
    if result.error == "not found":
        info.tailscale_error = "tailscale is not installed"
        return
    if result.error or result.returncode != 0:
        info.tailscale_error = clip(result.error or result.stderr or f"exit {result.returncode}")
        return
    for line in result.stdout.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        try:
            info.tailscale_ip = str(ipaddress.ip_address(candidate))
        except ValueError:
            continue
        else:
            return
    info.tailscale_error = "tailscale returned no address"


def _optional_number(sources: Sources, path: str) -> float | None:
    try:
        return float(sources.read_text(path).strip())
    except (OSError, ValueError):
        return None
