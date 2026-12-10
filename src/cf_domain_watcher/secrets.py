"""Load secret settings from files named by ``CFDW_<FIELD>_FILE`` variables.

Exports ``FileEnvSource``. Docker and Kubernetes mount secrets as files, so a value can be
supplied as ``CFDW_CF_API_TOKEN_FILE=/run/secrets/cf_token`` instead of living in the environment.
"""

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsError

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

__all__: list[str] = ["FileEnvSource"]


class FileEnvSource(PydanticBaseSettingsSource):
    """Read the listed fields from the files their ``_FILE`` variables name."""

    def __init__(
        self, settings_cls: type[BaseSettings], fields: frozenset[str], *, prefix: str
    ) -> None:
        super().__init__(settings_cls)
        self._fields = fields
        self._prefix = prefix

    def get_field_value(
        self,
        field: FieldInfo,  # noqa: ARG002 (required by the base class)
        field_name: str,
    ) -> tuple[Any, str, bool]:
        """Return the file contents for ``field_name``, or ``None`` when no ``_FILE`` is set."""
        variable = f"{self._prefix}{field_name}_FILE".upper()
        path = os.environ.get(variable)
        if not path:
            return None, field_name, False
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise SettingsError(f"{variable}: cannot read {path}: {e.strerror}") from e
        if not value:
            raise SettingsError(f"{variable}: {path} is empty")
        return value, field_name, False

    def __call__(self) -> dict[str, Any]:
        """Return the values of every secret field that has a readable ``_FILE``."""
        values: dict[str, Any] = {}
        for name in self._fields:
            value, _, _ = self.get_field_value(self.settings_cls.model_fields[name], name)
            if value is not None:
                values[name] = value
        return values
