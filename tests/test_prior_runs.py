"""Earlier runs of the same learners: which files are unchanged, added or modified, copying the judgement of
unchanged work, forcing a new judgement, and work on hold.
Every learner, unit and file is made up, and every run lives in a temporary folder."""
import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from marking_agent.core import config, fsutil, runs
from marking_agent.criteria_evaluator import judges, prior_runs

from .test_selection import PLAN_TEXT, QUALIFICATION, TEAM_TEXT, UNITS, cli, judged, make_submissions, write_unit


def tree(folder) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


def requests_of(run) -> list:
    return sorted(Path(run.path / "judge" / "requests").rglob("*.request.md"))


def response_for(request: Path) -> Path:
    return request.parents[2] / "responses" / request.parent.name / request.name.replace(".request.md", ".response.json")


def answer_missing(run, only=None) -> int:
    """The stand-in judge answers only requests that have no response file yet (and, if `only` is given,
    only those of these learner ids)."""
    done = 0
    for request in requests_of(run):
        target = response_for(request)
        if only and prior_runs.read_request(request)["learner_id"] not in only:
            continue
        if not target.exists():
            fsutil.write_json(target, judged(request)[1])
            done += 1
    return done


class Setup(unittest.TestCase):
    """A marked first run of two learners, then a second submission folder where one learner is new (and
    sorts first, so every learner number moves), one has changed a file and one has changed nothing."""

    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp(prefix="prior-test-"))
        cls.units = cls.shared / "units"
        cls.units.mkdir()
        for code, (title, criteria) in UNITS.items():
            write_unit(cls.units / f"{title}.yaml", code, title, criteria, QUALIFICATION)
        cls.v1, cls.v2 = cls.shared / "v1", cls.shared / "v2"
        make_submissions(cls.v1)
        make_submissions(cls.v2)
        newcomer = cls.v2 / "aaron_newcomer"
        newcomer.mkdir()
        (newcomer / "1 Plan Aaron Newcomer.txt").write_text(PLAN_TEXT + " (aaron's own words)\n", encoding="utf-8")
        (newcomer / "2 Teamwork Aaron Newcomer final.txt").write_text(TEAM_TEXT + " (aaron's team)\n", encoding="utf-8")
        (cls.v2 / "jordan_example" / "2 Teamwork Jordan Example final.txt").write_text(
            TEAM_TEXT + " (j) and I now review it every week.\n", encoding="utf-8")
        people = {"alex_sample": "Alex Sample", "jordan_example": "Jordan Example"}
        for name, folders in (("one", people), ("two", {"aaron_newcomer": "Aaron Newcomer", **people})):
            (cls.shared / f"roster_{name}.yaml").write_text(yaml.safe_dump({"learners": [
                {"folder": f, "display_name": n} for f, n in folders.items()]}), encoding="utf-8")
        cls.runs = cls.shared / "runs"
        code, output = cli("run", "--submissions", cls.v1, "--qualification", QUALIFICATION, "--units-dir", cls.units,
                           "--learners", cls.shared / "roster_one.yaml", "--skip-date-audit", "--runs-dir", cls.runs)
        assert code == 3, output
        cls.first = next(cls.runs.iterdir())
        for request in sorted((cls.first / "judge" / "requests").rglob("*.request.md")):
            fsutil.write_json(response_for(request), judged(request)[1])
        code, output = cli("resume", "--run", cls.first)
        assert code == 5, output

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(fsutil.lp(cls.shared), ignore_errors=True)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="prior-copy-"))
        self.addCleanup(shutil.rmtree, fsutil.lp(self.dir), True)
        self.runs = self.dir / "runs"
        shutil.copytree(self.shared / "runs", self.runs)
        self.first = self.runs / self.shared_first_name()
        self.earlier = tree(self.first)

    @classmethod
    def shared_first_name(cls):
        return cls.first.name

    def new_run(self, *extra, source=None, roster="two"):
        before = set(self.runs.iterdir())
        code, output = cli("run", "--submissions", source or self.v2, "--qualification", QUALIFICATION,
                           "--units-dir", self.units, "--learners", self.shared / f"roster_{roster}.yaml",
                           "--skip-date-audit", "--runs-dir", self.runs, *extra)
        (created,) = set(self.runs.iterdir()) - before
        return code, output, runs.Run(created)

    def copied(self, run) -> dict:
        return prior_runs.ledger(run)

    def waiting(self, run) -> list:
        return [r for r in requests_of(run) if not response_for(r).exists()]

    def assertEarlierUntouched(self):
        self.assertEqual(tree(self.first), self.earlier, "the earlier run must never change")


class FileComparison(Setup):
    def test_each_learner_is_compared_with_the_same_name_in_the_earlier_run(self):
        code, output, run = self.new_run("--prior-work", "run-only")
        self.assertEqual(code, 3, output)
        found = {l["name"]: l for l in prior_runs.compare(run)["learners"]}
        alex, jordan, aaron = found["Alex Sample"], found["Jordan Example"], found["Aaron Newcomer"]
        self.assertEqual((alex["status"], alex["compared_with"], alex["counts"]["unchanged"]),
                         ("unchanged", self.first.name, 2))
        self.assertEqual((jordan["status"], jordan["counts"]["unchanged"], jordan["counts"]["modified"]),
                         ("changed", 1, 1))
        self.assertEqual((aaron["status"], aaron["compared_with"], aaron["counts"]["added"]), ("new", "", 2))
        self.assertNotEqual(alex["learner_id"], "L001")  # the numbers moved, so the names did the matching
        self.assertEarlierUntouched()

    def test_a_modified_file_shows_its_old_and_new_hash(self):
        _, _, run = self.new_run("--prior-work", "run-only")
        jordan = next(l for l in prior_runs.compare(run)["learners"] if l["name"] == "Jordan Example")
        changed = next(f for f in jordan["files"] if f["status"] == "modified")
        path = self.v2 / "jordan_example" / changed["file"]
        old = self.v1 / "jordan_example" / changed["file"]
        self.assertEqual(changed["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(changed["previous_sha256"], hashlib.sha256(old.read_bytes()).hexdigest())
        self.assertNotEqual((changed["size"], changed["sha256"]), (changed["previous_size"], changed["previous_sha256"]))
        unchanged = next(f for f in jordan["files"] if f["status"] == "unchanged")
        self.assertEqual(unchanged["sha256"], hashlib.sha256((self.v2 / "jordan_example" / unchanged["file"])
                                                            .read_bytes()).hexdigest())

    def test_a_report_is_written_inside_the_run_and_printed(self):
        _, output, run = self.new_run()
        self.assertIn("Compared with earlier runs:", output)
        self.assertIn("unchanged since " + self.first.name, output)
        self.assertIn("new: no earlier run holds this learner", output)
        report = fsutil.read_json(run / "audits" / "prior_run_comparison.json")
        self.assertEqual({l["name"]: l["status"] for l in report["learners"]},
                         {"Alex Sample": "unchanged", "Jordan Example": "changed", "Aaron Newcomer": "new"})
        self.assertIn("Compared with", fsutil.read_text(run / "audits" / "prior_run_comparison.md"))
        self.assertEarlierUntouched()

    def test_the_comparison_rows(self):
        now = {"a.txt": {"size": 1, "sha256": "aa"}, "b.txt": {"size": 2, "sha256": "bb"},
               "new name.txt": {"size": 3, "sha256": "cc"}, "u.txt": {"size": 4, "sha256": None},
               "added.txt": {"size": 5, "sha256": "ee"}}
        before = {"a.txt": {"size": 1, "sha256": "aa"}, "b.txt": {"size": 2, "sha256": "b0"},
                  "old name.txt": {"size": 3, "sha256": "cc"}, "u.txt": {"size": 4, "sha256": "dd"},
                  "gone.txt": {"size": 6, "sha256": "ff"}}
        rows = {r["file"]: r for r in prior_runs.compare_files(now, before)}
        self.assertEqual({k: r["status"] for k, r in rows.items()},
                         {"a.txt": "unchanged", "b.txt": "modified", "new name.txt": "added", "u.txt": "unverified",
                          "added.txt": "added", "old name.txt": "removed", "gone.txt": "removed"})
        self.assertIn("same content as 'old name.txt'", rows["new name.txt"]["note"])
        same_size = prior_runs.compare_files({"x": {"size": 9, "sha256": "aa"}}, {"x": {"size": 8, "sha256": "aa"}})
        self.assertEqual(same_size[0]["status"], "modified")  # the size is compared as well as the hash

    def test_only_the_named_earlier_run_is_used(self):
        _, _, run = self.new_run("--prior-work", "run-only", "--prior-run", "20200101-000000_nothing")
        self.assertEqual({l["status"] for l in prior_runs.compare(run, only=["20200101-000000_nothing"])["learners"]},
                         {"new"})
        named = prior_runs.compare(run, only=[self.first.name])
        self.assertEqual(named["earlier_runs"], [self.first.name])
        self.assertEqual(prior_runs.saved(run)["only"], ["20200101-000000_nothing"])

    def test_a_learner_in_two_earlier_runs_is_compared_with_the_newest(self):
        _, _, middle = self.new_run("--prior-work", "run-only")
        _, _, last = self.new_run("--prior-work", "run-only")
        alex = next(l for l in prior_runs.compare(last)["learners"] if l["name"] == "Alex Sample")
        self.assertEqual((alex["compared_with"], alex["also_in"]), (middle.path.name, [self.first.name]))


class CopyingJudgements(Setup):
    def test_unchanged_work_is_copied_and_the_rest_waits(self):
        code, output, run = self.new_run()
        self.assertEqual(code, 3, output)
        self.assertEqual(len(self.copied(run)), 6)  # Alex 2 assignments x 2 units; Jordan's unchanged plan x 2 units
        self.assertEqual(len(self.waiting(run)), 6)  # Jordan's changed teamwork x 2; Aaron 2 x 2
        self.assertIn("6 judgement(s) copied from earlier runs", output)
        judge, checked = judges.Judge(run, {}), 0
        for request in requests_of(run):
            if not response_for(request).exists():
                continue
            data = prior_runs.read_request(request)
            response, problem = judge.cached(data)  # the same check that accepts any response
            self.assertEqual((problem, response is None), ("", False), request.name)
            self.assertIn(data["learner_id"], ("L002-A01", "L002-A02", "L003-A01"))  # Alex; Jordan's plan
            segments = {s["segment_id"]: s["text"] for f in data["evidence"] for s in f["segments"]}
            for entry in response["criteria"]:
                for cite in entry["citations"]:
                    self.assertIn(cite["segment_id"], segments)  # remapped to this run's numbering
                    self.assertIn(cite["quote"], segments[cite["segment_id"]])
            self.assertEqual(response["learner_id"], data["learner_id"])
            checked += 1
        self.assertEqual(checked, 6)
        self.assertEarlierUntouched()

    def test_a_copied_judgement_says_the_same_as_the_original(self):
        _, _, run = self.new_run()
        for label, info in self.copied(run).items():
            mine = run / "judge" / "responses" / label
            theirs = self.first / "judge" / "responses" / info["from_response"]
            a, b = fsutil.read_json(mine), fsutil.read_json(theirs)
            self.assertEqual(info["from_run"], self.first.name)
            self.assertEqual([(c["criterion_id"], c["verdict"]) for c in a["criteria"]],
                             [(c["criterion_id"], c["verdict"]) for c in b["criteria"]])
            self.assertNotEqual(a["learner_id"], b["learner_id"])  # numbered again for this run

    def test_a_copy_is_made_for_the_judge_only_when_everything_judged_is_identical(self):
        _, _, run = self.new_run()
        who = {prior_runs.read_request(r)["learner_id"] for r in requests_of(run) if not response_for(r).exists()}
        self.assertEqual({w.split("-")[0] for w in who}, {"L001", "L003"})  # Aaron (new) and Jordan (changed)
        self.assertIn("L003-A02", who)
        self.assertNotIn("L003-A01", who)
        self.assertNotIn("L002-A01", who)

    def test_the_rest_can_then_be_answered_and_marking_goes_on(self):
        code, output, run = self.new_run()
        self.assertEqual(answer_missing(run), 6)
        code, output = cli("resume", "--run", run.path)
        self.assertEqual(code, 5, output)  # criteria are chosen next: nothing is waiting for a judgement
        self.assertEqual(len(self.copied(run)), 6)

    def test_run_only_copies_nothing_and_the_run_remembers_that(self):
        code, output, run = self.new_run("--prior-work", "run-only")
        self.assertEqual((code, len(self.waiting(run)), self.copied(run)), (3, 12, {}), output)
        self.assertEqual(prior_runs.saved(run)["handling"], "run-only")
        code, output = cli("resume", "--run", run.path)  # no flag: the run's own choice stays
        self.assertEqual((code, len(self.waiting(run)), self.copied(run)), (3, 12, {}), output)
        self.assertEqual(prior_runs.choice_for(run)[0], "run-only")

    def test_reuse_can_be_chosen_when_resuming_the_same_run(self):
        _, _, run = self.new_run("--prior-work", "run-only")
        code, output = cli("resume", "--run", run.path, "--prior-work", "reuse")
        self.assertEqual((code, len(self.waiting(run)), len(self.copied(run))), (3, 6, 6), output)
        self.assertEqual(prior_runs.saved(run)["handling"], "reuse")
        self.assertEarlierUntouched()

    def test_an_existing_response_is_never_overwritten(self):
        _, _, run = self.new_run("--prior-work", "run-only")
        target = next(response_for(r) for r in requests_of(run)
                      if prior_runs.read_request(r)["learner_id"].startswith("L002-A01"))
        fsutil.write_text(target, '{"mine": "an assessor wrote this"}')
        before = target.read_bytes()
        cli("resume", "--run", run.path, "--prior-work", "reuse")
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(len(self.copied(run)), 5)
        self.assertNotIn(f"{target.parent.name}/{target.name}", self.copied(run))

    def test_a_valid_answer_already_given_here_is_left_alone(self):
        _, _, run = self.new_run("--prior-work", "run-only")
        request = next(r for r in requests_of(run) if prior_runs.read_request(r)["learner_id"] == "L002-A01")
        answered = judged(request)[1]
        fsutil.write_json(response_for(request), answered)
        before = response_for(request).read_bytes()
        cli("resume", "--run", run.path, "--prior-work", "reuse")
        self.assertEqual(response_for(request).read_bytes(), before)
        self.assertNotIn(f"{response_for(request).parent.name}/{response_for(request).name}", self.copied(run))

    def test_different_instructions_stop_a_copy(self):
        _, _, run = self.new_run("--prior-work", "run-only")
        rules = config.load_config("marking_rules")
        rules["ignore_declarations"] = not rules.get("ignore_declarations")
        other = self.dir / "rules.yaml"
        other.write_text(yaml.safe_dump(rules), encoding="utf-8")
        code, output = cli("resume", "--run", run.path, "--prior-work", "reuse", "--marking-rules", other)
        self.assertEqual((code, self.copied(run)), (3, {}), output)

    def test_an_answer_that_does_not_fit_its_request_is_not_copied(self):
        for request in requests_of(runs.Run(self.first)):
            if prior_runs.read_request(request)["learner_id"].startswith("L001-A01"):
                target = response_for(request)
                answer = fsutil.read_json(target)
                answer["request_hash"] = "0" * 24
                fsutil.write_json(target, answer)
        _, _, run = self.new_run()
        self.assertEqual(len(self.copied(run)), 4)  # Alex's plan answers are gone; the other four stand
        self.assertEqual(len(self.waiting(run)), 8)

    def test_the_keyword_triage_takes_nothing(self):
        _, _, run = self.new_run("--provider", "keyword")
        self.assertEqual(self.copied(run), {})
        self.assertFalse(fsutil.exists(run / "judge" / "reused.json"))


class ForcingANewJudgement(Setup):
    def test_copies_are_set_aside_not_deleted_and_the_rest_is_kept(self):
        _, _, run = self.new_run()
        answer_missing(run)
        copies = {label: (run / "judge" / "responses" / label).read_bytes() for label in self.copied(run)}
        own = {r: response_for(r).read_bytes() for r in self.waiting_before(run, copies)}
        code, output = cli("resume", "--run", run.path, "--prior-work", "fresh")
        self.assertEqual(code, 3, output)
        self.assertIn("Forced re-evaluation: 6 judgement(s)", output)
        (stamp,) = [p for p in (run / "judge" / "superseded").iterdir()]
        for label, content in copies.items():
            self.assertEqual((stamp / label).read_bytes(), content)  # kept
            self.assertFalse((run / "judge" / "responses" / label).exists())  # and waiting to be judged again
        self.assertEqual(len(own), 6)
        for request, content in own.items():
            self.assertEqual(response_for(request).read_bytes(), content)  # this run's own answers stay
        self.assertEqual((self.copied(run), prior_runs.saved(run)["handling"]), ({}, "run-only"))
        code, output = cli("resume", "--run", run.path)  # now it stays with this run
        self.assertEqual((code, self.copied(run)), (3, {}), output)
        self.assertEqual(len(self.waiting(run)), 6)
        self.assertEarlierUntouched()

    def waiting_before(self, run, copies):
        return [r for r in requests_of(run) if f"{response_for(r).parent.name}/{response_for(r).name}" not in copies]

    def test_a_judgement_identical_to_earlier_work_is_set_aside_even_if_it_was_not_recorded_as_copied(self):
        _, _, run = self.new_run()
        (run / "judge" / "reused.json").unlink()  # for instance, carried over by hand
        code, output = cli("resume", "--run", run.path, "--prior-work", "fresh")
        self.assertIn("Forced re-evaluation: 6 judgement(s)", output)
        self.assertEqual(len(self.waiting(run)), 12)

    def test_a_judgement_with_no_earlier_equivalent_is_never_set_aside(self):
        _, _, run = self.new_run("--prior-work", "run-only")
        answer_missing(run, only={"L001-A01", "L001-A02", "L003-A02"})  # Aaron (new) and Jordan's changed teamwork
        mine = tree(run.path / "judge" / "responses")
        code, output = cli("resume", "--run", run.path, "--prior-work", "fresh")
        self.assertIn("Forced re-evaluation: 0 judgement(s)", output)
        self.assertFalse((run / "judge" / "superseded").exists())
        self.assertEqual(tree(run.path / "judge" / "responses"), mine)


class OnHold(Setup):
    def held(self, name):
        folder = self.runs / name
        shutil.copytree(self.first, folder)
        fsutil.write_text(folder / "run.json", "{ this would not parse")  # opening it would show
        return folder

    def test_a_held_run_is_never_opened(self):
        self.held("20250101-000000_on-hold-award")
        self.held("20250102-000000_on-hold-copy")
        _, output, run = self.new_run()
        found = prior_runs.earlier_runs(run)
        self.assertEqual(found["unreadable"], [])
        self.assertEqual(sorted(found["held"]), ["20250101-000000_on-hold-award", "20250102-000000_on-hold-copy"])
        with mock.patch.object(fsutil, "read_json", wraps=fsutil.read_json) as read:
            prior_runs.earlier_runs(run)
        opened = [str(c.args[0]) for c in read.call_args_list]
        self.assertFalse([p for p in opened if "on-hold" in p], opened)

    def test_a_run_whose_learner_folder_is_on_hold_is_dropped_after_run_json(self):
        folder = self.runs / "20250103-000000_other"
        shutil.copytree(self.first, folder)
        meta = fsutil.read_json(folder / "run.json")
        meta["input_root"] = "D:/submissions/ON HOLD"
        fsutil.write_json(folder / "run.json", meta)
        fsutil.write_text(folder / "input_manifest.json", "{ this would not parse")
        shutil.rmtree(self.first)
        _, output, run = self.new_run()
        found = prior_runs.earlier_runs(run)
        self.assertEqual((found["held"], found["unreadable"], found["runs"]), (["20250103-000000_other"], [], []))
        self.assertEqual(self.copied(run), {})
        self.assertEqual({l["status"] for l in prior_runs.compare(run)["learners"]}, {"new"})

    def test_nothing_is_copied_from_a_held_run(self):
        shutil.copytree(self.first, self.runs / "20250101-000000_on-hold-award")
        shutil.rmtree(self.first)
        _, output, run = self.new_run()
        self.assertEqual((self.copied(run), len(self.waiting(run))), ({}, 12), output)

    def test_a_held_run_is_not_compared_or_given_earlier_work(self):
        code, output, run = self.new_run("--label", "on-hold-test")
        self.assertTrue(prior_runs.on_hold(run))
        self.assertEqual((self.copied(run), len(self.waiting(run))), ({}, 12), output)
        self.assertIn("on hold", output)
        self.assertFalse(fsutil.exists(run / "audits" / "prior_run_comparison.json"))
        with self.assertRaises(config.ConfigError):
            prior_runs.compare(run)
        code, output = cli("resume", "--run", run.path, "--prior-work", "fresh")
        self.assertEqual(code, 2, output)
        self.assertIn("on hold", output)


if __name__ == "__main__":
    unittest.main()
