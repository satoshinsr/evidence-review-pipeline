"""Safe archive unpacking into the run's staging area."""
from __future__ import annotations

import posixpath
import re
import tarfile
import zipfile

from ..core import fsutil

ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
UNSUPPORTED_SUFFIXES = (".7z", ".rar", ".gz", ".bz2", ".xz", ".iso")


def is_archive(name: str) -> bool:
    return name.lower().endswith(ARCHIVE_SUFFIXES)


class Budget:
    """Shared across one top-level archive and everything nested inside it."""

    def __init__(self, limits: dict):
        self.members = limits["max_archive_members"]
        self.bytes = limits["max_archive_total_mb"] * 1024 * 1024
        self.file_bytes = limits["max_file_mb"] * 1024 * 1024


def _member_parts(name: str):
    """Sanitised path components, or None when the member tries to escape."""
    name = name.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return parts


def _members(path):
    """Yield (name, declared_size, flag, open_function)."""
    handle = open(fsutil.lp(path), "rb")
    try:
        if str(path).lower().endswith(".zip"):
            with zipfile.ZipFile(handle) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    flag = ""
                    if info.flag_bits & 0x1:
                        flag = "password-protected archive member"
                    elif (info.external_attr >> 16) & 0o170000 == 0o120000:
                        flag = "symbolic link inside archive"
                    yield info.filename, info.file_size, flag, (lambda i=info: zf.open(i))
        else:
            with tarfile.open(fileobj=handle) as tf:
                for info in tf:
                    if info.isdir():
                        continue
                    flag = "" if info.isfile() else "link or special file inside archive"
                    yield info.name, info.size, flag, (lambda i=info: tf.extractfile(i))
    finally:
        handle.close()


def unpack(path, destination, budget: Budget):
    """Extract `path` into `destination`.

    Returns (extracted, problems):
      extracted: [{"member": original name, "path": staged path}]
      problems:  [{"member": name, "detail": text}]
    """
    extracted, problems, used = [], [], set()
    try:
        for name, size, flag, opener in _members(path):
            if flag:
                problems.append({"member": name, "detail": flag + " (not extracted)"})
                continue
            parts = _member_parts(name)
            if parts is None:
                problems.append({"member": name, "detail": "unsafe path in archive (not extracted)"})
                continue
            if budget.members <= 0:
                problems.append({"member": name, "detail": "archive member limit reached; rest skipped"})
                break
            budget.members -= 1
            cap = min(budget.file_bytes, budget.bytes)
            if size > cap:
                problems.append({"member": name, "detail": "member exceeds size limits (not extracted)"})
                continue
            safe = [fsutil.safe_name(p) for p in parts]
            candidate, counter = "/".join(safe), 1
            while candidate.lower() in used:
                counter += 1
                stem, ext = posixpath.splitext("/".join(safe))
                candidate = f"{stem}~{counter}{ext}"
            used.add(candidate.lower())
            try:
                with opener() as source:
                    data = source.read(cap + 1)  # declared sizes can lie
            except Exception as exc:
                problems.append({"member": name, "detail": f"could not be extracted: {exc}"})
                continue
            if len(data) > cap:
                problems.append({"member": name, "detail": "member larger than declared (not extracted)"})
                continue
            budget.bytes -= len(data)
            target = destination.joinpath(*candidate.split("/"))
            fsutil.write_bytes(target, data)
            extracted.append({"member": "/".join(parts), "path": target})
    except (zipfile.BadZipFile, tarfile.TarError, OSError, NotImplementedError, RuntimeError) as exc:
        problems.append({"member": "", "detail": f"archive could not be read: {exc}"})
    return extracted, problems
