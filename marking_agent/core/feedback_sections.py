"""The sections of one task's feedback, and the house style they must keep. Kept apart from
the writer so that any other reader of these files checks them against the same list.

The first section is there only when there is earlier feedback."""
from __future__ import annotations

import re

SECTIONS = ("Earlier Feedback", "Strengths", "Next Steps", "Criteria Met")
PREVIOUS = SECTIONS[0]
NO_PREVIOUS = "None recorded."  # how older files said there was none
BANNED = (("the word 'VLE'", re.compile(r"\bvle\b", re.I)),
          ("the word 'tutor'", re.compile(r"\btutors?\b", re.I)),
          ("second person", re.compile(r"\b(you|your|yours|yourself|you've|you're|you'll|you'd)\b", re.I)))
QUOTED = re.compile(r"“[^”]*”")  # file names and quoted words are shown as they are


def tone_problems(lines, quotes_allowed=True) -> list:
    """What breaks the house style in these lines. With quotes_allowed, text inside curly quotes (file
    names, words taken from the work) is not checked."""
    found = []
    for line in lines:
        plain = QUOTED.sub("", line) if quotes_allowed else line
        found += [f"{label}: {line}" for label, pattern in BANNED if pattern.search(plain)]
    return found
