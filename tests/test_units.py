"""Fast unit tests: dates, drafts, rules, unit specs, component independence."""
import ast
import datetime as dt
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from marking_agent.core import classify, config
from marking_agent.criteria_evaluator import judges
from marking_agent.criteria_evaluator import rules as rulebook
from marking_agent.date_auditor.dates import find_dates

ROOT = Path(__file__).resolve().parents[1]
RULES = config.load_config("marking_rules")


class DateFormats(unittest.TestCase):
    def one(self, text, **kwargs):
        found = find_dates(text, **kwargs)
        self.assertEqual(len(found), 1, f"{text!r} -> {[f.raw for f in found]}")
        return found[0]

    def test_formats(self):
        expected = dt.date(2026, 3, 25)
        for text in ["25/03/2026", "25-03-2026", "25.03.2026", "25/03/26", "03/25/2026",
                     "2026-03-25", "2026/03/25", "25 March 2026", "25th Mar 2026",
                     "25th of March, 2026", "March 25, 2026", "Mar 25th 2026", "25-Mar-26"]:
            with self.subTest(text=text):
                self.assertEqual(self.one(f"Done on {text}.").date, expected)

    def test_ambiguous_follows_configured_order(self):
        british = self.one("03/04/2026")
        self.assertEqual((british.date, british.alternative), (dt.date(2026, 4, 3), dt.date(2026, 3, 4)))
        self.assertEqual(self.one("03/04/2026", numeric_order="MDY").date, dt.date(2026, 3, 4))

    def test_month_precision(self):
        found = self.one("In February 2026")
        self.assertEqual((found.precision, found.last), ("month", dt.date(2026, 2, 28)))

    def test_non_dates_are_ignored(self):
        for text in ["version 1.2.24", "IP 192.168.10.2026", "ref 31/02/2026", "ratio 10-12-14",
                     "you may 20 students", "serial 120260101123"]:
            with self.subTest(text=text):
                self.assertEqual(find_dates(text, allow_compact=False), [])


def record(name, doc="D1", sha=None):
    return {"doc_id": doc, "rel_path": name, "sha256": sha or name, "segments": [], "status": "ok"}


class Drafts(unittest.TestCase):
    def reason(self, name):
        return classify.draft_reason(record(name), RULES["drafts"])

    def test_markers(self):
        for name in ["Plan_v1.docx", "Plan v4.docx", "Plan-V10.pdf", "Cv-v1-NAME.docx..docx",
                     "Plan version 2.docx", "Plan draft.docx", "Draft2.docx",
                     "Final Task/Plan_v2.docx"]:
            with self.subTest(name=name):
                self.assertTrue(self.reason(name))

    def test_current_files_kept(self):
        for name in ["Plan.docx", "Plan_Final.docx", "Plan_v3_FINAL.docx", "IPv4 lab.docx",
                     "IPv6.pdf", "dev1 notes.txt", "Unit v11 server.docx",
                     # only the file's OWN name counts, never a folder or archive
                     "drafts/Plan.docx", "pack_v2.zip!/Plan.docx", "Plan_v1 folder/Plan.docx"]:
            with self.subTest(name=name):
                self.assertIsNone(self.reason(name))

    def test_orphan_drafts(self):
        records = [record("Plan_v1.docx", "a"), record("Plan_v2.docx", "b")]
        result = classify.classify_drafts(records, RULES)
        self.assertTrue(all(r["is_draft"] and r["orphan"] for r in result.values()))
        latest = {**RULES, "drafts": {**RULES["drafts"], "orphan_drafts": "use_latest"}}
        result = classify.classify_drafts(records, latest)
        self.assertEqual([result["a"]["is_draft"], result["b"]["is_draft"]], [True, False])

    def test_rule_can_be_switched_off(self):
        result = classify.classify_drafts([record("Plan_v1.docx")], {**RULES, "ignore_drafts": False})
        self.assertFalse(result["D1"]["is_draft"])


class MarkingRules(unittest.TestCase):
    TEXT = "I reviewed my progress every Friday with my tutor."

    def apply(self, verdict, rules=RULES, citations=None, missing=(), questions=(), comment="",
              criterion="Review progress towards the goal.", **context):
        used = [{"doc_id": "D", "rel_path": "a.txt",
                 "segments": [{"segment_id": "S1", "location": "Line 1", "section": "", "text": self.TEXT}]}]
        index = rulebook.EvidenceIndex(used, {"evidence": [{"segments": [{"segment_id": "S1"}]}]})
        answer = {"verdict": verdict, "missing_items": list(missing), "improvement_questions": list(questions),
                  "improvement_comment": comment,
                  "citations": [{"segment_id": "S1", "quote": "reviewed my progress every Friday"}]
                  if citations is None else citations}
        full = {"truncated": False, "unreadable_files": False, "provisional": False, **context}
        return rulebook.apply_rules({"id": "LO2"}, {"id": "2.1", "text": criterion}, answer, index, rules, full)

    def test_partial_and_borderline_are_met(self):
        for verdict in ("partially_met", "borderline"):
            self.assertEqual(self.apply(verdict)["decision"], "Accepted")
            strict = self.apply(verdict, rules={**RULES, "partial_as_met": False})
            self.assertEqual(strict["decision"], "Not Accepted")

    def test_invented_quote_is_never_accepted(self):
        result = self.apply("met", citations=[{"segment_id": "S1", "quote": "a sentence that is not there"}])
        self.assertEqual((result["decision"], result["needs_review"]), ("Not Accepted", True))
        self.assertEqual(len(result["unverified_citations"]), 1)

    def test_trivial_quote_does_not_count(self):
        self.assertTrue(self.apply("met", citations=[{"segment_id": "S1", "quote": "my"}])["needs_review"])

    def test_declaration_only_gap_is_waived(self):
        result = self.apply("not_met", missing=["Learner signature on the declaration", "Date signed"])
        self.assertEqual(result["decision"], "Accepted")
        self.assertEqual(result["missing_items"], [])

    def test_real_gap_stays_not_met(self):
        result = self.apply("not_met", citations=[], missing=["Signature", "No progress review"])
        self.assertEqual(result["final_status"], "Not Met")
        self.assertEqual(result["missing_items"], ["No progress review"])

    def test_declaration_criterion_is_not_waived(self):
        result = self.apply("not_met", citations=[], missing=["signature"],
                            criterion="Obtain a signed declaration.")
        self.assertEqual(result["final_status"], "Not Met")

    def test_sample_answers_are_removed(self):
        result = self.apply("not_met", citations=[], comment="For example, you could write: I met weekly.",
                            questions=["What did you change?", "Write that you met weekly.",
                                       "Could you say 'I met weekly'? For example, 'I met'?"])
        self.assertEqual(result["improvement_comment"], "")
        self.assertEqual(result["improvement_questions"], ["What did you change?"])

    def test_unreadable_files_hold_a_not_met(self):
        result = self.apply("not_met", citations=[], unreadable_files=True)
        self.assertTrue(result["needs_review"])

    def test_missing_answer_is_held(self):
        index = rulebook.EvidenceIndex([], {"evidence": []})
        result = rulebook.apply_rules({"id": "LO1"}, {"id": "1.1", "text": "X"}, None, index, RULES,
                                      {"truncated": False, "unreadable_files": False, "provisional": False})
        self.assertTrue(result["needs_review"])


class ClaudeCli(unittest.TestCase):
    """The real CLI is replaced, so no model is called."""

    DATA = {"request_hash": "h", "learner_id": "L001", "unit_code": "X/1", "criteria": [], "evidence": []}

    def judge(self, stdout, returncode=0):
        with tempfile.TemporaryDirectory() as folder:
            judge = judges.ClaudeCliJudge(Path(folder), RULES)
            completed = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")
            with mock.patch.object(judges.shutil, "which", return_value="claude"), \
                    mock.patch.object(judges.subprocess, "run", return_value=completed) as run:
                return judge.judge(dict(self.DATA), {}), run.call_args

    def test_reply_is_parsed_and_tools_are_disabled(self):
        reply = {"request_hash": "wrong", "learner_id": "x", "unit_code": "x",
                 "criteria": [{"criterion_id": "1.1", "verdict": "met", "citations": []}]}
        envelope = json.dumps({"is_error": False, "result": "```json\n" + json.dumps(reply) + "\n```"})
        (state, response, _), call = self.judge(envelope)
        self.assertEqual((state, response["request_hash"]), ("evaluated", "h"))
        command = call.args[0]
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertIn("--safe-mode", command)
        self.assertIn("--strict-mcp-config", command)
        self.assertNotIn("<DATA>", " ".join(command))  # evidence goes over stdin
        self.assertIn("<DATA>", call.kwargs["input"])

    def test_cli_failure_reports_its_reason(self):
        envelope = json.dumps({"is_error": True, "result": "Failed to authenticate"})
        (state, _, message), _ = self.judge(envelope, returncode=1)
        self.assertEqual(state, "judge_error")
        self.assertIn("Failed to authenticate", message)

    def test_invalid_reply_is_rejected(self):
        (state, response, _), _ = self.judge(json.dumps({"result": '{"criteria": "all met"}'}))
        self.assertEqual((state, response), ("judge_error", None))


class UnitSpecs(unittest.TestCase):
    def test_shipped_specs_load(self):
        # Only the samples this project ships; units/ also holds files added by its users.
        for name in ("sample_unit.yaml", "sample_unit_two.md"):
            self.assertTrue(config.load_unit_spec(ROOT / "units" / name)["learning_outcomes"], name)

    def test_markdown_never_drops_a_criterion_silently(self):
        text = "---\nunit_code: A/1\ntitle: T\n---\n## LO1: x\n- AC 1.1: one\n- AC two: unreadable\n"
        with self.assertRaises(config.ConfigError):
            config.parse_markdown_spec(text)


class Decoupling(unittest.TestCase):
    COMPONENTS = {"ingest_extract", "criteria_evaluator", "date_auditor", "patch_applier",
                  "feedback_formatter", "state_tracker"}

    def test_components_do_not_import_each_other(self):
        for component in self.COMPONENTS:
            for path in (ROOT / "marking_agent" / component).glob("*.py"):
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.ImportFrom):
                        names = [*(node.module or "").split("."), *(a.name for a in node.names)]
                    elif isinstance(node, ast.Import):
                        names = [p for a in node.names for p in a.name.split(".")]
                    else:
                        continue
                    self.assertFalse(set(names) & (self.COMPONENTS - {component}), f"{path}: {names}")


if __name__ == "__main__":
    unittest.main()
