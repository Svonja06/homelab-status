import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PRIVATE_V4 = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)
CGNAT = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
ULA = re.compile(r"\b(?:fc|fd)[0-9a-f]{2}:[0-9a-f:]+\b", re.IGNORECASE)
TS_NET = re.compile(r"[\w.-]+\.ts\.net", re.IGNORECASE)
FORBIDDEN = (
    "IUseArchBTW",
    "BEGIN PRIVATE KEY",
    "BEGIN RSA PRIVATE KEY",
    "BEGIN OPENSSH PRIVATE KEY",
    "api.ipify.org",
    "ghp_",
    "github_pat_",
    "xoxb-",
    "xoxp-",
    "AKIA",
)


def _files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix in {".pyc"}:
            continue
        if path.name == "test_scrub.py":
            continue
        yield path


def test_the_tree_has_no_personal_infrastructure_identifiers():
    failures: list[str] = []
    for path in _files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        relative = path.relative_to(ROOT)
        if EMAIL.search(text):
            failures.append(f"{relative}: email address")
        if PRIVATE_V4.search(text):
            failures.append(f"{relative}: private IPv4")
        if CGNAT.search(text):
            failures.append(f"{relative}: carrier-grade NAT address")
        if ULA.search(text):
            failures.append(f"{relative}: unique-local IPv6")
        for match in TS_NET.finditer(text):
            if not match.group(0).lower().endswith("example.ts.net"):
                failures.append(f"{relative}: tailnet name {match.group(0)}")
        for literal in FORBIDDEN:
            if literal in text:
                failures.append(f"{relative}: forbidden literal {literal}")
        if "shell=True" in text or "shell = True" in text:
            failures.append(f"{relative}: shell=True")
    assert failures == []
