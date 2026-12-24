"""Timestamped run folders. Every intermediate file and report lives inside one."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import yaml

from . import config, fsutil
from .paths import DEFAULT_RUNS_DIR

SUBDIRS = ["staging", "cache", "evaluations", "audits", "outputs", "backups", "logs",
           "judge", "config_snapshot"]


class RunError(RuntimeError):
    pass


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Run:
    def __init__(self, path):
        self.path = Path(os.path.abspath(str(path)))
        if not fsutil.exists(self.path / "run.json"):
            raise RunError(f"Not a run folder (run.json missing): {self.path}")

    @classmethod
    def create(cls, label: str, runs_dir=None, forbidden_root=None) -> "Run":
        runs_dir = Path(os.path.abspath(str(runs_dir or DEFAULT_RUNS_DIR)))
        if forbidden_root and fsutil.is_within(runs_dir, forbidden_root):
            raise RunError(
                f"The runs folder {runs_dir} is inside the learner folder {forbidden_root}. "
                "Choose another --runs-dir so learner files are never written to.")
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        base = f"{stamp}_{fsutil.slug(label)[:40]}"
        path, counter = runs_dir / base, 1
        while fsutil.exists(path):
            counter += 1
            path = runs_dir / f"{base}-{counter}"
        for sub in SUBDIRS:
            fsutil.ensure_dir(path / sub)
        fsutil.write_json(path / "run.json", {
            "schema_version": 1, "run_id": path.name, "label": label,
            "created": now(), "stages": {}})
        return cls(path)

    def __truediv__(self, other) -> Path:
        return self.path / other

    @property
    def meta(self) -> dict:
        return fsutil.read_json(self.path / "run.json")

    def update_meta(self, **values) -> None:
        meta = self.meta
        meta.update(values)
        fsutil.write_json(self.path / "run.json", meta)

    def record_stage(self, name: str, status: str, **info) -> None:
        meta = self.meta
        meta["stages"][name] = {"status": status, "at": now(), **info}
        fsutil.write_json(self.path / "run.json", meta)
        self.log(f"{name}: {status}")

    def log(self, message: str) -> None:
        with open(fsutil.lp(self.path / "logs" / "run.log"), "a", encoding="utf-8") as fh:
            fh.write(f"{now()}  {message}\n")

    # ------------------------------------------------------------- configs --
    def resolve_config(self, kind: str, override=None) -> dict:
        """CLI override, else the copy already used by this run, else the shipped default.
        The effective config is saved so a run can always be reproduced."""
        snapshot = self.path / "config_snapshot" / f"{kind}.yaml"
        if override:
            data = config.load_config(kind, override)
        elif fsutil.exists(snapshot):
            return config.load_data(snapshot)
        else:
            data = config.load_config(kind)
        self.save_snapshot(kind, data)
        return data

    def save_snapshot(self, kind: str, data) -> None:
        fsutil.write_text(self.path / "config_snapshot" / f"{kind}.yaml",
                          yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    def resolve_units(self, unit_paths=None) -> list:
        folder = self.path / "config_snapshot" / "units"
        if unit_paths:
            specs = [config.load_unit_spec(p) for p in unit_paths]
            codes = [s["unit_code"] for s in specs]
            if len(set(codes)) != len(codes):
                raise config.ConfigError(f"The same unit code was supplied twice: {codes}")
            for spec in specs:
                fsutil.write_json(folder / f"{fsutil.slug(spec['unit_code'])}.json", spec)
            return specs
        if not fsutil.exists(folder):
            return []
        return [fsutil.read_json(folder / n) for n in sorted(os.listdir(fsutil.lp(folder)))]

    # ------------------------------------------------------------ evidence --
    def load_manifest(self) -> dict:
        path = self.path / "input_manifest.json"
        if not fsutil.exists(path):
            raise RunError("input_manifest.json not found. Run ingest_extract first.")
        return fsutil.read_json(path)

    def load_evidence(self) -> list:
        path = self.path / "cache" / "extracted_evidence.jsonl"
        if not fsutil.exists(path):
            raise RunError("cache/extracted_evidence.jsonl not found. Run ingest_extract first.")
        return fsutil.read_jsonl(path)
