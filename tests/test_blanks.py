"""Rows of underscores are read as "blank", and the page keeps its look."""
import pikepdf
from pikepdf import Array, Dictionary, Name, String

from pdfua import blanks
from pdfua.pdfpage import Rect

US = {0x5F}


def text(parts):
    return [(b, b"".join(bytes(v) for v in items if isinstance(v, String))) for b, items in parts]


def test_a_row_is_cut_out_and_nothing_is_lost():
    got = blanks.cut([String("Name: ______ Date: ___")], US, 1)
    assert text(got) == [(False, b"Name: "), (True, b"______"), (False, b" Date: "), (True, b"___")]
    assert text(blanks.cut([String("a_b __init")], US, 1)) == [(False, b"a_b __init")]
    kept = blanks.cut([String("__"), -20, String("__"), -3000, String("____")], US, 1)
    assert [v for _, items in kept for v in items if not isinstance(v, String)] == [-20, -3000]
    assert sum(b for b, _ in kept) == 2
    wide = blanks.cut([String(b"\0A\0_\0_\0_")], US, 2)
    assert text(wide) == [(False, b"\0A"), (True, b"\0_\0_\0_")]


def page(*shows):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page()
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=font))
    body = "".join(f"/Span <</MCID {m}>> BDC ({s}) Tj EMC\n" for m, s in shows)
    pg.obj.Contents = pdf.make_stream(f"BT /F1 12 Tf 72 700 Td {body} ET".encode())
    return pdf, pg


def said(pg):
    return [str(o[1].ActualText).strip() for o, op in pikepdf.parse_content_stream(pg) if str(op) == "BDC" and "/ActualText" in o[1]]


def shown(pg):
    return b"".join(bytes(o[0]) if str(op) == "Tj" else b"".join(bytes(v) for v in o[0] if isinstance(v, String))
                    for o, op in pikepdf.parse_content_stream(pg) if str(op) in ("Tj", "TJ"))


def test_blanks_are_said_once_each():
    pdf, pg = page((0, "Name: ____"), (1, "______"), (2, "Date: __"), (3, "____"))
    sink = [(0, 0, 72, 90), (0, 1, 72, 110), (1, 2, 72, 130), (1, 3, 130, 130)]
    before = shown(pg)
    assert blanks.say(pdf, pg, "en-US", sink) == 2
    assert [w for w in said(pg) if w] == ["blank", "blank"] and shown(pg) == before


def test_a_field_speaks_for_its_blank_and_other_languages_are_left_alone():
    pdf, pg = page((0, "Name: ____"))
    assert blanks.say(pdf, pg, "da", [(0, 0, 72, 90)]) == 0 and not said(pg)
    assert blanks.say(pdf, pg, "en", [(0, 0, 72, 90)], [Rect(100, 80, 200, 92)]) == 0
    assert said(pg) == [""]
