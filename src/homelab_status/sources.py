"""Host readers. Tests substitute a fake with the same methods."""

import os
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol

from homelab_status.util import clip


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    error: str | None = None


@dataclass
class HttpResponse:
    status: int | None
    body: bytes
    error: str | None
    elapsed_ms: int


class Sources(Protocol):
    def read_text(self, path: str) -> str: ...

    def list_dir(self, path: str) -> list[str]: ...

    def disk_usage(self, path: str) -> tuple[int, int, int]: ...

    def cpu_count(self) -> int: ...

    def run(self, args: list[str], timeout: float) -> CommandResult: ...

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
    ) -> HttpResponse: ...

    def tcp_connect(self, host: str, port: int, timeout: float) -> tuple[bool, str | None]: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _elapsed(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


class HostSources:
    """Read this Linux machine. Commands are argument lists, never a shell."""

    def read_text(self, path: str) -> str:
        return _read(os.path.expanduser(path))

    def list_dir(self, path: str) -> list[str]:
        return sorted(os.listdir(path))

    def disk_usage(self, path: str) -> tuple[int, int, int]:
        usage = shutil.disk_usage(path)
        return usage.total, usage.used, usage.free

    def cpu_count(self) -> int:
        count = os.cpu_count()
        return count if count and count > 0 else 1

    def run(self, args: list[str], timeout: float) -> CommandResult:
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return CommandResult(124, "", "", "timed out")
        except FileNotFoundError:
            return CommandResult(127, "", "", "not found")
        except OSError as exc:
            return CommandResult(1, "", "", clip(exc))
        return CommandResult(completed.returncode, completed.stdout, completed.stderr, None)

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
        started = time.monotonic()
        handlers: list[urllib.request.BaseHandler] = []
        if urllib.parse.urlsplit(url).scheme == "https":
            context = ssl.create_default_context()
            if not verify_tls:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            elif ca_file:
                context.load_verify_locations(cafile=ca_file)
            handlers.append(urllib.request.HTTPSHandler(context=context))
        if not follow_redirects:
            handlers.append(_NoRedirect())
        opener = urllib.request.build_opener(*handlers)
        request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read(65536)
                status = getattr(response, "status", None)
                return HttpResponse(status, body, None, _elapsed(started))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(65536)
            except (OSError, ValueError):
                body = b""
            return HttpResponse(exc.code, body, None, _elapsed(started))
        except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError, ValueError) as exc:
            return HttpResponse(None, b"", clip(exc), _elapsed(started))

    def tcp_connect(self, host: str, port: int, timeout: float) -> tuple[bool, str | None]:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, None
        except OSError as exc:
            return False, clip(exc)


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()
