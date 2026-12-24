"""The 'Actions required' sheet and the optional scope sentence. Made-up data only."""
import tempfile
import unittest
from pathlib import Path

import openpyxl

from marking_agent.core import config, tracker
from marking_agent.core.tracker_book import (ACTION_COLUMNS, ACTIONS, MISSING, MISSING_COLUMNS, TRACKER, Book,
                                             TrackerError)


def row(name, ac):
    return {"learner name": name, "unit name": "Made-up unit", "missing AC": ac,
            "required action/resubmission": "=1+1 submit the made-up task"}


class ActionsSheet(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "tracker.xlsx"
        book = Book(self.path)
        book[TRACKER].add({"Learner": "Pat Sample", "Assignment": "Made up"})
        book.save()

    def read(self):
        book = openpyxl.load_workbook(self.path)
        self.addCleanup(book.close)
        return book, [[c for c in r] for r in book[ACTIONS].iter_rows(values_only=True)]

    def test_exact_headers_rows_replaced_not_appended_and_text_stays_text(self):
        tracker.write_actions(self.path, [row("Pat Sample", "AC 1.1"), row("Sam Example", "AC 1.2")])
        tracker.write_actions(self.path, [row("Pat Sample", "AC 2.1")])
        book, rows = self.read()
        self.assertEqual(rows[0], ["learner name", "unit name", "missing AC", "required action/resubmission"])
        self.assertEqual(rows[0], ACTION_COLUMNS)
        self.assertEqual([r[2] for r in rows[1:]], ["AC 2.1"])
        self.assertEqual(book[ACTIONS].cell(2, 4).data_type, "s")  # never a formula
        self.assertEqual(book[TRACKER].cell(2, 1).value, "Pat Sample")

    def test_a_later_tracker_save_keeps_the_sheet(self):
        tracker.write_actions(self.path, [row("Pat Sample", "AC 1.1")])
        book = Book(self.path)
        book[TRACKER].add({"Learner": "Sam Example", "Assignment": "Made up"})
        book.save()
        self.assertEqual(self.read()[1][1][2], "AC 1.1")

    def test_missing_assignments_sheet_sits_beside_it_and_is_replaced(self):
        tracker.write_actions(self.path, [row("Pat Sample", "AC 1.1")])
        one = {"learner name": "Pat Sample", "number missing": "2", "missing assignments": "One\nTwo", "note": ""}
        tracker.write_missing(self.path, [one])
        tracker.write_missing(self.path, [{**one, "missing assignments": "None", "number missing": "0"}])
        book, actions = self.read()
        rows = [list(r) for r in book[MISSING].iter_rows(values_only=True)]
        self.assertEqual(rows[0], MISSING_COLUMNS)
        self.assertEqual([r[2] for r in rows[1:]], ["None"])
        self.assertEqual(actions[1][2], "AC 1.1")

    def test_a_missing_workbook_is_refused(self):
        with self.assertRaises(TrackerError):
            tracker.write_actions(self.path.with_name("none.xlsx"), [])


class ScopeSentence(unittest.TestCase):
    def test_default_wording_keeps_it(self):
        self.assertIn("not a decision on a whole unit", config.load_config("feedback_rules")["wording"]["scope_note"])


if __name__ == "__main__":
    unittest.main()
