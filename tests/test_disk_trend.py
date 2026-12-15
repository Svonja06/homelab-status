"""Free-space history and days-until-full. No host access."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homelab_status.disk_trend import (
    HISTORY_NAME,
    DiskHistory,
    FreeSample,
    apply_disk_trends,
    load_history,
    save_history,
)
from homelab_status.evaluate import evaluate
from homelab_status.models import DiskInfo, MountInfo, Report
from tests.test_evaluate import _config

NOW = datetime(2026, 12, 15, 8, 0, tzinfo=ZoneInfo("Europe/Rome"))


def _mount(free: int, *, total: int = 1000) -> MountInfo:
    # Keep used-percent under the fullness threshold so these tests see the trend only.
    return MountInfo("/", total, total - free, free, 10.0)


def _apply(history: DiskHistory, free: int, *, now: datetime = NOW, record: bool = False):
    disk = DiskInfo(mounts=[_mount(free)])
    updated = apply_disk_trends(disk, history, now=now, history_days=30, record=record)
    return disk, updated


def test_filling_disk_estimates_days_until_full():
    history = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=10), 90)]})
    disk, _updated = _apply(history, 30)
    mount = disk.mounts[0]
    assert mount.trend == "filling"
    assert mount.free_bytes_per_day == -6
    assert mount.days_until_full == 5
    report = Report(generated_at=NOW, host_label="example-host", disk=disk)
    finding = evaluate(report, _config())[0]
    assert finding.key == "disk.trend:/"
    assert finding.severity == "warning"
    assert finding.summary == "/ full in 5.0 days"


def test_three_days_or_fewer_is_high():
    history = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=10), 50)]})
    disk, _updated = _apply(history, 10)
    assert disk.mounts[0].days_until_full == 2.5
    report = Report(generated_at=NOW, host_label="example-host", disk=disk)
    finding = evaluate(report, _config())[0]
    assert finding.severity == "high"
    assert finding.key == "disk.trend:/"


def test_flat_and_growing_free_space_have_no_eta():
    flat_history = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=2), 100)]})
    flat, _updated = _apply(flat_history, 100)
    assert flat.mounts[0].trend == "flat"
    assert flat.mounts[0].days_until_full is None

    growing = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=2), 100)]})
    freed, _updated = _apply(growing, 200)
    assert freed.mounts[0].trend == "freeing"
    assert freed.mounts[0].free_bytes_per_day == 50
    assert freed.mounts[0].days_until_full is None

    report = Report(generated_at=NOW, host_label="example-host", disk=freed)
    assert evaluate(report, _config()) == []


def test_a_short_window_and_a_single_sample_have_no_eta():
    recent = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(minutes=30), 100)]})
    disk, _updated = _apply(recent, 10)
    assert disk.mounts[0].trend == "unknown"
    assert disk.mounts[0].days_until_full is None

    alone, _updated = _apply(DiskHistory(), 10)
    assert alone.mounts[0].trend == "unknown"


def test_history_is_bounded_and_written_atomically(tmp_path):
    old = NOW - timedelta(days=30, seconds=1)
    kept = NOW - timedelta(days=30)
    history = DiskHistory(
        mounts={"/": [FreeSample(old, 10), FreeSample(kept, 80)], "/old": [FreeSample(kept, 1)]}
    )
    _disk, updated = _apply(history, 40, record=True)
    assert [sample.at for sample in updated.mounts["/"]] == [kept, NOW]
    assert "/old" not in updated.mounts
    path = tmp_path / HISTORY_NAME
    save_history(path, updated)
    assert path.stat().st_mode & 0o777 == 0o600
    loaded = load_history(path)
    assert loaded.mounts["/"][-1].free_bytes == 40
    assert loaded.mounts["/"][0].at == kept


def test_unreadable_history_is_empty(tmp_path):
    path = tmp_path / HISTORY_NAME
    path.write_text("not-json\n", encoding="utf-8")
    assert load_history(path).mounts == {}
    path.write_text(json.dumps({"schema": 99}), encoding="utf-8")
    assert load_history(path).mounts == {}


def test_a_dry_run_does_not_keep_the_new_sample():
    history = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=2), 100)]})
    _disk, updated = _apply(history, 50, record=False)
    assert updated is history
    assert len(history.mounts["/"]) == 1


def test_threshold_edges_are_inclusive():
    warning = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=10), 240)]})
    warned, _updated = _apply(warning, 140)
    assert warned.mounts[0].days_until_full == 14
    report = Report(generated_at=NOW, host_label="example-host", disk=warned)
    assert evaluate(report, _config())[0].severity == "warning"

    high = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=10), 130)]})
    urgent, _updated = _apply(high, 30)
    assert urgent.mounts[0].days_until_full == 3
    report = Report(generated_at=NOW, host_label="example-host", disk=urgent)
    assert evaluate(report, _config())[0].severity == "high"

    clear = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=10), 241)]})
    safe, _updated = _apply(clear, 141)
    assert safe.mounts[0].days_until_full is not None
    assert safe.mounts[0].days_until_full > 14
    report = Report(generated_at=NOW, host_label="example-host", disk=safe)
    assert evaluate(report, _config()) == []


def test_forecast_ignores_a_comfortable_runway():
    history = DiskHistory(mounts={"/": [FreeSample(NOW - timedelta(days=10), 900)]})
    disk, _updated = _apply(history, 800)
    assert disk.mounts[0].days_until_full == 80
    report = Report(generated_at=NOW, host_label="example-host", disk=disk)
    assert evaluate(report, _config()) == []
