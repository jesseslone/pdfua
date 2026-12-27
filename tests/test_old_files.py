"""What files from the early 2000s bring with them: metadata in the first XMP form, Wingdings 2 boxes."""
import io
import json
import re

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import jobs, listen, readback, repair, run_vlm

OLD_XMP = b"""<?xpacket begin='' id='W5M0MpCehiHzreSzNTczkc9d'?><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>
<rdf:Description about='' xmlns:pdf='http://ns.adobe.com/pdf/1.3/' pdf:Producer='Acrobat Distiller 5.0 (Windows)'/>
<rdf:Description about='' xmlns:xap='http://ns.adobe.com/xap/1.0/' xap:CreateDate='2005-09-22T19:34:46Z'/></rdf:RDF><?xpacket end='r'?>"""


@pytest.fixture
def process(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def go(pdf, *els):
        pdf.save(tmp_path / "old.pdf")
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": list(els)}), {}))
        st = jobs.process(tmp_path / "old.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return tmp_path / "out" / "old.pdf"
    return go


def _page(content, **fonts):
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica),
                                                  **{k: pdf.make_indirect(v(pdf)) for k, v in fonts.items()}))
    pg.Contents = pdf.make_stream(content)
    return pdf


def _one_about(path):
    """RDF allows each Description one `about`, and with its prefix; a strict reader drops the rest."""
    with pikepdf.open(path) as pdf:
        xmp = pdf.Root.Metadata.read_bytes().decode()
    tags = re.findall(r"<rdf:Description\b[^>]*>", xmp)
    assert tags and "pdfuaid:part" in xmp and "dc:title" in xmp and "2005-09-22" in xmp
    return all(len(re.findall(r"\babout=", t)) == 1 and "rdf:about=" in t for t in tags)


def test_old_metadata_can_be_read_after_tagging_and_after_repair(process, tmp_path):
    pdf = _page(b"BT /F1 12 Tf 72 717 Td (Housing of visitors) Tj ET")
    pdf.Root.Metadata = pdf.make_stream(OLD_XMP, Type=Name.Metadata, Subtype=Name.XML)
    out = process(pdf, {"role": "H1", "text": "Housing of visitors", "bbox": [110, 75, 600, 105]})
    assert _one_about(out)
    with pikepdf.open(out, allow_overwriting_input=True) as p:
        p.Root.Metadata = p.make_stream(OLD_XMP, Type=Name.Metadata, Subtype=Name.XML)
        p.save(out)
    repair.repair(out, tmp_path / "again.pdf", vlm=False)
    assert _one_about(tmp_path / "again.pdf")


def _wingdings2(pdf):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.ttLib.tables._g_l_y_f import Glyph
    names = [".notdef", "box1", "boxcheck"]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({0xF0A3: "box1", 0xF052: "boxcheck"})
    del fb.font["cmap"].tables[1:]
    fb.font["cmap"].tables[0].platformID, fb.font["cmap"].tables[0].platEncID = 3, 0  # a symbol font
    fb.setupGlyf({g: Glyph() for g in names})
    fb.setupHorizontalMetrics({g: (800, 0) for g in names})
    fb.setupHorizontalHeader()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/ABCDEF+Wingdings2"), FirstChar=82, LastChar=163,
                      Widths=Array([800] * 82), FontDescriptor=pdf.make_indirect(Dictionary(
                          Type=Name.FontDescriptor, FontName=Name("/ABCDEF+Wingdings2"), Flags=4, FontBBox=Array([0, 0, 800, 800]),
                          ItalicAngle=0, Ascent=800, Descent=0, CapHeight=800, StemV=80, FontFile2=pdf.make_stream(buf.getvalue()))))


def test_boxes_of_wingdings_2_are_read_as_boxes(process):
    pdf = _page(b"BT /F2 12 Tf 72 717 Td <A3> Tj /F1 12 Tf 16 0 Td (Right thumb) Tj ET BT /F2 12 Tf 72 690 Td <52> Tj /F1 12 Tf 16 0 Td (Left thumb) Tj ET",
                F2=_wingdings2)
    out = process(pdf, {"role": "P", "text": "\u2610 Right thumb", "bbox": [110, 75, 600, 100]}, {"role": "P", "text": "\u2611 Left thumb", "bbox": [110, 110, 600, 135]})
    said = " ".join(i["text"] or "" for i in readback.walk(out))
    assert "\u2610" in said and "\u2611" in said


def _says_nothing(two_bytes):
    """The same font as word processors embed it: a table is there, and gives each mark a private code no reader knows."""
    def make(pdf):
        font = _wingdings2(pdf)
        codes = b"<0001> <F0A3>\n<0002> <F052>\n" if two_bytes else b"<A3> <F0A3>\n<52> <F052>\n"
        table = pdf.make_stream(b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n1 begincodespacerange\n"
                                + (b"<0000> <FFFF>" if two_bytes else b"<00> <FF>") + b"\nendcodespacerange\n2 beginbfchar\n" + codes
                                + b"endbfchar\nendcmap end end")
        if not two_bytes:
            font.ToUnicode = table
            return font
        kid = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=font.BaseFont, DW=800, CIDToGIDMap=Name.Identity,
                                           CIDSystemInfo=Dictionary(Registry=b"Adobe", Ordering=b"Identity", Supplement=0), FontDescriptor=font.FontDescriptor))
        return Dictionary(Type=Name.Font, Subtype=Name.Type0, BaseFont=font.BaseFont, Encoding=Name("/Identity-H"), DescendantFonts=Array([kid]), ToUnicode=table)
    return make


@pytest.mark.parametrize("two_bytes", [True, False])
def test_boxes_with_a_private_code_are_read_as_boxes(process, two_bytes):
    a, b = (b"0001", b"0002") if two_bytes else (b"A3", b"52")
    pdf = _page(b"BT /F2 12 Tf 72 717 Td <" + a + b"> Tj /F1 12 Tf 16 0 Td (Right thumb) Tj ET BT /F2 12 Tf 72 690 Td <" + b + b"> Tj /F1 12 Tf 16 0 Td (Left thumb) Tj ET",
                F2=_says_nothing(two_bytes))
    out = process(pdf, {"role": "LI", "label": "\u2610", "text": "Right thumb", "bbox": [110, 75, 600, 100]},
                  {"role": "LI", "label": "\u2611", "text": "Left thumb", "bbox": [110, 110, 600, 135]})
    said = "\n".join(listen.listen(out)["lines"])
    assert "\u2610 Right thumb" in said and "\u2611 Left thumb" in said and "\uf0a3" not in said


def test_a_line_that_opens_with_a_long_blank_is_read(process):
    pdf = _page(b"BT /F1 12 Tf 72 717 Td (Send my deposit to this place:) Tj ET "
                b"BT /F1 12 Tf 72 600 Td [(__________________ or, m) 3 (y home address on file.)] TJ ET")
    out = process(pdf, {"role": "P", "text": "Send my deposit to this place:", "bbox": [110, 75, 600, 100]},
                  {"role": "P", "text": "or, my home address on file.", "bbox": [330, 228, 700, 245]})
    said = " ".join(" ".join(i["text"] or "" for i in readback.walk(out)).split())
    assert "my home address on file." in said
