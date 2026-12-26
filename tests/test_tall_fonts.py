"""Fonts that claim letters several lines tall: words still belong to the paragraph they are printed in."""
import pikepdf
from pikepdf import Array, Dictionary, Name

from test_letters import _heard, _page, tag  # noqa: F401 - the fixture

LEFT = ["Riverside Branch Office", "12 High Street, off 3rd Avenue", "Riverside, ZZ 00501", "(555) 555-0127"]
RIGHT = ["Hillcrest Library Office", "40 E. Garden, Suite 25", "Hillcrest, ZZ 00645", "(555) 555-0104"]


def _font(ascent, descent):
    def make(pdf):
        return Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name.Tall, FirstChar=32, LastChar=126,
                          Widths=Array([500] * 95), Encoding=Name.WinAnsiEncoding,
                          FontDescriptor=pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, FontName=Name.Tall, Flags=32, ItalicAngle=0, StemV=80,
                                                                      CapHeight=700, Ascent=ascent, Descent=descent, FontBBox=[-500, descent, 1300, ascent])))
    return make


def test_an_address_list_in_two_columns_is_read_one_address_at_a_time(tag):  # noqa: F811
    show, els = {}, []
    for x, col in ((72, LEFT), (330, RIGHT)):
        for n, line in enumerate(col):
            y = 600 - 13 * n  # (written row by row, as a word processor does)
            at = x
            for piece in line.replace("9th", "9|th").replace("-", "-|").split("|"):  # words written in pieces
                show.setdefault(n, []).append(f"BT /F1 11 Tf {at} {y} Td ({piece.replace('(', chr(92) + '(').replace(')', chr(92) + ')')}) Tj ET")
                at += 5.5 * len(piece)
            top = round((792 - y - 9) / 0.792)
            els.append({"role": "P", "bbox": [round(x / 0.612), top, round((x + 170) / 0.612), top + 15], "text": line})
    _, out = tag(_page("\n".join(t for n in show for t in show[n]), F1=_font(3100, -2500)), *els)
    said = _heard(out)
    assert [t for t in LEFT + RIGHT if t not in said] == [], said


def test_words_stand_where_they_are_printed(tmp_path):
    from pdfua import pdfpage
    boxes = []
    for up, down in ((900, -200), (3100, -2500)):
        _page("BT /F1 11 Tf 72 600 Td (Word) Tj ET BT 0 1 -1 0 300 300 Tm /F1 11 Tf (Side) Tj ET", F1=_font(up, down)).save(tmp_path / "a.pdf")
        with pdfpage.open_pdf(tmp_path / "a.pdf") as d:
            boxes.append([w[:4] for w in d[0].words()])
    for a, b in zip(*boxes):
        assert max(abs(p - q) for p, q in zip(a, b)) < 2
