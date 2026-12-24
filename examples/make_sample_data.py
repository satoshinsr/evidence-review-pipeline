"""Create a small FICTITIOUS submissions folder that exercises the pipeline.

    python examples/make_sample_data.py [destination]
"""
import io
import sys
import zipfile
from pathlib import Path

from docx import Document
from PIL import Image, ImageDraw, ImageFont


def font(size):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def screenshot(path, lines):
    image = Image.new("RGB", (900, 90 + 55 * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    for number, line in enumerate(lines):
        draw.text((40, 40 + 55 * number), line, fill="black", font=font(30))
    image.save(path)


def plan_document(path, draft=False):
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Unit X/000/0099 Development Plan"
    doc.add_heading("Strengths and areas for development", level=1)
    if draft:
        doc.add_paragraph("DRAFT NOTES: still to decide what to write here.")
    else:
        doc.add_paragraph("My main strength is staying calm with customers.")
        doc.add_paragraph("An area for development is managing my time when tasks overlap.")
    doc.add_heading("My goal", level=1)
    table = doc.add_table(rows=3, cols=2)
    for row, (label, value) in enumerate([
            ("Goal", "Use a weekly planner for every shift task"),
            ("Target date", "30 October 2026"),
            ("Started on", "03/05/2025")]):
        table.cell(row, 0).text, table.cell(row, 1).text = label, value
    doc.add_heading("Background", level=1)
    doc.add_paragraph("I completed my GCSEs in June 2019 before moving into retail work.")
    paragraph = doc.add_paragraph()
    paragraph.add_run("Unit reference: ").bold = True
    paragraph.add_run("X/000/")
    paragraph.add_run("0099").italic = True  # deliberately split across runs
    doc.add_paragraph(
        "When I first read the brief it showed unit X/000/0099 and I wrote my whole answer around "
        "it because that was the only code that I had been given by anyone on the course at "
        "that particular time so I have mentioned it here.")
    doc.add_heading("Declaration", level=1)
    doc.add_paragraph("Learner signature: ______________")
    doc.add_paragraph("Date: 01/02/2020")
    doc.core_properties.author = "Template Author"
    doc.save(path)


def build(root: Path):
    alex, jordan = root / "alex_sample", root / "jordan_example"
    for folder in (alex, jordan):
        folder.mkdir(parents=True, exist_ok=True)

    plan_document(alex / "Development_Plan_Final.docx")
    plan_document(alex / "Development_Plan_v1.docx", draft=True)
    cv = Document()
    cv.add_heading("Curriculum Vitae", level=1)
    cv.add_paragraph("Shop assistant, 04/2018 to 12/03/2021.")
    cv.save(alex / "CV_Alex_Sample.docx")
    (alex / "~$velopment_Plan_Final.tmp").write_bytes(b"lock")
    screenshot(alex / "progress_screenshot.png",
               ["Progress review 14 October 2026", "I used the planner on nine shifts"])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("evidence/reflection.txt",
                    "Review of progress: I now check my planner before each shift.\n\n"
                    "Jordan Example gave me feedback and my tutor agreed.\n"
                    "I will use the feedback from my tutor to set reminders.\n")
        zf.writestr("../outside.txt", "this member must never be extracted")
    (alex / "supporting_evidence.zip").write_bytes(buffer.getvalue())

    import pymupdf
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 90), "Unit X/000/0099 personal development", fontsize=14)
    page.insert_text((72, 130), "My strength is teamwork. I need to improve my confidence.", fontsize=11)
    page.insert_text((72, 150), "Written on 2026-10-05.", fontsize=11)
    pdf.save(jordan / "reflection.pdf")
    pdf.close()
    Image.new("RGB", (400, 300), "white").save(jordan / "blank_screenshot.png")
    (jordan / "notes.txt").write_text(
        "My role in the team is stock checking. I worked with Alex to finish the task.\n",
        encoding="utf-8")
    return root


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "sample_submissions"
    print(f"Sample submissions written to {build(target)}")
