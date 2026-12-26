"""A model writes the raised and lowered digits of a formula as signs of their own ("Q\u2085\u2080%", "PCT\u2081"); the page
draws small ordinary digits. The formula must still be found in its cell, not in the chart below the table."""
import pikepdf
from pikepdf import Dictionary, Name

from pdfua import readback
from test_letters import tag  # noqa: F401 - the fixture

LOW = str.maketrans("0123456789", "\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089")
ROWS = [("50", "2", "1.82", "0.00354", "0.00202", "0.00187", "0.646", "0.00224"), ("20", "5", "2.12", "0.00306", "0.00244", "0.00229", "0.631", "0.00199"),
        ("10", "10", "2.28", "0.00278", "0.00265", "0.00251", "0.623", "0.00187"), ("4", "25", "2.44", "0.00251", "0.00286", "0.00276", "0.615", "0.00175"),
        ("2", "50", "2.55", "0.00233", "0.00299", "0.00293", "0.610", "0.00168"), ("1", "100", "2.64", "0.00218", "0.00311", "0.00309", "0.605", "0.00161"),
        ("0.5", "200", "2.72", "0.00204", "0.00321", "0.00324", "0.601", "0.00156"), ("0.2", "500", "2.81", "0.00188", "0.00333", "0.00342", "0.597", "0.00150")]


def test_formulas_stay_in_their_table(tag):  # noqa: F811
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/Times-Roman"))))
    ops, rows = ["250 320 320 200 re S"], [["Chance", "Interval", "Equation"]]

    def at(x, y, size, text):
        ops.append(f"BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET")
    for x, t in ((74, "Chance"), (156, "Interval"), (274, "Equation")):
        at(x, 670, 9, t)
    for k, (p, n, a, b, c, d, e, f) in enumerate(ROWS):
        y = 654 - 14.4 * k
        at(74, y, 9, p)
        at(156, y, 9, n)
        at(274, y, 9, "Q")
        at(280, y - 4, 6, f"{p}%")
        at(295, y, 9, "= 10")
        for x, t, low in ((314, f"[{a} + {b}PCT", "1"), (374, f"- {c}PCT", "3"), (418, f"+ {d}PCT", "5"), (482, f"[{e} + {f}PCT", "2")):
            at(x, y + 3, 6.2, t)
            at(x + (54 if "[" in t else 37), y + 1, 4.5, low)
        at(460, y, 9, "] DA")
        at(540, y + 3, 6.2, "]")
        rows.append([p, n, f"Q{p.translate(LOW)}% = 10^[{a}+{b}PCT\u2081-{c}PCT\u2083+{d}PCT\u2085]DA^[{e}+{f}PCT\u2082]"])
    for k, t in enumerate(("1,000,000", "100,000", "10,000", "1,000", "100")):
        at(256, 518 - 34 * k, 7, t)
        at(300 + 55 * k, 330, 7, t)
    pg.Contents = pdf.make_stream("\n".join(ops).encode())
    _, out = tag(pdf, {"role": "Table", "bbox": [63, 135, 942, 310], "rows": rows, "header_rows": 1, "header_cols": 2},
                 {"role": "Figure", "bbox": [406, 333, 938, 607], "alt": "A chart of the eight equations."})
    read = list(readback.walk(out))
    cells = " ".join(i["text"] for i in read if i["role"] == "TD")
    assert [n for r in ROWS for n in r[2:] if n not in cells] == []
    assert not any("PCT" in i["text"] for i in read if i["role"] == "Figure")


def test_what_counts_as_the_letters_of_a_word():
    """Lowered digits do not: with them a reading's "PCT\u2081" was another word than the page's, and rows of a real table
    went to the chart below. Raised ones do: the page prints a note's mark as an ordinary 1 before its word.
    Greek letters by themselves and the italics of mathematics do not: they are signs, placed by what is around them."""
    from pdfua.tag import _norm
    assert [_norm(t) for t in ("PCT\u2081", "Q\u2085\u2080%", "\u00b9See", "\ufb01ve", "\u041f\u0440\u0430\u0432\u0430", "\u0438")] \
        == ["pct", "q", "1see", "five", "\u043f\u0440\u0430\u0432\u0430", "\u0438"]
    assert [_norm(t) for t in ("\u0393", "\u03bb\u00b7", "\U0001d434", "\u03b3i", "\u03bb\u03cc\u03b3\u03bf\u03c2")] == ["", "", "", "i", "\u03bb\u03cc\u03b3\u03bf\u03c2"]
