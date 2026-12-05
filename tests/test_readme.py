from pathlib import Path

from tests.test_digest_text import EXPECTED

ROOT = Path(__file__).resolve().parents[1]


def test_readme_includes_the_example_config_and_digest():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    example = (ROOT / "config.example.yaml").read_text(encoding="utf-8").strip()
    assert example in readme
    assert EXPECTED.strip() in readme
    assert "example-host: / is 91.0% full" in readme
    assert "still alerting" in readme
