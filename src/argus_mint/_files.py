"""Reading a reviewed file: one YAML or JSON document, checked by its model."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError


def read_model[M: BaseModel](
    path: Path, model: type[M], error: type[Exception], parse: Callable[[str], Any] = yaml.safe_load
) -> M:
    """The ``model`` in ``path``. Whatever is wrong with the file is an ``error`` that names it."""
    try:
        raw = parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as e:  # ValueError: not UTF-8, not JSON, or an impossible YAML date
        raise error(f"{path}: can't be read: {e}") from e
    if not isinstance(raw, dict):
        raise error(f"{path}: expected a mapping at the top level")
    try:
        return model.model_validate(raw)
    except ValidationError as e:
        raise error(f"{path}: {e}") from e
