"""A fixed assignment-to-criteria mapping: only listed criteria are judged, and a task can be reported
on its own work alone. Units and learners are made up."""
import unittest

from marking_agent.core import config
from marking_agent.criteria_evaluator import assignment_eval, assignments
from marking_agent.feedback_formatter import task_writer

UNIT = {"unit_code": "X/000/0000", "title": "Made up", "learning_outcomes": [
    {"id": "LO1", "criteria": [{"id": "1.1", "text": "One."}, {"id": "1.2", "text": "Two."},
                               {"id": "1.10", "text": "Ten."}]}]}


class OnlyListedCriteria(unittest.TestCase):
    def ids(self, criteria):
        return assignment_eval.criteria_to_judge({"criteria": criteria}, UNIT)

    def test_everything_without_a_list(self):
        self.assertEqual(self.ids(None), ["1.1", "1.2", "1.10"])

    def test_only_the_listed_ones(self):
        self.assertEqual(self.ids({"X/000/0000": ["1.10"]}), ["1.10"])  # never confused with 1.1
        self.assertEqual(self.ids({"Y/000/0000": ["1.1"]}), [])

    def test_unknown_or_malformed_lists_are_refused(self):
        entry = {"id": "T01", "title": "T", "match": ["x"]}
        with self.assertRaises(config.ConfigError):
            assignment_eval._check_listed_criteria(
                {"assignments": [{**entry, "criteria": {"X/000/0000": ["9.9"]}}]}, [UNIT])
        for bad in ([], {}, {"X/000/0000": []}, {"X/000/0000": "1.1"}):
            with self.assertRaises(config.ConfigError):
                assignments.validate_config({"group_by": "item", "assignments": [{**entry, "criteria": bad}]})


class OwnWorkOnly(unittest.TestCase):
    def marked(self, own):
        marked = task_writer.Marked.__new__(task_writer.Marked)
        marked.task_map = {"tasks": [{"code": "T1", "folder": "one"}, {"code": "T2", "folder": "two"}],
                           "own_work_only": own}
        no = {"final_status": "Not Met", "needs_review": False, "citations": []}
        yes = {"final_status": "Met", "needs_review": False, "citations": [{"file": "two.docx"}]}
        key = ("L1", "X/000/0000", "1.1")
        marked.results = {key: [no, yes]}
        marked.own = {("T1", *key): no, ("T2", *key): yes}
        return marked

    def status(self, own, code):
        return self.marked(own).result("L1", "X/000/0000", "1.1", {"code": code})["final_status"]

    def test_another_task_counts_only_without_it(self):
        self.assertEqual(self.status(False, "T1"), "Met")
        self.assertEqual(self.status(True, "T1"), "Not Met")
        self.assertEqual(self.status(True, "T2"), "Met")


if __name__ == "__main__":
    unittest.main()
