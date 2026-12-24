"""Deterministic enforcement of the marking rules on top of a judge's raw verdicts.

Nothing here trusts the judge: quotes are checked against the extracted evidence,
locations come from the evidence cache, and learner-facing prompts are filtered.
"""
from __future__ import annotations

import re
import unicodedata

from ..core import classify

MIN_QUOTE = 12
MIN_RELOCATE = 25
SAMPLE_ANSWER = re.compile(
    r"(model|sample|example|suggested|ideal) (answer|response|wording|paragraph)"
    r"|you (could|can|might|should|may) (write|say|state something like)"
    r"|(for example|e\.g\.)[,:]? [\"'“‘]"
    r"|(write|say) something like|answer:\s*[\"'“‘]", re.I)


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"}))
    return re.sub(r"\s+", " ", text).strip().lower()


class EvidenceIndex:
    """Only segments that were actually sent to the judge can be cited."""

    def __init__(self, used: list, request: dict):
        sent = {s["segment_id"] for f in request["evidence"] for s in f["segments"]}
        # Earlier file versions may only be cited for the criteria that ask about versions.
        self.version_only = {s["segment_id"] for f in request["evidence"] if f.get("version_evidence_only")
                             for s in f["segments"]}
        self.version_criteria = {c["criterion_id"] for c in request.get("criteria", [])
                                 if c.get("uses_earlier_versions")}
        self.segments = {}
        for rec in used:
            for seg in rec["segments"]:
                if seg["segment_id"] in sent:
                    self.segments[seg["segment_id"]] = (rec, seg, normalise(seg["text"]))

    def reference(self, segment_id: str, quote: str = "") -> dict:
        rec, seg, _ = self.segments[segment_id]
        return {"segment_id": segment_id, "doc_id": rec["doc_id"], "file": rec["rel_path"],
                "location": seg["location"], "section": seg["section"], "quote": quote}

    def allowed(self, segment_id: str, criterion_id) -> bool:
        return segment_id not in self.version_only or criterion_id in self.version_criteria

    def verify(self, citation: dict, criterion_id=None):
        """Return (reference or None, was_relocated)."""
        quote = normalise(citation["quote"]).strip(' "')
        if not quote:
            return None, False
        entry = (self.segments.get(citation["segment_id"])
                 if self.allowed(citation["segment_id"], criterion_id) else None)
        if entry and quote in entry[2] and (len(quote) >= MIN_QUOTE or quote == entry[2]):
            return self.reference(citation["segment_id"], citation["quote"].strip()), False
        if len(quote) >= MIN_RELOCATE:
            for segment_id, (_, _, text) in self.segments.items():
                if quote in text and self.allowed(segment_id, criterion_id):
                    return self.reference(segment_id, citation["quote"].strip()), True
        return None, False


def safe_comment(text: str) -> str:
    return "" if SAMPLE_ANSWER.search(text or "") else (text or "").strip()[:800]


def safe_questions(questions: list) -> list:
    return [q.strip() for q in questions or []
            if q.strip().endswith("?") and len(q) <= 300 and not SAMPLE_ANSWER.search(q)]


def _without_sentences(text: str, patterns) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(s for s in sentences if not classify.matches(patterns, s)).strip()


def apply_rules(outcome: dict, criterion: dict, answer, index: EvidenceIndex, rules: dict,
                context: dict) -> dict:
    """context: {"truncated": bool, "unreadable_files": bool, "provisional": bool}"""
    applied, review = [], []
    if answer is None:
        answer = {"verdict": "cannot_determine", "citations": [],
                  "rationale": "the judge returned no entry for this criterion"}
        review.append("the judge did not return a result for this criterion")
    raw = answer["verdict"]

    citations, unverified = [], []
    for item in answer["citations"]:
        reference, moved = index.verify(item, criterion["id"])
        if reference is None:
            unverified.append(item)
        elif reference not in citations:
            citations.append(reference)
            if moved:
                applied.append("citation location corrected from the evidence cache")

    missing = [m for m in answer.get("missing_items", []) if m.strip()]
    questions = answer.get("improvement_questions", [])
    comment = answer.get("improvement_comment", "")
    suppressed = []
    patterns = rules["declarations"]["patterns"]
    declarations_waived = False
    if rules.get("ignore_declarations") and not classify.matches(patterns, criterion["text"]):
        suppressed = [m for m in missing if classify.matches(patterns, m)]
        if suppressed:
            applied.append("ignore_declarations: declaration/signature items removed from missing evidence")
        declarations_waived = bool(missing) and len(suppressed) == len(missing)
        missing = [m for m in missing if m not in suppressed]
        questions = [q for q in questions if not classify.matches(patterns, q)]
        comment = _without_sentences(comment, patterns)

    if raw == "met":
        status = "Met"
    elif declarations_waived and raw in ("not_met", "partially_met", "borderline"):
        status = "Met"
        applied.append("ignore_declarations: the only gaps were declarations/signatures")
    elif raw in ("partially_met", "borderline"):
        status = "Met" if rules.get("partial_as_met") else "Not Met"
        applied.append(f"partial_as_met={bool(rules.get('partial_as_met'))}: {raw} -> {status}")
    else:
        status = "Not Met"
        if raw == "cannot_determine":
            review.append("the judge could not determine this from the evidence")

    if status == "Met" and rules.get("require_verified_citation_for_met") and not citations:
        review.append("no quoted citation could be found in the learner's current evidence")
    if status == "Not Met" and context["truncated"]:
        review.append("evidence was too large to send in full")
    if status == "Not Met" and context["unreadable_files"] and rules.get("review_not_met_when_unreadable_files"):
        review.append("some current files are unreadable or sparse and may hold this evidence")
    if context["provisional"]:
        review.append("provisional keyword triage - not an assessment")

    accepted = status == "Met" and not review
    questions = safe_questions(questions)
    comment = safe_comment(comment)
    if status == "Not Met" and not questions:
        questions = [f"Where does your own work show that you can meet this requirement: "
                     f"\"{criterion['text'].rstrip('.')}\"? What evidence could you add?"]
    wanted = [i for i in answer.get("improvement_segment_ids", []) if i in index.segments]
    locations = [index.reference(i) for i in wanted if index.allowed(i, criterion["id"])]
    return {
        "criterion_id": criterion["id"],
        "learning_outcome": f"{outcome['id']} {outcome.get('title', '')}".strip(),
        "text": criterion["text"], "raw_verdict": raw, "final_status": status,
        "decision": "Accepted" if accepted else "Not Accepted",
        "needs_review": bool(review), "review_reasons": review, "rules_applied": applied,
        "citations": citations, "unverified_citations": unverified,
        "strength_comment": safe_comment(answer.get("strength_comment", "")) if status == "Met" else "",
        "improvement_comment": comment, "improvement_questions": questions,
        "missing_items": missing, "suppressed_missing_items": suppressed,
        "improvement_locations": locations, "rationale": answer.get("rationale", ""),
    }


def apply_override(result: dict, override: dict) -> None:
    """A named assessor's decision replaces the pipeline's."""
    status = override["decision"]
    result.update(final_status=status, needs_review=False, review_reasons=[],
                  decision="Accepted" if status == "Met" else "Not Accepted")
    result["rules_applied"].append(
        f"assessor override by {override['assessor']}: {status} - {override['reason']}")
    if override.get("learner_comment"):
        key = "strength_comment" if status == "Met" else "improvement_comment"
        result[key] = override["learner_comment"]
    if status == "Not Met":
        result["strength_comment"] = ""
        if not result["improvement_questions"]:
            result["improvement_questions"] = [
                f"What evidence will you add to show: \"{result['text'].rstrip('.')}\"?"]


def overall(results: list, provisional: bool) -> dict:
    accepted = sum(r["decision"] == "Accepted" for r in results)
    return {"decision": "Accepted" if results and accepted == len(results) else "Not Accepted",
            "accepted": accepted, "assessed": len(results),
            "needs_review": any(r["needs_review"] for r in results),
            "provisional": provisional and any(r["needs_review"] for r in results)}
