"""The Excel learner / assignment tracker. All learners, and units are made up."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
import yaml

from marking_agent.core import fsutil, runs, tracker, tracker_book

from . import test_selection as ts

ROOT = Path(__file__).resolve().parents[1]
ALEX, JORDAN = "Alex Sample", "Jordan Example"


def sheet(path, name="Tracker"):
    book = openpyxl.load_workbook(path)
    rows = list(book[name].iter_rows(values_only=True))
    return [{h: ("" if v is None else v) for h, v in zip(rows[0], row)} for row in rows[1:]]


class TrackerChecks:
    """Mixed into test cases that set self.tracker_path."""

    def row(self, learner, assignment, unit):
        hits = [r for r in sheet(self.tracker_path)
                if (r["Learner"], r["Assignment"], r["Unit code"]) == (learner, assignment, unit)]
        self.assertEqual(len(hits), 1, f"{learner} / {assignment} / {unit}: {len(hits)} rows")
        return hits[0]

    def status(self, learner, assignment, unit):
        r = self.row(learner, assignment, unit)
        return r["Assessment status"], r["Feedback status"]


class MarkingStates(ts.MarkedRun, TrackerChecks):
    def setUp(self):
        super().setUp()
        self.tracker_path = self.dir / "state" / "learner_assignment_tracker.xlsx"

    def sync(self):
        return tracker.sync(runs.Run(self.run_dir))

    def test_pipeline_creates_it_beside_the_runs_folder(self):
        shared = self.shared / "state" / "learner_assignment_tracker.xlsx"
        self.assertTrue(shared.exists())
        rows = sheet(shared)
        self.assertEqual(len(rows), 8)  # 2 learners x 2 assignments x 2 units
        self.assertEqual({r["Assessment status"] for r in rows}, {tracker.AWAITING_SELECTION})
        self.assertEqual({r["Feedback status"] for r in rows}, {tracker.NEEDS_SELECTION})
        self.assertEqual({r["Qualification / course"] for r in rows}, {ts.QUALIFICATION})

    def test_pending_judging_is_recorded(self):
        code, output = ts.cli("run", "--submissions", self.source, "--qualification", ts.QUALIFICATION,
                              "--units-dir", self.units, "--skip-date-audit", "--runs-dir", self.dir / "runs",
                              "--prior-work", "run-only")  # the setUp run's answers must not be copied in
        self.assertEqual(code, 3, output)
        rows = sheet(self.tracker_path)
        self.assertEqual({(r["Assessment status"], r["Feedback status"]) for r in rows},
                         {(tracker.PENDING, tracker.UNMARKED)})

    def test_selection_sets_accepted_and_not_referenced(self):
        self.assertEqual(self.choose("A01=1; A02=3")[0], 0)
        self.assertEqual(self.status(ALEX, "1 plan", "U/111/1111")[:2], (tracker.ACCEPTED, tracker.WRITTEN))
        self.assertEqual(self.status(ALEX, "1 plan", "V/222/2222")[:2],
                         (tracker.NOT_REFERENCED, tracker.WRITTEN_OTHER))
        entry = self.row(ALEX, "2 teamwork", "V/222/2222")
        self.assertEqual((entry["Referenced in feedback"], entry["Referenced not met"]), ("1.2", ""))
        self.assertIn("_A02_", entry["Feedback files"])
        self.assertIn("2 Teamwork Alex Sample final.txt", entry["Files"])

    def test_a_referenced_gap_requires_resubmission(self):
        self.assertEqual(self.choose("A01=2; A02=1")[0], 0)
        self.assertEqual(self.status(ALEX, "1 plan", "V/222/2222")[0], tracker.RESUBMIT)
        self.assertEqual(self.row(ALEX, "1 plan", "V/222/2222")["Referenced not met"], "1.1")

    def test_unit_progress_counts_across_assignments(self):
        self.choose("*=matched")
        progress = {(r["Learner"], r["Unit code"]): r for r in sheet(self.tracker_path, "Unit Progress")}
        done = progress[(ALEX, "V/222/2222")]
        self.assertEqual((done["Confirmed met"], done["Criteria in unit"]), ("2", "2"))
        self.assertIn("All criteria confirmed met", done["Unit progress"])

    def test_changed_marking_goes_back_to_pending_selection_and_is_logged(self):
        self.choose("*=matched")
        override = self.dir / "override.yaml"
        override.write_text(yaml.safe_dump({"overrides": [{
            "learner": ALEX, "assignment": "A02", "unit_code": "V/222/2222", "criterion_id": "1.2",
            "decision": "Not Met", "assessor": "Test", "reason": "checked"}]}), encoding="utf-8")
        ts.cli("resume", "--run", self.run_dir, "--overrides", override)
        self.assertEqual(self.status(ALEX, "2 teamwork", "V/222/2222")[:2],
                         (tracker.AWAITING_SELECTION, tracker.NEEDS_SELECTION))
        history = sheet(self.tracker_path, "History")
        self.assertTrue(any(h["From"] == tracker.ACCEPTED and h["To"] == tracker.AWAITING_SELECTION
                            for h in history))

    def test_your_notes_columns_and_sort_order_survive(self):
        self.sync()
        book = openpyxl.load_workbook(self.tracker_path)
        ws = book["Tracker"]
        headings = [c.value for c in ws[1]]
        notes = headings.index("Your notes") + 1
        ws.cell(1, len(headings) + 1, "My column")
        rows = sorted(([c.value for c in r] for r in ws.iter_rows(min_row=2)), key=str, reverse=True)
        for number, values in enumerate(rows, 2):
            for column, value in enumerate(values, 1):
                ws.cell(number, column).value = value
        ws.cell(2, notes, "rang the learner")
        ws.cell(2, len(headings) + 1, "kept")
        marked = (ws.cell(2, 1).value, ws.cell(2, headings.index("Assignment") + 1).value,
                  ws.cell(2, headings.index("Unit code") + 1).value)
        book.save(self.tracker_path)
        self.choose("*=matched")
        entry = self.row(*marked)
        self.assertEqual((entry["Your notes"], entry["My column"]), ("rang the learner", "kept"))
        self.assertEqual(len(sheet(self.tracker_path)), 8, "no duplicate rows")

    def test_unchanged_sync_does_not_rewrite_the_file(self):
        self.assertTrue(self.sync()["written"])
        self.assertFalse(self.sync()["written"])

    def test_open_in_excel_does_not_break_marking_and_can_be_synced_later(self):
        self.sync()
        with mock.patch.object(tracker_book.os, "replace", side_effect=PermissionError("in use")):
            status, output = self.choose("*=matched")
        self.assertEqual(status, 0, output)
        self.assertIn("WARNING: the Excel tracker was NOT updated", output)
        self.assertEqual(len(self.feedback_files()), 4)
        self.assertEqual(self.status(ALEX, "1 plan", "U/111/1111")[0], tracker.AWAITING_SELECTION)
        self.assertEqual(list(self.tracker_path.parent.glob("*.saving.xlsx")), [])
        status, output = ts.cli("state_tracker", "sync", "--run", self.run_dir)
        self.assertEqual(status, 0, output)
        self.assertEqual(self.status(ALEX, "1 plan", "U/111/1111")[0], tracker.ACCEPTED)
        self.assertTrue(self.tracker_path.with_name("learner_assignment_tracker.previous.xlsx").exists())

    def test_an_unreadable_workbook_is_never_overwritten(self):
        self.tracker_path.parent.mkdir(parents=True)
        self.tracker_path.write_bytes(b"not a workbook")
        status, output = self.choose("*=matched")
        self.assertEqual(status, 0, output)
        self.assertIn("left untouched", output)
        self.assertEqual(self.tracker_path.read_bytes(), b"not a workbook")

    def test_text_that_looks_like_a_formula_stays_text(self):
        manifest = fsutil.read_json(self.run_dir / "input_manifest.json")
        manifest["learners"][0]["name"] = '=HYPERLINK("http://example.test","x")'
        fsutil.write_json(self.run_dir / "input_manifest.json", manifest)
        self.sync()
        cells = [c for r in openpyxl.load_workbook(self.tracker_path)["Tracker"].iter_rows(min_row=2)
                 for c in r if str(c.value).startswith("=")]
        self.assertTrue(cells)
        self.assertEqual({c.data_type for c in cells}, {"s"})

    def test_older_runs_and_dry_runs_do_not_overwrite_newer_real_results(self):
        self.choose("*=matched")
        older = self.dir / "runs" / "older"
        shutil.copytree(self.marked, older)  # same marking, still awaiting a selection
        meta = fsutil.read_json(older / "run.json")
        meta.update(run_id="19990101-000000_old", created="1999-01-01T00:00:00+00:00")
        fsutil.write_json(older / "run.json", meta)
        result = tracker.sync(runs.Run(older))
        self.assertTrue(any("older run" in n for n in result["notes"]))
        self.assertEqual(self.status(ALEX, "1 plan", "U/111/1111")[0], tracker.ACCEPTED)
        meta.update(run_id="29990101-000000_dry", created="2999-01-01T00:00:00+00:00")
        fsutil.write_json(older / "run.json", meta)
        matrix = fsutil.read_json(older / "assignments" / "assignment_matrix.json")
        matrix["judge_provider"] = "keyword"
        fsutil.write_json(older / "assignments" / "assignment_matrix.json", matrix)
        result = tracker.sync(runs.Run(older))
        self.assertTrue(any("keyword dry run" in n for n in result["notes"]))
        self.assertEqual(self.status(ALEX, "1 plan", "U/111/1111")[0], tracker.ACCEPTED)

    def test_switching_one_run_to_a_dry_run_is_reflected(self):
        self.sync()
        matrix = fsutil.read_json(self.run_dir / "assignments" / "assignment_matrix.json")
        matrix["judge_provider"] = "keyword"
        fsutil.write_json(self.run_dir / "assignments" / "assignment_matrix.json", matrix)
        self.assertEqual(self.sync()["notes"], [])
        self.assertEqual({r["Assessment status"] for r in sheet(self.tracker_path)}, {tracker.PROVISIONAL})

    def test_dry_run_alone_is_labelled_not_assessed(self):
        matrix = fsutil.read_json(self.run_dir / "assignments" / "assignment_matrix.json")
        matrix["judge_provider"] = "keyword"
        fsutil.write_json(self.run_dir / "assignments" / "assignment_matrix.json", matrix)
        self.sync()
        self.assertEqual({r["Assessment status"] for r in sheet(self.tracker_path)}, {tracker.PROVISIONAL})
        self.assertEqual({r["Unit progress"] for r in sheet(self.tracker_path, "Unit Progress")},
                         {"Dry run only - not assessed"})

    def test_adding_a_learner_id_later_keeps_the_same_rows(self):
        self.sync()
        manifest = fsutil.read_json(self.run_dir / "input_manifest.json")
        manifest["learners"][0]["external_id"] = "MADE-UP-1"
        fsutil.write_json(self.run_dir / "input_manifest.json", manifest)
        self.sync()
        self.assertEqual(len(sheet(self.tracker_path)), 8)
        self.assertEqual(self.row(ALEX, "1 plan", "U/111/1111")["Learner ID"], "MADE-UP-1")

    def test_tracker_can_be_moved_or_switched_off_per_run(self):
        run = runs.Run(self.run_dir)
        run.update_meta(tracker="off")
        self.assertIsNone(tracker.resolve_path(run))
        run.update_meta(tracker=str(self.dir / "elsewhere" / "mine.xlsx"))
        tracker.sync(run)
        self.assertTrue((self.dir / "elsewhere" / "mine.xlsx").exists())
        self.assertFalse(self.tracker_path.exists())
        for bad in (self.source / "tracker.xlsx", ROOT / "units" / "tracker.xlsx", self.dir / "tracker.csv"):
            run.update_meta(tracker=str(bad))
            with self.assertRaises(tracker.TrackerError):
                tracker.resolve_path(run)

    def test_one_off_tracker_option_does_not_redirect_the_run(self):
        other = self.dir / "copy" / "other.xlsx"
        status, output = ts.cli("state_tracker", "sync", "--run", self.run_dir, "--tracker", other)
        self.assertEqual(status, 0, output)
        self.assertTrue(other.exists())
        self.assertEqual(tracker.resolve_path(runs.Run(self.run_dir)), self.tracker_path.resolve())
        status, _ = ts.cli("state_tracker", "sync", "--run", self.run_dir, "--tracker",
                           ROOT / "units" / "t.xlsx")
        self.assertEqual(status, 1)
        self.assertFalse((ROOT / "units" / "t.xlsx").exists())

    def test_no_tracker_option(self):
        ts.cli("run", "--submissions", self.source, "--qualification", ts.QUALIFICATION, "--units-dir",
               self.units, "--skip-date-audit", "--runs-dir", self.dir / "runs", "--no-tracker")
        self.assertFalse(self.tracker_path.exists())


class UnitModeRun(unittest.TestCase, TrackerChecks):
    def test_named_unit_runs_are_tracked_per_learner_and_unit(self):
        folder = Path(tempfile.mkdtemp(prefix="unit-mode-"))
        self.addCleanup(shutil.rmtree, fsutil.lp(folder), True)
        ts.make_submissions(folder / "subs")
        status, output = ts.cli("run", "--submissions", folder / "subs", "--unit",
                                ROOT / "units" / "sample_unit.yaml", "--provider", "keyword",
                                "--skip-date-audit", "--runs-dir", folder / "runs")
        self.assertEqual(status, 0, output)
        rows = sheet(folder / "state" / "learner_assignment_tracker.xlsx")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["Assignment"] for r in rows}, {tracker.UNIT_MODE_ASSIGNMENT})
        self.assertEqual({r["Feedback status"] for r in rows}, {tracker.WRITTEN_HELD})
        self.assertEqual({r["Assessment status"] for r in rows}, {tracker.PROVISIONAL})


class SubmissionsGuard(unittest.TestCase):
    def test_units_folder_and_program_folder_are_refused_as_submissions(self):
        runs_dir = Path(tempfile.mkdtemp(prefix="guard-"))
        self.addCleanup(shutil.rmtree, str(runs_dir), True)
        for folder, expect in ((ROOT / "units", "only for unit specs"),
                               (ROOT / "units" / "Sample_Award", "only for unit specs"),
                               (ROOT, "contains the program itself"), (ROOT.parent, "contains the program itself")):
            status, output = ts.cli("ingest_extract", "--submissions", folder, "--runs-dir", runs_dir)
            self.assertEqual(status, 2, folder)
            self.assertIn(expect, output)
        self.assertEqual(os.listdir(runs_dir), [])


if __name__ == "__main__":
    unittest.main()
