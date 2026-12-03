import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lock_age.py"
spec = importlib.util.spec_from_file_location("lock_age", SCRIPT)
assert spec is not None and spec.loader is not None
lock_age = importlib.util.module_from_spec(spec)
sys.modules["lock_age"] = lock_age
spec.loader.exec_module(lock_age)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

LOCK = """
version = 1

[[package]]
name = "fresh"
version = "2.0.0"
source = { registry = "https://pypi.org/simple" }
sdist = { upload-time = "2026-12-02T12:00:00Z" }
wheels = [
    { upload-time = "2026-12-02T13:00:00.123Z" },
]

[[package]]
name = "old"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }
sdist = { upload-time = "2026-11-03T12:00:00Z" }
wheels = [
    { upload-time = "2026-11-03T12:00:00Z" },
]

[[package]]
name = "mixed"
version = "3.0.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { upload-time = "2026-10-01T00:00:00Z" },
    { upload-time = "2026-12-01T00:00:00Z" },
]

[[package]]
name = "stams"
version = "0.1.0"
source = { editable = "." }
"""


def test_lock_age_flags_young_packages():
    young = lock_age.young_packages(LOCK, NOW, 7)

    assert [(name, version) for name, version, _ in young] == [
        ("fresh", "2.0.0"),
        ("mixed", "3.0.0"),
    ]


def test_newest_upload_time_is_reported():
    young = {name: newest for name, _, newest in lock_age.young_packages(LOCK, NOW, 7)}

    assert young["fresh"] == datetime(2026, 12, 2, 13, 0, 0, 123000, tzinfo=UTC)
    assert young["mixed"] == datetime(2026, 12, 1, tzinfo=UTC)


def test_threshold_boundary_allows_exact_age():
    names_at_30 = [n for n, _, _ in lock_age.young_packages(LOCK, NOW, 30)]
    names_at_31 = [n for n, _, _ in lock_age.young_packages(LOCK, NOW, 31)]

    assert "old" not in names_at_30
    assert "old" in names_at_31


def test_project_without_upload_times_is_skipped():
    assert "stams" not in [n for n, _, _ in lock_age.young_packages(LOCK, NOW, 10_000)]


def test_registry_package_without_upload_time_is_an_error():
    lock = (
        '[[package]]\nname = "x"\nversion = "1"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )

    with pytest.raises(ValueError, match="x 1 has no upload-time"):
        lock_age.young_packages(lock, NOW, 7)
