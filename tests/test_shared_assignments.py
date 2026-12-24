"""Shared unit folders, listed criteria, automatic referencing, 'needs action' and strict UK
dates. Every learner and unit is made up."""
import datetime as dt
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from marking_agent.core import classify, config, fsutil
from marking_agent.criteria_evaluator import packet, rules as rulebook
from marking_agent.criteria_evaluator.assignments import listed_criteria
from marking_agent.date_auditor.dates import find_dates
from marking_agent.feedback_formatter.formatter import LearnerFeedback, Redactor

from . import test_selection as ts


class ListedCriteria(unittest.TestCase):
    def test_numbers_after_each_label(self):
        folder = "PLN 1.1,1.2 and TMW 1.1"
        self.assertEqual(listed_criteria("PLN", folder), ["1.1", "1.2"])
        self.assertEqual(listed_criteria("TMW", folder), ["1.1"])
        folder = "PLN 2.1, 2.2, 2.3 and TMW 2.1, 2.2 & 2.3"
        self.assertEqual(listed_criteria("TMW", folder), ["2.1", "2.2", "2.3"])
        self.assertEqual(listed_criteria("PLN", "PLN 3.1 and 4.1"), ["3.1", "4.1"])
        self.assertEqual(listed_criteria("TMW", "TMW 2.4 Evidence"), ["2.4"])
        self.assertEqual(listed_criteria("TMW", "TMW"), [])
        self.assertEqual(listed_criteria("PLN", "XPLN 1.1"), [])


class DraftsInAFinalFolder(unittest.TestCase):
    def reason(self, path):
        return classify.draft_reason({"rel_path": path}, config.load_config("marking_rules")["drafts"])

    def test_a_folder_called_final_does_not_make_its_drafts_final(self):
        self.assertIsNotNone(self.reason("Made Up_Final Task/Plan_v1.docx"))
        self.assertIsNotNone(self.reason("Made Up_Final Task/Plan draft.docx"))
        self.assertIsNone(self.reason("Made Up_Final Task/Plan.docx"))

    def test_a_name_that_says_final_still_wins(self):
        self.assertIsNone(self.reason("Task/final Plan_v5.docx"))
        self.assertIsNone(self.reason("Task/Plan_v3_FINAL.docx"))
        self.assertIsNotNone(self.reason("Task/Plan_v3.docx"))


class VersionsAreEvidenceForVersionCriteria(unittest.TestCase):
    """Made-up unit and files: drafts count only where the wording is about versions or storage."""
    UNIT = {"unit_code": "X/000/0000", "title": "Made up", "learning_outcomes": [{"id": "LO1", "criteria": [
        {"id": "1.1", "text": "Format a document."},
        {"id": "1.2", "text": "Save and retrieve documents."}]}]}
    OLD = "First attempt at the made-up club newsletter layout."

    def setUp(self):
        self.rules = config.load_config("marking_rules")

        def record(doc, name, text):
            return {"doc_id": doc, "rel_path": name, "sha256": doc, "status": "ok",
                    "segments": [{"segment_id": f"{doc}-S1", "kind": "body", "location": "Line 1",
                                  "section": "", "text": text}]}

        self.records = [record("A", "Work/News_v1.docx", self.OLD),
                        record("B", "Work/News final.docx", "Finished made-up club newsletter.")]
        self.used = packet.select_evidence(self.records, self.rules)[0]
        self.versions = packet.version_records(self.records, self.rules)
        self.request, _ = packet.build_request(self.UNIT, ["1.1", "1.2"], {"learner_id": "L001"},
                                               self.used, self.rules, versions=self.versions)

    def test_the_draft_is_sent_and_marked_for_the_version_criterion_only(self):
        self.assertEqual([r["doc_id"] for r in self.used], ["B"])
        self.assertEqual([f.get("version_evidence_only", False) for f in self.request["evidence"]], [False, True])
        self.assertEqual([c.get("uses_earlier_versions", False) for c in self.request["criteria"]], [False, True])

    def test_it_can_be_cited_for_that_criterion_and_no_other(self):
        index = rulebook.EvidenceIndex([*self.used, *self.versions], self.request)
        citation = {"segment_id": "A-S1", "quote": self.OLD}
        self.assertIsNone(index.verify(citation, "1.1")[0])
        self.assertIsNone(index.verify({"segment_id": "B-S1", "quote": self.OLD}, "1.1")[0])
        self.assertEqual(index.verify(citation, "1.2")[0]["doc_id"], "A")

    def test_nothing_extra_is_sent_without_a_version_criterion(self):
        request, _ = packet.build_request(self.UNIT, ["1.1"], {"learner_id": "L001"}, self.used,
                                          self.rules, versions=self.versions)
        self.assertEqual(len(request["evidence"]), 1)


class StrictUkDates(unittest.TestCase):
    def find(self, text, strict=True):
        rejected = []
        return find_dates(text, "DMY", strict=strict, rejected=rejected), rejected

    def test_us_style_is_never_read(self):
        found, rejected = self.find("Signed 11/28/2026.")
        self.assertEqual((found, rejected), ([], ["11/28/2026"]))
        self.assertEqual(self.find("Signed 11/28/2026.", strict=False)[0][0].date, dt.date(2026, 11, 28))

    def test_ambiguous_numbers_are_day_first_with_no_alternative(self):
        found, _ = self.find("Done 03/11/2026 and 28.10.2026")
        self.assertEqual([(f.date, f.alternative) for f in found],
                         [(dt.date(2026, 11, 3), None), (dt.date(2026, 10, 28), None)])

    def test_mistyped_dates_are_reported(self):
        self.assertEqual(self.find("Checked 13/102026")[1], ["13/102026"])


class SharedUnitFolders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="shared-unit-"))
        learner = cls.dir / "subs" / "made_up_learner"
        shared = learner / "UONE 1.1 and UTWO 1.2"
        second = learner / "UTWO"
        for folder in (shared, second / "Feedback"):
            folder.mkdir(parents=True)
        (shared / "plan.txt").write_text(
            "My plan is to use a weekly planner. Written 11/28/2026 and 05/09/2026.", encoding="utf-8")
        (second / "notes.txt").write_text("Notes with nothing relevant, dated 03/11/2026.", encoding="utf-8")
        (second / "Feedback" / "Tutor assessment feedback.txt").write_text(
            "In my team the tutor says everything is achieved. Dated 01.10.2026.", encoding="utf-8")
        units = cls.dir / "units"
        units.mkdir()
        for code, (title, criteria) in ts.UNITS.items():
            ts.write_unit(units / f"{title}.yaml", code, title, criteria, ts.QUALIFICATION)

        def config(name, base, body):
            path = cls.dir / name
            path.write_text(yaml.safe_dump({"extends": str(ts.ROOT / "config" / base), **body}), encoding="utf-8")
            return path

        grouping = config("assign.yaml", "assignments.yaml", {"allow_multiple": True, "assignments": [
            {"id": "ONE", "title": "Unit one work", "unit_code": "U/111/1111", "criteria_label": "UONE",
             "match": [r"^[^/]*(?<![a-z])uone(?![a-z])"]},
            {"id": "TWO", "title": "Unit two work", "unit_code": "V/222/2222", "criteria_label": "UTWO",
             "match": [r"^[^/]*(?<![a-z])utwo(?![a-z])"]}]})
        marking = config("rules.yaml", "marking_rules.yaml", {"evidence": {"non_evidence_patterns": [
            "assessment[ _\\-]?feedback"]}})
        dates = config("dates.yaml", "date_rules.yaml", {
            "allowed_window": {"start": "2026-10-28", "end": "2026-11-29"}, "as_of": "2026-11-29",
            "scan": {"include_non_evidence": True}})
        feedback = config("feedback.yaml", "feedback_rules.yaml", {
            "include_date_findings_for_learner": True, "wording": {"unmet_label": "needs action"}})
        cls.first = ts.cli("run", "--submissions", cls.dir / "subs", "--qualification", ts.QUALIFICATION,
                           "--units-dir", units, "--assignments", grouping, "--marking-rules", marking,
                           "--date-rules", dates, "--feedback-rules", feedback, "--runs-dir", cls.dir / "runs")
        cls.run_dir = next((cls.dir / "runs").iterdir())
        cls.requests = ts.answer_requests(cls.run_dir)
        cls.second = ts.cli("resume", "--run", cls.run_dir)
        cls.selected = ts.cli("feedback_formatter", "select", "--run", cls.run_dir, "--auto")
        cls.matrix = fsutil.read_json(cls.run_dir / "assignments" / "assignment_matrix.json")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(fsutil.lp(cls.dir), ignore_errors=True)

    def assignment(self, aid):
        return next(a for a in self.matrix["assignments"] if a["assignment_id"] == aid)

    def feedback(self, aid):
        path = next((self.run_dir / "outputs").rglob(f"*_{aid}_*_feedback.md"))
        return path.read_text(encoding="utf-8")

    def test_a_shared_folder_belongs_to_both_assignments(self):
        one, two = (self.assignment(a)["submissions"][0] for a in ("ONE", "TWO"))
        self.assertEqual(one["files"], ["UONE 1.1 and UTWO 1.2/plan.txt"])
        self.assertEqual(sorted(two["files"]), ["UONE 1.1 and UTWO 1.2/plan.txt", "UTWO/notes.txt"])
        self.assertEqual((one["priority_criteria"], two["priority_criteria"]), (["1.1"], ["1.2"]))

    def test_listed_criteria_come_first_but_all_are_judged(self):
        data = self.requests[("L001-TWO", "V/222/2222")]
        self.assertEqual([c["criterion_id"] for c in data["criteria"]], ["1.2", "1.1"])
        self.assertEqual([c.get("priority", False) for c in data["criteria"]], [True, False])
        self.assertIn("Still judge every other criterion", data["priority_note"])
        self.assertNotIn("priority_note", self.requests[("L001-TWO", "U/111/1111")])

    def test_assessor_documents_are_never_evidence(self):
        for data in self.requests.values():
            self.assertNotIn("everything is achieved", str(data["evidence"]))

    def test_automatic_referencing_uses_the_whole_own_unit_without_asking(self):
        self.assertEqual((self.second[0], self.selected[0]), (5, 0), self.selected[1])
        chosen = fsutil.read_json(self.run_dir / "selection" / "criteria_selection.json")
        self.assertEqual(chosen["how"], "automatic")
        self.assertEqual({s["assignment_id"]: [(c["unit_code"], c["criterion_id"]) for c in s["criteria"]]
                          for s in chosen["selections"]},
                         {"ONE": [("U/111/1111", "1.1")], "TWO": [("V/222/2222", "1.1"), ("V/222/2222", "1.2")]})

    def section(self, aid, start, end="## Evidence Decisions"):
        return self.feedback(aid).split(start)[1].split(end)[0].strip()

    def test_unmet_criteria_say_needs_action_in_three_sections(self):
        text = self.feedback("TWO")
        self.assertEqual(len(re.findall(r"^## ", text, re.M)), 3)
        improve = self.section("TWO", "## Gaps / Missing Evidence")
        self.assertRegex(improve, r"(?m)^AC 1\.2 - Review the teamwork: Needs action\. .+$")
        self.assertRegex(improve, r"(?m)^AC 1\.1 - Describe teamwork: Needs action\. .+$")
        self.assertNotIn("(listed", text.split("## Evidence Decisions")[0])
        self.assertIn("Not Accepted - needs action", text)
        self.assertIn("| Criterion | Requirement | Evidence decision |", text)
        self.assertNotIn("listed", text.lower())
        self.assertNotIn("V/222/2222", text)
        self.assertLess(text.index("| AC 1.2 |"), text.index("| AC 1.1 |"))  # listed ones still first
        self.assertNotIn("needs action", self.feedback("ONE").lower())

    def test_detailed_layout_keeps_unit_codes_and_listed_markers(self):
        copy = self.dir / "detailed_run"
        shutil.copytree(self.run_dir, copy)
        rules = self.dir / "detailed.yaml"
        rules.write_text(yaml.safe_dump({"extends": str(self.dir / "feedback.yaml"), "layout": "detailed"}),
                         encoding="utf-8")
        code, output = ts.cli("feedback_formatter", "select", "--run", copy, "--auto", "--feedback-rules", rules)
        self.assertEqual(code, 0, output)
        text = next((copy / "outputs").rglob("*_TWO_*_feedback.md")).read_text(encoding="utf-8")
        self.assertIn("| V/222/2222 | AC 1.2 (listed) |", text)
        self.assertIn("Listed for this assignment: 0 of 1 accepted.", text)

    def test_nothing_to_improve_is_stated_alone(self):
        self.assertEqual(self.section("ONE", "## Gaps / Missing Evidence"),
                         "No further evidence is required for the criteria assessed.")

    def test_dates_are_uk_only_and_kept_out_of_learner_feedback(self):
        audit = fsutil.read_json(self.run_dir / "audits" / "flagged_dates.json")
        self.assertEqual(sorted({(f["raw"], f["date"], f["evidence_role"]) for f in audit["findings"]
                                 if f["category"] == "content"}),
                         [("01.10.2026", "2026-10-01", "assessor / course document"),
                          ("05/09/2026", "2026-09-05", "learner evidence")])
        self.assertTrue(any(c["type"] == "not_a_valid_date" and "11/28/2026" in c["detail"]
                            for c in audit["consistency"]))
        for aid in ("ONE", "TWO"):  # even though this cohort asks for learner date notes
            for word in ("05/09/2026", "01.10.2026", "Document checks", "outside"):
                self.assertNotIn(word, self.feedback(aid))
        self.assertIn("Accepted", self.feedback("ONE"))  # an out-of-window date changes no decision
        checks = list((self.run_dir / "audits").glob("*_date_checks.md"))
        self.assertEqual([p.name for p in checks], ["made_up_learner_date_checks.md"])
        text = checks[0].read_text(encoding="utf-8")
        learner, assessor = text.split("## Learner evidence")[1].split("## Assessor and course documents")
        self.assertIn("05/09/2026", learner)
        self.assertNotIn("01.10.2026", learner)
        self.assertIn("| 01.10.2026 | 01/10/2026 |", assessor)
        self.assertIn("28/10/2026 to 29/11/2026", text)
        self.assertIn("11/28/2026", text)
        self.assertIn("not learner feedback", text)


class ConciseLayout(unittest.TestCase):
    def build(self, *results, **rules):
        cfg = {**config.load_config("feedback_rules"), **rules}
        cfg["wording"] = {**cfg["wording"], "unmet_label": "needs action"}
        entry = {"learner_id": "L001", "learner_name": "Made Up", "criteria": list(results),
                 "files_reviewed": [], "scope": "subset"}
        learner = {"learner_id": "L001", "name": "Made Up"}
        return LearnerFeedback(None, entry, cfg, Redactor(learner, [learner]))

    @staticmethod
    def result(cid, text="Describe a plan.", decision="Accepted", review=False, files=(), **extra):
        return {"criterion_id": cid, "text": text, "decision": decision, "needs_review": review,
                "final_status": "Met" if decision == "Accepted" or review else "Not Met",
                "strength_comment": "You described a plan.", "improvement_comment": "", "missing_items": [],
                "improvement_questions": ["Why?"], "citations": [
                    {"file": f, "location": "Table 1, row 2", "quote": "SECRET QUOTE"} for f in files], **extra}

    def test_one_line_per_met_criterion_then_file_names_only(self):
        done = "\n".join(self.build(self.result("1.1", files=("a/b/Plan.docx", "c/Plan.docx", "Shot.png")))
                         .done_well())
        self.assertEqual(done.strip(), "AC 1.1 - Describe a plan: You described a plan.\n\n"
                         "**Evidence files**\n\n- AC 1.1: Plan.docx, Shot.png")

    def test_long_comments_are_cut_to_whole_sentences_and_reported(self):
        long = "First point is missing. " + "Second sentence goes on. " * 20
        builder = self.build(self.result("2.1", decision="Not Accepted", improvement_comment=long),
                             comment_max_chars=60)
        line = builder.improve()[0]
        self.assertEqual(line, "AC 2.1 - Describe a plan: Needs action. First point is missing. "
                               "Second sentence goes on.")
        self.assertEqual(builder.shortened, ["AC 2.1"])

    def test_held_criteria_are_listed_to_improve_not_as_done_well(self):
        builder = self.build(self.result("1.1", decision="Not Accepted", review=True))
        self.assertIn("assessor has not yet", builder.improve()[0])
        self.assertNotIn("AC 1.1", "".join(builder.done_well()))

    def test_unit_code_appears_only_when_two_criteria_share_a_number(self):
        shared = self.build(self.result("1.1", unit_code="U/111/1111"),
                            self.result("1.1", unit_code="V/222/2222"), self.result("1.2", unit_code="V/222/2222"))
        self.assertEqual([shared.short_label(r) for r in shared.entry["criteria"]],
                         ["AC 1.1 (U/111/1111)", "AC 1.1 (V/222/2222)", "AC 1.2"])

    def test_rules_saved_without_a_layout_stay_detailed(self):
        builder = self.build(self.result("1.1", files=("Plan.docx",)))
        del builder.rules["layout"]
        old = LearnerFeedback(None, builder.entry, builder.rules, builder.redact)
        self.assertFalse(old.concise)


if __name__ == "__main__":
    unittest.main()
