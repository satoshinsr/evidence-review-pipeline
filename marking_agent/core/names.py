"""Output file names shared by components."""
from . import fsutil


def learner_stems(roster: dict) -> dict:
    """Safe, unique file name stem for each learner id."""
    stems = {}
    for lid, learner in roster.items():
        stem = fsutil.slug(learner["name"].replace(" ", "_")) if learner["name"].isascii() else \
            fsutil.safe_name(learner["name"].replace(" ", "_"))
        stems[lid] = stem
    clashes = {s.lower() for s in stems.values() if [v.lower() for v in stems.values()].count(s.lower()) > 1}
    for lid in stems:
        if stems[lid].lower() in clashes:
            stems[lid] += f"_{lid}"
    return stems
