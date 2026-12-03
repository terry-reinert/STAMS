"""Field paths and the settings validation error shared by the API and the CLI."""

from pydantic import BaseModel, ValidationError


def field_path(loc: tuple[str | int, ...]) -> str:
    """Render a pydantic error location as a field path.

    String parts are joined with ``.`` and integer parts become ``[n]``, so
    ``("devices", 0, "driver")`` is ``devices[0].driver``.

    Args:
        loc: Location parts as pydantic reports them.

    Returns:
        The rendered path; empty when ``loc`` is empty.
    """
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else part
    return path


def _join(prefix: str, path: str) -> str:
    if not prefix:
        return path
    if not path:
        return prefix
    return prefix + path if path.startswith("[") else f"{prefix}.{path}"


class FieldError(BaseModel):
    """One problem with one field.

    Attributes:
        field: Path of the offending field, such as ``devices[0].driver``.
        message: Human-readable explanation.
    """

    field: str
    message: str


class ConfigError(Exception):
    """Settings could not be loaded or are invalid.

    Attributes:
        errors: Every problem found, in the order found.
    """

    def __init__(self, errors: list[FieldError]) -> None:
        """Create the error.

        Args:
            errors: At least one problem.
        """
        if not errors:
            msg = "ConfigError needs at least one FieldError"
            raise ValueError(msg)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in errors))
        self.errors = errors

    @classmethod
    def of(cls, field: str, message: str) -> ConfigError:
        """Create an error for a single field."""
        return cls([FieldError(field=field, message=message)])

    @classmethod
    def from_validation(cls, err: ValidationError, prefix: str = "") -> ConfigError:
        """Collect every pydantic error, with ``prefix`` placed before each location.

        Args:
            err: The validation failure.
            prefix: Path of the value that was validated, or empty for the root.
        """
        errors = []
        for item in err.errors():
            path = field_path(item["loc"])
            errors.append(FieldError(field=_join(prefix, path), message=item["msg"]))
        return cls(errors)

    @property
    def field(self) -> str:
        """Field path of the first error."""
        return self.errors[0].field

    @property
    def message(self) -> str:
        """Message of the first error."""
        return self.errors[0].message
