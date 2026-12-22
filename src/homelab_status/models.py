"""Measurements collected from one health run."""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Finding:
    """A condition that is currently past a threshold."""

    key: str
    check: str
    severity: str
    summary: str
    details: str


@dataclass
class CpuSample:
    total: int
    idle: int


@dataclass
class CpuInfo:
    cores: int | None = None
    load1: float | None = None
    load5: float | None = None
    load15: float | None = None
    usage_percent: float | None = None
    sample: CpuSample | None = None
    error: str | None = None


@dataclass
class MemoryInfo:
    total_bytes: int | None = None
    available_bytes: int | None = None
    available_percent: float | None = None
    error: str | None = None


@dataclass
class MountInfo:
    path: str
    total_bytes: int | None = None
    used_bytes: int | None = None
    free_bytes: int | None = None
    use_percent: float | None = None
    error: str | None = None
    # Change in free bytes per day. Negative means the disk is filling.
    free_bytes_per_day: float | None = None
    days_until_full: float | None = None
    # unknown, flat, filling, or freeing
    trend: str = "unknown"


@dataclass
class SmartDevice:
    """One drive, from `smartctl --json -H -A`, or an unavailable record."""

    device: str
    status: str
    model: str | None = None
    protocol: str | None = None
    reallocated_sectors: int | None = None
    pending_sectors: int | None = None
    percentage_used: int | None = None
    media_errors: int | None = None
    temperature_celsius: int | None = None
    error: str | None = None


@dataclass
class DiskInfo:
    mounts: list[MountInfo] = field(default_factory=list)
    devices: list[SmartDevice] = field(default_factory=list)
    smart_enabled: bool = False
    error: str | None = None


@dataclass
class TempZone:
    name: str
    kind: str
    celsius: float


@dataclass
class TemperatureInfo:
    zones: list[TempZone] = field(default_factory=list)
    error: str | None = None


@dataclass
class BatteryInfo:
    name: str
    percent: float | None
    status: str


@dataclass
class PowerInfo:
    on_ac: bool | None = None
    batteries: list[BatteryInfo] = field(default_factory=list)
    error: str | None = None


@dataclass
class ContainerInfo:
    name: str
    expect: str
    state: str | None = None
    health: str | None = None
    status: str = ""
    error: str | None = None
    restart_count: int | None = None
    restarting: bool = False


@dataclass
class DockerInfo:
    containers: list[ContainerInfo] = field(default_factory=list)
    error: str | None = None
    inspect_error: str | None = None


@dataclass
class EndpointInfo:
    name: str
    expect_status: int
    status: int | None = None
    latency_ms: int | None = None
    error: str | None = None


@dataclass
class HttpInfo:
    endpoints: list[EndpointInfo] = field(default_factory=list)
    error: str | None = None


@dataclass
class HostProbeInfo:
    name: str
    reachable: bool | None = None
    error: str | None = None


@dataclass
class NetworkInfo:
    ping_enabled: bool
    public_ip_enabled: bool
    tailscale_enabled: bool
    gateway_reachable: bool | None = None
    gateway: str | None = None
    gateway_error: str | None = None
    public_ip: str | None = None
    public_ip_error: str | None = None
    tailscale_ip: str | None = None
    tailscale_error: str | None = None
    hosts: list[HostProbeInfo] = field(default_factory=list)
    error: str | None = None


@dataclass
class Report:
    generated_at: datetime
    host_label: str
    uptime_seconds: int | None = None
    cpu: CpuInfo | None = None
    memory: MemoryInfo | None = None
    disk: DiskInfo | None = None
    temperature: TemperatureInfo | None = None
    power: PowerInfo | None = None
    docker: DockerInfo | None = None
    http: HttpInfo | None = None
    network: NetworkInfo | None = None
