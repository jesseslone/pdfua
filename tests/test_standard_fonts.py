"""The fonts every reader has (Helvetica, Times, Courier) are often left out of a file, without a word about
them; what is put in must be called what it is, and draw the same letters."""
import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import fonts, pdfpage


@pytest.mark.parametrize("mode", ["installed", "substitute"])
@pytest.mark.parametrize("encoding", [None, "/WinAnsiEncoding"])
@pytest.mark.parametrize("name", ["/Helvetica", "/Times-Roman"])
def test_a_standard_font_left_out_of_the_file_is_put_in_as_what_it_is(tmp_path, monkeypatch, mode, encoding, name):
    monkeypatch.setenv("PDFUA_EMBED_FONTS", mode)
    if mode == "substitute":
        monkeypatch.setattr(fonts, "find_installed", lambda *a, **k: None)
    elif fonts.find_installed(name[1:]) is None:
        pytest.skip("not installed here")
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    f = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name(name))
    if encoding:
        f.Encoding = Name(encoding)
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=f))
    pg.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td (It's plain `text`) Tj ET")
    pdf.save(tmp_path / "a.pdf")
    if fonts.resolve_font_path(fonts.pick_liberation(name[1:])) is None and mode == "substitute":
        pytest.skip("no look-alike here")
    fonts.embed_fonts(tmp_path / "a.pdf", tmp_path / "b.pdf")
    with pikepdf.open(tmp_path / "b.pdf") as out:
        g = out.pages[0].Resources.Font.F1
        assert "/FontFile2" in g.FontDescriptor and g.Subtype == "/TrueType" and int(g.FontDescriptor.Flags) & 32
    said = []
    for p in ("a.pdf", "b.pdf"):
        with pdfpage.open_pdf(tmp_path / p) as d:
            said.append(d[0].text().strip())
    assert said[0] == said[1] and "plain" in said[1]
