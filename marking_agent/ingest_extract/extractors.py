"""Turn the bytes of one document into located text segments plus metadata.

Every extractor receives bytes (never a path) so it cannot modify a source file.
"""
from __future__ import annotations

import csv
import io
import posixpath
import re
import zipfile

from lxml import etree

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "v": "urn:schemas-microsoft-com:vml",
}
W = "{%s}" % NS["w"]
OLE_MAGIC = b"\xd0\xcf\x11\xe0"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
TEXT_EXTS = {".txt", ".md", ".log", ".py", ".sql", ".html", ".htm", ".css", ".js", ".json",
             ".xml", ".yaml", ".yml", ".ini", ".ps1", ".bat", ".sh", ".java", ".c", ".cpp", ".cs"}
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


class Result:
    def __init__(self):
        self.segments, self.metadata, self.notes = [], {}, []
        self.status = None

    def add(self, kind, location, text, section=""):
        text = text.replace("\x00", "").strip()
        if text:
            self.segments.append(
                {"kind": kind, "location": location, "section": section, "text": text})

    def fail(self, status, note):
        self.status = status
        self.notes.append(note)
        return self


def extract(data: bytes, ext: str, ctx: dict) -> Result:
    """ctx: {"ocr": OcrEngine, "config": ingestion config}"""
    ext = ext.lower()
    result = Result()
    if not data:
        return result.fail("unreadable", "file is empty (0 bytes)")
    handler = {".docx": _docx, ".docm": _docx, ".dotx": _docx, ".pptx": _pptx, ".pptm": _pptx,
               ".xlsx": _xlsx, ".xlsm": _xlsx, ".pdf": _pdf, ".csv": _csv, ".tsv": _csv,
               ".rtf": _rtf}.get(ext)
    if handler is None:
        if ext in IMAGE_EXTS:
            handler = _image
        elif ext in TEXT_EXTS:
            handler = _text
        else:
            return result.fail("unsupported", f"no extractor for '{ext or 'no extension'}' files; "
                                              "review manually or convert to .docx/.pdf")
    if ext in (".docx", ".docm", ".dotx", ".pptx", ".pptm", ".xlsx", ".xlsm"):
        if data.startswith(OLE_MAGIC):
            return result.fail("protected", "password-protected / encrypted Office file")
    try:
        handler(data, result, ctx)
    except Exception as exc:  # one bad file must never stop a cohort run
        return result.fail("error", f"extraction failed: {type(exc).__name__}: {exc}")
    if result.status is None:
        chars = sum(len(s["text"]) for s in result.segments)
        minimum = ctx["config"]["extraction"]["sparse_min_chars"]
        if ext in IMAGE_EXTS:
            minimum = ctx["config"]["ocr"]["min_chars"]
        elif ext in TEXT_EXTS or ext in (".csv", ".tsv", ".rtf"):
            minimum = 1  # read in full, however short
        if chars == 0:
            result.status = "unreadable"
            result.notes.append("no text could be extracted; needs visual review")
        elif chars < minimum:
            result.status = "sparse"
            result.notes.append(f"only {chars} characters extracted; needs visual review")
        else:
            result.status = "ok"
    return result


# --------------------------------------------------------------- shared bits --
def _xml(zf, name):
    return etree.fromstring(zf.read(name), _PARSER)


def _core_props(zf, result):
    if "docProps/core.xml" not in zf.namelist():
        return
    for element in _xml(zf, "docProps/core.xml"):
        key = etree.QName(element).localname
        if key in ("created", "modified", "lastPrinted", "creator", "lastModifiedBy", "title") and element.text:
            result.metadata[key] = element.text.strip()


def _wants_image(data: bytes, cfg: dict) -> bool:
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            return min(img.size) >= cfg["min_image_side_px"]
    except Exception:
        return False


def _ocr_embedded(result, ctx, data, location, section):
    cfg = ctx["config"]["ocr"]
    if not cfg["ocr_embedded_images"] or not _wants_image(data, cfg):
        return
    text, status, note = ctx["ocr"].read(data)
    result.add("image_ocr", location, text, section)
    if status != "ok":
        result.notes.append(f"{location}: {note}")


# ---------------------------------------------------------------------- docx --
def _paragraph_text(p) -> str:
    """Text of one paragraph, excluding nested text boxes and tracked deletions."""
    out = []

    def visit(node):
        for child in node:
            if not isinstance(child.tag, str):
                continue
            if child.tag in (W + "txbxContent", "{%s}Fallback" % NS["mc"], W + "del", W + "moveFrom"):
                continue
            if child.tag == W + "t":
                out.append(child.text or "")
            elif child.tag == W + "tab" and node.tag == W + "r":
                out.append("\t")
            elif child.tag in (W + "br", W + "cr"):
                out.append("\n")
            elif child.tag == W + "noBreakHyphen":
                out.append("-")
            else:
                visit(child)

    visit(p)
    return "".join(out)


def _is_heading(p, text: str, style_names: dict) -> bool:
    style = p.find("w:pPr/w:pStyle", NS)
    if style is not None:
        name = style_names.get(style.get(W + "val"), style.get(W + "val") or "")
        if re.match(r"(heading|title|subtitle)", name, re.I):
            return True
    if p.find("w:pPr/w:outlineLvl", NS) is not None:
        return True
    if len(text.split()) <= 12 and not text.rstrip().endswith((".", ",", ";")):
        runs = [r for r in p.findall("w:r", NS) if r.find("w:t", NS) is not None]
        return bool(runs) and all(r.find("w:rPr/w:b", NS) is not None for r in runs)
    return False


def _blocks(parent):
    for child in parent:
        if child.tag in (W + "p", W + "tbl"):
            yield child
        elif child.tag in (W + "sdt", W + "sdtContent", W + "customXml", W + "ins", W + "smartTag"):
            yield from _blocks(child)


def _cell_text(cell) -> str:
    return " / ".join(t for t in (_paragraph_text(p).strip() for p in cell.iter(W + "p")
                                  if not _inside(p, W + "txbxContent", cell)) if t)


def _inside(node, tag, stop) -> bool:
    parent = node.getparent()
    while parent is not None and parent is not stop:
        if parent.tag == tag:
            return True
        parent = parent.getparent()
    return False


def _rels(zf, part):
    path = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
    if path not in zf.namelist():
        return {}
    return {r.get("Id"): posixpath.normpath(posixpath.join(posixpath.dirname(part), r.get("Target"))).lstrip("/")
            for r in _xml(zf, path) if r.get("TargetMode") != "External"}


OFFICE_DOCUMENT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"


def _main_part(zf) -> str:
    """The document's main part, as the package itself names it. Word saved in the browser or from
    Word in the browser calls it word/document2.xml, so the usual name cannot be assumed."""
    names = zf.namelist()
    if "_rels/.rels" in names:
        for rel in _xml(zf, "_rels/.rels"):
            if rel.get("Type") == OFFICE_DOCUMENT and rel.get("TargetMode") != "External":
                target = posixpath.normpath(rel.get("Target") or "").lstrip("/")
                if target in names:
                    return target
    return "word/document.xml"


def _image_refs(element):
    for blip in element.iter("{%s}blip" % NS["a"]):
        yield blip.get("{%s}embed" % NS["r"])
    for image in element.iter("{%s}imagedata" % NS["v"]):
        yield image.get("{%s}id" % NS["r"])


def _docx(data, result, ctx):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        style_names = {}
        if "word/styles.xml" in names:
            for style in _xml(zf, "word/styles.xml").findall("w:style", NS):
                label = style.find("w:name", NS)
                if label is not None:
                    style_names[style.get(W + "styleId")] = label.get(W + "val")
        _core_props(zf, result)
        main = _main_part(zf)
        document = _xml(zf, main)
        rels = _rels(zf, main)
        section, para_no, table_no, seen_images = "", 0, 0, set()
        images = []  # (zip name, section, location hint)

        def place(location):
            return f"{location} (under '{section[:70]}')" if section else location

        def note_images(element, hint):
            for rid in _image_refs(element):
                target = rels.get(rid)
                if target in names and target not in seen_images:
                    seen_images.add(target)
                    images.append((target, section, hint))

        for block in _blocks(document.find("w:body", NS)):
            if block.tag == W + "p":
                para_no += 1
                text = _paragraph_text(block).strip()
                if text and _is_heading(block, text, style_names):
                    section = re.sub(r"\s+", " ", text)[:120]
                    result.add("heading", f"Heading '{section[:70]}' (paragraph {para_no})", text, section)
                else:
                    result.add("body", place(f"Paragraph {para_no}"), text, section)
                note_images(block, f"near paragraph {para_no}")
            else:
                table_no += 1
                rows = []
                for child in block:
                    if child.tag == W + "tr":
                        rows.append(child)
                    elif child.tag in (W + "sdt", W + "customXml"):
                        rows.extend(child.iter(W + "tr"))
                for row_no, row in enumerate(rows, 1):
                    cells = [_cell_text(c) for c in row.iter(W + "tc")
                             if not _inside(c, W + "tc", row)]
                    if any(cells):
                        result.add("table", place(f"Table {table_no}, row {row_no}"),
                                   " | ".join(cells), section)
                    note_images(row, f"in table {table_no}, row {row_no}")

        boxes = [b for b in document.iter(W + "txbxContent")
                 if not any(a.tag == "{%s}Fallback" % NS["mc"] for a in b.iterancestors())]
        for number, box in enumerate(boxes, 1):
            text = "\n".join(t for t in (_paragraph_text(p).strip() for p in box.iter(W + "p")) if t)
            result.add("textbox", f"Text box {number}", text)

        for name in sorted(names):
            match = re.fullmatch(r"word/(header|footer|footnotes|endnotes)(\d*)\.xml", name)
            if match:
                kind = match.group(1)
                lines = [_paragraph_text(p).strip() for p in _xml(zf, name).iter(W + "p")]
                label = f"{kind.capitalize()} {match.group(2)}".strip()
                result.add("footnote" if kind.endswith("notes") else kind, label,
                           "\n".join(t for t in lines if t))

        for name in names:  # images in headers etc. are logos; only unreferenced body media left
            if name.startswith("word/media/") and name not in seen_images and name in rels.values():
                images.append((name, "", "position unknown"))
        for number, (target, where, hint) in enumerate(images, 1):
            location = f"Embedded image {number}, {hint}" + (f" (under '{where[:70]}')" if where else "")
            _ocr_embedded(result, ctx, zf.read(target), location, where)


# ---------------------------------------------------------------------- pptx --
def _pptx(data, result, ctx):
    from pptx import Presentation
    deck = Presentation(io.BytesIO(data))
    for number, slide in enumerate(deck.slides, 1):
        title = ""
        if slide.shapes.title is not None:
            title = slide.shapes.title.text.strip()
        shapes = list(slide.shapes)
        images = 0
        for index, shape in enumerate(shapes, 1):
            if shape.shape_type == 6:  # group
                shapes.extend(shape.shapes)
                continue
            if shape.has_text_frame:
                result.add("slide", f"Slide {number}, shape {index}", shape.text_frame.text, title)
            if getattr(shape, "has_table", False) and shape.has_table:
                for r, row in enumerate(shape.table.rows, 1):
                    result.add("table", f"Slide {number}, table row {r}",
                               " | ".join(c.text.strip() for c in row.cells), title)
            if shape.shape_type == 13:  # picture
                images += 1
                try:
                    _ocr_embedded(result, ctx, shape.image.blob, f"Slide {number}, image {images}", title)
                except ValueError:
                    result.notes.append(f"Slide {number}: linked image not embedded")
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            result.add("notes", f"Slide {number} speaker notes",
                       slide.notes_slide.notes_text_frame.text, title)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        _core_props(zf, result)


# ---------------------------------------------------------------------- xlsx --
def _xlsx(data, result, ctx):
    import openpyxl
    limit = ctx["config"]["limits"]["max_sheet_rows"]
    values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    formulas = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
    for sheet in formulas.worksheets:
        shown = values[sheet.title]
        label = f"Sheet '{sheet.title}'"
        if sheet.sheet_state != "visible":
            result.notes.append(f"{label} is hidden")
        for row in sheet.iter_rows():
            cells = []
            for c in row:
                if c.value is None:
                    continue
                value = shown[c.coordinate].value
                if isinstance(c.value, str) and c.value.startswith("="):
                    cells.append(f"{c.coordinate}={value if value is not None else ''} [formula {c.value}]")
                elif hasattr(c.value, "strftime"):
                    cells.append(f"{c.coordinate}={c.value.strftime('%Y-%m-%d')}")
                else:
                    cells.append(f"{c.coordinate}={c.value}")
            if cells:
                if row[0].row > limit:
                    result.notes.append(f"{label}: rows after {limit} were not extracted")
                    break
                result.add("sheet_row", f"{label}, row {row[0].row}", " | ".join(cells), sheet.title)
        for kind, item in (("header", sheet.oddHeader), ("footer", sheet.oddFooter)):
            parts = [getattr(item, side).text for side in ("left", "center", "right")]
            result.add(kind, f"{label} {kind}", " | ".join(p for p in parts if p), sheet.title)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        _core_props(zf, result)
        media = sorted(n for n in zf.namelist() if n.startswith("xl/media/"))
        for number, name in enumerate(media, 1):
            _ocr_embedded(result, ctx, zf.read(name), f"Workbook image {number}", "")


# ----------------------------------------------------------------------- pdf --
def _pdf(data, result, ctx):
    try:
        import pymupdf
    except ImportError:
        return _pdf_pypdf(data, result)
    cfg, limits = ctx["config"]["ocr"], ctx["config"]["limits"]
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            return result.fail("protected", "password-protected PDF")
        for key in ("creationDate", "modDate", "author", "title", "producer"):
            if doc.metadata.get(key):
                result.metadata[key] = doc.metadata[key]
        done = set()
        for number, page in enumerate(doc, 1):
            if number > limits["max_pdf_pages"]:
                result.notes.append(f"pages after {limits['max_pdf_pages']} were not extracted")
                break
            text = page.get_text("text", sort=True).strip()
            result.add("page", f"Page {number}", text)
            if len(text) < cfg["pdf_page_min_chars"]:
                if page.get_images() or page.get_drawings():
                    picture = page.get_pixmap(dpi=cfg["pdf_render_dpi"]).tobytes("png")
                    found, status, note = ctx["ocr"].read(picture)
                    result.add("image_ocr", f"Page {number} (scanned page, OCR)", found)
                    if status != "ok":
                        result.notes.append(f"Page {number}: {note}")
            elif cfg["ocr_embedded_images"]:
                for index, info in enumerate(page.get_images(), 1):
                    if info[0] not in done:
                        done.add(info[0])
                        image = doc.extract_image(info[0])
                        _ocr_embedded(result, ctx, image["image"], f"Page {number}, image {index} (OCR)", "")


def _pdf_pypdf(data, result):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        return result.fail("protected", "password-protected PDF")
    for number, page in enumerate(reader.pages, 1):
        result.add("page", f"Page {number}", page.extract_text() or "")
    for key, value in (reader.metadata or {}).items():
        result.metadata[key.lstrip("/")] = str(value)
    result.notes.append("PyMuPDF not installed: scanned pages and PDF images were not OCR'd")


# -------------------------------------------------------------- text formats --
def decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _text(data, result, ctx):
    if b"\x00" in data[:4096] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        result.fail("unreadable", "file looks binary despite its text extension")
        return
    block, start = [], 1
    lines = decode_text(data).splitlines() + [""]
    for number, line in enumerate(lines, 1):
        if line.strip() and len(block) < 20:
            if not block:
                start = number
            block.append(line)
            continue
        if block:
            end = start + len(block) - 1
            result.add("body", f"Line {start}" if end == start else f"Lines {start}-{end}", "\n".join(block))
        block = [line] if line.strip() else []
        start = number


def _csv(data, result, ctx):
    text = decode_text(data)
    delimiter = "\t" if "\t" in text[:2000] else ","
    limit = ctx["config"]["limits"]["max_sheet_rows"]
    for number, row in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter), 1):
        if number > limit:
            result.notes.append(f"rows after {limit} were not extracted")
            break
        if any(row):
            result.add("sheet_row", f"Row {number}", " | ".join(row))


def _rtf(data, result, ctx):
    text = data.decode("cp1252", "replace")
    text = re.sub(r"\{\\(?:fonttbl|colortbl|stylesheet|info|pict|\*)(?:[^{}]|\{[^{}]*\})*\}", "", text)
    text = re.sub(r"\\par[d]?\b ?", "\n", text)
    text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", "replace"), text)
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]", "", text)
    result.add("body", "Document text", text)
    result.notes.append("basic RTF extraction; layout locations are not available")


def _image(data, result, ctx):
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            exif = img.getexif()
            taken = exif.get_ifd(0x8769).get(36867) or exif.get(306)
            if taken:
                result.metadata["DateTimeOriginal"] = str(taken)
    except Exception:
        pass
    text, status, note = ctx["ocr"].read(data)
    result.add("image_ocr", "Image (OCR)", text)
    result.notes.append(note)
    if status != "ok":
        result.status = status
