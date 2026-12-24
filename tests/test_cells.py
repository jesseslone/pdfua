"""Words of a table go to the cell the model read them in, also when the file draws them oddly."""
import pikepdf
from pikepdf import Dictionary, Name

from pdfua import pdfpage, tag


def page_of(tmp_path, content):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Contents = pdf.make_stream(content.encode())
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Courier, Encoding=Name.WinAnsiEncoding,
                      FirstChar=32, LastChar=126, Widths=pikepdf.Array([600] * 95))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
    pdf.save(tmp_path / "a.pdf")
    doc = pdfpage.open_pdf(tmp_path / "a.pdf")
    return doc, doc[0], pikepdf.open(tmp_path / "a.pdf")


def table(rows):
    return [{"role": "Table", "header_rows": 1, "rows": rows, "bbox": [0, 0, 1000, 500]}]


def cells(tmp_path, content, rows):
    """[(row, column)] the model's cells found for the pieces of the page's text, in the order drawn."""
    doc, page, pdf = page_of(tmp_path, content)
    els, sink = table(rows), []
    assign = tag.Assigner(page, els)
    assign.links = []
    stats = dict.fromkeys(("text_tagged", "text_artifact", "text_orphan", "xobj_artifact"), 0)
    tag.tag_page(pdf, pdf.pages[0], els, assign, 0, sink, stats, False)
    doc.close()
    return [it[5] for it in sink]


BODY = " ".join(f"BT /F1 10 Tf {x} {y} Td ({t}) Tj ET" for y, row in ((640, ("ann", "open")), (620, ("bob", "shut")))
                for x, t in zip((72, 126), row))


def test_two_heads_that_touch_are_two_cells(tmp_path):
    head = "BT /F1 10 Tf 96 660 Td (Owner) Tj ET BT /F1 10 Tf 126 660 Td (Status) Tj ET "
    rows = [["Owner", "Status"], ["ann", "open"], ["bob", "shut"]]
    assert cells(tmp_path, head + BODY, rows)[:2] == [(0, 0), (0, 1)]


def test_a_slip_the_model_put_right_stays_in_its_cell(tmp_path):
    head = "BT /F1 10 Tf 72 660 Td (Name) Tj ET BT /F1 10 Tf 126 660 Td (Downaloadable) Tj ET "
    rows = [["Name", "Downloadable"], ["ann", "open"], ["bob", "shut"]]
    assert cells(tmp_path, head + BODY, rows)[:2] == [(0, 0), (0, 1)]


def test_columns_set_with_the_space_bar_and_heads_after_a_wide_gap(tmp_path):
    rows = [["Name", "Number"], ["ann", "open"], ["bob", "shut"]]
    assert cells(tmp_path, "BT /F1 10 Tf 72 660 Td (Name     Number) Tj ET " + BODY, rows)[:2] == [(0, 0), (0, 1)]
    gap = "BT /F1 10 Tf 72 660 Td (Name) Tj ET BT /F1 10 Tf 72 660 Td [-30000 (Number)] TJ ET "
    assert cells(tmp_path, gap + BODY, rows)[:2] == [(0, 0), (0, 1)]


def test_cut_strings_hold_the_same_letters():
    arr = [pikepdf.String("a b    c   d "), -300, pikepdf.String("   e")]
    cut = tag._cut_at_spaces(arr)
    assert b"".join(bytes(v) for v in cut if isinstance(v, pikepdf.String)) == b"a b    c   d    e"
    assert [bytes(v) for v in cut if isinstance(v, pikepdf.String)][:3] == [b"a b    ", b"c   ", b"d "]
