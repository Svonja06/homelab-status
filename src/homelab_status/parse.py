"""Pure parsers for /proc, /sys, and docker output."""

import json
import re

from homelab_status.models import CpuSample, SmartDevice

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


def parse_docker_inspect(text: str) -> list[dict[str, object]]:
    """Parse `docker inspect --format '{{json .}}'` output.

    Each container is one JSON object, usually one per line. A JSON array is
    also accepted. A body that is not JSON raises ValueError.
    """

    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError("docker inspect output is not JSON") from exc
        if not isinstance(payload, list):
            raise ValueError("docker inspect output is not a list")
        rows: list[dict[str, object]] = []
        for index, item in enumerate(payload, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"docker inspect item {index} is not an object")
            rows.append(item)
        return rows
    rows = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"docker inspect line {line_no} is not JSON") from exc
        if not isinstance(item, dict):
            raise ValueError(f"docker inspect line {line_no} is not an object")
        rows.append(item)
    return rows


def inspect_state(item: dict[str, object]) -> str | None:
    state = item.get("State")
    if not isinstance(state, dict):
        return None
    status = state.get("Status")
    if isinstance(status, str) and status.strip():
        return status.strip()
    return None


def inspect_health(item: dict[str, object]) -> str | None:
    state = item.get("State")
    if not isinstance(state, dict):
        return None
    health = state.get("Health")
    if not isinstance(health, dict):
        return None
    status = health.get("Status")
    if not isinstance(status, str) or not status.strip():
        return None
    value = status.strip().lower()
    if value == "none":
        return None
    return value


def inspect_restart_count(item: dict[str, object]) -> int | None:
    return _whole(item.get("RestartCount"))


def inspect_restarting(item: dict[str, object]) -> bool:
    state = item.get("State")
    if not isinstance(state, dict):
        return False
    return state.get("Restarting") is True


_DEVICE_PATH = re.compile(r"^/dev/[A-Za-z0-9._/-]{1,120}$")
_REALLOCATED_NAMES = {"Reallocated_Sector_Ct", "Reallocated_Sector_Count"}
_PENDING_NAMES = {"Current_Pending_Sector"}
_TEMP_NAMES = {"Temperature_Celsius", "Temperature_Internal", "Airflow_Temperature_Cel"}


def is_device_path(value: str) -> bool:
    return bool(_DEVICE_PATH.fullmatch(value)) and ".." not in value.split("/")


def parse_smartctl_scan(text: str) -> list[str]:
    """Device names from `smartctl --scan --json`."""

    payload = _json_object(text, "smartctl scan")
    devices = payload.get("devices", [])
    if devices is None:
        return []
    if not isinstance(devices, list):
        raise ValueError("smartctl scan device list is not a list")
    names: list[str] = []
    for item in devices:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str) and is_device_path(name) and name not in names:
            names.append(name)
    return names


def parse_smartctl(text: str, device: str) -> SmartDevice:
    """Parse `smartctl --json -H -A` output for one device.

    A body that is not JSON raises ValueError. A JSON body with no overall
    health result is an unavailable device, which the caller records.
    """

    payload = _json_object(text, "smartctl")
    model = _optional_text(payload.get("model_name"))
    protocol = _protocol(payload)
    status_block = payload.get("smart_status")
    passed = status_block.get("passed") if isinstance(status_block, dict) else None
    if passed is not True and passed is not False:
        return SmartDevice(
            device=device,
            status="unavailable",
            model=model,
            protocol=protocol,
            error=_smart_message(payload) or "SMART status missing",
        )
    return SmartDevice(
        device=device,
        status="failed" if passed is False else "passed",
        model=model,
        protocol=protocol,
        reallocated_sectors=_attr_raw(_ata_table(payload), {5}, _REALLOCATED_NAMES),
        pending_sectors=_attr_raw(_ata_table(payload), {197}, _PENDING_NAMES),
        percentage_used=_nvme_int(payload, "percentage_used"),
        media_errors=_nvme_int(payload, "media_errors"),
        temperature_celsius=_temperature(payload),
    )


def _json_object(text: str, where: str) -> dict[str, object]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{where} output is not JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{where} output is not an object")
    return payload


def _protocol(payload: dict[str, object]) -> str | None:
    device = payload.get("device")
    if not isinstance(device, dict):
        return None
    protocol = device.get("protocol")
    if isinstance(protocol, str) and protocol.strip():
        return protocol.strip()
    return None


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _smart_message(payload: dict[str, object]) -> str | None:
    smartctl = payload.get("smartctl")
    if not isinstance(smartctl, dict):
        return None
    messages = smartctl.get("messages")
    if not isinstance(messages, list):
        return None
    parts: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        text = item.get("string")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    if not parts:
        return None
    return "; ".join(parts)


def _ata_table(payload: dict[str, object]) -> list[dict[str, object]]:
    block = payload.get("ata_smart_attributes")
    if not isinstance(block, dict):
        return []
    table = block.get("table")
    if not isinstance(table, list):
        return []
    return [row for row in table if isinstance(row, dict)]


def _attr_raw(table: list[dict[str, object]], ids: set[int], names: set[str]) -> int | None:
    for row in table:
        ident = row.get("id")
        name = row.get("name")
        if ident not in ids and name not in names:
            continue
        raw = row.get("raw")
        if isinstance(raw, dict):
            return _whole(raw.get("value"))
        return _whole(raw)
    return None


def _nvme_log(payload: dict[str, object]) -> dict[str, object]:
    log = payload.get("nvme_smart_health_information_log")
    if isinstance(log, dict):
        return log
    return {}


def _nvme_int(payload: dict[str, object], key: str) -> int | None:
    return _whole(_nvme_log(payload).get(key))


def _temperature(payload: dict[str, object]) -> int | None:
    block = payload.get("temperature")
    if isinstance(block, dict):
        current = _whole(block.get("current"))
        if current is not None:
            return current
    raw = _attr_raw(_ata_table(payload), {194, 190}, _TEMP_NAMES)
    if raw is not None:
        # Some drives pack min/max into the high bytes. The low byte is Celsius.
        if raw > 200:
            return raw & 0xFF
        return raw
    nvme = _whole(_nvme_log(payload).get("temperature"))
    if nvme is None:
        return None
    # Older smartctl builds report the NVMe log temperature in Kelvin.
    if nvme >= 200:
        return int(round(nvme - 273.15))
    return nvme


def _whole(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def docker_name(item: dict[str, object]) -> str:
    raw = item.get("Names", item.get("Name", ""))
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    name = str(raw).strip()
    if name.startswith("/"):
        name = name[1:]
    return name
