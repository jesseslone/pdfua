"""A Code 39 barcode whose font is missing is drawn again, and a scanner reads the same from it."""
import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import fonts, pdfpage

# narrow (n) and wide (w): bar, gap, bar, ... of some characters, from the published table
TABLE = {"nnnwwnwnn": "0", "wnnwnnnnw": "1", "nnwwnnnnw": "2", "wnwwnnnnn": "3", "wnnnnwnnw": "A", "nnwnnwnnw": "B", "wnwnnwnnn": "C",
         "nnnnwwnnw": "D", "nwnnnnwnw": "-", "nwwnnnwnn": " ", "nwnnwnwnn": "*"}


def _scan(page, y) -> str:
    """What a scanner reads along the line y of a page (points from the top)."""
    im = page._page.render(scale=8).to_pil().convert("L")
    row = [im.getpixel((x, round(y * 8))) < 128 for x in range(im.width)]
    first, last = row.index(True), len(row) - row[::-1].index(True)
    runs, k = [], first
    while k < last:
        n = k
        while n < last and row[n] == row[k]:
            n += 1
        runs.append(n - k)
        k = n
    out = ""
    for i in range(0, len(runs), 10):  # nine bars and gaps, then the gap between characters
        nine = runs[i:i + 9]
        middle = (min(nine) + max(nine)) / 2
        out += TABLE["".join("w" if v > middle else "n" for v in nine)]
    return out


def _tagged(tmp_path, text, name="Free3of9", widths=490, **more):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(
        Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/" + name), Encoding=Name.WinAnsiEncoding, FirstChar=32, LastChar=126,
        Widths=Array([widths] * 95 if isinstance(widths, int) else widths),
        FontDescriptor=pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, FontName=Name("/" + name), Flags=32, ItalicAngle=0, StemV=80, CapHeight=700,
                                                    Ascent=750, Descent=0, FontBBox=[0, 0, 500, 750])))))
    pg.Contents = pdf.make_stream(f"BT /F1 36 Tf 72 700 Td ({text}) Tj ET".encode())
    pdf.save(tmp_path / "a.pdf")
    return fonts.embed_fonts(tmp_path / "a.pdf", tmp_path / "b.pdf")


@pytest.fixture(autouse=True)
def none_installed(monkeypatch):
    monkeypatch.setattr(fonts, "find_installed", lambda name: None)


@pytest.mark.parametrize("name", ["Free3of9", "ABCDEF+Code39", "IDAutomationC39S", "3of9Barcode", "Barcode-39"])
def test_a_scanner_reads_what_the_text_says(tmp_path, name):
    st = _tagged(tmp_path, "*A-103 2CBD*", name)
    assert fonts.not_embedded(st) == []
    with pdfpage.open_pdf(tmp_path / "b.pdf") as d:
        assert _scan(d[0], 792 - 700 - 10) == "*A-103 2CBD*"
        assert d[0].text().strip() == "*A-103 2CBD*"


def test_a_file_in_small_letters_scans_as_capitals(tmp_path):
    _tagged(tmp_path, "*a1b*")
    with pdfpage.open_pdf(tmp_path / "b.pdf") as d:
        assert _scan(d[0], 82) == "*A1B*"


@pytest.mark.parametrize("what", [dict(text="*A_1*"), dict(text="*A1*", widths=[400 + k for k in range(95)]), dict(text="*A1*", name="Code128"),
                                  dict(text="*A1*", name="Code93"), dict(text="*a1*", name="Code39ExtendedFull")])
def test_what_is_not_certain_is_left_as_it_was(tmp_path, what):
    assert fonts.not_embedded(_tagged(tmp_path, **what)) != []
