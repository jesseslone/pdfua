"""Text written one letter at a time in a drawn (Type 3) font, as browsers and design tools export it."""
import pikepdf
from pikepdf import Array, Dictionary, Name

from pdfua import pdfpage
from test_letters import _heard, _page, tag  # noqa: F401 - the fixture

LEFT = ["This section tells about people", "placed on supervision by the", "office who are entered in the"]
RIGHT = ["The defendant must meet other", "obligations before they can be", "released to the community."]


def _drawn(pdf):
    """A Type 3 font whose glyph space runs downwards; every letter is a box half an em wide."""
    glyph = pdf.make_stream(b"1000 0 0 0 900 1400 d1 100 0 800 1400 re f")
    blank = pdf.make_stream(b"1000 0 d0")
    names = Array([Name.space] + [Name(f"/g{c}") for c in range(33, 127)])
    procs = Dictionary({"/space": blank, **{f"/g{c}": glyph for c in range(33, 127)}})
    rows = "\n".join(f"<{c:02X}> <{c:04X}>" for c in range(32, 127))
    cmap = pdf.make_stream(f"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n95 beginbfchar\n{rows}\nendbfchar\nendcmap".encode())
    return Dictionary(Type=Name.Font, Subtype=Name.Type3, FontMatrix=Array([0.0005, 0, 0, -0.0005, 0, 0]), FontBBox=Array([0, 0, 0, 0]),
                      FirstChar=32, LastChar=126, Widths=Array([1000] * 95), CharProcs=procs, ToUnicode=cmap,
                      Encoding=Dictionary(Type=Name.Encoding, Differences=Array([32, *names])))


def _spell(x, y, text, size=10):
    def esc(c):
        return "\\" + c if c in "()\\" else c
    # (the page is turned over and the text back again, letters upside down in their own space)
    return f"BT /F1 {size} Tf 1 0 0 -1 {x} {y} Tm " + f" {size / 2} 0 Td ".join(f"({esc(c)}) Tj" for c in text) + " ET"


def _two_columns():
    show = [_spell(x, 700 - 13 * n, t) for n in range(3) for x, col in ((72, LEFT), (330, RIGHT)) for t in [col[n]]]
    return lambda: _page("\n".join(show), F1=_drawn)


def test_words_are_whole(tmp_path):
    _two_columns()().save(tmp_path / "a.pdf")
    with pdfpage.open_pdf(tmp_path / "a.pdf") as d:
        assert sorted(w[4] for w in d[0].words()) == sorted(" ".join(LEFT + RIGHT).split())


def test_two_columns_are_read_one_after_the_other(tag):  # noqa: F811
    els = [{"role": "P", "bbox": [110, 100, 450, 160], "text": " ".join(LEFT)}, {"role": "P", "bbox": [530, 100, 900, 160], "text": " ".join(RIGHT)}]
    _, out = tag(_two_columns()(), *els)
    assert " ".join(LEFT + RIGHT) in _heard(out)


def test_a_line_that_ends_in_a_space_still_ends(tmp_path):
    pdf = _page("BT /F1 12 Tf 72 700 Td (first line ) Tj 0 -15 Td (second line ) Tj 0 -15 Td (third) Tj ET",
                F1=lambda pdf: Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    pdf.save(tmp_path / "a.pdf")
    with pdfpage.open_pdf(tmp_path / "a.pdf") as d:
        assert len({w[5:7] for w in d[0].words()}) == 3
