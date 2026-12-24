"""Learner feedback and the assessor summary.

  python -m marking_agent.feedback_formatter [write]  --run RUN
  python -m marking_agent.feedback_formatter summary  --run RUN
  python -m marking_agent.feedback_formatter select   --run RUN                         (asks you)
  python -m marking_agent.feedback_formatter select   --run RUN --summary-code CODE --choose "A01=1,2; A02=none"
  python -m marking_agent.feedback_formatter select   --run RUN --selection FILE.yaml
  python -m marking_agent.feedback_formatter tasks    --run RUN --task-map FILE [--notes F] [--polish F] [--update]

For a qualification run, nothing is written until criteria have been chosen for every
assignment (exit code 5 while waiting). `summary`, `select` and `tasks` apply to those runs only.

Per-task feedback (one file per learner per submitted task: Earlier Feedback, only if there is any /
Strengths / Next Steps / Criteria Met) is written by `tasks`, and also after the assignment feedback once a run has a task map (--task-map on run, resume
or select).
Existing files are only refreshed if this tool made them and nobody has edited them since.
"""
import argparse
import sys

from ..core import cli, config, runs, tracker


def add_arguments(parser, standalone=True):
    if standalone:
        parser.add_argument("feedback_command", nargs="?", default="write",
                            choices=["write", "summary", "select", "tasks"])
        parser.add_argument("--run", required=True, help="run folder with evaluation results")
        parser.add_argument("--choose", help="criteria for every assignment: 'A01=1,2; A02=matched'")
        parser.add_argument("--summary-code", help="code shown by the summary you chose from")
        parser.add_argument("--selection", help="filled-in criteria_selection.template.yaml")
        parser.add_argument("--learner-criteria",
                            help="YAML/JSON: criteria per learner, and optionally what was not submitted")
        parser.add_argument("--auto", action="store_true",
                            help="do not ask: reference every criterion of each assignment's own unit")
        parser.add_argument("--notes", help="tasks: earlier feedback restated in the third person (JSON/YAML)")
        parser.add_argument("--polish", help="tasks: hand-checked improvement points (JSON/YAML)")
        parser.add_argument("--update", action="store_true",
                            help="tasks: refresh the unedited files this tool made earlier")
    parser.add_argument("--feedback-rules", help="rules file overriding config/feedback_rules.yaml")
    parser.add_argument("--format", choices=["md", "docx", "both"])
    parser.add_argument("--task-map", help="also write one feedback file per submitted task, using this map")


def is_interactive() -> bool:
    return sys.stdin.isatty()


def save_task_settings(run, task_map=None, notes=None, polish=None) -> None:
    """Keep the per-task settings with the run, so later steps and re-runs use the same ones."""
    from . import task_writer
    if task_map:
        run.save_snapshot("task_map", task_writer.load_task_map(task_map))
    for kind, path in (("task_notes", notes), ("task_polish", polish)):
        if path:
            run.save_snapshot(kind, config.load_data(path))


def _per_task(run, update) -> bool:
    """Write per-task feedback if the run has a task map. False if it has none."""
    from . import task_writer
    saved = {kind: run / "config_snapshot" / f"{kind}.yaml" for kind in ("task_map", "task_notes", "task_polish")}
    if not saved["task_map"].exists():
        return False
    notes, polish = (config.load_data(saved[k]) if saved[k].exists() else None
                     for k in ("task_notes", "task_polish"))
    info = task_writer.write(run, task_writer.load_task_map(saved["task_map"]), notes, polish, update)
    print(task_writer.describe(info))
    run.record_stage("feedback_formatter_tasks", "written", written=len(info["written"]),
                     withheld=len(info["withheld"]), locked=len(info["locked"]))
    return True


def _report(run, info) -> None:
    print(f"Feedback: {info['released']} ready to release, {info['held']} held for your review, "
          f"{info['not_written']} not produced.")
    if info.get("locked"):
        print("WARNING: these feedback files are open or locked, so they were left as they were (close them and "
              "run this command again):\n  " + "\n  ".join(info["locked"]))
    print(f"Assessor summary: {run / 'outputs' / 'assessor_summary.md'}")


def _withdraw_stale(run) -> None:
    """Feedback written for an earlier selection or earlier results must not stay around."""
    from .formatter import clear_generated
    for name in ("learner_feedback", "learner_feedback_held"):
        clear_generated(run / "outputs" / name)
    for name in ("feedback_index.json", "assessor_summary.md"):
        path = run / "outputs" / name
        if path.exists():
            path.unlink()


def _present(run, matrix, reason) -> int:
    from . import selection
    print("\n" + selection.write_summary(run, matrix))
    print(f"\nFEEDBACK NOT WRITTEN: {reason}.\n\n{selection.HOW_TO}\n\n"
          "Choose for all assignments at once, either way:\n"
          f"  python -m marking_agent feedback_formatter select --run \"{run.path}\"\n"
          f"  python -m marking_agent feedback_formatter select --run \"{run.path}\" "
          f"--summary-code {selection.summary_code(matrix)} --choose \"A01=...; A02=...\"\n"
          f"Summary: {run / 'selection' / 'criteria_summary.md'}")
    run.record_stage("feedback_formatter", "awaiting criteria selection")
    return cli.SELECTION


def execute(args, run) -> int:
    code = _execute(args, run)
    tracker.safe_sync(run)
    return code


def _execute(args, run) -> int:
    command = getattr(args, "feedback_command", "write")
    choose = getattr(args, "choose", None)
    chosen_file = getattr(args, "selection", None)
    given_code = getattr(args, "summary_code", None)
    auto = getattr(args, "auto", False)
    learner_file = getattr(args, "learner_criteria", None)
    if args.feedback_rules or args.format:
        # Saved now: a qualification run writes later, after the criteria are chosen.
        from .formatter import load_rules
        run.save_snapshot("feedback_rules", load_rules(run, args.feedback_rules, args.format))
    if command != "select" and (choose or chosen_file or given_code or auto or learner_file):
        raise config.ConfigError("--choose, --selection, --learner-criteria and --summary-code only apply "
                                 "to `select`")
    notes, polish = getattr(args, "notes", None), getattr(args, "polish", None)
    update = getattr(args, "update", False)
    if command != "tasks" and (notes or polish or update):
        raise config.ConfigError("--notes, --polish and --update only apply to `tasks`")
    task_map = getattr(args, "task_map", None)
    if run.meta.get("mode") != "qualification":
        if command != "write" or task_map:
            raise config.ConfigError("Criteria selection and per-task feedback apply to --qualification runs.")
        from .formatter import run_feedback
        _report(run, run_feedback(run, args.feedback_rules, args.format))
        return cli.OK

    from . import assignment_feedback, selection
    matrix = selection.load_matrix(run)
    save_task_settings(run, task_map, notes, polish)
    if command == "tasks":
        if not _per_task(run, update):
            raise config.ConfigError("`tasks` needs --task-map the first time (see examples/task_map.yaml)")
        return cli.OK
    if command == "summary":
        chosen, reason = selection.load_valid(run, matrix)
        if chosen is None:
            return _present(run, matrix, reason)
        print(selection.write_summary(run, matrix) + "\n\n" + selection.describe(matrix, chosen["selections"]))
        return cli.OK
    if command == "select":
        if sum(map(bool, (choose, chosen_file, auto, learner_file))) > 1:
            raise config.ConfigError("Use only one of --choose, --selection, --auto or --learner-criteria")
        if learner_file:
            data = config.load_data(learner_file)
            picks, how = selection.per_learner(matrix, data.get("learners") or {}), "per learner"
            if "not_submitted" in data:
                tracker.save_not_submitted(run, matrix, data["not_submitted"])
        elif auto:
            picks, how = selection.automatic(matrix), "automatic"
        elif choose:
            selection.check_code(matrix, given_code)
            picks, how = selection.resolve(matrix, selection.split_choices(choose)), "command line"
        elif chosen_file:
            data = config.load_data(chosen_file)
            selection.check_code(matrix, data.get("summary_code"))
            picks, how = selection.resolve(matrix, data.get("selections") or {}), "file"
        else:
            print("\n" + selection.write_summary(run, matrix))
            picks, how = (selection.prompt(matrix) if is_interactive() else None), "typed"
            if picks is None:
                return _present(run, matrix, "no selection was made")
        if how != "typed":
            print(selection.describe(matrix, picks))
        selection.save(run, matrix, picks, how)
    chosen, reason = selection.load_valid(run, matrix)
    if chosen is None:
        _withdraw_stale(run)
        return _present(run, matrix, reason)
    _report(run, assignment_feedback.write_all(run, matrix, chosen, args.feedback_rules, args.format))
    _per_task(run, update=True)
    return cli.OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="feedback_formatter", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)

    def action():
        args = parser.parse_args(argv)
        return execute(args, runs.Run(args.run))

    return cli.guard(action)


if __name__ == "__main__":
    sys.exit(main())
