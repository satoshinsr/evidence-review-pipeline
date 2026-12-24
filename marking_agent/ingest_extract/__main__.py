"""python -m marking_agent.ingest_extract --submissions <folder> [options]"""
import argparse
import os
import sys

from ..core import cli, config, fsutil, runs
from ..core.paths import PROJECT_ROOT, UNITS_DIR


def add_arguments(parser):
    parser.add_argument("--submissions", required=True, help="learner submissions folder (read only)")
    parser.add_argument("--label", help="run label, e.g. cohort-and-unit")
    parser.add_argument("--runs-dir", help="where run folders are created (default: ./runs)")
    parser.add_argument("--ingestion-config", help="ingestion config overriding config/ingestion.yaml")
    parser.add_argument("--learners", help="optional roster file (display names / exclusions)")
    parser.add_argument("--tracker", help="Excel tracker for this run (default: see config/tracker.yaml)")
    parser.add_argument("--no-tracker", action="store_true", help="do not record this run in the tracker")
    parser.add_argument("--single-learner", nargs="?", const="", metavar="NAME",
                        help="treat the whole folder as ONE learner (optional display name)")
    parser.add_argument("--reuse-cache", metavar="RUN_DIR",
                        help="reuse extraction results for unchanged files from an earlier run")


def check_submissions_folder(submissions) -> None:
    """Learner evidence must not be mixed with unit specs or the program itself."""
    if fsutil.is_within(submissions, UNITS_DIR):
        raise config.ConfigError("--submissions is inside units/. That folder is only for unit specs; learner "
                                 "files there would be read as units. Keep evidence outside this repository.")
    if fsutil.is_within(PROJECT_ROOT, submissions):
        raise config.ConfigError("--submissions contains the program itself. Point it at a "
                                 "folder that holds only learner folders.")


def execute(args) -> runs.Run:
    from .ingest import run_ingest
    cfg = config.load_config("ingestion", args.ingestion_config)
    if args.single_learner is not None:
        cfg["learner_layout"] = "single_learner"
    roster = config.load_learners(args.learners)
    check_submissions_folder(args.submissions)
    run = runs.Run.create(args.label or "marking", args.runs_dir, forbidden_root=args.submissions)
    print(f"Run folder: {run.path}")
    run.save_snapshot("ingestion", cfg)
    if args.tracker or args.no_tracker:
        run.update_meta(tracker="off" if args.no_tracker else os.path.abspath(args.tracker))
    info = run_ingest(run, args.submissions, cfg, roster, args.single_learner or None, args.reuse_cache)
    print(f"Ingested {info['documents']} documents for {info['learners']} learner(s); "
          f"{info['hygiene_findings']} hygiene finding(s); {info['reused_from_cache']} reused from cache.")
    return run


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ingest_extract", description=__doc__)
    add_arguments(parser)
    return cli.guard(lambda: execute(parser.parse_args(argv)) and 0)


if __name__ == "__main__":
    sys.exit(main())
