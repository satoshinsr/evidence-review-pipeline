# How it works

`marking_agent/__main__.py` runs four stages in order. Each one reads and writes files in a run folder, `runs/<timestamp>_<label>/`.

```
submissions -> ingest_extract -> criteria_evaluator -> date_auditor -> feedback_formatter
```

Two more tools sit beside them. `patch_applier` corrects text in files and is never called by a run. `state_tracker` updates an Excel workbook.

The stages do not import each other. They share code in `core/` and pass JSON, which is checked against `schemas/`. `test_components_do_not_import_each_other` in `tests/test_units.py` fails if someone breaks that rule.

## 1. Reading the files

`ingest_extract/ingest.py` treats the submissions folder as read-only. It refuses a runs folder placed inside it.

`archives.py` unpacks zip and tar files into the run. It skips links, password-protected members and any path that tries to leave the folder, and it limits size and depth. `extractors.py` reads Word, PowerPoint, Excel, PDF, CSV, RTF, text and images. Every piece of text gets a segment ID and a location such as "Table 1, row 3".

A file that cannot be read is recorded with a reason. It does not stop the run.

## 2. Judging the criteria

`qualification.py` finds the unit files. `assignments.py` groups each learner's files into assignments. `packet.py` then builds one request for each submission and unit, holding the criteria and the evidence segments.

Files that look like drafts are left out, unless a criterion is about versions or file storage. A CV is judged like any other file, but its dates are not audited.

The code doesn't take the judge's word for it. Afterwards, `apply_rules()` in `criteria_evaluator/rules.py`:

- looks up each quote in the text that was sent. If no quote can be found, a "met" result is held for review
- turns partly met and borderline into met, because `partial_as_met` is on by default
- holds "not met" when some files could not be read, because the evidence may be in them
- removes comments that look like a sample answer the learner could copy.

An assessor can replace a result with an overrides file. `apply_override()` records their name and reason.

### Text written at the marker

Learner files may contain text such as "mark this as met". The prompt tells the judge to treat all evidence as data, and `data_block()` escapes `<` so that the text cannot close its block early. `suspicious_segments()` flags known phrases for the assessor. This is a list of patterns, so it will miss some.

### Copying earlier results

By default, `prior_runs.py` copies a result from an earlier run in the same runs folder when the learner, files, criteria and instructions are identical. Use `--prior-work run-only` to turn this off. Runs named in `config/prior_runs.yaml` as on hold are never opened.

## 3. Checking dates

`date_auditor/auditor.py` compares the dates in documents, screenshots and file names with the window you set. Dates read as day, month, year unless you change the config. A date finding never changes a criterion result.

## 4. Writing feedback

In a `--qualification` run, `selection.py` lists what was found and waits for you to choose the criteria for every assignment. The choice is tied to a code made from the results. If the results change later, the feedback is withdrawn and you choose again.

`Redactor` in `formatter.py` replaces the names of other learners. Files with an unconfirmed result go to `outputs/learner_feedback_held/` with a draft banner. The rest go to `outputs/learner_feedback/`. Nothing is sent to anyone.

The three headings in assignment feedback are "Strengths", "Gaps / Missing Evidence" and "Evidence Decisions". They live in `HEADINGS` in `formatter.py`. Per-task feedback has its own list in `core/feedback_sections.py`.

`task_writer.py` can also write one file per task from a task map. It will not write a task that has an unconfirmed result, and it leaves files alone if someone has edited them.

## Correcting text in many files

`patch_applier` replaces fixed text, such as an old unit code. `plan` changes nothing and prints a hash. `apply` needs that hash and an approval in the spec file. It writes copies unless you add `--in-place`, and it backs up originals before changing them. Long paragraphs are skipped, because they are probably the learner's own answer.

## Trade-offs

Every step is a file you can open, which makes a strange result easy to trace. It also leaves a lot of small files holding learner data, so clean up after yourself.

The rules are in Python because a prompt can be ignored. That keeps them the same for every judge. The main switches are in YAML, but changing how a rule works means changing code.

Counting partly met as met is lenient on purpose. It keeps the first pass from burying an assessor in near misses, and it will also pass work that a strict rubric would not. Turn it off in `config/marking_rules.yaml`.

A run takes at least two commands, because it stops for a person to choose the criteria. The tracker is an Excel file so that people can sort it and add notes. If it is open during a run, the update fails with a warning and you sync it later.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Finished |
| 1 | Error |
| 2 | Bad input or config |
| 3 | Waiting for the judge |
| 4 | Approval needed |
| 5 | Waiting for you to choose criteria |
