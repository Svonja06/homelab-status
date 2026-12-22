from datetime import datetime
from zoneinfo import ZoneInfo

from homelab_status.collect import collect
from homelab_status.config import load_config
from homelab_status.digest import render_digest_text
from homelab_status.evaluate import evaluate
from homelab_status.models import CpuSample
from homelab_status.render import dumps, report_document
from tests.fakes import QUIET_CONFIG, healthy_sources

HEALTH = datetime(2026, 12, 5, 7, 45, tzinfo=ZoneInfo("Europe/Rome"))
MORNING = datetime(2026, 12, 5, 8, 0, tzinfo=ZoneInfo("Europe/Rome"))

EXPECTED = """\
example-host daily digest
2026-12-05 08:00 +0100

last health check: 2026-12-05T07:45:00+01:00
uptime: 4d 6h
cpu: ok, load 0.41 0.33 0.29 on 8 cores, usage 11.0%
memory: ok, 10.0 GiB available of 16.0 GiB (62.5% available)
disk: ok, / 54.0%
temperature: ok, x86_pkg_temp 47.0°C
power: ok, AC online, BAT0 80% Charging
docker: ok, caddy healthy, ntfy running
http: ok, homepage 200 in 18ms, ntfy 200 in 7ms
network: ok, gateway reachable, public ip disabled, tailscale disabled

Disk health:
  /: 460.0 GiB free, 54.0% used, trend n/a
  smart: off

Docker health:
  caddy: healthy, restarts 0
  ntfy: running, restarts 0

open alerts:
none

cleared in the last 24h:
disk:/ at 2026-12-05T02:14:00+01:00: / is 91.0% full - recovered
"""


def test_digest_matches_the_documented_example(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(QUIET_CONFIG.format(state=tmp_path / "state"), encoding="utf-8")
    config = load_config(path, {})
    report = collect(
        config,
        healthy_sources(),
        now=HEALTH,
        cpu_sample=CpuSample(total=10000, idle=8900),
    )
    document = report_document(report, evaluate(report, config))
    assert "192.0.2.1" not in dumps(document)
    text = render_digest_text(
        host_label="example-host",
        generated_at=MORNING,
        lookback_hours=24,
        snapshot=document,
        open_alerts=[],
        cleared=[
            {
                "at": "2026-12-05T02:14:00+01:00",
                "key": "disk:/",
                "summary": "/ is 91.0% full - recovered",
            }
        ],
        skipped=0,
    )
    assert text == EXPECTED
