"""A Word file whose main part is not called word/document.xml (Word in the browser saves
word/document2.xml) is read like any other. Documents are made up."""
import io
import re
import unittest
import zipfile

from docx import Document

from marking_agent.core import config
from marking_agent.ingest_extract import extractors
from marking_agent.ingest_extract.ingest import EXTRACTOR_VERSION

TEXT = "A router forwards packets between networks using its routing table."


def plain_docx() -> bytes:
    document = Document()
    document.add_heading("Routing", 1)
    document.add_paragraph(TEXT)
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Device"
    table.rows[0].cells[1].text = "Router"
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def renamed(data: bytes, new="word/document2.xml", absolute=False) -> bytes:
    """The same document with its main part under another name, as Word online writes it."""
    old = "word/document.xml"
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            content = source.read(item.filename)
            name = item.filename
            if name == old:
                name = new
            elif name == "word/_rels/document.xml.rels":
                name = f"word/_rels/{new.split('/')[-1]}.rels"
            elif name == "[Content_Types].xml":
                content = content.replace(f"/{old}".encode(), f"/{new}".encode())
            elif name == "_rels/.rels":
                content = content.replace(old.encode(), (f"/{new}" if absolute else new).encode())
            target.writestr(name, content)
    return out.getvalue()


def read(data: bytes):
    cfg = config.load_config("ingestion")
    return extractors.extract(data, ".docx", {"config": cfg, "ocr": None})


class MainPart(unittest.TestCase):
    def test_the_usual_name_still_works(self):
        result = read(plain_docx())
        self.assertEqual(result.status, "ok", result.notes)
        self.assertIn(TEXT, [s["text"] for s in result.segments])

    def test_a_main_part_with_another_name_is_read_the_same(self):
        usual = read(plain_docx())
        other = read(renamed(plain_docx()))
        self.assertEqual((other.status, other.notes), ("ok", []))
        self.assertEqual([(s["kind"], s["location"], s["text"]) for s in other.segments],
                         [(s["kind"], s["location"], s["text"]) for s in usual.segments])
        self.assertIn("Device | Router", [s["text"] for s in other.segments])

    def test_an_absolute_target_in_the_package_relationships_is_followed(self):
        self.assertEqual(read(renamed(plain_docx(), "word/main.xml", absolute=True)).status, "ok")

    def test_the_main_part_is_the_one_the_package_names(self):
        with zipfile.ZipFile(io.BytesIO(renamed(plain_docx()))) as zf:
            self.assertEqual(extractors._main_part(zf), "word/document2.xml")
        with zipfile.ZipFile(io.BytesIO(plain_docx())) as zf:
            self.assertEqual(extractors._main_part(zf), "word/document.xml")

    def test_a_file_with_no_main_part_still_fails_plainly(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
        result = read(out.getvalue())
        self.assertEqual(result.status, "error")
        self.assertTrue(re.search(r"extraction failed", result.notes[0]))

    def test_the_extractor_version_changed_so_old_failed_reads_are_not_reused(self):
        self.assertNotEqual(EXTRACTOR_VERSION, "1")


if __name__ == "__main__":
    unittest.main()
