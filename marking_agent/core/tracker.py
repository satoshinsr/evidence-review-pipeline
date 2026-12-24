"""Keep the tracker in step with a run.

Everything is derived from files already in the run folder, so syncing is repeatable:
after any stage, or later if the workbook was locked. Only learners, assignments and
files that appear in that run are touched.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import config, fsutil, runs
from .paths import UNITS_DIR
from .tracker_book import HISTORY, TRACKER, Book, TrackerError, locked

PENDING = "Pending Judging"
JUDGE_ERROR = "Judge Error"
AWAITING_SELECTION = "Judged - Awaiting Criteria Selection"
ACCEPTED = "Completed - Accepted"
RESUBMIT = "Requires Resubmission"
CONFIRM = "Awaiting Assessor Confirmation"
NOT_REFERENCED = "Not Referenced"
SUBSET_ACCEPTED = "Selected Criteria Accepted - unit not fully assessed"
PROVISIONAL = "Provisional (keyword dry run) - not assessed"
NOT_SUBMITTED = "Not Submitted"
NO_FEEDBACK = "No Feedback - Not Submitted"
SUBMITTED = "Submitted - assessed in the qualification feedback"
COVERED = "Covered by the qualification feedback"

UNMARKED = "Unmarked"
NEEDS_SELECTION = "Pending Selection"
WRITTEN = "Marked / Feedback Written"
WRITTEN_HELD = "Feedback Written - Held (not for release)"
WRITTEN_OTHER = "Feedback Written - unit not referenced"
NOT_WRITTEN = "Not Written - see assessor summary"

UNIT_MODE_ASSIGNMENT = "(whole submission)"
WATCHED = ("Assessment status", "Feedback status")


def name_key(name: str) -> str:
    """'Sample, Pat', 'Pat Sample' and 'pat_sample' are the same person's name."""
    return " ".join(sorted(w.lower() for w in re.findall(r"[^\W_]+", str(name))))


def unit_key(code: str) -> str:
    return re.sub(r"\s+", "", str(code)).strip("/").upper()


def _lines(text: str) -> list:
    return [l for l in str(text).split("\n") if l]


# --------------------------------------------------------------------- where --
def resolve_path(run, override=None):
    """The workbook for this run, or None when tracking is off.
    `override` applies to this call only and passes the same safety checks."""
    chosen = os.path.abspath(str(override)) if override else run.meta.get("tracker")
    if chosen == "off":
        return None
    if not chosen:
        cfg = config.load_config("tracker")
        if not cfg.get("enabled", True):
            return None
        chosen = cfg["path"]
    path = Path(os.path.expandvars(os.path.expanduser(str(chosen))))
    if not path.is_absolute():
        path = run.path.parent.parent / path
    path = Path(os.path.abspath(str(path)))
    if path.suffix.lower() != ".xlsx":
        raise TrackerError(f"the tracker path must end in .xlsx: {path}")
    forbidden = [UNITS_DIR, run.meta.get("input_root")]
    if any(f and fsutil.is_within(path, f) for f in forbidden):
        raise TrackerError("the tracker must not be inside the units or learner submissions folder")
    return path


# ------------------------------------------------------------- reading a run --
def _read(path):
    return fsutil.read_json(path) if fsutil.exists(path) else None


class Learners:
    """Stable identity and submitted-file fingerprints for the learners of a run."""

    def __init__(self, manifest):
        self.by_id = {l["learner_id"]: l for l in manifest["learners"]}
        names = [l["name"].casefold() for l in manifest["learners"]]
        self.shared_names = {n for n in names if names.count(n) > 1}
        self.layout = manifest["learner_layout"]
        self.files = {}
        for item in manifest["files"]:
            if item["learner_id"] and item["sha256"]:
                inner = self.inner(item["learner_id"], item["rel_path"])
                self.files.setdefault(item["learner_id"], {})[inner] = item["sha256"]

    def inner(self, lid, path):
        source = self.by_id[lid]["source"]
        for prefix in (source + "/", source + "!/"):
            if path.startswith(prefix):
                return path[len(prefix):]
        return path

    def identity(self, lid) -> dict:
        learner = self.by_id[lid]
        external = learner.get("external_id") or ""
        if not external and learner["name"].casefold() in self.shared_names:
            external = "folder:" + learner["source"]
        names = [learner["name"], learner["source"], *learner.get("aliases", [])]
        keys = sorted({name_key(re.sub(r"\.(zip|tar|tgz)$", "", n, flags=re.I)) for n in names} - {""})
        return {"Learner": learner["name"], "Learner ID": external, "Name keys": "\n".join(keys)}

    def fingerprints(self, lid, items) -> list:
        known = self.files.get(lid, {})
        return sorted(f"{item}|{known[item]}" for item in items if item in known)


def _status(results, provisional, selected, subset=False) -> dict:
    """The assessment columns for one (assignment, unit).
    selected: None = no valid selection yet; otherwise the referenced criterion results."""
    met = [r["criterion_id"] for r in results if r["final_status"] == "Met" and not r["needs_review"]]
    waiting = [r["criterion_id"] for r in results if r["needs_review"]]
    chosen = selected or []
    values = {"Criteria met (confirmed)": ", ".join(met), "Criteria awaiting confirmation": ", ".join(waiting),
              "Referenced in feedback": ", ".join(r["criterion_id"] for r in chosen),
              "Referenced not met": ", ".join(r["criterion_id"] for r in chosen
                                              if r["final_status"] == "Not Met")}
    if selected is None:
        status = AWAITING_SELECTION
    elif not chosen:
        status = NOT_REFERENCED
    elif any(r["needs_review"] for r in chosen):
        status = CONFIRM
    elif all(r["decision"] == "Accepted" for r in chosen):
        status = SUBSET_ACCEPTED if subset else ACCEPTED
    else:
        status = RESUBMIT
    if provisional:
        status = PROVISIONAL
        values["Criteria met (confirmed)"] = ""
    return {**values, "Assessment status": status}


def _qualification_rows(run, matrix, learners) -> list:
    selection = _read(run / "selection" / "criteria_selection.json")
    if selection and selection["matrix_digest"] != matrix["digest"]:
        selection = None
    index = _read(run / "outputs" / "feedback_index.json")
    if not selection or (index and index["matrix_digest"] != matrix["digest"]):
        index = None
    chosen = {s["assignment_id"]: s for s in (selection or {}).get("selections", [])}
    missing = _read(run / "selection" / "not_submitted.json") or {"tasks": [], "units": []}
    unit_missing = {(m["learner_id"], m["unit_code"]) for m in missing["units"]}
    written = {(e["assignment_id"], e["learner_id"]): e for e in (index or {}).get("entries", [])}
    units = {u["unit_code"]: u for u in matrix["units"]}
    provisional = matrix["judge_provider"] == "keyword"
    rows = []
    for assignment in matrix["assignments"]:
        aid = assignment["assignment_id"]
        for submission in assignment["submissions"]:
            lid = submission["learner_id"]
            entry = written.get((aid, lid))
            for result in submission["results"]:
                code = result["unit_code"]
                values = {**learners.identity(lid), "Qualification / course": matrix["qualification"],
                          "Unit code": code, "Unit title": units[code]["unit_title"],
                          "Assignment": assignment["title"],
                          "Files": "\n".join(submission["source_items"]),
                          "File fingerprints": "\n".join(learners.fingerprints(lid, submission["source_items"])),
                          "Unit criteria total": str(len(units[code]["criteria"])),
                          "Judge": matrix["judge_provider"], "Feedback files": ""}
                referenced = None
                if result["state"] != "evaluated":
                    values.update(_status([], False, []))
                    values["Assessment status"] = PENDING if result["state"] == "awaiting_judgement" else JUDGE_ERROR
                    values["Feedback status"] = UNMARKED
                else:
                    if index is not None:
                        item = chosen.get(aid) or {"criteria": []}
                        picks = item["by_learner"].get(lid, []) if "by_learner" in item else item["criteria"]
                        ids = [c["criterion_id"] for c in picks if c["unit_code"] == code]
                        referenced = [r for r in result["criteria"] if r["criterion_id"] in ids]
                    values.update(_status(result["criteria"], provisional, referenced))
                    if index is None:
                        values["Feedback status"] = NEEDS_SELECTION
                    elif entry is None:
                        values["Feedback status"] = NOT_WRITTEN
                    else:
                        values["Feedback files"] = "\n".join(entry["files"])
                        values["Feedback status"] = (WRITTEN_OTHER if not referenced else
                                                     WRITTEN_HELD if entry["held"] else WRITTEN)
                    if (lid, code) in unit_missing and not referenced:
                        # Nothing was submitted for this unit: say that, not a judgement on it.
                        values.update({"Assessment status": NOT_SUBMITTED, "Feedback status": NO_FEEDBACK,
                                       "Criteria met (confirmed)": "", "Feedback files": ""})
                rows.append(values)
    for task in missing["tasks"]:
        lid, code = task["learner_id"], task["unit_code"]
        rows.append({**learners.identity(lid), "Qualification / course": matrix["qualification"],
                     "Unit code": code, "Unit title": units[code]["unit_title"], "Assignment": task["task"],
                     "Files": "", "File fingerprints": "", "Judge": "", "Feedback files": "",
                     "Unit criteria total": str(len(units[code]["criteria"])),
                     **_status([], False, []), "Assessment status": NOT_SUBMITTED,
                     "Feedback status": NO_FEEDBACK})
    return rows


def save_not_submitted(run, matrix, data) -> None:
    """Record what learners did not submit: {tasks: [{learner_id, unit_code, task}],
    units: [{learner_id, unit_code}]} (a unit with nothing submitted at all)."""
    units = {u["unit_code"] for u in matrix["units"]}
    people = {s["learner_id"] for a in matrix["assignments"] for s in a["submissions"]}
    clean = {"tasks": list((data or {}).get("tasks") or []), "units": list((data or {}).get("units") or [])}
    for kind, needed in (("tasks", {"learner_id", "unit_code", "task"}), ("units", {"learner_id", "unit_code"})):
        for item in clean[kind]:
            if not (isinstance(item, dict) and set(item) == needed and item["learner_id"] in people
                    and item["unit_code"] in units and str(item.get("task", "x")).strip()):
                raise config.ConfigError(f"Bad not_submitted entry in '{kind}': {item}")
    fsutil.write_json(run / "selection" / "not_submitted.json", clean)


def _unit_rows(run, learners) -> list:
    """--unit runs: one row per learner and unit."""
    folder = run / "evaluations"
    if not fsutil.exists(folder):
        return []
    index = _read(run / "outputs" / "unit_feedback_index.json") or {"entries": []}
    written = {(e["unit_code"], e["learner_id"]): e for e in index["entries"]}
    course = {s["unit_code"]: s.get("qualification", "") for s in run.resolve_units()}
    rows = []
    for name in sorted(os.listdir(fsutil.lp(folder))):
        if not name.endswith("_evaluation.json"):
            continue
        document = fsutil.read_json(folder / name)
        code = document["unit_code"]
        for entry in document["learners"]:
            lid = entry["learner_id"]
            if lid not in learners.by_id:
                continue
            items = sorted({learners.inner(lid, f).split("!/")[0] for f in entry["files_reviewed"]})
            feedback = written.get((code, lid))
            if feedback and feedback["digest"] != results_digest(entry):
                feedback = None
            provisional = document["judge_provider"] == "keyword"
            values = {**learners.identity(lid),
                      "Qualification / course": course.get(code) or "(named units only)",
                      "Unit code": code, "Unit title": document["unit_title"],
                      "Assignment": UNIT_MODE_ASSIGNMENT, "Files": "\n".join(items),
                      "File fingerprints": "\n".join(learners.fingerprints(lid, items)),
                      "Unit criteria total": str(len(run_unit_criteria(run, code))),
                      "Judge": document["judge_provider"], "Feedback files": ""}
            if entry["state"] != "evaluated":
                values.update(_status([], False, []))
                values["Assessment status"] = PENDING if entry["state"] == "awaiting_judgement" else JUDGE_ERROR
                values["Feedback status"] = UNMARKED
            else:
                values.update(_status(entry["criteria"], provisional, entry["criteria"],
                                      subset=document["scope"] == "subset"))
                if feedback:
                    values["Feedback files"] = "\n".join(feedback["files"])
                    values["Feedback status"] = WRITTEN_HELD if feedback["held"] else WRITTEN
                else:
                    values["Feedback status"] = "Marked - Feedback Not Written"
            rows.append(values)
    return rows


def results_digest(entry) -> str:
    return fsutil.sha256_bytes(json.dumps(entry["criteria"], sort_keys=True).encode())[:16]


def run_unit_criteria(run, code) -> list:
    for spec in run.resolve_units():
        if spec["unit_code"] == code:
            return [c["id"] for _, c in config.iter_criteria(spec)]
    return []


def marking_rows(run) -> list:
    manifest = _read(run / "input_manifest.json")
    if not manifest:
        return []
    learners = Learners(manifest)
    if run.meta.get("mode") == "qualification":
        matrix = _read(run / "assignments" / "assignment_matrix.json")
        return _qualification_rows(run, matrix, learners) if matrix else []
    return _unit_rows(run, learners)


# --------------------------------------------------------------- the update --
def _identity_of(row) -> tuple:
    return (row["Qualification / course"].casefold(), unit_key(row["Unit code"]), row["Assignment"].casefold())


def _find(sheet, values):
    same = [r for r in sheet.rows if _identity_of(r) == _identity_of(values)]
    if values["Learner ID"]:
        hit = [r for r in same if r["Learner ID"] == values["Learner ID"]]
        if hit:
            return hit[0]
        same = [r for r in same if not r["Learner ID"]]  # adopt a row made before the ID existed
    else:
        same = [r for r in same if not r["Learner ID"].startswith("folder:")]
    hits = [r for r in same if r["Learner"].casefold() == values["Learner"].casefold()]
    return hits[0] if hits else None


def _history(book, run_id, row, changes, label):
    for field in WATCHED:
        if field in changes:
            book[HISTORY].add({"When": runs.now(), "Run": run_id, "Learner": row.get("Learner", ""),
                               "Unit code": row.get("Unit code", ""),
                               "Assignment / file": label, "Field": field,
                               "From": changes[field][0], "To": changes[field][1]})


def _apply_marking(book, run, rows, notes):
    sheet, run_id, created = book[TRACKER], run.meta["run_id"], run.meta["created"]
    current = []  # sheet rows this run still reports
    for values in rows:
        row = _find(sheet, values)
        if row is not None:
            current.append(row)
        values = {**values, "Marking run": run_id, "Marking run created": created}
        if row is None:
            row = sheet.add({**values, "Last updated": runs.now()})
            current.append(row)  # newly added rows are current too
            _history(book, run_id, row, {f: ("", row.get(f, "")) for f in WATCHED}, row["Assignment"])
            continue
        if row["Marking run"] != run_id and row["Marking run created"] > created:
            notes.add("older run: newer marking already in the tracker was kept")
            continue
        # Within one run the tracker follows that run. A DIFFERENT dry run may not replace real work.
        if values["Judge"] == "keyword" and row["Judge"] not in ("", "keyword") and row["Marking run"] != run_id:
            notes.add("keyword dry run: real assessment results in the tracker were kept")
            continue
        if not values["Learner ID"]:
            values.pop("Learner ID")
        changes = sheet.update(row, values)
        if changes:
            sheet.update(row, {"Last updated": runs.now()})
            _history(book, run_id, row, changes, row["Assignment"])
    # A task this run once listed as not submitted, and no longer does, has now been handed in.
    if fsutil.exists(run / "selection" / "not_submitted.json"):
        for row in sheet.rows:
            if (row["Marking run"] == run_id and row["Assessment status"] == NOT_SUBMITTED
                    and not any(row is kept for kept in current)):
                changes = sheet.update(row, {"Assessment status": SUBMITTED, "Feedback status": COVERED})
                if changes:
                    sheet.update(row, {"Last updated": runs.now()})
                    _history(book, run_id, row, changes, row["Assignment"])


def _progress(book) -> list:
    groups = {}
    for row in book[TRACKER].rows:
        key = (row["Learner ID"] or row["Learner"].casefold(), row["Qualification / course"],
               row["Unit code"])
        groups.setdefault(key, []).append(row)
    records = []
    for key in sorted(groups, key=lambda k: (k[1], k[2], k[0])):
        rows = groups[key]
        real = [r for r in rows if r["Judge"] != "keyword"]
        met = sorted({c.strip() for r in real for c in r["Criteria met (confirmed)"].split(",") if c.strip()},
                     key=lambda c: [int(n) if n.isdigit() else 0 for n in re.split(r"\D+", c)])
        total = max((int(r["Unit criteria total"] or 0) for r in rows), default=0)
        if not real:
            progress = "Dry run only - not assessed"
        elif total and len(met) >= total:
            progress = "All criteria confirmed met (from tracked assignments)"
        else:
            progress = "In Progress"
        records.append({"Learner": rows[0]["Learner"], "Learner ID": rows[0]["Learner ID"],
                        "Qualification / course": key[1], "Unit code": key[2],
                        "Unit title": rows[0]["Unit title"], "Unit progress": progress,
                        "Confirmed met": str(len(met)), "Criteria in unit": str(total),
                        "Criteria met (confirmed)": ", ".join(met),
                        "Assignments in tracker": str(len({r["Assignment"] for r in rows}))})
    return records


def sync(run, path=None) -> dict:
    """Bring the tracker up to date with this run. Raises TrackerError if it cannot."""
    path = path or resolve_path(run)
    if path is None:
        return {"path": None, "written": False, "notes": ["tracking is off for this run"]}
    marking = marking_rows(run)
    # A run with nothing to record must not create or touch the workbook.
    if not marking:
        return {"path": path, "written": False, "notes": []}
    notes = set()
    with locked(path):
        book = Book(path)
        _apply_marking(book, run, marking, notes)
        book.rebuild_progress(_progress(book))
        written = book.changed
        if written:
            book.save()
    return {"path": path, "written": written, "notes": sorted(notes)}


def write_actions(path, records: list) -> None:
    """Rebuild the 'Actions required' sheet of an existing tracker. Raises TrackerError if the
    workbook is missing, locked or open in Excel."""
    _write_sheet(path, "write_actions", records)


def write_missing(path, records: list) -> None:
    """Rebuild the 'Missing assignments' sheet, in the same way."""
    _write_sheet(path, "write_missing", records)


def _write_sheet(path, method: str, records: list) -> None:
    if not fsutil.exists(path):
        raise TrackerError(f"there is no tracker at {path}: sync a run first")
    with locked(path):
        book = Book(path)
        getattr(book, method)(records)
        book.save()


def safe_sync(run) -> bool:
    """Used by the pipeline. A tracker problem must never undo or hide marking results."""
    try:
        result = sync(run)
    except Exception as exc:
        message = str(exc) if isinstance(exc, TrackerError) else f"{type(exc).__name__}: {exc}"
        print(f"\nWARNING: the Excel tracker was NOT updated: {message}\n  Your run results are safe. "
              f"Later: python -m marking_agent state_tracker sync --run \"{run.path}\"")
        try:
            run.log(f"tracker not updated: {message[:300]}")
        except OSError:
            pass
        return False
    for note in result["notes"]:
        if result["path"]:
            print(f"Tracker note: {note}")
    if result["written"]:
        print(f"Tracker updated: {result['path']}")
    return True
