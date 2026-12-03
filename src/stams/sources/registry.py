"""Plugin discovery through entry points."""

from importlib.metadata import entry_points

RADIOS = "stams.radios"
ROTATORS = "stams.rotators"
ELEMENT_SOURCES = "stams.element_sources"
TRANSPONDER_SOURCES = "stams.transponder_sources"
TELEMETRY_SOURCES = "stams.telemetry_sources"


class PluginNotFound(KeyError):  # noqa: N818 - name fixed by the plugin interface
    """No plugin with the requested name is registered in the group."""


def load_plugins(group: str) -> dict[str, type]:
    """Load every plugin registered under an entry-point group.

    Args:
        group: Entry-point group name.

    Returns:
        Mapping of entry-point name to the loaded object.
    """
    return {ep.name: ep.load() for ep in entry_points(group=group)}


def get_plugin(group: str, name: str) -> type:
    """Load one plugin by name.

    Args:
        group: Entry-point group name.
        name: Entry-point name.

    Returns:
        The loaded plugin class.

    Raises:
        PluginNotFound: If the group has no plugin with that name.
    """
    plugins = load_plugins(group)
    if name not in plugins:
        raise PluginNotFound(
            f"no plugin named {name!r} in group {group!r}; available: {sorted(plugins)}"
        )
    return plugins[name]
