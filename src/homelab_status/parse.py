"""Pure parsers for /proc, /sys, and docker output."""

import json
import re

from homelab_status.models import CpuSample

_HEALTH = re.compile(r"\((healthy|unhealthy|health: starting)\)")


def parse_uptime(text: str) -> int:
    return int(float(text.split()[0]))


def parse_loadavg(text: str) -> tuple[float, float, float]:
    parts = text.split()
    if len(parts) < 3:
        raise ValueError("loadavg is too short")
    return float(parts[0]), float(parts[1]), float(parts[2])


def parse_proc_stat(text: str) -> CpuSample:
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        numbers = [int(part) for part in line.split()[1:]]
        if len(numbers) < 4:
            raise ValueError("cpu line is too short")
        idle = numbers[3]
        if len(numbers) > 4:
            idle += numbers[4]
        return CpuSample(total=sum(numbers), idle=idle)
    raise ValueError("cpu line missing")


def usage_percent(previous: CpuSample | None, current: CpuSample) -> float | None:
    """Busy percent between two /proc/stat samples.

    The first sample has nothing to compare with, and a counter reset (a
    smaller total) is reported as unknown rather than a huge spike.
    """

    if previous is None:
        return None
    total = current.total - previous.total
    idle = current.idle - previous.idle
    if total <= 0 or idle < 0 or idle > total:
        return None
    return (1 - idle / total) * 100


def parse_meminfo(text: str) -> tuple[int, int]:
    """Return ``(total_bytes, available_bytes)`` from /proc/meminfo."""

    values: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        number = rest.strip().split()
        if not number:
            continue
        values[key] = int(number[0])
    if "MemTotal" not in values:
        raise ValueError("MemTotal missing")
    if "MemAvailable" in values:
        available = values["MemAvailable"]
    elif "MemFree" in values:
        available = values["MemFree"]
    else:
        raise ValueError("MemAvailable missing")
    return values["MemTotal"] * 1024, available * 1024


def parse_millidegree(text: str) -> float:
    return int(text.strip()) / 1000


def parse_default_gateway(text: str) -> str | None:
    """Return the IPv4 default gateway from /proc/net/route, if there is one."""

    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0] == "Iface":
            continue
        destination, gateway, flags = parts[1], parts[2], parts[3]
        if destination != "00000000":
            continue
        try:
            flag_bits = int(flags, 16)
        except ValueError:
            continue
        if flag_bits & 0x2 == 0:
            continue
        try:
            address = _hex_le_ipv4(gateway)
        except ValueError:
            continue
        if address == "0.0.0.0":
            continue
        return address
    return None


def _hex_le_ipv4(value: str) -> str:
    raw = bytes.fromhex(value)
    if len(raw) != 4:
        raise ValueError("gateway is not an IPv4 address")
    return ".".join(str(byte) for byte in reversed(raw))


def parse_docker_health(status: str) -> str | None:
    match = _HEALTH.search(status)
    if match is None:
        return None
    value = match.group(1)
    if value == "health: starting":
        return "starting"
    return value


def parse_docker_ps(text: str) -> list[dict[str, object]]:
    containers: list[dict[str, object]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"docker output line {line_no} is not JSON") from exc
        if not isinstance(item, dict):
            raise ValueError(f"docker output line {line_no} is not an object")
        containers.append(item)
    return containers


def docker_name(item: dict[str, object]) -> str:
    raw = item.get("Names", item.get("Name", ""))
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    name = str(raw).strip()
    if name.startswith("/"):
        name = name[1:]
    return name
