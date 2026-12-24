"""File helpers that work with Windows paths longer than 260 characters."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def lp(path) -> str:
    """Return a form of `path` that the OS accepts even when it is very long."""
    p = os.path.abspath(str(path))
    if os.name != "nt" or p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def read_bytes(path) -> bytes:
    with open(lp(path), "rb") as fh:
        return fh.read()


def write_bytes(path, data: bytes) -> None:
    ensure_dir(os.path.dirname(os.path.abspath(str(path))))
    with open(lp(path), "wb") as fh:
        fh.write(data)


def read_text(path) -> str:
    return read_bytes(path).decode("utf-8-sig")


def write_text(path, text: str) -> None:
    write_bytes(path, text.encode("utf-8"))


def read_json(path):
    return json.loads(read_text(path))


def write_json(path, data) -> None:
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def read_jsonl(path) -> list:
    return [json.loads(line) for line in read_text(path).split("\n") if line.strip()]


def write_jsonl(path, rows) -> None:
    write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def ensure_dir(path) -> None:
    os.makedirs(lp(path), exist_ok=True)


def exists(path) -> bool:
    return os.path.exists(lp(path))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(lp(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_name(name: str, max_len: int = 120) -> str:
    """Make one path component safe to create on Windows."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    if not cleaned:
        cleaned = "_"
    if cleaned.split(".")[0].upper() in _RESERVED:
        cleaned = "_" + cleaned
    if len(cleaned) > max_len:
        stem, ext = os.path.splitext(cleaned)
        tag = hashlib.sha1(name.encode("utf-8", "replace")).hexdigest()[:8]
        cleaned = stem[: max_len - len(ext) - 9] + "~" + tag + ext
    return cleaned


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "item"


def is_within(child, parent) -> bool:
    c = os.path.normcase(os.path.realpath(str(child)))
    p = os.path.normcase(os.path.realpath(str(parent)))
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:  # different drives
        return False


def walk_files(root, ignore_dirs=()):
    """Yield (relative_posix_path, absolute_path). Links and junctions are not followed."""
    root = Path(os.path.abspath(str(root)))
    ignored = {d.lower() for d in ignore_dirs}
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        abs_dir = os.path.join(str(root), rel_dir) if rel_dir else str(root)
        with os.scandir(lp(abs_dir)) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
        subdirs = []
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            if entry.is_symlink() or _is_junction(entry):
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name.lower() not in ignored:
                    subdirs.append(rel)
            else:
                yield rel, os.path.join(str(root), *rel.split("/"))
        stack.extend(reversed(subdirs))


def _is_junction(entry) -> bool:
    check = getattr(entry, "is_junction", None)
    return bool(check and check())
