"""Rule-based classification of evidence records (drafts, CVs, course material)."""
from __future__ import annotations

import posixpath
import re


def matches(patterns, text: str) -> bool:
    return any(re.search(p, text, re.I | re.M) for p in patterns or [])


def name_parts(record: dict) -> list:
    """Folder, archive and file names inside the learner's folder."""
    return [p for p in record["rel_path"].replace("!/", "/").split("/") if p]


def _stem(name: str) -> str:
    stem = name
    while True:  # handles "CV.docx..docx"
        base, ext = posixpath.splitext(stem)
        if ext and re.fullmatch(r"\.[A-Za-z0-9]{1,5}", ext):
            stem = base.rstrip(".")
        else:
            return stem


def _version_of(text: str) -> int:
    found = re.findall(r"(?<![a-z])v(?:ersion)?[ _.\-]?(\d{1,2})(?!\d)", text, re.I)
    return max((int(v) for v in found), default=0)


def _group_key(name: str, cfg: dict) -> str:
    stem = _stem(name).lower()
    for pattern in cfg["filename_patterns"] + cfg["final_patterns"]:
        stem = re.sub(pattern, " ", stem, flags=re.I)
    stem = re.sub(r"\(\d+\)|\bcopy\b", " ", stem)
    return re.sub(r"[^a-z0-9]+", "", stem)


def own_name(record: dict) -> str:
    """The file's own name, without folders, archives or extensions."""
    return _stem(name_parts(record)[-1])


def draft_reason(record: dict, cfg: dict):
    """Why a record looks like a draft, or None.

    Only the file's OWN name decides. A parent folder or archive can neither make a file a
    draft ("old/Plan.docx") nor make its drafts final ("Final Task/Plan_v1.docx")."""
    stem = own_name(record)
    if matches(cfg.get("keep_patterns"), stem):
        return None
    if matches(cfg["filename_patterns"], stem):
        if cfg.get("final_overrides_version", True) and matches(cfg["final_patterns"], stem):
            return None  # "Report_v3_FINAL" is final
        return f"draft / version marker in name '{stem}'"
    return None


def classify_drafts(records: list, rules: dict) -> dict:
    """doc_id -> {"is_draft", "reason", "orphan"} for one learner's records."""
    cfg = rules["drafts"]
    result, groups = {}, {}
    for rec in records:
        reason = draft_reason(rec, cfg) if rules.get("ignore_drafts") else None
        result[rec["doc_id"]] = {"is_draft": bool(reason), "reason": reason, "orphan": False}
        groups.setdefault(_group_key(name_parts(rec)[-1], cfg), []).append(rec)
    for key, members in groups.items():
        drafts = [m for m in members if result[m["doc_id"]]["is_draft"]]
        if not drafts or len(drafts) != len(members):
            continue  # a current version of this piece of work exists
        for m in drafts:
            result[m["doc_id"]]["orphan"] = True
        if cfg.get("orphan_drafts") == "use_latest" and key:
            latest = max(_version_of(own_name(m)) for m in drafts)
            for m in drafts:
                if latest and _version_of(own_name(m)) == latest:
                    result[m["doc_id"]].update(
                        is_draft=False,
                        reason=f"latest version (v{latest}) used because no final copy exists")
    return result


def is_version_criterion(criterion: dict, rules: dict) -> bool:
    """True when earlier and later file versions are themselves evidence for this criterion."""
    patterns = ((rules.get("drafts") or {}).get("version_evidence") or {}).get("criterion_patterns")
    wording = " | ".join([criterion.get("text", ""), *(criterion.get("indicators") or [])])
    return matches(patterns, wording)


def is_non_evidence(record: dict, rules: dict) -> bool:
    return matches(rules["evidence"].get("non_evidence_patterns"),
                   _stem(name_parts(record)[-1]))


def is_cv(record: dict, cv_cfg: dict) -> bool:
    if any(matches(cv_cfg.get("filename_patterns"), _stem(p)) for p in name_parts(record)):
        return True
    opening = [s["text"] for s in record["segments"] if s["kind"] in ("body", "heading", "page", "textbox")][:5]
    return any(matches(cv_cfg.get("content_patterns"), t) for t in opening)
