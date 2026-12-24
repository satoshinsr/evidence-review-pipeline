"""Feedback for EVERY learner's EVERY assignment, referencing only the chosen criteria.

Output: outputs/learner_feedback[_held]/<learner>_<assignment>_feedback.md|docx
        outputs/feedback_index.json (schemas/feedback_index.schema.json)
        outputs/assessor_summary.md
"""
from __future__ import annotations

import os

from ..core import fsutil, mdutil, runs, schemas
from . import selection as choosing
from .formatter import (LearnerFeedback, Redactor, learner_stems, load_rules,
                        markdown_to_docx, optional_audits, safe, shortened_note)

NONE_CHOSEN = "No assessment criteria were selected for reference in this feedback."
SCOPE_NOTE = "This is not a decision on a whole unit or the qualification."


class AssignmentFeedback(LearnerFeedback):
    searched = "your current evidence for this assignment"

    def __init__(self, matrix, assignment, submission, chosen, rules, redact, audit=None, hygiene=None):
        results = []
        for item in chosen:
            result = choosing.result_for(submission, item["unit_code"], item["criterion_id"])
            listed = (item["unit_code"] == assignment.get("primary_unit")
                      and item["criterion_id"] in submission.get("priority_criteria", []))
            results.append({**result, "unit_code": item["unit_code"], "listed": listed})
        results.sort(key=lambda r: not r["listed"])  # listed criteria first, order otherwise kept
        accepted = sum(r["decision"] == "Accepted" for r in results)
        entry = {
            "learner_id": submission["learner_id"], "learner_name": submission["learner_name"],
            "criteria": results, "files_reviewed": submission["files"], "scope": "subset",
            "overall": {"decision": "Accepted" if results and accepted == len(results) else "Not Accepted",
                        "accepted": accepted, "assessed": len(results),
                        "needs_review": any(r["needs_review"] for r in results)}}
        super().__init__(None, entry, rules, redact, audit, hygiene)
        self.matrix, self.assignment = matrix, assignment

    def title(self, result):
        label = f"{safe(result['unit_code'])} AC {result['criterion_id']}"
        if result.get("listed"):
            label += " (listed for this assignment)"
        return f"{label} - {safe(result['text'])}" if self.rules["include_criterion_text"] else label

    def short_label(self, result):
        """'AC 1.1'. If two referenced criteria share a number (two units in one file), every
        criterion also carries its unit's name. Learners never see unit codes."""
        ids = [r["criterion_id"] for r in self.entry["criteria"]]
        if len(ids) == len(set(ids)):
            return f"AC {result['criterion_id']}"
        title = next(u["unit_title"] for u in self.matrix["units"] if u["unit_code"] == result["unit_code"])
        return f"AC {result['criterion_id']} ({safe(title)})"

    def done_well(self):
        return super().done_well() if self.entry["criteria"] else [NONE_CHOSEN, ""]

    def improve(self):
        return super().improve() if self.entry["criteria"] else [NONE_CHOSEN, ""]

    def decisions(self):
        if not self.entry["criteria"]:
            return [NONE_CHOSEN + " No acceptance decision is given here.", ""]
        rows = [(r["unit_code"], f"AC {r['criterion_id']}", safe(r["text"]), self.decision_text(r))
                for r in self.entry["criteria"]]
        total = self.entry["overall"]
        label = self.wording["accepted" if total["decision"] == "Accepted" else "not_accepted"]
        if total["needs_review"]:
            label += f" ({self.wording['pending_note']})"
        action = self.wording.get("unmet_label")
        if action and any(self.action_label(r) for r in self.entry["criteria"]):
            label += f" - {action}"
        headers, extra = ["Unit", "Criterion", "Requirement", "Evidence decision"], []
        listed = [r for r in self.entry["criteria"] if r["listed"]]
        if self.concise:  # no unit codes or listed markers; short_label keeps shared numbers apart
            headers = headers[1:]
            rows = [(self.short_label(r), *row[2:]) for r, row in zip(self.entry["criteria"], rows)]
        elif listed:
            rows = [(u, c + (" (listed)" if r["listed"] else ""), t, d)
                    for (u, c, t, d), r in zip(rows, self.entry["criteria"])]
            extra = [f"Listed for this assignment: {sum(r['decision'] == 'Accepted' for r in listed)} of "
                     f"{len(listed)} accepted.", ""]
        scope = self.wording.get("scope_note", SCOPE_NOTE)  # set to "" to leave the sentence out
        return [mdutil.table(headers, rows), "",
                f"**Overall: {label}** - {total['accepted']} of {total['assessed']} referenced criteria "
                "accepted for this assignment." + (f" {scope}" if scope else ""),
                ""] + extra

    def render(self, held: bool) -> str:
        out = [f"# Assessment feedback - {safe(self.entry['learner_name'])}", "",
               f"Qualification: {safe(self.matrix['qualification'])}", "",
               f"Assignment: {self.clean(self.assignment['title'])}", ""]
        if held:
            out += [f"> **{self.wording['held_banner']}**", ""]
        out += self.sections()
        return "\n".join(out).rstrip() + "\n"


def writable(path) -> bool:
    """False if the file exists and cannot be written, for example because it is open in Word."""
    if not fsutil.exists(path):
        return True
    try:
        with open(fsutil.lp(path), "r+b"):
            return True
    except PermissionError:
        return False


def publish(planned, folders, output_format) -> list:
    """Bring the feedback folders in line with `planned` {path without suffix: Markdown}.

    A learner's files are rewritten only when their text changes. A learner's files that cannot
    be written are all left exactly as they were, and their names are returned."""
    kinds = ["md", "docx"] if output_format == "both" else [output_format]
    locked, keep = [], set()
    for base, text in planned.items():
        paths = [base.parent / f"{base.name}.{kind}" for kind in kinds]
        keep.update(paths)
        markdown = base.parent / f"{base.name}.md"
        if ("md" in kinds and all(fsutil.exists(p) for p in paths) and fsutil.read_text(markdown) == text):
            continue  # unchanged: leave both copies untouched
        if not all(writable(p) for p in paths):
            locked.append(base.name)
            continue
        for path, kind in zip(paths, kinds):
            if kind == "md":
                fsutil.write_text(path, text)
            else:
                fsutil.write_bytes(path, markdown_to_docx(text))
    for folder in folders:  # never leave an out-of-date decision behind
        if not fsutil.exists(folder):
            continue
        for name in sorted(os.listdir(fsutil.lp(folder))):
            path = folder / name
            if name.startswith("~$") or not name.endswith(("_feedback.md", "_feedback.docx")) or path in keep:
                continue
            if writable(path):
                os.remove(fsutil.lp(path))
            else:
                locked.append(name)
    return sorted(set(locked))


def write_all(run, matrix, chosen_document, rules_path=None, output_format=None) -> dict:
    rules = load_rules(run, rules_path, output_format)
    manifest = run.load_manifest()
    audit, hygiene = optional_audits(run)
    roster = {l["learner_id"]: l for l in manifest["learners"]}
    stems = learner_stems(roster)
    released, held_dir = run / "outputs" / "learner_feedback", run / "outputs" / "learner_feedback_held"
    planned = {}
    chosen = {s["assignment_id"]: s for s in chosen_document["selections"]}
    entries, withheld, shortened = [], [], []
    for assignment in matrix["assignments"]:
        slug = f"{assignment['assignment_id']}_{fsutil.slug(assignment['title'])[:40]}"
        for submission in assignment["submissions"]:
            lid = submission["learner_id"]
            picks = choosing.criteria_for(chosen[assignment["assignment_id"]], lid)
            if not picks and "by_learner" in chosen[assignment["assignment_id"]]:
                withheld.append((submission["learner_name"], assignment["assignment_id"],
                                 "No feedback file: nothing submitted to reference for this learner"))
                continue
            redact = Redactor(roster[lid], manifest["learners"])
            builder = AssignmentFeedback(matrix, assignment, submission, picks,
                                         rules, redact, audit, hygiene)
            held = builder.entry["overall"]["needs_review"]
            text = builder.render(held)
            leaks = redact.leaks(text)
            if builder.shortened:
                shortened.append(f"- {submission['learner_name']}, {assignment['assignment_id']}: "
                                 f"{shortened_note(builder.shortened)}")
            if leaks:
                withheld.append((submission["learner_name"], assignment["assignment_id"],
                                 f"NOT WRITTEN: text still contained another learner's name ({', '.join(leaks)})"))
                continue
            stem = f"{stems[lid]}_{slug}"
            target, written = held_dir if held else released, []
            planned[target / f"{stem}_feedback"] = text
            written = [f"{target.name}/{stem}_feedback.{kind}" for kind in ("md", "docx")
                       if rules["format"] in (kind, "both")]
            total = builder.entry["overall"]
            entries.append({
                "assignment_id": assignment["assignment_id"], "assignment_title": assignment["title"],
                "learner_id": lid, "learner_name": submission["learner_name"], "held": held,
                "files": written, "referenced": picks,
                "accepted": total["accepted"],
                "decision": total["decision"] if total["assessed"] else "No criteria referenced"})
    locked = publish(planned, (released, held_dir), rules["format"])
    index = {"schema_version": 1, "matrix_digest": matrix["digest"], "generated": runs.now(), "entries": entries}
    schemas.validate(index, "feedback_index")
    fsutil.write_json(run / "outputs" / "feedback_index.json", index)
    notes = run / "assessor_notes.md"  # the assessor's own notes on this run, if any
    fsutil.write_text(run / "outputs" / "assessor_summary.md",
                      assessor_summary(matrix, chosen_document, entries, withheld, audit, hygiene,
                                       shortened, fsutil.read_text(notes) if fsutil.exists(notes) else ""))
    held = sum(e["held"] for e in entries)
    info = {"released": len(entries) - held, "held": held, "not_written": len(withheld)}
    run.record_stage("feedback_formatter", "complete", **info, locked=len(locked))
    return {**info, "locked": locked}


def assessor_summary(matrix, chosen_document, entries, withheld, audit, hygiene, shortened=(),
                     run_notes="") -> str:
    out = ["# Assessor summary (internal - do not send to learners)", "",
           f"- Run: `{matrix['run_id']}`", f"- Qualification: {matrix['qualification']}",
           f"- Units checked: {', '.join(u['unit_code'] for u in matrix['units'])}",
           f"- Judge: `{matrix['judge_provider']}` | "
           + ", ".join(f"{k}={v}" for k, v in matrix["rules"].items()),
           f"- Criteria chosen: {chosen_document['chosen_at']} ({chosen_document['how']})", ""]
    if run_notes.strip():
        out += ["## Run notes (from assessor_notes.md in the run folder)", "", run_notes.strip(), ""]
    if matrix["judge_provider"] == "keyword":
        out += ["> **PROVISIONAL:** keyword triage was used. It does not assess.", ""]
    if audit is None:
        out += ["> The date audit has not been run for this run folder.", ""]
    out += ["## Your selection", "", "~~~text", choosing.describe(matrix, chosen_document["selections"]),
            "~~~", "", "## Feedback written (every learner, every assignment)", "",
            mdutil.table(["Assignment", "Learner", "Referenced accepted", "Release", "File"], [
                (f"{e['assignment_id']} {e['assignment_title']}", e["learner_name"],
                 f"{e['accepted']}/{len(e['referenced'])} - {e['decision']}",
                 "HOLD" if e["held"] else "Ready", "; ".join(e["files"])) for e in entries]), ""]
    if shortened:
        out += ["## Comments to check", "", *shortened, ""]
    if withheld:
        out += ["## Feedback not produced", "", mdutil.table(["Learner", "Assignment", "Why"], withheld), ""]
    out += ["## Full marking: every criterion detected, whether or not it was referenced", ""]
    coverage = {}
    for assignment in matrix["assignments"]:
        out += [f"### {assignment['assignment_id']} {assignment['title']}", ""]
        for submission in assignment["submissions"]:
            out.append(f"**{submission['learner_name']}** - files: {', '.join(submission['files']) or 'none'}")
            for unit in submission["results"]:
                met = [r for r in unit["criteria"] if r["final_status"] == "Met"]
                coverage.setdefault((submission["learner_name"], unit["unit_code"]), set()).update(
                    r["criterion_id"] for r in met if not r["needs_review"])
                listed = ", ".join(r["criterion_id"] + (" (unconfirmed)" if r["needs_review"] else "")
                                   for r in met) or "none"
                out.append(f"- {unit['unit_code']}: met {listed}")
                out += [f"  - note: {mdutil.one_line(n, 400)}" for n in unit["assessor_notes"]]
            chosen = choosing.criteria_for(next(s for s in chosen_document["selections"]
                                                if s["assignment_id"] == assignment["assignment_id"]),
                                           submission["learner_id"])
            for item in chosen:
                result = choosing.result_for(submission, item["unit_code"], item["criterion_id"])
                reasons = result["review_reasons"] + result["rules_applied"]
                if reasons:
                    out.append(f"- referenced {item['unit_code']} {item['criterion_id']}: "
                               f"{mdutil.one_line('; '.join(reasons), 400)}")
            out += [f"- attention: {mdutil.one_line(a, 400)}" for a in submission["attention"]]
            out.append("")
    totals = {u["unit_code"]: len(u["criteria"]) for u in matrix["units"]}
    out += ["## Coverage per learner and unit (confirmed, across all their assignments)", "",
            "Each assignment was judged on its own. A criterion needing evidence from two assignments "
            "together is not counted.", "",
            mdutil.table(["Learner", "Unit", "Criteria met"],
                         [(name, unit, f"{len(ids)}/{totals[unit]}: {', '.join(sorted(ids)) or 'none'}")
                          for (name, unit), ids in sorted(coverage.items())]), ""]
    excluded = [f"- {e['learner_id']} {e['file']} - {e['reason']}" for e in matrix["excluded_files"]]
    excluded += [f"- ignored by assignment config: {x}" for x in matrix["ignored_files"]]
    out += ["## Files excluded from judging", ""] + (excluded or ["None."])
    out += ["", "## Date and consistency audit", ""]
    if audit:
        out += [f"{len(audit['findings'])} flagged date(s), {len(audit['consistency'])} consistency note(s). "
                "Detail: `audits/date_audit_summary.md`, and one `audits/<learner>_date_checks.md` "
                "per learner."]
    else:
        out += ["Not run."]
    problems = [f for f in (hygiene or {}).get("findings", []) if f["severity"] != "info"]
    out += ["", "## File hygiene", "",
            f"{len(problems)} item(s) to look at. Detail: `audits/hygiene_report.md`.", ""]
    return "\n".join(out)
