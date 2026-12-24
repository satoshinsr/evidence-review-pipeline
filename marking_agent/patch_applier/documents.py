"""Read and edit text units (paragraphs, cells, lines) without disturbing anything else.

Office files are edited at XML level so formatting, images and every untouched part
of the package are preserved byte for byte.
"""
from __future__ import annotations

import io
import re
import zipfile

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)

EDITABLE_PARTS = {
    "docx": r"word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml",
    "pptx": r"ppt/(?:slides|notesSlides|slideLayouts|slideMasters)/[^/]+\.xml",
    "xlsx": r"xl/(?:sharedStrings|worksheets/[^/]+)\.xml",
}
OOXML_KIND = {".docx": "docx", ".docm": "docx", ".dotx": "docx", ".pptx": "pptx",
              ".pptm": "pptx", ".xlsx": "xlsx", ".xlsm": "xlsx"}
TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".py", ".sql", ".html", ".htm", ".css", ".js", ".ts",
             ".json", ".xml", ".yaml", ".yml", ".ini", ".ps1", ".bat", ".sh", ".java", ".c",
             ".cpp", ".cs", ".php"}


class Unit:
    """One paragraph / cell / line. pieces = [[xml node or None, text]]."""

    def __init__(self, part, index, pieces, structural):
        self.part, self.index, self.pieces = part, index, pieces
        self.structural = structural  # header, footer or heading: not learner prose

    @property
    def text(self):
        return "".join(t for _, t in self.pieces)

    def editable(self, start, end):
        position = 0
        for node, text in self.pieces:
            if node is None and start < position + len(text) and end > position:
                return False
            position += len(text)
        return True

    def replace(self, start, end, new):
        position, placed = 0, False
        for piece in self.pieces:
            node, text = piece
            first, last = position, position + len(text)
            position = last
            if node is None or last <= start or first >= end:
                continue
            head = text[: max(start - first, 0)]
            tail = text[end - first:] if end < last else ""
            piece[1] = head + ("" if placed else new) + tail
            placed = True
            node.text = piece[1]
            if piece[1] != piece[1].strip():
                node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _units_for_part(root, kind, part):
    structural_part = bool(re.search(r"/(header|footer)\d*\.xml$", part))
    units = []
    if kind in ("docx", "pptx"):
        ns = W if kind == "docx" else A
        paragraph, text_tag = f"{{{ns}}}p", f"{{{ns}}}t"
        breaks = {f"{{{ns}}}tab": "\t", f"{{{ns}}}br": "\n", f"{{{ns}}}cr": "\n"}
        grouped, order = {}, []
        for node in root.iter(text_tag, *breaks):
            if node.tag in breaks and node.getparent().tag != f"{{{ns}}}r" and kind == "docx":
                continue  # tab-stop definitions, not tab characters
            owner = next((a for a in node.iterancestors(paragraph)), None)
            if owner is None:
                continue
            if owner not in grouped:
                grouped[owner] = []
                order.append(owner)
            grouped[owner].append([None, breaks[node.tag]] if node.tag in breaks else [node, node.text or ""])
        for index, owner in enumerate(order):
            style = owner.find(f"{{{W}}}pPr/{{{W}}}pStyle")
            heading = style is not None and re.match(r"(heading|title)", style.get(f"{{{W}}}val", ""), re.I)
            units.append(Unit(part, index, grouped[owner], structural_part or bool(heading)))
        return units
    index = 0
    for node in root.iter(f"{{{S}}}si", f"{{{S}}}is"):
        pieces = [[t, t.text or ""] for t in node.iter(f"{{{S}}}t")
                  if t.getparent().tag != f"{{{S}}}rPh"]
        if pieces:
            units.append(Unit(part, index, pieces, False))
            index += 1
    for tag in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"):
        for node in root.iter(f"{{{S}}}{tag}"):
            units.append(Unit(part, index, [[node, node.text or ""]], True))
            index += 1
    return units


class OoxmlDocument:
    def __init__(self, data: bytes, kind: str):
        self.data, self.kind = data, kind
        self.roots, self.units = {}, []
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            self.names = zf.namelist()
            for name in self.names:
                if re.fullmatch(EDITABLE_PARTS[kind], name):
                    root = etree.fromstring(zf.read(name), _PARSER)
                    self.roots[name] = root
                    self.units += _units_for_part(root, kind, name)

    def protection(self) -> str:
        with zipfile.ZipFile(io.BytesIO(self.data)) as zf:
            if any(n.startswith("_xmlsignatures/") for n in self.names):
                return "digitally signed (editing would invalidate the signature)"
            # Some tools write empty protection elements, so require a setting that is switched on.
            checks = {"word/settings.xml": (rb"<w:documentProtection\b[^>]*w:enforcement=\"(?:1|true|on)\"",
                                            rb"<w:writeProtection\b"),
                      "xl/workbook.xml": (
                          rb"<(?:\w+:)?workbookProtection\b[^>]*(?:lock\w+=\"(?:1|true)\"|(?:Password|HashValue|hashValue)=)",
                          rb"<(?:\w+:)?fileSharing\b[^>]*(?:reservationPassword=|hashValue=|readOnlyRecommended=\"(?:1|true)\")"),
                      "ppt/presentation.xml": (rb"<p:modifyVerifier\b",)}
            checks.update({n: (rb"<(?:\w+:)?sheetProtection\b[^>]*\bsheet=\"(?:1|true)\"",) for n in self.names
                           if n.startswith("xl/worksheets/") and n.endswith(".xml")})
            for name, patterns in checks.items():
                if name in self.names and any(re.search(p, zf.read(name)) for p in patterns):
                    return f"protection is enabled ({name})"
        return ""

    def uneditable_text(self):
        """(part, text) for parts that are never patched, so leftovers can be reported."""
        with zipfile.ZipFile(io.BytesIO(self.data)) as zf:
            for name in self.names:
                if not name.endswith(".xml"):
                    continue
                if name in self.roots:  # field codes and formulas inside editable parts
                    extra = [n.text or "" for n in self.roots[name].iter(f"{{{W}}}instrText", f"{{{S}}}f")]
                    if extra:
                        yield f"{name} (field codes / formulas)", "\n".join(extra)
                    continue
                try:
                    root = etree.fromstring(zf.read(name), _PARSER)
                except etree.XMLSyntaxError:
                    continue
                yield name, "\n".join(root.itertext())

    def save(self, changed_parts: set) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.data)) as source, zipfile.ZipFile(out, "w") as target:
            for info in source.infolist():
                if info.filename in changed_parts:
                    payload = etree.tostring(self.roots[info.filename], xml_declaration=True,
                                             encoding="UTF-8", standalone=True)
                else:
                    payload = source.read(info.filename)
                target.writestr(info, payload)
        return out.getvalue()


class TextDocument:
    """Plain text and source code. Encoding, BOM and line endings are preserved."""

    def __init__(self, data: bytes):
        self.data = data
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            # explicit byte order keeps the BOM and endianness exactly as they were
            self.encoding = "utf-16-le" if data[:2] == b"\xff\xfe" else "utf-16-be"
        elif data[:3] == b"\xef\xbb\xbf":
            self.encoding = "utf-8-sig"
        else:
            if b"\x00" in data:
                raise ValueError("file looks binary")
            self.encoding = "utf-8"
        try:
            text = data.decode(self.encoding)
        except UnicodeDecodeError:
            self.encoding = "cp1252"
            text = data.decode("cp1252")
        self.units, self.endings = [], []
        for index, line in enumerate(text.splitlines(keepends=True)):
            body = line.rstrip("\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029")
            self.endings.append(line[len(body):])
            holder = _Holder(body)
            self.units.append(Unit("", index, [[holder, body]], False))

    def protection(self):
        return ""

    def save(self, _changed=None) -> bytes:
        return "".join(u.text + e for u, e in zip(self.units, self.endings)).encode(self.encoding)


class _Holder:
    """Stands in for an XML node on plain-text lines."""

    def __init__(self, text):
        self.text = text

    def set(self, *_):
        pass


def open_document(data: bytes, ext: str):
    if ext in OOXML_KIND:
        return OoxmlDocument(data, OOXML_KIND[ext])
    return TextDocument(data)
