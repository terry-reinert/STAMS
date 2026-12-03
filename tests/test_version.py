"""Tests for package version metadata."""

import re

import stams


def test_version_is_semver() -> None:
    """The package exposes a MAJOR.MINOR.PATCH version string."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", stams.__version__)
