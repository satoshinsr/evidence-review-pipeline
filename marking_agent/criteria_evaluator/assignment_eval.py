"""Qualification-wide marking: every unit x every learner's every assignment.

Output: assignments/assignment_matrix.json (schemas/assignment_matrix.schema.json)
Each unit is judged independently, and each assignment only on its own evidence.
"""
from __future__ import annotations

import json

from ..core import config, fsutil, runs, schemas
from . import assignments as grouping
from . import judges, packet, prior_runs
from .evaluator import judge_subject, load_overrides

MATRIX = ("assignments", "assignment_matrix.json")
ORPHAN_REASON = "only draft versions of this work exist, so nothing current was judged"


def matrix_digest(document: dict) -> str:
    content = [document["qualification"], document["units"], document["assignments"]]
    return fsutil.sha256_bytes(json.dumps(content, sort_keys=True, ensure_ascii=False).encode())[:16]


def _submission_evidence(submission, learner, rules):
    """(used, attention, unreadable) for one learner's one assignment."""
    used = submission["used"]
    attention = packet.suspicious_segments(used, rules)
    unread = [f"{r['rel_path']} ({r['status']})" for r in used + submission["unusable"] if r["status"] != "ok"]
    if unread:
        attention.append("Files needing manual viewing: " + "; ".join(unread))
    if submission["orphans"]:
        attention.append("Only draft versions exist for: "
                         + "; ".join(r["rel_path"] for r in submission["orphans"])
                         + " - used for version-control criteria only; please confirm.")
    if not used:
        attention.append("No readable current evidence was found for this assignment.")
    return used, attention, bool(unread)


def criteria_to_judge(group, unit) -> list:
    """This unit's criteria for one assignment: all of them, or, where the assignment config lists
    `criteria`, only those (a unit it does not name is not judged for that assignment)."""
    ids = [c["id"] for _, c in config.iter_criteria(unit)]
    if group.get("criteria") is None:
        return ids
    wanted = {str(i) for i in group["criteria"].get(unit["unit_code"], [])}
    return [i for i in ids if i in wanted]


def _check_listed_criteria(cfg, units) -> None:
    known = {u["unit_code"]: {c["id"] for _, c in config.iter_criteria(u)} for u in units}
    wrong = [f"{entry['id']}: {code} {cid}" for entry in cfg.get("assignments") or []
             for code, ids in (entry.get("criteria") or {}).items() for cid in ids
             if str(cid) not in known.get(code, ())]
    if wrong:
        raise config.ConfigError("Assignment config lists criteria that are not in this qualification's units: "
                                 + "; ".join(wrong))


def run_assignment_evaluation(run, qualification, units_dir, found, rules_path=None, provider=None,
                              assignments_path=None, overrides_path=None, prior_work=None,
                              prior_only=None) -> dict:
    """found: the result of qualification.discover()."""
    manifest = run.load_manifest()
    units = run.resolve_units([str(path) for path, _ in found["units"]])
    rules = run.resolve_config("marking_rules", rules_path)
    if provider:
        rules["judge"]["provider"] = provider
        run.save_snapshot("marking_rules", rules)
    judge = judges.make_judge(run, rules)
    cfg = grouping.validate_config(run.resolve_config("assignments", assignments_path))
    learners = manifest["learners"]
    by_learner = {}
    for record in run.load_evidence():
        by_learner.setdefault(record["learner_id"], []).append(record)
    selections = {l["learner_id"]: packet.select_evidence(by_learner.get(l["learner_id"], []), rules)
                  for l in learners}
    groups, ignored = grouping.partition(learners, by_learner, selections, cfg, rules)
    codes = {u["unit_code"] for u in units}
    wrong = [e["unit_code"] for e in cfg.get("assignments") or [] if e.get("unit_code")
             and e["unit_code"] not in codes]
    if wrong:
        raise config.ConfigError(f"Assignment config names unit(s) not in this qualification: {wrong}")

    _check_listed_criteria(cfg, units)

    snapshot = run / "config_snapshot" / "overrides.yaml"
    if overrides_path:
        run.save_snapshot("overrides", config.load_data(overrides_path))
    overrides = load_overrides(snapshot if fsutil.exists(snapshot) else None, learners, units)
    pairs = {(g["assignment_id"], lid) for g in groups for lid in g["submissions"]}
    for item in overrides:
        if not item.get("assignment"):
            raise config.ConfigError(f"In a qualification run each override needs 'assignment': {item}")
        if (str(item["assignment"]), item["learner_id"]) not in pairs:
            raise config.ConfigError(f"Override names an assignment that learner did not submit: {item}")

    total = sum(len(g["submissions"]) * sum(bool(criteria_to_judge(g, u)) for u in units) for g in groups)
    print(f"  Qualification: {found['qualification']}")
    for unit in units:
        print(f"    {unit['unit_code']}  {unit['title']}")
    for note in found["unreadable"]:
        print(f"  WARNING - unit file not readable (it does not mention this qualification): {note}")
    for name in found["beside"]:
        print(f"  WARNING - NOT included although it sits beside this qualification's units: {name}")
    if found["without_qualification"]:
        print(f"  Not included: {len(found['without_qualification'])} unit file(s) that name no qualification.")
    print(f"  {len(groups)} assignment(s), {len(pairs)} submission(s), {len(units)} unit(s): {total} judgement(s)")
    if isinstance(judge, judges.ClaudeCliJudge):
        print("  NOTE: provider claude_cli sends extracted learner evidence to Anthropic.")

    names = {l["learner_id"]: l["name"] for l in learners}
    earlier = prior_runs.Session(run, rules, judge, prior_work, prior_only)
    tally = {"evaluated": 0, "awaiting_judgement": 0, "judge_error": 0}
    pending, output = [], []
    for group in groups:
        entry = {"assignment_id": group["assignment_id"], "title": group["title"],
                 "primary_unit": group["primary_unit"], "submissions": []}
        for lid in sorted(group["submissions"]):
            submission = group["submissions"][lid]
            learner = next(l for l in learners if l["learner_id"] == lid)
            used, attention, unreadable = _submission_evidence(submission, learner, rules)
            subject = {"learner_id": f"{lid}-{group['assignment_id']}", "name": names[lid]}
            mine = [o for o in overrides
                    if o["learner_id"] == lid and str(o["assignment"]) == group["assignment_id"]]
            results, priority = [], []
            for unit in units:
                ids = criteria_to_judge(group, unit)
                if not ids:
                    continue
                listed = []
                if unit["unit_code"] == group["primary_unit"]:
                    listed = [i for i in ids if i in submission["listed"]]
                    priority = listed
                    unknown = sorted(submission["listed"] - set(ids))
                    if unknown:
                        attention.append(f"Folder names list criteria that are not in {unit['unit_code']}: "
                                         + ", ".join(unknown))
                judged = judge_subject(unit, ids, subject, used, [], list(attention), unreadable,
                                       rules, judge, mine, subset=False, priority=listed,
                                       versions=submission.get("versions", []))
                if submission["orphans"] and not used:
                    for result in judged["criteria"]:
                        if result["raw_verdict"] == "not_met" and not any(
                                "assessor override" in r for r in result["rules_applied"]):
                            result.update(needs_review=True, decision="Not Accepted")
                            result["review_reasons"].append(ORPHAN_REASON)
                tally[judged["state"]] += 1
                if judged["state"] != "evaluated":
                    pending.append(f"{subject['learner_id']} [{unit['unit_code']}] "
                                   f"{judged['state']}: {judged['message']}")
                results.append({"unit_code": unit["unit_code"], "state": judged["state"],
                                "message": judged["message"], "criteria": judged["criteria"],
                                "attention": judged["attention"], "assessor_notes": judged["assessor_notes"]})
            entry["submissions"].append({
                "learner_id": lid, "learner_name": names[lid],
                "files": [r["rel_path"] for r in used], "source_items": sorted(submission["items"]),
                "excluded": submission["excluded"], "attention": attention,
                "priority_criteria": priority, "results": results})
        output.append(entry)
        print(f"  {group['assignment_id']}  {group['title']}: {len(entry['submissions'])} submission(s)", flush=True)

    excluded = [{"learner_id": lid, "file": e["file"], "reason": e["reason"]}
                for lid, chosen in selections.items() for e in chosen[1]]
    document = {
        "schema_version": 1, "run_id": manifest["run_id"], "generated": runs.now(),
        "qualification": found["qualification"], "judge_provider": rules["judge"]["provider"],
        "rules": {k: rules.get(k) for k in ("profile_name", "partial_as_met", "ignore_drafts",
                                            "ignore_declarations", "require_verified_citation_for_met")},
        "complete": not (tally["awaiting_judgement"] or tally["judge_error"]),
        "units": [{"unit_code": u["unit_code"], "unit_title": u["title"],
                   "criteria": [{"criterion_id": c["id"], "text": c["text"],
                                 "learning_outcome": f"{o['id']} {o.get('title', '')}".strip()}
                                for o, c in config.iter_criteria(u)]} for u in units],
        "units_without_qualification": found["without_qualification"],
        "unreadable_unit_files": found["unreadable"],
        "units_beside_not_included": found["beside"],
        "excluded_files": excluded, "ignored_files": ignored, "assignments": output}
    document["digest"] = matrix_digest(document)
    schemas.validate(document, "assignment_matrix")
    fsutil.write_json(run.path.joinpath(*MATRIX), document)
    run.update_meta(mode="qualification", qualification=found["qualification"], units_dir=str(units_dir))
    earlier.finish()
    status = "complete" if document["complete"] else "incomplete"
    run.record_stage("criteria_evaluator", status, provider=rules["judge"]["provider"], **tally)
    return {"tally": tally, "pending": pending, "status": status}
