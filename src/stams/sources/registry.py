"""Plugin discovery through entry points."""

from importlib.metadata import EntryPoint, entry_points

RADIOS = "stams.radios"
ROTATORS = "stams.rotators"
ELEMENT_SOURCES = "stams.element_sources"
TRANSPONDER_SOURCES = "stams.transponder_sources"
TELEMETRY_SOURCES = "stams.telemetry_sources"


class PluginNotFound(KeyError):  # noqa: N818 - name fixed by the plugin interface
    """No plugin with the requested name is registered in the group."""


def _load(entry: EntryPoint, group: str) -> type:
    try:
        return entry.load()
    except Exception as exc:
        msg = f"plugin {entry.name!r} in group {group!r} failed to load: {exc}"
        raise PluginNotFound(msg) from exc


def plugin_names(group: str) -> list[str]:
    """Return the sorted names registered under an entry-point group, loading none."""
    return sorted(entry.name for entry in entry_points(group=group))


def load_plugins(group: str) -> dict[str, type]:
    """Load every plugin registered under an entry-point group.

    Args:
        group: Entry-point group name.

    Returns:
        Mapping of entry-point name to the loaded object.

    Raises:
        PluginNotFound: If any plugin fails to load; the message names it and its
            group, and the original error is the cause.
    """
    return {entry.name: _load(entry, group) for entry in entry_points(group=group)}


def get_plugin(group: str, name: str) -> type:
    """Load one plugin by name, leaving the rest of the group unloaded.

    Args:
        group: Entry-point group name.
        name: Entry-point name.

    Returns:
        The loaded plugin class.

    Raises:
        PluginNotFound: If the group has no plugin with that name, or that plugin
            fails to load.
    """
    for entry in entry_points(group=group):
        if entry.name == name:
            return _load(entry, group)
    raise PluginNotFound(
        f"no plugin named {name!r} in group {group!r}; available: {plugin_names(group)}"
    )
