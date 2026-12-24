"""Group each learner's evidence into assignments that line up across learners."""
from __future__ import annotations

import re

from ..core import classify, config, fsutil
from . import packet

NOTHING = "No current evidence"


def validate_config(cfg: dict) -> dict:
    if cfg.get("group_by") not in ("item", "folder"):
        raise config.ConfigError("assignments.group_by must be 'item' or 'folder'")
    ids = []
    for entry in cfg.get("assignments") or []:
        if not (isinstance(entry, dict) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,30}", str(entry.get("id", "")))
                and entry.get("title") and entry.get("match")):
            raise config.ConfigError(f"Each assignment needs id, title and match: {entry}")
        if re.fullmatch(r"A\d+", entry["id"], re.I):
            raise config.ConfigError(f"Assignment id '{entry['id']}' is reserved for automatic ids")
        ids.append(entry["id"].lower())
        only = entry.get("criteria")
        if only is not None and not (isinstance(only, dict) and only
                                     and all(isinstance(v, list) and v for v in only.values())):
            raise config.ConfigError(f"Assignment '{entry['id']}': criteria must be {{unit code: [criterion ids]}}")
    if len(ids) != len(set(ids)):
        raise config.ConfigError("Assignment ids must be unique")
    if not isinstance(cfg.get("allow_multiple", False), bool):
        raise config.ConfigError("assignments.allow_multiple must be true or false")
    patterns = [p for e in cfg.get("assignments") or [] for p in e["match"]] + list(cfg.get("ignore_patterns") or [])
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise config.ConfigError(f"Bad assignment pattern '{pattern}': {exc}") from exc
    return cfg


def inner_path(record: dict, learner: dict) -> str:
    """Path inside the learner's own folder. A learner supplied as one zip drops the zip name."""
    prefix = learner["source"] + "!/"
    path = record["rel_path"]
    return path[len(prefix):] if path.startswith(prefix) else path


def source_item(record: dict, learner: dict) -> str:
    """The submitted file that holds this record (the outer archive for archive members)."""
    return inner_path(record, learner).split("!/")[0]


def _name_words(learner: dict) -> set:
    names = [learner["name"], learner.get("source", ""), *learner.get("aliases", [])]
    return {w.lower() for n in names for w in re.findall(r"[^\W\d_]{2,}", n)}


def clean_name(name: str, learner: dict, everyone: list, rules: dict) -> str:
    text = name
    while re.search(r"\.[A-Za-z0-9]{1,5}$", text):
        text = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", text).rstrip(".")
    text = text.lower()
    for pattern in rules["drafts"]["filename_patterns"] + rules["drafts"]["final_patterns"]:
        text = re.sub(pattern, " ", text, flags=re.I)
    text = re.sub(r"\(\d+\)|(?<![a-z])copy(?![a-z])", " ", text)
    text = " ".join(re.findall(r"[^\W_]+", text))
    for other in everyone:  # no learner's full name may end up in a shared assignment title
        for full in [other["name"], *other.get("aliases", [])]:
            words = " ".join(w.lower() for w in re.findall(r"[^\W_]+", full))
            if words:
                text = re.sub(rf"(?<![^\W_]){re.escape(words)}(?![^\W_])", " ", text)
    mine = _name_words(learner)
    return " ".join(w for w in text.split() if w not in mine)


def listed_criteria(label: str, folder_name: str) -> list:
    """Criterion numbers written after a unit label: 'CP 1.1,1.2 and DSW 1.1' -> CP: 1.1, 1.2."""
    found = []
    pattern = rf"(?<![A-Za-z]){re.escape(label)}(?![A-Za-z])[\s:_-]*((?:\d+\.\d+)(?:\s*(?:,|and|&|\+)\s*\d+\.\d+)*)"
    for match in re.finditer(pattern, folder_name, re.I):
        found += re.findall(r"\d+\.\d+", match[1])
    return found


def keys_for(record, learner, everyone, cfg, rules) -> list:
    """Every assignment this file belongs to. One, unless allow_multiple is on and several
    explicit assignments match (for example a folder shared by two units)."""
    path = inner_path(record, learner)
    if classify.matches(cfg.get("ignore_patterns"), path):
        return []
    if cfg.get("allow_multiple"):
        hits = [(0, f"{position:04d}", entry["title"], entry["id"])
                for position, entry in enumerate(cfg.get("assignments") or [])
                if classify.matches(entry["match"], path)]
        if hits:
            return hits
    key = key_for(record, learner, everyone, cfg, rules)
    return [key] if key else []


def key_for(record, learner, everyone, cfg, rules):
    """(sort group, key, title, explicit id or None); None when the file is ignored."""
    path = inner_path(record, learner)
    if classify.matches(cfg.get("ignore_patterns"), path):
        return None
    for position, entry in enumerate(cfg.get("assignments") or []):
        if classify.matches(entry["match"], path):
            return (0, f"{position:04d}", entry["title"], entry["id"])
    parts = source_item(record, learner).split("/")
    name = parts[0] if cfg["group_by"] == "folder" and len(parts) > 1 else parts[-1]
    key = clean_name(name, learner, everyone, rules) or "unnamed item"
    return (1, key, key[0].upper() + key[1:], None)


def partition(learners, records_by_learner, selections, cfg, rules):
    """selections: learner_id -> (used, excluded, attention, unreadable) from packet.select_evidence.

    Returns ([assignment], ignored). Each assignment is
    {"assignment_id", "title", "submissions": {learner_id: {...}}}.
    Every learner appears in at least one assignment, so everyone gets feedback.
    """
    groups, ignored, covered = {}, [], set()
    for learner in learners:
        lid = learner["learner_id"]
        records = records_by_learner.get(lid, [])
        used, excluded, _, _ = selections[lid]
        used_ids = {r["doc_id"] for r in used}
        drafts = classify.classify_drafts(records, rules)
        reasons = {e["file"]: e["reason"] for e in excluded}
        for record in records:
            reason = reasons.get(record["rel_path"], "")
            orphan = drafts[record["doc_id"]]["is_draft"] and drafts[record["doc_id"]]["orphan"]
            unreadable = reason.startswith("no extractable text")
            current = record["doc_id"] in used_ids
            keys = keys_for(record, learner, learners, cfg, rules)
            if not keys:
                ignored.append(f"{learner['name']}: {record['rel_path']}")
                continue
            if not (current or orphan or unreadable):
                continue  # superseded draft, course material or duplicate
            for key in keys:
                group = groups.setdefault(key[:2], {"title": key[2], "id": key[3], "submissions": {}})
                submission = group["submissions"].setdefault(
                    lid, {"used": [], "unusable": [], "orphans": [], "items": set(), "excluded": [],
                          "listed": set()})
                submission["items"].add(source_item(record, learner))
                entry = next((e for e in cfg.get("assignments") or [] if e["id"] == key[3]), None)
                if entry and entry.get("criteria_label"):
                    top = inner_path(record, learner).split("/")[0]
                    submission["listed"].update(listed_criteria(entry["criteria_label"], top))
                if current:
                    submission["used"].append(record)
                else:
                    (submission["orphans"] if orphan else submission["unusable"]).append(record)
                    submission["excluded"].append({"file": record["rel_path"], "reason": reason})
            covered.add(lid)
    for learner in learners:  # earlier versions travel with the assignment they belong to
        lid = learner["learner_id"]
        for record in packet.version_records(records_by_learner.get(lid, []), rules):
            for key in keys_for(record, learner, learners, cfg, rules):
                submission = groups.get(key[:2], {}).get("submissions", {}).get(lid)
                if submission is not None:
                    submission.setdefault("versions", []).append(record)
    missing = [l for l in learners if l["learner_id"] not in covered]
    if missing:
        groups[(2, "")] = {"title": NOTHING, "id": None, "submissions": {
            l["learner_id"]: {"used": [], "unusable": [], "orphans": [], "items": set(), "excluded": [],
                              "listed": set()}
            for l in missing}}
    result, number = [], 0
    for sort_key in sorted(groups):
        group = groups[sort_key]
        assignment_id = group["id"]
        if assignment_id is None:
            number += 1
            assignment_id = f"A{number:02d}"
        entry = next((e for e in cfg.get("assignments") or [] if e["id"] == group["id"]), {})
        result.append({"assignment_id": assignment_id, "title": group["title"],
                       "primary_unit": entry.get("unit_code"), "submissions": group["submissions"],
                       "criteria": entry.get("criteria")})
    return result, ignored


def file_stem(assignment: dict) -> str:
    return f"{assignment['assignment_id']}_{fsutil.slug(assignment['title'])[:40]}"
