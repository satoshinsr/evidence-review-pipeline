"""The grouped criteria summary, and your choice of criteria for every assignment at once.

Input : assignments/assignment_matrix.json
Output: selection/criteria_summary.md, selection/criteria_selection.template.yaml,
        selection/criteria_selection.json (schemas/criteria_selection.schema.json)
"""
from __future__ import annotations

import re

from ..core import config, fsutil, mdutil, runs, schemas

MATRIX = ("assignments", "assignment_matrix.json")


def load_matrix(run) -> dict:
    path = run.path.joinpath(*MATRIX)
    if not fsutil.exists(path):
        raise runs.RunError("No qualification-wide results. Run criteria_evaluator --qualification first.")
    matrix = fsutil.read_json(path)
    schemas.validate(matrix, "assignment_matrix")
    if not matrix["complete"]:
        raise runs.RunError("Evaluation across the qualification's units is not complete yet, so criteria "
                            "cannot be chosen. Finish the judgements, then run resume.")
    return matrix


def summary_code(matrix) -> str:
    return matrix["digest"][:10]


def catalogue(matrix) -> list:
    """Numbered criteria: [(number, unit_code, criterion_id, text)]."""
    items = []
    for unit in matrix["units"]:
        for criterion in unit["criteria"]:
            items.append((len(items) + 1, unit["unit_code"], criterion["criterion_id"], criterion["text"]))
    return items


def result_for(submission, unit_code, criterion_id):
    for unit in submission["results"]:
        if unit["unit_code"] == unit_code:
            for result in unit["criteria"]:
                if result["criterion_id"] == criterion_id:
                    return result
    return None


def detection(matrix, assignment, unit_code, criterion_id) -> dict:
    met, unconfirmed, not_met = [], [], []
    for submission in assignment["submissions"]:
        result = result_for(submission, unit_code, criterion_id)
        if result and result["final_status"] == "Met":
            (unconfirmed if result["needs_review"] else met).append(submission["learner_name"])
        else:
            not_met.append(submission["learner_name"])
    return {"met": met, "unconfirmed": unconfirmed, "not_met": not_met}


def matched_numbers(matrix, assignment) -> list:
    found = []
    for number, unit, cid, _ in catalogue(matrix):
        d = detection(matrix, assignment, unit, cid)
        if d["met"] or d["unconfirmed"]:
            found.append(number)
    return found


def compact(numbers) -> str:
    """[1,2,3,7] -> '1-3,7'."""
    parts, numbers = [], sorted(numbers)
    while numbers:
        end = 0
        while end + 1 < len(numbers) and numbers[end + 1] == numbers[end] + 1:
            end += 1
        parts.append(str(numbers[0]) if end == 0 else
                     f"{numbers[0]},{numbers[1]}" if end == 1 else f"{numbers[0]}-{numbers[end]}")
        numbers = numbers[end + 1:]
    return ",".join(parts) or "none"


def render_summary(matrix) -> str:
    items = catalogue(matrix)
    lines = [f"CRITERIA SELECTION - {matrix['qualification']}",
             f"Summary code: {summary_code(matrix)}",
             f"Units checked ({len(matrix['units'])}): " + ", ".join(u["unit_code"] for u in matrix["units"])]
    if matrix["units_without_qualification"]:
        lines.append(f"Not checked: {len(matrix['units_without_qualification'])} unit file(s) naming no qualification.")
    for note in matrix.get("unreadable_unit_files", []):
        lines.append(f"WARNING - unit file not readable, so not checked: {note}")
    for name in matrix.get("units_beside_not_included", []):
        lines.append(f"WARNING - NOT checked although it sits beside this qualification's units: {name}")
    if matrix["judge_provider"] == "keyword":
        lines.append("PROVISIONAL: keyword triage matches words and does not assess. Do not rely on these matches.")
    lines += ["", "ALL CRITERIA (use the numbers to choose)"]
    for unit in matrix["units"]:
        lines.append(f"  {unit['unit_code']} - {unit['unit_title']}")
        lines += [f"    [{n}] AC {cid} {mdutil.one_line(text, 90)}"
                  for n, code, cid, text in items if code == unit["unit_code"]]
    lines += ["", "DETECTED MATCHES, GROUPED BY ASSIGNMENT"]
    for assignment in matrix["assignments"]:
        people = [s["learner_name"] for s in assignment["submissions"]]
        lines += ["", f"{assignment['assignment_id']}  {assignment['title']}",
                  f"    submitted by {len(people)}: {', '.join(people)}"]
        numbers = matched_numbers(matrix, assignment)
        for number, unit, cid, text in items:
            if number not in numbers:
                continue
            d = detection(matrix, assignment, unit, cid)
            note = f"met {len(d['met'])}/{len(people)}"
            if d["unconfirmed"]:
                note += f", unconfirmed {len(d['unconfirmed'])} ({', '.join(d['unconfirmed'])})"
            if d["not_met"]:
                note += f"; not met: {', '.join(d['not_met'])}"
            lines.append(f"    [{number}] {unit} AC {cid} - {note}")
        if not numbers:
            lines.append("    no criterion was detected for anyone")
        lines.append(f"    detected numbers: {compact(numbers)}")
    lines += ["", "Each assignment is judged only on its own files. Evidence split across two assignments is "
                  "not combined."]
    return "\n".join(lines)


HOW_TO = """Choose criteria for EVERY assignment in one go:  ID=choices; ID=choices
  choices: numbers and ranges (1,3-5), matched (all detected), UNIT:criterion, or none
  *=matched fills every assignment you did not name.   Example:  A01=1,2; A02=matched; A03=none"""


def write_summary(run, matrix) -> str:
    text = render_summary(matrix)
    folder = run / "selection"
    fsutil.write_text(folder / "criteria_summary.md",
                      "# Criteria selection (internal - contains all learners)\n\n~~~text\n"
                      + text.replace("~~~", "~ ~ ~") + "\n\n" + HOW_TO + "\n~~~\n")
    template = ["# Fill in every assignment, then:",
                "#   python -m marking_agent feedback_formatter select --run <run> --selection <this file>",
                "# Values: numbers/ranges, matched, UNIT:criterion, or none. Empty values are refused.",
                f"summary_code: {summary_code(matrix)}", "selections:"]
    for assignment in matrix["assignments"]:
        template.append(f"  {assignment['assignment_id']}:    "
                        f"# {mdutil.one_line(assignment['title'])} | detected: "
                        f"{compact(matched_numbers(matrix, assignment))}")
    path = folder / "criteria_selection.template.yaml"
    current = rf"(?m)^summary_code:[ \t]*{summary_code(matrix)}[ \t\r]*$"  # either line ending
    if not (fsutil.exists(path) and re.search(current, fsutil.read_text(path))):
        fsutil.write_text(path, "\n".join(template) + "\n")  # a filled-in current template is kept
    return text


def split_choices(text: str) -> dict:
    """'A01=1,2; A02=matched' -> {'A01': '1,2', 'A02': 'matched'}."""
    choices = {}
    for part in re.split(r"[;\n]", text):
        if not part.strip():
            continue
        key, separator, value = part.partition("=")
        if not separator or not key.strip():
            raise config.ConfigError(f"Cannot read '{part.strip()}'. Write ID=choices.")
        if key.strip().lower() in (k.lower() for k in choices):
            raise config.ConfigError(f"{key.strip()} is given twice")
        choices[key.strip()] = value.strip()
    return choices


def resolve(matrix, choices: dict) -> list:
    """Turn raw choices into [{assignment_id, title, criteria}] covering EVERY assignment."""
    items = catalogue(matrix)
    known = {a["assignment_id"].lower(): a for a in matrix["assignments"]}
    given, default = {}, None
    for key, value in choices.items():
        if key == "*":
            default = value
            continue
        if str(key).lower() not in known:
            raise config.ConfigError(f"Unknown assignment '{key}'. Known: "
                                     + ", ".join(a["assignment_id"] for a in matrix["assignments"]))
        given[str(key).lower()] = value
    missing = [a["assignment_id"] for k, a in known.items()
               if default is None and (given.get(k) is None or not str(given.get(k)).strip())]
    if missing:
        raise config.ConfigError(f"Choose criteria for every assignment. Missing: {', '.join(missing)}")
    result = []
    for key, assignment in known.items():
        value = given.get(key)
        if value is None or not str(value).strip():
            value = default
        if isinstance(value, list):
            tokens = [str(v) for v in value]
        else:
            tokens = str(value).split(",")
        tokens = [t.strip() for t in tokens if t.strip()]
        aid = assignment["assignment_id"]
        chosen = set()
        if [t.lower() for t in tokens] != ["none"]:
            if not tokens:
                raise config.ConfigError(f"{aid} has no choices")
            for token in tokens:
                if token.lower() == "matched":
                    numbers = matched_numbers(matrix, assignment)
                    if not numbers:
                        raise config.ConfigError(f"Nothing was detected for {aid}, so 'matched' selects "
                                                 "nothing. Give numbers, or none.")
                    chosen.update(numbers)
                elif re.fullmatch(r"\d+(\s*-\s*\d+)?", token):
                    first, _, last = token.partition("-")
                    span = range(int(first), int(last or first) + 1)
                    if not span or span[0] < 1 or span[-1] > len(items):
                        raise config.ConfigError(f"{aid}: '{token}' is not within 1-{len(items)}")
                    chosen.update(span)
                else:
                    unit, _, cid = token.rpartition(":")
                    hits = [n for n, code, c, _ in items if code == unit.strip() and c == cid.strip()]
                    if not hits:
                        raise config.ConfigError(f"{aid}: cannot read choice '{token}'")
                    chosen.update(hits)
        result.append({"assignment_id": aid, "title": assignment["title"],
                       "criteria": [{"unit_code": code, "criterion_id": cid}
                                    for n, code, cid, _ in items if n in chosen]})
    return result


def automatic(matrix) -> list:
    """No questions: each assignment references EVERY criterion of its own unit, so unmet ones
    show as needing action. An assignment with no unit of its own references what was detected."""
    choices = {}
    numbers = catalogue(matrix)
    for assignment in matrix["assignments"]:
        unit = assignment.get("primary_unit")
        chosen = ([n for n, code, _, _ in numbers if code == unit] if unit
                  else matched_numbers(matrix, assignment))
        choices[assignment["assignment_id"]] = ",".join(map(str, chosen)) or "none"
    return resolve(matrix, choices)


def per_learner(matrix, choices: dict) -> list:
    """{assignment_id: {learner_id: ["UNIT:criterion", ...]}} for EVERY learner in EVERY
    assignment. An empty list means that learner gets no feedback file for that assignment."""
    order = [(code, cid) for _, code, cid, _ in catalogue(matrix)]
    unknown = set(choices) - {a["assignment_id"] for a in matrix["assignments"]}
    if unknown:
        raise config.ConfigError(f"Unknown assignment(s) in the learner criteria: {', '.join(sorted(unknown))}")
    result = []
    for assignment in matrix["assignments"]:
        aid = assignment["assignment_id"]
        given = choices.get(aid) or {}
        present = {s["learner_id"] for s in assignment["submissions"]}
        if set(given) != present:
            raise config.ConfigError(
                f"List every learner of assignment {aid} (an empty list for none). "
                f"Missing: {', '.join(sorted(present - set(given))) or '-'}; "
                f"not in this assignment: {', '.join(sorted(set(given) - present)) or '-'}")
        by_learner, union = {}, set()
        for lid in sorted(given):
            picks = set()
            for token in given[lid] or []:
                code, _, cid = str(token).rpartition(":")
                if (code, cid) not in order:
                    raise config.ConfigError(f"{aid} {lid}: '{token}' is not a criterion of the units checked "
                                             "(write UNIT/CODE:criterion)")
                picks.add((code, cid))
            union |= picks
            by_learner[lid] = [{"unit_code": c, "criterion_id": i} for c, i in order if (c, i) in picks]
        result.append({"assignment_id": aid, "title": assignment["title"], "by_learner": by_learner,
                       "criteria": [{"unit_code": c, "criterion_id": i} for c, i in order if (c, i) in union]})
    return result


def criteria_for(item: dict, learner_id: str) -> list:
    """The criteria referenced for one learner in one saved selection entry."""
    return item["by_learner"].get(learner_id, []) if "by_learner" in item else item["criteria"]


def describe(matrix, selections) -> str:
    """What was chosen, with the consequences worth checking before it is written."""
    lines, warnings = ["YOUR SELECTION"], []
    numbers = {(code, cid): n for n, code, cid, _ in catalogue(matrix)}
    by_id = {a["assignment_id"]: a for a in matrix["assignments"]}
    for item in selections:
        chosen = [numbers[(c["unit_code"], c["criterion_id"])] for c in item["criteria"]]
        lines.append(f"  {item['assignment_id']} {item['title']}: {compact(chosen)}")
        assignment = by_id[item["assignment_id"]]
        if not chosen:
            warnings.append(f"{item['assignment_id']}: no criteria; its feedback will say none were referenced")
        for c in item["criteria"]:
            label = f"{c['unit_code']} AC {c['criterion_id']}"
            found = detection(matrix, assignment, c["unit_code"], c["criterion_id"])
            if not (found["met"] or found["unconfirmed"]):
                warnings.append(f"{item['assignment_id']}: {label} was not detected for anyone")
            for submission in assignment["submissions"]:
                if submission["learner_name"] not in found["not_met"]:
                    continue
                elsewhere = [a["assignment_id"] for a in matrix["assignments"]
                             if a["assignment_id"] != item["assignment_id"]
                             for s in a["submissions"] if s["learner_id"] == submission["learner_id"]
                             and (result_for(s, c["unit_code"], c["criterion_id"]) or {}).get("final_status") == "Met"]
                if elsewhere:
                    warnings.append(f"{item['assignment_id']}: {submission['learner_name']} will be told {label} is "
                                    f"not met here, although it is met in {', '.join(elsewhere)}")
    if warnings:
        lines += ["", "CHECK:"] + [f"  - {w}" for w in warnings]
    return "\n".join(lines)


def save(run, matrix, selections, how: str) -> dict:
    document = {"schema_version": 1, "qualification": matrix["qualification"],
                "matrix_digest": matrix["digest"], "chosen_at": runs.now(), "how": how,
                "selections": selections}
    schemas.validate(document, "criteria_selection")
    fsutil.write_json(run / "selection" / "criteria_selection.json", document)
    return document


def load_valid(run, matrix):
    """The saved selection, only if it was made against exactly these results."""
    path = run / "selection" / "criteria_selection.json"
    if not fsutil.exists(path):
        return None, "no criteria have been chosen yet"
    document = fsutil.read_json(path)
    schemas.validate(document, "criteria_selection")
    if document["matrix_digest"] != matrix["digest"]:
        return None, "the marking results changed after your selection, so it must be made again"
    if {s["assignment_id"] for s in document["selections"]} != {a["assignment_id"] for a in matrix["assignments"]}:
        return None, "the selection does not cover every assignment"
    return document, ""


def check_code(matrix, given):
    if str(given or "").strip() != summary_code(matrix):
        raise config.ConfigError(
            "The summary code is missing or out of date. Read the current summary (feedback_formatter "
            "summary) and use its code, so the numbers mean what you saw.")


def prompt(matrix, ask=input, echo=print):
    """Interactive, all assignments in one block. Returns selections, or None if abandoned."""
    while True:
        echo("\n" + HOW_TO + "\nEnter your choices (one or more lines), then a blank line:")
        lines = []
        try:
            while True:
                line = ask("> ")
                if not line.strip():
                    break
                lines.append(line)
            if not lines:
                return None
            try:
                selections = resolve(matrix, split_choices("\n".join(lines)))
            except config.ConfigError as exc:
                echo(f"  {exc}")
                continue
            echo("\n" + describe(matrix, selections))
            if ask("Type 'yes' to write feedback with this selection: ").strip().lower() == "yes":
                return selections
        except EOFError:
            return None
