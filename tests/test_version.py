"""Tests for package version metadata."""

import tomllib
from pathlib import Path

import stams


def test_version_matches_pyproject() -> None:
    """The package version comes from the installed metadata, which mirrors pyproject."""
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text())["project"]["version"]
    assert stams.__version__ == expected
