"""Audit dates in current, non-CV evidence. Reads the cache only; changes no files.

Input : cache/extracted_evidence.jsonl + date rules (+ draft/declaration patterns)
Output: audits/flagged_dates.json (schemas/date_audit.schema.json) + date_audit_summary.md
        audits/<learner>_date_checks.md (assessor only; never part of learner feedback)
"""
from __future__ import annotations

import datetime as dt
import os
import re

from ..core import classify, config, fsutil, mdutil, runs, schemas
from ..core.names import learner_stems
from .dates import find_dates

DOB = r"\b(?:date of birth|d\.?o\.?b\.?|born)\b"


def _iso(value, label):
    if value is None:
        return None
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise config.ConfigError(f"{label} must be YYYY-MM-DD, got '{value}'") from None


class Auditor:
    def __init__(self, cfg, marking_rules):
        self.cfg, self.marking = cfg, marking_rules
        window = cfg["allowed_window"]
        self.start = _iso(window.get("start"), "allowed_window.start")
        self.end = _iso(window.get("end"), "allowed_window.end")
        if not self.start or not self.end:
            raise config.ConfigError(
                "No allowed date window. Set allowed_window in a date rules file (--date-rules) "
                "or pass --date-from and --date-to.")
        if self.start > self.end:
            raise config.ConfigError("The date window starts after it ends.")
        self.as_of = _iso(cfg.get("as_of"), "as_of") or dt.date.today()
        self.findings, self.info, self.suppressed, self.consistency, self.skipped = [], [], [], [], []
        self.roles = {}

    # ---------------------------------------------------------- judgement --
    def inside(self, first, last=None):
        return first <= self.end and (last or first) >= self.start

    def status(self, f):
        alt_inside = self.inside(f.alternative) if f.alternative else None
        if self.inside(f.date, f.last):
            if alt_inside is False and self.cfg.get("ambiguous_policy") == "flag_any_outside":
                return "ambiguous"
            return None
        if alt_inside:
            return "ambiguous"
        if f.date > self.as_of:
            return "future"
        return "before_window" if f.last < self.start else "after_window"

    def entry(self, rec, location, category, f, status, context, reason=""):
        raw = f.raw
        if re.search(DOB, context, re.I):  # do not copy dates of birth into reports
            context, raw = "[date of birth - not reproduced]", "[redacted]"
            value, alternative = "[redacted]", None
        else:
            value = f.date.strftime("%Y-%m" if f.precision == "month" else "%Y-%m-%d")
            alternative = f.alternative.isoformat() if f.alternative else None
        return {"learner_id": rec["learner_id"], "learner_name": rec["learner_name"],
                "evidence_role": self.roles.get(rec["doc_id"], "learner evidence"),
                "file": rec["rel_path"], "location": location, "category": category, "raw": raw,
                "date": value, "alternative_date": alternative, "precision": f.precision,
                "status": status, "context": mdutil.one_line(context, 200), "reason": reason}

    def declaration_context(self, rec, position, line, section):
        patterns = self.marking["declarations"]["patterns"]
        if classify.matches(patterns, line) or classify.matches(patterns, section):
            return True
        # "Date: 01/02/2025" sitting beside "Learner signature"
        if re.match(r"^\W*(?:date[d]?)?\W*[\d./\- ]{6,12}\W*$", line, re.I):
            around = rec["segments"][max(position - 2, 0): position + 2]
            return any(classify.matches(patterns, s["text"]) for s in around)
        return False

    def consider(self, rec, location, category, f, context, line, position=None, section=""):
        status = self.status(f)
        if status is None:
            return
        handling = {"screenshot": self.cfg["screenshot_handling"], "metadata": self.cfg["metadata_handling"],
                    "filename": self.cfg["filename_handling"]}.get(category, "flag")
        if handling == "ignore":
            self.suppressed.append(self.entry(rec, location, category, f, status, context,
                                              f"{category} dates ignored by config"))
            return
        if (self.cfg["declarations"]["exclude"] and position is not None
                and self.declaration_context(rec, position, line, section)):
            self.suppressed.append(self.entry(rec, location, category, f, status, context,
                                              "declaration / signature date"))
            return
        past = self.cfg["past_events"]
        if past["exclude"] and f.last < self.start and classify.matches(past["patterns"], context):
            self.suppressed.append(self.entry(rec, location, category, f, status, context,
                                              "describes a past event"))
            return
        target = self.findings if handling == "flag" else self.info
        target.append(self.entry(rec, location, category, f, status, context))

    # --------------------------------------------------------------- scan --
    def dates_in(self, text, allow_compact=False, rejected=None):
        return find_dates(text, self.cfg["numeric_order"], self.cfg["two_digit_year_pivot"],
                          allow_compact, self.cfg.get("check_month_year", True),
                          bool(self.cfg.get("strict_numeric_order")), rejected)

    def scan_document(self, rec):
        cv_cfg = self.cfg["cv"]
        orders = {}
        for position, seg in enumerate(rec["segments"]):
            category = "screenshot" if seg["kind"] == "image_ocr" else "content"
            cv_section = cv_cfg["exclude"] and classify.matches(cv_cfg["heading_patterns"], seg["section"])
            rejected = []
            found = self.dates_in(seg["text"], rejected=rejected)
            if self.cfg.get("strict_numeric_order"):
                for raw in rejected:
                    self.note("not_a_valid_date", rec, seg["location"],
                              f"'{raw}' is not a valid {self.cfg['numeric_order']} date (or is mistyped); "
                              "it was NOT read in any other order")
            for f in found:
                around = self.cfg["past_events"]["context_chars"]
                line_start = seg["text"].rfind("\n", 0, f.start) + 1
                line_end = seg["text"].find("\n", f.end)
                line = seg["text"][line_start: line_end if line_end >= 0 else len(seg["text"])]
                context = seg["text"][max(line_start, f.start - around): f.end + around].split("\n")[0]
                if f.order and category == "content":
                    orders.setdefault(f.order, f"{f.raw} ({seg['location']})")
                if cv_section:
                    status = self.status(f)
                    if status:
                        self.suppressed.append(self.entry(rec, seg["location"], category, f, status,
                                                          context, "inside a CV section"))
                    continue
                self.consider(rec, seg["location"], category, f, context, line, position, seg["section"])
        if len(orders) == 2:
            self.note("mixed_date_order", rec, "",
                      f"uses both day-first ({orders['DMY']}) and month-first ({orders['MDY']}) dates")
        if self.cfg["scan"]["filenames"]:
            name = classify.name_parts(rec)[-1]
            for f in self.dates_in(name.replace("_", " "), allow_compact=True):
                self.consider(rec, "File name", "filename", f, name, name)
        if self.cfg["scan"]["metadata"]:
            self.scan_metadata(rec)

    def scan_metadata(self, rec):
        seen = {}
        for key, value in rec["metadata"].items():
            if key.lower() not in ("created", "modified", "lastprinted", "creationdate", "moddate",
                                   "datetimeoriginal"):
                continue
            text = re.sub(r"^D:(\d{8}).*", r"\1", value)
            text = re.sub(r"^(\d{4}):(\d\d):(\d\d)", r"\1-\2-\3", text)  # EXIF
            found = self.dates_in(text[:10] if text[:4].isdigit() and "-" in text[:10] else text, True)
            if found:
                seen[key.lower()] = found[0].date
                self.consider(rec, f"File property '{key}'", "metadata", found[0],
                              f"{key}: {value}", value)
        created = seen.get("created") or seen.get("creationdate")
        modified = seen.get("modified") or seen.get("moddate")
        if created and modified and created > modified:
            self.note("created_after_modified", rec, "File properties",
                      f"created {created} is later than modified {modified}")

    def note(self, kind, rec, location, detail):
        self.consistency.append({"type": kind, "learner_id": rec["learner_id"],
                                 "learner_name": rec["learner_name"], "file": rec["rel_path"],
                                 "location": location, "detail": detail})

    def check_unit_codes(self, rec, legacy: dict):
        for code, current in legacy.items():
            pattern = re.compile(r"(?<![A-Za-z0-9])" + re.escape(code).replace("/", r"\s*/\s*")
                                 + r"(?![A-Za-z0-9])", re.I)
            for seg in rec["segments"]:
                if pattern.search(seg["text"]):
                    suffix = f" (current code: {current})" if current else ""
                    self.note("old_unit_code", rec, seg["location"], f"contains old unit code {code}{suffix}")


def run_audit(run, rules_path=None, marking_path=None, unit_paths=None,
              date_from=None, date_to=None) -> dict:
    cfg = run.resolve_config("date_rules", rules_path)
    if date_from:
        cfg["allowed_window"]["start"] = date_from
    if date_to:
        cfg["allowed_window"]["end"] = date_to
    if date_from or date_to:
        run.save_snapshot("date_rules", cfg)
    marking = run.resolve_config("marking_rules", marking_path)
    auditor = Auditor(cfg, marking)
    legacy = {code: "" for code in cfg.get("legacy_unit_codes") or []}
    for unit in run.resolve_units(unit_paths):
        legacy.update({code: unit["unit_code"] for code in unit.get("legacy_codes", [])})

    by_learner = {}
    for record in run.load_evidence():
        by_learner.setdefault(record["learner_id"], []).append(record)
    scanned = 0
    for records in by_learner.values():
        drafts = classify.classify_drafts(records, marking)
        for rec in records:
            reason = None
            if drafts[rec["doc_id"]]["is_draft"] and not cfg["scan"]["include_drafts"]:
                reason = "earlier draft"
            elif classify.is_non_evidence(rec, marking):
                if cfg["scan"].get("include_non_evidence"):
                    auditor.roles[rec["doc_id"]] = "assessor / course document"
                else:
                    reason = "course material"
            if reason is None:
                auditor.check_unit_codes(rec, legacy)  # CVs are still checked for old codes
                if cfg["cv"]["exclude"] and classify.is_cv(rec, cfg["cv"]):
                    reason = "CV (dates not audited)"
            if reason:
                auditor.skipped.append({"learner_id": rec["learner_id"], "file": rec["rel_path"],
                                        "reason": reason})
                continue
            scanned += 1
            auditor.scan_document(rec)

    report = {"schema_version": 1, "run_id": run.meta["run_id"], "generated": runs.now(),
              "window": {"start": auditor.start.isoformat(), "end": auditor.end.isoformat()},
              "as_of": auditor.as_of.isoformat(), "numeric_order": cfg["numeric_order"],
              "findings": auditor.findings, "info": auditor.info, "suppressed": auditor.suppressed,
              "consistency": auditor.consistency, "documents_skipped": auditor.skipped}
    schemas.validate(report, "date_audit")
    fsutil.write_json(run / "audits" / "flagged_dates.json", report)
    fsutil.write_text(run / "audits" / "date_audit_summary.md", summarise(report, scanned))
    write_learner_checks(run, report)
    info = {"documents_scanned": scanned, "flagged": len(auditor.findings),
            "informational": len(auditor.info), "suppressed": len(auditor.suppressed),
            "consistency": len(auditor.consistency)}
    run.record_stage("date_auditor", "complete", **info)
    return info


def uk(value: str) -> str:
    """ISO -> day/month/year for the readable report."""
    parts = str(value).split("-")
    return "/".join(reversed(parts)) if all(p.isdigit() for p in parts) else str(value)


def write_learner_checks(run, report) -> None:
    """One assessor-only date file per learner, kept apart from learner feedback."""
    folder = run / "audits"
    for name in os.listdir(fsutil.lp(folder)):
        if name.endswith("_date_checks.md"):
            os.remove(fsutil.lp(folder / name))
    roster = {l["learner_id"]: l for l in run.load_manifest()["learners"]}
    for lid, stem in learner_stems(roster).items():
        fsutil.write_text(folder / f"{stem}_date_checks.md", learner_checks(report, lid, roster[lid]["name"]))


def learner_checks(report, learner_id, name) -> str:
    def mine(key):
        return [item for item in report[key] if item["learner_id"] == learner_id]

    findings = mine("findings")
    out = [f"# Date checks - {mdutil.one_line(name)}", "",
           "**For the assessor. This is not learner feedback. A date never changes a criterion decision.**", "",
           f"Allowed window: {uk(report['window']['start'])} to {uk(report['window']['end'])} "
           f"(day/month/year; as of {uk(report['as_of'])}). 'Written' is copied as it appears; "
           "'Read as' is day/month/year."]
    assessor = [f for f in findings if f.get("evidence_role") == "assessor / course document"]
    for title, rows in (("Learner evidence: dates to check", [f for f in findings if f not in assessor]),
                        ("Assessor and course documents: dates to check", assessor)):
        out += ["", f"## {title} ({len(rows)})", ""]
        out.append(mdutil.table(["File", "Where", "Written", "Read as (d/m/y)", "Status"], [
            (r["file"], "file name" if r["category"] == "filename" else r["location"], r["raw"],
             uk(r["date"]) + (f" or {uk(r['alternative_date'])}" if r["alternative_date"] else ""),
             r["status"].replace("_", " ")) for r in rows]) if rows else "None.")
    checks = mine("consistency")
    out += ["", f"## Consistency checks ({len(checks)})", ""]
    out.append(mdutil.table(["File", "Where", "Check", "Detail"], [
        (c["file"], c["location"], c["type"].replace("_", " "), c["detail"]) for c in checks])
        if checks else "None.")
    out += ["", "## Not flagged", "",
            f"- {len(mine('info'))} informational date(s), such as file properties.",
            f"- {len(mine('suppressed'))} date(s) suppressed by the exception rules."]
    out += [f"- Not audited: {s['file']} - {s['reason']}" for s in mine("documents_skipped")]
    out += ["", "Full detail: `flagged_dates.json` and `date_audit_summary.md`."]
    return "\n".join(out) + "\n"


def summarise(report, scanned) -> str:
    out = ["# Date and consistency audit", "",
           f"Allowed window: **{uk(report['window']['start'])}** to **{uk(report['window']['end'])}** "
           f"(day/month/year; as of {uk(report['as_of'])}, numeric dates read {report['numeric_order']}).",
           f"Documents scanned: {scanned}. No files were modified."]

    def section(title, rows):
        out.extend(["", f"## {title} ({len(rows)})", ""])
        if rows:
            out.append(mdutil.table(
                ["Learner", "Document type", "File", "Location", "Written", "Read as (d/m/y)", "Status", "Context"],
                [(r["learner_name"], r.get("evidence_role", ""), r["file"], r["location"], r["raw"],
                  uk(r["date"]) + (f" or {uk(r['alternative_date'])}" if r["alternative_date"] else ""),
                  r["status"], mdutil.one_line(r["context"], 90)) for r in rows]))
        else:
            out.append("None.")

    section("Flagged dates", report["findings"])
    section("Informational (not flagged)", report["info"])
    out.extend(["", f"## Consistency checks ({len(report['consistency'])})", ""])
    out.append(mdutil.table(["Learner", "File", "Location", "Check", "Detail"],
                            [(c["learner_name"], c["file"], c["location"], c["type"], c["detail"])
                             for c in report["consistency"]]) if report["consistency"] else "None.")
    reasons = {}
    for item in report["suppressed"]:
        reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
    out.extend(["", "## Exceptions applied", ""])
    out.extend([f"- {k}: {v} date(s) suppressed" for k, v in sorted(reasons.items())] or ["- None."])
    out.extend([f"- {s['learner_id']} '{s['file']}': skipped - {s['reason']}"
                for s in report["documents_skipped"]])
    return "\n".join(out) + "\n"
