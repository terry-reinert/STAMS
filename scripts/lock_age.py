"""Fail when any package in uv.lock was published inside the cooldown window."""

import argparse
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parent.parent / "uv.lock"
LOCAL_SOURCES = ("editable", "virtual")


def _upload_times(package: dict) -> list[datetime]:
    artifacts = list(package.get("wheels", []))
    if "sdist" in package:
        artifacts.append(package["sdist"])
    return [datetime.fromisoformat(a["upload-time"]) for a in artifacts if "upload-time" in a]


def young_packages(lock_text: str, now: datetime, min_days: int) -> list[tuple[str, str, datetime]]:
    """Find locked packages whose newest artifact is younger than the cooldown.

    Args:
        lock_text: Contents of a ``uv.lock`` file.
        now: Current time, timezone-aware.
        min_days: Minimum age in days a package's newest artifact must have.

    Returns:
        ``(name, version, newest upload time)`` for each package that is too young.
        The project itself, recognised by its local source, is skipped.

    Raises:
        ValueError: A non-local package carries no upload time, so its age is unknown.
    """
    cutoff = now - timedelta(days=min_days)
    young = []
    for package in tomllib.loads(lock_text).get("package", []):
        if any(kind in package.get("source", {}) for kind in LOCAL_SOURCES):
            continue
        times = _upload_times(package)
        if not times:
            raise ValueError(
                f"{package['name']} {package.get('version', '?')} has no upload-time in the "
                "lock file, so its age cannot be checked; install it from a registry"
            )
        newest = max(times)
        if newest > cutoff:
            young.append((package["name"], package["version"], newest))
    return young


def main() -> int:
    """Check uv.lock against the cooldown and report young packages.

    Returns:
        Process exit code: 1 when any package is too young, otherwise 0.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-days", type=int, default=7, help="required age in days")
    parser.add_argument("--lock", type=Path, default=LOCK_PATH, help="path to uv.lock")
    args = parser.parse_args()
    young = young_packages(args.lock.read_text(encoding="utf-8"), datetime.now(UTC), args.min_days)
    for name, version, newest in young:
        print(f"{name}=={version} uploaded {newest:%Y-%m-%d %H:%M} UTC, under {args.min_days} days")
    return 1 if young else 0


if __name__ == "__main__":
    sys.exit(main())
