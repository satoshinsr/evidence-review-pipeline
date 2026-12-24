"""The per-task feedback layout: its sections in order, third person, what the marking noted on the
work, and only polish points that apply.
All names and files here are invented."""
import io
import unittest

from docx import Document

from marking_agent.feedback_formatter import task_feedback as tf, task_writer
from marking_agent.feedback_formatter.formatter import markdown_to_docx

TABLES = tf.Achieved("Sample Unit AC 2.3", "Insert and modify tables.",
                     "Alex inserted tables to organise information", "Tables")


def headings(text):
    return [line[3:] for line in text.split("\n") if line.startswith("## ")]


def section(text, title):
    return text.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0].strip()


class RenderTests(unittest.TestCase):
    def full(self):
        return tf.render(
            "Alex Example", "Word task - Sample letter", "Sample Award",
            previous=["First submission: asked Alex to add a heading."],
            opening="Alex submitted a sample letter.", achieved=[TABLES],
            improve=[("Still to achieve: Sample Unit AC 3.2: Print documents.",
                      ["How to achieve it: Alex needs to submit a screenshot of the print settings."])])

    def test_the_four_sections_come_in_the_required_order(self):
        self.assertEqual(headings(self.full()), ["Earlier Feedback", "Strengths",
                                                 "Next Steps", "Criteria Met"])
        self.assertTrue(self.full().rstrip().endswith("- Sample Unit AC 2.3: Insert and modify tables."))

    def test_done_well_is_worded_around_the_criteria_achieved(self):
        well = section(self.full(), "Strengths")
        self.assertIn("Alex submitted a sample letter.", well)
        self.assertIn("records 1 assessment criterion as achieved", well)
        self.assertIn("- Sample Unit AC 2.3 achieved (Tables): Alex inserted tables to organise information.", well)

    def test_every_achieved_criterion_has_a_done_well_line(self):
        other = tf.Achieved("Sample Unit AC 3.1", "Check accuracy.", note=tf.BY_ASSESSOR)
        text = tf.render("Alex Example", "Sample task", "Sample Award", achieved=[TABLES, other])
        self.assertIn("2 assessment criteria", section(text, "Strengths"))
        self.assertIn("the assessor accepted this criterion for Alex's work", text)
        self.assertIn("Check accuracy. (accepted by the assessor)", section(text, "Criteria Met"))

    def test_empty_sections_are_noted_cleanly(self):
        text = tf.render("Alex Example", "Sample task", "Sample Award")
        self.assertEqual(headings(text), list(tf.SECTIONS[1:]))
        self.assertEqual(section(text, "Strengths"), tf.NONE_ACHIEVED)
        self.assertEqual(section(text, "Next Steps"), tf.NO_POLISH)
        self.assertEqual(section(text, "Criteria Met"), tf.NONE_ACHIEVED)

    def test_with_no_earlier_feedback_the_file_starts_at_what_was_done_well(self):
        text = tf.render("Alex Example", "Sample task", "Sample Award", achieved=[TABLES])
        self.assertNotIn("Earlier Feedback", text)
        self.assertNotIn("None recorded", text)
        self.assertEqual(headings(text)[0], "Strengths")
        self.assertEqual(headings(text)[-1], "Criteria Met")
        words = [p.text for p in Document(io.BytesIO(markdown_to_docx(text))).paragraphs]
        self.assertNotIn("Earlier Feedback", words)

    def test_what_the_marking_found_comes_before_the_polish_points(self):
        text = tf.render("Alex Example", "Sample task", "Sample Award",
                         improve=["File naming: Alex could add a version label",
                                  (f"{tf.CONTENT_NOTES}:", ["Question 2 is left blank."]),
                                  (f"{tf.CRITERIA_NOTES}:", ["Sample Unit AC 1.1: Alex could explain the result."])])
        improve = section(text, "Next Steps")
        self.assertIn(f"- {tf.CONTENT_NOTES}:\n  - Question 2 is left blank.", improve)
        self.assertLess(improve.index(tf.CONTENT_NOTES), improve.index(tf.CRITERIA_NOTES))
        self.assertLess(improve.index(tf.CRITERIA_NOTES), improve.index(tf.NAMING))

    def test_improvements_are_grouped_and_only_groups_with_a_point_appear(self):
        text = tf.render("Alex Example", "Sample task", "Sample Award",
                         improve=["Accuracy and spelling: “teh” should read “the”.",
                                  "File naming: Alex could add a version label",
                                  "Still to achieve: Sample Unit AC 3.2: Print documents."])
        improve = section(text, "Next Steps")
        self.assertNotIn(tf.NO_POLISH, text)
        self.assertTrue(improve.startswith("- Still to achieve"))
        self.assertIn(f"- {tf.NAMING}:\n  - Alex could add a version label.", improve)
        self.assertIn(f"- {tf.ACCURACY}:\n  - “teh” should read “the”.", improve)
        self.assertLess(improve.index(tf.NAMING), improve.index(tf.ACCURACY))
        self.assertNotIn(tf.FORMATTING, improve)

    def test_second_person_and_unwanted_words_are_refused(self):
        for field, value in (("opening", "You submitted a letter."),
                             ("previous", ["VLE feedback asked for a heading."]),
                             ("previous", ["Earlier comment: “Thank you, your letter reads well.”"]),
                             ("improve", ["The tutor asked for a heading."]),
                             ("achieved", [tf.Achieved("Unit AC 1.1", "Do it.", "your table is neat")])):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                tf.render("Alex Example", "Sample task", "Sample Award", **{field: value})

    def test_quoted_words_from_the_work_are_kept_as_written(self):
        text = tf.render("Alex Example", "Sample task", "Sample Award",
                         improve=["Accuracy and spelling: “Thank you for you letter” should read “your”."])
        self.assertIn("“Thank you for you letter”", text)

    def test_a_comment_to_the_learner_is_restated_about_the_learner(self):
        self.assertEqual(tf.third_person("You explained your plan.", "Alex"), "Alex explained their plan.")
        self.assertEqual(tf.third_person("In your portfolio you found a job.", "Alex"),
                         "In their portfolio Alex found a job.")

    def test_the_word_copy_has_the_same_sections(self):
        document = Document(io.BytesIO(markdown_to_docx(self.full())))
        words = [p.text for p in document.paragraphs]
        self.assertEqual([w for w in words if w in tf.SECTIONS], list(tf.SECTIONS))
        self.assertTrue(any("Alex inserted tables" in w for w in words))


class ObjectYouTests(unittest.TestCase):
    def test_you_at_the_end_of_a_clause_reads_them(self):
        self.assertEqual(tf.third_person("Describe what its output tells you.", "Alex"),
                         "Describe what its output tells them.")
        self.assertEqual(tf.third_person("Alex could describe what it tells you, and the checks you made.", "Alex"),
                         "Alex could describe what it tells them, and the checks they made.")


class AssessorNoteTests(unittest.TestCase):
    def said(self, note):
        content, organisation, left = tf.assessor_point(note)
        self.assertEqual((organisation, left), ([], []), note)
        return content

    def test_a_finding_is_kept_as_the_marking_wrote_it(self):
        for note in ("Questions 5, 8 and 9 are left blank.", "The ACL applied is 'permit ip any any'.",
                     "nslookup shows a timeout, e.g. for 10.0.0.2, and 'Zone Not Loaded' appears."):
            self.assertEqual(self.said(note), note)

    def test_requests_to_the_assessor_become_advice_to_the_learner(self):
        for note, wanted in (
                ("The screens show VLAN 2 where VLAN 20 is expected; check the screenshots.",
                 "The screens show VLAN 2 where VLAN 20 is expected; {n} should check these and correct anything "
                 "that does not match."),
                ("The server shows 10.0.0.2, not .10; check them.",
                 "The server shows 10.0.0.2, not .10; {n} should check these and correct anything that does not "
                 "match."),
                ("The wording reads like web text; check originality.",
                 "The wording reads like web text; {n} should put this into their own words and reference every "
                 "source used."),
                ("An example password is shown; check that it is not one in real use.",
                 "An example password is shown; {n} should check that it is not one in real use."),
                ("The OCR of the router page does not show clearly whether DHCP is off; view the screenshot.",
                 "The screenshot of the router page does not show clearly whether DHCP is off; {n} should check "
                 "that the screenshot shows this clearly."),
                ("One address differs; verify the table.", "One address differs; {n} should check this.")):
            with self.subTest(note=note):
                self.assertEqual(self.said(note), wanted)

    def test_the_learner_is_named_instead_of_called_the_learner(self):
        self.assertEqual(self.said("No explanation in the learner's own words; the table is the learner's."),
                         "No explanation in {n}'s own words; the table is {n}'s.")

    def test_a_folder_remark_is_a_file_organisation_point(self):
        content, organisation, left = tf.assessor_point(
            "Question 14 is unanswered. The file sits in a folder called 'Unfinished'.")
        self.assertEqual((content, left), ("Question 14 is unanswered.", []))
        self.assertTrue(organisation[0].startswith("File organisation: ") and "“Unfinished”" in organisation[0])
        self.assertEqual(tf.tone_problems(organisation), [])

    def test_what_is_only_for_the_assessor_is_left_out_and_handed_back(self):
        for note in ("Cross-unit note from judge (not credited): this matches no criterion.",
                     "It should not count as evidence.",
                     "The address was changed after a failed ping, which the learner explains.",
                     "The OCR is poor on page 2.", "Maybe ask the assessor.", "You should look at this."):
            with self.subTest(note=note):
                self.assertEqual(tf.assessor_point(note), ("", [], [note]))


class NoteOwnershipTests(unittest.TestCase):
    def notes(self, files, notes):
        marked = object.__new__(task_writer.Marked)
        marked.task_map = {"tasks": [{"code": "T1", "folder": "^one/"}, {"code": "T2", "folder": "^two/"}]}
        marked.names = {"L1": "Alex Example"}
        marked.matrix = {"ignored_files": [], "assignments": [{"submissions": [{
            "learner_id": "L1", "files": files, "results": [{"assessor_notes": notes}, {"assessor_notes": notes}]}]}]}
        return marked._assessor_notes()

    def test_notes_go_once_to_the_task_the_assignment_holds(self):
        self.assertEqual(self.notes(["one/a.docx", "other/b.txt"], ["Blank."]), {("L1", "T1"): ["Blank."]})

    def test_an_assignment_of_several_tasks_gives_a_note_only_to_the_task_whose_file_it_names(self):
        self.assertEqual(self.notes(["one/a.docx", "two/b.docx"], ["Blank.", "b.docx is unfinished."]),
                         {("L1", "T1"): [], ("L1", "T2"): ["b.docx is unfinished."]})


class NamePointTests(unittest.TestCase):
    def points(self, *files, **options):
        return "\n".join(tf.name_points(files, "Alex", ["alex", "example"], **options))

    def test_a_tidy_name_gets_no_remark(self):
        self.assertEqual(self.points("Alex_Example_Letter_v1.docx", "Alex letter final.pdf"), "")
        self.assertEqual(self.points("Alex letter v1.docx", "Alex letter v2.docx"), "")

    def test_each_problem_is_named_when_it_is_there(self):
        self.assertIn("copy labels", self.points("Alex letter (2).docx"))
        self.assertIn("repeated", self.points("Alex letter.docx.docx"))
        self.assertIn("automatic names", self.points("Screenshot 2030-01-02 101010.png"))
        self.assertIn("add their name", self.points("Letter.docx"))
        self.assertIn("“Unformatted”", self.points("Alex_Unformatted_letter.docx"))
        self.assertIn("extra spaces", self.points("Alex letter .docx"))
        self.assertIn("versions of the same work", self.points("Alex letter.docx", "Alex letter v2.docx"))

    def test_the_owner_name_is_not_asked_for_when_the_task_does_not_need_it(self):
        self.assertEqual(self.points("Letter.docx", expect_owner=False), "")

    def test_what_it_says_is_in_the_required_tone(self):
        lines = tf.name_points(["Unformatted (1) .docx", "Screenshot 2030-01-02 101010.png"], "Alex", ["alex"])
        self.assertEqual(tf.tone_problems(lines), [])


if __name__ == "__main__":
    unittest.main()
