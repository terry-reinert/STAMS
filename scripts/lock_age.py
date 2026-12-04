"""Fail when any package in uv.lock was published inside the cooldown window."""

import argparse
import re
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parent.parent / "uv.lock"
PYPROJECT_PATH = LOCK_PATH.with_name("pyproject.toml")
LOCAL_SOURCES = ("editable", "virtual")
PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^\s;,]+)\s*$")


def _upload_times(package: dict) -> list[datetime]:
    artifacts = list(package.get("wheels", []))
    if "sdist" in package:
        artifacts.append(package["sdist"])
    return [datetime.fromisoformat(a["upload-time"]) for a in artifacts if "upload-time" in a]


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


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


def stale_constraints(
    pyproject_text: str, lock_text: str, now: datetime, min_days: int
) -> list[tuple[str, str, datetime]]:
    """Find constraint pins whose pinned release is now older than the cooldown.

    Such a pin no longer holds back a young release and can be dropped.

    Args:
        pyproject_text: Contents of ``pyproject.toml``.
        lock_text: Contents of a ``uv.lock`` file.
        now: Current time, timezone-aware.
        min_days: Cooldown in days.

    Returns:
        ``(name, version, newest upload time)`` for each pin older than the cooldown.

    Raises:
        ValueError: A pin is not of the form ``name==version``, or its release is not
            in the lock file, so its upload time is unknown.
    """
    pins = (
        tomllib.loads(pyproject_text)
        .get("tool", {})
        .get("uv", {})
        .get("constraint-dependencies", [])
    )
    uploads = {
        (_normalize(p["name"]), p["version"]): _upload_times(p)
        for p in tomllib.loads(lock_text).get("package", [])
        if "version" in p
    }
    cutoff = now - timedelta(days=min_days)
    stale = []
    for pin in pins:
        match = PIN.match(pin)
        if match is None:
            raise ValueError(f"constraint {pin!r} is not an exact name==version pin")
        name, version = match.groups()
        times = uploads.get((_normalize(name), version))
        if not times:
            raise ValueError(
                f"constraint {pin!r} matches no release with an upload-time in the lock "
                "file; run uv lock or fix the pin"
            )
        newest = max(times)
        if newest <= cutoff:
            stale.append((name, version, newest))
    return stale


def main() -> int:
    """Check uv.lock against the cooldown and report young packages and stale pins.

    Returns:
        Process exit code: 1 when any package is too young, a constraint pin is
        malformed or missing from the lock, or a pin is stale and
        ``--fail-on-stale-constraints`` is given, otherwise 0.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-days", type=int, default=7, help="required age in days")
    parser.add_argument("--lock", type=Path, default=LOCK_PATH, help="path to uv.lock")
    parser.add_argument(
        "--pyproject", type=Path, default=PYPROJECT_PATH, help="path to pyproject.toml"
    )
    parser.add_argument(
        "--fail-on-stale-constraints",
        action="store_true",
        help="exit 1 when a constraint-dependencies pin is older than the cooldown",
    )
    args = parser.parse_args()
    lock_text = args.lock.read_text(encoding="utf-8")
    now = datetime.now(UTC)
    young = young_packages(lock_text, now, args.min_days)
    for name, version, newest in young:
        print(f"{name}=={version} uploaded {newest:%Y-%m-%d %H:%M} UTC, under {args.min_days} days")
    try:
        stale = stale_constraints(
            args.pyproject.read_text(encoding="utf-8"), lock_text, now, args.min_days
        )
    except ValueError as error:
        print(error)
        return 1
    for name, version, newest in stale:
        print(
            f"constraint {name}=={version} uploaded {newest:%Y-%m-%d %H:%M} UTC is past "
            f"{args.min_days} days; drop it from constraint-dependencies"
        )
    return 1 if young or (stale and args.fail_on_stale_constraints) else 0


if __name__ == "__main__":
    sys.exit(main())
