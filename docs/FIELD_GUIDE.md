# Field guide

A walk through the code for an assessor who wants to know why a result came out as it did, or a developer who wants to change a rule. [How it works](HOW_IT_WORKS.md) describes each stage in more depth, and the [README](../README.md) has the commands.

File names without a folder are in `marking_agent/`.

## What it does

Checking a class's work against a rubric is mostly searching. For each criterion you open several files, find the paragraph or screenshot that covers it, and write down where it was.

This tool does the searching and the paperwork. It reads every file, puts the text next to each criterion, asks a judge for a verdict with quotes, checks those quotes, and drafts feedback. The assessor chooses which criteria apply, can override any result, and decides what is sent. The tool has no way to send anything to a learner.

"Judge" here means whatever reads the evidence. It can be a person, an agent you run yourself, the Claude Code command line, or a simple word matcher.

## How it is built

Four stages run in order. Each one writes files that the next one reads.

| Stage | Main files | Job |
| --- | --- | --- |
| Read | `ingest_extract/ingest.py`, `extractors.py`, `ocr.py`, `archives.py` | Turn files into numbered pieces of text |
| Judge | `criteria_evaluator/packet.py`, `judges.py`, `rules.py` | Ask for verdicts, then apply the rules |
| Dates | `date_auditor/auditor.py`, `dates.py` | Flag dates outside the allowed window |
| Feedback | `feedback_formatter/selection.py`, `assignment_feedback.py`, `formatter.py` | Record your choices and write the feedback |

`__main__.py` runs them. `core/` holds shared code, `config/` the default rules, and `schemas/` the format of each file passed between stages. Two tools sit outside the run: `patch_applier/` corrects text across many files, and `state_tracker/` updates an Excel tracker.

### Choices that shape the code

**The judge is not trusted.** A prompt can be ignored, so the rules that matter are in Python. `EvidenceIndex.verify()` looks for each quote in the text that was sent. A "met" with no quote that can be found is held for review, whichever judge produced it.

**Everything is a file.** Requests, replies, results and choices are all saved in the run folder. That makes an odd result easy to trace. The cost is many small files holding learner data.

**Stages do not import each other.** They share only `core/` and JSON. A test, `test_components_do_not_import_each_other`, fails if that changes.

**Partly met counts as met by default.** This is lenient on purpose, for a first pass that a person will check. `raw_verdict` keeps the original. Set `partial_as_met: false` for a strict rubric.

**Old answers can't be used by mistake.** `request_hash()` covers the instructions, criteria and evidence. If any of them changes, `cached()` refuses the saved reply.

**The upload code was removed.** The private version could send work to a web portal and had a local web page. Neither is part of this repository.

## What happens when you run it

This follows a `--qualification` run, the normal way to use it.

1. **Check the settings.** `_preflight()` loads the units, rules and dates first, so a typo doesn't cost you a long wait for OCR.
2. **Read the files.** `Ingest.discover()` finds one folder or zip per learner. `unpack()` opens archives inside the run folder. `extract()` picks a reader by file type and gives every piece of text an ID and a location. The result is `cache/extracted_evidence.jsonl`.
3. **Build the requests.** `select_evidence()` leaves out drafts and course material. `build_request()` puts the criteria and evidence together, up to a size limit.
4. **Ask the judge.** `make_judge()` picks the provider. `handoff` writes request files and pauses, and you continue later with `resume`.
5. **Apply the rules.** `apply_rules()` checks the quotes, turns the verdict into "Met" or "Not Met", and lists any reasons for review.
6. **Apply overrides.** `apply_override()` replaces a result with a named assessor's decision and records the reason.
7. **Check the dates.** `run_audit()` writes its report. It never changes a result.
8. **Stop for your choice.** `write_summary()` writes `selection/criteria_summary.md`, and the run ends with exit code 5. You choose with `feedback_formatter select`.
9. **Write the feedback.** `write_all()` puts finished files in `outputs/learner_feedback/`. Anything unconfirmed goes to `outputs/learner_feedback_held/` with a draft banner.

### Tracing one result

Work backwards through the run folder:

1. `outputs/assessor_summary.md` shows the final decision.
2. The results in `evaluations/` hold `raw_verdict`, `rules_applied`, `review_reasons` and `unverified_citations` for each criterion.
3. `judge/responses/` has the reply, and `judge/requests/` has exactly what was asked. The `keyword` judge writes to `judge/keyword/` instead.
4. `cache/extracted_evidence.jsonl` has the text as it was read. If the evidence is missing here, the file wasn't read properly, and `audits/hygiene_report.md` should say why.

### When it goes wrong

| Exit code | Meaning | What to do |
| --- | --- | --- |
| 1 | Error | Read the message, fix it, and run again |
| 2 | Bad input or config | The message names the file or option |
| 3 | Waiting for the judge | Write the missing replies, then run `resume` |
| 4 | Approval needed | Only from `patch_applier`. Approve the plan and pass its hash |
| 5 | Waiting for your choice | Run `feedback_formatter select` |

One unreadable file doesn't stop a run. `extract()` records the problem and carries on. A "not met" for that learner is then held, because the evidence might be in the file nobody could read.

These are the common surprises:

- **Every result is held.** You used `--provider keyword`. It matches words and does not assess, so it always holds.
- **"existing response is stale".** The evidence, criteria or rules changed after the reply was written. The judge has to answer again.
- **Feedback has disappeared.** The results changed after you chose the criteria, so `_withdraw_stale()` removed it. Choose again.
- **A file was not updated.** It was open in Word. `publish()` leaves it alone and reports the name.

## Running, testing and extending

Run the sample in the [README quickstart](../README.md#quickstart) first. It uses made-up learners and needs no outside service. Then run the tests from the project folder:

```
python -m unittest discover
```

One test needs Tesseract and fails without it: `test_not_met_is_listed_to_improve_and_no_credit_across_units`.

**A new rubric** needs no code. Copy `units/sample_unit.yaml` and run `python -m marking_agent check-unit` on it.

**A changed rule** may only need config. Save your version in `local/` with `extends: ../config/marking_rules.yaml` and pass it with `--marking-rules`. If the setting doesn't exist, the place to add it is `apply_rules()`.

**A new file type** needs a reader in `extractors.py` and an entry in the `handler` table in `extract()`. Call `result.fail()` when you can't read something, so that it is reported.

**A new judge** is a class in `judges.py` with a `judge()` method, added to `PROVIDERS`. Its name must also be added to the `--provider` choices in `criteria_evaluator/__main__.py`. Don't put marking rules in it. `apply_rules()` runs after every judge.

Keep these safety points in mind:

- Keep real submissions outside this folder. `check_submissions_folder()` blocks the two worst mistakes, not all of them.
- `claude_cli` sends learner text to Anthropic. Check that you are allowed to do that first.
- Use `patch_applier plan` before `apply`. Without `--in-place` it writes copies, and it backs up every file before it changes one.
- Run folders contain personal data in plain form. Delete them when you no longer need them.

## Limits, and what has not been tested

- A checked quote proves the words are in the file. It doesn't prove that they meet the criterion.
- Nobody has measured how often a judge agrees with a human assessor.
- `suspicious_segments()` looks for known phrases such as "mark this as met". It will miss others.
- The name remover knows only the names in the roster and folder names. Read feedback before you send it.
- OCR reads words, not pictures. A screenshot of a diagram gives very little.
- This version was tested in a Linux container with made-up data: all 166 tests passed on Python 3.10 and 3.13 with Tesseract installed.
- The original was built on Windows 11. This version has not been run on Windows or macOS.
- `claude_cli` was tested with a stand-in, never against the real service. Large classes are untested too.
