"""Select a learner's current evidence and build the judge request for one unit."""
from __future__ import annotations

import json

from ..core import classify, config, fsutil, mdutil
from ..core.paths import PROMPT_DIR, SCHEMA_DIR


def select_evidence(records: list, rules: dict):
    """Return (used_records, excluded[{file, reason}], attention[str])."""
    drafts = classify.classify_drafts(records, rules)
    used, excluded, attention, seen = [], [], [], {}
    orphan_files, unread = [], []

    def drop(rec, reason):
        excluded.append({"file": rec["rel_path"], "reason": reason})

    for rec in records:
        info = drafts[rec["doc_id"]]
        if info["is_draft"]:
            drop(rec, f"earlier draft: {info['reason']}")
            if info["orphan"]:
                orphan_files.append(rec["rel_path"])
        elif classify.is_non_evidence(rec, rules):
            drop(rec, "course material, not learner evidence")
        elif rec["sha256"] in seen:
            drop(rec, f"duplicate of '{seen[rec['sha256']]}'")
        else:
            seen[rec["sha256"]] = rec["rel_path"]
            if info["reason"]:
                attention.append(f"'{rec['rel_path']}': {info['reason']}.")
            if rec["status"] != "ok":
                unread.append(f"{rec['rel_path']} ({rec['status']})")
            if rec["segments"]:
                used.append(rec)
            else:
                drop(rec, f"no extractable text ({rec['status']})")
    if orphan_files:
        attention.append("Only draft versions exist for these files, so no current copy was judged "
                         "from them - please confirm: " + "; ".join(orphan_files))
    if unread:
        attention.append("Files needing manual viewing: " + "; ".join(unread))
    if not used:
        attention.append("No readable current evidence was found for this learner.")
    return used, excluded, attention, bool(unread)


def version_records(records: list, rules: dict) -> list:
    """Draft / numbered-version files. They are not current work, but they are evidence for
    version-control criteria (rules: drafts.version_evidence)."""
    drafts = classify.classify_drafts(records, rules)
    seen, found = set(), []
    for rec in records:
        if (drafts[rec["doc_id"]]["is_draft"] and rec["segments"] and rec["sha256"] not in seen
                and not classify.is_non_evidence(rec, rules)):
            seen.add(rec["sha256"])
            found.append(rec)
    return found


def suspicious_segments(used: list, rules: dict) -> list:
    hits = []
    for rec in used:
        for seg in rec["segments"]:
            if classify.matches(rules.get("suspicious_content_patterns"), seg["text"]):
                hits.append(f"Possible instruction aimed at the marker in '{rec['rel_path']}', "
                            f"{seg['location']}: \"{mdutil.one_line(seg['text'], 140)}\"")
    return hits


def instructions(rules: dict) -> str:
    text = fsutil.read_text(PROMPT_DIR / "criteria_judge.md")
    declaration = ("Ignore declarations, blank signature boxes and signature/declaration dates: "
                   "never list them as missing." if rules.get("ignore_declarations")
                   else "Treat required declarations and signatures like any other evidence.")
    return text.replace("{declaration_rule}", declaration)


def build_request(unit: dict, criteria_ids: list, learner: dict, used: list, rules: dict, priority=(),
                  versions=()):
    """Return (data, truncated). data["request_hash"] changes if anything judged changes."""
    budget = rules["evidence"]["max_chars_per_request"]
    truncated, files = False, []
    for rec in used:
        segments = []
        for seg in rec["segments"]:
            if len(seg["text"]) > budget:
                truncated = True
                break
            budget -= len(seg["text"])
            segments.append({k: seg[k] for k in ("segment_id", "kind", "location", "text")})
        if segments:
            files.append({"file": rec["rel_path"], "segments": segments})
    criteria, version_ids = [], []
    for outcome, criterion in config.iter_criteria(unit):
        if criterion["id"] in criteria_ids:
            entry = {"criterion_id": criterion["id"],
                     "learning_outcome": f"{outcome['id']} {outcome.get('title', '')}".strip(),
                     "text": criterion["text"]}
            if criterion.get("guidance"):
                entry["guidance"] = criterion["guidance"]
            if versions and classify.is_version_criterion(criterion, rules):
                entry["uses_earlier_versions"] = True
                version_ids.append(criterion["id"])
            criteria.append(entry)
    if version_ids:  # a short extract of each earlier version: enough to show it exists and cite it
        allowance = rules["drafts"]["version_evidence"].get("max_chars_per_file", 400)
        for rec in versions:
            segments, spent = [], 0
            for seg in rec["segments"]:
                if segments and spent + len(seg["text"]) > allowance:
                    break
                if len(seg["text"]) > budget:
                    truncated = True
                    break
                spent += len(seg["text"])
                budget -= len(seg["text"])
                segments.append({k: seg[k] for k in ("segment_id", "kind", "location", "text")})
            if segments:
                files.append({"file": rec["rel_path"], "version_evidence_only": True, "segments": segments})
    data = {"learner_id": learner["learner_id"], "unit_code": unit["unit_code"],
            "unit_title": unit["title"], "criteria": criteria, "evidence": files}
    if priority:
        for entry in criteria:
            if entry["criterion_id"] in priority:
                entry["priority"] = True
        criteria.sort(key=lambda e: not e.get("priority", False))  # stable: listed ones first
        data["priority_note"] = ("Criteria marked priority were listed by the folder name for this assignment. "
                                 "Examine them first and most closely. Still judge every other criterion "
                                 "on the evidence. Being listed is not evidence that a criterion is met.")
    data = {"request_hash": request_hash(data, rules), **data}
    return data, truncated


def request_hash(body: dict, rules: dict) -> str:
    """Identifies everything judged: the instructions and the request without this value."""
    canonical = json.dumps([instructions(rules), body], sort_keys=True, ensure_ascii=False)
    return fsutil.sha256_bytes(canonical.encode("utf-8"))[:24]


def data_block(data: dict) -> str:
    # "<" is escaped so evidence text cannot close the block early.
    body = json.dumps(data, indent=1, ensure_ascii=False).replace("<", "\\u003c")
    return f"<DATA>\n{body}\n</DATA>\n"


def schema_block() -> str:
    schema = fsutil.read_text(SCHEMA_DIR / "judge_response.schema.json")
    return f"## Response schema\n```json\n{schema}```\n"
