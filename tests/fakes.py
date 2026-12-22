"""In-memory host used by the tests. Nothing here is a real machine."""

from homelab_status.sources import CommandResult, HttpResponse

GIB = 1024**3


class FakeSources:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.dirs: dict[str, list[str]] = {}
        self.disks: dict[str, tuple[int, int, int]] = {}
        self.cpus = 8
        self.commands: dict[tuple[str, ...], CommandResult] = {}
        self.ping = CommandResult(0, "", "", None)
        self.http: dict[str, HttpResponse] = {}
        self.http_calls: list[dict] = []
        self.tcp: dict[tuple[str, int], tuple[bool, str | None]] = {}

    def read_text(self, path: str) -> str:
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def list_dir(self, path: str) -> list[str]:
        if path not in self.dirs:
            raise FileNotFoundError(path)
        return list(self.dirs[path])

    def disk_usage(self, path: str) -> tuple[int, int, int]:
        if path not in self.disks:
            raise FileNotFoundError(path)
        return self.disks[path]

    def cpu_count(self) -> int:
        return self.cpus

    def run(self, args: list[str], timeout: float) -> CommandResult:
        key = tuple(args)
        if key in self.commands:
            return self.commands[key]
        if args and args[0] == "ping":
            return self.ping
        return CommandResult(127, "", "", "not found")

    def http_request(
        self,
        url: str,
        timeout: float,
        *,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        ca_file: str | None = None,
        verify_tls: bool = True,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        self.http_calls.append(
            {
                "data": data,
                "follow_redirects": follow_redirects,
                "headers": dict(headers or {}),
                "method": method,
                "url": url,
            }
        )
        if url in self.http:
            return self.http[url]
        return HttpResponse(None, b"", "connection refused", 0)

    def tcp_connect(self, host: str, port: int, timeout: float) -> tuple[bool, str | None]:
        return self.tcp.get((host, port), (False, "unreachable"))


def healthy_sources() -> FakeSources:
    sources = FakeSources()
    sources.files["/proc/uptime"] = "367200.00 100.00\n"
    sources.files["/proc/loadavg"] = "0.41 0.33 0.29 1/100 1\n"
    sources.files["/proc/stat"] = "cpu  2200 0 0 17800 0 0 0 0 0 0\n"
    sources.files["/proc/meminfo"] = "MemTotal:       16777216 kB\nMemAvailable:   10485760 kB\n"
    sources.files["/proc/net/route"] = (
        "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        "eth0 00000000 010200C0 0003 0 0 100 00000000 0 0 0\n"
    )
    sources.dirs["/sys/class/thermal"] = ["thermal_zone0", "cooling_device0"]
    sources.files["/sys/class/thermal/thermal_zone0/type"] = "x86_pkg_temp\n"
    sources.files["/sys/class/thermal/thermal_zone0/temp"] = "47000\n"
    sources.dirs["/sys/class/power_supply"] = ["ADP1", "BAT0"]
    sources.files["/sys/class/power_supply/ADP1/type"] = "Mains\n"
    sources.files["/sys/class/power_supply/ADP1/online"] = "1\n"
    sources.files["/sys/class/power_supply/BAT0/type"] = "Battery\n"
    sources.files["/sys/class/power_supply/BAT0/capacity"] = "80\n"
    sources.files["/sys/class/power_supply/BAT0/status"] = "Charging\n"
    sources.disks["/"] = (1000 * GIB, 540 * GIB, 460 * GIB)
    sources.commands[("docker", "ps", "-a", "--format", "{{json .}}")] = CommandResult(
        0,
        "\n".join(
            [
                '{"Names":"caddy","State":"running","Status":"Up 2 hours (healthy)"}',
                '{"Names":"ntfy","State":"running","Status":"Up 3 hours"}',
            ]
        )
        + "\n",
        "",
        None,
    )
    sources.commands[("docker", "inspect", "--format", "{{json .}}", "caddy", "ntfy")] = (
        CommandResult(
            0,
            "\n".join(
                [
                    '{"Name":"/caddy","RestartCount":0,"State":{"Status":"running",'
                    '"Restarting":false,"Health":{"Status":"healthy"}}}',
                    '{"Name":"/ntfy","RestartCount":0,"State":{"Status":"running",'
                    '"Restarting":false}}',
                ]
            )
            + "\n",
            "",
            None,
        )
    )
    sources.http["http://127.0.0.1:8080/"] = HttpResponse(200, b"ok", None, 18)
    sources.http["http://127.0.0.1:8081/v1/health"] = HttpResponse(200, b"ok", None, 7)
    return sources


QUIET_CONFIG = """
host_label: example-host
timezone: Europe/Rome
output:
  directory: {state}
checks:
  cpu:
    enabled: true
    load_per_cpu: 2.0
    usage_percent: 90
  memory:
    enabled: true
    available_percent_min: 10
  disk:
    enabled: true
    mounts:
      - path: /
        use_percent_max: 85
  temperature:
    enabled: true
    warn_celsius: 80
    critical_celsius: 90
  power:
    enabled: true
    battery_percent_min: 20
    alert_when_not_on_ac: false
  docker:
    enabled: true
    containers:
      - name: caddy
        expect: healthy
      - name: ntfy
        expect: running
  http:
    enabled: true
    endpoints:
      - name: homepage
        url: http://127.0.0.1:8080/
      - name: ntfy
        url: http://127.0.0.1:8081/v1/health
  network:
    enabled: true
    ping_default_route: true
    include_gateway_address: false
    public_ip:
      enabled: false
    tailscale:
      enabled: false
    hosts: []
ntfy:
  enabled: false
  server: https://ntfy.homelab.example
  topic: homelab-status-example
"""
