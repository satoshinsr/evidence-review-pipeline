"""Scan learner folders (read-only), unpack archives, extract and cache evidence.

Outputs in the run folder:
  input_manifest.json             schemas/input_manifest.schema.json
  audits/hygiene_report.json|md   schemas/hygiene_report.schema.json
  cache/extracted_evidence.jsonl  one schemas/evidence_record.schema.json per line
"""
from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path

from ..core import fsutil, mdutil, runs, schemas
from . import archives
from .extractors import extract
from .ocr import OcrEngine

EXTRACTOR_VERSION = "2"  # 2: a .docx whose main part is not word/document.xml is read


class Ingest:
    def __init__(self, run, root: Path, cfg: dict, roster: list, single_name=None, reuse=None):
        self.run, self.root, self.cfg = run, root, cfg
        self.roster = {r["folder"].lower(): r for r in roster}
        self.single_name = single_name
        self.ocr = OcrEngine(cfg["ocr"])
        self.fingerprint = fsutil.sha256_bytes(json.dumps(
            [EXTRACTOR_VERSION, cfg["extraction"], cfg["ocr"], cfg["limits"], self.ocr.available],
            sort_keys=True).encode())[:16]
        self.reuse = self._load_reuse(reuse)
        self.learners, self.files, self.records, self.findings = [], [], [], []
        self.reused = 0

    def _load_reuse(self, previous):
        if not previous:
            return {}
        old = runs.Run(previous)
        if old.load_manifest()["extractor_fingerprint"] != self.fingerprint:
            print("  note: extraction settings changed, so the previous cache is not reused")
            return {}
        return {(r["sha256"], r["ext"]): r for r in old.load_evidence() if r["status"] != "error"}

    # ------------------------------------------------------------- findings --
    def flag(self, kind, severity, path, detail, learner_id=None):
        self.findings.append({"type": kind, "severity": severity, "learner_id": learner_id,
                              "path": path, "detail": detail})

    def check_path(self, absolute: str, shown: str, learner_id):
        limit = self.cfg["hygiene"]["max_path_length"]
        if len(absolute) >= limit:
            self.flag("long_path", "warning", shown,
                      f"full path is {len(absolute)} characters (limit {limit}); "
                      "some Windows apps cannot open it", learner_id)

    def is_temp(self, name: str) -> bool:
        return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in self.cfg["temp_file_patterns"])

    def add_file(self, learner_id, rel, size, role, sha=None, doc_id=None, origin="file", note=""):
        self.files.append({"learner_id": learner_id, "rel_path": rel, "size": size, "sha256": sha,
                           "role": role, "doc_id": doc_id, "origin": origin, "note": note})

    # ------------------------------------------------------------- learners --
    def new_learner(self, source: str, default_name: str):
        entry = self.roster.get(source.lower(), {})
        if entry.get("exclude"):
            return None
        learner = {"learner_id": f"L{len(self.learners) + 1:03d}",
                   "name": entry.get("display_name") or default_name, "source": source,
                   "aliases": list(entry.get("aliases", [])), "document_ids": []}
        if entry.get("learner_id"):
            learner["external_id"] = str(entry["learner_id"])
        if default_name != learner["name"]:
            learner["aliases"].append(default_name)
        self.learners.append(learner)
        return learner

    def discover(self):
        """Yield (learner, [(rel_inside_learner, absolute, rel_from_root)])."""
        ignore = self.cfg["ignore_dirs"]
        everything = list(fsutil.walk_files(self.root, ignore))
        if self.cfg["learner_layout"] == "single_learner":
            learner = self.new_learner(self.root.name, self.single_name or self.root.name)
            if learner:
                yield learner, [(rel, path, rel) for rel, path in everything]
            return
        groups, loose = {}, []
        for rel, path in everything:
            if "/" in rel:
                top, inner = rel.split("/", 1)
                groups.setdefault((top, top), []).append((inner, path, rel))
            elif self.cfg["top_level_archives_are_learners"] and archives.is_archive(rel):
                stem = rel
                for suffix in archives.ARCHIVE_SUFFIXES:
                    if stem.lower().endswith(suffix):
                        stem = stem[: -len(suffix)]
                        break
                groups.setdefault((rel, stem), []).append((rel, path, rel))
            else:
                loose.append((rel, path))
        for source, name in sorted(groups, key=lambda k: k[0].lower()):
            learner = self.new_learner(source, name)
            if learner is None:
                self.flag("excluded_learner", "info", source, "excluded by the learner roster")
                continue
            yield learner, groups[(source, name)]
        for rel, path in loose:
            role = "temp_system" if self.is_temp(rel) else "unassigned"
            self.add_file(None, rel, os.path.getsize(fsutil.lp(path)), role)
            self.flag("temp_system_file" if role == "temp_system" else "unassigned_file",
                      "info" if role == "temp_system" else "action", rel,
                      "loose file not inside any learner folder; it was not evaluated")

    # ------------------------------------------------------------ documents --
    def process(self, learner, rel, path, shown, origin, depth, budget, archive_slot):
        lid = learner["learner_id"]
        name = rel.replace("!/", "/").split("/")[-1]
        size = os.path.getsize(fsutil.lp(path))
        if origin == "file":
            self.check_path(str(path), shown, lid)
        if name.casefold() in {n.casefold() for n in self.cfg.get("exclude_file_names") or []}:
            self.add_file(lid, shown, size, "skipped", origin=origin, note="excluded by name")
            self.flag("excluded_file", "info", shown, "excluded by name (exclude_file_names); not opened", lid)
            return
        if self.is_temp(name):
            self.add_file(lid, shown, size, "temp_system", origin=origin)
            self.flag("temp_system_file", "warning" if name.startswith("~$") else "info", shown,
                      "temporary / system file; ignored (an '~$' file can mean the document is open)", lid)
            return
        stem, ext = os.path.splitext(name)
        inner_ext = os.path.splitext(stem.rstrip("."))[1]
        if ext and inner_ext.lower() == ext.lower():
            self.flag("double_extension", "info", shown, f"repeated '{ext}' extension", lid)
        if size == 0:
            self.flag("empty_file", "action", shown, "0-byte file", lid)
        if size > self.cfg["limits"]["max_file_mb"] * 1024 * 1024:
            self.add_file(lid, shown, size, "skipped", origin=origin, note="over max_file_mb")
            self.flag("oversize_file", "action", shown, "larger than max_file_mb; not read", lid)
            return
        try:
            data = fsutil.read_bytes(path)
        except OSError as exc:
            self.add_file(lid, shown, size, "skipped", origin=origin, note=str(exc))
            self.flag("locked_or_unreadable", "action", shown, f"could not be opened: {exc}", lid)
            return
        sha = fsutil.sha256_bytes(data)

        if archives.is_archive(name):
            self.add_file(lid, shown, size, "archive", sha=sha, origin=origin)
            if depth >= self.cfg["limits"]["max_archive_depth"]:
                self.flag("archive_depth", "action", shown, "nested too deeply; not unpacked", lid)
                return
            archive_slot[0] += 1
            destination = self.run / "staging" / lid / f"A{archive_slot[0]:02d}"
            budget = budget or archives.Budget(self.cfg["limits"])
            members, problems = archives.unpack(path, destination, budget)
            for problem in problems:
                self.flag("archive_problem", "action", f"{shown}!/{problem['member']}".rstrip("!/"),
                          problem["detail"], lid)
            for member in members:
                if any(part.lower() in {d.lower() for d in self.cfg["ignore_dirs"]}
                       for part in member["member"].split("/")[:-1]):
                    continue
                # The path a learner would get by unzipping next to the archive.
                virtual = os.path.splitext(str(path))[0] + os.sep + member["member"].replace("/", os.sep)
                member_shown = f"{shown}!/{member['member']}"
                if origin == "file":
                    self.check_path(virtual, member_shown, lid)
                self.process(learner, f"{rel}!/{member['member']}", member["path"], member_shown,
                             "archive_member", depth + 1, budget, archive_slot)
            return
        if name.lower().endswith(archives.UNSUPPORTED_SUFFIXES):
            self.flag("unsupported_archive", "action", shown,
                      "archive format cannot be unpacked automatically; extract it manually", lid)

        doc_id = f"{lid}-D{len(learner['document_ids']) + 1:03d}"
        learner["document_ids"].append(doc_id)
        cached = self.reuse.get((sha, ext.lower()))
        if cached:
            self.reused += 1
            status, notes, metadata = cached["status"], cached["notes"], cached["metadata"]
            segments = [{k: v for k, v in s.items() if k != "segment_id"} for s in cached["segments"]]
        else:
            result = extract(data, ext, {"ocr": self.ocr, "config": self.cfg})
            status, notes, metadata, segments = result.status, result.notes, result.metadata, result.segments
        segments = [{"segment_id": f"{doc_id}-S{i:04d}", **s} for i, s in enumerate(segments, 1)]
        record = {"schema_version": 1, "doc_id": doc_id, "learner_id": lid,
                  "learner_name": learner["name"], "rel_path": rel, "origin": origin,
                  "read_path": str(path), "sha256": sha, "size": size, "ext": ext.lower(),
                  "status": status, "notes": notes, "duplicate_of": None, "segments": segments,
                  "metadata": {k: str(v) for k, v in metadata.items()}}
        schemas.validate(record, "evidence_record", shown)
        self.records.append(record)
        self.add_file(lid, shown, size, "document", sha=sha, doc_id=doc_id, origin=origin)
        if status != "ok":
            self.flag(f"{status}_file", "action", shown, "; ".join(notes)[:400] or status, lid)

    def find_duplicates(self):
        first = {}
        for record in self.records:
            if record["size"] == 0:
                continue
            original = first.setdefault(record["sha256"], record)
            if original is record:
                continue
            if original["learner_id"] == record["learner_id"]:
                record["duplicate_of"] = original["doc_id"]
                self.flag("duplicate_file", "info", record["rel_path"],
                          f"identical to '{original['rel_path']}'", record["learner_id"])
            else:
                self.flag("cross_learner_duplicate", "action", record["rel_path"],
                          f"identical to a file submitted by {original['learner_id']} "
                          f"('{original['rel_path']}'); check authenticity", record["learner_id"])

    def execute(self):
        for learner, items in self.discover():
            slot = [0]
            for inner, path, rel_root in items:
                print(f"  {learner['learner_id']}  {inner}", flush=True)
                self.process(learner, inner, path, rel_root, "file", 0, None, slot)
        self.find_duplicates()
        self.write()

    # -------------------------------------------------------------- outputs --
    def write(self):
        manifest = {"schema_version": 1, "run_id": self.run.meta["run_id"], "created": runs.now(),
                    "input_root": str(self.root), "learner_layout": self.cfg["learner_layout"],
                    "extractor_fingerprint": self.fingerprint, "learners": self.learners,
                    "files": self.files}
        schemas.validate(manifest, "input_manifest")
        summary = {}
        for f in self.findings:
            summary[f["type"]] = summary.get(f["type"], 0) + 1
        hygiene = {"schema_version": 1, "run_id": manifest["run_id"],
                   "findings": self.findings, "summary": summary}
        schemas.validate(hygiene, "hygiene_report")
        fsutil.write_json(self.run / "input_manifest.json", manifest)
        fsutil.write_jsonl(self.run / "cache" / "extracted_evidence.jsonl", self.records)
        fsutil.write_json(self.run / "audits" / "hygiene_report.json", hygiene)
        names = {l["learner_id"]: l["name"] for l in self.learners}
        order = {"action": 0, "warning": 1, "info": 2}
        rows = [(f["severity"], names.get(f["learner_id"], "-"), f["type"], f["path"], f["detail"])
                for f in sorted(self.findings, key=lambda f: order[f["severity"]])]
        body = mdutil.table(["Severity", "Learner", "Type", "Path", "Detail"], rows) if rows else "No issues found."
        fsutil.write_text(self.run / "audits" / "hygiene_report.md",
                          f"# File hygiene report\n\nRun: {manifest['run_id']}\n\n{body}\n")


def run_ingest(run, submissions, cfg, roster=(), single_name=None, reuse=None) -> dict:
    root = Path(os.path.abspath(str(submissions)))
    if not os.path.isdir(fsutil.lp(root)):
        raise runs.RunError(f"Submissions folder not found: {root}")
    if fsutil.is_within(run.path, root):
        raise runs.RunError("The run folder is inside the learner folder; choose another --runs-dir.")
    if fsutil.is_within(root, run.path):
        raise runs.RunError("The submissions folder cannot be inside the run folder.")
    job = Ingest(run, root, cfg, list(roster), single_name, reuse)
    if not job.ocr.available:
        print(f"  WARNING: {job.ocr.reason}. Images will be reported as unreadable.")
    job.execute()
    info = {"learners": len(job.learners), "documents": len(job.records),
            "reused_from_cache": job.reused, "hygiene_findings": len(job.findings)}
    run.update_meta(input_root=str(root))
    if not job.learners:
        run.record_stage("ingest_extract", "failed", **info)
        raise runs.RunError(
            "No learners found. Expected one sub-folder per learner; "
            "use --single-learner if the folder belongs to one person.")
    run.record_stage("ingest_extract", "complete", **info)
    return info
