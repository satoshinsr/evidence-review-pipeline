"""Build per-learner feedback and an assessor summary.

Input : evaluations/*.json + audits/*.json (optional) + feedback rules
Output: outputs/learner_feedback/<name>_feedback.md|docx        (releasable)
        outputs/learner_feedback_held/<name>_feedback.md|docx   (awaiting assessor confirmation)
        outputs/assessor_summary.md

Learner files are built only from that learner's records. Assessor-only fields
(rationale, assessor notes, attention items, cross-unit notes) are never read here
for learner output, and other learners' names are redacted from quoted material.
"""
from __future__ import annotations

import io
import os
import re

from ..core import fsutil, mdutil, runs, schemas, tracker
from ..core.names import learner_stems

LAYOUTS = ("concise", "detailed")
HEADINGS = ("Strengths", "Gaps / Missing Evidence", "Evidence Decisions")


class Redactor:
    """Removes other learners' names from learner-controlled or judge-written text."""

    def __init__(self, learner: dict, everyone: list):
        def names(entry):
            return [n for n in [entry["name"], *entry.get("aliases", [])] if n.strip()]

        own = {w.lower() for n in names(learner) for w in re.findall(r"\w+", n)}
        own_full = {n.lower() for n in names(learner)}
        self.full, self.words, self.count = set(), set(), 0
        for other in everyone:
            if other["learner_id"] == learner["learner_id"]:
                continue
            for name in names(other):
                if name.lower() in own_full:
                    continue
                self.full.add(name)
                self.words.update(w for w in re.findall(r"[^\W\d_]{3,}", name)
                                  if w.lower() not in own and w[0].isupper())

    @staticmethod
    def _pattern(name):
        parts = [re.escape(p) for p in re.split(r"[\s_.\-]+", name) if p]
        return r"(?<![^\W_])" + r"[\s_.\-]+".join(parts) + r"(?![^\W_])"

    def __call__(self, text: str) -> str:
        for name in sorted(self.full, key=len, reverse=True):
            text, n = re.subn(self._pattern(name), "[another person]", text, flags=re.I)
            self.count += n
        for word in self.words:
            # Case-sensitive, so ordinary words ("will", "grace") survive.
            for form in (word, word.upper()):
                text, n = re.subn(self._pattern(form), "[another person]", text)
                self.count += n
        return text

    def leaks(self, text: str) -> list:
        return sorted(n for n in self.full if re.search(self._pattern(n), text, re.I))


def safe(text) -> str:
    """One line of learner-influenced text that cannot create headings or markup."""
    text = mdutil.one_line(text)
    text = text.replace("`", "'").replace("<", "&lt;").replace("[", "(").replace("]", ")")
    return re.sub(r"^\s*#+\s*", "", text)


class LearnerFeedback:
    searched = "your current evidence"  # what a "not found" statement covers

    def __init__(self, evaluation, entry, rules, redact, audit=None, hygiene=None):
        self.evaluation, self.entry, self.rules = evaluation, entry, rules
        self.redact, self.audit, self.hygiene = redact, audit, hygiene
        self.wording = rules["wording"]
        # Rules saved by an older run have no layout: they keep the layout they were written with.
        self.concise = rules.get("layout", "detailed") == "concise"
        self.shortened = []  # criteria whose comment was cut to fit, for the assessor

    def clean(self, text):
        return safe(self.redact(str(text)))

    def citation(self, c, with_quote=True):
        line = f"File: **{self.clean(c['file'])}** - {self.clean(c['location'])}"
        if c.get("section") and c["section"] not in c["location"]:
            line += f" - section '{self.clean(c['section'])}'"
        if with_quote and self.rules["show_quotes"] and c.get("quote"):
            quote = mdutil.one_line(self.redact(c["quote"]), self.rules["quote_max_chars"])
            line += f"\n    - Evidence: \"{safe(quote)}\""
        return line

    def title(self, result):
        if self.rules["include_criterion_text"]:
            return f"AC {result['criterion_id']} - {safe(result['text'])}"
        return f"AC {result['criterion_id']}"

    def action_label(self, result):
        """The configured label (for example 'needs action') for a criterion that is not met."""
        label = self.wording.get("unmet_label")
        return label if label and result["final_status"] == "Not Met" and not result["needs_review"] else ""

    def reviewed_files(self) -> str:
        """Every file name for a short list; for a long one, the folders and how many files each holds."""
        files = self.entry["files_reviewed"]
        if len(files) <= 6:
            return "Files reviewed: " + (", ".join(self.clean(f) for f in files) or "none")
        folders = {}
        for name in files:
            top = name.split("/")[0] if "/" in name else "(top folder)"
            folders[top] = folders.get(top, 0) + 1
        return f"Reviewed all {len(files)} files, in these folders: " + "; ".join(
            f"{self.clean(k)} ({v})" for k, v in folders.items())

    # ------------------------------------------------------- concise layout --
    def short_label(self, result):
        """'AC 1.1'. The unit code is added only if two referenced criteria share that number."""
        cid = result["criterion_id"]
        if sum(r["criterion_id"] == cid for r in self.entry["criteria"]) > 1 and result.get("unit_code"):
            return f"AC {cid} ({safe(result['unit_code'])})"
        return f"AC {cid}"

    def fit(self, text, result) -> str:
        """At most comment_max_chars: whole sentences where possible."""
        text = self.clean(text)
        limit = self.rules.get("comment_max_chars") or 0
        if not limit or len(text) <= limit:
            return text
        self.shortened.append(self.short_label(result))
        kept = ""
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            longer = f"{kept} {sentence}".strip()
            if len(longer) > limit:
                break
            kept = longer
        return kept or mdutil.one_line(text, limit)

    def concise_line(self, result, comment):
        head = self.short_label(result)
        if self.rules["include_criterion_text"]:
            head += f" - {safe(result['text']).rstrip(' .:;')}"
        return f"{head}: {comment}"

    def concise_done_well(self):
        met = [r for r in self.entry["criteria"] if r["decision"] == "Accepted"]
        if not met:
            return [self.wording["no_strengths"], ""]
        out, files = [], []
        for r in met:
            comment = self.fit(r["strength_comment"] or "Your evidence meets this criterion.", r)
            out += [self.concise_line(r, comment), ""]
            names = dict.fromkeys(self.clean(c["file"].replace("\\", "/").rsplit("/", 1)[-1])
                                  for c in r["citations"])
            files.append(f"- {self.short_label(r)}: {', '.join(names) or 'confirmed by your assessor'}")
        return out + ["**Evidence files**", ""] + files + [""]

    def concise_improve(self):
        """Only criteria that are not accepted. Document and date checks never appear here."""
        out = []
        for r in self.entry["criteria"]:
            if r["decision"] == "Accepted":
                continue
            comment = r["improvement_comment"]
            if not comment and r["needs_review"]:
                comment = "Your assessor has not yet been able to confirm evidence for this criterion."
            elif not comment and r["missing_items"]:
                comment = f"Still needed: {'; '.join(r['missing_items'])}. Add your own evidence for this."
            comment = self.fit(comment or "Your work does not show this yet. Add your own evidence for it.", r)
            label = self.action_label(r)
            if label:
                comment = f"{label[0].upper()}{label[1:]}. {comment}"
            out += [self.concise_line(r, comment), ""]
        return out or [self.wording["no_improvements"], ""]

    def sections(self) -> list:
        bodies = (self.done_well(), self.improve(), self.decisions())
        titles = HEADINGS if self.concise else [f"{n}) {h}" for n, h in enumerate(HEADINGS, 1)]
        out = []
        for title, body in zip(titles, bodies):
            out += [f"## {title}", ""] + body
        return out

    # ------------------------------------------------------ detailed layout --
    def done_well(self):
        if self.concise:
            return self.concise_done_well()
        out = []
        for r in self.entry["criteria"]:
            if r["final_status"] != "Met" or not r["citations"]:
                continue
            comment = r["strength_comment"] or "Your evidence for this criterion was found here."
            out += [f"### {self.title(r)}", "", self.clean(comment), ""]
            out += [f"- {self.citation(c)}" for c in r["citations"]] + [""]
        return out or [self.wording["no_strengths"], ""]

    def improve(self):
        if self.concise:
            return self.concise_improve()
        out = []
        optional = self.rules["optional_improvements_for_met"]
        for r in self.entry["criteria"]:
            not_met = r["final_status"] == "Not Met"
            if not not_met:
                if not (optional and r["raw_verdict"] in ("partially_met", "borderline")
                        and (r["improvement_comment"] or r["improvement_questions"])):
                    continue
            suffix = f" - {self.action_label(r)}" if self.action_label(r) else ""
            out += [f"### {self.title(r)}" + (suffix if not_met else " (optional - this does not change your result)"), ""]
            if r["improvement_comment"]:
                out += [self.clean(r["improvement_comment"]), ""]
            elif not_met and r["needs_review"]:
                out += ["Your assessor has not yet been able to confirm evidence for this criterion.", ""]
            for item in r["missing_items"] if not_met else []:
                out.append(f"- Missing evidence: {self.clean(item)}")
            places = r["improvement_locations"] or r["citations"]
            if places:
                out.append("- Where to look in your work:")
                out += [f"  - {self.citation(c, with_quote=False)}" for c in places]
            else:
                out.append(f"- Location: no part of {self.searched} was found to address this. "
                           f"{self.reviewed_files()}")
            if r["improvement_questions"]:
                out.append("- Questions for you to answer in your own words:")
                out += [f"  - {self.clean(q)}" for q in r["improvement_questions"]]
            out.append("")
        if not out:  # say so even when document checks follow
            out = [self.wording["no_improvements"], ""]
        return out + self.housekeeping()

    def housekeeping(self):
        out, lid = [], self.entry["learner_id"]
        reviewed = set(self.entry["files_reviewed"])
        if self.rules["include_date_findings_for_learner"] and self.audit:
            window = " to ".join("{2}/{1}/{0}".format(*self.audit["window"][k].split("-"))
                                 for k in ("start", "end"))
            by_file = {}
            for f in self.audit["findings"]:
                if f["learner_id"] == lid and f["file"] in reviewed and f["category"] != "metadata":
                    where = "file name" if f["category"] == "filename" else self.clean(f["location"])
                    by_file.setdefault(f["file"], []).append(f"'{self.clean(f['raw'])}' ({where})")
            if by_file:
                out.append(f"- Dates outside {window} (day/month/year). Check each one is correct for that "
                           "piece of work. This does not change any criterion decision.")
                out += [f"  - {self.clean(name)}: {'; '.join(dict.fromkeys(items))}"
                        for name, items in by_file.items()]
        if self.rules["include_hygiene_findings_for_learner"] and self.hygiene:
            wanted = {"long_path", "empty_file", "protected_file", "unreadable_file", "sparse_file",
                      "unsupported_file", "unsupported_archive", "temp_system_file"}
            out += [f"- File check ({f['type'].replace('_', ' ')}): {self.clean(f['path'])}. "
                    "Can you check this file before you resubmit?"
                    for f in self.hygiene["findings"] if f["learner_id"] == lid and f["type"] in wanted]
        return ["### Document checks", "", *out, ""] if out else []

    def decision_text(self, result):
        label = self.wording["accepted" if result["decision"] == "Accepted" else "not_accepted"]
        if result["needs_review"]:
            label += f" ({self.wording['pending_note']})"
        elif self.action_label(result):
            label += f" - {self.action_label(result)}"
        return label

    def decisions(self):
        rows = [(f"AC {r['criterion_id']}", safe(r["text"]), self.decision_text(r))
                for r in self.entry["criteria"]]
        total = self.entry["overall"]
        label = self.wording["accepted" if total["decision"] == "Accepted" else "not_accepted"]
        if total["needs_review"]:
            label += f" ({self.wording['pending_note']})"
        scope = ""
        if self.entry["scope"] == "subset":
            scope = " - selected criteria only; this is not a decision on the whole unit"
        return [mdutil.table(["Criterion", "Requirement", "Evidence decision"], rows), "",
                f"**Overall: {label}** - {total['accepted']} of {total['assessed']} "
                f"criteria accepted{scope}.", ""]

    def render(self, held: bool) -> str:
        out = [f"# Assessment feedback - {safe(self.entry['learner_name'])}", "",
               f"Unit: {safe(self.evaluation['unit_code'])} - {safe(self.evaluation['unit_title'])}", ""]
        if held:
            out += [f"> **{self.wording['held_banner']}**", ""]
        out += self.sections()
        return "\n".join(out).rstrip() + "\n"


def markdown_to_docx(markdown: str) -> bytes:
    """Convert the limited Markdown produced above."""
    from docx import Document
    document = Document()
    lines, index = markdown.split("\n"), 0

    def add(text, style=None):
        paragraph = document.add_paragraph(style=style)
        for n, chunk in enumerate(text.split("**")):
            if chunk:
                paragraph.add_run(chunk.replace("&lt;", "<")).bold = bool(n % 2)

    while index < len(lines):
        line = lines[index]
        heading = re.match(r"(#{1,3}) (.*)", line)
        if heading:
            document.add_heading(heading.group(2), level=len(heading.group(1)))
        elif line.startswith("|"):
            rows = []
            while index < len(lines) and lines[index].startswith("|"):
                if not re.fullmatch(r"[|\-: ]+", lines[index]):
                    cells = re.split(r"(?<!\\)\|", lines[index].strip().strip("|"))
                    rows.append([c.strip().replace("\\|", "|").replace("&lt;", "<") for c in cells])
                index += 1
            table = document.add_table(rows=len(rows), cols=len(rows[0]), style="Table Grid")
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    table.cell(r, c).text = value
            continue
        elif line.startswith("    - "):
            add(line[6:], "List Bullet 3")
        elif line.startswith("  - "):
            add(line[4:], "List Bullet 2")
        elif line.startswith("- "):
            add(line[2:], "List Bullet")
        elif line.startswith("> "):
            add(line[2:], "Intense Quote")
        elif line.strip():
            add(line)
        index += 1
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def shortened_note(labels) -> str:
    return (f"Learner comment shortened to fit the length limit for {', '.join(dict.fromkeys(labels))}: "
            "read it and check nothing important was cut.")


def clear_generated(folder):
    if not fsutil.exists(folder):
        return
    for name in os.listdir(fsutil.lp(folder)):
        if re.search(r"_feedback\.(md|docx)$", name) and not name.startswith("~$"):  # not Word's own files
            os.remove(fsutil.lp(folder / name))


def load_rules(run, rules_path=None, output_format=None) -> dict:
    rules = run.resolve_config("feedback_rules", rules_path)
    if output_format:
        rules["format"] = output_format
    if rules["format"] not in ("md", "docx", "both"):
        raise runs.RunError("feedback format must be md, docx or both")
    if rules.get("layout", "detailed") not in LAYOUTS:
        raise runs.RunError(f"feedback layout must be one of: {', '.join(LAYOUTS)}")
    return rules


def optional_audits(run):
    """(date audit or None, hygiene report or None)."""
    def load(filename, schema):
        path = run / "audits" / filename
        if not fsutil.exists(path):
            return None
        data = fsutil.read_json(path)
        schemas.validate(data, schema, filename)
        return data

    return load("flagged_dates.json", "date_audit"), load("hygiene_report.json", "hygiene_report")


def run_feedback(run, rules_path=None, output_format=None) -> dict:
    if run.meta.get("mode") == "qualification":
        raise runs.RunError("A qualification run is written only after criteria are chosen per assignment.")
    rules = load_rules(run, rules_path, output_format)
    manifest = run.load_manifest()
    folder = run / "evaluations"
    names = sorted(n for n in os.listdir(fsutil.lp(folder)) if n.endswith("_evaluation.json"))
    if not names:
        raise runs.RunError("No evaluation results. Run criteria_evaluator first.")
    evaluations = []
    for name in names:
        document = fsutil.read_json(folder / name)
        schemas.validate(document, "evaluation", name)
        evaluations.append(document)

    audit, hygiene = optional_audits(run)
    roster = {l["learner_id"]: l for l in manifest["learners"]}
    stems = learner_stems(roster)

    released_dir = run / "outputs" / "learner_feedback"
    held_dir = run / "outputs" / "learner_feedback_held"
    clear_generated(released_dir)  # never leave an out-of-date decision behind
    clear_generated(held_dir)
    results, withheld = {}, []
    for evaluation in evaluations:
        for entry in evaluation["learners"]:
            lid = entry["learner_id"]
            if entry["state"] != "evaluated":
                withheld.append((entry["learner_name"], evaluation["unit_code"],
                                 f"{entry['state']}: {entry['message']}"))
                continue
            redact = Redactor(roster[lid], manifest["learners"])
            builder = LearnerFeedback(evaluation, entry, rules, redact, audit, hygiene)
            held = entry["overall"]["needs_review"]
            text = builder.render(held)
            leaks = redact.leaks(text)
            if builder.shortened:
                entry["attention"] = entry["attention"] + [shortened_note(builder.shortened)]
            if leaks:
                withheld.append((entry["learner_name"], evaluation["unit_code"],
                                 f"NOT WRITTEN: text still contained another learner's name ({', '.join(leaks)})"))
                continue
            stem = stems[lid]
            if len(evaluations) > 1:
                stem += "_" + fsutil.slug(evaluation["unit_code"])
            target = held_dir if held else released_dir
            written = []
            if rules["format"] in ("md", "both"):
                fsutil.write_text(target / f"{stem}_feedback.md", text)
                written.append(f"{target.name}/{stem}_feedback.md")
            if rules["format"] in ("docx", "both"):
                fsutil.write_bytes(target / f"{stem}_feedback.docx", markdown_to_docx(text))
                written.append(f"{target.name}/{stem}_feedback.docx")
            results[(evaluation["unit_code"], lid)] = {
                "held": held, "files": written, "redactions": redact.count,
                "digest": tracker.results_digest(entry)}

    fsutil.write_json(run / "outputs" / "unit_feedback_index.json", {"entries": [
        {"unit_code": unit, "learner_id": lid, "held": r["held"], "files": r["files"], "digest": r["digest"]}
        for (unit, lid), r in results.items()]})
    fsutil.write_text(run / "outputs" / "assessor_summary.md",
                      assessor_summary(run, manifest, evaluations, audit, hygiene, results, withheld))
    held = sum(r["held"] for r in results.values())
    info = {"released": len(results) - held, "held": held, "not_written": len(withheld)}
    run.record_stage("feedback_formatter", "complete", **info)
    return info


def assessor_summary(run, manifest, evaluations, audit, hygiene, results, withheld) -> str:
    out = ["# Assessor summary (internal - do not send to learners)", "",
           f"- Run: `{manifest['run_id']}`", f"- Input folder: `{manifest['input_root']}`",
           f"- Generated: {runs.now()}", ""]
    if any(e["judge_provider"] == "keyword" for e in evaluations):
        out += ["> **PROVISIONAL:** keyword triage was used. It matches words and does not assess. "
                "Every result needs a real judgement.", ""]
    if audit is None:
        out += ["> The date audit has not been run for this run folder.", ""]
    for evaluation in evaluations:
        applied = ", ".join(f"{k}={v}" for k, v in evaluation["rules"].items())
        out += [f"## Unit {evaluation['unit_code']} - {evaluation['unit_title']}", "",
                f"Judge: `{evaluation['judge_provider']}` | Scope: {evaluation['scope']} "
                f"({len(evaluation['criteria_assessed'])} criteria) | {applied}", ""]
        rows = []
        for entry in evaluation["learners"]:
            record = results.get((evaluation["unit_code"], entry["learner_id"]))
            if record is None:
                rows.append((entry["learner_name"], "-", "-", "-", entry["state"], "-"))
                continue
            total = entry["overall"]
            gaps = ", ".join(r["criterion_id"] for r in entry["criteria"]
                             if r["final_status"] == "Not Met") or "none"
            review = ", ".join(r["criterion_id"] for r in entry["criteria"] if r["needs_review"]) or "none"
            rows.append((entry["learner_name"], f"{total['accepted']}/{total['assessed']} - {total['decision']}",
                         gaps, review, "HOLD" if record["held"] else "Ready", "; ".join(record["files"])))
        out += [mdutil.table(["Learner", "Accepted", "Not met", "Needs your review", "Release", "Feedback file"], rows), ""]
        for entry in evaluation["learners"]:
            if entry["state"] != "evaluated":
                continue
            out += [f"### {entry['learner_name']} ({entry['learner_id']}) - {evaluation['unit_code']}", ""]
            for r in entry["criteria"]:
                flags = r["review_reasons"] + r["rules_applied"]
                if r["suppressed_missing_items"]:
                    flags.append("suppressed: " + "; ".join(r["suppressed_missing_items"]))
                if r["unverified_citations"]:
                    flags.append(f"{len(r['unverified_citations'])} quote(s) not found in evidence")
                out.append(f"- **AC {r['criterion_id']}**: {r['final_status']} (judge: {r['raw_verdict']})"
                           + (f" - {mdutil.one_line(r['rationale'], 300)}" if r["rationale"] else ""))
                out += [f"  - {mdutil.one_line(f, 300)}" for f in flags]
            for title, items in (("Attention", entry["attention"]),
                                 ("Assessor notes", entry["assessor_notes"]),
                                 ("Cross-unit references", entry["cross_unit_references"]),
                                 ("Files excluded from judging",
                                  [f"{x['file']} - {x['reason']}" for x in entry["files_excluded"]])):
                if items:
                    out += ["", f"**{title}**", ""] + [f"- {mdutil.one_line(i, 600)}" for i in items]
            record = results.get((evaluation["unit_code"], entry["learner_id"]))
            if record and record["redactions"]:
                out += ["", f"{record['redactions']} mention(s) of another learner were redacted from "
                            "this feedback - check the source evidence."]
            out.append("")
    if withheld:
        out += ["## Feedback not produced", "", mdutil.table(["Learner", "Unit", "Why"], withheld), ""]
    names = {l["learner_id"]: l["name"] for l in manifest["learners"]}
    out += ["## Date and consistency audit", ""]
    if audit:
        counts = {}
        for item in audit["findings"] + audit["consistency"]:
            counts[item["learner_name"]] = counts.get(item["learner_name"], 0) + 1
        out += [f"Window {audit['window']['start']} to {audit['window']['end']}: {len(audit['findings'])} flagged "
                f"date(s), {len(audit['consistency'])} consistency note(s), {len(audit['suppressed'])} "
                "suppressed by exceptions. Detail: `audits/date_audit_summary.md`.", ""]
        if audit["findings"]:
            out += [mdutil.table(["Learner", "File", "Location", "Written", "Status"],
                                 [(f["learner_name"], f["file"], f["location"], f["raw"], f["status"])
                                  for f in audit["findings"]]), ""]
        if audit["consistency"]:
            out += [mdutil.table(["Learner", "File", "Location", "Detail"],
                                 [(c["learner_name"], c["file"], c["location"], c["detail"])
                                  for c in audit["consistency"]]), ""]
    else:
        out += ["Not run.", ""]
    out += ["## File hygiene", ""]
    if hygiene and hygiene["findings"]:
        out += [mdutil.table(["Learner", "Severity", "Type", "Path", "Detail"],
                             [(names.get(f["learner_id"], "-"), f["severity"], f["type"], f["path"],
                               mdutil.one_line(f["detail"], 200))
                              for f in hygiene["findings"] if f["severity"] != "info"]) , "",
                "Full list: `audits/hygiene_report.md`.", ""]
    else:
        out += ["No issues recorded.", ""]
    return "\n".join(out)
