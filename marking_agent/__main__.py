"""Lightweight orchestrator.

  python -m marking_agent run    --submissions DIR --qualification NAME --date-rules FILE
  python -m marking_agent feedback_formatter select --run RUN_DIR      (choose criteria per assignment)
  python -m marking_agent run    --submissions DIR --unit SPEC [--unit SPEC] ...   (named units only)
  python -m marking_agent resume --run RUN_DIR
  python -m marking_agent check-unit SPEC
  python -m marking_agent <stage> --help
      stages: ingest_extract, criteria_evaluator, date_auditor, patch_applier, feedback_formatter
  python -m marking_agent state_tracker sync --run RUN_DIR    (Excel tracker; normally automatic)

patch_applier changes files, so `run` and `resume` never call it.
Exit codes: 0 ok, 1 error, 2 bad input/config, 3 awaiting judgements, 4 approval required,
5 awaiting your choice of criteria per assignment.
"""
from __future__ import annotations

import argparse
import importlib
import sys

from .core import cli, config, runs
from .core.paths import UNITS_DIR

STAGES = ["ingest_extract", "criteria_evaluator", "date_auditor", "patch_applier", "feedback_formatter",
          "state_tracker"]


def _stage(name):
    return importlib.import_module(f"{__package__}.{name}.__main__")


def _finish(run, args) -> int:
    """evaluate -> audit -> feedback. Shared by run and resume."""
    print("\n[2/4] criteria_evaluator")
    code = _stage("criteria_evaluator").execute(args, run)
    print("\n[3/4] date_auditor")
    if run.meta.get("skip_date_audit"):
        print("Skipped on request (--skip-date-audit).")
    else:
        _stage("date_auditor").execute(args, run)
    if code == cli.PENDING:
        print("\nPaused before feedback: judgements are outstanding.\n"
              f"Complete the response files listed above (request packets: {run / 'judge' / 'requests'}), then:\n"
              f"  python -m marking_agent resume --run \"{run.path}\"")
        return code
    if code != cli.OK and run.meta.get("mode") == "qualification":
        print("\nStopped before the criteria summary: marking is not complete for every unit.")
        return code
    print("\n[4/4] feedback_formatter")
    written = _stage("feedback_formatter").execute(args, run)
    return code if code != cli.OK else written


def _preflight(args):
    """Fail on bad configuration before slow extraction and OCR start."""
    if args.qualification:
        _stage("criteria_evaluator")
        from .criteria_evaluator.qualification import discover
        discover(args.units_dir or UNITS_DIR, args.qualification)
        units = []
    else:
        units = [config.load_unit_spec(p) for p in args.unit]
    rules = config.load_config("marking_rules", args.marking_rules)
    config.load_config("feedback_rules", args.feedback_rules)
    if args.task_map:
        if not args.qualification:
            raise config.ConfigError("--task-map only applies to --qualification runs")
        from .feedback_formatter.task_writer import load_task_map
        load_task_map(args.task_map)
    if args.criteria:
        from .criteria_evaluator.evaluator import select_criteria
        select_criteria(units, [c.strip() for c in args.criteria.split(",") if c.strip()])
    if not args.skip_date_audit:
        from .date_auditor.auditor import Auditor
        dates = config.load_config("date_rules", args.date_rules)
        if args.date_from:
            dates["allowed_window"]["start"] = args.date_from
        if args.date_to:
            dates["allowed_window"]["end"] = args.date_to
        Auditor(dates, rules)


def command_run(argv) -> int:
    parser = argparse.ArgumentParser(prog="marking_agent run")
    _stage("ingest_extract").add_arguments(parser)
    _stage("criteria_evaluator").add_arguments(parser, standalone=False)
    _stage("date_auditor").add_arguments(parser, standalone=False)
    _stage("feedback_formatter").add_arguments(parser, standalone=False)
    parser.add_argument("--skip-date-audit", action="store_true")
    args = parser.parse_args(argv)

    def action():
        if bool(args.unit) == bool(args.qualification):
            raise config.ConfigError("Give either --qualification (checks all its units; the normal way) "
                                     "or --unit (only the named units).")
        if args.qualification and args.criteria:
            raise config.ConfigError("--criteria cannot be used with --qualification: criteria are chosen "
                                     "per assignment after marking.")
        if args.unit and (args.units_dir or args.assignments):
            raise config.ConfigError("--units-dir and --assignments only apply with --qualification")
        _preflight(args)
        print("[1/4] ingest_extract")
        run = _stage("ingest_extract").execute(args)
        run.update_meta(skip_date_audit=args.skip_date_audit)
        _stage("feedback_formatter").save_task_settings(run, args.task_map)  # a pause must not lose it
        if args.feedback_rules or args.format:
            # Saved at once: the run may pause long before any feedback is written.
            feedback = config.load_config("feedback_rules", args.feedback_rules)
            if args.format:
                feedback["format"] = args.format
            run.save_snapshot("feedback_rules", feedback)
        if args.unit:
            print("\nNOTE: --unit marks only the named units. It does not check the whole qualification "
                  "or ask you to choose criteria per assignment (use --qualification for that).")
        return _finish(run, args)

    return cli.guard(action)


def command_resume(argv) -> int:
    parser = argparse.ArgumentParser(prog="marking_agent resume")
    parser.add_argument("--run", required=True)
    _stage("criteria_evaluator").add_arguments(parser, standalone=False)
    _stage("date_auditor").add_arguments(parser, standalone=False)
    _stage("feedback_formatter").add_arguments(parser, standalone=False)
    args = parser.parse_args(argv)

    def action():
        run = runs.Run(args.run)
        if not args.criteria and run.meta.get("criteria_subset"):
            args.criteria = ",".join(run.meta["criteria_subset"])
        return _finish(run, args)

    return cli.guard(action)


def command_check_unit(argv) -> int:
    parser = argparse.ArgumentParser(prog="marking_agent check-unit")
    parser.add_argument("spec")
    args = parser.parse_args(argv)

    def action():
        unit = config.load_unit_spec(args.spec)
        print(f"{unit['unit_code']} - {unit['title']}")
        for outcome in unit["learning_outcomes"]:
            print(f"  {outcome['id']} {outcome.get('title', '')}")
            for criterion in outcome["criteria"]:
                print(f"    AC {criterion['id']}: {criterion['text']}")
        print(f"{sum(1 for _ in config.iter_criteria(unit))} criteria. "
              "Check this list against the awarding body's specification.")
        return cli.OK

    return cli.guard(action)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = {"run": command_run, "resume": command_resume, "check-unit": command_check_unit}
    if argv and argv[0] in commands:
        return commands[argv[0]](argv[1:])
    if argv and argv[0] in STAGES:
        return _stage(argv[0]).main(argv[1:])
    print(__doc__)
    return cli.OK if argv[:1] in (["-h"], ["--help"], []) else cli.USAGE


if __name__ == "__main__":
    sys.exit(main())
