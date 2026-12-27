"""Tags that came with a file are replaced, but a description a person wrote for a picture is kept."""
import json

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name
from test_failures import model  # noqa: F401 - a fixture

from pdfua import jobs, listen

TEXT = "The garden opens in May and closes with the first frost."
READ = json.dumps({"elements": [
    {"role": "H1", "text": "The Garden", "bbox": [100, 60, 900, 90]}, {"role": "P", "text": TEXT, "bbox": [100, 90, 900, 115]},
    {"role": "Figure", "alt": "A green rectangle", "bbox": [118, 250, 440, 505]}]})


def garden(path, alt, bbox=True, other_place=False):
    """A tagged page: a title, a sentence and a picture with its description."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    im = pdf.make_stream(b"\x20\x90\x40" * 64 * 64, Type=Name.XObject, Subtype=Name.Image, Width=64, Height=64,
                         ColorSpace=Name.DeviceRGB, BitsPerComponent=8)
    pg.obj.Resources = Dictionary(XObject=Dictionary(Im=im), Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    pg.Contents = pdf.make_stream((f"/P <</MCID 0>> BDC BT /F1 12 Tf 72 730 Td (The Garden) Tj ET BT /F1 12 Tf 72 710 Td ({TEXT}) Tj ET EMC "
                                   "/Figure <</MCID 1>> BDC q 200 0 0 200 72 394 cm /Im Do Q EMC").encode())
    top = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document))
    p = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=0, Pg=pg.obj, P=top))
    f = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Figure, K=1, Pg=pg.obj, P=top, Alt=pikepdf.String(alt)))
    if bbox:
        f.A = Dictionary(O=Name.Layout, BBox=Array([400, 30, 560, 90] if other_place else [72, 394, 272, 594]))
    top.K = Array([p, f])
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=top))
    pdf.save(path)
    return path


def picture(st):
    return next(x for x in listen.listen(st["dest"])["lines"] if "picture" in x)


@pytest.mark.parametrize("bbox", [True, False])
def test_a_description_a_person_wrote_is_kept(tmp_path, model, bbox):  # noqa: F811
    model.reply = READ
    st = jobs.process(garden(tmp_path / "a.pdf", "Volunteers planting beans beside the east wall", bbox), tmp_path / "out")
    assert "Volunteers planting beans beside the east wall" in picture(st) and "green" not in picture(st)
    assert st["stats"]["descriptions_kept"] == 1


@pytest.mark.parametrize("alt", ["A close up of a logo\n\nDescription generated with high confidence", "Picture 3", "garden_final2.JPG", "Figure", " "])
def test_one_a_program_made_up_is_not(tmp_path, model, alt):  # noqa: F811
    model.reply = READ
    assert "A green rectangle" in picture(jobs.process(garden(tmp_path / "a.pdf", alt), tmp_path / "out"))


def test_one_that_finds_no_picture_is_reported(tmp_path, model):  # noqa: F811
    model.reply = READ
    st = jobs.process(garden(tmp_path / "a.pdf", "Map of the way to the garden", other_place=True), tmp_path / "out")
    assert "green" in picture(st) and any("Map of the way to the garden" in n for n in st["notes"])


def test_small_pictures_side_by_side_each_keep_their_own(tmp_path):
    """A model's box for an icon is a little off: each goes to the one it is nearest to, on both sides."""
    from types import SimpleNamespace

    from pdfua import ownalt
    from pdfua.pdfpage import Rect
    page = SimpleNamespace(rect=Rect(0, 0, 1000, 1000))
    figs = [{"role": "Figure", "alt": str(i), "bbox": [x, 118, x + 24, 142]} for i, x in enumerate((112, 162, 212, 700))]
    mine = [(Rect(x, 100, x + 24, 124), t) for x, t in ((100, "First aid station"), (150, "Water to drink"), (200, "Camp site here\x00"), (400, "Lost and found"))]
    old, ownalt.collect = ownalt.collect, lambda path, rects: {0: mine}
    try:
        kept, left = ownalt.keep("x", [figs], [page])
    finally:
        ownalt.collect = old
    assert [f["alt"] for f in figs] == ["First aid station", "Water to drink", "Camp site here\x00", "3"]
    assert (kept, left) == (3, [(1, "Lost and found")])
    assert ownalt.written("Camp site here\x00") == "Camp site here"


def test_a_wrong_picture_gets_no_description_and_one_without_a_place_is_known_by_its_words():
    from types import SimpleNamespace

    from pdfua import ownalt
    from pdfua.pdfpage import Rect
    page = SimpleNamespace(rect=Rect(0, 0, 1000, 1000))
    figs = [{"role": "Figure", "alt": "A blue drop with the words check the water", "bbox": [100, 300, 300, 500]},
            {"role": "Figure", "alt": "Icon of a rain cloud with lightning bolts representing weather", "bbox": [600, 100, 630, 130]},
            {"role": "Figure", "alt": "Icon of a stopwatch representing duration", "bbox": [600, 200, 630, 230]}]
    mine = [(Rect(180, 420, 400, 640), "Bear photographed from a car"), (None, "An icon of a cloud raining with lightning. Weather."),
            (None, "An icon of a signpost. Regulations.")]
    old, ownalt.collect = ownalt.collect, lambda path, rects: {0: mine}
    try:
        kept, left = ownalt.keep("x", [figs], [page])
    finally:
        ownalt.collect = old
    assert [f["alt"][:12] for f in figs] == ["A blue drop ", "An icon of a", "Icon of a st"] and kept == 1
    assert [t for _, t in left] == ["Bear photographed from a car", "An icon of a signpost. Regulations."]


def test_pictures_read_as_one_are_described_by_all_their_descriptions():
    from types import SimpleNamespace

    from pdfua import ownalt
    from pdfua.pdfpage import Rect
    page = SimpleNamespace(rect=Rect(0, 0, 1000, 1000))
    figs = [{"role": "Figure", "alt": "A grid of icons", "bbox": [100, 100, 500, 200]}]
    old, ownalt.collect = ownalt.collect, lambda path, rects: {0: [(Rect(110, 110, 190, 190), "Tent for the night."), (Rect(300, 110, 380, 190), "Water to drink")]}
    try:
        kept, left = ownalt.keep("x", [figs], [page])
    finally:
        ownalt.collect = old
    assert (figs[0]["alt"], kept, left) == ("Tent for the night. Water to drink", 2, [])


@pytest.mark.parametrize("answer,kept", [('{"fits": "no"}', False), ('{"fits": "yes"}', True), ("I cannot say", True), (OSError("gone"), True)])
def test_one_that_describes_something_else_is_replaced_and_reported(tmp_path, model, monkeypatch, answer, kept):  # noqa: F811
    from pdfua import run_vlm
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    asked = []

    def call(content, max_tokens=0):
        text = " ".join(c.get("text", "") for c in content)
        if '"fits"' not in text:
            return (READ if "bbox" in text and not asked else "nothing to say"), {}
        asked.append(text)
        if isinstance(answer, Exception):
            raise answer
        return answer, {}
    monkeypatch.setattr(run_vlm, "call", call)
    own = "Annual budget by department"
    st = jobs.process(garden(tmp_path / "a.pdf", own), tmp_path / "out")
    assert asked and own in asked[0]
    assert (own in picture(st)) is kept and ("A green rectangle" in picture(st)) is not kept
    assert any(own in n and "something else" in n for n in st["notes"]) is not kept
    assert st["stats"]["descriptions_kept"] == int(kept)


def test_no_question_is_asked_about_a_picture_without_a_description_of_its_own(tmp_path, model, monkeypatch):  # noqa: F811
    from pdfua import run_vlm
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    asked = []
    monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (asked.append(" ".join(c.get("text", "") for c in content)) or READ, {}))
    jobs.process(garden(tmp_path / "a.pdf", "Picture 3"), tmp_path / "out")
    assert asked and not any('"fits"' in t for t in asked)


@pytest.mark.parametrize("said,kept", [(["no", "no"], False), (["no", "partly"], True), (["partly"], True)])
def test_a_wrong_detail_does_not_cost_a_description_and_a_no_is_asked_twice(tmp_path, model, monkeypatch, said, kept):  # noqa: F811
    from pdfua import run_vlm
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    left, first = list(said), []

    def call(content, max_tokens=0):
        if '"fits"' in " ".join(c.get("text", "") for c in content):
            return json.dumps({"fits": left.pop(0)}), {}
        first.append(1)
        return (READ if len(first) == 1 else "nothing to say"), {}
    monkeypatch.setattr(run_vlm, "call", call)
    own = "A lawn with a red border"
    assert (own in picture(jobs.process(garden(tmp_path / "a.pdf", own), tmp_path / "out"))) is kept and not left
