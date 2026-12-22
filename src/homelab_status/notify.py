"""Publish alert and digest messages to an ntfy server.

The token is sent as a header or basic-auth secret. It is not written into the
JSON body, the status files, or error text.
"""

import base64
import json

from homelab_status.config import Config, NtfyConfig, priority_value
from homelab_status.docker_health import docker_alert_summary
from homelab_status.models import DockerInfo
from homelab_status.render import AGENT
from homelab_status.sources import Sources
from homelab_status.state import AlertEvent, OpenAlert, restore_notification
from homelab_status.util import clip, redact


class NotifyError(Exception):
    """ntfy did not accept the message."""


def publish(
    config: NtfyConfig,
    sources: Sources,
    *,
    title: str,
    message: str,
    priority: str,
    tags: list[str],
) -> None:
    payload = {
        "message": message[:3500],
        "priority": priority_value(priority),
        "tags": tags,
        "title": title[:200],
        "topic": config.topic,
    }
    headers = {
        "Content-Type": "application/json",
        "User-Agent": AGENT,
    }
    if config.token:
        headers["Authorization"] = f"Bearer {config.token}"
    elif config.username and config.password:
        raw = f"{config.username}:{config.password}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
    response = sources.http_request(
        config.server.rstrip("/") + "/",
        config.timeout_seconds,
        method="POST",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        follow_redirects=False,
    )
    if response.error or response.status != 200:
        detail = response.error or f"HTTP {response.status}"
        raise NotifyError(redact(clip(detail), [config.token, config.password, config.username]))


def deliver(
    config: Config,
    sources: Sources,
    events: list[AlertEvent],
    opened: dict[str, OpenAlert],
    previous: dict[str, OpenAlert],
    docker: DockerInfo | None = None,
) -> list[str]:
    """Send one ntfy message per transition. Failures are returned, not raised."""

    failures: list[str] = []
    summary = docker_alert_summary(docker) if docker is not None else None
    for event in events:
        if not config.ntfy.enabled:
            event.notified = False
            continue
        if event.event == "resolved" and not config.alerts.notify_on_resolve:
            event.notified = False
            continue
        if event.event == "resolved":
            priority = config.ntfy.priority_resolve
            tags = config.ntfy.tags_resolve
        else:
            priority = config.ntfy.priority_alert
            tags = config.ntfy.tags_alert
        extra = summary if event.check == "docker" else None
        try:
            publish(
                config.ntfy,
                sources,
                title=f"{config.host_label}: {event.summary}",
                message=alert_message(event, docker_summary=extra),
                priority=priority,
                tags=tags,
            )
        except NotifyError as exc:
            event.notified = False
            failures.append(f"{event.key}: {exc}")
            restore_notification(event, opened, previous)
        else:
            event.notified = True
    return failures


def publish_digest(config: Config, sources: Sources, text: str, *, open_count: int) -> None:
    # An unhealthy morning is louder than a quiet one.
    priority = config.ntfy.priority_alert if open_count else config.ntfy.priority_digest
    publish(
        config.ntfy,
        sources,
        title=f"{config.host_label} daily digest",
        message=text,
        priority=priority,
        tags=config.ntfy.tags_digest,
    )


def alert_message(event: AlertEvent, *, docker_summary: str | None = None) -> str:
    prefix = "still alerting\n" if event.event == "renotify" else ""
    body = f"{prefix}{event.details}\n{event.key}"
    if docker_summary:
        body = f"{body}\n{docker_summary}"
    return body
