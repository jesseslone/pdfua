"""Check marks in a symbol font the file only names, and drawings that several pages share."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, readback, run_vlm

LINE = "Drivers were asked about each of these items during the yearly review."


@pytest.fixture
def tag(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.delenv("PDFUA_EMBED_FONTS", raising=False)
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def go(pdf, *pages):
        pdf.save(tmp_path / "in.pdf")
        replies = iter(pages)
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": next(replies)}), {}))
        st = jobs.process(tmp_path / "in.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return tmp_path / "out" / "in.pdf"
    return go


def _font(pdf, name):
    return pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/" + name)))


def _marked(code):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=_font(pdf, "Helvetica"), Z=_font(pdf, "ZapfDingbats")))
    pg.Contents = pdf.make_stream(f"BT /F1 11 Tf 72 700 Td ({LINE}) Tj ET BT /Z 14 Tf 72 640 Td ({code}) Tj ET BT /F1 11 Tf 100 640 Td (Brakes) Tj ET".encode())
    return pdf


P1 = {"role": "P", "bbox": [110, 105, 900, 125], "text": LINE}


@pytest.mark.parametrize("code, mark", [("4", "\u2714"), ("8", "\u2718"), ("n", "\u25a0"), ("o", "\u274f")])
def test_a_mark_in_an_unembedded_symbol_font_is_drawn_and_read(tag, code, mark):
    out = tag(_marked(code), [P1, {"role": "P", "bbox": [110, 175, 300, 200], "text": f"{mark} Brakes"}])
    with pikepdf.open(out) as pdf:
        f = pdf.pages[0].Resources.Font.Z
        assert "/FontFile2" in f.FontDescriptor
        assert float(f.Widths[ord(code) - int(f.FirstChar)]) == {"4": 846, "8": 677, "n": 761, "o": 762}[code]
    assert mark in " ".join(i["text"] or "" for i in readback.walk(out))


def test_a_symbol_without_a_drawing_is_left_as_it_is(tag):
    out = tag(_marked("H"), [P1, {"role": "P", "bbox": [110, 175, 300, 200], "text": "\u2605 Brakes"}])
    with pikepdf.open(out) as pdf:
        assert "/FontFile2" not in (pdf.pages[0].Resources.Font.Z.get("/FontDescriptor") or {})


def test_old_marks_in_a_drawing_that_pages_share_are_removed(tag):
    pdf = pikepdf.new()
    band = pdf.make_stream(b"/Span <</MCID 7>> BDC BT /F1 9 Tf 72 760 Td (Vehicle handbook) Tj ET EMC", Type=Name.XObject, Subtype=Name.Form,
                           BBox=[0, 0, 612, 792], Resources=Dictionary(Font=Dictionary(F1=_font(pdf, "Helvetica"))))
    for n in range(2):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=_font(pdf, "Helvetica")), XObject=Dictionary(Fm0=band))
        pg.Contents = pdf.make_stream(f"/Fm0 Do BT /F1 11 Tf 72 700 Td ({LINE} {n}) Tj ET".encode())
    head = {"role": "Artifact", "kind": "header", "text": "Vehicle handbook"}
    out = tag(pdf, *[[head, {**P1, "text": f"{LINE} {n}"}] for n in range(2)])
    with pikepdf.open(out) as pdf:
        forms = [o for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Form"]
        assert len({pg.Resources.XObject.Fm0.objgen for pg in pdf.pages if "/XObject" in pg.Resources}) == 1
        assert not any(b"MCID" in o.read_bytes() for o in forms)


def test_a_code_the_encoding_leaves_unused_is_a_bullet(tag):
    """PDF 32000 Annex D: unused codes above 32 in WinAnsiEncoding print a bullet."""
    pdf = _marked("4")
    f = _font(pdf, "Georgia-Italic")
    f.Encoding = Name.WinAnsiEncoding
    pdf.pages[0].Resources.Font.G = f
    pdf.pages[0].Contents = pdf.make_stream(f"BT /F1 11 Tf 72 700 Td ({LINE}) Tj ET BT /G 14 Tf 72 640 Td (\\177) Tj ET BT /F1 11 Tf 100 640 Td (Brakes) Tj ET".encode())
    out = tag(pdf, [P1, {"role": "LI", "label": "\u2022", "bbox": [110, 175, 300, 200], "text": "Brakes"}])
    with pikepdf.open(out) as pdf:
        w = pdf.pages[0].Resources.Font.G.Widths
        assert float(w[127]) == float(w[149]) > 0


def test_the_dot_is_round(tag):
    import io

    from PIL import Image, ImageChops, ImageOps

    from pdfua import pdfpage
    out = tag(_marked("l"), [P1, {"role": "P", "bbox": [110, 175, 300, 200], "text": "\u25cf Brakes"}])
    with pdfpage.open_pdf(out) as doc:
        page = Image.open(io.BytesIO(doc[0].png(dpi=288))).convert("L")
    dot = page.crop((280, 540, 380, 640))
    dot = dot.crop(ImageOps.invert(dot).getbbox())
    assert dot.size[0] > 30 and abs(dot.size[0] - dot.size[1]) <= 2
    off = ImageChops.difference(dot, ImageOps.mirror(dot)).point(lambda v: 255 if v > 128 else 0)
    assert off.histogram()[255] < 0.02 * dot.size[0] * dot.size[1]
