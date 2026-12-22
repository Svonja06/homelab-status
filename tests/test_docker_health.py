"""Docker listing, inspect overlay, ignore rules, and restart thresholds."""

from datetime import datetime
from zoneinfo import ZoneInfo

from homelab_status.collect import collect
from homelab_status.config import DockerCheck, DockerContainer, load_config
from homelab_status.docker_health import collect_docker, docker_alert_summary, ignored
from homelab_status.evaluate import evaluate
from homelab_status.models import ContainerInfo, CpuSample, DockerInfo, Report
from homelab_status.parse import parse_docker_inspect
from homelab_status.render import dumps, report_document
from homelab_status.sources import CommandResult
from tests.fakes import QUIET_CONFIG, FakeSources, healthy_sources
from tests.test_evaluate import _config

NOW = datetime(2026, 12, 5, 7, 45, tzinfo=ZoneInfo("Europe/Rome"))
PS = ("docker", "ps", "-a", "--format", "{{json .}}")


def _inspect_key(*names: str) -> tuple[str, ...]:
    return ("docker", "inspect", "--format", "{{json .}}", *names)


def _ps(*rows: str) -> CommandResult:
    return CommandResult(0, "\n".join(rows) + "\n", "", None)


def _inspect(*rows: str) -> CommandResult:
    return CommandResult(0, "\n".join(rows) + "\n", "", None)


def _sources(ps: CommandResult, inspect: CommandResult | None = None, *names: str) -> FakeSources:
    sources = FakeSources()
    sources.commands[PS] = ps
    if inspect is not None:
        sources.commands[_inspect_key(*names)] = inspect
    return sources


def _check(**kwargs) -> DockerCheck:
    values = {
        "enabled": True,
        "containers": [DockerContainer("caddy", "healthy"), DockerContainer("ntfy", "running")],
    }
    values.update(kwargs)
    return DockerCheck(**values)


def test_parse_inspect_reads_restart_health_and_restarting():
    rows = parse_docker_inspect(
        '{"Name":"/caddy","RestartCount":4,"State":{"Status":"running",'
        '"Restarting":false,"Health":{"Status":"unhealthy"}}}\n'
        '{"Name":"/ntfy","RestartCount":1,"State":{"Status":"restarting","Restarting":true}}\n'
    )
    assert rows[0]["RestartCount"] == 4
    assert rows[1]["Name"] == "/ntfy"


def test_collect_overlays_inspect_on_listed_containers():
    sources = _sources(
        _ps(
            '{"Names":"caddy","State":"running","Status":"Up 2 hours (healthy)"}',
            '{"Names":"ntfy","State":"running","Status":"Up 3 hours"}',
        ),
        _inspect(
            '{"Name":"/caddy","RestartCount":2,"State":{"Status":"running",'
            '"Restarting":false,"Health":{"Status":"healthy"}}}',
            '{"Name":"/ntfy","RestartCount":0,"State":{"Status":"running","Restarting":false}}',
        ),
        "caddy",
        "ntfy",
    )
    info = collect_docker(_check(), sources)
    assert info.error is None
    assert info.inspect_error is None
    by_name = {item.name: item for item in info.containers}
    assert by_name["caddy"].health == "healthy"
    assert by_name["caddy"].restart_count == 2
    assert by_name["caddy"].restarting is False
    assert by_name["ntfy"].health is None
    assert by_name["ntfy"].restart_count == 0


def test_unhealthy_starting_restarting_and_exited_states():
    sources = _sources(
        _ps(
            '{"Names":"web","State":"running","Status":"Up 2 hours (unhealthy)"}',
            '{"Names":"api","State":"running","Status":"Up 2 seconds (health: starting)"}',
            '{"Names":"loop","State":"restarting","Status":"Restarting (1) 2 seconds ago"}',
            '{"Names":"job","State":"exited","Status":"Exited (1) 3 minutes ago"}',
        ),
        _inspect(
            '{"Name":"/web","RestartCount":0,"State":{"Status":"running",'
            '"Restarting":false,"Health":{"Status":"unhealthy"}}}',
            '{"Name":"/api","RestartCount":0,"State":{"Status":"running",'
            '"Restarting":false,"Health":{"Status":"starting"}}}',
            '{"Name":"/loop","RestartCount":6,"State":{"Status":"restarting","Restarting":true}}',
            '{"Name":"/job","RestartCount":1,"State":{"Status":"exited","Restarting":false}}',
        ),
        "web",
        "api",
        "loop",
        "job",
    )
    check = DockerCheck(
        enabled=True,
        containers=[
            DockerContainer("web", "healthy"),
            DockerContainer("api", "healthy"),
            DockerContainer("loop", "running"),
            DockerContainer("job", "running"),
        ],
    )
    info = collect_docker(check, sources)
    report = Report(generated_at=NOW, host_label="example-host", docker=info)
    findings = {item.key: item for item in evaluate(report, _config())}
    assert findings["docker:web"].severity == "critical"
    assert findings["docker:web"].summary == "web health is unhealthy"
    assert findings["docker:api"].severity == "warning"
    assert findings["docker:loop"].severity == "critical"
    assert findings["docker:loop"].summary == "loop is restarting"
    assert findings["docker:job"].summary == "job is exited"
    assert findings["docker:loop:restarts"].severity == "warning"
    assert findings["docker:loop:restarts"].summary == "loop restarted 6 times"


def test_discover_all_honours_ignore_exact_and_glob():
    sources = _sources(
        _ps(
            '{"Names":"caddy","State":"running","Status":"Up 2 hours (healthy)"}',
            '{"Names":"watchtower","State":"running","Status":"Up 3 hours"}',
            '{"Names":"db-init","State":"exited","Status":"Exited (0) 1 hour ago"}',
            '{"Names":"ntfy","State":"running","Status":"Up 3 hours"}',
        ),
        _inspect(
            '{"Name":"/caddy","RestartCount":0,"State":{"Status":"running",'
            '"Restarting":false,"Health":{"Status":"healthy"}}}',
            '{"Name":"/ntfy","RestartCount":0,"State":{"Status":"running","Restarting":false}}',
        ),
        "caddy",
        "ntfy",
    )
    check = DockerCheck(
        enabled=True,
        discover_all=True,
        ignore=["watchtower", "*-init"],
        containers=[DockerContainer("caddy", "running")],
    )
    info = collect_docker(check, sources)
    names = [item.name for item in info.containers]
    assert names == ["caddy", "ntfy"]
    by_name = {item.name: item for item in info.containers}
    assert by_name["caddy"].expect == "running"
    assert by_name["ntfy"].expect == "running"
    assert ignored("db-init", ["*-init"])
    assert ignored("watchtower", ["watchtower"])
    assert not ignored("caddy", ["watchtower", "*-init"])


def test_discover_all_defaults_expect_from_healthcheck():
    sources = _sources(
        _ps(
            '{"Names":"caddy","State":"running","Status":"Up 2 hours (healthy)"}',
            '{"Names":"ntfy","State":"running","Status":"Up 3 hours"}',
        ),
        _inspect(
            '{"Name":"/caddy","RestartCount":0,"State":{"Status":"running",'
            '"Restarting":false,"Health":{"Status":"healthy"}}}',
            '{"Name":"/ntfy","RestartCount":0,"State":{"Status":"running","Restarting":false}}',
        ),
        "caddy",
        "ntfy",
    )
    info = collect_docker(DockerCheck(enabled=True, discover_all=True), sources)
    by_name = {item.name: item for item in info.containers}
    assert by_name["caddy"].expect == "healthy"
    assert by_name["ntfy"].expect == "running"


def test_restart_thresholds_warn_critical_and_disabled():
    config = _config()
    warning = evaluate(
        Report(
            generated_at=NOW,
            host_label="example-host",
            docker=DockerInfo(
                containers=[
                    ContainerInfo(
                        "caddy",
                        "healthy",
                        state="running",
                        health="healthy",
                        restart_count=3,
                    )
                ]
            ),
        ),
        config,
    )
    assert warning[0].key == "docker:caddy:restarts"
    assert warning[0].severity == "warning"
    assert warning[0].summary == "caddy restarted 3 times"

    critical = evaluate(
        Report(
            generated_at=NOW,
            host_label="example-host",
            docker=DockerInfo(
                containers=[
                    ContainerInfo(
                        "caddy",
                        "healthy",
                        state="running",
                        health="healthy",
                        restart_count=10,
                    )
                ]
            ),
        ),
        config,
    )
    assert critical[0].severity == "critical"

    config.docker.restart_count_warn = 0
    config.docker.restart_count_critical = 0
    disabled = evaluate(
        Report(
            generated_at=NOW,
            host_label="example-host",
            docker=DockerInfo(
                containers=[
                    ContainerInfo(
                        "caddy",
                        "healthy",
                        state="running",
                        health="healthy",
                        restart_count=50,
                    )
                ]
            ),
        ),
        config,
    )
    assert disabled == []


def test_missing_binary_and_inspect_failure_degrade():
    missing = collect_docker(_check(), FakeSources())
    assert missing.error == "docker is not installed"
    assert missing.containers == []

    denied = FakeSources()
    denied.commands[PS] = CommandResult(1, "", "permission denied", None)
    unreachable = collect_docker(_check(), denied)
    assert unreachable.error == "permission denied"

    sources = _sources(
        _ps(
            '{"Names":"caddy","State":"running","Status":"Up 2 hours (healthy)"}',
            '{"Names":"ntfy","State":"running","Status":"Up 3 hours"}',
        )
    )
    sources.commands[_inspect_key("caddy", "ntfy")] = CommandResult(1, "", "inspect failed", None)
    degraded = collect_docker(_check(), sources)
    assert degraded.error is None
    assert degraded.inspect_error == "inspect failed"
    assert all(item.restart_count is None for item in degraded.containers)
    assert degraded.containers[0].health == "healthy"


def test_json_rendering_includes_restart_fields(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(QUIET_CONFIG.format(state=tmp_path / "state"), encoding="utf-8")
    config = load_config(path, {})
    report = collect(
        config,
        healthy_sources(),
        now=NOW,
        cpu_sample=CpuSample(total=10000, idle=8900),
    )
    document = report_document(report, evaluate(report, config))
    docker = document["checks"]["docker"]
    assert docker["containers"][0]["restart_count"] == 0
    assert docker["containers"][0]["restarting"] is False
    assert docker["containers"][1]["name"] == "ntfy"
    text = dumps(document)
    assert '"restart_count": 0' in text
    assert '"restarting": false' in text


def test_alert_summary_lists_problem_containers_only():
    info = DockerInfo(
        containers=[
            ContainerInfo("caddy", "healthy", state="running", health="unhealthy", restart_count=1),
            ContainerInfo("loop", "running", state="restarting", restarting=True, restart_count=6),
            ContainerInfo("ntfy", "running", state="running", restart_count=0),
            ContainerInfo("db", "running", state="running", restart_count=12),
        ]
    )
    summary = docker_alert_summary(info)
    assert summary == (
        "docker: caddy unhealthy; loop restarting; db restarted 12 times"
    )
    assert "token" not in summary
    assert docker_alert_summary(None) == "docker: off"
    assert docker_alert_summary(DockerInfo(error="docker is not installed")) == (
        "docker: docker is not installed"
    )
