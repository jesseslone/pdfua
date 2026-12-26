"""A page with nothing on it but its running header is blank; anything else that is silent is read or reported."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, listen, run_vlm

HEAD = "Fairview Library Handbook of Standards for Staff, Volunteers and Visitors, Third Edition, Revised in Spring, Page {n} of 3"
BODY = ["The library opens an hour earlier on weekdays from the first of March until the end of the summer.",
        "Lost cards are replaced at the front desk on the same day for a small fee paid in cash or by card."]
CLAIM = "READERS WHO JOIN A BOOK GROUP BORROW TWICE AS MANY BOOKS AS THOSE WHO DO NOT, EVEN IN THEIR FIRST YEAR."
SEAL = "Round seal of the town of Fairview showing a heron over a river with the words Learn Share Grow"


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def run(middle, picture, *els):
        """Three pages; the second has `middle` printed on it (and a picture), and is read as `els`."""
        pdf = pikepdf.new()
        font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
        im = pdf.make_stream(bytes(range(256)) * 3, Type=Name.XObject, Subtype=Name.Image, Width=16, Height=16,
                             ColorSpace=Name.DeviceRGB, BitsPerComponent=8)
        for n, t in enumerate([BODY[0], middle, BODY[1]], 1):
            pg = pdf.add_blank_page(page_size=(612, 792))
            pg.obj.Resources = Dictionary(Font=Dictionary(F1=font), XObject=Dictionary(Im0=im))
            pic = "q 120 0 0 120 72 560 cm /Im0 Do Q " if picture and n == 2 else ""
            pg.Contents = pdf.make_stream((pic + f"BT /F1 8 Tf 60 750 Td ({HEAD.format(n=n)}) Tj ET "
                                           + (f"BT /F1 9 Tf 60 500 Td ({t}) Tj ET" if t else "")).encode())
        pdf.save(tmp_path / "b.pdf")
        head = [{"role": "Artifact", "kind": "header", "bbox": [90, 40, 950, 56], "text": HEAD.format(n=n)} for n in (1, 2, 3)]
        p = [{"role": "P", "bbox": [90, 355, 950, 375], "text": t} for t in BODY]
        pages = iter([[head[0], p[0]], [head[1], *els], [head[2], p[1]]])
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": next(pages)}), {}))
        st = jobs.process(tmp_path / "b.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return st["problems"], " ".join(listen.listen(tmp_path / "out" / "b.pdf")["lines"][1:])
    return run


def _other(text, box):
    return {"role": "Artifact", "kind": "other", "bbox": box, "text": text}


def test_a_page_with_only_its_running_header_is_blank(book):
    assert book("", False)[0] == []


def test_print_or_a_picture_the_reading_left_out_is_reported(book):
    assert any("page 2" in p for p in book(BODY[0][:40], False)[0])
    assert any("page 2" in p for p in book("", True)[0])


def test_a_statement_taken_for_decoration_is_read(book):
    problems, said = book(CLAIM, False, _other(CLAIM, [90, 355, 950, 375]))
    assert problems == [] and CLAIM in said


def test_a_seal_described_as_decoration_is_said_as_a_picture(book):
    para = {"role": "P", "bbox": [90, 355, 950, 375], "text": CLAIM}
    problems, said = book(CLAIM, True, _other(SEAL, [115, 140, 315, 293]), para)
    assert problems == [] and SEAL in said and CLAIM in said


def test_words_that_are_neither_printed_nor_in_a_picture_are_reported(book):
    para = {"role": "P", "bbox": [90, 355, 950, 375], "text": CLAIM}
    assert any("page 2" in p for p in book(CLAIM, True, _other(SEAL, [115, 600, 315, 750]), para)[0])


def test_a_short_statement_alone_on_its_page_is_read(book):
    short = "MOST READERS RETURN THEIR BOOKS EARLY."
    problems, said = book(short, False, _other(short, [90, 355, 950, 375]))
    assert problems == [] and short in said


def test_a_statement_repeating_a_paragraph_is_read_when_it_is_alone(book):
    again = BODY[0].upper()
    problems, said = book(again, False, _other(again, [90, 355, 950, 375]))
    assert problems == [] and again in said


def test_short_labels_that_add_up_are_read(book):
    """Labels under pictures of old covers, each too short to matter alone."""
    labels = [f"{m} 20{y} Issue" for m, y in (("July", 18), ("October", 17), ("April", 19), ("March", 21), ("June", 22), ("May", 23))]
    para = {"role": "P", "bbox": [90, 355, 950, 375], "text": CLAIM}
    row = ") Tj ET ".join([CLAIM] + [f"BT /F1 9 Tf 60 {400 - 40 * i} Td ({t}" for i, t in enumerate(labels)])
    problems, said = book(row, False, para, *[_other(t, [90, 480 + 50 * i, 300, 502 + 50 * i]) for i, t in enumerate(labels)])
    assert problems == [] and all(t in said for t in labels)
