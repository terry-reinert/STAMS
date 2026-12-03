from importlib.metadata import EntryPoint

import pytest

from stams.sources import registry
from stams.sources.registry import (
    ELEMENT_SOURCES,
    PluginNotFound,
    get_plugin,
    load_plugins,
)


class DummySource:
    name = "dummy"


@pytest.fixture(autouse=True)
def fake_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [EntryPoint("dummy", f"{__name__}:DummySource", ELEMENT_SOURCES)]

    def fake(*, group: str) -> list[EntryPoint]:
        return [ep for ep in eps if ep.group == group]

    monkeypatch.setattr(registry, "entry_points", fake)


def test_group_names() -> None:
    assert registry.RADIOS == "stams.radios"
    assert registry.ROTATORS == "stams.rotators"
    assert registry.TRANSPONDER_SOURCES == "stams.transponder_sources"
    assert registry.TELEMETRY_SOURCES == "stams.telemetry_sources"


def test_load_plugins_returns_registered_names() -> None:
    assert load_plugins(ELEMENT_SOURCES) == {"dummy": DummySource}


def test_load_plugins_empty_group() -> None:
    assert load_plugins(registry.RADIOS) == {}


def test_get_plugin_returns_class() -> None:
    assert get_plugin(ELEMENT_SOURCES, "dummy") is DummySource


def test_unknown_plugin_raises() -> None:
    with pytest.raises(PluginNotFound) as info:
        get_plugin(ELEMENT_SOURCES, "nope")
    assert "no plugin named 'nope' in group 'stams.element_sources'; available: ['dummy']" in str(
        info.value.args[0]
    )


def test_get_plugin_loads_only_the_matching_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [
        EntryPoint("broken", "no_such_module_xyz:Thing", ELEMENT_SOURCES),
        EntryPoint("dummy", f"{__name__}:DummySource", ELEMENT_SOURCES),
    ]
    monkeypatch.setattr(registry, "entry_points", lambda *, group: eps)
    assert get_plugin(ELEMENT_SOURCES, "dummy") is DummySource


def test_get_plugin_wraps_load_failure_naming_plugin_and_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eps = [EntryPoint("broken", "no_such_module_xyz:Thing", ELEMENT_SOURCES)]
    monkeypatch.setattr(registry, "entry_points", lambda *, group: eps)
    with pytest.raises(PluginNotFound) as info:
        get_plugin(ELEMENT_SOURCES, "broken")
    message = str(info.value.args[0])
    assert "'broken'" in message
    assert "'stams.element_sources'" in message
    assert isinstance(info.value.__cause__, ModuleNotFoundError)


def test_load_plugins_wraps_broken_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [
        EntryPoint("dummy", f"{__name__}:DummySource", ELEMENT_SOURCES),
        EntryPoint("broken", "no_such_module_xyz:Thing", ELEMENT_SOURCES),
    ]
    monkeypatch.setattr(registry, "entry_points", lambda *, group: eps)
    with pytest.raises(PluginNotFound) as info:
        load_plugins(ELEMENT_SOURCES)
    message = str(info.value.args[0])
    assert "'broken'" in message
    assert "'stams.element_sources'" in message
    assert isinstance(info.value.__cause__, ModuleNotFoundError)


def test_plugin_names_loads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [EntryPoint("broken", "no_such_module_xyz:Thing", ELEMENT_SOURCES)]
    monkeypatch.setattr(registry, "entry_points", lambda *, group: eps)
    assert registry.plugin_names(ELEMENT_SOURCES) == ["broken"]
