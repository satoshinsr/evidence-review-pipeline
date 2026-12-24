"""Approval-gated literal replacements.

  python -m marking_agent.patch_applier plan  --spec <patch.yaml> [--base DIR] [--run RUN]
  python -m marking_agent.patch_applier apply --spec <patch.yaml> --run RUN --approve HASH [--in-place]
"""
import argparse
import sys

from ..core import cli, runs


def add_arguments(parser):
    parser.add_argument("action", choices=["plan", "apply"], help="plan is a read-only preview")
    parser.add_argument("--spec", required=True, help="patch specification file")
    parser.add_argument("--base", help="target folder (overrides targets.base_dir)")
    parser.add_argument("--run", help="existing run folder (default: create a new one)")
    parser.add_argument("--runs-dir")
    parser.add_argument("--approve", metavar="PLAN_HASH", help="hash shown by the plan you approved")
    parser.add_argument("--in-place", action="store_true",
                        help="modify the ORIGINAL files (default: write patched copies in the run)")


def execute(args) -> int:
    from . import patcher
    spec, base = patcher.load_spec(args.spec, args.base)
    run = (runs.Run(args.run) if args.run else
           runs.Run.create(f"patch-{spec['patch_id']}", args.runs_dir, forbidden_root=base))
    from ..core import fsutil
    if fsutil.is_within(run.path, base) or fsutil.is_within(base, run.path):
        raise runs.RunError("The target folder and the run folder must not contain each other.")
    print(f"Run folder: {run.path}")

    if args.action == "plan":
        plan, _ = patcher.build_plan(spec, base)
        patcher.write_plan(run, plan)
        run.record_stage("patch_applier", "planned", plan_hash=plan["plan_hash"])
        print(f"Preview: {run / 'logs' / 'patch_plan.md'}")
        print(f"{len(plan['changes'])} change(s), {len(plan['skipped'])} skipped, "
              f"{len(plan['manual'])} manual item(s). Nothing was modified.")
        print(f"After review, set approval in the spec and apply with:  --run \"{run.path}\" "
              f"--approve {plan['plan_hash']}")
        return cli.OK

    try:
        outcome = patcher.apply_plan(run, spec, base, args.approve, args.in_place)
    except patcher.ApprovalError as exc:
        print(f"NOT APPLIED: {exc}", file=sys.stderr)
        return cli.APPROVAL
    where = "originals" if args.in_place else f"copies under {run / 'outputs' / 'patched'}"
    print(f"Patched {outcome['changed']} file(s) ({where}).")
    if outcome["changed"]:
        print(f"Change log: {run / 'logs' / 'patch_change_log.md'}")
    print(f"Manual handling: {run / 'logs' / 'patch_manual_handling.md'}")
    return cli.ERROR if outcome["failed"] else cli.OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="patch_applier", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return cli.guard(lambda: execute(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
