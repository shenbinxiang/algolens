"""Tests for release version metadata validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.check_release_version import validate_release_metadata


def _write_release_files(root: Path, version: str, changelog_version: str) -> None:
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## [{changelog_version}]\n",
        encoding="utf-8",
    )


def test_validate_release_metadata_accepts_matching_version_and_tag(
    tmp_path: Path,
) -> None:
    _write_release_files(tmp_path, "0.2.0", "0.2.0")

    assert validate_release_metadata(tmp_path, "v0.2.0") == "0.2.0"


def test_validate_release_metadata_rejects_invalid_semver(tmp_path: Path) -> None:
    _write_release_files(tmp_path, "v0.2", "v0.2")

    with pytest.raises(ValueError, match="语义化版本"):
        validate_release_metadata(tmp_path)


def test_validate_release_metadata_rejects_missing_changelog_version(
    tmp_path: Path,
) -> None:
    _write_release_files(tmp_path, "0.2.0", "0.1.0")

    with pytest.raises(ValueError, match="缺少版本章节"):
        validate_release_metadata(tmp_path)


def test_validate_release_metadata_rejects_mismatched_tag(tmp_path: Path) -> None:
    _write_release_files(tmp_path, "0.2.0", "0.2.0")

    with pytest.raises(ValueError, match="必须等于"):
        validate_release_metadata(tmp_path, "v0.2.1")
