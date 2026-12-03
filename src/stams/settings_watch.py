"""Detecting edits to the settings file made outside the service."""

import hashlib
from pathlib import Path
from typing import NamedTuple


class FileStamp(NamedTuple):
    """What the settings file looked like when it was last examined."""

    mtime_ns: int
    size: int
    sha256: str


UNREADABLE = FileStamp(-1, -1, "")
"""Stamp recorded for a settings file that exists but could not be read."""


def stamp_file(path: Path, previous: FileStamp | None = None) -> FileStamp | None:
    """Return the modification time, size, and SHA-256 of ``path``, or None if absent.

    When the modification time and size match ``previous`` the file is not read again
    and ``previous`` is returned.

    Args:
        path: File to examine.
        previous: An earlier stamp of the same file.

    Raises:
        OSError: The file exists but cannot be examined, for example for lack of
            permission.
    """
    try:
        stat = path.stat()
        if previous is not None and (stat.st_mtime_ns, stat.st_size) == previous[:2]:
            return previous
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None
    return FileStamp(stat.st_mtime_ns, stat.st_size, digest)


def same_content(first: FileStamp | None, second: FileStamp | None) -> bool:
    """Return True when both stamps describe the same bytes, or both files are absent."""
    if first is None or second is None:
        return first is second
    return first.sha256 == second.sha256
