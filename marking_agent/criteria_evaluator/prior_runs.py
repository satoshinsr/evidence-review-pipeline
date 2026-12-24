"""Earlier runs of the same learners: which submitted files are unchanged, added or modified, and which
judgements of unchanged work can be copied instead of being judged again.

Earlier runs are the other run folders beside this one. They are only read. A run on hold
(config/prior_runs.yaml) is left alone. A judgement is copied only when the same learner's request is
identical apart from its identifiers (instructions, unit, criteria and evidence) and every file in it has
the same SHA-256 in both runs. An existing response file is never overwritten.

Inside the run:
  config_snapshot/prior_runs.yaml       the handling chosen for this run
  judge/reused.json                     which responses were copied, and from where
  judge/superseded/<time>/              copies set aside by a forced re-evaluation (kept, not deleted)
  audits/prior_run_comparison.json|md   per learner: file status and judgements
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import json
import os
import re
from pathlib import Path

from ..core import config, fsutil, mdutil, runs, schemas
from ..core.tracker import name_key
from . import judges, packet

KEPT = ("reuse", "run-only")  # handlings a run remembers
CHOICES = (*KEPT, "fresh")  # "fresh" acts once, then the run keeps "run-only"
SNAPSHOT = "prior_runs"
LEDGER = ("judge", "reused.json")
REPORT = ("audits", "prior_run_comparison")
STATUSES = ("unchanged", "added", "modified", "removed", "unverified")
COPYING_PROVIDERS = ("handoff", "claude_cli")  # keyword triage assesses nothing, so it takes nothing


def settings() -> dict:
    values = config.load_config(SNAPSHOT)
    if values.get("default") not in KEPT:
        raise config.ConfigError(f"config/prior_runs.yaml: default must be one of {', '.join(KEPT)}")
    return values


def saved(run) -> dict:
    path = run / "config_snapshot" / f"{SNAPSHOT}.yaml"
    return config.load_data(path) if fsutil.exists(path) else {}


def choice_for(run, choice=None, only=None) -> tuple:
    """(handling, earlier runs to look at or None for all): what was asked for now, else what this run
    already uses, else the shipped default."""
    kept = saved(run)
    handling = choice or kept.get("handling") or settings()["default"]
    if handling not in CHOICES:
        raise config.ConfigError(f"Unknown handling of earlier work '{handling}'. Choose from {', '.join(CHOICES)}")
    names = list(only) if only else kept.get("only")
    return handling, names or None


# ---------------------------------------------------------------------- hold --
def _held_name(name, cfg) -> bool:
    return any(fnmatch.fnmatch(name.casefold(), str(p).casefold()) for p in cfg.get("held_runs") or [])


def _held_source(folder, cfg) -> bool:
    parts = {p.casefold() for p in re.split(r"[\\/]+", str(folder or ""))}
    return any(str(h).casefold() in parts for h in cfg.get("held_sources") or [])


def on_hold(run, cfg=None) -> bool:
    cfg = cfg or settings()
    return _held_name(run.path.name, cfg) or _held_source(run.meta.get("input_root"), cfg)


# -------------------------------------------------------------- earlier runs --
def _created(meta, name) -> tuple:
    try:
        when = dt.datetime.fromisoformat(str(meta.get("created")))
        stamp = when.timestamp()
    except ValueError:
        stamp = 0.0
    return stamp, name


def earlier_runs(run, cfg=None, only=None) -> dict:
    """{"runs": [{name, path, manifest}] newest first, "held": [names], "unreadable": [names]}."""
    cfg = cfg or settings()
    mine = _created(run.meta, run.path.name)
    wanted = {str(n).casefold() for n in only} if only else None
    found, held, unreadable = [], [], []
    for path in sorted(run.path.parent.iterdir()):
        name = path.name
        if path == run.path or not path.is_dir() or (wanted is not None and name.casefold() not in wanted):
            continue
        if _held_name(name, cfg):  # decided from the name alone: nothing inside is opened
            held.append(name)
            continue
        if not fsutil.exists(path / "run.json"):
            continue
        try:
            meta = fsutil.read_json(path / "run.json")
            if _held_source(meta.get("input_root"), cfg):
                held.append(name)
                continue
            when = _created(meta, name)
            if when >= mine or not fsutil.exists(path / "input_manifest.json"):
                continue
            manifest = fsutil.read_json(path / "input_manifest.json")
            if _held_source(manifest.get("input_root"), cfg):
                held.append(name)
                continue
            manifest["learners"], manifest["files"]  # a manifest without these cannot be compared
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            unreadable.append(name)
            continue
        found.append({"name": name, "path": path, "manifest": manifest, "when": when})
    found.sort(key=lambda r: r["when"], reverse=True)
    return {"runs": found, "held": held, "unreadable": unreadable}


# ------------------------------------------------------------ file comparison --
def _inner(path: str, source: str) -> str:
    """A file's path inside its learner's folder (or zip), so the same file matches across runs."""
    for prefix in (f"{source}!/", f"{source}/"):
        if path.startswith(prefix):
            return path[len(prefix):]
    return path


def learner_files(manifest: dict, learner: dict) -> dict:
    """inner path -> {size, sha256}. System files, and files excluded by name, are never evidence."""
    found = {}
    for entry in manifest["files"]:
        if entry.get("learner_id") != learner["learner_id"] or entry.get("role") == "temp_system":
            continue
        if entry.get("role") == "skipped" and str(entry.get("note", "")).startswith("excluded by name"):
            continue
        found[_inner(entry["rel_path"], learner.get("source", ""))] = {
            "size": entry.get("size"), "sha256": entry.get("sha256")}
    return found


def compare_files(now: dict, before: dict) -> list:
    """One row per file in either set. A file counts as unchanged only when name, size and SHA-256 agree;
    one that was never hashed (too large, locked) is 'unverified'."""
    contents = {v["sha256"]: k for k, v in before.items() if v["sha256"]}
    rows = []
    for name in sorted(set(now) | set(before), key=str.casefold):
        new, old = now.get(name), before.get(name)
        row = {"file": name, "size": (new or old)["size"], "sha256": (new or old)["sha256"]}
        if old is None:
            row["status"] = "added"
            if new["sha256"] in contents:
                row["note"] = f"same content as '{contents[new['sha256']]}' in the earlier run"
        elif new is None:
            row["status"] = "removed"
        elif not (new["sha256"] and old["sha256"]):
            row["status"] = "unverified"
        elif (new["sha256"], new["size"]) == (old["sha256"], old["size"]):
            row["status"] = "unchanged"
        else:
            row.update(status="modified", previous_size=old["size"], previous_sha256=old["sha256"])
        rows.append(row)
    return rows


def _matching(manifest: dict, key: str) -> list:
    return [l for l in manifest["learners"] if name_key(l["name"]) == key]


def compare(run, cfg=None, only=None) -> dict:
    """Each learner of this run against the newest earlier run that holds the same name."""
    cfg = cfg or settings()
    if on_hold(run, cfg):
        raise config.ConfigError("This run is on hold (config/prior_runs.yaml), so it is not compared.")
    manifest = run.load_manifest()
    earlier = earlier_runs(run, cfg, only)
    learners = []
    for learner in manifest["learners"]:
        key = name_key(learner["name"])
        holders = [(r, match[0]) for r in earlier["runs"]
                   if len(match := _matching(r["manifest"], key)) == 1]  # two of one name: not guessed
        now = learner_files(manifest, learner)
        before = learner_files(holders[0][0]["manifest"], holders[0][1]) if holders else {}
        rows = compare_files(now, before)
        counts = {s: sum(r["status"] == s for r in rows) for s in STATUSES}
        status = "new" if not holders else "unchanged" if counts["unchanged"] == len(rows) else "changed"
        learners.append({"learner_id": learner["learner_id"], "name": learner["name"], "status": status,
                         "compared_with": holders[0][0]["name"] if holders else "",
                         "also_in": [r["name"] for r, _ in holders[1:]], "counts": counts, "files": rows})
    return {"run": run.path.name, "earlier_runs": [r["name"] for r in earlier["runs"]],
            "held": earlier["held"], "unreadable": earlier["unreadable"], "learners": learners}


# ------------------------------------------------------------------- copying --
def read_request(path) -> dict:
    return json.loads(fsutil.read_text(path).rsplit("<DATA>\n", 1)[1].split("\n</DATA>")[0])


def _shape(data: dict) -> tuple:
    """(everything judged, without identifiers; segment ids in order)."""
    ids, evidence = [], []
    for item in data["evidence"]:
        segments = []
        for segment in item["segments"]:
            ids.append(segment["segment_id"])
            segments.append({k: v for k, v in segment.items() if k != "segment_id"})
        evidence.append({**item, "segments": segments})
    body = {k: v for k, v in data.items() if k not in ("request_hash", "learner_id", "evidence")}
    return json.dumps([body, evidence], sort_keys=True, ensure_ascii=False), ids


def _judgement(response: dict) -> str:
    return json.dumps([response.get(k) or [] for k in ("criteria", "assessor_notes", "cross_unit_notes")],
                      sort_keys=True, ensure_ascii=False)


class Earlier:
    """Finds, in earlier runs, the judgement that answers a request of this run."""

    def __init__(self, run, rules, cfg=None, only=None):
        self.run, self.rules = run, rules
        self.cfg = cfg or settings()
        self.runs = earlier_runs(run, self.cfg, only)["runs"]
        manifest = run.load_manifest()
        self.learners = {l["learner_id"]: l for l in manifest["learners"]}
        self.mine = self._hashes(run.load_evidence(), self.learners)
        self.evidence, self.index = {}, {}

    @staticmethod
    def _hashes(records, learners) -> dict:
        found = {}
        for record in records:
            learner = learners.get(record["learner_id"])
            if learner:
                inner = _inner(record["rel_path"], learner.get("source", ""))
                found.setdefault(record["learner_id"], {})[inner] = record["sha256"]
        return found

    def _candidates(self, key: str) -> list:
        """Every earlier request of the learner with this name, newest run first."""
        if key not in self.index:
            found = []
            for prior in self.runs:
                match = _matching(prior["manifest"], key)
                folder = prior["path"] / "judge" / "requests"
                if len(match) != 1 or not fsutil.exists(folder):
                    continue
                learner = match[0]
                try:
                    if prior["name"] not in self.evidence:
                        self.evidence[prior["name"]] = self._hashes(
                            fsutil.read_jsonl(prior["path"] / "cache" / "extracted_evidence.jsonl"),
                            {l["learner_id"]: l for l in prior["manifest"]["learners"]})
                except (OSError, ValueError, KeyError):
                    continue
                files = self.evidence[prior["name"]].get(learner["learner_id"], {})
                own = re.compile(rf"{re.escape(learner['learner_id'])}(-[^.]+)?\.request\.md")
                for request in sorted(Path(folder).glob("*/*.request.md")):
                    if not own.fullmatch(request.name):
                        continue
                    try:
                        data = read_request(request)
                        shape, ids = _shape(data)
                    except (OSError, ValueError, KeyError, IndexError, TypeError):
                        continue
                    found.append({"run": prior["name"], "learner": learner, "files": files, "data": data,
                                  "shape": shape, "ids": ids,
                                  "response": prior["path"] / "judge" / "responses" / request.parent.name
                                  / request.name.replace(".request.md", ".response.json")})
            self.index[key] = found
        return self.index[key]

    def find(self, data: dict):
        """(earlier run name, earlier response path, the response rewritten for this request) or None."""
        lid = str(data["learner_id"]).split("-")[0]
        learner = self.learners.get(lid)
        if not learner:
            return None
        shape, ids = _shape(data)
        mine = self.mine.get(lid, {})
        for old in self._candidates(name_key(learner["name"])):
            if old["shape"] != shape:
                continue
            names = [(_inner(f["file"], learner.get("source", "")),
                      _inner(g["file"], old["learner"].get("source", "")))
                     for f, g in zip(data["evidence"], old["data"]["evidence"])]
            if not all(mine.get(a) and mine.get(a) == old["files"].get(b) for a, b in names):
                continue
            body = {k: v for k, v in old["data"].items() if k != "request_hash"}
            if packet.request_hash(body, self.rules) != old["data"].get("request_hash"):
                continue  # judged under different instructions
            try:
                response = fsutil.read_json(old["response"])
                schemas.validate(response, "judge_response", old["response"].name)
                if any(response[k] != old["data"][k] for k in ("request_hash", "learner_id", "unit_code")):
                    continue
                swap = dict(zip(old["ids"], ids))
                for entry in response["criteria"]:
                    for cite in entry["citations"]:
                        cite["segment_id"] = swap[cite["segment_id"]]
                    if "improvement_segment_ids" in entry:
                        entry["improvement_segment_ids"] = [swap[s] for s in entry["improvement_segment_ids"]]
            except (OSError, ValueError, KeyError):
                continue
            response.update({k: data[k] for k in ("request_hash", "learner_id", "unit_code")})
            return old["run"], old["response"], response
        return None

    def copy(self, data: dict, answer: Path) -> bool:
        """Write the earlier judgement to `answer`, unless something is already there."""
        if fsutil.exists(answer):
            return False
        found = self.find(data)
        if not found:
            return False
        name, source, response = found
        fsutil.write_json(answer, response)
        entries = ledger(self.run)
        entries[_label(answer)] = {"from_run": name, "from_response": f"{source.parent.name}/{source.name}",
                                   "at": runs.now()}
        fsutil.write_json(self.run.path.joinpath(*LEDGER), entries)
        return True


def _label(answer: Path) -> str:
    return f"{answer.parent.name}/{answer.name}"


def ledger(run) -> dict:
    path = run.path.joinpath(*LEDGER)
    return fsutil.read_json(path) if fsutil.exists(path) else {}


def _responses(run):
    """(label, request path, response path) for every request of the run."""
    folder = run / "judge" / "requests"
    if not fsutil.exists(folder):
        return
    for request in sorted(Path(folder).glob("*/*.request.md")):
        answer = (run / "judge" / "responses" / request.parent.name
                  / request.name.replace(".request.md", ".response.json"))
        yield _label(answer), request, answer


def set_aside(run, rules, cfg=None, only=None) -> list:
    """For a forced re-evaluation: move every response of this run that is a copy of earlier work (listed
    as copied, or identical to the earlier judgement) out of the way. Nothing is deleted, and responses
    judged only in this run stay where they are."""
    cfg = cfg or settings()
    if on_hold(run, cfg):
        raise config.ConfigError("This run is on hold (config/prior_runs.yaml); it is not re-evaluated.")
    earlier = Earlier(run, rules, cfg, only)
    copied = ledger(run)
    chosen = []
    for label, request, answer in _responses(run):
        if not fsutil.exists(answer):
            continue
        if label not in copied:
            try:
                found = earlier.find(read_request(request))
                if not found or _judgement(found[2]) != _judgement(fsutil.read_json(answer)):
                    continue
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                continue
        chosen.append((label, answer))
    if not chosen:
        return []
    base = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
    stamp, number = base, 1
    while fsutil.exists(run / "judge" / "superseded" / stamp):
        number += 1
        stamp = f"{base}-{number}"
    for label, answer in chosen:
        target = run / "judge" / "superseded" / stamp / Path(label)
        fsutil.ensure_dir(target.parent)
        os.replace(fsutil.lp(answer), fsutil.lp(target))
        copied.pop(label, None)
    fsutil.write_json(run.path.joinpath(*LEDGER), copied)
    run.log(f"prior_runs: {len(chosen)} copied judgement(s) set aside in judge/superseded/{stamp}")
    return [label for label, _ in chosen]


# ------------------------------------------------------------------- summary --
def _rules(run) -> dict:
    """The rules this run marks with. Reading only: no snapshot is made."""
    path = run / "config_snapshot" / "marking_rules.yaml"
    return config.load_data(path) if fsutil.exists(path) else config.load_config("marking_rules")


def overview(run, rules=None, cfg=None, only=None) -> dict:
    """The file comparison with, for each learner, where the judgements stand. Changes nothing."""
    cfg = cfg or settings()
    rules = rules or _rules(run)
    handling, names = choice_for(run, only=only)
    document = compare(run, cfg, names)
    earlier = Earlier(run, rules, cfg, names)
    copied, judge = ledger(run), judges.Judge(run, rules)
    tally = {l["learner_id"]: {"answered": 0, "same_as_earlier": 0, "waiting": 0, "can_copy": 0}
             for l in document["learners"]}
    for label, request, answer in _responses(run):
        try:
            data = read_request(request)
            counts = tally[str(data["learner_id"]).split("-")[0]]
            response, _ = judge.cached(data)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            continue
        found = earlier.find(data)
        if response:
            counts["answered"] += 1
            counts["same_as_earlier"] += bool(label in copied or found and _judgement(found[2]) == _judgement(response))
        else:
            counts["waiting"] += 1
            counts["can_copy"] += bool(found) and not fsutil.exists(answer)
    for learner in document["learners"]:
        learner["judgements"] = tally[learner["learner_id"]]
    document["handling"] = handling
    document["only"] = names or []
    return document


def line(learner: dict) -> str:
    counts = learner["counts"]
    if learner["status"] == "new":
        files = f"new: no earlier run holds this learner ({counts['added']} file(s))"
    else:
        changes = ", ".join(f"{counts[s]} {s}" for s in STATUSES if counts[s])
        files = f"{learner['status']} since {learner['compared_with']} ({changes or 'no files'})"
    j = learner.get("judgements")
    if j:
        files += (f"; judgements: {j['answered']} answered ({j['same_as_earlier']} same as earlier), "
                  f"{j['waiting']} waiting" + (f" ({j['can_copy']} can be copied)" if j["can_copy"] else ""))
    return files


def write_report(run, rules, cfg=None, only=None) -> dict:
    document = overview(run, rules, cfg, only)
    document["generated"] = runs.now()
    base = run.path.joinpath(*REPORT)
    fsutil.write_json(base.with_suffix(".json"), document)
    rows = [(l["name"], l["status"], l["compared_with"] or "-", *(l["counts"][s] for s in STATUSES),
             l["judgements"]["answered"], l["judgements"]["same_as_earlier"], l["judgements"]["waiting"])
            for l in document["learners"]]
    text = [f"# Comparison with earlier runs\n\nRun: {document['run']}\nHandling: {document['handling']}\n"
            f"Earlier runs looked at: {', '.join(document['earlier_runs']) or 'none'}\n"
            f"On hold, not compared: {', '.join(document['held']) or 'none'}\n",
            mdutil.table(["Learner", "Files", "Compared with", *(s.title() for s in STATUSES),
                          "Judgements answered", "Same as earlier", "Waiting"], rows)]
    for learner in document["learners"]:
        changed = [(f["file"], f["status"], f.get("note", "")) for f in learner["files"] if f["status"] != "unchanged"]
        if learner["status"] == "changed":
            text.append(f"\n## {learner['name']}\n\n" + mdutil.table(["File", "Status", "Note"], changed))
    fsutil.write_text(base.with_suffix(".md"), "\n".join(text) + "\n")
    return document


# ------------------------------------------------------ used by the marking --
class Session:
    """One marking pass: applies the chosen handling before judging and reports after it."""

    def __init__(self, run, rules, judge, choice=None, only=None):
        self.run, self.rules = run, rules
        self.cfg = settings()
        handling, self.only = choice_for(run, choice, only)
        self.held = on_hold(run, self.cfg)
        self.before = len(ledger(run))
        if self.held:
            if handling == "fresh":
                set_aside(run, rules, self.cfg, self.only)  # refuses, saying why
            return
        copies = rules["judge"]["provider"] in COPYING_PROVIDERS
        if handling == "fresh":
            moved = set_aside(run, rules, self.cfg, self.only) if copies else []
            print(f"  Forced re-evaluation: {len(moved)} judgement(s) copied from earlier runs set aside "
                  "(kept under judge/superseded).")
            handling = "run-only"
            self.before = len(ledger(run))
        run.save_snapshot(SNAPSHOT, {"handling": handling, "only": self.only})
        if handling == "reuse" and copies:
            judge.prior = Earlier(run, rules, self.cfg, self.only)

    def finish(self) -> None:
        if self.held:
            print("  This run is on hold for comparison with earlier runs; nothing earlier was looked at.")
            return
        document = write_report(self.run, self.rules, self.cfg, self.only)
        if not document["earlier_runs"]:
            return
        print("  Compared with earlier runs:")
        for learner in document["learners"]:
            print(f"    {learner['learner_id']}: {line(learner)}")
        copied = len(ledger(self.run)) - self.before
        if copied:
            print(f"  {copied} judgement(s) copied from earlier runs for unchanged work.")
