"""Command line: health, digest, status, and check."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from homelab_status import __version__
from homelab_status.atomic import append_jsonl, atomic_write, exclusive_lock
from homelab_status.collect import collect
from homelab_status.config import Config, ConfigError, describe, load_config
from homelab_status.digest import build_digest
from homelab_status.disk_trend import HISTORY_NAME, apply_disk_trends, load_history, save_history
from homelab_status.evaluate import evaluate
from homelab_status.notify import NotifyError, deliver, publish_digest
from homelab_status.render import (
    dumps,
    render_markdown,
    render_summary,
    render_text,
    report_document,
)
from homelab_status.sources import HostSources, Sources
from homelab_status.state import (
    SCHEMA,
    AlertState,
    StateError,
    cleared_since,
    empty_state,
    event_dict,
    load_events,
    load_state,
    reconcile,
    save_state,
)

EPILOG = """
examples:
  homelab-status check --config config.example.yaml
  homelab-status health --format text
  homelab-status status --format json
  homelab-status digest --format text

Alerts leave the process successful so a systemd timer is not marked failed.
ntfy publish errors exit 1. A bad config exits 2.
"""


def main(
    argv: Sequence[str] | None = None,
    *,
    sources: Sources | None = None,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2
    try:
        return _dispatch(
            args,
            sources=sources or HostSources(),
            now=now,
            env=os.environ if env is None else env,
        )
    except ConfigError as exc:
        print(f"homelab-status: {exc}", file=sys.stderr)
        return 2
    except (StateError, NotifyError) as exc:
        print(f"homelab-status: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - the timer should see a message, not a traceback
        if getattr(args, "debug", False):
            raise
        print(f"homelab-status: {exc}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="homelab-status",
        description="Host health checks, threshold alerts, and a daily ntfy digest.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    parser.add_argument("--version", action="version", version=f"homelab-status {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    health = commands.add_parser("health", help="collect checks, record state, and send alerts")
    _common(health, formats=("text", "json", "summary"), default="text")
    digest = commands.add_parser("digest", help="write and send the daily digest")
    _common(digest, formats=("text", "json", "summary"), default="text")

    status = commands.add_parser("status", help="print the latest snapshot")
    _config_args(status)
    status.add_argument("--format", choices=("text", "json"), default="text")
    status.add_argument("--state-dir", help="override the output directory")
    status.add_argument(
        "--debug", action="store_true", help="show a traceback on unexpected errors"
    )

    check = commands.add_parser("check", help="validate the config and print what is enabled")
    _config_args(check)
    check.add_argument("--debug", action="store_true", help="show a traceback on unexpected errors")
    return parser


def _common(command: argparse.ArgumentParser, *, formats: tuple[str, ...], default: str) -> None:
    _config_args(command)
    command.add_argument("--format", choices=formats, default=default)
    command.add_argument("--state-dir", help="override the output directory")
    command.add_argument("--no-notify", action="store_true", help="do not contact ntfy")
    command.add_argument(
        "--no-write",
        action="store_true",
        help="print only; do not write state or send notifications",
    )
    command.add_argument(
        "--debug", action="store_true", help="show a traceback on unexpected errors"
    )


def _config_args(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--config",
        help="config file (default: ~/.config/homelab-status/config.yaml or HOMELAB_STATUS_CONFIG)",
    )


def _dispatch(
    args: argparse.Namespace, *, sources: Sources, now: datetime | None, env: Mapping[str, str]
) -> int:
    if args.command == "check":
        return _check(args, env)
    if args.command == "status":
        return _status(args, env)
    if args.command == "health":
        return _health(args, sources, now, env)
    if args.command == "digest":
        return _digest(args, sources, now, env)
    raise ConfigError(f"unknown command {args.command}")


def _check(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    print(describe(_load(args, env)), end="")
    return 0


def _status(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    config = _load(args, env)
    path = config.output.directory / "status.json"
    if not path.is_file():
        print("homelab-status: no status snapshot yet", file=sys.stderr)
        return 1
    document = _read_json(path, "status snapshot")
    _print_status(args.format, document)
    return 0


def _health(
    args: argparse.Namespace, sources: Sources, now: datetime | None, env: Mapping[str, str]
) -> int:
    config = _load(args, env)
    moment = _now(config, now)
    if args.no_write:
        previous = _load_if_present(config)
        history = load_history(config.output.directory / HISTORY_NAME)
        report = collect(config, sources, now=moment, cpu_sample=previous.cpu_sample)
        apply_disk_trends(
            report.disk,
            history,
            now=moment,
            history_days=config.disk.trend.history_days,
            record=False,
        )
        findings = evaluate(report, config)
        _print_status(args.format, report_document(report, findings))
        return 0

    directory = config.output.directory
    with exclusive_lock(directory):
        previous = load_state(directory / "alert-state.json")
        history = load_history(directory / HISTORY_NAME)
        report = collect(config, sources, now=moment, cpu_sample=previous.cpu_sample)
        updated_history = apply_disk_trends(
            report.disk,
            history,
            now=moment,
            history_days=config.disk.trend.history_days,
            record=True,
        )
        findings = evaluate(report, config)
        opened, events = reconcile(
            previous.open_alerts,
            findings,
            now=moment,
            renotify_seconds=config.alerts.renotify_seconds,
        )
        failures: list[str] = []
        if args.no_notify:
            for event in events:
                event.notified = False
        else:
            failures = deliver(
                config, sources, events, opened, previous.open_alerts, docker=report.docker
            )
        sample = previous.cpu_sample
        if report.cpu is not None and report.cpu.sample is not None:
            sample = report.cpu.sample
        save_state(
            directory / "alert-state.json", AlertState(open_alerts=opened, cpu_sample=sample)
        )
        since = {key: alert.since.isoformat(timespec="seconds") for key, alert in opened.items()}
        document = report_document(report, findings, since=since)
        atomic_write(directory / "status.json", dumps(document))
        atomic_write(
            directory / "status.md", render_markdown(config.host_label, render_text(document))
        )
        if config.disk.enabled:
            save_history(directory / HISTORY_NAME, updated_history)
        if events:
            payload = "".join(
                json.dumps(event_dict(event), sort_keys=True) + "\n" for event in events
            )
            append_jsonl(directory / "alerts.jsonl", payload)
        _print_status(args.format, document)
        if failures:
            raise NotifyError("; ".join(failures))
    return 0


def _digest(
    args: argparse.Namespace, sources: Sources, now: datetime | None, env: Mapping[str, str]
) -> int:
    config = _load(args, env)
    moment = _now(config, now)
    directory = config.output.directory
    if args.no_write:
        snapshot, state, events, skipped = _digest_inputs(directory)
        document = _digest_document(config, moment, snapshot, state, events, skipped)
        _print_digest(args.format, document)
        return 0

    with exclusive_lock(directory):
        snapshot, state, events, skipped = _digest_inputs(directory)
        document = _digest_document(config, moment, snapshot, state, events, skipped)
        atomic_write(directory / "digest.json", dumps(document))
        title = f"{config.host_label} daily digest"
        atomic_write(directory / "digest.md", render_markdown(title, str(document["text"])))
        _print_digest(args.format, document)
        if config.ntfy.enabled and not args.no_notify:
            publish_digest(
                config,
                sources,
                str(document["text"]),
                open_count=len(state.open_alerts),
            )
    return 0


def _digest_document(config, moment, snapshot, state, events, skipped):
    return build_digest(
        host_label=config.host_label,
        generated_at=moment,
        lookback_hours=config.digest.lookback_hours,
        snapshot=snapshot,
        open_alerts=_open_rows(state),
        cleared=cleared_since(events, now=moment, hours=config.digest.lookback_hours),
        skipped=skipped,
    )


def _digest_inputs(directory: Path):
    snapshot = None
    status_path = directory / "status.json"
    if status_path.exists():
        snapshot = _read_json(status_path, "status snapshot")
    state = (
        load_state(directory / "alert-state.json")
        if (directory / "alert-state.json").exists()
        else empty_state()
    )
    events, skipped = load_events(directory / "alerts.jsonl")
    return snapshot, state, events, skipped


def _load_if_present(config: Config) -> AlertState:
    path = config.output.directory / "alert-state.json"
    if not path.exists():
        return empty_state()
    return load_state(path)


def _open_rows(state: AlertState) -> list[dict[str, object]]:
    rows = [
        {
            "details": alert.details,
            "key": alert.key,
            "severity": alert.severity,
            "since": alert.since.isoformat(timespec="seconds"),
            "summary": alert.summary,
        }
        for alert in state.open_alerts.values()
    ]
    return sorted(rows, key=lambda row: str(row["key"]))


def _print_status(fmt: str, document: dict[str, object]) -> None:
    if fmt == "json":
        print(dumps(document), end="")
    elif fmt == "summary":
        print(render_summary(document), end="")
    else:
        print(render_text(document), end="")


def _print_digest(fmt: str, document: dict[str, object]) -> None:
    if fmt == "json":
        print(dumps(document), end="")
    elif fmt == "summary":
        print(f"{document['host_label']} digest, open {len(document['open_alerts'])}", end="\n")
    else:
        print(document["text"], end="")


def _load(args: argparse.Namespace, env: Mapping[str, str]) -> Config:
    raw = args.config or env.get("HOMELAB_STATUS_CONFIG") or ""
    if raw:
        path = Path(raw).expanduser()
    else:
        path = Path.home() / ".config" / "homelab-status" / "config.yaml"
    config = load_config(path, env)
    state_dir = getattr(args, "state_dir", None)
    if state_dir:
        config.output.directory = Path(state_dir).expanduser()
    return config


def _now(config: Config, now: datetime | None) -> datetime:
    if now is not None:
        if now.tzinfo is None:
            raise ConfigError("the clock must be timezone-aware")
        return now
    return datetime.now(ZoneInfo(config.timezone))


def _read_json(path: Path, label: str) -> dict[str, object]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"{label} is unreadable: {path}") from exc
    if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
        raise StateError(f"{label} schema is unsupported: {path}")
    return loaded
