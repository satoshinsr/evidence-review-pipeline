"""Plan, then (only with approval) back up, apply, verify and log literal replacements.

Input : patch spec (schemas/patch_spec.schema.json) + target files
Output: logs/patch_plan.json|md, backups/<patch_id>/..., logs/patch_change_log.md,
        logs/patch_manual_handling.md

Originals are modified only when ALL of these hold:
  1. the spec says approval.approved: true with approval.approved_by,
  2. --approve equals the hash of the exact plan being applied,
  3. --in-place is given (otherwise patched COPIES are written inside the run folder).
"""
from __future__ import annotations

import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path

from ..core import config, fsutil, mdutil, runs, schemas
from . import documents

OLE_MAGIC = b"\xd0\xcf\x11\xe0"


def glob_regex(pattern: str):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z", re.I)


def load_spec(path, base_override=None):
    spec = config.load_data(path)
    schemas.validate(spec, "patch_spec", str(path))
    ids = [r["id"] for r in spec["replacements"]]
    if len(ids) != len(set(ids)):
        raise config.ConfigError("Replacement ids must be unique")
    for item in spec["replacements"]:
        if item["find"] == item["replace"]:
            raise config.ConfigError(f"Replacement {item['id']} does not change anything")
    base = base_override or spec["targets"].get("base_dir")
    if not base:
        raise config.ConfigError("No target folder: set targets.base_dir or pass --base")
    base = Path(base)
    if not base_override and not base.is_absolute():
        base = Path(path).resolve().parent / base
    base = Path(os.path.abspath(str(base)))
    if not os.path.isdir(fsutil.lp(base)):
        raise config.ConfigError(f"Target folder not found: {base}")
    return spec, base


def target_files(spec, base):
    include = [glob_regex(p) for p in spec["targets"]["include"]]
    exclude = [glob_regex(p) for p in spec["targets"].get("exclude", [])]
    return [(rel, path) for rel, path in fsutil.walk_files(base)
            if any(p.match(rel) for p in include) and not any(p.match(rel) for p in exclude)
            and not rel.split("/")[-1].startswith("~$")]


def matcher(item):
    pattern = re.escape(item["find"])
    if item.get("whole_match", True):
        if item["find"][0].isalnum():
            pattern = r"(?<![A-Za-z0-9])" + pattern
        if item["find"][-1].isalnum():
            pattern += r"(?![A-Za-z0-9])"
    return re.compile(pattern, 0 if item.get("case_sensitive", True) else re.I)


def lock_reason(path) -> str:
    folder, name = os.path.split(str(path))
    for lock in ("~$" + name, "~$" + name[2:]):
        if fsutil.exists(os.path.join(folder, lock)):
            return f"appears to be open in Office (lock file '{lock}')"
    info = os.stat(fsutil.lp(path))
    if not info.st_mode & stat.S_IWRITE:
        return "read-only file"
    return ""


def pdf_hits(data, replacements):
    try:
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                return "password-protected PDF; handle manually"
            pages = [page.get_text() for page in doc]
    except Exception as exc:
        return f"PDF could not be searched ({exc}); check manually"
    hits = [f"'{r['find']}' on page(s) " + ", ".join(
        str(n) for n, text in enumerate(pages, 1) if matcher(r).search(text))
        for r in replacements if any(matcher(r).search(t) for t in pages)]
    if hits:
        return "PDF contains " + "; ".join(hits) + ". Patch the source document and re-export"
    if not "".join(pages).strip():
        return "scanned PDF with no searchable text; check manually"
    return ""


def plan_file(rel, data, spec, path):
    """Return (document, changes, skipped, manual, edits)."""
    ext = os.path.splitext(rel)[1].lower()
    manual = []

    def handoff(reason):
        manual.append({"file": rel, "reason": reason})

    empty = (None, [], [], manual, [])
    if ext == ".pdf":
        reason = pdf_hits(data, spec["replacements"])
        if reason:
            handoff(reason)
        return empty
    if ext in (".zip", ".7z", ".rar", ".tar", ".gz", ".tgz"):
        handoff("archive: files inside archives are never patched")
        return empty
    if ext not in documents.OOXML_KIND and ext not in documents.TEXT_EXTS:
        handoff(f"'{ext}' files cannot be searched or patched safely")
        return empty
    if ext in documents.OOXML_KIND and data.startswith(OLE_MAGIC):
        handoff("password-protected / encrypted Office file")
        return empty
    try:
        document = documents.open_document(data, ext)
        blocked = document.protection() or lock_reason(path)
    except Exception as exc:
        handoff(f"could not be opened safely: {exc}")
        return empty

    limit = spec.get("protection", {}).get("max_prose_words", 25)
    excluded = set(spec.get("exclude_occurrences", []))
    changes, skipped, edits, found_any = [], [], [], False
    for unit in document.units:
        before = unit.text
        matches = []
        for item in spec["replacements"]:
            for m in matcher(item).finditer(before):
                if not any(m.start() < e and m.end() > s for s, e, _ in matches):
                    matches.append((m.start(), m.end(), item))
        if not matches:
            continue
        found_any = True
        accepted = []
        for start, end, item in sorted(matches, key=lambda x: x[0]):
            occurrence = fsutil.sha256_bytes(
                f"{rel}|{unit.part}|{unit.index}|{start}|{item['id']}".encode())[:10]
            note = ""
            if occurrence in excluded:
                note = "excluded in the patch spec"
            elif (not unit.structural and len(before.split()) > limit
                    and not item.get("allow_in_prose", False)):
                note = (f"protected: longer than {limit} words, so it may be the learner's own "
                        "answer (set allow_in_prose to include it)")
            elif not unit.editable(start, end):
                note = "match spans a tab or line break; edit manually"
            record = {"occurrence_id": occurrence, "replacement_id": item["id"], "file": rel,
                      "part": unit.part or f"line {unit.index + 1}", "paragraph": unit.index,
                      "find": before[start:end], "replace": item["replace"], "before": before,
                      "after": before, "note": note}
            if note:
                skipped.append(record)
            else:
                accepted.append((start, end, item["replace"], record))
        after = before
        for start, end, new, _ in reversed(accepted):
            after = after[:start] + new + after[end:]
        for start, end, new, record in accepted:
            record["after"] = after
            changes.append(record)
        if accepted:
            edits.append((unit, [(s, e, n) for s, e, n, _ in accepted], after))
    if isinstance(document, documents.OoxmlDocument):
        for part, text in document.uneditable_text():
            for item in spec["replacements"]:
                if matcher(item).search(text):
                    handoff(f"'{item['find']}' also appears in {part}, which is never patched")
    if blocked and (found_any or manual):
        handoff(f"{blocked}; no automatic changes made")
        return None, [], skipped, manual, []
    return document, changes, skipped, manual, edits


def build_plan(spec, base):
    files, changes, skipped, manual, work = [], [], [], [], []
    for rel, path in target_files(spec, base):
        try:
            data = fsutil.read_bytes(path)
        except OSError as exc:
            manual.append({"file": rel, "reason": f"locked or unreadable: {exc}"})
            continue
        sha = fsutil.sha256_bytes(data)
        document, found, passed, hand, edits = plan_file(rel, data, spec, path)
        changes += found
        skipped += passed
        manual += hand
        files.append({"file": rel, "sha256": sha})
        if found:
            work.append({"file": rel, "path": path, "sha256": sha, "document": document, "edits": edits})
    approved_content = {k: v for k, v in spec.items() if k != "approval"}
    digest = json.dumps([approved_content, os.path.normcase(str(base)), files,
                         [(c["occurrence_id"], c["before"], c["after"]) for c in changes]],
                        sort_keys=True, ensure_ascii=False)
    plan = {"schema_version": 1, "patch_id": spec["patch_id"], "generated": runs.now(),
            "base_dir": str(base), "plan_hash": fsutil.sha256_bytes(digest.encode())[:16],
            "files": files, "changes": changes, "skipped": skipped, "manual": manual}
    schemas.validate(plan, "patch_plan")
    return plan, work


def literal(text: str) -> str:
    return "~~~text\n" + text.replace("~~~", "~ ~ ~") + "\n~~~"


def render_changes(items) -> list:
    out = []
    for c in items:
        out += [f"### `{c['file']}` - {c['part']}, unit {c['paragraph']} "
                f"(occurrence `{c['occurrence_id']}`, {c['replacement_id']})",
                f"Replace `{c['find']}` with `{c['replace']}`" + (f" - {c['note']}" if c["note"] else ""),
                "Before:", literal(c["before"])]
        if not c["note"]:
            out += ["After:", literal(c["after"])]
        out.append("")
    return out


def write_manual(run, plan):
    rows = [(m["file"], m["reason"]) for m in plan["manual"]]
    rows += [(c["file"], f"{c['part']}, unit {c['paragraph']}: {c['note']}") for c in plan["skipped"]
             if c["note"] != "excluded in the patch spec"]
    body = mdutil.table(["File", "Why it needs a person"], rows) if rows else "Nothing needs manual handling."
    fsutil.write_text(run / "logs" / "patch_manual_handling.md",
                      f"# Manual handling - patch {plan['patch_id']}\n\n{body}\n")


def write_plan(run, plan):
    fsutil.write_json(run / "logs" / "patch_plan.json", plan)
    lines = [f"# Patch preview - {plan['patch_id']} (nothing has been changed)", "",
             f"Target folder: `{plan['base_dir']}`", f"Plan hash: `{plan['plan_hash']}`",
             f"{len(plan['changes'])} change(s) in {len({c['file'] for c in plan['changes']})} file(s); "
             f"{len(plan['skipped'])} occurrence(s) skipped; {len(plan['manual'])} manual item(s).", "",
             "## Proposed changes", ""] + render_changes(plan["changes"])
    lines += ["## Skipped occurrences", ""] + render_changes(plan["skipped"])
    fsutil.write_text(run / "logs" / "patch_plan.md", "\n".join(lines) + "\n")
    write_manual(run, plan)


class ApprovalError(RuntimeError):
    pass


def check_approval(spec, plan, token):
    approval = spec["approval"]
    if approval.get("approved") is not True or not (approval.get("approved_by") or "").strip():
        raise ApprovalError("The patch spec is not approved (needs approval.approved: true "
                            "and approval.approved_by).")
    if token != plan["plan_hash"]:
        raise ApprovalError(
            f"--approve does not match the current plan ({plan['plan_hash']}). The spec or a target "
            "file changed since it was previewed, or the hash is wrong. Review the new preview.")


def apply_plan(run, spec, base, token, in_place=False) -> dict:
    plan, work = build_plan(spec, base)
    write_plan(run, plan)
    check_approval(spec, plan, token)
    if not work:
        return {"changed": 0, "plan": plan, "failed": []}

    stamp = f"{spec['patch_id']}/{plan['plan_hash']}"
    attempt = 1
    while fsutil.exists(run / "backups" / stamp):  # earlier backups are never overwritten
        attempt += 1
        stamp = f"{spec['patch_id']}/{plan['plan_hash']}-{attempt}"
    backup_root = run / "backups" / stamp
    # 1. back up EVERY file and verify before touching ANY file
    checksums = []
    for job in work:
        target = backup_root.joinpath(*job["file"].split("/"))
        original = fsutil.read_bytes(job["path"])
        fsutil.write_bytes(target, original)
        copied = fsutil.sha256_file(target)
        if not (copied == fsutil.sha256_bytes(original) == job["sha256"]):
            raise runs.RunError(f"Backup verification failed for {job['file']}; nothing was changed.")
        checksums.append({"file": job["file"], "source": str(job["path"]), "backup": str(target),
                          "sha256_original": job["sha256"], "sha256_backup": copied,
                          "sha256_patched": None, "patched_path": None, "verified": True})
    fsutil.write_json(backup_root / "checksums.json", checksums)

    # 2. build and verify every patched file in memory
    for job in work:
        document = job["document"]
        expected = [u.text for u in document.units]
        parts = set()
        for unit, edits, after in job["edits"]:
            expected[document.units.index(unit)] = after
            for start, end, new in reversed(edits):
                unit.replace(start, end, new)
            parts.add(unit.part)
        job["new"] = document.save(parts)
        reread = documents.open_document(job["new"], os.path.splitext(job["file"])[1].lower())
        problem = ""
        if [u.text for u in reread.units] != expected:
            problem = "patched text differs from the approved preview"
        elif isinstance(document, documents.OoxmlDocument):
            with zipfile.ZipFile(io.BytesIO(document.data)) as old, zipfile.ZipFile(io.BytesIO(job["new"])) as new:
                if old.namelist() != new.namelist() or any(
                        old.read(n) != new.read(n) for n in old.namelist() if n not in parts):
                    problem = "an unrelated part of the document would change"
        if problem:
            raise runs.RunError(f"Verification failed for {job['file']}: {problem}. No files were changed.")

    # 3. write
    done, failed = [], []
    for job, row in zip(work, checksums):
        destination = (job["path"] if in_place
                       else run.path.joinpath("outputs", "patched", *stamp.split("/"), *job["file"].split("/")))
        try:
            if in_place and fsutil.sha256_file(job["path"]) != job["sha256"]:
                raise OSError("file changed after the backup was taken")
            fsutil.write_bytes(destination, job["new"])
            if fsutil.sha256_file(destination) != fsutil.sha256_bytes(job["new"]):
                fsutil.write_bytes(destination, fsutil.read_bytes(row["backup"]))
                raise OSError("written file did not verify; restored from backup")
        except OSError as exc:
            failed.append({"file": job["file"], "reason": f"not patched: {exc}"})
            continue
        row.update(sha256_patched=fsutil.sha256_bytes(job["new"]), patched_path=str(destination))
        done.append(job["file"])
    fsutil.write_json(backup_root / "checksums.json", checksums)

    plan["manual"] += failed
    write_manual(run, plan)
    append_log(run, spec, plan, done, checksums, in_place)
    run.record_stage("patch_applier", "applied" if not failed else "applied with failures",
                     patch_id=spec["patch_id"], plan_hash=plan["plan_hash"], in_place=in_place,
                     files_patched=len(done), failed=len(failed))
    return {"changed": len(done), "plan": plan, "failed": failed}


def append_log(run, spec, plan, done, checksums, in_place):
    path = run / "logs" / "patch_change_log.md"
    previous = fsutil.read_text(path) if fsutil.exists(path) else "# Patch change log\n"
    mode = "ORIGINAL files modified in place" if in_place else "patched COPIES written; originals untouched"
    lines = [f"## {spec['patch_id']} - applied {runs.now()}", "",
             f"- Approved by: {spec['approval']['approved_by']} "
             f"({spec['approval'].get('approved_on') or 'date not recorded'})",
             f"- Plan hash: `{plan['plan_hash']}`", f"- Mode: {mode}",
             f"- Target folder: `{plan['base_dir']}`", ""]
    lines += [f"- {r['id']}: `{r['find']}` -> `{r['replace']}` - {r['reason']}" for r in spec["replacements"]]
    lines += ["", "### Files", "", mdutil.table(
        ["File", "SHA-256 before (backup verified)", "SHA-256 after", "Backup"],
        [(c["file"], c["sha256_original"], c["sha256_patched"] or "NOT PATCHED", c["backup"])
         for c in checksums]), "", "### Literal changes", ""]
    lines += render_changes([c for c in plan["changes"] if c["file"] in done])
    fsutil.write_text(path, previous + "\n" + "\n".join(lines) + "\n")
