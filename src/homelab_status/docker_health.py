"""Docker container selection, inspect overlay, restart findings, and summaries.

Listing uses `docker ps -a`. Restart counts, the restarting flag, and health
come from one batched `docker inspect`. A missing binary, a permission error,
or a failed inspect never raises: the caller records a clean error or leaves
`restart_count` unset.
"""

import fnmatch
from dataclasses import dataclass

from homelab_status.config import DockerCheck
from homelab_status.models import ContainerInfo, DockerInfo, Finding
from homelab_status.parse import (
    docker_name,
    inspect_health,
    inspect_restart_count,
    inspect_restarting,
    inspect_state,
    parse_docker_health,
    parse_docker_inspect,
    parse_docker_ps,
)
from homelab_status.sources import CommandResult, Sources
from homelab_status.util import clip

PS_ARGS = ["docker", "ps", "-a", "--format", "{{json .}}"]
INSPECT_PREFIX = ["docker", "inspect", "--format", "{{json .}}"]
SUMMARY_LIMIT = 8


@dataclass(frozen=True)
class InspectInfo:
    name: str
    state: str | None
    health: str | None
    restart_count: int | None
    restarting: bool
    has_healthcheck: bool


def collect_docker(check: DockerCheck, sources: Sources) -> DockerInfo:
    """List containers and overlay inspect fields. Failures stay on the result."""

    timeout = check.timeout_seconds
    listed = sources.run(list(PS_ARGS), timeout=timeout)
    failure = _command_failure(listed, missing="docker is not installed")
    if failure:
        return DockerInfo(error=failure)
    try:
        rows = parse_docker_ps(listed.stdout)
    except ValueError as exc:
        return DockerInfo(error=clip(exc))

    by_name: dict[str, dict[str, object]] = {}
    for row in rows:
        name = docker_name(row)
        if name and name not in by_name:
            by_name[name] = row

    wanted = _wanted(check, by_name)
    inspect_names = [name for name, _expect, row in wanted if row is not None]
    inspected, inspect_error = _inspect(inspect_names, sources, timeout)

    containers: list[ContainerInfo] = []
    for name, expect, row in wanted:
        if row is None:
            containers.append(ContainerInfo(name=name, expect=expect, error="container not found"))
            continue
        containers.append(_container(name, expect, row, inspected.get(name), check))
    return DockerInfo(containers=containers, inspect_error=inspect_error)


def ignored(name: str, patterns: list[str]) -> bool:
    """True when ``name`` matches an exact ignore entry or an fnmatch glob."""

    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def restart_findings(container: ContainerInfo, check: DockerCheck) -> list[Finding]:
    count = container.restart_count
    if count is None:
        return []
    critical = check.restart_count_critical
    warn = check.restart_count_warn
    if critical > 0 and count >= critical:
        severity = "critical"
        threshold = critical
    elif warn > 0 and count >= warn:
        severity = "warning"
        threshold = warn
    else:
        return []
    return [
        Finding(
            key=f"docker:{container.name}:restarts",
            check="docker",
            severity=severity,
            summary=f"{container.name} restarted {count} times",
            details=f"threshold {threshold}",
        )
    ]


def docker_alert_summary(info: DockerInfo | None) -> str:
    """Short scan of unhealthy, restarting, and high-restart containers.

    Names, states, and counts only. Inspect JSON, environment, and command
    output stay out of the text so an ntfy body cannot pick up a secret.
    """

    if info is None:
        return "docker: off"
    if info.error:
        return f"docker: {info.error}"
    notes: list[str] = []
    for container in info.containers:
        note = _alert_note(container)
        if note:
            notes.append(note)
    if info.inspect_error:
        notes.append("inspect unavailable")
    if not notes:
        return "docker: ok"
    shown = notes[:SUMMARY_LIMIT]
    extra = len(notes) - len(shown)
    text = "docker: " + "; ".join(shown)
    if extra:
        text += f"; +{extra} more"
    return text


def _wanted(
    check: DockerCheck, by_name: dict[str, dict[str, object]]
) -> list[tuple[str, str, dict[str, object] | None]]:
    overrides = {item.name: item.expect for item in check.containers}
    selected: list[tuple[str, str, dict[str, object] | None]] = []
    seen: set[str] = set()

    if check.discover_all:
        for name, row in by_name.items():
            if ignored(name, check.ignore):
                continue
            expect = overrides.get(name) or _default_expect(row)
            selected.append((name, expect, row))
            seen.add(name)

    for item in check.containers:
        if item.name in seen or ignored(item.name, check.ignore):
            continue
        selected.append((item.name, item.expect, by_name.get(item.name)))
        seen.add(item.name)
    return selected


def _default_expect(row: dict[str, object]) -> str:
    status = str(row.get("Status") or "")
    if parse_docker_health(status) is not None:
        return "healthy"
    return "running"


def _inspect(
    names: list[str], sources: Sources, timeout: float
) -> tuple[dict[str, InspectInfo], str | None]:
    safe = [name for name in names if name and not name.startswith("-")]
    if not safe:
        return {}, None
    result = sources.run([*INSPECT_PREFIX, *safe], timeout=timeout)
    failure = _command_failure(result, missing="docker is not installed")
    if failure:
        return {}, failure
    try:
        rows = parse_docker_inspect(result.stdout)
    except ValueError as exc:
        return {}, clip(exc)
    parsed: dict[str, InspectInfo] = {}
    for row in rows:
        name = docker_name(row)
        if not name or name in parsed:
            continue
        health = inspect_health(row)
        parsed[name] = InspectInfo(
            name=name,
            state=inspect_state(row),
            health=health,
            restart_count=inspect_restart_count(row),
            restarting=inspect_restarting(row),
            has_healthcheck=_has_healthcheck(row),
        )
    return parsed, None


def _container(
    name: str,
    expect: str,
    row: dict[str, object],
    inspected: InspectInfo | None,
    check: DockerCheck,
) -> ContainerInfo:
    status = str(row.get("Status") or "")
    state = str(row.get("State") or "") or None
    health = parse_docker_health(status)
    restart_count = None
    restarting = state == "restarting"
    resolved_expect = expect
    if inspected is not None:
        if inspected.state:
            state = inspected.state
        if inspected.has_healthcheck:
            health = inspected.health
        restart_count = inspected.restart_count
        restarting = inspected.restarting or state == "restarting"
        explicit = {item.name for item in check.containers}
        if check.discover_all and name not in explicit:
            resolved_expect = "healthy" if inspected.has_healthcheck else "running"
    return ContainerInfo(
        name=name,
        expect=resolved_expect,
        state=state,
        health=health,
        status=status,
        restart_count=restart_count,
        restarting=restarting,
    )


def _has_healthcheck(row: dict[str, object]) -> bool:
    state = row.get("State")
    if not isinstance(state, dict):
        return False
    health = state.get("Health")
    if not isinstance(health, dict):
        return False
    status = health.get("Status")
    return isinstance(status, str) and bool(status.strip()) and status.strip().lower() != "none"


def _command_failure(result: CommandResult, *, missing: str) -> str | None:
    if result.error == "not found":
        return missing
    if result.error:
        return clip(result.error)
    if result.returncode != 0:
        return clip(result.stderr or f"exit {result.returncode}")
    return None


def _alert_note(container: ContainerInfo) -> str | None:
    if container.error:
        return f"{container.name} {container.error}"
    if container.restarting or container.state == "restarting":
        return f"{container.name} restarting"
    if container.state and container.state != "running":
        return f"{container.name} {container.state}"
    if container.health in {"unhealthy", "starting"}:
        return f"{container.name} {container.health}"
    if container.restart_count is not None and container.restart_count > 0:
        return f"{container.name} restarted {container.restart_count} times"
    return None
