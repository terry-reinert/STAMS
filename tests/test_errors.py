import pytest
from pydantic import BaseModel, ValidationError

from stams.errors import ConfigError, FieldError, field_path


@pytest.mark.parametrize(
    ("loc", "expected"),
    [
        (("devices", 0, "driver"), "devices[0].driver"),
        (("roles", "preference", "uplink", 1), "roles.preference.uplink[1]"),
        (("body", "hz"), "body.hz"),
        (("matrix", 1, 2), "matrix[1][2]"),
        ((0, "name"), "[0].name"),
        ((), ""),
    ],
)
def test_field_path(loc: tuple[str | int, ...], expected: str) -> None:
    assert field_path(loc) == expected


class _Item(BaseModel):
    name: str


class _Holder(BaseModel):
    items: list[_Item]
    count: int


def _failure() -> ValidationError:
    with pytest.raises(ValidationError) as info:
        _Holder.model_validate({"items": [{"name": 1}], "count": "x"})
    return info.value


def test_from_validation_collects_every_error() -> None:
    error = ConfigError.from_validation(_failure())
    assert [e.field for e in error.errors] == ["items[0].name", "count"]
    assert error.field == "items[0].name"
    assert error.message == error.errors[0].message
    assert str(error).startswith("items[0].name: ")


def test_from_validation_prefixes_every_location() -> None:
    error = ConfigError.from_validation(_failure(), prefix="devices[2].settings")
    assert [e.field for e in error.errors] == [
        "devices[2].settings.items[0].name",
        "devices[2].settings.count",
    ]


def test_from_validation_with_indexed_root_joins_without_dot() -> None:
    class _Root(BaseModel):
        pass

    with pytest.raises(ValidationError) as info:
        _Root.model_validate("x")
    assert ConfigError.from_validation(info.value, prefix="sources[0].settings").field == (
        "sources[0].settings"
    )


def test_of_builds_one_field_error() -> None:
    assert ConfigError.of("a.b", "bad").errors == [FieldError(field="a.b", message="bad")]


def test_config_error_rejects_an_empty_list() -> None:
    with pytest.raises(ValueError, match="at least one"):
        ConfigError([])
