"""The Excel tracker. It updates itself during runs; use this if it could not.

  python -m marking_agent state_tracker sync --run RUN [--run RUN2 ...]
  python -m marking_agent state_tracker path --run RUN
"""
import argparse
import sys

from ..core import cli, runs, tracker, tracker_book


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="state_tracker", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["sync", "path"])
    parser.add_argument("--run", action="append", required=True, help="run folder; repeat for several")
    parser.add_argument("--tracker", help="use this .xlsx instead of the run's usual tracker")

    def action():
        args = parser.parse_args(argv)
        # Oldest first, so newer results win.
        chosen = sorted((runs.Run(r) for r in args.run), key=lambda r: r.meta["created"])
        try:
            for run in chosen:
                path = tracker.resolve_path(run, args.tracker)  # --tracker is for this command only
                if args.command == "path":
                    print(path or "tracking is off for this run")
                    continue
                if path is None:
                    print(f"{run.meta['run_id']}: tracking is off for this run")
                    continue
                result = tracker.sync(run, path)
                print(f"{run.meta['run_id']}: " + (f"updated {result['path']}" if result["written"]
                                                   else "no changes"))
                for note in result["notes"]:
                    print(f"  {note}")
        except tracker_book.TrackerError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return cli.ERROR
        return cli.OK

    return cli.guard(action)


if __name__ == "__main__":
    sys.exit(main())
