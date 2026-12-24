# Evidence review pipeline

A command line tool that reads a class's coursework, lines up the evidence with each rubric criterion and drafts the feedback. The assessor makes the decision.

[How it works](docs/HOW_IT_WORKS.md) · [Field guide](docs/FIELD_GUIDE.md) · [Build log](docs/BUILD_LOG.md) · [Licence](LICENSE)

A "met" result with no quote you can check is held back. Nothing is written until you have chosen the criteria, and a named assessor can override any result.

The units, learners and files in this repository are all made up.

## Quickstart

You need Python 3.10 or newer. Tesseract is optional and is used to read text in screenshots.

```
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
```

On Linux or macOS, activate with `source .venv/bin/activate`.

Create two fictitious learners, then run the pipeline on them:

```
python examples/make_sample_data.py
python -m marking_agent run --submissions examples/sample_submissions --qualification "Sample Certificate in Employability" --date-rules examples/cohort_date_rules.yaml --learners examples/learners.yaml --provider keyword --runs-dir local/demo/runs --label demo
```

The run stops with exit code 5, because you have not chosen any criteria yet. It prints the path of its run folder. Use that path here:

```
python -m marking_agent feedback_formatter select --run <run folder> --auto
```

`--auto` chooses the criteria for you, which here means every detected match. Leave it out to choose by number. With Tesseract installed, the sample gives two files marked ready and five held as drafts. The two ready files belong to assignments where nothing matched, and they say that no criteria were referenced.

## Configuration reference

| Setting | Default | Trade-off | How to change it |
| --- | --- | --- | --- |
| `partial_as_met` | `true` | Lenient. Partly met and borderline work counts as "met", and `raw_verdict` keeps the original. | Set it to `false` in your own rules file and pass `--marking-rules`. [Example](#partly-met-counts-as-met) |
| Tesseract | Used if installed | Optional. Without it, screenshots aren't read, and "not met" results they might have changed are held for review. | Install it, or set `ocr.tesseract_cmd` in `config/ingestion.yaml` if it isn't found. |
| Judge | `handoff` | Sends nothing. The run pauses until a person or an agent writes the replies. | `--provider` |
| `claude_cli` judge | Off | Automatic, but **sends extracted learner text to Anthropic**. Not tested against the real service. | `--provider claude_cli` |

`claude_cli` is never used as an automatic fallback. It runs only if you select it.

## Choosing a judge

The judge is the part that reads evidence and gives a verdict. Set it with `--provider`.

| Provider | What it does | Where the evidence goes |
| --- | --- | --- |
| `handoff` (default) | Writes one request file per submission and unit, then pauses with exit code 3. A person or an agent writes the JSON replies, and `resume` carries on. | Nowhere from this tool. What your own agent does with the files is up to you. |
| `claude_cli` | Sends each request to the Claude Code command line with its tools turned off. | **Extracted learner text is sent to Anthropic.** |
| `keyword` | Matches words offline. It does not assess, so every result is held. | Nowhere |

Before you use `claude_cli` on real work, check that you are allowed to send it to an outside service.

## Using your own rubric

Copy `units/sample_unit.yaml`, or the Markdown version `units/sample_unit_two.md`, and paste in your criteria. Then check how it was read:

```
python -m marking_agent check-unit units/sample_unit.yaml
```

`--qualification` marks every unit file in `units/` that names that qualification. `--submissions` expects one folder or zip file per learner, kept outside this repository.

### Partly met counts as met

This is a deliberate, lenient default. `partial_as_met` in `config/marking_rules.yaml` is `true`, so partly met and borderline results become "met". The original verdict is still kept in the results as `raw_verdict`.

It suits a first pass where a person checks everything. It is too generous if your rubric needs full evidence for every criterion. To make it strict, save this as `local/strict.yaml` and add `--marking-rules local/strict.yaml` to the run:

```yaml
extends: ../config/marking_rules.yaml
partial_as_met: false
```

## Other commands

| Command | Purpose |
| --- | --- |
| `python -m marking_agent resume --run <run folder>` | Continue after a pause |
| `python -m marking_agent feedback_formatter tasks --run <run folder> --task-map examples/task_map.yaml` | Write feedback per task, once its results are confirmed |
| `python -m marking_agent patch_applier plan --spec examples/patch_spec.yaml --runs-dir local/patch` | Preview a text correction across many files |
| `python -m marking_agent state_tracker sync --run <run folder>` | Update the Excel tracker if it was open during a run |

## Project layout

| Path | Contents |
| --- | --- |
| `marking_agent/` | One package per stage, plus shared code in `core/` |
| `config/` | Default rules for ingestion, marking, dates, feedback and the tracker |
| `schemas/` | JSON Schemas for the files the stages exchange |
| `prompts/criteria_judge.md` | Instructions given to the judge |
| `units/`, `examples/` | Made-up rubrics, roster, overrides and sample data |
| `tests/` | `unittest` suite |

## Limitations

- Results lean towards "met" unless you turn off `partial_as_met`, as described above.
- Without Tesseract, screenshots can't be read. The run continues, but it holds "not met" results that a screenshot might have changed.
- `claude_cli` sends learner text to Anthropic, and it hasn't been tested against the real service for this version.
- The quote check only proves that the words are in the file. Whether they meet the criterion is your call.
- OCR makes mistakes. It reads the words in a screenshot and ignores the rest of the picture.
- Old `.doc` files, `.rar` and `.7z` archives, audio and video are not read. They are listed for you to check by hand.
- Each assignment is judged on its own files. Evidence split across two assignments is not combined.
- Other learners' names are removed from feedback only if they are in the roster or taken from the folder names. Read the text before you send it.
- Run folders and the tracker hold learner data in plain form. Git ignores the default locations, but storing and deleting them safely is up to you.

This version was tested in a Linux container and not on Windows. The [build log](docs/BUILD_LOG.md) has the details, and [how it works](docs/HOW_IT_WORKS.md) covers the design.

## Licence

MIT. See [LICENSE](LICENSE). The packages in `requirements.txt` have their own licences. PyMuPDF is AGPL or commercial, so check its terms before you distribute a product that includes it.
