"""Find EVERY unit spec that belongs to a qualification."""
from __future__ import annotations

import os
import re
from pathlib import Path

from ..core import config

SPEC_SUFFIXES = (".yaml", ".yml", ".json", ".md", ".markdown")


def _normal(name: str) -> str:
    return re.sub(r"\s+", " ", str(name)).strip().casefold()


def _without_number(name: str) -> str:
    """'Sample Certificate (000/0000/0)' -> 'sample certificate'."""
    return re.sub(r"\s*\([^()]*\d[^()]*\)$", "", _normal(name))


def spec_files(folder: Path, exclude_folders) -> list:
    """Unit spec files in the folder and its sub-folders, skipping excluded folder names."""
    found = []
    for root, directories, files in os.walk(folder):
        directories[:] = sorted(d for d in directories
                                if not any(re.search(p, d, re.I) for p in exclude_folders))
        found += [Path(root) / f for f in files
                  if Path(f).suffix.lower() in SPEC_SUFFIXES and f.lower() != "readme.md"]
    return sorted(found)


def discover(units_dir, name: str, exclude_folders=None) -> dict:
    """Return {"qualification", "units": [(path, spec)], "without_qualification": [names],
    "unreadable": [text], "beside": [names]}.

    A unit can only match if its file names the qualification. An unreadable file stops the
    run if it mentions the requested name, or sits in the same sub-folder as units that
    match (the picture would be incomplete). Other unreadable files are only reported.
    "beside" lists readable files next to matching units that were NOT included.
    """
    folder = Path(units_dir)
    if not folder.is_dir():
        raise config.ConfigError(f"Units folder not found: {folder}")
    if exclude_folders is None:
        exclude_folders = config.load_config("qualifications")["exclude_folders"]

    def label(path):
        return path.relative_to(folder).as_posix()

    loaded, broken = [], []
    for path in spec_files(folder, exclude_folders):
        try:
            loaded.append((path, config.load_unit_spec(path)))
        except (config.ConfigError, ValueError) as exc:
            reason = str(exc).splitlines()[0].replace(str(path), path.name)[:200]
            broken.append((path, f"{label(path)}: {reason}"))
    named = [(p, s) for p, s in loaded if str(s.get("qualification", "")).strip()]
    matched = [(p, s) for p, s in named if _normal(s["qualification"]) == _normal(name)]
    if not matched:
        loose = {_normal(s["qualification"]) for _, s in named
                 if _without_number(s["qualification"]) == _without_number(name)}
        if len(loose) == 1:
            matched = [(p, s) for p, s in named if _normal(s["qualification"]) in loose]

    # Sub-folders that hold this qualification's units (never the top level, which is mixed).
    own_folders = {p.parent for p, _ in matched if p.parent != folder}
    belonging = [note for path, note in broken
                 if path.parent in own_folders
                 or _without_number(name) in _normal(path.read_text(encoding="utf-8", errors="replace"))]
    if belonging:
        raise config.ConfigError(
            "These unit files belong with this qualification but do not load, so not every unit can be "
            "checked:\n  " + "\n  ".join(belonging))
    without = [label(p) for p, s in loaded if not str(s.get("qualification", "")).strip()]
    if not matched:
        available = sorted({s["qualification"] for _, s in named})
        raise config.ConfigError(
            f"No unit in {folder} has qualification '{name}'. Available:\n  "
            + ("\n  ".join(available) or "(none)")
            + f"\n{len(without)} unit file(s) name no qualification and can never be matched; "
              f"{len(broken)} cannot be read.")
    codes = [s["unit_code"] for _, s in matched]
    repeated = sorted({c for c in codes if codes.count(c) > 1})
    if repeated:
        raise config.ConfigError(
            f"More than one spec for unit code(s) {repeated}: "
            + ", ".join(label(p) for p, s in matched if s["unit_code"] in repeated))
    included = {p for p, _ in matched}
    beside = [label(p) for p, _ in loaded if p.parent in own_folders and p not in included]
    matched.sort(key=lambda item: item[1]["unit_code"])
    return {"qualification": matched[0][1]["qualification"], "units": matched,
            "without_qualification": without, "unreadable": [note for _, note in broken],
            "beside": beside}
