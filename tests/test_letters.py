"""Letters of any script, and letters joined in one glyph, reach a screen reader."""
import io
import json

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import jobs, listen, run_vlm


@pytest.fixture
def tag(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def go(pdf, *els):
        pdf.save(tmp_path / "in.pdf")
        monkeypatch.setenv("PDFUA_VLM_CONCURRENCY", "1")
        replies = iter(els if isinstance(els[0], list) else [list(els)] * len(pdf.pages))  # a list for each page
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": next(replies)}), {}))
        st = jobs.process(tmp_path / "in.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return st, tmp_path / "out" / "in.pdf"
    return go


def _heard(out):
    return " ".join(listen.listen(out)["lines"][1:])


def _page(content, **fonts):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary({f"/{k}": pdf.make_indirect(f(pdf)) for k, f in fonts.items()}))
    pg.Contents = pdf.make_stream(content.encode())
    return pdf


def _table(pdf, pairs, digits):
    rows = "\n".join(f"<{c:0{digits}X}> <{u:04X}>" for c, u in pairs)
    return pdf.make_stream((f"begincmap\n1 begincodespacerange\n<{'0' * digits}> <{'F' * digits}>\nendcodespacerange\n"
                            f"{len(pairs)} beginbfchar\n{rows}\nendbfchar\nendcmap").encode())


def _p(text, top):
    return {"role": "P", "bbox": [110, top, 900, top + 25], "text": text}


LINES = {"Russian": ["Права потерпевших от преступлений", "Порядок участия установлен в статье первой", "Суд сообщает о каждом решении"],
         "Spanish": ["Cada mensaje tendrá un límite único", "Envía fotos después del almuerzo", "Aquí está la información más útil"]}


@pytest.mark.parametrize("language", LINES)
def test_every_script_is_matched_with_its_paragraph(tag, language):
    lines = LINES[language]
    code = {ch: 33 + i for i, ch in enumerate(sorted(set("".join(lines)) - {" "}))} | {" ": 32}

    def font(pdf):
        return Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Own, FirstChar=32, LastChar=32 + len(code), Widths=Array([500] * (len(code) + 1)),
                          Encoding=Name.WinAnsiEncoding, ToUnicode=_table(pdf, [(c, ord(ch)) for ch, c in code.items()], 2))
    # two of the paragraphs lie outside the boxes they were given: only their words tell whose they are
    pdf = _page("".join(f"BT /F1 11 Tf 72 {700 - 60 * i} Td <{bytes(code[c] for c in t).hex()}> Tj ET\n" for i, t in enumerate(lines)), F1=font)
    st, out = tag(pdf, _p(lines[0], 100), *[_p(t, 400 + 60 * i) for i, t in enumerate(lines[1:])])
    assert st["problems"] == [] and jobs.coverage(st["stats"]) == 1.0
    assert all(t in _heard(out) for t in lines)


def _program(width):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    pen = TTGlyphPen(None)
    for i, pt in enumerate([(50, 0), (50, 700), (400, 0)]):
        (pen.lineTo if i else pen.moveTo)(pt)
    pen.closePath()
    shape = pen.glyph()
    fb = FontBuilder(1000, isTTF=True)
    names = [".notdef", "a", "b", "c"]
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({0x41: "c"})
    fb.setupGlyf(dict.fromkeys(names, shape))
    fb.setupHorizontalMetrics({n: (width, 50) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Joined", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    data = io.BytesIO()
    fb.save(data)
    return data.getvalue()


def _composite(widths=None, width=500):
    def font(pdf):
        own = Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=Name("/ABCDEF+Joined"), DW=500, CIDToGIDMap=Name.Identity,
                         CIDSystemInfo=Dictionary(Registry=b"Adobe", Ordering=b"Identity", Supplement=0))
        if widths:
            own.W = Array([1, Array(widths)])
        own.FontDescriptor = pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, FontName=Name("/ABCDEF+Joined"), Flags=4, ItalicAngle=0, Ascent=800,
                                                          Descent=-200, CapHeight=700, StemV=80, FontBBox=Array([0, -200, 1000, 800]), FontFile2=pdf.make_stream(_program(width))))
        return Dictionary(Type=Name.Font, Subtype=Name.Type0, BaseFont=Name("/ABCDEF+Joined"), Encoding=Name("/Identity-H"), DescendantFonts=Array([own]),
                          ToUnicode=_table(pdf, [(1, 0xFFFD), (2, 0xFFFD), (3, 0x41)], 4))
    return font


def _latin(pdf):
    return Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)


PLAIN = ["The award is given once a year by the people who work beside the winner.",
         "Every member of the staff may send in a name before the end of the month.",
         "All of the names are read aloud at the spring dinner in the main hall."]


def test_joined_letters_the_file_cannot_name_are_read(tag):
    """Word writes "ti" and "tt" as one glyph and says of it only that it is unknown."""
    pdf = _page("BT /F1 12 Tf 72 700 Td (He is mo) Tj /F2 12 Tf <0001> Tj /F1 12 Tf (vated, a) Tj /F2 12 Tf <0002> Tj /F1 12 Tf (en) Tj "
                "/F2 12 Tf <0001> Tj /F1 12 Tf (ve and never late.) Tj ET " + "".join(
                    f"BT /F1 12 Tf 72 {640 - 20 * i} Td ({t}) Tj ET " for i, t in enumerate(PLAIN)), F1=_latin, F2=_composite())
    _, out = tag(pdf, _p("He is motivated, attentive and never late.", 100), *[_p(t, 178 + 25 * i) for i, t in enumerate(PLAIN)])
    assert "He is motivated, attentive and never late." in _heard(out)


def test_a_glyph_nobody_can_name_is_not_guessed(tag):
    pdf = _page("BT /F1 12 Tf 72 700 Td (See you soon ) Tj /F2 12 Tf <0001> Tj ET", F1=_latin, F2=_composite())
    _, out = tag(pdf, _p("See you soon \U0001f600", 100))
    assert "See you soon" in _heard(out)


def test_the_widths_a_file_gives_and_those_in_its_font_agree(tag):
    """PDF/UA 7.21.5: the font inside the file is brought in line, so that nothing on the page moves."""
    from fontTools.ttLib import TTFont
    pdf = _page("BT /F1 12 Tf 72 700 Td (Grade ) Tj /F2 12 Tf <0003> Tj ET", F1=_latin, F2=_composite([667, 667, 662], 667))
    _, out = tag(pdf, _p("Grade A", 100))
    with pikepdf.open(out) as done:
        own = done.pages[0].Resources.Font.F2.DescendantFonts[0]
        assert [float(x) for x in own.W[1]] == [667, 667, 662]
        assert TTFont(io.BytesIO(own.FontDescriptor.FontFile2.read_bytes()))["hmtx"]["c"][0] == 662


def test_two_list_items_written_as_one_piece_of_text(tag):
    """The number belongs to the first item, most of the words to the second."""
    pdf = _page("BT /F1 12 Tf 72 700 Td (1. Go Every visitor signs the book at the door before the visit) Tj ET", F1=_latin)
    item = {"role": "LI", "level": 1, "bbox": [110, 100, 900, 125]}
    _, out = tag(pdf, {**item, "label": "1.", "text": "Go"}, {**item, "label": None, "text": "Every visitor signs the book at the door before the visit"})
    assert "Every visitor signs the book at the door before the visit" in _heard(out)


def test_words_written_with_joined_letter_signs_are_heard(tag):
    """The file's text says "of\\ufb01cers" with one sign for "fi", and the model writes the letters out."""
    said = "officers staffing offices, official affiliates and efficient staff office traffic"
    code = {ch: 33 + i for i, ch in enumerate(sorted(set(said) - {" "}))} | {" ": 32, "ffi": 100, "ff": 101}

    def font(pdf):
        pairs = [(c, ord({"ffi": "\ufb03", "ff": "\ufb00"}.get(ch, ch))) for ch, c in code.items()]
        return Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Own, FirstChar=32, LastChar=101, Widths=Array([500] * 70),
                          Encoding=Name.WinAnsiEncoding, ToUnicode=_table(pdf, pairs, 2))
    import re
    shown = "".join(f"{code[t]:02X}" for t in re.findall("ffi|ff|.", said))
    st, _ = tag(_page(f"BT /F1 12 Tf 72 700 Td <{shown}> Tj ET", F1=font), _p(said, 100))
    assert st["problems"] == []


@pytest.mark.parametrize("header, bodies", [
    ("Visitor rules of the city", ["Everyone signs the book.", "Bags stay in the lobby.", "Visits end at four."]),
    ("Правила посещения для города", ["Каждый расписывается в книге.", "Сумки остаются внизу.", "Встречи до четырех."])])
def test_running_headers_are_known_in_every_script(tag, header, bodies):
    """The model calls the repeated header a header on two pages and a paragraph on none: silent in any script."""
    code = {ch: 33 + i for i, ch in enumerate(sorted(set("".join([header, *bodies])) - {" "}))} | {" ": 32}
    pdf = pikepdf.new()
    f = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Own, FirstChar=32, LastChar=32 + len(code),
                                     Widths=Array([500] * (len(code) + 1)), Encoding=Name.WinAnsiEncoding,
                                     ToUnicode=_table(pdf, [(c, ord(ch)) for ch, c in code.items()], 2)))
    for b in bodies:
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=f))
        hexed = lambda t: "".join(f"{code[ch]:02X}" for ch in t)  # noqa: E731
        pg.Contents = pdf.make_stream(f"BT /F1 12 Tf 72 755 Td <{hexed(header)}> Tj ET BT /F1 12 Tf 72 600 Td <{hexed(b)}> Tj ET".encode())
    st, out = tag(pdf, *[[{"role": "Artifact", "kind": "header", "text": header, "bbox": [110, 30, 700, 50]},
                          {"role": "P", "text": b, "bbox": [110, 225, 700, 250]}] for b in bodies])
    assert st["problems"] == [] and _heard(out).count(header) <= 1 and all(b in _heard(out) for b in bodies)


def test_a_header_of_one_page_only_is_read_in_every_script(tag):
    st, out = tag(_russian("Министерство внутренних дел города", "Суд сообщает о каждом решении"),
                  {"role": "Artifact", "kind": "header", "text": "Министерство внутренних дел города", "bbox": [110, 30, 700, 50]},
                  {"role": "P", "text": "Суд сообщает о каждом решении", "bbox": [110, 225, 700, 250]})
    assert st["problems"] == [] and "Министерство" in _heard(out)


def _russian(header, body):
    code = {ch: 33 + i for i, ch in enumerate(sorted(set(header + body) - {" "}))} | {" ": 32}
    hexed = lambda t: "".join(f"{code[ch]:02X}" for ch in t)  # noqa: E731
    return _page(f"BT /F1 12 Tf 72 755 Td <{hexed(header)}> Tj ET BT /F1 12 Tf 72 600 Td <{hexed(body)}> Tj ET", F1=lambda pdf: Dictionary(
        Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Own, FirstChar=32, LastChar=32 + len(code), Widths=Array([500] * (len(code) + 1)),
        Encoding=Name.WinAnsiEncoding, ToUnicode=_table(pdf, [(c, ord(ch)) for ch, c in code.items()], 2)))
