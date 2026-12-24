"""Evaluate every criterion of each active unit, independently, for each learner.

Input : cache/extracted_evidence.jsonl + unit spec(s) + marking rules
Output: evaluations/<unit_code>_evaluation.json (schemas/evaluation.schema.json)
"""
from __future__ import annotations

import os
import re

from ..core import config, fsutil, runs, schemas
from . import judges, packet, prior_runs, rules as rulebook


def select_criteria(units: list, requested) -> dict:
    """unit_code -> criterion ids. Everything, unless an explicit subset is requested.
    Subset entries are "1.2" (every unit that has it) or "UNIT/CODE:1.2"."""
    every = {u["unit_code"]: [c["id"] for _, c in config.iter_criteria(u)] for u in units}
    if not requested:
        return every
    chosen = {code: [] for code in every}
    for item in requested:
        unit_code, _, cid = item.rpartition(":")
        matched = False
        for code, ids in every.items():
            if cid in ids and unit_code in ("", code):
                chosen[code].append(cid)
                matched = True
        if not matched:
            raise config.ConfigError(f"Criterion '{item}' does not exist in the supplied unit spec(s)")
    return {code: [i for i in every[code] if i in ids] for code, ids in chosen.items() if ids}


def load_overrides(path, learners, units) -> list:
    if not path:
        return []
    items = config.load_data(path).get("overrides") or []
    ids = {l["learner_id"].lower(): l["learner_id"] for l in learners}
    ids.update({l["name"].lower(): l["learner_id"] for l in learners})
    known = {u["unit_code"]: {c["id"] for _, c in config.iter_criteria(u)} for u in units}
    for item in items:
        missing = [k for k in ("learner", "unit_code", "criterion_id", "decision", "assessor", "reason")
                   if not item.get(k)]
        if missing:
            raise config.ConfigError(f"Override is missing {missing}: {item}")
        if item["decision"] not in ("Met", "Not Met"):
            raise config.ConfigError(f"Override decision must be 'Met' or 'Not Met': {item}")
        if str(item["learner"]).lower() not in ids:
            raise config.ConfigError(f"Override names an unknown learner: {item['learner']}")
        item["criterion_id"] = str(item["criterion_id"])
        if item["unit_code"] in known and item["criterion_id"] not in known[item["unit_code"]]:
            raise config.ConfigError(f"Override names an unknown criterion: {item}")
        item["learner_id"] = ids[str(item["learner"]).lower()]
    return items


def evaluate_learner(unit, criteria_ids, learner, records, rules, judge, overrides, subset):
    used, excluded, attention, unreadable = packet.select_evidence(records, rules)
    attention += packet.suspicious_segments(used, rules)
    mine = [o for o in overrides
            if o["learner_id"] == learner["learner_id"] and not o.get("assignment")]
    return judge_subject(unit, criteria_ids, learner, used, excluded, attention, unreadable,
                         rules, judge, mine, subset, versions=packet.version_records(records, rules))


def judge_subject(unit, criteria_ids, learner, used, excluded, attention, unreadable,
                  rules, judge, overrides, subset, priority=(), versions=()):
    """Judge one set of evidence against one unit and enforce the rules.
    `overrides` must already be limited to this subject."""
    base = {"learner_id": learner["learner_id"], "learner_name": learner["name"],
            "scope": "subset" if subset else "full", "overall": None, "criteria": [],
            "files_reviewed": [r["rel_path"] for r in used], "files_excluded": excluded,
            "attention": attention, "assessor_notes": [], "cross_unit_references": []}
    request, truncated = packet.build_request(unit, criteria_ids, learner, used, rules, priority, versions)
    if truncated:
        attention.append("Evidence exceeded max_chars_per_request and was truncated.")
    if used:
        state, response, message = judge.judge(request, unit)
    else:  # nothing to judge: never ask a model to assess an empty portfolio
        state, message = "evaluated", ""
        response = {"criteria": [{"criterion_id": i, "verdict": "not_met", "citations": [],
                                  "rationale": "no readable current evidence"} for i in criteria_ids]}
    if state != "evaluated":
        return {**base, "state": state, "message": message}

    answers = {}
    for entry in response["criteria"]:
        cid = str(entry["criterion_id"])
        if cid in answers:
            attention.append(f"The judge returned criterion {cid} twice; the first result was used.")
        elif cid not in criteria_ids:
            attention.append(f"The judge returned '{cid}', which is not being assessed in this unit; ignored.")
        else:
            answers[cid] = entry
    index = rulebook.EvidenceIndex([*used, *versions], request)
    context = {"truncated": truncated, "unreadable_files": unreadable,
               "provisional": judge.provisional and bool(used)}
    results = []
    for outcome, criterion in config.iter_criteria(unit):
        if criterion["id"] not in criteria_ids:
            continue
        result = rulebook.apply_rules(outcome, criterion, answers.get(criterion["id"]),
                                      index, rules, context)
        for override in overrides:
            if (override["unit_code"], override["criterion_id"]) == (unit["unit_code"], criterion["id"]):
                rulebook.apply_override(result, override)
        results.append(result)
    notes = list(response.get("assessor_notes", []))
    notes += [f"Cross-unit note from judge (not credited): {n}" for n in response.get("cross_unit_notes", [])]
    return {**base, "state": "evaluated", "message": "", "criteria": results,
            "overall": rulebook.overall(results, judge.provisional), "assessor_notes": notes}


def evaluation_path(run, unit_code):
    return run / "evaluations" / f"{fsutil.slug(unit_code)}_evaluation.json"


def add_cross_unit_references(run) -> None:
    """Reference notes across every evaluation in the run. Decisions are never changed."""
    folder = run / "evaluations"
    documents = {n: fsutil.read_json(folder / n) for n in sorted(os.listdir(fsutil.lp(folder)))
                 if n.endswith("_evaluation.json")}
    codes = [d["unit_code"] for d in documents.values()]
    evidence = {}
    for record in run.load_evidence():
        evidence.setdefault(record["doc_id"], record)
    for name, document in documents.items():
        for learner in document["learners"]:
            refs = []
            mine = {c["doc_id"]: c["file"] for r in learner["criteria"] for c in r["citations"]}
            for other in documents.values():
                if other["unit_code"] == document["unit_code"]:
                    continue
                for entry in other["learners"]:
                    if entry["learner_id"] != learner["learner_id"]:
                        continue
                    cited = {}
                    for r in entry["criteria"]:
                        for c in r["citations"]:
                            if c["doc_id"] in mine:
                                cited.setdefault(c["doc_id"], set()).add(r["criterion_id"])
                    for doc_id, ids in sorted(cited.items()):
                        refs.append(f"'{mine[doc_id]}' is also cited for unit {other['unit_code']} "
                                    f"(criteria {', '.join(sorted(ids))}). Reference only; no credit transferred.")
            reviewed = set(learner["files_reviewed"])
            for record in evidence.values():
                if record["learner_id"] != learner["learner_id"] or record["rel_path"] not in reviewed:
                    continue
                text = "\n".join(s["text"] for s in record["segments"])
                for code in codes:
                    if code != document["unit_code"] and re.search(
                            re.escape(code).replace("/", r"\s*/\s*"), text, re.I):
                        refs.append(f"'{record['rel_path']}' mentions unit {code}. Reference only; not credited.")
            learner["cross_unit_references"] = sorted(set(refs))
        schemas.validate(document, "evaluation", name)
        fsutil.write_json(folder / name, document)


def run_evaluation(run, unit_paths=None, rules_path=None, provider=None, subset=None,
                   overrides_path=None, learner_ids=None, prior_work=None, prior_only=None) -> dict:
    manifest = run.load_manifest()
    if run.meta.get("mode") == "qualification":
        raise config.ConfigError("This is a qualification-wide run: all its units are marked per "
                                 "assignment. Re-run without --unit (see --qualification).")
    units = run.resolve_units(unit_paths)
    if not units:
        raise config.ConfigError("No unit specification supplied. Use --unit <spec file>.")
    rules = run.resolve_config("marking_rules", rules_path)
    if provider:
        rules["judge"]["provider"] = provider
        run.save_snapshot("marking_rules", rules)
    judge = judges.make_judge(run, rules)
    selection = select_criteria(units, subset)
    previous_overrides = run / "config_snapshot" / "overrides.yaml"
    if overrides_path:
        run.save_snapshot("overrides", config.load_data(overrides_path))
    overrides = load_overrides(previous_overrides if fsutil.exists(previous_overrides) else None,
                               manifest["learners"], units)
    if judge.__class__ is judges.ClaudeCliJudge:
        print("  NOTE: provider claude_cli sends extracted learner evidence to Anthropic.")

    by_learner = {}
    for record in run.load_evidence():
        by_learner.setdefault(record["learner_id"], []).append(record)
    learners = manifest["learners"]
    if learner_ids:
        learners = [l for l in learners if l["learner_id"] in learner_ids]
        if not learners:
            raise config.ConfigError(f"No learners match {learner_ids}")

    earlier = prior_runs.Session(run, rules, judge, prior_work, prior_only)
    tally = {"evaluated": 0, "awaiting_judgement": 0, "judge_error": 0}
    pending = []
    for unit in units:
        code = unit["unit_code"]
        if code not in selection:
            continue
        ids = selection[code]
        path = evaluation_path(run, code)
        done = {}
        if learner_ids and fsutil.exists(path):  # keep the other learners' results
            done = {l["learner_id"]: l for l in fsutil.read_json(path)["learners"]}
        for learner in learners:
            entry = evaluate_learner(unit, ids, learner, by_learner.get(learner["learner_id"], []),
                                     rules, judge, overrides, bool(subset))
            tally[entry["state"]] += 1
            if entry["state"] != "evaluated":
                pending.append(f"{learner['learner_id']} [{code}] {entry['state']}: {entry['message']}")
            done[learner["learner_id"]] = entry
            print(f"  {code}  {learner['learner_id']}: {entry['state']}", flush=True)
        document = {"schema_version": 1, "run_id": manifest["run_id"], "generated": runs.now(),
                    "unit_code": code, "unit_title": unit["title"],
                    "scope": "subset" if subset else "full", "criteria_assessed": ids,
                    "judge_provider": rules["judge"]["provider"],
                    "rules": {k: rules.get(k) for k in (
                        "profile_name", "partial_as_met", "ignore_drafts", "ignore_declarations",
                        "require_verified_citation_for_met")},
                    "learners": [done[k] for k in sorted(done)]}
        schemas.validate(document, "evaluation", path.name)
        fsutil.write_json(path, document)
    add_cross_unit_references(run)
    earlier.finish()
    status = "complete" if not (tally["awaiting_judgement"] or tally["judge_error"]) else "incomplete"
    run.update_meta(criteria_subset=list(subset) if subset else None)
    run.record_stage("criteria_evaluator", status, provider=rules["judge"]["provider"], **tally)
    return {"tally": tally, "pending": pending, "status": status}
