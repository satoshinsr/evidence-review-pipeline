"""Per-task feedback for any marked run: one file per learner per SUBMITTED task, in the sections of
task_feedback.py. Nothing here calls a model or the network: it restates the run's own decisions, its
notes on the criteria and its notes on the work.

Input : assignments/assignment_matrix.json, cache/extracted_evidence.jsonl, input_manifest.json,
        a task map (schemas/task_map.schema.json), and optionally earlier-feedback notes and polish points
Output: outputs/per_task_feedback/<Learner>/<Learner>_<task>_feedback.md and .docx
        outputs/per_task_index.json (the files this writer made, with their checksums)

A task with a decision that still awaits the assessor is not written. A file this writer did not make,
or one that has been edited since it made it, is never overwritten.
"""
from __future__ import annotations

import re
from collections import Counter

from ..core import config, fsutil, runs, schemas
from . import selection, task_feedback
from .assignment_feedback import writable
from .formatter import Redactor, markdown_to_docx, safe

FOLDER = "per_task_feedback"
INDEX = "per_task_index.json"


def load_task_map(path) -> dict:
    data = config.load_data(path)
    schemas.validate(data, "task_map", str(path))
    codes = [t["code"] for t in data["tasks"]]
    if len(set(codes)) != len(codes):
        raise config.ConfigError(f"{path}: task codes must be unique")
    for task in data["tasks"]:
        try:
            re.compile(task["folder"])
        except re.error as exc:
            raise config.ConfigError(f"{path}: task {task['code']}: bad folder pattern: {exc}") from exc
        for part in (task, *task.get("extra_criteria", [])):
            part["criteria"] = {unit: [str(c) for c in ids] for unit, ids in part["criteria"].items()}
    return data


def pairs(task) -> list:
    return [(unit, cid) for unit, ids in task["criteria"].items() for cid in ids]


def pairs_for(task, submitted) -> list:
    """The criteria of this task for a learner who submitted the task codes in `submitted`. A task can
    also carry criteria that apply only when another task, which normally shows them, is absent."""
    found = pairs(task)
    for extra in task.get("extra_criteria", []):
        if extra["unless_submitted"] not in submitted:
            found += [p for p in pairs(extra) if p not in found]
    order = list(dict.fromkeys(unit for unit, _ in found))
    return sorted(found, key=lambda p: (order.index(p[0]), [int(n) for n in re.findall(r"\d+", p[1])]))


def folder_name(learner) -> str:
    return fsutil.safe_name(re.sub(r"[^\w]+", "_", learner).strip("_"))


def base_name(learner, task) -> str:
    stem = folder_name(learner)
    return f"{stem}/{stem}_{task['short']}_feedback"


class Marked:
    """What one marked run holds, arranged by learner and task."""

    def __init__(self, run, task_map):
        self.run, self.task_map = run, task_map
        self.matrix = selection.load_matrix(run)
        units = {u["unit_code"]: u for u in self.matrix["units"]}
        self.titles = {code: u["unit_title"] for code, u in units.items()}
        self.wording = {(code, c["criterion_id"]): c["text"] for code, u in units.items() for c in u["criteria"]}
        named = set()
        for task in task_map["tasks"]:
            every = pairs(task) + [p for extra in task.get("extra_criteria", []) for p in pairs(extra)]
            named.update(u for u, _ in every)
            unknown = [f"{u} {c}" for u, c in every if u in self.titles and (u, c) not in self.wording]
            if unknown:
                raise config.ConfigError(f"Task {task['code']} names criteria this run did not mark: "
                                         + ", ".join(unknown))
        # a run may mark only some units of a map; their criteria are left out, and said so
        self.skipped_units = sorted(named - set(self.titles))
        if not named & set(self.titles):
            raise config.ConfigError("This run marked none of the task map's units: " + ", ".join(sorted(named)))
        self.results, self.names, self.own = {}, {}, {}
        for assignment in self.matrix["assignments"]:
            for submission in assignment["submissions"]:
                lid = submission["learner_id"]
                self.names[lid] = submission["learner_name"]
                for unit in submission["results"]:
                    for result in unit["criteria"]:
                        pair = (unit["unit_code"], result["criterion_id"])
                        self.results.setdefault((lid, *pair), []).append(result)
                        self.own[(assignment["assignment_id"], lid, *pair)] = result
        self.by_task = {}
        for record in run.load_evidence():
            task = self.task_of(record["rel_path"])
            if task and record["rel_path"] not in self.ignored_for(record["learner_id"]):
                self.by_task.setdefault((record["learner_id"], task["code"]), []).append(record)
        self.found = self._assessor_notes()

    def _assessor_notes(self) -> dict:
        """{(learner, task code): notes the marking made on the work}. A note belongs to an assignment: it
        goes to the one task its files make up, or, where they make up several, to the tasks it names a
        file of."""
        out = {}
        for assignment in self.matrix["assignments"]:
            for submission in assignment["submissions"]:
                lid, files = submission["learner_id"], {}
                for path in submission["files"]:
                    task = self.task_of(path)
                    if task and path not in self.ignored_for(lid):
                        files.setdefault(task["code"], []).append(path.rsplit("/", 1)[-1])
                notes = [n for unit in submission["results"] for n in unit.get("assessor_notes", [])]
                for code, names in files.items():
                    mine = notes if len(files) == 1 else [n for n in notes if any(f in n for f in names)]
                    kept = out.setdefault((lid, code), [])
                    kept += [n for n in dict.fromkeys(mine) if n not in kept]
        return out

    def ignored_for(self, lid) -> set:
        """The paths, inside this learner's folder, that the run was told to ignore completely."""
        prefix = f"{self.names.get(lid)}: "
        return {x[len(prefix):] for x in self.matrix["ignored_files"] if x.startswith(prefix)}

    def task_of(self, path):
        return next((t for t in self.task_map["tasks"] if re.search(t["folder"], path, re.I)), None)

    def cited_here(self, result, task) -> bool:
        return any((self.task_of(c["file"]) or {}).get("code") == task["code"] for c in result["citations"])

    def result(self, lid, unit, cid, task):
        """The decision to report for one criterion, or None. A run marked per assignment holds one per
        assignment: a settled Met counts over everything else, then any Met, then a decision still
        awaiting the assessor, and between equals the one that cites this task's files.
        With `own_work_only` in the task map, only the decision made on this task's own work counts (the
        task codes are then the run's assignment ids)."""
        if self.task_map.get("own_work_only"):
            return self.own.get((task["code"], lid, unit, cid))
        found = self.results.get((lid, unit, cid))
        if not found:
            return None

        def rank(result):
            met = result["final_status"] == "Met"
            return (met and not result["needs_review"], met, result["needs_review"], self.cited_here(result, task))

        return max(found, key=rank)

    def criteria_for(self, task, submitted) -> list:
        """pairs_for(), limited to the units this run marked."""
        return [p for p in pairs_for(task, submitted) if p[0] in self.titles]

    def ac_title(self, unit, cid) -> str:
        return f"{self.titles[unit]} AC {cid}"


def layout_points(records, check_fonts=True, only="") -> list:
    """Spacing made with runs of blank lines, and documents that mix several fonts. `only` limits the
    check to files whose name contains it."""
    import docx

    spaced, mixed = [], []
    for record in records:
        file = record["rel_path"].rsplit("/", 1)[-1]
        if not file.lower().endswith((".docx", ".docm")) or only not in file.lower():
            continue
        try:
            paragraphs = docx.Document(fsutil.lp(record["read_path"])).paragraphs
        except Exception:  # a file this cannot open gets no layout remark
            continue
        blank_runs, blank, fonts = 0, 0, Counter()
        for p in paragraphs:
            empty = not p.text.strip() and not p._p.xpath(".//w:drawing|.//w:br|.//w:pict|.//w:sectPr|.//w:fldChar")
            blank = blank + 1 if empty else 0
            blank_runs += blank == 4
            for r in p.runs:
                if r.text.strip() and r.font.name:
                    fonts[r.font.name] += len(r.text)
        if blank_runs >= 3:
            spaced.append(file)
        used = [f for f, n in fonts.most_common() if n > 40]
        if check_fonts and len(used) >= 3:
            mixed.append((file, used[:4]))
    out = []
    if spaced:
        more = f" (and {len(spaced) - 1} similar)" if len(spaced) > 1 else ""
        out.append(f"Formatting consistency: “{spaced[0]}”{more} spaces content with runs of blank lines; {{n}} "
                   "could use page breaks or paragraph spacing instead.")
    if mixed:
        file, used = mixed[0]
        listed = ", ".join(used[:-1]) + " and " + used[-1]
        out.append(f"Formatting consistency: “{file}” mixes several fonts ({listed}); {{n}} could keep to one "
                   "or two throughout.")
    return out


def build(marked, lid, task, note=None, polish=None, redact=None):
    """(Markdown, info) for one learner's task, or (None, why) if it cannot be written yet."""
    note, polish = note or {}, polish or {}
    name = marked.names[lid]
    first = polish.get("called", {}).get(name) or name.split()[0]
    records = marked.by_task[(lid, task["code"])]
    clean = (lambda t: safe(redact(t))) if redact else safe
    fill = lambda t: t.replace("{n}", first)
    achieved, gaps, improve, notes_on = [], [], [], []
    criteria = marked.criteria_for(task, {code for who, code in marked.by_task if who == lid})
    if not criteria:
        return None, "none of this task's criteria belongs to a unit this run marked"
    for unit, cid in criteria:
        result = marked.result(lid, unit, cid, task)
        if result is None:
            return None, f"no decision recorded for {unit} AC {cid}"
        if result["needs_review"]:
            return None, f"awaiting assessor confirmation of {unit} AC {cid}"
        label, wording = marked.ac_title(unit, cid), safe(marked.wording[(unit, cid)])
        if result["final_status"] != "Met":
            gaps.append((unit, cid))
            advice = result["improvement_comment"] or "Add evidence that shows this criterion."
            improve.append((f"Still to achieve: {label}: {wording}",
                            [fill("How to achieve it: " + clean(advice_about_learner(advice)))]))
            continue
        kind, evidence = "", ""
        if any("assessor override" in rule for rule in result["rules_applied"]):
            kind = task_feedback.BY_ASSESSOR
        elif marked.cited_here(result, task):
            evidence = fill(clean(task_feedback.third_person(result["strength_comment"])))
            if (result["improvement_comment"] or "").strip():  # the marking's own note on this work
                notes_on.append(f"{label}: " + fill(clean(next_step_for_learner(result["improvement_comment"]))))
        else:
            kind = task_feedback.ELSEWHERE
        theme = task.get("themes", {}).get(unit, {}).get(cid) or \
            marked.task_map.get("themes", {}).get(unit, {}).get(cid, "")
        achieved.append(task_feedback.Achieved(label, wording, evidence, theme, kind))

    files = list(dict.fromkeys(r["rel_path"].rsplit("/", 1)[-1] for r in records))
    words = polish.get("owner_aliases", {}).get(name) or re.split(r"[ -]", name.lower())
    points = task_feedback.name_points(files, "{n}", words, expect_owner=task.get("expect_owner_name", True))
    if task.get("check_layout"):
        points += layout_points(records, task.get("check_fonts", False), task.get("layout_only", "").lower())
    points += polish.get("files", {}).get(base_name(name, task).split("/")[-1], [])

    content, left_out = [], []
    for found in marked.found.get((lid, task["code"]), []):
        said, organisation, unsaid = task_feedback.assessor_point(found)
        if said:
            content.append(fill(clean(said)))
        points += [p for p in organisation if p not in points]
        left_out += unsaid

    previous, follow = [fill(t) for t in note.get("previous", [])], [fill(t) for t in note.get("follow_up", [])]
    if content:
        improve.append((f"{task_feedback.CONTENT_NOTES}:", content))
    if notes_on:
        improve.append((f"{task_feedback.CRITERIA_NOTES}:", notes_on))
    outstanding = [t for t in follow if t.startswith("Still outstanding")]
    improve += outstanding + [fill(t) for t in points] + [t for t in follow if t not in outstanding]
    opening = fill(note.get("opening") or f"{{n}} submitted {len(files)} file{'' if len(files) == 1 else 's'} "
                   "for this task.")
    text = task_feedback.render(name, task["title"], marked.matrix["qualification"], previous=previous,
                                opening=opening, achieved=achieved, improve=improve, first_name=first)
    return text, {"learner": name, "code": task["code"], "criteria": criteria, "achieved": len(achieved),
                  "gaps": gaps, "earlier": len(previous), "still": len(outstanding),
                  "content_notes": len(content), "criteria_notes": len(notes_on), "left_out": left_out}


ADVICE_VERBS = ("Explain|Add|Submit|Save|Include|Show|Create|Use|Print|Provide|Describe|Record|State|"
                "Troubleshoot|Summarise|Implement|Identify|Diagnose|Configure|Give|Apply|Select|Complete")


def advice_about_learner(text) -> str:
    text = task_feedback.third_person(text)
    return re.sub(rf"(^|[.!?] )({ADVICE_VERBS}) ", lambda m: f"{m[1]}{{n}} needs to {m[2].lower()} ", text)


def next_step_for_learner(text) -> str:
    """The marking's note on a criterion that IS achieved, as a possible next step about the learner."""
    text = text.strip()
    restated = re.sub(rf"(^|[.!?] )({ADVICE_VERBS}) ", lambda m: f"{m[1]}{{n}} could {m[2].lower()} ", text)
    if restated == text or "{n}" not in restated.split(".")[0]:
        restated = f"Suggested next step for {{n}}: {text}"
    return task_feedback.third_person(restated)


def write_pair(base, text) -> bool:
    """Write base.md and base.docx. False (and nothing changed) if either is open or locked."""
    md, word = base.parent / f"{base.name}.md", base.parent / f"{base.name}.docx"
    if not (writable(md) and writable(word)):
        return False
    data = markdown_to_docx(text)  # made first, so a failure leaves both copies as they were
    fsutil.write_bytes(word, data)
    fsutil.write_text(md, text)
    return True


def unchanged_since(base, entry) -> bool:
    """Are both copies exactly as this writer left them? A missing copy counts as untouched."""
    for ending in ("md", "docx"):
        path = f"{base}.{ending}"
        if fsutil.exists(path) and entry.get(f"{ending}_sha256") != fsutil.sha256_file(path):
            return False
    return True


def write(run, task_map, notes=None, polish=None, update=False, learners=None) -> dict:
    """Make the per-task files of a run. With update=True, files made earlier by this writer and not
    edited since are refreshed; every other existing file is left alone. `learners` (names) limits the
    run to those learners: nobody else's files are looked at, written or refreshed."""
    notes = notes or {}
    only = {" ".join(n.split()).casefold() for n in learners} if learners else None
    marked = Marked(run, task_map)
    roster = {l["learner_id"]: l for l in run.load_manifest()["learners"]}
    index_path = run / "outputs" / INDEX
    made = {e["file"]: e for e in (fsutil.read_json(index_path)["entries"] if fsutil.exists(index_path) else [])}
    folder = run / "outputs" / FOLDER
    info = {"written": [], "unchanged": 0, "kept": [], "withheld": [], "locked": [], "left_out": [],
            "skipped_units": marked.skipped_units}
    for (lid, code) in sorted(marked.by_task):
        task = next(t for t in task_map["tasks"] if t["code"] == code)
        if lid not in marked.names or not marked.criteria_for(task, {c for who, c in marked.by_task if who == lid}):
            continue
        if only is not None and " ".join(marked.names[lid].split()).casefold() not in only:
            continue
        key = base_name(marked.names[lid], task)
        base = folder / key
        exists = fsutil.exists(f"{base}.md") or fsutil.exists(f"{base}.docx")
        if exists and not (update and key in made and unchanged_since(base, made[key])):
            info["kept"].append(key)
            continue
        redact = Redactor(roster[lid], list(roster.values()))
        try:
            text, detail = build(marked, lid, task, notes.get(key), polish, redact)
        except ValueError as exc:
            info["withheld"].append(f"{key}: {exc}")
            continue
        if text is None:
            info["withheld"].append(f"{key}: {detail}")
            continue
        leaks = redact.leaks(text)
        if leaks:
            info["withheld"].append(f"{key}: still contains another learner's name ({', '.join(leaks)})")
            continue
        info["left_out"] += [f"{key}: {s}" for s in detail["left_out"]]
        both = fsutil.exists(f"{base}.md") and fsutil.exists(f"{base}.docx")
        if both and fsutil.read_text(f"{base}.md") == text:
            info["unchanged"] += 1
        elif write_pair(base, text):
            info["written"].append(key)
        else:
            info["locked"].append(key)
            continue
        made[key] = {**detail, "file": key, "md_sha256": fsutil.sha256_file(f"{base}.md"),
                     "docx_sha256": fsutil.sha256_file(f"{base}.docx")}
    fsutil.write_json(index_path, {"generated": runs.now(), "entries": [made[k] for k in sorted(made)]})
    return info


def describe(info) -> str:
    lines = [f"Per-task feedback: {len(info['written'])} written, {info['unchanged']} unchanged, "
             f"{len(info['kept'])} existing file(s) left alone, {len(info['withheld'])} not written, "
             f"{len(info['locked'])} locked."]
    if info.get("skipped_units"):
        lines.append("  Units in the task map that this run did not mark (left out): "
                     + ", ".join(info["skipped_units"]))
    lines += [f"  NOT written: {x}" for x in info["withheld"]]
    lines += [f"  LOCKED (close it, then run again): {x}" for x in info["locked"]]
    lines += [f"  Marking note kept for you only, not in the learner's file: {x}" for x in info.get("left_out", [])]
    return "\n".join(lines)
