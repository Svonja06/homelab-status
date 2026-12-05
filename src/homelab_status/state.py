"""Open alerts and the previous CPU sample, so repeats and recoveries are visible."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from homelab_status.atomic import atomic_write
from homelab_status.models import CpuSample, Finding

SCHEMA = 1


class StateError(ValueError):
    """The alert state file is unreadable. It is not deleted automatically."""


@dataclass
class OpenAlert:
    key: str
    check: str
    severity: str
    summary: str
    details: str
    since: datetime
    last_notified: datetime | None


@dataclass
class AlertEvent:
    at: datetime
    event: str
    key: str
    check: str
    severity: str
    summary: str
    details: str
    notified: bool | None = None


@dataclass
class AlertState:
    open_alerts: dict[str, OpenAlert]
    cpu_sample: CpuSample | None


def empty_state() -> AlertState:
    return AlertState(open_alerts={}, cpu_sample=None)


def load_state(path: Path) -> AlertState:
    if not path.exists():
        return empty_state()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"alert state is unreadable: {path}") from exc
    if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
        raise StateError(f"alert state schema is unsupported: {path}")
    open_raw = loaded.get("open", {})
    if not isinstance(open_raw, dict):
        raise StateError(f"alert state is unreadable: {path}")
    open_alerts: dict[str, OpenAlert] = {}
    for key, value in open_raw.items():
        if not isinstance(value, dict):
            raise StateError(f"alert state is unreadable: {path}")
        open_alerts[str(key)] = OpenAlert(
            key=str(value.get("key", key)),
            check=str(value.get("check", "")),
            severity=str(value.get("severity", "warning")),
            summary=str(value.get("summary", "")),
            details=str(value.get("details", "")),
            since=_time(value.get("since"), path),
            last_notified=_optional_time(value.get("last_notified"), path),
        )
    sample = None
    raw_sample = loaded.get("cpu_sample")
    if isinstance(raw_sample, dict) and "total" in raw_sample and "idle" in raw_sample:
        sample = CpuSample(total=int(raw_sample["total"]), idle=int(raw_sample["idle"]))
    return AlertState(open_alerts=open_alerts, cpu_sample=sample)


def save_state(path: Path, state: AlertState) -> None:
    document = {
        "cpu_sample": None
        if state.cpu_sample is None
        else {"idle": state.cpu_sample.idle, "total": state.cpu_sample.total},
        "open": {key: _open_dict(alert) for key, alert in sorted(state.open_alerts.items())},
        "schema": SCHEMA,
    }
    atomic_write(path, json.dumps(document, indent=2, sort_keys=True) + "\n")


def reconcile(
    previous: dict[str, OpenAlert],
    findings: list[Finding],
    *,
    now: datetime,
    renotify_seconds: int,
) -> tuple[dict[str, OpenAlert], list[AlertEvent]]:
    """Compare this run's findings with the alerts already open.

    A condition that is still true does not notify again until
    ``renotify_seconds`` have passed. A condition that disappeared becomes a
    recovered event.
    """

    current = {finding.key: finding for finding in findings}
    opened: dict[str, OpenAlert] = {}
    events: list[AlertEvent] = []
    for key, finding in sorted(current.items()):
        old = previous.get(key)
        if old is None or old.last_notified is None:
            opened[key] = OpenAlert(
                key=key,
                check=finding.check,
                severity=finding.severity,
                summary=finding.summary,
                details=finding.details,
                since=old.since if old is not None else now,
                last_notified=now,
            )
            events.append(
                AlertEvent(
                    at=now,
                    event="firing",
                    key=key,
                    check=finding.check,
                    severity=finding.severity,
                    summary=finding.summary,
                    details=finding.details,
                )
            )
            continue
        elapsed = (now - old.last_notified).total_seconds()
        due = elapsed >= renotify_seconds
        opened[key] = OpenAlert(
            key=key,
            check=finding.check,
            severity=finding.severity,
            summary=finding.summary,
            details=finding.details,
            since=old.since,
            last_notified=now if due else old.last_notified,
        )
        if due:
            events.append(
                AlertEvent(
                    at=now,
                    event="renotify",
                    key=key,
                    check=finding.check,
                    severity=finding.severity,
                    summary=finding.summary,
                    details=finding.details,
                )
            )
    for key, old in sorted(previous.items()):
        if key in current:
            continue
        events.append(
            AlertEvent(
                at=now,
                event="resolved",
                key=key,
                check=old.check,
                severity=old.severity,
                summary=f"{old.summary} - recovered",
                details=old.details,
            )
        )
    return opened, events


def restore_notification(
    event: AlertEvent, opened: dict[str, OpenAlert], previous: dict[str, OpenAlert]
) -> None:
    """Keep the previous notification time when a send fails, so the next run retries."""

    current = opened.get(event.key)
    if current is None or event.event == "resolved":
        return
    old = previous.get(event.key)
    current.last_notified = None if old is None else old.last_notified


def event_dict(event: AlertEvent) -> dict[str, object]:
    return {
        "at": _iso(event.at),
        "check": event.check,
        "details": event.details,
        "event": event.event,
        "key": event.key,
        "notified": event.notified,
        "severity": event.severity,
        "summary": event.summary,
    }


def load_events(path: Path) -> tuple[list[dict[str, object]], int]:
    """Return parsed alert-log objects and how many lines were skipped."""

    if not path.exists():
        return [], 0
    events: list[dict[str, object]] = []
    skipped = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if not isinstance(item, dict) or "at" not in item:
            skipped += 1
            continue
        events.append(item)
    return events, skipped


def cleared_since(
    events: list[dict[str, object]], *, now: datetime, hours: int
) -> list[dict[str, object]]:
    cutoff = now - timedelta(hours=hours)
    cleared: list[dict[str, object]] = []
    for event in events:
        if event.get("event") != "resolved":
            continue
        try:
            at = datetime.fromisoformat(str(event.get("at")))
        except ValueError:
            continue
        if at.tzinfo is None or now.tzinfo is None:
            continue
        if at >= cutoff:
            cleared.append(event)
    return cleared


def _open_dict(alert: OpenAlert) -> dict[str, object]:
    return {
        "check": alert.check,
        "details": alert.details,
        "key": alert.key,
        "last_notified": None if alert.last_notified is None else _iso(alert.last_notified),
        "severity": alert.severity,
        "since": _iso(alert.since),
        "summary": alert.summary,
    }


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _time(value: object, path: Path) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise StateError(f"alert state is unreadable: {path}") from exc
    if parsed.tzinfo is None:
        raise StateError(f"alert state is unreadable: {path}")
    return parsed


def _optional_time(value: object, path: Path) -> datetime | None:
    if value in {None, ""}:
        return None
    return _time(value, path)
