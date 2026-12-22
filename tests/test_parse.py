import pytest

from homelab_status.models import CpuSample
from homelab_status.parse import (
    parse_default_gateway,
    parse_docker_health,
    parse_docker_inspect,
    parse_docker_ps,
    parse_loadavg,
    parse_meminfo,
    parse_millidegree,
    parse_proc_stat,
    usage_percent,
)


def test_default_gateway_uses_documentation_address():
    text = (
        "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        "eth0 000200C0 00000000 0001 0 0 0 FFFFFFFF 0 0 0\n"
        "eth0 00000000 010200C0 0003 0 0 100 00000000 0 0 0\n"
    )
    assert parse_default_gateway(text) == "192.0.2.1"


def test_default_gateway_ignores_a_route_that_is_not_the_default():
    text = "eth0 000200C0 010200C0 0001 0 0 0 FFFFFFFF 0 0 0\n"
    assert parse_default_gateway(text) is None


def test_meminfo_prefers_available_and_converts_kilobytes():
    text = "MemTotal: 2048 kB\nMemFree: 100 kB\nMemAvailable: 1024 kB\n"
    assert parse_meminfo(text) == (2048 * 1024, 1024 * 1024)


def test_meminfo_falls_back_to_free():
    text = "MemTotal: 2048 kB\nMemFree: 512 kB\n"
    assert parse_meminfo(text) == (2048 * 1024, 512 * 1024)


def test_cpu_usage_between_two_samples():
    previous = CpuSample(total=10000, idle=8900)
    current = parse_proc_stat("cpu  2200 0 0 17800 0 0 0 0 0 0\n")
    assert usage_percent(previous, current) == pytest.approx(11.0)
    assert usage_percent(None, current) is None


def test_cpu_usage_ignores_a_counter_reset():
    assert usage_percent(CpuSample(total=50, idle=10), CpuSample(total=40, idle=5)) is None


def test_loadavg_and_temperature_and_docker():
    assert parse_loadavg("0.41 0.33 0.29 1/20 9\n") == (0.41, 0.33, 0.29)
    assert parse_millidegree("47000\n") == 47.0
    assert parse_docker_health("Up 2 hours (healthy)") == "healthy"
    assert parse_docker_health("Up 2 hours (unhealthy)") == "unhealthy"
    assert parse_docker_health("Up 2 hours (health: starting)") == "starting"
    assert parse_docker_health("Up 2 hours") is None
    rows = parse_docker_ps('{"Names":"caddy","State":"running","Status":"Up (healthy)"}\n\n')
    assert rows[0]["Names"] == "caddy"


def test_docker_output_must_be_json():
    with pytest.raises(ValueError):
        parse_docker_ps("not-json\n")


def test_docker_inspect_accepts_lines_and_an_array():
    lines = parse_docker_inspect(
        '{"Name":"/caddy","RestartCount":2,"State":{"Restarting":false}}\n'
    )
    assert lines[0]["RestartCount"] == 2
    array = parse_docker_inspect('[{"Name":"/ntfy","RestartCount":0}]')
    assert array[0]["Name"] == "/ntfy"
    with pytest.raises(ValueError):
        parse_docker_inspect("not-json\n")
