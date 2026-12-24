# Build log

## Changed for the public version

This is the general part of a larger private tool.

- The code that uploaded work to a web portal and the local web page were removed, with their config, schemas and tests.
- The Excel tracker lost its upload columns and its Uploads sheet.
- Real units, task maps and rosters were left out. The two sample units and both learners are made up.
- The "on hold" list in `config/prior_runs.yaml` now has neutral example names.
- `examples/task_map.yaml` is new.

The package is still called `marking_agent`, from the original project.

## Tested in a Linux container

All of this used made-up data.

- All 166 tests pass on Python 3.10 and 3.13, with Tesseract installed.
- The README quickstart ran from start to finish. It gave two ready files and five held drafts.
- The default `handoff` judge wrote its request files and paused with exit code 3. The tests cover resuming with stand-in replies.
- `patch_applier plan` ran on the sample files, and `apply` refused to run without approval. The tests cover approved changes and backups.

Without Tesseract, 165 tests pass and `test_not_met_is_listed_to_improve_and_no_credit_across_units` fails. It expects the screenshot to be readable. The pipeline still runs, and holds "not met" results where a file could not be read.

## Still to check

The original was built on Windows 11, but this version hasn't been run there, or on macOS. `claude_cli` was only tested with a stand-in, never the real service. Large cohorts are untested.

I also can't tell you how often a judge agrees with a human assessor. Nobody has measured it.
