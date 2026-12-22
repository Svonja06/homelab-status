from pathlib import Path

import pytest

from homelab_status.config import ConfigError, describe, load_config

ROOT = Path(__file__).resolve().parents[1]


def test_example_config_loads_without_a_token():
    config = load_config(ROOT / "config.example.yaml", {})
    assert config.host_label == "example-host"
    assert config.timezone == "Europe/Rome"
    assert config.ntfy.enabled is False
    assert config.ntfy.token == ""
    assert config.ntfy.topic == "homelab-status-example"
    assert config.http.enabled is False
    assert config.docker.enabled is False
    assert config.network.public_ip.enabled is False
    assert config.network.tailscale.enabled is False
    assert config.network.include_gateway_address is False
    assert config.disk.smart.enabled is False
    assert config.disk.smart.devices == []
    assert config.disk.smart.percentage_used_warn == 80
    assert config.disk.trend.history_days == 30
    assert config.disk.trend.warn_days == 14
    assert config.disk.trend.high_days == 3
    assert config.docker.discover_all is False
    assert config.docker.ignore == []
    assert config.docker.restart_count_warn == 3
    assert config.docker.restart_count_critical == 10
    assert config.docker.timeout_seconds == 10
    assert [item.name for item in config.docker.containers] == ["caddy", "ntfy"]
    text = describe(config)
    assert "example-host" in text
    assert "smart off" in text
    assert "token" not in text


def test_env_token_wins_and_is_not_described(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "\n".join(
            [
                "host_label: example-host",
                "ntfy:",
                "  enabled: true",
                "  server: https://ntfy.homelab.example",
                "  topic: homelab-status-example",
                "  token: from-file",
            ]
        ),
        encoding="utf-8",
    )
    config = load_config(path, {"HOMELAB_STATUS_NTFY_TOKEN": "from-env-token"})
    assert config.ntfy.token == "from-env-token"
    assert "from-env-token" not in describe(config)
    assert "from-file" not in repr(config.ntfy)


def test_token_file_and_rejections(tmp_path):
    token = tmp_path / "ntfy.token"
    token.write_text("file-token\n", encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_text(
        "host_label: example-host\nntfy:\n  enabled: false\n  token_file: ntfy.token\n"
        "  topic: homelab-status-example\n",
        encoding="utf-8",
    )
    assert load_config(path, {}).ntfy.token == "file-token"

    path.write_text("host_label: example-host\nchecks:\n  mystery: true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown checks"):
        load_config(path, {})

    path.write_text("timezone: Not/Azone\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown timezone"):
        load_config(path, {})

    path.write_text(
        "ntfy:\n  enabled: true\n  server: http://user:secret@127.0.0.1\n  topic: ok\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="credentials"):
        load_config(path, {})

    path.write_text(
        "ntfy:\n  enabled: true\n  server: https://ntfy.homelab.example\n  topic: ../private\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="topic"):
        load_config(path, {})

    path.write_text(
        "checks:\n  http:\n    enabled: true\n    endpoints:\n"
        "      - name: homepage\n        url: http://127.0.0.1:8080/?token=abc\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="secret-looking"):
        load_config(path, {})

    path.write_text(
        "checks:\n  disk:\n    smart:\n      enabled: true\n      devices:\n        - sda\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="device path"):
        load_config(path, {})

    path.write_text(
        "checks:\n  disk:\n    trend:\n      warn_days: 14\n      high_days: 14\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="high_days"):
        load_config(path, {})

    path.write_text(
        "checks:\n  disk:\n    smart:\n      mystery: true\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="unknown checks.disk.smart"):
        load_config(path, {})

    path.write_text(
        "checks:\n  docker:\n    enabled: true\n    containers: []\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="containers or discover_all"):
        load_config(path, {})

    path.write_text(
        "checks:\n  docker:\n    enabled: true\n    discover_all: true\n",
        encoding="utf-8",
    )
    loaded = load_config(path, {})
    assert loaded.docker.enabled is True
    assert loaded.docker.discover_all is True
    assert loaded.docker.containers == []

    path.write_text(
        "checks:\n  docker:\n    ignore:\n      - ''\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="non-empty"):
        load_config(path, {})

    path.write_text(
        "checks:\n  docker:\n    restart_count_warn: 8\n    restart_count_critical: 3\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="restart_count_critical"):
        load_config(path, {})

    path.write_text(
        "checks:\n  docker:\n    restart_count_warn: -1\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="restart_count_warn"):
        load_config(path, {})

    path.write_text(
        "checks:\n  docker:\n    timeout_seconds: 0\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="timeout_seconds"):
        load_config(path, {})

    path.write_text(
        "checks:\n  docker:\n    enabled: true\n    containers:\n"
        "      - name: caddy\n        expect: healthy\n"
        "      - name: ntfy\n        expect: running\n",
        encoding="utf-8",
    )
    kept = load_config(path, {})
    assert kept.docker.containers[0].expect == "healthy"
    assert kept.docker.containers[1].expect == "running"
    assert kept.docker.restart_count_warn == 3
