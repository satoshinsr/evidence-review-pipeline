"""Qualification-wide marking, criteria selection per assignment. Every learner and
unit is made up."""
import contextlib
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
import yaml

from marking_agent.__main__ import main
from marking_agent.core import fsutil, runs
from marking_agent.feedback_formatter import __main__ as formatter_cli
from marking_agent.feedback_formatter import selection as criteria_choice

ROOT = Path(__file__).resolve().parents[1]
QUALIFICATION = "Made-up Award in Testing (000/0000/0)"
PEOPLE = {"alex_sample": "Alex Sample", "jordan_example": "Jordan Example"}
UNITS = {"U/111/1111": ("Unit One", [("1.1", "Describe a plan.")]),
         "V/222/2222": ("Unit Two", [("1.1", "Describe teamwork."), ("1.2", "Review the teamwork.")])}
PLAN_TEXT = "My plan is to use a weekly planner for every task I am given."
TEAM_TEXT = "In my team I record the stock and share the list with colleagues."


def cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main([str(a) for a in args])
    return code, out.getvalue()


def write_unit(path, code, title, criteria, qualification):
    spec = {"unit_code": code, "title": title, "learning_outcomes": [
        {"id": "LO1", "criteria": [{"id": i, "text": t} for i, t in criteria]}]}
    if qualification:
        spec["qualification"] = qualification
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")


def judged(request_md: Path):
    """Stand-in judge: unit one is met by plan text; teamwork is met / partially met by team text."""
    data = yaml.safe_load(request_md.read_text(encoding="utf-8").rsplit("<DATA>\n", 1)[1].split("\n</DATA>")[0])
    segments = [s for f in data["evidence"] for s in f["segments"]]

    def cite(needle):
        return [{"segment_id": s["segment_id"], "quote": s["text"]} for s in segments if needle in s["text"]][:1]

    criteria = []
    for item in data["criteria"]:
        needle = "weekly planner" if data["unit_code"] == "U/111/1111" else "In my team"
        found = cite(needle)
        verdict = "not_met"
        if found and item["criterion_id"] == "1.1":
            verdict = "met"
        elif found and data["unit_code"] == "V/222/2222":
            verdict = "partially_met"
        criteria.append({"criterion_id": item["criterion_id"], "verdict": verdict,
                         "citations": found if verdict != "not_met" else [],
                         "missing_items": [] if verdict != "not_met" else ["No evidence found"]})
    return data, {"request_hash": data["request_hash"], "learner_id": data["learner_id"],
                  "unit_code": data["unit_code"], "criteria": criteria}


def answer_requests(run: Path) -> dict:
    seen = {}
    for request in sorted((run / "judge" / "requests").rglob("*.request.md")):
        data, response = judged(request)
        seen[(data["learner_id"], data["unit_code"])] = data
        fsutil.write_json(run / "judge" / "responses" / request.parent.name /
                          request.name.replace(".request.md", ".response.json"), response)
    return seen


def make_submissions(root: Path, draft_only_for=None):
    for folder, name in PEOPLE.items():
        (root / folder).mkdir(parents=True)
        (root / folder / f"1 Plan {name}.txt").write_text(PLAN_TEXT + f" ({folder[:1]})\n", encoding="utf-8")
        suffix = " draft" if folder == draft_only_for else " final"
        (root / folder / f"2 Teamwork {name}{suffix}.txt").write_text(
            TEAM_TEXT + f" ({folder[:1]})\n", encoding="utf-8")


class MarkedRun(unittest.TestCase):
    """One marked qualification run shared by the tests; each test gets its own copy."""
    draft_only_for = None

    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp(prefix="qual-test-"))
        cls.source = cls.shared / "subs"
        make_submissions(cls.source, cls.draft_only_for)
        cls.units = cls.shared / "units"
        cls.units.mkdir()
        for code, (title, criteria) in UNITS.items():
            write_unit(cls.units / f"{title}.yaml", code, title, criteria, QUALIFICATION)
        write_unit(cls.units / "other.yaml", "W/333/3333", "Other", [("1.1", "Other.")], "A Different Award")
        write_unit(cls.units / "unnamed.yaml", "Y/444/4444", "Unnamed", [("1.1", "Unnamed.")], None)
        (cls.units / "broken.md").write_text("no header here", encoding="utf-8")
        roster = cls.shared / "learners.yaml"
        roster.write_text(yaml.safe_dump({"learners": [
            {"folder": folder, "display_name": name} for folder, name in PEOPLE.items()]}), encoding="utf-8")
        cls.first = cli("run", "--submissions", cls.source, "--qualification", QUALIFICATION,
                        "--units-dir", cls.units, "--learners", roster, "--skip-date-audit",
                        "--runs-dir", cls.shared / "runs")
        cls.marked = next((cls.shared / "runs").iterdir())
        cls.requests = answer_requests(cls.marked)
        cls.second = cli("resume", "--run", cls.marked)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(fsutil.lp(cls.shared), ignore_errors=True)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="qual-copy-"))
        self.addCleanup(shutil.rmtree, fsutil.lp(self.dir), True)
        self.run_dir = self.dir / "runs" / "run"
        shutil.copytree(self.marked, self.run_dir)
        patcher = mock.patch.object(formatter_cli, "is_interactive", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def matrix(self):
        return fsutil.read_json(self.run_dir / "assignments" / "assignment_matrix.json")

    def feedback_files(self):
        return sorted(p for p in (self.run_dir / "outputs").rglob("*_feedback.md"))

    def choose(self, choices, code=None):
        return cli("feedback_formatter", "select", "--run", self.run_dir, "--summary-code",
                   code or self.matrix()["digest"][:10], "--choose", choices)


class QualificationMarking(MarkedRun):
    def test_every_unit_of_the_qualification_and_only_those(self):
        self.assertEqual((self.first[0], self.second[0]), (3, 5), self.second[1])
        self.assertEqual([u["unit_code"] for u in self.matrix()["units"]], list(UNITS))
        self.assertEqual({unit for _, unit in self.requests}, set(UNITS))
        self.assertEqual(len(self.matrix()["unreadable_unit_files"]), 1)
        self.assertIn("WARNING", self.first[1])

    def test_assignments_line_up_across_learners(self):
        groups = {a["title"]: [s["learner_name"] for s in a["submissions"]] for a in self.matrix()["assignments"]}
        self.assertEqual(groups, {"1 plan": list(PEOPLE.values()), "2 teamwork": list(PEOPLE.values())})

    def test_each_assignment_is_judged_only_on_its_own_files(self):
        self.assertEqual(len(self.requests), 2 * 2 * 2)
        for (subject, _), data in self.requests.items():
            text = json.dumps(data["evidence"])
            self.assertEqual(("weekly planner" in text, "In my team" in text),
                             (subject.endswith("A01"), subject.endswith("A02")), subject)

    def test_no_feedback_until_criteria_are_chosen(self):
        self.assertEqual(self.feedback_files(), [])
        for command in (["feedback_formatter", "--run", self.run_dir], ["resume", "--run", self.run_dir]):
            self.assertEqual(cli(*command)[0], 5)
        self.assertEqual(self.feedback_files(), [])
        summary = (self.run_dir / "selection" / "criteria_summary.md").read_text(encoding="utf-8")
        for text in ("GROUPED BY ASSIGNMENT", "A01  1 plan", "A02  2 teamwork",
                     "[1] U/111/1111 AC 1.1 - met 2/2", "[3] V/222/2222 AC 1.2 - met 2/2"):
            self.assertIn(text, summary)

    def test_selection_must_cover_every_assignment_and_match_current_results(self):
        for choices, code, message in (("A01=1", None, "Missing: A02"), ("A01=9; A02=2", None, "within 1-3"),
                                       ("A01=1; A02=2; A09=1", None, "Unknown assignment"),
                                       ("*=1", "0" * 10, "out of date")):
            status, output = self.choose(choices, code)
            self.assertEqual(status, 2, choices)
            self.assertIn(message, output)
        self.assertEqual(self.feedback_files(), [])

    def test_one_choice_writes_all_feedback_with_only_chosen_criteria(self):
        status, output = self.choose("A01=1; A02=3")
        self.assertEqual(status, 0, output)
        files = self.feedback_files()
        self.assertEqual(len(files), 4)  # every learner x every assignment
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"^## (.+)$", text, re.M), [
                "Strengths",
                "Gaps / Missing Evidence",
                "Evidence Decisions"])
            self.assertNotRegex(text.split("## Evidence Decisions")[0], r"[A-Z]/\d{3}/\d{4}")  # no unit codes
            self.assertIn("**Overall: Accepted**", text)
            plan = "_A01_" in path.name
            self.assertIn("| AC 1.1 | Describe a plan. |" if plan else "| AC 1.2 | Review the teamwork. |", text)
            self.assertNotRegex(text, r"[A-Z]/\d{3}/\d{4}")  # no unit codes anywhere
            self.assertNotIn("V/222/2222" if plan else "U/111/1111", text)
            self.assertNotIn("Describe teamwork.", text)  # detected but not chosen
            self.assertNotIn("Jordan" if path.name.startswith("Alex") else "Alex", text)
        index = fsutil.read_json(self.run_dir / "outputs" / "feedback_index.json")
        self.assertEqual({e["decision"] for e in index["entries"]}, {"Accepted"})  # partial counted as met
        summary = (self.run_dir / "outputs" / "assessor_summary.md").read_text(encoding="utf-8")
        self.assertIn("met 1.1, 1.2", summary)  # unreferenced detections are still recorded
        self.assertNotIn("## Run notes", summary)

    def test_run_notes_appear_in_the_assessor_summary_only(self):
        (self.run_dir / "assessor_notes.md").write_text("Made-up note: more work is due.", encoding="utf-8")
        for _ in range(2):  # they survive rebuilding the feedback
            status, output = self.choose("A01=1; A02=3")
            self.assertEqual(status, 0, output)
        summary = (self.run_dir / "outputs" / "assessor_summary.md").read_text(encoding="utf-8")
        self.assertEqual(summary.count("Made-up note: more work is due."), 1)
        for path in self.feedback_files():
            self.assertNotIn("Made-up note", path.read_text(encoding="utf-8"))  # never sent to learners

    def test_rebuilding_leaves_unchanged_files_alone_and_never_half_writes_a_locked_one(self):
        from unittest import mock

        from marking_agent.feedback_formatter import assignment_feedback

        self.assertEqual(self.choose("A01=1; A02=3")[0], 0)
        folder = self.run_dir / "outputs" / "learner_feedback"
        snapshot = lambda: {p.name: p.read_bytes() for p in folder.iterdir()}
        (folder / "~$open_feedback.docx").write_bytes(b"owner file")
        before = snapshot()
        self.assertEqual(self.choose("A01=1; A02=3")[0], 0)
        self.assertEqual(snapshot(), before)  # nothing changed, nothing rewritten or removed
        locked = sorted(p for p in folder.glob("*_feedback.md") if "_A01_" in p.name)[0]
        locked.write_text("held open by someone", encoding="utf-8")
        with mock.patch.object(assignment_feedback, "writable", lambda path: path.name != locked.name):
            status, output = self.choose("A01=1; A02=3")
        self.assertEqual(status, 0, output)
        self.assertIn("left as they were", output)
        self.assertEqual(snapshot()[locked.name], b"held open by someone")
        self.assertEqual(sorted(snapshot()), sorted(before))  # no file went missing
        self.assertEqual(self.choose("A01=1; A02=3")[0], 0)  # once closed, it is brought up to date
        self.assertEqual(locked.read_bytes(), before[locked.name])

    def test_choice_file_matched_none_and_warnings(self):
        cli("feedback_formatter", "summary", "--run", self.run_dir)
        template = self.run_dir / "selection" / "criteria_selection.template.yaml"
        status, output = cli("feedback_formatter", "select", "--run", self.run_dir, "--selection", template)
        self.assertEqual(status, 2, "an unfilled template must be refused")
        text = template.read_text(encoding="utf-8").replace("A01:    ", "A01: matched   ").replace(
            "A02:    ", "A02: none   ")
        template.write_text(text, encoding="utf-8")
        status, output = cli("feedback_formatter", "select", "--run", self.run_dir, "--selection", template)
        self.assertEqual(status, 0, output)
        self.assertEqual(len(self.feedback_files()), 4)
        none = next(p for p in self.feedback_files() if "_A02_" in p.name).read_text(encoding="utf-8")
        self.assertIn("No acceptance decision is given here", none)
        _, output = self.choose("A01=2; A02=1")
        self.assertIn("is not met here, although it is met in A01", output)

    def test_typed_selection_takes_all_assignments_in_one_block(self):
        matrix = criteria_choice.load_matrix(runs.Run(self.run_dir))
        answers = iter(["A01=1", "A02=matched", "", "yes"])
        asked = []

        def ask(question):
            asked.append(question)
            return next(answers)

        picks = criteria_choice.prompt(matrix, ask, lambda _: None)
        self.assertEqual([len(p["criteria"]) for p in picks], [1, 2])
        self.assertEqual(len(asked), 4)

    def test_a_filled_template_is_not_overwritten(self):
        cli("feedback_formatter", "summary", "--run", self.run_dir)
        template = self.run_dir / "selection" / "criteria_selection.template.yaml"
        template.write_text(template.read_text(encoding="utf-8") + "# my notes\n", encoding="utf-8")
        cli("resume", "--run", self.run_dir)
        self.assertIn("# my notes", template.read_text(encoding="utf-8"))

    def test_changed_results_withdraw_feedback_and_require_a_new_choice(self):
        self.assertEqual(self.choose("*=matched")[0], 0)
        override = self.dir / "override.yaml"
        override.write_text(yaml.safe_dump({"overrides": [{
            "learner": "Alex Sample", "assignment": "A02", "unit_code": "V/222/2222", "criterion_id": "1.2",
            "decision": "Not Met", "assessor": "Test", "reason": "checked by hand"}]}), encoding="utf-8")
        status, output = cli("resume", "--run", self.run_dir, "--overrides", override)
        self.assertEqual(status, 5, output)
        self.assertIn("changed after your selection", output)
        self.assertEqual(self.feedback_files(), [])

    def test_unit_or_criteria_shortcuts_are_refused(self):
        for extra in (["--criteria", "1.1"], ["--unit", ROOT / "units" / "sample_unit.yaml"]):
            self.assertEqual(cli("criteria_evaluator", "--run", self.run_dir, *extra)[0], 2)

    def test_units_are_found_in_sub_folders_but_not_in_excluded_ones(self):
        from marking_agent.criteria_evaluator.qualification import discover
        root = self.dir / "tree"
        for sub in ("Award_A", "originals", "Unused units"):
            (root / sub).mkdir(parents=True)
        write_unit(root / "Award_A" / "one.yaml", "U/111/1111", "One", [("1.1", "a")], QUALIFICATION)
        write_unit(root / "Award_A" / "no_name.yaml", "Y/444/4444", "No name", [("1.1", "a")], None)
        write_unit(root / "Unused units" / "old.yaml", "U/999/9999", "Old", [("1.1", "a")], QUALIFICATION)
        (root / "originals" / "notes.md").write_text(f"qualification: {QUALIFICATION}", encoding="utf-8")
        found = discover(root, QUALIFICATION)
        self.assertEqual([s["unit_code"] for _, s in found["units"]], ["U/111/1111"])
        self.assertEqual(found["beside"], ["Award_A/no_name.yaml"])
        (root / "Award_A" / "empty.md").write_text("", encoding="utf-8")  # unreadable, same folder
        with self.assertRaisesRegex(Exception, "Award_A/empty.md"):
            discover(root, QUALIFICATION)

    def test_unreadable_unit_naming_the_qualification_stops_before_marking(self):
        units = self.dir / "units"
        shutil.copytree(self.units, units)
        (units / "half_converted.yaml").write_text(f"qualification: {QUALIFICATION}\n: : :\n", encoding="utf-8")
        status, output = cli("run", "--submissions", self.source, "--qualification", QUALIFICATION,
                             "--units-dir", units, "--skip-date-audit", "--runs-dir", self.dir / "fresh")
        self.assertEqual(status, 2)
        self.assertIn("half_converted", output)
        self.assertFalse((self.dir / "fresh").exists())


class PerLearnerSelection(MarkedRun):
    def select(self, document):
        path = self.dir / "per_learner.yaml"
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        return cli("feedback_formatter", "select", "--run", self.run_dir, "--learner-criteria", path)

    def test_each_learner_gets_only_their_criteria_and_unsubmitted_work_gets_no_feedback(self):
        matrix = self.matrix()
        first, second = sorted(s["learner_id"] for s in matrix["assignments"][0]["submissions"])
        names = {s["learner_id"]: s["learner_name"] for s in matrix["assignments"][0]["submissions"]}
        aids = [a["assignment_id"] for a in matrix["assignments"]]
        document = {"learners": {aids[0]: {first: ["U/111/1111:1.1"], second: []},
                                 aids[1]: {first: ["V/222/2222:1.2"], second: ["V/222/2222:1.1"]}},
                    "not_submitted": {"tasks": [{"learner_id": second, "unit_code": "U/111/1111",
                                                 "task": "Task 9 - Made-up task"}],
                                      "units": [{"learner_id": second, "unit_code": "U/111/1111"}]}}
        tracker_file = self.dir / "tracker.xlsx"
        code, output = self.select(document)
        self.assertEqual(code, 0, output)
        files = {p.name: p.read_text(encoding="utf-8") for p in self.feedback_files() if p.suffix == ".md"}
        self.assertEqual(len(files), 3)
        self.assertFalse(any(n.startswith(names[second].replace(" ", "_")) and f"_{aids[0]}_" in n
                             for n in files))
        mine = next(t for n, t in files.items()
                    if n.startswith(names[first].replace(" ", "_")) and f"_{aids[1]}_" in n)
        self.assertIn("| AC 1.2 |", mine)
        self.assertNotIn("| AC 1.1 |", mine)
        code, output = cli("state_tracker", "sync", "--run", self.run_dir, "--tracker", tracker_file)
        self.assertEqual(code, 0, output)
        sheet = openpyxl.load_workbook(tracker_file)["Tracker"]
        rows = list(sheet.iter_rows(values_only=True))
        data = [dict(zip(rows[0], r)) for r in rows[1:]]
        task = next(d for d in data if d["Assignment"] == "Task 9 - Made-up task")
        self.assertEqual((task["Learner"], task["Assessment status"]),
                         (names[second], "Not Submitted"))
        unit = [d for d in data if d["Learner"] == names[second] and d["Unit code"] == "U/111/1111"
                and d["Assignment"] != "Task 9 - Made-up task"]
        self.assertEqual({d["Assessment status"] for d in unit}, {"Not Submitted"})
        # the work arrives: the same run now lists nothing as missing
        document["not_submitted"] = {"tasks": [], "units": []}
        self.assertEqual(self.select(document)[0], 0)
        self.assertEqual(cli("state_tracker", "sync", "--run", self.run_dir, "--tracker", tracker_file)[0], 0)
        rows = list(openpyxl.load_workbook(tracker_file)["Tracker"].iter_rows(values_only=True))
        data = [dict(zip(rows[0], r)) for r in rows[1:]]
        task = next(d for d in data if d["Assignment"] == "Task 9 - Made-up task")
        self.assertEqual(task["Assessment status"], "Submitted - assessed in the qualification feedback")

    def test_every_learner_must_be_listed_and_criteria_must_exist(self):
        aids = [a["assignment_id"] for a in self.matrix()["assignments"]]
        code, output = self.select({"learners": {aids[0]: {"L001": []}, aids[1]: {"L001": []}}})
        self.assertEqual(code, 2)
        self.assertIn("List every learner", output)
        everyone = {"L001": ["U/111/1111:9.9"], "L002": []}
        code, output = self.select({"learners": {a: everyone for a in aids}})
        self.assertEqual(code, 2)
        self.assertIn("not a criterion", output)
        self.assertEqual(self.feedback_files(), [])


class SharedCriterionNumbers(MarkedRun):
    def test_two_units_with_the_same_number_are_named_not_coded(self):
        self.assertEqual(self.choose("*=1,2")[0], 0)  # U/111/1111 AC 1.1 and V/222/2222 AC 1.1
        text = next(p for p in self.feedback_files() if p.suffix == ".md").read_text(encoding="utf-8")
        self.assertIn("| AC 1.1 (Unit One) |", text)
        self.assertIn("| AC 1.1 (Unit Two) |", text)
        self.assertNotRegex(text, r"[A-Z]/\d{3}/\d{4}")


class DraftOnlyAssignment(MarkedRun):
    draft_only_for = "jordan_example"

    def test_still_marked_and_held_for_review(self):
        teamwork = next(a for a in self.matrix()["assignments"] if a["title"] == "2 teamwork")
        jordan = next(s for s in teamwork["submissions"] if s["learner_name"] == "Jordan Example")
        self.assertEqual(jordan["files"], [])
        self.assertTrue(all(r["needs_review"] for u in jordan["results"] for r in u["criteria"]))
        self.assertEqual(self.choose("*=1,2")[0], 0)
        held = [p.name for p in (self.run_dir / "outputs" / "learner_feedback_held").glob("*.md")]
        self.assertTrue(any(n.startswith("Jordan") and "_A02_" in n for n in held), held)


if __name__ == "__main__":
    unittest.main()
