"""Tests for the settings-file stamps."""

import hashlib
from pathlib import Path

import pytest

from stams.settings_watch import same_content, stamp_file, stamp_written


def test_stamp_written_uses_the_written_bytes(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_bytes(b"first")
    stamp = stamp_written(path, b"first")
    assert stamp.size == 5
    assert stamp.sha256 == hashlib.sha256(b"first").hexdigest()
    assert same_content(stamp, stamp_file(path))


def test_stamp_written_ignores_what_is_on_disk_now(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_bytes(b"external")
    assert not same_content(stamp_written(path, b"ours"), stamp_file(path))


def test_stamp_written_survives_a_stat_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "stams.toml"
    path.write_bytes(b"ours")

    def refuse(self: Path, **_: object) -> object:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "stat", refuse)
    stamp = stamp_written(path, b"ours")
    assert stamp.mtime_ns == -1
    assert stamp.sha256 == hashlib.sha256(b"ours").hexdigest()
