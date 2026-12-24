"""Pages that lie on their side or upside down are read, and open, the right way up."""
import io

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import pdfpage, tag

LINES = ["The lodge had not been told that the bold hiker left", "all the old tables and the black kettle by the hall",
         "While the children held the ladder the baker had tea", "and the doctor talked about health and the last flood"] * 5


def sheet(turn, rotate=0):
    """A page of text whose content is turned by `turn` against the clock, shown with /Rotate `rotate`."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792) if turn in (0, 180) else (792, 612))
    cm = {0: "1 0 0 1 0 0", 90: "0 1 -1 0 792 0", 180: "-1 0 0 -1 612 792", 270: "0 -1 1 0 0 612"}[turn]
    body = " ".join(f"BT /F1 14 Tf 72 {700 - 24 * k} Td ({t}) Tj ET" for k, t in enumerate(LINES))
    pg.obj.Contents = pdf.make_stream(f"q {cm} cm {body} Q".encode())
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(
        Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding))))
    if rotate:
        pg.obj.Rotate = rotate
    return pdf


def saved(pdf, path):
    pdf.save(path)
    return path


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_a_page_of_text_is_read_and_opens_upright(tmp_path, turn):
    src = saved(sheet(turn), tmp_path / "a.pdf")
    with pdfpage.open_pdf(src) as doc:
        page = doc[0]
        assert page.turn == turn and (page.rect.width, page.rect.height) == (612, 792)
        first = next(w for w in page.words() if w[4] == "lodge")
        assert abs(first[1] - 80) < 12 and first[0] < 140  # near the top left, as it is meant to be read
    with pikepdf.open(src) as pdf:
        assert tag.turn_upright(pdf, src) == ([1] if turn else [])
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == turn
        out = saved(pdf, tmp_path / "b.pdf")
    with pdfpage.open_pdf(out) as doc:
        assert doc[0].turn == 0  # once only


def test_a_page_already_shown_upright_is_left_alone(tmp_path):
    with pdfpage.open_pdf(saved(sheet(90, rotate=90), tmp_path / "a.pdf")) as doc:
        assert doc[0].turn == 0


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("askew", [0, 2])
def test_a_scan_is_turned_by_the_look_of_its_print(tmp_path, turn, askew):
    with pdfpage.open_pdf(saved(sheet(0), tmp_path / "a.pdf")) as doc:
        from PIL import Image
        im = Image.open(io.BytesIO(doc[0].png(dpi=100))).convert("L")
    im = im.rotate(askew, fillcolor=255).rotate(turn, expand=True)
    assert pdfpage._print_direction(im) == turn


def test_a_picture_without_print_is_left_alone():
    from PIL import Image
    assert pdfpage._print_direction(Image.linear_gradient("L").resize((600, 800))) == 0
    assert pdfpage._print_direction(Image.new("L", (600, 800), 255)) == 0


def test_a_reading_from_before_the_page_was_turned_is_not_used_again(tmp_path, monkeypatch):
    import json

    from pdfua import run_vlm
    src = saved(sheet(90), tmp_path / "a.pdf")
    reply = json.dumps({"elements": [{"role": "P", "bbox": [100, 80, 900, 700], "text": " ".join(LINES)}]})
    asked = []
    monkeypatch.setattr(run_vlm, "call", lambda content, *a, **k: (asked.append(1), (reply, {}))[1])
    monkeypatch.setattr(run_vlm, "left_out", lambda *a: [])
    (tmp_path / "a_p1.json").write_text(json.dumps({"source": run_vlm.file_id(src), "content": reply}))  # as 0.3.0 saved it
    run_vlm.run_doc(src, "v7", tmp_path, progress=lambda *a: None)
    assert len(asked) == 1 and json.loads((tmp_path / "a_p1.json").read_text())["turn"] == 90
    run_vlm.run_doc(src, "v7", tmp_path, progress=lambda *a: None)
    assert len(asked) == 1  # the new one is
