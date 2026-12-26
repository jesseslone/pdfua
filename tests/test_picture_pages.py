"""Pages that are only a chart, and the spaces of empty lines, are not text left out."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, run_vlm

ALT = "Pie chart of time on parole: 0 to 6 months 31 percent, 7 to 12 months 39 percent."


@pytest.fixture
def scanned(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    im = pdf.make_stream(bytes(range(256)) * 3, Type=Name.XObject, Subtype=Name.Image, Width=16, Height=16,
                         ColorSpace=Name.DeviceRGB, BitsPerComponent=8)
    pg.obj.Resources = Dictionary(XObject=Dictionary(Im0=im))
    pg.Contents = pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q")
    pdf.save(tmp_path / "scan.pdf")

    def run(*els):
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": list(els)}), {}))
        st = jobs.process(tmp_path / "scan.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return st, jobs.coverage(st["stats"])
    return run


CHART = {"role": "Figure", "bbox": [130, 105, 890, 670], "alt": ALT}


@pytest.mark.parametrize("more", [[], [{"role": "Artifact", "kind": "page_number", "bbox": [868, 935, 890, 948], "text": "26"}]])
def test_a_scanned_chart_is_complete(scanned, more):
    st, cov = scanned(CHART, *more)
    assert cov == 1.0 and st["problems"] == []
    assert any("nothing but pictures on page 1" in n for n in st["notes"])


def test_a_picture_without_a_description_is_not(scanned):
    page = {"role": "Artifact", "kind": "page_number", "bbox": [868, 935, 890, 948], "text": "26"}
    assert scanned({**CHART, "alt": ""}, page)[1] == 0.0


def test_silenced_text_beside_the_chart_still_counts(scanned):
    st, cov = scanned(CHART, {"role": "Artifact", "kind": "other", "bbox": [130, 700, 890, 740], "text": "Earned credits took effect in January of that year."})
    assert cov == 0.0 and st["problems"]


def _word_page(tmp_path, code, table):
    """Empty lines, stored before the one line of text and far from it, as Word does around charts."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    wide = Dictionary(Type=Name.Font, Subtype=Name.Type0, BaseFont=Name.Blank, Encoding=Name("/Identity-H"),
                      DescendantFonts=pikepdf.Array([Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=Name.Blank, DW=500,
                                                                CIDSystemInfo=Dictionary(Registry=b"Adobe", Ordering=b"Identity", Supplement=0))]))
    if table:
        wide.ToUnicode = pdf.make_stream(table)
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica), F2=wide))
    font, text = ("/F1", "( )") if code is None else ("/F2", f"<{code}>")
    pg.Contents = pdf.make_stream(("".join(
        f"BT {font} 11 Tf 300 {500 - 40 * i} Td {text} Tj ET\n" for i in range(5))
        + "BT /F1 12 Tf 72 717 Td (Releases fell in the last year.) Tj ET\n").encode())
    pdf.save(tmp_path / "word.pdf")


SPACE = b"/CIDInit /ProcSet findresource begin\nbegincmap\n1 beginbfchar\n<0003> <0020>\nendbfchar\nendcmap"


@pytest.mark.parametrize("code, table, whole", [
    (None, None, True),       # spaces in an ordinary font
    ("00030003", SPACE, True),  # and in a composite one
    ("00030003", SPACE.replace(b"\n", b" "), True),  # its table written on one line
    ("00030003", b"begincmap 1 beginbfrange <0002> <0004> [<0041> <0020> <0042>] endbfrange endcmap", True),  # or as a list
    ("0024", SPACE, False),   # a letter the font does not explain is text nobody could read
    ("0024", None, False)])
def test_empty_lines_are_not_text_left_out(tmp_path, monkeypatch, code, table, whole):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    _word_page(tmp_path, code, table)
    page = {"elements": [{"role": "P", "text": "Releases fell in the last year.", "bbox": [110, 75, 600, 105]}]}
    monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps(page), {}))
    st = jobs.process(tmp_path / "word.pdf", tmp_path / "out")
    assert st["stage"] == "done", st["error"]
    assert (jobs.coverage(st["stats"]) == 1.0) is whole


def test_every_chart_on_a_scan_has_its_part_of_the_page(scanned, tmp_path):
    second = {"role": "Figure", "bbox": [130, 700, 890, 900], "alt": "Bar chart of releases by year."}
    st, cov = scanned(CHART, second)
    assert cov == 1.0 and st["stats"]["figures_with_image"] == 2
    with pikepdf.open(tmp_path / "out" / "scan.pdf") as pdf:
        figs = [o for o in pdf.objects if isinstance(o, Dictionary) and o.get("/S") == Name.Figure]
        assert len(figs) == 2 and all(len(f.K) for f in figs)
        ops = [str(op) for _, op in pikepdf.parse_content_stream(pdf.pages[0])]
        assert ops.count("Do") == 3 and ops.count("W") == 2
