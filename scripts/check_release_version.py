"""Validate AlgoLens release version metadata."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def validate_release_metadata(repository_root: Path, tag: str | None = None) -> str:
    """Return the current version after validating version and changelog metadata."""
    version_path = repository_root / "VERSION"
    changelog_path = repository_root / "CHANGELOG.md"

    if not version_path.is_file():
        raise ValueError("VERSION 文件不存在。")
    if not changelog_path.is_file():
        raise ValueError("CHANGELOG.md 文件不存在。")

    version = version_path.read_text(encoding="utf-8").strip()
    if not SEMVER_PATTERN.fullmatch(version):
        raise ValueError(f"VERSION 不是合法语义化版本：{version!r}")

    changelog = changelog_path.read_text(encoding="utf-8")
    if f"## [{version}]" not in changelog:
        raise ValueError(f"CHANGELOG.md 缺少版本章节：[{version}]")

    if tag is not None and tag != f"v{version}":
        raise ValueError(f"Git tag {tag!r} 必须等于 'v{version}'。")

    return version


def main() -> int:
    """Validate repository release metadata from the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="可选 Git tag，例如 v0.2.0。")
    args = parser.parse_args()

    repository_root = Path(__file__).resolve().parents[1]
    version = validate_release_metadata(repository_root, args.tag)
    print(f"release_version={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
