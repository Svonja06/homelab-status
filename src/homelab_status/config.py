"""YAML configuration. Unknown fields are errors so a typo cannot disable a check."""

import os
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_DEVICE = re.compile(r"^/dev/[A-Za-z0-9._/-]{1,120}$")
_DOCKER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TAG = re.compile(r"^[a-z0-9_+-]{1,32}$")
_PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}
_SENSITIVE_QUERY = {
    "access_token",
    "api_key",
    "apikey",
    "auth",
    "key",
    "password",
    "secret",
    "sig",
    "signature",
    "token",
}
_TOP_KEYS = {"alerts", "checks", "digest", "host_label", "ntfy", "output", "timezone"}
_CHECK_KEYS = {"cpu", "disk", "docker", "http", "memory", "network", "power", "temperature"}


class ConfigError(ValueError):
    """The configuration file cannot be used."""


@dataclass
class CpuCheck:
    enabled: bool = True
    load_per_cpu: float = 2.0
    usage_percent: float = 90


@dataclass
class MemoryCheck:
    enabled: bool = True
    available_percent_min: float = 10


@dataclass
class DiskMount:
    path: str
    use_percent_max: float


@dataclass
class SmartCheck:
    enabled: bool = False
    devices: list[str] = field(default_factory=list)
    timeout_seconds: float = 20
    percentage_used_warn: float = 80


@dataclass
class DiskTrend:
    history_days: int = 30
    warn_days: float = 14
    high_days: float = 3


@dataclass
class DiskCheck:
    enabled: bool = True
    mounts: list[DiskMount] = field(default_factory=lambda: [DiskMount("/", 85)])
    smart: SmartCheck = field(default_factory=SmartCheck)
    trend: DiskTrend = field(default_factory=DiskTrend)


@dataclass
class TemperatureCheck:
    enabled: bool = True
    warn_celsius: float = 80
    critical_celsius: float = 90
    include_types: list[str] = field(default_factory=list)


@dataclass
class PowerCheck:
    enabled: bool = True
    battery_percent_min: float = 20
    alert_when_not_on_ac: bool = False


@dataclass
class DockerContainer:
    name: str
    expect: str = "healthy"


@dataclass
class DockerCheck:
    enabled: bool = False
    containers: list[DockerContainer] = field(default_factory=list)
    discover_all: bool = False
    ignore: list[str] = field(default_factory=list)
    restart_count_warn: int = 3
    restart_count_critical: int = 10
    timeout_seconds: int = 10


@dataclass
class HttpEndpoint:
    name: str
    url: str
    expect_status: int = 200
    timeout_seconds: float = 5
    verify_tls: bool = True
    ca_file: str | None = None


@dataclass
class HttpCheck:
    enabled: bool = False
    endpoints: list[HttpEndpoint] = field(default_factory=list)


@dataclass
class PublicIpCheck:
    enabled: bool = False
    url: str = "https://ip.example/plain"
    timeout_seconds: float = 5


@dataclass
class TailscaleCheck:
    enabled: bool = False
    timeout_seconds: float = 5


@dataclass
class HostTarget:
    name: str
    address: str
    port: int
    timeout_seconds: float = 2


@dataclass
class NetworkCheck:
    enabled: bool = True
    ping_default_route: bool = True
    ping_timeout_seconds: float = 2
    include_gateway_address: bool = False
    public_ip: PublicIpCheck = field(default_factory=PublicIpCheck)
    tailscale: TailscaleCheck = field(default_factory=TailscaleCheck)
    hosts: list[HostTarget] = field(default_factory=list)


@dataclass
class AlertConfig:
    renotify_seconds: int = 3600
    notify_on_resolve: bool = True


@dataclass
class NtfyConfig:
    enabled: bool = False
    server: str = "https://ntfy.homelab.example"
    topic: str = "homelab-status-example"
    token: str = ""
    username: str = ""
    password: str = ""
    priority_alert: str = "high"
    priority_resolve: str = "default"
    priority_digest: str = "default"
    timeout_seconds: float = 10
    tags_alert: list[str] = field(default_factory=lambda: ["warning"])
    tags_resolve: list[str] = field(default_factory=lambda: ["white_check_mark"])
    tags_digest: list[str] = field(default_factory=lambda: ["newspaper"])

    def __repr__(self) -> str:
        token = "" if not self.token else "***"
        password = "" if not self.password else "***"
        return (
            "NtfyConfig("
            f"enabled={self.enabled!r}, server={self.server!r}, topic={self.topic!r}, "
            f"token={token!r}, username={self.username!r}, password={password!r})"
        )


@dataclass
class DigestConfig:
    lookback_hours: int = 24


@dataclass
class OutputConfig:
    directory: Path


@dataclass
class Config:
    host_label: str
    timezone: str
    output: OutputConfig
    cpu: CpuCheck
    memory: MemoryCheck
    disk: DiskCheck
    temperature: TemperatureCheck
    power: PowerCheck
    docker: DockerCheck
    http: HttpCheck
    network: NetworkCheck
    alerts: AlertConfig
    ntfy: NtfyConfig
    digest: DigestConfig


def load_config(path: Path, env: Mapping[str, str]) -> Config:
    path = path.expanduser()
    if not path.is_file():
        raise ConfigError(
            f"config not found: {path}. Copy config.example.yaml there and edit the placeholders."
        )
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"could not parse {path}: {exc}") from exc
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ConfigError("config root must be a mapping")
    _check_keys(loaded, _TOP_KEYS, "config")

    host_label = _label(loaded.get("host_label", "example-host"), "host_label")
    timezone = _timezone(loaded.get("timezone", "Europe/Rome"))
    output = _output(loaded.get("output"), path.parent)
    checks = _mapping(loaded.get("checks", {}), "checks")
    _check_keys(checks, _CHECK_KEYS, "checks")

    cpu = _cpu(checks.get("cpu"))
    memory = _memory(checks.get("memory"))
    disk = _disk(checks.get("disk"))
    temperature = _temperature(checks.get("temperature"))
    power = _power(checks.get("power"))
    docker = _docker(checks.get("docker"))
    http = _http(checks.get("http"), path.parent)
    network = _network(checks.get("network"))
    alerts = _alerts(loaded.get("alerts"))
    ntfy = _ntfy(loaded.get("ntfy"), env, path.parent)
    digest = _digest(loaded.get("digest"))
    return Config(
        host_label=host_label,
        timezone=timezone,
        output=output,
        cpu=cpu,
        memory=memory,
        disk=disk,
        temperature=temperature,
        power=power,
        docker=docker,
        http=http,
        network=network,
        alerts=alerts,
        ntfy=ntfy,
        digest=digest,
    )


def describe(config: Config) -> str:
    """Human summary that never includes a token or password."""

    ntfy = "on" if config.ntfy.enabled else "off"
    topic = config.ntfy.topic if config.ntfy.enabled else "-"
    lines = [
        f"host_label: {config.host_label}",
        f"timezone: {config.timezone}",
        f"state: {config.output.directory}",
        f"cpu: {_on(config.cpu.enabled)}",
        f"memory: {_on(config.memory.enabled)}",
        f"disk: {_on(config.disk.enabled)} smart {_on(config.disk.smart.enabled)}",
        f"temperature: {_on(config.temperature.enabled)}",
        f"power: {_on(config.power.enabled)}",
        f"docker: {_on(config.docker.enabled)}",
        f"http: {_on(config.http.enabled)}",
        f"network: {_on(config.network.enabled)}",
        f"ntfy: {ntfy} topic {topic}",
        f"digest lookback: {config.digest.lookback_hours}h",
    ]
    return "\n".join(lines) + "\n"


def _on(enabled: bool) -> str:
    return "on" if enabled else "off"


def _check_keys(data: dict, allowed: set[str], where: str) -> None:
    extra = sorted(set(data) - allowed)
    if extra:
        raise ConfigError(f"unknown {where} fields: {', '.join(extra)}")


def _mapping(value: object, where: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return value


def _enabled(data: dict, default: bool) -> bool:
    if "enabled" not in data:
        return default
    value = data["enabled"]
    if not isinstance(value, bool):
        raise ConfigError("enabled must be true or false")
    return value


def _number(value: object, where: str, *, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where} must be a number")
    number = float(value)
    if number != number or number in {float("inf"), float("-inf")}:
        raise ConfigError(f"{where} must be finite")
    if number < low or number > high:
        raise ConfigError(f"{where} must be between {low:g} and {high:g}")
    return number


def _integer(value: object, where: str, *, low: int, high: int) -> int:
    number = _number(value, where, low=low, high=high)
    if not number.is_integer():
        raise ConfigError(f"{where} must be a whole number")
    return int(number)


def _bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be a string")
    return value


def _label(value: object, where: str) -> str:
    text = _text(value, where)
    if not _LABEL.fullmatch(text):
        raise ConfigError(f"{where} must be a short name of letters, digits, '.', '_' or '-'")
    return text


def _timezone(value: object) -> str:
    name = _text(value, "timezone")
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"unknown timezone {name}") from exc
    return name


def _expand(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


def _output(value: object, base: Path) -> OutputConfig:
    data = _mapping(value, "output") if value is not None else {}
    _check_keys(data, {"directory"}, "output")
    raw = data.get("directory", "~/.local/state/homelab-status")
    directory = _expand(_text(raw, "output.directory"), base)
    return OutputConfig(directory=directory)


def _cpu(value: object) -> CpuCheck:
    data = _mapping(value, "checks.cpu") if value is not None else {}
    _check_keys(data, {"enabled", "load_per_cpu", "usage_percent"}, "checks.cpu")
    return CpuCheck(
        enabled=_enabled(data, True),
        load_per_cpu=_number(
            data.get("load_per_cpu", 2.0), "checks.cpu.load_per_cpu", low=0.1, high=100
        ),
        usage_percent=_number(
            data.get("usage_percent", 90), "checks.cpu.usage_percent", low=0, high=100
        ),
    )


def _memory(value: object) -> MemoryCheck:
    data = _mapping(value, "checks.memory") if value is not None else {}
    _check_keys(data, {"enabled", "available_percent_min"}, "checks.memory")
    return MemoryCheck(
        enabled=_enabled(data, True),
        available_percent_min=_number(
            data.get("available_percent_min", 10),
            "checks.memory.available_percent_min",
            low=0,
            high=100,
        ),
    )


def _disk(value: object) -> DiskCheck:
    data = _mapping(value, "checks.disk") if value is not None else {}
    _check_keys(data, {"enabled", "mounts", "smart", "trend"}, "checks.disk")
    enabled = _enabled(data, True)
    if "mounts" not in data:
        mounts = [DiskMount("/", 85)]
    else:
        raw_mounts = data["mounts"]
        if not isinstance(raw_mounts, list):
            raise ConfigError("checks.disk.mounts must be a list")
        mounts = [_mount(item, index) for index, item in enumerate(raw_mounts)]
    if enabled and not mounts:
        raise ConfigError("checks.disk.mounts must name at least one path when disk is enabled")
    _unique([mount.path for mount in mounts], "checks.disk.mounts")
    return DiskCheck(
        enabled=enabled,
        mounts=mounts,
        smart=_smart(data.get("smart")),
        trend=_trend(data.get("trend")),
    )


def _smart(value: object) -> SmartCheck:
    data = _mapping(value, "checks.disk.smart") if value is not None else {}
    _check_keys(
        data,
        {"devices", "enabled", "percentage_used_warn", "timeout_seconds"},
        "checks.disk.smart",
    )
    raw_devices = data.get("devices", [])
    if not isinstance(raw_devices, list):
        raise ConfigError("checks.disk.smart.devices must be a list")
    devices = [_device_path(item, index) for index, item in enumerate(raw_devices)]
    _unique(devices, "checks.disk.smart.devices")
    return SmartCheck(
        enabled=_enabled(data, False),
        devices=devices,
        timeout_seconds=_number(
            data.get("timeout_seconds", 20),
            "checks.disk.smart.timeout_seconds",
            low=1,
            high=120,
        ),
        percentage_used_warn=_number(
            data.get("percentage_used_warn", 80),
            "checks.disk.smart.percentage_used_warn",
            low=1,
            high=100,
        ),
    )


def _device_path(value: object, index: int) -> str:
    where = f"checks.disk.smart.devices[{index}]"
    text = _text(value, where)
    if not _DEVICE.fullmatch(text) or ".." in text.split("/"):
        raise ConfigError(f"{where} must be an absolute device path under /dev")
    return text


def _trend(value: object) -> DiskTrend:
    data = _mapping(value, "checks.disk.trend") if value is not None else {}
    _check_keys(data, {"high_days", "history_days", "warn_days"}, "checks.disk.trend")
    history_days = _integer(
        data.get("history_days", 30), "checks.disk.trend.history_days", low=1, high=365
    )
    warn_days = _number(
        data.get("warn_days", 14), "checks.disk.trend.warn_days", low=0.1, high=3650
    )
    high_days = _number(
        data.get("high_days", 3), "checks.disk.trend.high_days", low=0.1, high=3650
    )
    if high_days >= warn_days:
        raise ConfigError("checks.disk.trend.high_days must be below warn_days")
    return DiskTrend(history_days=history_days, warn_days=warn_days, high_days=high_days)


def _mount(value: object, index: int) -> DiskMount:
    data = _mapping(value, f"checks.disk.mounts[{index}]")
    _check_keys(data, {"path", "use_percent_max"}, f"checks.disk.mounts[{index}]")
    if "path" not in data:
        raise ConfigError(f"checks.disk.mounts[{index}].path is required")
    path = _text(data["path"], f"checks.disk.mounts[{index}].path")
    if not path.startswith("/"):
        raise ConfigError(f"checks.disk.mounts[{index}].path must be absolute")
    limit = _number(
        data.get("use_percent_max", 85),
        f"checks.disk.mounts[{index}].use_percent_max",
        low=1,
        high=100,
    )
    return DiskMount(path=path, use_percent_max=limit)


def _temperature(value: object) -> TemperatureCheck:
    data = _mapping(value, "checks.temperature") if value is not None else {}
    _check_keys(
        data,
        {"critical_celsius", "enabled", "include_types", "warn_celsius"},
        "checks.temperature",
    )
    warn = _number(data.get("warn_celsius", 80), "checks.temperature.warn_celsius", low=0, high=150)
    critical = _number(
        data.get("critical_celsius", 90), "checks.temperature.critical_celsius", low=0, high=150
    )
    if critical <= warn:
        raise ConfigError("checks.temperature.critical_celsius must be above warn_celsius")
    include = data.get("include_types", [])
    if not isinstance(include, list) or not all(isinstance(item, str) and item for item in include):
        raise ConfigError("checks.temperature.include_types must be a list of names")
    return TemperatureCheck(
        enabled=_enabled(data, True),
        warn_celsius=warn,
        critical_celsius=critical,
        include_types=list(include),
    )


def _power(value: object) -> PowerCheck:
    data = _mapping(value, "checks.power") if value is not None else {}
    _check_keys(
        data,
        {"alert_when_not_on_ac", "battery_percent_min", "enabled"},
        "checks.power",
    )
    return PowerCheck(
        enabled=_enabled(data, True),
        battery_percent_min=_number(
            data.get("battery_percent_min", 20),
            "checks.power.battery_percent_min",
            low=0,
            high=100,
        ),
        alert_when_not_on_ac=_bool(
            data.get("alert_when_not_on_ac", False), "checks.power.alert_when_not_on_ac"
        ),
    )


def _docker(value: object) -> DockerCheck:
    data = _mapping(value, "checks.docker") if value is not None else {}
    _check_keys(
        data,
        {
            "containers",
            "discover_all",
            "enabled",
            "ignore",
            "restart_count_critical",
            "restart_count_warn",
            "timeout_seconds",
        },
        "checks.docker",
    )
    enabled = _enabled(data, False)
    discover_all = _bool(data.get("discover_all", False), "checks.docker.discover_all")
    raw = data.get("containers", [])
    if not isinstance(raw, list):
        raise ConfigError("checks.docker.containers must be a list")
    containers = [_container(item, index) for index, item in enumerate(raw)]
    if enabled and not containers and not discover_all:
        raise ConfigError("checks.docker needs containers or discover_all when enabled")
    _unique([item.name for item in containers], "checks.docker.containers")
    ignore = _ignore(data.get("ignore", []))
    warn = _integer(
        data.get("restart_count_warn", 3),
        "checks.docker.restart_count_warn",
        low=0,
        high=1_000_000,
    )
    critical = _integer(
        data.get("restart_count_critical", 10),
        "checks.docker.restart_count_critical",
        low=0,
        high=1_000_000,
    )
    if warn > 0 and critical > 0 and critical < warn:
        raise ConfigError(
            "checks.docker.restart_count_critical must be >= restart_count_warn"
        )
    timeout_seconds = _integer(
        data.get("timeout_seconds", 10),
        "checks.docker.timeout_seconds",
        low=1,
        high=60,
    )
    return DockerCheck(
        enabled=enabled,
        containers=containers,
        discover_all=discover_all,
        ignore=ignore,
        restart_count_warn=warn,
        restart_count_critical=critical,
        timeout_seconds=timeout_seconds,
    )


def _ignore(value: object) -> list[str]:
    if not isinstance(value, list):
        raise ConfigError("checks.docker.ignore must be a list")
    patterns: list[str] = []
    for index, item in enumerate(value):
        where = f"checks.docker.ignore[{index}]"
        text = _text(item, where)
        if not text:
            raise ConfigError(f"{where} must be a non-empty string")
        patterns.append(text)
    return patterns


def _container(value: object, index: int) -> DockerContainer:
    data = _mapping(value, f"checks.docker.containers[{index}]")
    _check_keys(data, {"expect", "name"}, f"checks.docker.containers[{index}]")
    if "name" not in data:
        raise ConfigError(f"checks.docker.containers[{index}].name is required")
    name = _text(data["name"], f"checks.docker.containers[{index}].name")
    if not _DOCKER_NAME.fullmatch(name):
        raise ConfigError(f"checks.docker.containers[{index}].name is not a container name")
    expect = _text(data.get("expect", "healthy"), f"checks.docker.containers[{index}].expect")
    if expect not in {"healthy", "running"}:
        raise ConfigError(f"checks.docker.containers[{index}].expect must be healthy or running")
    return DockerContainer(name=name, expect=expect)


def _http(value: object, base: Path) -> HttpCheck:
    data = _mapping(value, "checks.http") if value is not None else {}
    _check_keys(data, {"enabled", "endpoints"}, "checks.http")
    enabled = _enabled(data, False)
    raw = data.get("endpoints", [])
    if not isinstance(raw, list):
        raise ConfigError("checks.http.endpoints must be a list")
    endpoints = [_endpoint(item, index, base) for index, item in enumerate(raw)]
    if enabled and not endpoints:
        raise ConfigError("checks.http.endpoints must name at least one URL when enabled")
    _unique([item.name for item in endpoints], "checks.http.endpoints")
    return HttpCheck(enabled=enabled, endpoints=endpoints)


def _endpoint(value: object, index: int, base: Path) -> HttpEndpoint:
    where = f"checks.http.endpoints[{index}]"
    data = _mapping(value, where)
    _check_keys(
        data, {"ca_file", "expect_status", "name", "timeout_seconds", "url", "verify_tls"}, where
    )
    if "name" not in data or "url" not in data:
        raise ConfigError(f"{where} needs name and url")
    ca_file = None
    if data.get("ca_file"):
        ca_file = str(_expand(_text(data["ca_file"], f"{where}.ca_file"), base))
    return HttpEndpoint(
        name=_label(data["name"], f"{where}.name"),
        url=_http_url(_text(data["url"], f"{where}.url"), f"{where}.url", allow_path=True),
        expect_status=_integer(
            data.get("expect_status", 200), f"{where}.expect_status", low=100, high=599
        ),
        timeout_seconds=_number(
            data.get("timeout_seconds", 5), f"{where}.timeout_seconds", low=0.1, high=60
        ),
        verify_tls=_bool(data.get("verify_tls", True), f"{where}.verify_tls"),
        ca_file=ca_file,
    )


def _network(value: object) -> NetworkCheck:
    data = _mapping(value, "checks.network") if value is not None else {}
    _check_keys(
        data,
        {
            "enabled",
            "hosts",
            "include_gateway_address",
            "ping_default_route",
            "ping_timeout_seconds",
            "public_ip",
            "tailscale",
        },
        "checks.network",
    )
    raw_hosts = data.get("hosts", [])
    if not isinstance(raw_hosts, list):
        raise ConfigError("checks.network.hosts must be a list")
    hosts = [_host(item, index) for index, item in enumerate(raw_hosts)]
    _unique([item.name for item in hosts], "checks.network.hosts")
    return NetworkCheck(
        enabled=_enabled(data, True),
        ping_default_route=_bool(
            data.get("ping_default_route", True), "checks.network.ping_default_route"
        ),
        ping_timeout_seconds=_number(
            data.get("ping_timeout_seconds", 2),
            "checks.network.ping_timeout_seconds",
            low=1,
            high=30,
        ),
        include_gateway_address=_bool(
            data.get("include_gateway_address", False), "checks.network.include_gateway_address"
        ),
        public_ip=_public_ip(data.get("public_ip")),
        tailscale=_tailscale(data.get("tailscale")),
        hosts=hosts,
    )


def _public_ip(value: object) -> PublicIpCheck:
    data = _mapping(value, "checks.network.public_ip") if value is not None else {}
    _check_keys(data, {"enabled", "timeout_seconds", "url"}, "checks.network.public_ip")
    return PublicIpCheck(
        enabled=_enabled(data, False),
        url=_http_url(
            _text(data.get("url", "https://ip.example/plain"), "checks.network.public_ip.url"),
            "checks.network.public_ip.url",
            allow_path=True,
        ),
        timeout_seconds=_number(
            data.get("timeout_seconds", 5),
            "checks.network.public_ip.timeout_seconds",
            low=0.1,
            high=60,
        ),
    )


def _tailscale(value: object) -> TailscaleCheck:
    data = _mapping(value, "checks.network.tailscale") if value is not None else {}
    _check_keys(data, {"enabled", "timeout_seconds"}, "checks.network.tailscale")
    return TailscaleCheck(
        enabled=_enabled(data, False),
        timeout_seconds=_number(
            data.get("timeout_seconds", 5),
            "checks.network.tailscale.timeout_seconds",
            low=0.1,
            high=60,
        ),
    )


def _host(value: object, index: int) -> HostTarget:
    where = f"checks.network.hosts[{index}]"
    data = _mapping(value, where)
    _check_keys(data, {"address", "name", "port", "timeout_seconds"}, where)
    if "name" not in data or "address" not in data or "port" not in data:
        raise ConfigError(f"{where} needs name, address, and port")
    address = _text(data["address"], f"{where}.address")
    if (
        any(character.isspace() for character in address)
        or address.startswith("-")
        or len(address) > 253
    ):
        raise ConfigError(f"{where}.address is not a usable host")
    return HostTarget(
        name=_label(data["name"], f"{where}.name"),
        address=address,
        port=_integer(data["port"], f"{where}.port", low=1, high=65535),
        timeout_seconds=_number(
            data.get("timeout_seconds", 2), f"{where}.timeout_seconds", low=0.1, high=30
        ),
    )


def _alerts(value: object) -> AlertConfig:
    data = _mapping(value, "alerts") if value is not None else {}
    _check_keys(data, {"notify_on_resolve", "renotify_seconds"}, "alerts")
    return AlertConfig(
        renotify_seconds=_integer(
            data.get("renotify_seconds", 3600), "alerts.renotify_seconds", low=0, high=604800
        ),
        notify_on_resolve=_bool(data.get("notify_on_resolve", True), "alerts.notify_on_resolve"),
    )


def _digest(value: object) -> DigestConfig:
    data = _mapping(value, "digest") if value is not None else {}
    _check_keys(data, {"lookback_hours"}, "digest")
    return DigestConfig(
        lookback_hours=_integer(
            data.get("lookback_hours", 24), "digest.lookback_hours", low=1, high=720
        )
    )


def _ntfy(value: object, env: Mapping[str, str], base: Path) -> NtfyConfig:
    data = _mapping(value, "ntfy") if value is not None else {}
    _check_keys(
        data,
        {
            "enabled",
            "priority_alert",
            "priority_digest",
            "priority_resolve",
            "server",
            "tags",
            "timeout_seconds",
            "token",
            "token_file",
            "topic",
            "username",
        },
        "ntfy",
    )
    enabled = _enabled(data, False)
    server = _http_url(
        _text(data.get("server", "https://ntfy.homelab.example"), "ntfy.server"),
        "ntfy.server",
        allow_path=False,
    )
    topic = _text(data.get("topic", "homelab-status-example"), "ntfy.topic")
    if not _TOPIC.fullmatch(topic):
        raise ConfigError("ntfy.topic must be 1-64 characters of letters, digits, '_' or '-'")
    token = _blank(data.get("token", ""), "ntfy.token")
    token_file = _blank(data.get("token_file", ""), "ntfy.token_file")
    if token_file:
        file_path = _expand(token_file, base)
        if not file_path.is_file():
            raise ConfigError(f"ntfy token file not found: {file_path}")
        token = _secret(file_path.read_text(encoding="utf-8"), "ntfy token file")
    env_token = env.get("HOMELAB_STATUS_NTFY_TOKEN", "")
    if env_token.strip():
        token = _secret(env_token, "HOMELAB_STATUS_NTFY_TOKEN")
    if len(token) > 512:
        raise ConfigError("ntfy token is unexpectedly long")
    username = _blank(data.get("username", ""), "ntfy.username")
    env_user = env.get("HOMELAB_STATUS_NTFY_USERNAME", "")
    if env_user.strip():
        username = _secret(env_user, "HOMELAB_STATUS_NTFY_USERNAME")
    password = ""
    env_password = env.get("HOMELAB_STATUS_NTFY_PASSWORD", "")
    if env_password.strip():
        password = _secret(env_password, "HOMELAB_STATUS_NTFY_PASSWORD")
    if enabled and username and not password and not token:
        raise ConfigError("ntfy username is set; also set HOMELAB_STATUS_NTFY_PASSWORD or a token")
    tags = _tags(data.get("tags"))
    return NtfyConfig(
        enabled=enabled,
        server=server,
        topic=topic,
        token=token,
        username=username,
        password=password,
        priority_alert=_priority(data.get("priority_alert", "high"), "ntfy.priority_alert"),
        priority_resolve=_priority(
            data.get("priority_resolve", "default"), "ntfy.priority_resolve"
        ),
        priority_digest=_priority(data.get("priority_digest", "default"), "ntfy.priority_digest"),
        timeout_seconds=_number(
            data.get("timeout_seconds", 10), "ntfy.timeout_seconds", low=1, high=60
        ),
        tags_alert=tags["alert"],
        tags_resolve=tags["resolve"],
        tags_digest=tags["digest"],
    )


def _secret(value: object, where: str) -> str:
    text = _text(value, where).strip()
    if any(character.isspace() for character in text):
        raise ConfigError(f"{where} must be a single line")
    return text


def _blank(value: object, where: str) -> str:
    if value is None:
        return ""
    return _secret(value, where)


def _priority(value: object, where: str) -> str:
    name = _text(value, where)
    if name not in _PRIORITIES:
        allowed = ", ".join(sorted(_PRIORITIES))
        raise ConfigError(f"{where} must be one of: {allowed}")
    return name


def _tags(value: object) -> dict[str, list[str]]:
    default = {
        "alert": ["warning"],
        "resolve": ["white_check_mark"],
        "digest": ["newspaper"],
    }
    if value is None:
        return default
    data = _mapping(value, "ntfy.tags")
    _check_keys(data, set(default), "ntfy.tags")
    resolved = dict(default)
    for key in default:
        if key not in data:
            continue
        raw = data[key]
        if not isinstance(raw, list) or not raw:
            raise ConfigError(f"ntfy.tags.{key} must be a non-empty list")
        tags: list[str] = []
        for item in raw:
            tag = _text(item, f"ntfy.tags.{key}")
            if not _TAG.fullmatch(tag):
                raise ConfigError(f"ntfy.tags.{key} has an invalid tag")
            tags.append(tag)
        resolved[key] = tags
    return resolved


def _http_url(value: str, where: str, *, allow_path: bool) -> str:
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ConfigError(f"{where} must be an http(s) URL")
    if parsed.username or parsed.password:
        raise ConfigError(f"{where} must not include credentials")
    if parsed.fragment:
        raise ConfigError(f"{where} must not include a fragment")
    if not allow_path and parsed.path not in {"", "/"}:
        raise ConfigError(f"{where} must not include a path")
    if not allow_path and parsed.query:
        raise ConfigError(f"{where} must not include a query")
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    bad = sorted(set(query) & _SENSITIVE_QUERY)
    if bad:
        raise ConfigError(f"{where} query includes a secret-looking field: {', '.join(bad)}")
    return value


def _unique(names: list[str], where: str) -> None:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise ConfigError(f"duplicate name in {where}: {name}")
        seen.add(name)


def priority_value(name: str) -> int:
    return _PRIORITIES[name]


def env_or_os() -> Mapping[str, str]:
    return os.environ
