"""python -m marking_agent.criteria_evaluator --run <run folder> --unit <spec> [options]"""
import argparse
import sys

from ..core import cli, config, runs, tracker
from ..core.paths import UNITS_DIR


def add_arguments(parser, standalone=True):
    if standalone:
        parser.add_argument("--run", required=True, help="run folder created by ingest_extract")
    parser.add_argument("--unit", action="append", help="unit spec (.yaml/.json/.md); repeat for several units")
    parser.add_argument("--marking-rules", help="rules file overriding config/marking_rules.yaml")
    parser.add_argument("--provider", choices=["handoff", "claude_cli", "keyword"], help="judge provider")
    parser.add_argument("--criteria", help="explicit subset only, e.g. 1.1,2.3 or UNIT/CODE:1.1")
    parser.add_argument("--overrides", help="assessor decisions file")
    parser.add_argument("--learner-id", action="append", help="re-evaluate only these learners")
    parser.add_argument("--qualification",
                        help="check ALL units of this qualification, per assignment (not with --unit)")
    parser.add_argument("--units-dir", help="folder of unit specs searched by --qualification (default: ./units)")
    parser.add_argument("--assignments", help="assignment grouping file overriding config/assignments.yaml")
    parser.add_argument("--prior-work", choices=["reuse", "run-only", "fresh"],
                        help="judgements of unchanged work from earlier runs: reuse them, keep to this run only, "
                             "or fresh = set aside the copies this run holds so they are judged again "
                             "(default: as this run already does, else config/prior_runs.yaml)")
    parser.add_argument("--prior-run", action="append",
                        help="compare with and copy from only this earlier run folder name; repeatable")


def _qualification(args, run):
    from .assignment_eval import run_assignment_evaluation
    from .qualification import discover
    name = args.qualification or run.meta.get("qualification")
    units_dir = args.units_dir or run.meta.get("units_dir") or str(UNITS_DIR)
    clash = [flag for flag, value in (("--unit", args.unit), ("--criteria", args.criteria),
                                      ("--learner-id", args.learner_id)) if value]
    if clash:
        raise config.ConfigError(f"{', '.join(clash)} cannot be combined with --qualification: every unit, "
                                 "criterion, learner and assignment is always marked. Criteria for the "
                                 "feedback are chosen afterwards.")
    return run_assignment_evaluation(run, name, units_dir, discover(units_dir, name), args.marking_rules,
                                     args.provider, args.assignments, args.overrides, args.prior_work,
                                     args.prior_run)


def execute(args, run) -> int:
    if args.qualification or run.meta.get("mode") == "qualification":
        outcome = _qualification(args, run)
    else:
        if args.units_dir or args.assignments:
            raise config.ConfigError("--units-dir and --assignments only apply with --qualification")
        from .evaluator import run_evaluation
        subset = [c.strip() for c in args.criteria.split(",") if c.strip()] if args.criteria else None
        outcome = run_evaluation(run, args.unit, args.marking_rules, args.provider, subset,
                                 args.overrides, args.learner_id, args.prior_work, args.prior_run)
    tracker.safe_sync(run)
    print("Evaluation: " + ", ".join(f"{v} {k}" for k, v in outcome["tally"].items() if v))
    if outcome["pending"]:
        print("Still needed:")
        for line in outcome["pending"]:
            print("  - " + line)
    if outcome["tally"]["judge_error"]:
        return cli.ERROR
    return cli.PENDING if outcome["tally"]["awaiting_judgement"] else cli.OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="criteria_evaluator", description=__doc__)
    add_arguments(parser)

    def action():
        args = parser.parse_args(argv)
        return execute(args, runs.Run(args.run))

    return cli.guard(action)


if __name__ == "__main__":
    sys.exit(main())
