"""Rolling free-space history and a days-until-full estimate.

The rate is the change in free bytes from the oldest sample still in the
window to the newest, divided by the elapsed days. Free space that is flat
or growing has no estimate. A window shorter than one hour has no estimate
either. The history file is replaced atomically and drops samples older than
the configured number of days.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from homelab_status.atomic import atomic_write
from homelab_status.models import DiskInfo

HISTORY_NAME = "disk-history.json"
SCHEMA = 1
MIN_SPAN = timedelta(hours=1)


@dataclass
class FreeSample:
    at: datetime
    free_bytes: int


@dataclass
class DiskHistory:
    mounts: dict[str, list[FreeSample]] = field(default_factory=dict)


def empty_history() -> DiskHistory:
    return DiskHistory()


def load_history(path: Path) -> DiskHistory:
    """Read history. A missing or unreadable file is an empty history."""

    if not path.is_file():
        return empty_history()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_history()
    if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
        return empty_history()
    raw_mounts = loaded.get("mounts")
    if not isinstance(raw_mounts, dict):
        return empty_history()
    mounts: dict[str, list[FreeSample]] = {}
    for path_key, samples in raw_mounts.items():
        if not isinstance(path_key, str) or not isinstance(samples, list):
            continue
        parsed = [sample for sample in (_sample(item) for item in samples) if sample is not None]
        parsed.sort(key=lambda sample: sample.at)
        if parsed:
            mounts[path_key] = parsed
    return DiskHistory(mounts=mounts)


def save_history(path: Path, history: DiskHistory) -> None:
    document = {
        "mounts": {
            mount: [
                {"at": sample.at.isoformat(timespec="seconds"), "free_bytes": sample.free_bytes}
                for sample in samples
            ]
            for mount, samples in sorted(history.mounts.items())
        },
        "schema": SCHEMA,
    }
    atomic_write(path, json.dumps(document, indent=2, sort_keys=True) + "\n")


def apply_disk_trends(
    disk: DiskInfo | None,
    history: DiskHistory,
    *,
    now: datetime,
    history_days: int,
    record: bool,
) -> DiskHistory:
    """Fill trend fields on ``disk`` and return the history to persist.

    ``record`` false returns the history that was passed in, so a dry run
    still estimates from the current reading without keeping it.
    """

    if disk is None:
        return history
    stamp = now.replace(microsecond=0)
    cutoff = stamp - timedelta(days=history_days)
    by_path = {mount.path: mount for mount in disk.mounts}
    successful: dict[str, int] = {}
    for mount in disk.mounts:
        if mount.error or mount.free_bytes is None:
            mount.free_bytes_per_day = None
            mount.days_until_full = None
            mount.trend = "unknown"
            continue
        successful[mount.path] = mount.free_bytes

    projected: dict[str, list[FreeSample]] = {}
    for path, mount in by_path.items():
        window = _prune(history.mounts.get(path, []), cutoff, stamp)
        if path in successful:
            window = _replace(window, stamp, successful[path])
            per_day, days, trend = _rate(window)
            mount.free_bytes_per_day = per_day
            mount.days_until_full = days
            mount.trend = trend
        projected[path] = window

    if not record:
        return history
    saved: dict[str, list[FreeSample]] = {}
    for path in by_path:
        if path in successful:
            if projected[path]:
                saved[path] = projected[path]
            continue
        kept = _prune(history.mounts.get(path, []), cutoff, stamp)
        if kept:
            saved[path] = kept
    return DiskHistory(mounts=saved)


def _sample(item: object) -> FreeSample | None:
    if not isinstance(item, dict):
        return None
    raw_at = item.get("at")
    raw_free = item.get("free_bytes")
    if not isinstance(raw_at, str) or isinstance(raw_free, bool) or not isinstance(raw_free, int):
        return None
    if raw_free < 0:
        return None
    try:
        at = datetime.fromisoformat(raw_at)
    except ValueError:
        return None
    if at.tzinfo is None:
        return None
    return FreeSample(at=at.replace(microsecond=0), free_bytes=raw_free)


def _prune(samples: list[FreeSample], cutoff: datetime, now: datetime) -> list[FreeSample]:
    return [sample for sample in samples if cutoff <= sample.at <= now]


def _replace(samples: list[FreeSample], stamp: datetime, free_bytes: int) -> list[FreeSample]:
    kept = [sample for sample in samples if sample.at != stamp]
    kept.append(FreeSample(stamp, free_bytes))
    kept.sort(key=lambda sample: sample.at)
    return kept


def _rate(samples: list[FreeSample]) -> tuple[float | None, float | None, str]:
    if len(samples) < 2:
        return None, None, "unknown"
    oldest, newest = samples[0], samples[-1]
    elapsed = newest.at - oldest.at
    if elapsed < MIN_SPAN:
        return None, None, "unknown"
    days = elapsed.total_seconds() / 86400
    per_day = (newest.free_bytes - oldest.free_bytes) / days
    # Less than one byte per day is flat. The sign test would otherwise
    # invent a huge days-until-full from a one-byte wobble.
    if abs(per_day) < 1:
        return per_day, None, "flat"
    if per_day > 0:
        return per_day, None, "freeing"
    if newest.free_bytes == 0:
        return per_day, 0.0, "filling"
    return per_day, newest.free_bytes / -per_day, "filling"
