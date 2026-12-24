"""Load config files (YAML/JSON) and unit specifications (YAML/JSON/Markdown)."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import fsutil, schemas
from .paths import CONFIG_DIR


class ConfigError(ValueError):
    pass


def load_data(path) -> dict:
    path = Path(path)
    if not fsutil.exists(path):
        raise ConfigError(f"File not found: {path}")
    try:
        data = yaml.safe_load(fsutil.read_text(path))  # YAML is a superset of JSON
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot parse {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    return data


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value  # lists and scalars replace
    return out


def _load_extended(path: Path, seen: set) -> dict:
    resolved = path.resolve()
    if resolved in seen:
        raise ConfigError(f"Circular 'extends' at {path}")
    seen.add(resolved)
    data = load_data(path)
    parent = data.pop("extends", None)
    if parent:
        data = deep_merge(_load_extended(resolved.parent / parent, seen), data)
    return data


def load_config(kind: str, path=None) -> dict:
    """Shipped config/<kind>.yaml, overridden by `path` when one is given."""
    base = load_data(CONFIG_DIR / f"{kind}.yaml")
    if path:
        base = deep_merge(base, _load_extended(Path(path), set()))
    return base


def load_learners(path) -> list:
    """Optional roster: maps folder names to display names, or excludes folders."""
    if not path:
        return []
    data = load_data(path)
    schemas.validate(data, "learners", str(path))
    return data["learners"]


# ---------------------------------------------------------------- unit specs --

def load_unit_spec(path) -> dict:
    path = Path(path)
    if path.suffix.lower() in (".md", ".markdown"):
        if not fsutil.exists(path):
            raise ConfigError(f"File not found: {path}")
        spec = parse_markdown_spec(fsutil.read_text(path), str(path))
    else:
        spec = load_data(path)
    for outcome in spec.get("learning_outcomes") or []:
        outcome["id"] = str(outcome.get("id", ""))
        for criterion in outcome.get("criteria") or []:
            criterion["id"] = str(criterion.get("id", ""))
    schemas.validate(spec, "unit_spec", str(path))
    ids = [c["id"] for _, c in iter_criteria(spec)]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ConfigError(f"{path}: duplicate criterion ids {duplicates}")
    return spec


def parse_markdown_spec(text: str, source: str = "") -> dict:
    """
    ---
    unit_code: X/000/0000
    title: Unit title
    ---
    ## LO1: Learning outcome title
    - AC 1.1: Criterion text
      - guidance: optional note for the marker
      - indicators: word, phrase, another
    """
    match = re.match(r"\s*---\s*\n(.*?)\n---\s*\n(.*)", text, re.S)
    if not match:
        raise ConfigError(f"{source}: a Markdown unit spec must start with a --- front matter block")
    spec = yaml.safe_load(match.group(1)) or {}
    outcomes, outcome, criterion = [], None, None
    for number, line in enumerate(match.group(2).split("\n"), 1):
        line = line.rstrip()
        if not line.strip():
            continue
        heading = re.match(r"#{2,4}\s*(LO\s*\d+)\s*[:\-–.]?\s*(.*)", line, re.I)
        item = re.match(r"\s*[-*]\s*(?:\*\*)?AC\s*([\d.]+\d)(?:\*\*)?\s*[:\-–]?\s*(.+)", line, re.I)
        extra = re.match(r"\s+[-*]\s*(guidance|indicators)\s*:\s*(.+)", line, re.I)
        if heading:
            outcome = {"id": heading.group(1).replace(" ", "").upper(),
                       "title": heading.group(2).strip(), "criteria": []}
            outcomes.append(outcome)
            criterion = None
        elif item:
            if outcome is None:
                raise ConfigError(f"{source}: AC {item.group(1)} appears before any '## LO' heading")
            criterion = {"id": item.group(1), "text": item.group(2).strip()}
            outcome["criteria"].append(criterion)
        elif extra and criterion is not None:
            key, value = extra.group(1).lower(), extra.group(2).strip()
            criterion[key] = ([v.strip() for v in value.split(",") if v.strip()]
                              if key == "indicators" else value)
        elif re.match(r"\s*[-*]\s*(?:\*\*)?AC", line, re.I):
            # Never drop a criterion silently.
            raise ConfigError(f"{source}: could not read criterion line {number}: {line.strip()}")
    spec["learning_outcomes"] = outcomes
    return spec


def iter_criteria(spec: dict):
    for outcome in spec["learning_outcomes"]:
        for criterion in outcome["criteria"]:
            yield outcome, criterion
