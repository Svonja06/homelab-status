"""Morning digest built from the last snapshot and the alert log."""

from datetime import datetime

from homelab_status.render import (
    AGENT,
    alert_lines,
    check_lines,
    disk_health_lines,
    docker_health_lines,
    dumps,
)

SCHEMA = 1


def build_digest(
    *,
    host_label: str,
    generated_at: datetime,
    lookback_hours: int,
    snapshot: dict[str, object] | None,
    open_alerts: list[dict[str, object]],
    cleared: list[dict[str, object]],
    skipped: int,
) -> dict[str, object]:
    text = render_digest_text(
        host_label=host_label,
        generated_at=generated_at,
        lookback_hours=lookback_hours,
        snapshot=snapshot,
        open_alerts=open_alerts,
        cleared=cleared,
        skipped=skipped,
    )
    return {
        "agent": AGENT,
        "cleared": cleared,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "host_label": host_label,
        "kind": "digest",
        "lookback_hours": lookback_hours,
        "open_alerts": open_alerts,
        "schema": SCHEMA,
        "skipped_log_lines": skipped,
        "snapshot_generated_at": None if snapshot is None else snapshot.get("generated_at"),
        "text": text,
    }


def render_digest_text(
    *,
    host_label: str,
    generated_at: datetime,
    lookback_hours: int,
    snapshot: dict[str, object] | None,
    open_alerts: list[dict[str, object]],
    cleared: list[dict[str, object]],
    skipped: int,
) -> str:
    lines = [
        f"{host_label} daily digest",
        generated_at.strftime("%Y-%m-%d %H:%M %z"),
        "",
    ]
    if snapshot is None:
        lines.append("last health check: none")
    else:
        lines.append(f"last health check: {snapshot['generated_at']}")
        lines.extend(check_lines(snapshot))
        lines.append("")
        lines.extend(disk_health_lines(snapshot))
        lines.append("")
        lines.extend(docker_health_lines(snapshot))
    lines.append("")
    lines.extend(alert_lines(open_alerts))
    lines.append("")
    lines.append(f"cleared in the last {lookback_hours}h:")
    if not cleared:
        lines.append("none")
    else:
        for event in cleared:
            lines.append(f"{event['key']} at {event['at']}: {event['summary']}")
    if skipped:
        lines.append("")
        lines.append(f"unreadable alert log lines: {skipped}")
    return "\n".join(lines) + "\n"


def digest_bytes(document: dict[str, object]) -> str:
    return dumps(document)
