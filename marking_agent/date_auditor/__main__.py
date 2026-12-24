"""python -m marking_agent.date_auditor --run <run folder> [options]"""
import argparse
import sys

from ..core import cli, runs


def add_arguments(parser, standalone=True):
    if standalone:
        parser.add_argument("--run", required=True, help="run folder created by ingest_extract")
        parser.add_argument("--unit", action="append", help="unit spec(s), used for old-unit-code checks")
        parser.add_argument("--marking-rules", help="supplies draft and declaration patterns")
    parser.add_argument("--date-rules", help="rules file overriding config/date_rules.yaml")
    parser.add_argument("--date-from", help="allowed window start, YYYY-MM-DD")
    parser.add_argument("--date-to", help="allowed window end, YYYY-MM-DD")


def execute(args, run) -> int:
    from .auditor import run_audit
    info = run_audit(run, args.date_rules, args.marking_rules, args.unit, args.date_from, args.date_to)
    print(f"Date audit: {info['flagged']} flagged, {info['informational']} informational, "
          f"{info['suppressed']} suppressed by exceptions, {info['consistency']} consistency note(s).")
    return cli.OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="date_auditor", description=__doc__)
    add_arguments(parser)

    def action():
        args = parser.parse_args(argv)
        return execute(args, runs.Run(args.run))

    return cli.guard(action)


if __name__ == "__main__":
    sys.exit(main())
