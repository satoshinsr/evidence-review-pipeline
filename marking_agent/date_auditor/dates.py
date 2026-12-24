"""Find dates written in any common format. Pure functions, no I/O."""
from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass

MONTHS = {name: i for i, name in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_M = (r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
      r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])")
_Y = r"(?P<y>(?:19|20)\d{2})"
_END = r"(?![\d/]|[.\-]\d)"
_START = r"(?<![\d/.\-])"

PATTERNS = [
    ("iso", re.compile(rf"{_START}{_Y}(?P<sep>[-/.])(?P<m>\d{{1,2}})(?P=sep)(?P<d>\d{{1,2}}){_END}")),
    # PDF D:20250131..., screenshot_20250131_...
    ("compact", re.compile(rf"(?<!\d){_Y}(?P<m>0[1-9]|1[0-2])(?P<d>0[1-9]|[12]\d|3[01])(?!\d)")),
    ("numeric", re.compile(rf"{_START}(?P<a>\d{{1,2}})(?P<sep>[/.\-])(?P<b>\d{{1,2}})(?P=sep)"
                           rf"(?P<y>(?:19|20)\d{{2}}|\d{{2}}){_END}")),
    ("dmy_words", re.compile(rf"(?<![\w])(?P<d>\d{{1,2}})(?:\s?(?:st|nd|rd|th))?[\s\-]+(?:of\s+)?{_M}\.?"
                             rf"(?:,?\s+{_Y}|-(?P<y2>\d{{2}})(?!\d)|\s+'(?P<y3>\d{{2}})(?!\d))", re.I)),
    ("mdy_words", re.compile(rf"(?<![a-z]){_M}\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s+{_Y}(?!\d)", re.I)),
    ("month_year", re.compile(rf"(?<![a-z]){_M}\.?,?\s+{_Y}(?!\d)", re.I)),
]


@dataclass
class Found:
    start: int
    end: int
    raw: str
    style: str
    date: dt.date                 # primary reading (first day of month for month precision)
    last: dt.date                 # same as date for day precision
    alternative: dt.date | None = None
    precision: str = "day"
    order: str = ""               # DMY / MDY when only one numeric reading is possible


def _make(year, month, day):
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


# A date typed with a missing separator, for example 13/102026
MALFORMED = re.compile(r"(?<![\d/.\-])\d{1,2}[/.]\d{1,2}(?:19|20)\d{2}(?![\d/])")


def find_dates(text: str, numeric_order: str = "DMY", pivot: int = 69,
               allow_compact: bool = True, month_year: bool = True,
               strict: bool = False, rejected: list = None) -> list:
    """strict: numeric dates are read ONLY in numeric_order, never the other way round.
    `rejected` collects text that is not a valid date in that order (or is mistyped)."""
    taken, found = [], []
    if rejected is not None:
        rejected += [m.group(0) for m in MALFORMED.finditer(text)]

    def overlaps(a, b):
        return any(a < e and b > s for s, e in taken)

    for style, pattern in PATTERNS:
        if (style == "compact" and not allow_compact) or (style == "month_year" and not month_year):
            continue
        for match in pattern.finditer(text):
            start, end = match.span()
            if overlaps(start, end):
                continue
            g = match.groupdict()
            alternative, order, precision = None, "", "day"
            if style == "numeric":
                year = int(g["y"])
                if len(g["y"]) == 2:
                    if g["sep"] != "/":
                        continue  # 1.2.24 or 10-12-14 are usually versions or ranges
                    year += 2000 if year <= pivot else 1900
                a, b = int(g["a"]), int(g["b"])
                dmy, mdy = _make(year, b, a), _make(year, a, b)
                value = (dmy or mdy) if numeric_order == "DMY" else (mdy or dmy)
                if strict:
                    value = dmy if numeric_order == "DMY" else mdy
                    if value is None:
                        if rejected is not None and (dmy or mdy):
                            rejected.append(match.group(0))
                        taken.append((start, end))
                        continue
                elif dmy and mdy and dmy != mdy:
                    alternative = mdy if value == dmy else dmy
                elif bool(dmy) != bool(mdy):
                    order = "DMY" if dmy else "MDY"
            elif style in ("dmy_words", "mdy_words"):
                short = g.get("y2") or g.get("y3")
                year = int(g["y"]) if g.get("y") else int(short) + (2000 if int(short) <= pivot else 1900)
                value = _make(year, MONTHS[g["mon"][:3].lower()], int(g["d"]))
            elif style == "month_year":
                value = _make(int(g["y"]), MONTHS[g["mon"][:3].lower()], 1)
                precision = "month"
            else:
                value = _make(int(g["y"]), int(g["m"]), int(g["d"]))
            if value is None:
                continue
            last = value
            if precision == "month":
                last = value.replace(day=calendar.monthrange(value.year, value.month)[1])
            taken.append((start, end))
            found.append(Found(start, end, match.group(0), style, value, last, alternative, precision, order))
    return sorted(found, key=lambda f: f.start)
