import os
from pathlib import Path

from homelab_status.atomic import atomic_write


def test_atomic_write_replaces_and_is_private(tmp_path: Path):
    path = tmp_path / "nested" / "status.json"
    atomic_write(path, '{"ok": true}')
    assert path.read_text(encoding="utf-8") == '{"ok": true}\n'
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    atomic_write(path, "second\n")
    assert path.read_text(encoding="utf-8") == "second\n"
    leftovers = [name for name in os.listdir(path.parent) if name.startswith(".status.json.")]
    assert leftovers == []
