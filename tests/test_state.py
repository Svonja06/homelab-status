from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homelab_status.models import Finding
from homelab_status.state import (
    AlertState,
    OpenAlert,
    empty_state,
    load_state,
    reconcile,
    save_state,
)

NOW = datetime(2026, 12, 5, 7, 0, tzinfo=ZoneInfo("Europe/Rome"))


def _finding(key: str = "disk:/") -> Finding:
    return Finding(key, "disk", "warning", "/ is 91.0% full", "threshold 85%")


def test_new_alert_then_quiet_then_renotify_then_recover(tmp_path):
    opened, events = reconcile({}, [_finding()], now=NOW, renotify_seconds=3600)
    assert [event.event for event in events] == ["firing"]
    assert opened["disk:/"].last_notified == NOW

    later = NOW + timedelta(minutes=15)
    opened, events = reconcile(opened, [_finding()], now=later, renotify_seconds=3600)
    assert events == []
    assert opened["disk:/"].since == NOW

    due = NOW + timedelta(seconds=3600)
    opened, events = reconcile(opened, [_finding()], now=due, renotify_seconds=3600)
    assert [event.event for event in events] == ["renotify"]

    opened, events = reconcile(opened, [], now=due + timedelta(minutes=15), renotify_seconds=3600)
    assert [event.event for event in events] == ["resolved"]
    assert events[0].summary == "/ is 91.0% full - recovered"
    assert opened == {}


def test_state_round_trip(tmp_path):
    path = tmp_path / "alert-state.json"
    state = AlertState(
        open_alerts={
            "disk:/": OpenAlert(
                key="disk:/",
                check="disk",
                severity="warning",
                summary="/ is 91.0% full",
                details="threshold 85%",
                since=NOW,
                last_notified=NOW,
            )
        },
        cpu_sample=None,
    )
    save_state(path, state)
    loaded = load_state(path)
    assert loaded.open_alerts["disk:/"].summary == "/ is 91.0% full"
    assert loaded.open_alerts["disk:/"].since == NOW
    assert load_state(tmp_path / "missing.json").open_alerts == empty_state().open_alerts


def test_corrupt_state_is_an_error(tmp_path):
    path = tmp_path / "alert-state.json"
    path.write_text("{", encoding="utf-8")
    try:
        load_state(path)
    except Exception as exc:
        assert "unreadable" in str(exc)
    else:
        raise AssertionError("corrupt state was accepted")
