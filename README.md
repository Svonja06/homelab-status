# homelab-status

Lightweight host health checks, threshold alerts, and a morning digest for a single Linux machine. A systemd user timer collects CPU, memory, disk, temperature, battery and AC state, Docker container health, and HTTP endpoints. Alerts are recorded locally and, when you turn it on, pushed to ntfy. A second timer sends a daily digest.

This is the machine-level check. Uptime Kuma, Beszel, and Dozzle still do their own jobs: HTTP uptime, container metrics, and logs. homelab-status watches the host those containers run on, and it can also ask Docker and a few local URLs so one agent covers a single node.

Built with Grok Build.

Shipment tracking is intentionally not part of this project. Device reachability is a generic TCP probe, not a TV or other device protocol.

## Architecture

```mermaid
flowchart TD
  cfg["config.yaml"]
  healthTimer["health timer, every 15 minutes"]
  digestTimer["digest timer, 08:00"]
  agent["homelab-status"]
  readers["host readers: /proc, /sys, docker, HTTP, ping, smartctl"]
  gate["threshold evaluation"]
  files["local state: status.json, status.md, alerts.jsonl"]
  push["ntfy"]

  cfg --> agent
  healthTimer --> agent
  digestTimer --> agent
  agent --> readers
  readers --> gate
  gate --> files
  gate -->|"new, repeated, and recovered alerts"| push
  files --> agent
  agent -->|"morning digest"| push
```

Each health run writes `status.json` and `status.md` by replacing the file, so a reader never sees a partial snapshot. Open alerts live in `alert-state.json`. Transitions are appended to `alerts.jsonl`. Free-space samples live in `disk-history.json`, replaced the same way. The digest reads those files; it does not collect again.

A firing alert exits 0. The timer stays healthy while a disk is full; ntfy and the log carry the alert. A failed ntfy publish exits 1 so the journal shows it, and the same alert is retried on the next run. A bad config exits 2.

## Install

Requires Python 3.11 or newer and Linux (`/proc`, `/sys`, and systemd user timers).

```bash
git clone https://github.com/Svonja06/homelab-status.git
cd homelab-status
python3 -m pip install --user .
```

`~/.local/bin` needs to be on `PATH`. Then:

```bash
mkdir -p ~/.config/homelab-status
cp config.example.yaml ~/.config/homelab-status/config.yaml
homelab-status check
homelab-status health --format text
```

The example is safe to copy as-is. Docker, HTTP, and SMART checks are off, the public-address lookup and Tailscale are off, and the gateway address is not written into the status files. The names in the example (`example-host`, `ntfy.homelab.example`, `homelab-status-example`) are placeholders.

For ntfy, leave the token out of the repository. Put it in a mode-600 file and set `ntfy.token_file`, or export `HOMELAB_STATUS_NTFY_TOKEN`. A username in the config uses `HOMELAB_STATUS_NTFY_PASSWORD` from the environment. A token takes precedence over basic auth. An empty token publishes anonymously, which is enough for a private ntfy server that allows it.

```bash
install -m 600 /dev/null ~/.config/homelab-status/ntfy.token
```

The unit files expect the command at `~/.local/bin/homelab-status` (`pip install --user` or pipx). A virtualenv means editing `ExecStart`.

```bash
mkdir -p ~/.config/systemd/user
cp systemd/user/homelab-status-health.service ~/.config/systemd/user/
cp systemd/user/homelab-status-health.timer ~/.config/systemd/user/
cp systemd/user/homelab-status-digest.service ~/.config/systemd/user/
cp systemd/user/homelab-status-digest.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now homelab-status-health.timer
systemctl --user enable --now homelab-status-digest.timer
loginctl enable-linger "$USER"
systemctl --user list-timers
```

`OnCalendar` uses the system timezone. The `timezone` field in the config formats the timestamps inside the snapshot and the digest. The example uses `Europe/Rome`; set both to the zone you want. `Persistent=true` runs a missed morning digest after the machine wakes.

The health timer is every 15 minutes, plus a run shortly after boot:

```ini
OnBootSec=2min
OnCalendar=*-*-* *:0/15:00
```

The digest timer is daily at 08:00:

```ini
OnCalendar=*-*-* 08:00:00
```

A twice-daily schedule, if you later split a check out of the 15-minute run, looks like this:

```ini
OnCalendar=*-*-* 08:00,20:00
```

## Example config

The same file is `config.example.yaml`.

```yaml
# homelab-status example configuration.
# Copy to ~/.config/homelab-status/config.yaml and edit the placeholders.
# Nothing in this file is a real host, address, topic, or credential.

host_label: example-host
timezone: Europe/Rome

output:
  directory: ~/.local/state/homelab-status

checks:
  cpu:
    enabled: true
    # Alert when the 1-minute load average exceeds this multiple of the CPU count.
    load_per_cpu: 2.0
    # Alert when busy percent is at or above this value.
    # Usage needs two samples, so the first run reports load only.
    usage_percent: 90

  memory:
    enabled: true
    # Alert when available memory is at or below this percent.
    available_percent_min: 10

  disk:
    enabled: true
    mounts:
      - path: /
        # Alert when used percent is at or above this value.
        use_percent_max: 85
      # - path: /var/lib/docker
      #   use_percent_max: 90
    # Off until smartctl can read the disks. A missing binary or a permission
    # error is recorded as unavailable and the health run still exits 0.
    smart:
      enabled: false
      # Empty discovers devices with `smartctl --scan --json`.
      devices: []
      timeout_seconds: 20
      # Warning when NVMe percentage_used is at or above this value.
      percentage_used_warn: 80
    # Free-space samples kept in the state directory (disk-history.json).
    trend:
      history_days: 30
      # Warning when the estimate is at or below this many days.
      warn_days: 14
      # High severity when the estimate is at or below this many days.
      high_days: 3

  temperature:
    enabled: true
    warn_celsius: 80
    critical_celsius: 90
    # Empty means every thermal zone. Otherwise, exact sysfs type names.
    include_types: []

  power:
    enabled: true
    # Alert when a battery is discharging at or below this percent.
    battery_percent_min: 20
    # A laptop that stays plugged in as a server can set this to true.
    alert_when_not_on_ac: false

  docker:
    enabled: false
    # When true, check every container from `docker ps -a`, minus ignore.
    # expect defaults to healthy when a healthcheck exists, otherwise running.
    # Names listed under containers still override expect.
    discover_all: false
    # Exact names or fnmatch globs skipped by the check.
    ignore: []
    # 0 disables that restart-count threshold.
    restart_count_warn: 3
    restart_count_critical: 10
    timeout_seconds: 10
    containers:
      - name: caddy
        expect: healthy
      - name: ntfy
        expect: running

  http:
    enabled: false
    endpoints:
      - name: homepage
        url: http://127.0.0.1:8080/
        expect_status: 200
        timeout_seconds: 5
        verify_tls: true
      - name: ntfy
        url: http://127.0.0.1:8081/v1/health
        expect_status: 200
        timeout_seconds: 5
        verify_tls: true

  network:
    enabled: true
    ping_default_route: true
    ping_timeout_seconds: 2
    # Keep the gateway address out of status files unless you need it.
    include_gateway_address: false
    public_ip:
      # Off by default. Turning this on stores the address this host uses on
      # the public internet and sends that address to the URL below.
      enabled: false
      url: https://ip.example/plain
      timeout_seconds: 5
    tailscale:
      enabled: false
      timeout_seconds: 5
    # Reachability of another device. 192.0.2.10 is documentation space
    # (TEST-NET-1), not a host to probe. Replace it, or leave the list empty.
    hosts: []

alerts:
  # Wait this long before sending the same open alert again.
  renotify_seconds: 3600
  notify_on_resolve: true

ntfy:
  enabled: false
  server: https://ntfy.homelab.example
  topic: homelab-status-example
  # Leave the token empty for an anonymous local topic, or put it in a mode-600
  # file outside the repository. HOMELAB_STATUS_NTFY_TOKEN overrides both.
  token: ""
  token_file: ""
  priority_alert: high
  priority_resolve: default
  priority_digest: default
  timeout_seconds: 10
  tags:
    alert: [warning]
    resolve: [white_check_mark]
    digest: [newspaper]

digest:
  # How far back the morning message looks for recovered alerts.
  lookback_hours: 24
```

Disk percent is used space divided by used plus available space, in the same spirit as `df`. A laptop held at a charge limit often reports `Not charging` or `Full` while it is plugged in; that is not a discharging-battery alert. Set `alert_when_not_on_ac` if this machine should never leave AC.

## Disk health

The disk check records free space for every configured mount and, when you turn it on, reads SMART.

Each health run appends the current free bytes to `disk-history.json` in the state directory. The file is replaced atomically and kept mode `0600`. Samples older than `trend.history_days` (default 30) are dropped. The growth rate is the change in free bytes from the oldest sample still in that window to the newest, divided by the elapsed days. Days until full is the newest free space divided by the rate at which free space is shrinking. The estimate needs two samples at least an hour apart. Flat free space, and free space that is growing, has no estimate and does not alert.

These thresholds run on every health check. A new condition, a repeat after `renotify_seconds`, and a recovery all go through the same alert state and ntfy path as the other checks:

| Condition | Severity |
| --- | --- |
| SMART overall health failed | high |
| Reallocated sectors above 0 | warning |
| Pending sectors above 0 | warning |
| NVMe percentage used at or above 80 (`percentage_used_warn`) | warning |
| Days until full at or below 14 (`warn_days`) | warning |
| Days until full at or below 3 (`high_days`) | high |

SMART is off in the example. Set `checks.disk.smart.enabled` to true after `smartctl` from smartmontools can read the disks. An empty `devices` list runs `smartctl --scan --json`, then `smartctl --json -H -A` on each device you want checked. A missing `smartctl`, a permission error, or output that is not JSON is stored as `unavailable`. The health command still exits 0.

`smartctl` has to open the raw device. A systemd user service cannot do that until the host grants access. Nothing in this repository installs smartmontools, sets a capability, or writes a sudoers rule. Two ways to grant that access on the machine itself:

A capability on the `smartctl` binary lets the direct command open disks. `CAP_SYS_RAWIO` is broader than SMART reads.

```bash
sudo setcap cap_sys_rawio+ep "$(command -v smartctl)"
```

A sudoers rule can allow one user to run that binary as root without a password. Replace `example-user`, and confirm the path with `command -v smartctl`:

```sudoers
example-user ALL=(root) NOPASSWD: /usr/sbin/smartctl
```

homelab-status runs `smartctl` directly (`smartctl --json -H -A <device>` and `smartctl --scan --json`). The capability matches that invocation. The sudoers rule applies when the binary is started through `sudo`.

Docker `expect: healthy` accepts a running container with no healthcheck. `unhealthy` is critical, and `starting` is a warning. `expect: running` only cares that the container is running. A container in a restart loop is critical. Restart counts at or above `restart_count_warn` (default 3) are a warning, and counts at or above `restart_count_critical` (default 10) are critical. Set either threshold to 0 to disable it.

`discover_all` checks every container from `docker ps -a`. `ignore` drops exact names and `fnmatch` globs such as `*-init`. Listing stays `docker ps -a --format '{{json .}}'`; restart counts, the restarting flag, and health come from one `docker inspect --format '{{json .}}'` call. A missing `docker` binary, a permission error, or a failed inspect is recorded and the health run still exits 0.

HTTP checks follow redirects. URLs must not embed credentials or query fields such as `token` or `password`, because the check name is stored in `status.json`.

## Example digest

A quiet morning after a disk alert recovered overnight:

```text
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
```

If anything is still open, the digest is sent at the alert priority instead of the normal digest priority.

The same condition also produces a single ntfy message when it first fires:

```text
Title: example-host: / is 91.0% full
Priority: high

threshold 85%
disk:/
```

It is repeated after `renotify_seconds` with a `still alerting` line, and cleared with:

```text
Title: example-host: / is 91.0% full - recovered

threshold 85%
disk:/
```

## Commands

```text
homelab-status check
homelab-status health --format text
homelab-status health --format json
homelab-status health --format summary
homelab-status status --format json
homelab-status digest --format text
```

`--config` selects a file. The default is `~/.config/homelab-status/config.yaml`, or `HOMELAB_STATUS_CONFIG`. `--state-dir` overrides the output directory. `--no-notify` skips ntfy. `--no-write` prints one run and does not record it or send it. `--debug` shows a traceback.

`status` prints the last snapshot without collecting. `health --format json` and `status --format json` both print the same document (`schema` 1).

## Privacy

Status files are written mode `0600` in a directory mode `0700`. They can still contain a public address or a Tailscale address if you enable those checks, so keep the state directory private.

- The default-route ping does not record the gateway address unless `include_gateway_address` is true.
- The public-address lookup is off. Turning it on sends a request to the URL you configure and stores the answer.
- Tailscale is off. Turning it on runs `tailscale ip -4` and stores the address.
- `host_label` defaults to `example-host`. Set it to the name you want in alerts. The agent does not publish the system hostname on its own.
- Do not put secrets in check URLs. The config rejects credentials and secret-looking query fields.

## Development

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
pytest
ruff check src tests
```

CI runs that suite on Python 3.11, 3.12, and 3.13.

## License

MIT. See [LICENSE](LICENSE).
