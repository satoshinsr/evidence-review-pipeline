"""Validate component inputs and outputs against schemas/*.schema.json."""
from __future__ import annotations

from functools import lru_cache

import jsonschema

from . import fsutil
from .paths import SCHEMA_DIR


class SchemaError(ValueError):
    pass


@lru_cache(maxsize=None)
def _validator(name: str):
    schema = fsutil.read_json(SCHEMA_DIR / f"{name}.schema.json")
    return jsonschema.Draft202012Validator(schema)


def validate(data, name: str, source: str = "") -> None:
    errors = sorted(_validator(name).iter_errors(data), key=lambda e: list(map(str, e.path)))
    if errors:
        lines = [
            f"  {'/'.join(map(str, e.path)) or '(root)'}: {e.message[:300]}" for e in errors[:8]
        ]
        where = f" in {source}" if source else ""
        raise SchemaError(f"Does not match the '{name}' schema{where}:\n" + "\n".join(lines))
