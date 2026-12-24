"""Shared command-line behaviour and exit codes."""
import sys

from . import config, runs, schemas

OK, ERROR, USAGE, PENDING, APPROVAL, SELECTION = 0, 1, 2, 3, 4, 5


def guard(action) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # old Windows code pages
    try:
        return action()
    except (config.ConfigError, runs.RunError, schemas.SchemaError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return USAGE
