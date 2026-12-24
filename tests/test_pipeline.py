"""End-to-end tests on fictitious data, using the handoff judge with scripted responses."""
import contextlib
import io
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from docx import Document

from marking_agent.__main__ import main
from marking_agent.core import fsutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
import make_sample_data  # noqa: E402

UNIT_A, UNIT_B = str(ROOT / "units" / "sample_unit.yaml"), str(ROOT / "units" / "sample_unit_two.md")


def run_cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main([str(a) for a in args])
    return code, out.getvalue()


def snapshot(folder):
    return {rel: fsutil.sha256_file(path) for rel, path in fsutil.walk_files(folder)}


def scripted_response(request_md: Path):
    """Stand-in for the judging agent. Quotes are copied from the request packet."""
    text = request_md.read_text(encoding="utf-8")
    data = yaml.safe_load(text.rsplit("<DATA>\n", 1)[1].split("\n</DATA>")[0])
    segments = [s for f in data["evidence"] for s in f["segments"]]

    def cite(needle):
        for s in segments:
            if needle in s["text"]:
                return [{"segment_id": s["segment_id"], "quote": s["text"]}]
        return []

    criteria = []
    for item in data["criteria"]:
        cid = item["criterion_id"]
        entry = {"criterion_id": cid, "verdict": "not_met", "citations": [],
                 "rationale": "INTERNAL-RATIONALE", "missing_items": ["No evidence found"],
                 "improvement_questions": ["What happened, in your own words?"]}
        if data["learner_id"] == "L001" and data["unit_code"] == "X/000/0001":
            if cid == "1.1":
                entry.update(verdict="met", citations=cite("staying calm"), missing_items=[])
            elif cid == "1.2":
                entry.update(verdict="partially_met", citations=cite("Target date"))
            elif cid == "2.1":
                entry.update(citations=cite("planner before each shift"),
                             missing_items=["Signature on the declaration"])
                entry["verdict"] = "not_met"
            elif cid == "2.2":
                entry.update(verdict="met", citations=cite("gave me feedback"),
                             strength_comment="You explain how feedback from Jordan Example helps.")
        criteria.append(entry)
    return {"request_hash": data["request_hash"], "learner_id": data["learner_id"],
            "unit_code": data["unit_code"], "criteria": criteria,
            "assessor_notes": ["INTERNAL-NOTE"]}


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = Path(tempfile.mkdtemp(prefix="marking-test-"))
        cls.source = make_sample_data.build(cls.temp / "submissions")
        cls.before = snapshot(cls.source)
        cls.first_code, cls.first_output = run_cli(
            "run", "--submissions", cls.source, "--unit", UNIT_A, "--unit", UNIT_B,
            "--date-rules", ROOT / "examples" / "cohort_date_rules.yaml",
            "--learners", ROOT / "examples" / "learners.yaml",
            "--runs-dir", cls.temp / "runs", "--label", "t")
        cls.run_dir = next((cls.temp / "runs").iterdir())
        requests = sorted((cls.run_dir / "judge" / "requests").rglob("*.request.md"))
        cls.request_count = len(requests)
        for request in requests:
            answer = cls.run_dir / "judge" / "responses" / request.parent.name / request.name.replace(
                ".request.md", ".response.json")
            fsutil.write_json(answer, scripted_response(request))
        cls.second_code, cls.second_output = run_cli("resume", "--run", cls.run_dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(fsutil.lp(cls.temp), ignore_errors=True)

    def evaluation(self, slug="X-000-0001", learner="L001"):
        document = fsutil.read_json(self.run_dir / "evaluations" / f"{slug}_evaluation.json")
        return next(l for l in document["learners"] if l["learner_id"] == learner)

    def criterion(self, cid):
        return next(c for c in self.evaluation()["criteria"] if c["criterion_id"] == cid)

    def feedback(self, name):
        for folder in ("learner_feedback", "learner_feedback_held"):
            path = self.run_dir / "outputs" / folder / name
            if path.exists():
                return folder, path.read_text(encoding="utf-8")
        self.fail(f"{name} was not written")

    def test_handoff_pauses_then_completes(self):
        self.assertEqual(self.first_code, 3, self.first_output)
        self.assertEqual(self.request_count, 4)
        self.assertEqual(self.second_code, 0, self.second_output)

    def test_originals_untouched(self):
        self.assertEqual(snapshot(self.source), self.before)

    def test_drafts_and_unsafe_archive_members_excluded(self):
        entry = self.evaluation()
        self.assertIn("Development_Plan_v1.docx", [x["file"] for x in entry["files_excluded"]])
        self.assertNotIn("Development_Plan_v1.docx", entry["files_reviewed"])
        self.assertFalse(list(self.temp.rglob("outside.txt")))

    def test_decisions(self):
        self.assertEqual([self.criterion(c)["decision"] for c in ("1.1", "1.2", "2.1", "2.2")],
                         ["Accepted"] * 4)
        self.assertTrue(any("declarations" in r for r in self.criterion("2.1")["rules_applied"]))
        self.assertEqual(self.criterion("1.2")["raw_verdict"], "partially_met")

    def test_released_feedback_has_exactly_three_sections(self):
        folder, text = self.feedback("Alex_Sample_X-000-0001_feedback.md")
        self.assertEqual(folder, "learner_feedback")
        self.assertEqual(re.findall(r"^## (.+)$", text, re.M), [
            "Strengths",
            "Gaps / Missing Evidence",
            "Evidence Decisions"])
        self.assertIn("Development_Plan_Final.docx", text)
        self.assertNotIn("Paragraph 2", text)  # file names only
        self.assertNotIn("Evidence:", text)

    def test_detailed_layout_is_still_available(self):
        copy = self.temp / "detailed"
        shutil.copytree(self.run_dir, copy)
        rules = self.temp / "detailed_rules.yaml"
        rules.write_text("layout: detailed\n", encoding="utf-8")
        code, output = run_cli("feedback_formatter", "--run", copy, "--feedback-rules", rules)
        self.assertEqual(code, 0, output)
        texts = {p.name: p.read_text(encoding="utf-8") for p in (copy / "outputs").rglob("*_feedback.md")}
        first = texts["Alex_Sample_X-000-0001_feedback.md"]
        self.assertEqual(len(re.findall(r"^## \d\) ", first, re.M)), 3)
        self.assertIn("Paragraph 2", first)
        self.assertIn("What happened, in your own words?", texts["Alex_Sample_X-000-0002_feedback.md"])

    def test_feedback_is_isolated(self):
        for path in (self.run_dir / "outputs").rglob("*_feedback.md"):
            text = path.read_text(encoding="utf-8")
            other = ("Jordan", "Jordie") if path.name.startswith("Alex") else ("Alex",)
            for word in (*other, "INTERNAL-RATIONALE", "INTERNAL-NOTE", "Cross-unit", "keyword"):
                self.assertNotIn(word, text, path.name)

    def test_not_met_is_listed_to_improve_and_no_credit_across_units(self):
        _, text = self.feedback("Alex_Sample_X-000-0002_feedback.md")
        improve = text.split("## Gaps / Missing Evidence")[1].split("## Evidence Decisions")[0]
        self.assertIn("Still needed: No evidence found.", improve)
        self.assertNotIn("What happened, in your own words?", text)
        self.assertIn("Not Accepted", text)
        self.assertEqual(self.evaluation("X-000-0002")["overall"]["accepted"], 0)

    def test_date_audit(self):
        audit = fsutil.read_json(self.run_dir / "audits" / "flagged_dates.json")
        self.assertEqual([f["raw"] for f in audit["findings"]], ["03/05/2025"])
        reasons = {s["reason"] for s in audit["suppressed"]}
        self.assertEqual(reasons, {"declaration / signature date", "describes a past event"})
        self.assertTrue(any(s["reason"].startswith("CV") for s in audit["documents_skipped"]))
        self.assertTrue(any(c["type"] == "old_unit_code" for c in audit["consistency"]))

    def test_changed_rules_make_responses_stale(self):
        copy = self.temp / "stale"
        shutil.copytree(self.run_dir, copy)
        rules = self.temp / "other_rules.yaml"
        rules.write_text("ignore_declarations: false\n", encoding="utf-8")
        code, output = run_cli("criteria_evaluator", "--run", copy, "--marking-rules", rules)
        self.assertEqual(code, 3, output)
        self.assertIn("stale", output)

    def test_stages_run_independently_with_cache(self):
        code, output = run_cli("ingest_extract", "--submissions", self.source, "--runs-dir",
                               self.temp / "again", "--reuse-cache", self.run_dir,
                               "--learners", ROOT / "examples" / "learners.yaml")
        self.assertEqual(code, 0, output)
        self.assertIn("8 reused from cache", output)

    def test_runs_folder_inside_learner_folder_is_refused(self):
        code, _ = run_cli("ingest_extract", "--submissions", self.source,
                          "--runs-dir", self.source / "runs")
        self.assertEqual(code, 2)
        self.assertEqual(snapshot(self.source), self.before)


class Patching(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="patch-test-"))
        self.source = make_sample_data.build(self.temp / "submissions")
        self.before = snapshot(self.source)
        self.spec = yaml.safe_load((ROOT / "examples" / "patch_spec.yaml").read_text(encoding="utf-8"))
        self.spec_path = self.temp / "spec.yaml"
        self.spec["targets"]["base_dir"] = str(self.source)
        self.save()
        code, output = run_cli("patch_applier", "plan", "--spec", self.spec_path,
                               "--runs-dir", self.temp / "runs")
        self.assertEqual(code, 0, output)
        self.run_dir = next((self.temp / "runs").iterdir())
        self.plan = fsutil.read_json(self.run_dir / "logs" / "patch_plan.json")

    def tearDown(self):
        shutil.rmtree(fsutil.lp(self.temp), ignore_errors=True)

    def save(self):
        self.spec_path.write_text(yaml.safe_dump(self.spec), encoding="utf-8")

    def approve(self):
        self.spec["approval"] = {"approved": True, "approved_by": "Test Assessor"}
        self.save()

    def apply(self, token=None, *extra):
        return run_cli("patch_applier", "apply", "--spec", self.spec_path, "--run", self.run_dir,
                       "--approve", token or self.plan["plan_hash"], *extra)

    def test_plan_changes_nothing_and_reports_manual_items(self):
        self.assertEqual(snapshot(self.source), self.before)
        manual = {m["file"] for m in self.plan["manual"]}
        self.assertIn("jordan_example/reflection.pdf", manual)
        self.assertIn("alex_sample/supporting_evidence.zip", manual)
        self.assertTrue(any("protected" in s["note"] for s in self.plan["skipped"]))

    def test_unapproved_or_wrong_hash_is_refused(self):
        self.assertEqual(self.apply(None, "--in-place")[0], 4)
        self.approve()
        self.assertEqual(self.apply("0000000000000000", "--in-place")[0], 4)
        self.assertEqual(snapshot(self.source), self.before)

    def test_approval_is_void_after_the_spec_changes(self):
        self.spec["replacements"][0]["replace"] = "X/999/9999"
        self.approve()
        self.assertEqual(self.apply(None, "--in-place")[0], 4)
        self.assertEqual(snapshot(self.source), self.before)

    def test_copy_mode_leaves_originals(self):
        self.approve()
        code, output = self.apply()
        self.assertEqual(code, 0, output)
        self.assertEqual(snapshot(self.source), self.before)
        self.assertTrue(list((self.run_dir / "outputs" / "patched").rglob("Development_Plan_Final.docx")))

    def test_in_place_backs_up_logs_and_protects_answers(self):
        self.approve()
        code, output = self.apply(None, "--in-place")
        self.assertEqual(code, 0, output)
        changed = {k for k, v in snapshot(self.source).items() if self.before[k] != v}
        self.assertEqual(changed, {"alex_sample/Development_Plan_Final.docx",
                                   "alex_sample/Development_Plan_v1.docx"})
        document = Document(self.source / "alex_sample" / "Development_Plan_Final.docx")
        texts = [p.text for p in document.paragraphs]
        self.assertIn("Unit reference: X/000/0001", texts)  # split across three runs
        prose = next(t for t in texts if t.startswith("When I first read"))
        self.assertIn("X/000/0099", prose)  # the learner's own answer is untouched
        self.assertEqual(document.sections[0].header.paragraphs[0].text,
                         "Unit X/000/0001 Development Plan")
        split = next(p for p in document.paragraphs if p.text.startswith("Unit reference"))
        self.assertTrue(split.runs[0].bold)
        for row in fsutil.read_json(next((self.run_dir / "backups").rglob("checksums.json"))):
            self.assertEqual(fsutil.sha256_file(row["backup"]), self.before[row["file"]])
        log = (self.run_dir / "logs" / "patch_change_log.md").read_text(encoding="utf-8")
        for expected in ("Unit reference: X/000/0099", "Unit reference: X/000/0001", "Test Assessor"):
            self.assertIn(expected, log)

    def test_excel_protection_and_utf16_byte_order(self):
        import openpyxl
        for name, protect in (("open.xlsx", False), ("protected.xlsx", True)):
            book = openpyxl.Workbook()
            book.active.append(["Unit", "X/000/0099"])
            book.active.protection.sheet = protect
            book.save(self.source / name)
        (self.source / "wide.txt").write_bytes(b"\xfe\xff" + "Unit X/000/0099\r\n".encode("utf-16-be"))
        code, output = run_cli("patch_applier", "plan", "--spec", self.spec_path, "--run", self.run_dir)
        self.assertEqual(code, 0, output)
        self.plan = fsutil.read_json(self.run_dir / "logs" / "patch_plan.json")
        self.approve()
        code, output = self.apply(None, "--in-place")
        self.assertEqual(code, 0, output)
        self.assertEqual(openpyxl.load_workbook(self.source / "open.xlsx").active["B1"].value, "X/000/0001")
        self.assertEqual(openpyxl.load_workbook(self.source / "protected.xlsx").active["B1"].value,
                         "X/000/0099")
        self.assertTrue(any(m["file"] == "protected.xlsx" for m in self.plan["manual"]))
        self.assertEqual((self.source / "wide.txt").read_bytes(),
                         b"\xfe\xff" + "Unit X/000/0001\r\n".encode("utf-16-be"))

    def test_copies_then_in_place_keeps_both_backups(self):
        self.approve()
        self.assertEqual(self.apply()[0], 0)
        code, output = self.apply(None, "--in-place")
        self.assertEqual(code, 0, output)
        self.assertEqual(len(list((self.run_dir / "backups").rglob("checksums.json"))), 2)

    def test_read_only_and_open_files_are_left_for_a_person(self):
        target = self.source / "alex_sample" / "Development_Plan_Final.docx"
        (target.parent / "~$velopment_Plan_Final.docx").write_bytes(b"lock")
        code, output = run_cli("patch_applier", "plan", "--spec", self.spec_path, "--run", self.run_dir)
        self.assertEqual(code, 0, output)
        plan = fsutil.read_json(self.run_dir / "logs" / "patch_plan.json")
        self.assertNotIn("alex_sample/Development_Plan_Final.docx", {c["file"] for c in plan["changes"]})
        self.assertTrue(any("open in Office" in m["reason"] for m in plan["manual"]))


if __name__ == "__main__":
    unittest.main()
