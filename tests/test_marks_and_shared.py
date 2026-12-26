"""Check marks in a symbol font the file only names, and drawings that several pages share."""
import json

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import fonts, jobs, readback, run_vlm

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


def _embedded(f):
    d = f.get("/FontDescriptor") or {}
    return "/FontFile2" in d or "/FontFile3" in d


def _heard(out):
    return " ".join(i["text"] or "" for i in readback.walk(out))


def _marked(code, **symbols):
    """`code` drawn in Zapf Dingbats, or in the font given as symbols=Dictionary(...)."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=_font(pdf, "Helvetica"), Z=pdf.make_indirect(symbols["font"]) if symbols else _font(pdf, "ZapfDingbats")))
    pg.Contents = pdf.make_stream(f"BT /F1 11 Tf 72 700 Td ({LINE}) Tj ET BT /Z 14 Tf 72 640 Td ({code}) Tj ET BT /F1 11 Tf 100 640 Td (Brakes) Tj ET".encode())
    return pdf


P1 = {"role": "P", "bbox": [110, 105, 900, 125], "text": LINE}


def _line(mark):
    return [P1, {"role": "P", "bbox": [110, 175, 300, 200], "text": f"{mark} Brakes"}]


@pytest.mark.parametrize("code, mark, width", [("4", "\u2714", 846), ("8", "\u2718", 677), ("n", "\u25a0", 761), ("o", "\u274f", 762),
                                               ("H", "\u2605", 816), ("\\324", "\u2794", 894)])
def test_a_mark_in_an_unembedded_symbol_font_is_drawn_and_read(tag, code, mark, width):
    out = tag(_marked(code), _line(mark))
    with pikepdf.open(out) as pdf:
        f = pdf.pages[0].Resources.Font.Z
        assert _embedded(f)
        n = 0o324 if len(code) > 1 else ord(code)
        assert float(f.Widths[n - int(f.FirstChar)]) == width
    assert mark in _heard(out)


@pytest.mark.parametrize("name, code, extra, mark", [
    ("Symbol", "\\263", {}, "\u2265"),
    ("Symbol", "\\001", {"Encoding": Dictionary(Type=Name.Encoding, Differences=Array([1, Name.bullet]))}, "\u2022"),
    ("SymbolMT", "\\267", {"Subtype": Name.TrueType, "FirstChar": 183, "LastChar": 183, "Widths": Array([460])}, "\u2022")])
def test_the_symbol_font_is_drawn_and_read(tag, name, code, extra, mark):
    out = tag(_marked(code, font=Dictionary(**{"Type": Name.Font, "Subtype": Name.Type1, "BaseFont": Name("/" + name), **extra})), _line(mark))
    with pikepdf.open(out) as pdf:
        assert _embedded(pdf.pages[0].Resources.Font.Z)
    assert mark in _heard(out)


def _install(folder, monkeypatch, fs_type=8):
    """A stand-in for the Wingdings of this computer: its one mark is a check."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    pen = TTGlyphPen(None)
    for i, pt in enumerate([(50, 0), (450, 700), (850, 0)]):
        (pen.lineTo if i else pen.moveTo)(pt)
    pen.closePath()
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "check"])
    fb.setupCharacterMap({0xF0FC: "check"})
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "check": pen.glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "check": (892, 50)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Wingdings", "styleName": "Regular", "psName": "Wingdings-Regular", "fullName": "Wingdings"})
    fb.setupOS2(fsType=fs_type)
    fb.setupPost()
    for t in fb.font["cmap"].tables:
        t.platformID, t.platEncID = 3, 0
    fb.font["cmap"].tables = fb.font["cmap"].tables[:1]
    folder.mkdir()
    fb.save(folder / "wingding.ttf")
    monkeypatch.setenv("PDFUA_FONT_DIRS", str(folder))
    monkeypatch.setattr(fonts, "_installed", None)


def _wingdings(code=0xFC):
    return Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/Wingdings-Regular"), FirstChar=code, LastChar=code, Widths=Array([892]))


def test_the_wingdings_of_this_computer_is_put_in(tag, tmp_path, monkeypatch):
    _install(tmp_path / "f", monkeypatch)
    out = tag(_marked("\\374", font=_wingdings()), _line("\u2714"))
    with pikepdf.open(out) as pdf:
        assert _embedded(pdf.pages[0].Resources.Font.Z)
    assert "\u2714" in _heard(out)


def test_a_symbol_font_that_may_not_be_passed_on_or_lacks_the_mark_is_left_out(tag, tmp_path, monkeypatch):
    _install(tmp_path / "f", monkeypatch, fs_type=2)
    with pikepdf.open(tag(_marked("\\374", font=_wingdings()), _line("\u2714"))) as pdf:
        assert not _embedded(pdf.pages[0].Resources.Font.Z)
    _install(tmp_path / "g", monkeypatch)
    with pikepdf.open(tag(_marked("\\373", font=_wingdings(0xFB)), _line("\u2717"))) as pdf:
        assert not _embedded(pdf.pages[0].Resources.Font.Z)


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
