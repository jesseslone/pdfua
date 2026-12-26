"""Text drawn by a nested graphic (Form XObject) is unpacked so that it can be tagged and read."""
import pikepdf
from pikepdf import Array, Dictionary, Name

from pdfua import pdfpage
from pdfua.forms import unwrap_text_forms


def _pdf(path, group=False, gs=None):
    pdf = pikepdf.new()

    def font(name):
        return pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/" + name), Encoding=Name.WinAnsiEncoding))
    inner = pdf.make_stream(b"BT /F1 10 Tf 5 5 Td (Office hours) Tj ET", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 200, 40],
                            Resources=Dictionary(Font=Dictionary(F1=font("Courier"))))
    form = pdf.make_stream(b"q 0.8 0.9 1 rg 0 0 300 80 re f BT 0 g /F1 14 Tf 10 50 Td (Call us) Tj ET Q /In Do", Type=Name.XObject,
                           Subtype=Name.Form, BBox=[0, 0, 300, 80], Matrix=[1, 0, 0, 1, 50, 100],
                           Resources=Dictionary(Font=Dictionary(F1=font("Times-Roman")), XObject=Dictionary(In=inner)))
    if group:
        form.Group = Dictionary(S=Name.Transparency)
    res = Dictionary(Font=Dictionary(F1=font("Helvetica")), XObject=Dictionary(Fm0=form))
    if gs:
        res.ExtGState = Dictionary(G0=gs)
    pdf.pages.append(pikepdf.Page(Dictionary(Type=Name.Page, MediaBox=Array([0, 0, 612, 792]), Resources=res, Contents=pdf.make_stream(
        b"BT /F1 12 Tf 72 700 Td (Body) Tj ET q " + (b"/G0 gs " if gs else b"") + b"/Fm0 Do Q"))))
    pdf.save(path)


def test_unwrapped_text_is_on_the_page_and_looks_the_same(tmp_path):
    _pdf(tmp_path / "a.pdf", group=True)
    with pikepdf.open(tmp_path / "a.pdf") as pdf:
        assert unwrap_text_forms(pdf) == 2
        shows = [str(i.operands[0]) for i in pikepdf.parse_content_stream(pdf.pages[0]) if str(i.operator) == "Tj"]
        fonts = [str(pdf.pages[0].Resources.Font[str(i.operands[0])].BaseFont) for i in pikepdf.parse_content_stream(pdf.pages[0]) if str(i.operator) == "Tf"]
        pdf.save(tmp_path / "b.pdf")
    assert shows == ["Body", "Call us", "Office hours"] and fonts == ["/Helvetica", "/Times-Roman", "/Courier"]
    with pdfpage.open_pdf(tmp_path / "a.pdf") as a, pdfpage.open_pdf(tmp_path / "b.pdf") as b:
        assert a[0].png(dpi=100) == b[0].png(dpi=100)


def test_a_graphic_blended_as_a_whole_stays_whole(tmp_path):
    _pdf(tmp_path / "a.pdf", group=True, gs=Dictionary(ca=0.5))
    with pikepdf.open(tmp_path / "a.pdf") as pdf:
        assert unwrap_text_forms(pdf) == 0


def test_pale_text_on_its_own_is_unwrapped_and_stays_pale(tmp_path):
    """See-through text alone in a graphic looks the same line by line; over a background of its own it would not."""
    _pdf(tmp_path / "a.pdf", group=True, gs=Dictionary(ca=0.4, CA=0.4, BM=Name.Normal))
    with pikepdf.open(tmp_path / "a.pdf", allow_overwriting_input=True) as pdf:
        form = pdf.pages[0].Resources.XObject.Fm0
        form.write(b"BT 0 0.2 0.6 rg /GS0 gs /F1 24 Tf 10 50 Td (Llame hoy) Tj 0 -30 Td (Gracias) Tj ET")
        form.Resources.ExtGState = Dictionary(GS0=Dictionary(ca=1, CA=1, BM=Name.Normal, SMask=Name("/None")))
        pdf.save(tmp_path / "a.pdf")
        assert unwrap_text_forms(pdf) == 1
        pdf.save(tmp_path / "b.pdf")
    with pdfpage.open_pdf(tmp_path / "a.pdf") as a, pdfpage.open_pdf(tmp_path / "b.pdf") as b:
        assert a[0].png(dpi=100) == b[0].png(dpi=100)


def test_a_text_operator_is_cut_where_a_link_ends():
    from pdfua.tag import _cut_at_links
    parts = _cut_at_links([pikepdf.String("see the guide now")], False, lambda x: 0 if 40 <= x <= 130 else None,
                          lambda c: 1.0, False, 10, 0, 0, 1)
    assert [b"".join(bytes(v) for v in a) for _, a in parts] == [b"see ", b"the guide ", b"now"]
    assert _cut_at_links([pikepdf.String("the guide")], False, lambda x: 0, lambda c: 1.0, False, 10, 0, 0, 1) == []


def test_codes_without_letters_are_never_drawn_as_boxes():
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject
    from pdfua.fonts import _glyph_numbers_fit, resolve_font_path
    from fontTools.ttLib import TTFont
    tt = TTFont(resolve_font_path("LiberationSans-Regular.ttf"))
    order, k = tt.getGlyphOrder(), 1000 / tt["head"].unitsPerEm
    ws = ArrayObject([NumberObject(round(tt["hmtx"][g][0] * k)) for g in order[:90]])
    cid = DictionaryObject({NameObject("/W"): ArrayObject([NumberObject(0), ws])})
    assert _glyph_numbers_fit(tt, cid, {36, 37, 72})  # glyph numbers of this very font
    ws[36] = NumberObject(1234)
    assert not _glyph_numbers_fit(tt, cid, {36, 37, 72})  # another font's numbers


def test_repair_closes_heading_gaps_and_keeps_rows_to_cells():
    from pdfua import repair
    pdf = pikepdf.new()

    def el(s, *kids):
        e = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + s), K=Array(list(kids))))
        for k in kids:
            k.P = e
        return e
    span, td = el("Span"), el("TD")
    root = el("Document", el("H1"), el("H4"), el("Table", el("TR", span, td)))
    assert repair.fix_heading_steps(root, {}) == 1 and str(root.K[1].S) == "/H2"
    assert repair.fix_rows(root, {}) == 1
    assert [str(c.S) for c in root.K[2].K[0].K] == ["/TD"] and str(td.K[0].S) == "/Span"
