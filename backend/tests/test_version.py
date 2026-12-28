import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_version_is_the_newest_release_in_the_changelog():
    releases = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.MULTILINE)
    assert (ROOT / "VERSION").read_text().strip() == releases[0]


def test_the_readme_names_the_same_version():
    assert f"badge/version-{(ROOT / 'VERSION').read_text().strip()}-" in (ROOT / "README.md").read_text(encoding="utf-8")
