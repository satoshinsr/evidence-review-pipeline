"""Read and write the tracker workbook. Knows about sheets and cells, not about runs.

Rows are updated in place and found by their visible values, so you may sort, filter,
re-order columns, add your own columns and type in "Your notes". The "Unit Progress"
sheet is the one sheet that is rebuilt each time.
"""
from __future__ import annotations

import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import fsutil

TRACKER, PROGRESS, HISTORY, ABOUT = "Tracker", "Unit Progress", "History", "About"
ACTIONS = "Actions required"  # written on request only; later syncs leave it as it is
ACTION_COLUMNS = ["learner name", "unit name", "missing AC", "required action/resubmission"]
MISSING = "Missing assignments"  # one row per learner; also written on request only
MISSING_COLUMNS = ["learner name", "number missing", "missing assignments", "note"]

COLUMNS = {
    TRACKER: ["Learner", "Learner ID", "Qualification / course", "Unit code", "Unit title", "Assignment",
              "Files", "Assessment status", "Feedback status", "Criteria met (confirmed)", "Criteria awaiting confirmation",
              "Referenced in feedback", "Referenced not met", "Feedback files", "Judge", "Marking run",
              "Last updated", "Your notes", "Marking run created", "Unit criteria total",
              "Name keys", "File fingerprints"],
    PROGRESS: ["Learner", "Learner ID", "Qualification / course", "Unit code", "Unit title",
               "Unit progress", "Confirmed met", "Criteria in unit", "Criteria met (confirmed)",
               "Assignments in tracker"],
    HISTORY: ["When", "Run", "Learner", "Unit code", "Assignment / file", "Field", "From", "To"],
}
HIDDEN = {"Marking run created", "Unit criteria total", "Name keys", "File fingerprints"}
WIDTHS = {"Learner": 22, "Qualification / course": 36, "Unit title": 30, "Assignment": 26, "Files": 40,
          "Assessment status": 32, "Feedback status": 28, "Your notes": 30,
          "Criteria met (confirmed)": 24, "Feedback files": 40, "To": 36, "From": 36}
ABOUT_TEXT = [
    "Learner and assignment state tracker. Contains learner data: store it securely.",
    "Updated automatically by the marking pipeline. Only assignments that were processed change.",
    "You may sort, filter, add columns and type in 'Your notes'. Do not rename the sheets or the headings.",
    "'Unit Progress' is rebuilt on every update, so do not type there.",
    "",
    "Assessment status is about the criteria REFERENCED in that assignment's feedback, not the whole unit.",
    "  Pending Judging / Judge Error - not judged yet.",
    "  Judged - Awaiting Criteria Selection - judged; you have not chosen criteria.",
    "  Completed - Accepted - every referenced criterion of this unit was accepted.",
    "  Requires Resubmission - at least one referenced criterion is not met.",
    "  Awaiting Assessor Confirmation - at least one referenced criterion is held for you.",
    "  Not Referenced - no criterion of this unit was chosen for this assignment.",
    "  Not Submitted - the learner submitted nothing for this task or unit. No feedback is written for it.",
    "  Submitted - assessed in the qualification feedback - a task listed as Not Submitted has since arrived.",
    "    This happens when the same marking run is updated. See the unit row for its result.",
    "  Provisional (keyword dry run) - not an assessment.",
    "'Marked / Feedback Written' means the file exists. It does NOT mean the learner has been sent it.",
    "Unit Progress counts confirmed criteria from assignments in this tracker only. It is not certification.",
    "If this workbook was open in Excel during a run, close it and run:",
    "  python -m marking_agent state_tracker sync --run <run folder>",
]


class TrackerError(RuntimeError):
    pass


def text_value(value) -> str:
    return "" if value is None else str(value)


def _set(cell, value):
    """Write text as text: learner and file names must never become formulas."""
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32000]
    cell.value = None if value == "" else value
    if isinstance(value, str) and value:
        cell.data_type = "s"
    cell.alignment = Alignment(vertical="top", wrap_text=True)


class Sheet:
    """One table with a header row. Rows are dicts that remember their worksheet row."""

    def __init__(self, worksheet, columns):
        self.ws = worksheet
        self.header = {}
        for index, cell in enumerate(worksheet[1], 1):
            if cell.value:
                self.header[str(cell.value)] = index
        for name in columns:  # a deleted column is added back; user columns are left alone
            if name not in self.header:
                index = max(self.header.values(), default=0) + 1
                self._head(index, name)
        self.rows = []
        for number in range(2, worksheet.max_row + 1):
            values = {n: text_value(worksheet.cell(number, i).value) for n, i in self.header.items()}
            if any(values.values()):
                self.rows.append({**values, "_row": number})
        self.changed = False

    def _head(self, index, name):
        cell = self.ws.cell(1, index)
        _set(cell, name)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9E1F2")
        letter = get_column_letter(index)
        self.ws.column_dimensions[letter].width = WIDTHS.get(name, 18)
        self.ws.column_dimensions[letter].hidden = name in HIDDEN
        self.header[name] = index

    def add(self, values: dict) -> dict:
        number = max([r["_row"] for r in self.rows], default=1) + 1
        row = {name: "" for name in self.header}
        row["_row"] = number
        self.rows.append(row)
        self.update(row, values)
        return row

    def update(self, row: dict, values: dict) -> dict:
        """Write only what differs. Returns {column: (old, new)}."""
        changes = {}
        for name, value in values.items():
            new = text_value(value)
            if row.get(name, "") != new:
                changes[name] = (row.get(name, ""), new)
                row[name] = new
                _set(self.ws.cell(row["_row"], self.header[name]), new)
                self.changed = True
        return changes

    def finish(self):
        self.ws.freeze_panes = "B2"
        if self.header:
            self.ws.auto_filter.ref = (f"A1:{get_column_letter(max(self.header.values()))}"
                                       f"{max([r['_row'] for r in self.rows], default=1)}")


class Book:
    def __init__(self, path):
        self.path = Path(path)
        self.existed = fsutil.exists(self.path)
        if self.existed:
            try:
                self.wb = openpyxl.load_workbook(fsutil.lp(self.path))
            except Exception as exc:  # never overwrite a file we cannot read
                raise TrackerError(f"the tracker cannot be read and was left untouched: {exc}") from exc
        else:
            self.wb = openpyxl.Workbook()
            self.wb.remove(self.wb.active)
        self.sheets = {}
        for name, columns in COLUMNS.items():
            worksheet = self.wb[name] if name in self.wb.sheetnames else self.wb.create_sheet(name)
            self.sheets[name] = Sheet(worksheet, columns)
        if ABOUT not in self.wb.sheetnames:
            about = self.wb.create_sheet(ABOUT)
            about.column_dimensions["A"].width = 110
            for number, line in enumerate(ABOUT_TEXT, 1):
                _set(about.cell(number, 1), line)

    def __getitem__(self, name) -> Sheet:
        return self.sheets[name]

    @property
    def changed(self) -> bool:
        return not self.existed or any(s.changed for s in self.sheets.values())

    def rebuild_progress(self, records: list):
        sheet = self.sheets[PROGRESS]
        current = [{n: r.get(n, "") for n in COLUMNS[PROGRESS]} for r in sheet.rows]
        if current == [{n: text_value(r.get(n)) for n in COLUMNS[PROGRESS]} for r in records]:
            return
        if sheet.ws.max_row > 1:
            sheet.ws.delete_rows(2, sheet.ws.max_row - 1)
        sheet.rows = []
        for record in records:
            sheet.add(record)
        sheet.changed = True

    def write_actions(self, records: list):
        """Replace the whole 'Actions required' sheet with these rows."""
        self._replace(ACTIONS, ACTION_COLUMNS, (26, 28, 70, 100), records)

    def write_missing(self, records: list):
        """Replace the whole 'Missing assignments' sheet with these rows."""
        self._replace(MISSING, MISSING_COLUMNS, (26, 16, 90, 60), records)

    def _replace(self, title, columns, widths, records):
        position = self.wb.sheetnames.index(title) if title in self.wb.sheetnames else 1
        if title in self.wb.sheetnames:
            del self.wb[title]
        sheet = self.wb.create_sheet(title, position)
        for index, (name, width) in enumerate(zip(columns, widths), 1):
            cell = sheet.cell(1, index)
            _set(cell, name)
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="D9E1F2")
            sheet.column_dimensions[get_column_letter(index)].width = width
        for number, record in enumerate(records, 2):
            for index, name in enumerate(columns, 1):
                _set(sheet.cell(number, index), record[name])
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(records) + 1}"

    def save(self):
        for sheet in self.sheets.values():
            sheet.finish()
        fsutil.ensure_dir(self.path.parent)
        temporary = self.path.with_name(self.path.stem + ".saving.xlsx")
        try:
            self.wb.save(fsutil.lp(temporary))
            if fsutil.exists(self.path):  # keep the previous version
                shutil.copyfile(fsutil.lp(self.path),
                                fsutil.lp(self.path.with_name(self.path.stem + ".previous.xlsx")))
            os.replace(fsutil.lp(temporary), fsutil.lp(self.path))
        except PermissionError as exc:
            raise TrackerError("the tracker could not be written. Close it in Excel, then sync again.") from exc
        finally:
            if fsutil.exists(temporary):
                os.remove(fsutil.lp(temporary))


@contextmanager
def locked(path, attempts=20, pause=0.25):
    """One writer at a time."""
    lock = Path(path).with_suffix(".lock")
    fsutil.ensure_dir(lock.parent)
    for _ in range(attempts):
        try:
            os.close(os.open(fsutil.lp(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            time.sleep(pause)
    else:
        raise TrackerError(f"another update holds {lock}. If nothing is running, delete that file.")
    try:
        yield
    finally:
        os.remove(fsutil.lp(lock))
