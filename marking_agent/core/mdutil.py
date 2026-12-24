"""Small Markdown helpers for safely printing learner-controlled text."""
import re


def one_line(text, limit: int = 0) -> str:
    text = re.sub(r"\s+", " ", str(text)).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def cell(text, limit: int = 0) -> str:
    return one_line(text, limit).replace("|", "\\|") or "-"


def table(headers, rows) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(out)
