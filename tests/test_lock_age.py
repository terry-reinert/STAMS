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


def _pyproject(*pins: str) -> str:
    quoted = ", ".join(f'"{pin}"' for pin in pins)
    return f"[tool.uv]\nconstraint-dependencies = [{quoted}]\n"


def test_stale_constraints_names_pins_older_than_cooldown():
    pyproject = _pyproject("old==1.0.0", "fresh==2.0.0", "Mixed==3.0.0")

    stale = lock_age.stale_constraints(pyproject, LOCK, NOW, 7)

    assert [(name, version) for name, version, _ in stale] == [("old", "1.0.0")]


def test_stale_constraint_boundary_is_exact_age():
    pyproject = _pyproject("old==1.0.0")

    assert lock_age.stale_constraints(pyproject, LOCK, NOW, 30)
    assert not lock_age.stale_constraints(pyproject, LOCK, NOW, 31)


def test_stale_constraints_match_normalized_names():
    lock = LOCK.replace('name = "old"', 'name = "old-pkg"')

    stale = lock_age.stale_constraints(_pyproject("Old_Pkg==1.0.0"), lock, NOW, 7)

    assert [name for name, _, _ in stale] == ["Old_Pkg"]


def test_no_constraints_means_nothing_stale():
    assert lock_age.stale_constraints("[tool.uv]\n", LOCK, NOW, 7) == []
    assert lock_age.stale_constraints("", LOCK, NOW, 7) == []


def test_constraint_that_is_not_an_exact_pin_is_an_error():
    with pytest.raises(ValueError, match="not an exact name==version pin"):
        lock_age.stale_constraints(_pyproject("old>=1.0"), LOCK, NOW, 7)


def test_constraint_missing_from_lock_is_an_error():
    with pytest.raises(ValueError, match="matches no release"):
        lock_age.stale_constraints(_pyproject("old==9.9.9"), LOCK, NOW, 7)


OLD_ONLY_LOCK = (
    LOCK[: LOCK.index('[[package]]\nname = "fresh"')]
    + LOCK[LOCK.index('[[package]]\nname = "old"') : LOCK.index('[[package]]\nname = "mixed"')]
)


def _run_main(tmp_path, monkeypatch, capsys, lock, pyproject, *flags):
    lock_path = tmp_path / "uv.lock"
    lock_path.write_text(lock)
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(pyproject)
    argv = ["lock_age", "--lock", str(lock_path), "--pyproject", str(pyproject_path), *flags]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(lock_age, "datetime", _FrozenDatetime)
    return lock_age.main(), capsys.readouterr().out


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


def test_main_reports_stale_pin_without_failing_by_default(tmp_path, monkeypatch, capsys):
    code, out = _run_main(tmp_path, monkeypatch, capsys, OLD_ONLY_LOCK, _pyproject("old==1.0.0"))

    assert code == 0
    assert "constraint old==1.0.0" in out
    assert "drop it" in out


def test_main_fails_on_stale_pin_only_with_flag(tmp_path, monkeypatch, capsys):
    code, _ = _run_main(
        tmp_path,
        monkeypatch,
        capsys,
        OLD_ONLY_LOCK,
        _pyproject("old==1.0.0"),
        "--fail-on-stale-constraints",
    )

    assert code == 1


def test_main_passes_with_flag_when_there_are_no_pins(tmp_path, monkeypatch, capsys):
    code, out = _run_main(
        tmp_path, monkeypatch, capsys, OLD_ONLY_LOCK, "", "--fail-on-stale-constraints"
    )

    assert code == 0
    assert "constraint" not in out


@pytest.mark.parametrize("flags", [(), ("--fail-on-stale-constraints",)])
def test_main_fails_on_young_package_with_or_without_flag(tmp_path, monkeypatch, capsys, flags):
    young_lock = LOCK[: LOCK.index('[[package]]\nname = "old"')]

    code, out = _run_main(tmp_path, monkeypatch, capsys, young_lock, "", *flags)

    assert code == 1
    assert "fresh==2.0.0" in out


def test_main_reports_a_bad_pin_and_fails(tmp_path, monkeypatch, capsys):
    code, out = _run_main(tmp_path, monkeypatch, capsys, OLD_ONLY_LOCK, _pyproject("old>=1.0"))

    assert code == 1
    assert "not an exact name==version pin" in out


def test_main_names_each_young_package(tmp_path, monkeypatch, capsys):
    code, out = _run_main(tmp_path, monkeypatch, capsys, LOCK, "")

    assert code == 1
    assert [line.split(" uploaded")[0] for line in out.splitlines()] == [
        "fresh==2.0.0",
        "mixed==3.0.0",
    ]
    assert all("under 7 days" in line for line in out.splitlines())


def test_main_exits_zero_and_prints_nothing_when_all_are_old_enough(tmp_path, monkeypatch, capsys):
    code, out = _run_main(tmp_path, monkeypatch, capsys, OLD_ONLY_LOCK, "", "--min-days", "7")

    assert code == 0
    assert out == ""
