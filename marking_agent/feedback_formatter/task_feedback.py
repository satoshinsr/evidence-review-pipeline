"""One feedback file for one submitted task, its sections always in this order:

    Earlier Feedback / Strengths / Next Steps / Criteria Met

"Earlier Feedback" is there only when there is earlier feedback; with none, the file starts at
"Strengths". It is written ABOUT the learner (third person). "Strengths"
has one line for every criterion listed under "Criteria Met", so the two sections
cannot disagree. "Next Steps" starts with anything still to achieve, then what the marking
found in the content and answers, then its notes on the criteria, then groups polish points under
version naming and file organisation, formatting consistency, and accuracy and spelling; a group
appears only when it has a point.

render() refuses text that addresses the learner as "you" or that names a tool or a role the reader
should not see, so a wrong sentence is never written to a learner's file by accident. assessor_point()
restates a note the marking wrote for the assessor, and name_points() gives the naming and version
suggestions that can be read from file names alone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.feedback_sections import BANNED, NO_PREVIOUS, QUOTED, SECTIONS, tone_problems  # noqa: F401

NO_POLISH = ("All assessment criteria linked to this task are met, and no content, version naming, file "
             "organisation, formatting or accuracy point is recorded for this task's files.")
NONE_ACHIEVED = "No assessment criterion linked to this task is accepted yet."
NAMING = "Version naming and file organisation"
FORMATTING = "Formatting consistency"
ACCURACY = "Accuracy and spelling"
GROUPS = (NAMING, FORMATTING, ACCURACY)
CRITERIA_NOTES = "Notes on the assessment criteria"
CONTENT_NOTES = "Content, answers and evidence"
# a polish point says which group it belongs to by how it starts
PREFIXES = {"file naming": NAMING, "file organisation": NAMING, "version naming": NAMING,
            "formatting consistency": FORMATTING, "accuracy and spelling": ACCURACY}
BY_ASSESSOR = "accepted by the assessor"
ELSEWHERE = "already accepted from other submitted work"


@dataclass(frozen=True)
class Achieved:
    """One criterion this task's feedback lists as achieved."""
    label: str           # "Spreadsheet Software AC 2.3"
    wording: str         # the criterion, word for word from the unit file
    evidence: str = ""   # what the learner did that shows it, in the third person
    theme: str = ""      # a short name for the criterion, such as "Charts"
    note: str = ""       # "", BY_ASSESSOR or ELSEWHERE


def _bullets(items, empty) -> list:
    """Items are strings, or (string, [sub-points])."""
    if not items:
        return [empty, ""]
    out = []
    for item in items:
        text, children = (item, ()) if isinstance(item, str) else item
        out += [f"- {text}"] + [f"  - {child}" for child in children]
    return out + [""]


def _flat(items):
    for item in items:
        if isinstance(item, str):
            yield item
        else:
            yield item[0]
            yield from item[1]


def _sentence(text) -> str:
    text = text.strip()
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if re.search(r"[.!?][”\"')]?$", text) else text + "."


def _well_line(item: Achieved, learner_first: str) -> str:
    head = f"{item.label} achieved" + (f" ({item.theme})" if item.theme else "")
    if item.note == BY_ASSESSOR:
        body = f"the assessor accepted this criterion for {learner_first}'s work"
    elif item.note == ELSEWHERE:
        body = f"{learner_first} met this criterion in other submitted work"
    else:
        body = item.evidence or f"{learner_first}'s files for this task show this criterion"
    body = body.strip()
    return f"{head}: {body}" + ("" if re.search(r"[.!?][”\"')]?$", body) else ".")


def _done_well(opening, achieved, first) -> list:
    out = [opening, ""] if opening else []
    if not achieved:
        return out + [NONE_ACHIEVED, ""]
    count = len(achieved)
    out += [f"This feedback records {count} assessment criteri{'on' if count == 1 else 'a'} as achieved "
            "for the task:", ""]
    return out + _bullets([_well_line(a, first) for a in achieved], NONE_ACHIEVED)


def grouped(points) -> list:
    """Arrange improvement points: points with no group prefix keep their place before or after the
    three groups ("Still ..." first), and each group lists its own points beneath its name."""
    first, last, groups = [], [], {name: [] for name in GROUPS}
    for point in points:
        if isinstance(point, str):
            head, separator, rest = point.partition(":")
            group = PREFIXES.get(head.strip().lower()) if separator else None
            if group:
                text = _sentence(rest)
                if text not in groups[group]:
                    groups[group].append(text)
                continue
        text = point if isinstance(point, str) else point[0]
        (first if text.startswith(("Still ", CONTENT_NOTES, CRITERIA_NOTES)) else last).append(point)
    return first + [(f"{name}:", found) for name, found in groups.items() if found] + last


def _achieved_line(item: Achieved) -> str:
    return f"{item.label}: {item.wording}" + (f" ({item.note})" if item.note else "")


def render(learner, task, qualification, *, previous=(), opening="", achieved=(), improve=(),
           first_name="") -> str:
    """The Markdown of one task's feedback. `achieved` is a list of Achieved. Criterion wording is
    quoted word for word; every other line is checked for tone. Earlier feedback is checked even
    inside quotes, so an old comment must be restated rather than pasted."""
    achieved, previous, improve = list(achieved), list(previous), list(improve)
    first = first_name or learner.split()[0]
    well = _done_well(opening, achieved, first)
    problems = tone_problems([*_flat(previous)], quotes_allowed=False)
    problems += tone_problems([*well, *_flat(improve)])
    if problems:
        raise ValueError("feedback is not in the required tone:\n" + "\n".join(problems))
    bodies = (_bullets(previous, "") if previous else None, well, _bullets(grouped(improve), NO_POLISH),
              _bullets([_achieved_line(a) for a in achieved], NONE_ACHIEVED))
    out = [f"# Task feedback - {learner}", "", f"Task: {task}", "", f"Qualification: {qualification}", ""]
    for title, body in zip(SECTIONS, bodies):
        if body is not None:
            out += [f"## {title}", ""] + body
    return "\n".join(out).rstrip() + "\n"


def third_person(text, name="{n}") -> str:
    """A comment written to the learner ("You explained ... your plan"), restated about the learner.
    It covers the forms the judge writes; render() still refuses anything left in the second person."""
    text = re.sub(r"^Your\b", f"{name}'s", text.strip())
    text = re.sub(r"^You have\b", f"{name} has", text)
    text = re.sub(r"^You are\b", f"{name} is", text)
    text = re.sub(r"^You\b", name, text)
    text = re.sub(r"(?<=[.;!?] )Your\b", "Their", text)
    text = re.sub(r"(?<=[.;!?] )You have\b", f"{name} has", text)
    text = re.sub(r"(?<=[.;!?] )You\b", name, text)
    text = re.sub(r"\byourself\b", "themselves", text)
    text = re.sub(r"\byour own\b", "their own", text)
    text = re.sub(r"\byour\b", "their", text)
    # "what its output tells you": here "you" is not the one doing something, so it reads "them"
    text = re.sub(r"\b(tells?|gives?|helps?|lets?|asks?|for|to|with|from|about) you\b(?=[.,;:)]|$| and\b| or\b)",
                  r"\1 them", text)
    text = re.sub(r"\byou\b", "they", text)
    if name not in text:  # "In your portfolio you found ..." still names the learner
        text = re.sub(r"\bthey\b", lambda _: name, text, count=1)
    return text


# -------------------------------------------------------------- assessor notes --
# The marking writes these notes to the assessor. What follows restates them for the learner's file.
FOR_ASSESSOR_ONLY = re.compile(r"(?i)\bshould not count as evidence\b"
                               r"|\bwhich the learner explains\b")  # the second is already accounted for
STILL_INTERNAL = re.compile(r"(?i)\b(OCR|judge|assessor|learners?|request set)\b")
IN_FOLDER = re.compile(r"^The file sits in a folder called ['‘“](.+?)['’”]\.?$")
UNREADABLE = re.compile(r"^The OCR of the (.+?) does not show clearly\b")
ASKS = ((r"check originality", "{n} should put this into their own words and reference every source used"),
        (r"check that (.+?)", r"{n} should check that \1"),
        (r"view the screenshot", "{n} should check that the screenshot shows this clearly"),
        (r"check (?:them|these|the screenshots)", "{n} should check these and correct anything that does not match"),
        (r"(?:check|view|confirm|verify)\b.*?", "{n} should check this"))


def _for_learner(sentence) -> str:
    sentence = UNREADABLE.sub(r"The screenshot of the \1 does not show clearly", sentence)
    for pattern, wording in ASKS:  # the first request to the assessor that matches becomes advice
        found = re.search(rf"; {pattern}\.?$", sentence)
        if found:
            sentence = f"{sentence[:found.start()]}; {found.expand(wording)}."
            break
    sentence = re.sub(r"\b[Tt]he learner's\b", "{n}'s", sentence)
    sentence = re.sub(r"\b[Tt]he learner\b", "{n}", sentence)
    return sentence


def assessor_point(note) -> tuple:
    """(content point, [file organisation points], [what was left out]) for one note of the marking.
    A sentence that cannot be restated for the learner is left out and returned, never guessed at."""
    note = " ".join(str(note).split())
    if re.match(r"(?i)cross-unit note", note):
        return "", [], [note]
    content, organisation, left = [], [], []
    for sentence in re.split(r"(?<=[.!?]) (?=[A-Z'‘“\"])", note):
        folder = IN_FOLDER.match(sentence)
        if folder:
            organisation.append(f"File organisation: the work was submitted from a folder called “{folder[1]}”; "
                                "{n} could move completed work out of it, so it is clear what is ready to be "
                                "assessed.")
            continue
        said = "" if FOR_ASSESSOR_ONLY.search(sentence) else _for_learner(sentence)
        if not said or STILL_INTERNAL.search(QUOTED.sub("", said)) or tone_problems([said]):
            left.append(sentence)
        else:
            content.append(said if re.search(r"[.!?][”\"')]?$", said) else said + ".")  # "nslookup" stays so
    return " ".join(content), organisation, left


# ------------------------------------------------------------------ file names --
WORK_TYPES = ("doc", "docx", "docm", "dotx", "odt", "xls", "xlsx", "xlsm", "ods", "ppt", "pptx", "txt")
COPY_NUMBER = re.compile(r"\(\d+\)")
COPY_WORD = re.compile(r"(?i) - copy\b|^copy of ")
REPEATED_ENDING = re.compile(r"(?i)(?:docx|xlsx|xls|csv|png|jpe?g)\d?\.(?:docx|xlsx|png|jpe?g)$"
                             r"|\.(?:docx|xlsx) [^.]*\.(?:docx|xlsx)$|\.\.[a-z]{3,4}$")
AUTOMATIC = re.compile(r"(?i)^(?:\d+ )?screenshot[ _.]*20\d\d-\d\d-\d\d|^screen ?shot\.\w+$"
                       r"|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-")
UNFINISHED = re.compile(r"(?i)unformatted")  # the name of the starting file, kept on the finished one
STRAY_SPACE = re.compile(r"^\s|\s\.[A-Za-z0-9]{3,4}$|\S\s{2,}\S")  # at the start, before the ending, or doubled
VERSION_LABEL = re.compile(r"(?i)(?<![a-z])(?:v|ver|version)[ _.]?\d+(?![a-z])|(?<![a-z])final(?![a-z])"
                           r"|(?<![a-z])draft(?![a-z])")


def _named(names, limit=2) -> str:
    shown = ", ".join(f"“{n}”" for n in names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _same_work(name) -> str:
    """The name without version labels and copy markers: files that share it are versions of one thing."""
    stem, _, ending = name.rpartition(".")
    stem = VERSION_LABEL.sub(" ", COPY_NUMBER.sub(" ", COPY_WORD.sub(" ", stem)))
    return " ".join(re.findall(r"[^\W_]+", stem.lower())) + "." + ending.lower()


def name_points(files, learner, owner_words=(), expect_owner=True) -> list:
    """Suggestions about these file names (base names). Nothing is said when nothing applies."""
    files = list(dict.fromkeys(files))
    out = []
    repeated = [f for f in files if REPEATED_ENDING.search(f)]
    copies = [f for f in files if (COPY_NUMBER.search(f) or COPY_WORD.search(f)) and not AUTOMATIC.search(f)]
    automatic = [f for f in files if AUTOMATIC.search(f)]
    if copies:
        out.append(f"File naming: {learner} could replace copy labels such as “(2)” or “Copy” with a clear "
                   f"version label (for example v2 or Final): {_named(copies)}.")
    if repeated:
        out.append(f"File naming: a file ending or full stop is repeated in {_named(repeated)}; "
                   f"{learner} could tidy the name.")
    if automatic:
        out.append(f"File organisation: {learner} could rename automatic names such as {_named(automatic, 1)} "
                   "so each file says what it shows.")
    work = [f for f in files if f.rsplit(".", 1)[-1].lower() in WORK_TYPES]
    versions = {}
    for f in work:
        versions.setdefault(_same_work(f), []).append(f)
    for group in versions.values():
        if len(group) > 1 and not any(f in copies for f in group) and \
                not all(VERSION_LABEL.search(f.rsplit(".", 1)[0]) for f in group):
            out.append(f"File organisation: {_named(group)} look like versions of the same work; {learner} could "
                       "label each one (for example v1, v2 or Final) to show which is to be assessed.")
            break
    unfinished = [f for f in work if UNFINISHED.search(f)]
    if unfinished:
        out.append(f"File naming: {_named(unfinished)} still {'says' if len(unfinished) == 1 else 'say'} "
                   f"“Unformatted”; {learner} could rename the finished work so the name shows it is the "
                   "formatted version.")
    spaced = [f for f in work if STRAY_SPACE.search(f)]
    if spaced:
        out.append(f"File naming: {learner} could remove the extra spaces in {_named(spaced)}.")
    words = [w.lower() for w in owner_words if w]
    if expect_owner and words and work and not any(re.search(rf"(?<![a-z]){re.escape(w)}" if len(w) < 4
                                                           else re.escape(w), f.lower())
                                                   for f in work for w in words):
        out.append(f"File naming: {learner} could add their name and a version label to {_named(work)}, so the "
                   "work is easy to identify.")
    return out
