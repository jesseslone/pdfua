"""A space of another font set on top of a word is taken out; everything else on the page stays as it was."""
import pikepdf
from pikepdf import Dictionary, Name

from pdfua import pdfpage, strayspace


def test_only_the_stray_space_goes(tmp_path):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    font = {k: Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/" + b), FirstChar=32, LastChar=126, Widths=[500] * 95)
            for k, b in (("F1", "Helvetica"), ("F2", "Times-Roman"))}
    pg.obj.Resources = Dictionary(Font=Dictionary(**font))
    # "vis" is 18 points wide; the space of F2 lies on its last letter, and "itors" goes on where "vis" ends
    pg.Contents = pdf.make_stream(b"0.5 w 72 690 m 200 690 l S BT /F1 12 Tf 72 700 Td (vis) Tj /F2 12 Tf 12 0 Td [( ) 0 (itors)] TJ "
                                  b"ET 1 0 0 RG 72 600 40 40 re S")
    before = [str(op) for _, op in pikepdf.parse_content_stream(pg)]
    assert strayspace.drop(pdf, pg) == 1
    assert [str(op) for _, op in pikepdf.parse_content_stream(pg)] == before
    pdf.save(tmp_path / "a.pdf")
    with pdfpage.open_pdf(tmp_path / "a.pdf") as d:
        assert [w[4] for w in d[0].words()] == ["visitors"]


def test_a_page_without_one_is_not_touched():
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica,
                                                                FirstChar=32, LastChar=126, Widths=[500] * 95)))
    pg.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td (two words) Tj ET")
    was = pg.Contents.read_bytes()
    assert strayspace.drop(pdf, pg) == 0 and pg.Contents.read_bytes() == was
