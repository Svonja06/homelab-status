from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "systemd" / "user"


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_timers_use_the_documented_schedules():
    health = _text("homelab-status-health.timer")
    digest = _text("homelab-status-digest.timer")
    assert "OnCalendar=*-*-* *:0/15:00" in health
    assert "OnBootSec=2min" in health
    assert "Persistent=true" in health
    assert "OnCalendar=*-*-* 08:00:00" in digest
    assert "Persistent=true" in digest
    assert "WantedBy=timers.target" in health
    assert "WantedBy=timers.target" in digest


def test_services_call_the_command_without_secrets():
    for name in ("homelab-status-health.service", "homelab-status-digest.service"):
        text = _text(name)
        assert "%h/.local/bin/homelab-status" in text
        assert "%h/.config/homelab-status/config.yaml" in text
        assert "--format summary" in text
        assert "token" not in text.lower()
        assert "192.168." not in text
        assert "@" not in text
