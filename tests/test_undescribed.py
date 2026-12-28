"""A picture the reading gave no description is asked about by itself: "Figure" tells a listener nothing."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name
from test_failures import model  # noqa: F401 - a fixture

from pdfua import jobs, listen, run_vlm

TEXT = "The office is open on weekdays from nine to five."


def heard(tmp_path, monkeypatch, model, answers, picture):  # noqa: F811
    """(what is said of the picture, questions asked, notes) when it was read as `picture`."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    im = pdf.make_stream(bytes([200, 30, 30]) * 16, Type=Name.XObject, Subtype=Name.Image, Width=4, Height=4, ColorSpace=Name.DeviceRGB, BitsPerComponent=8)
    pg.obj.Resources = Dictionary(XObject=Dictionary(I=im), Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    pg.Contents = pdf.make_stream(f"q 100 0 0 100 72 600 cm /I Do Q BT /F1 11 Tf 72 500 Td ({TEXT}) Tj ET".encode())
    pdf.save(tmp_path / "a.pdf", deterministic_id=True)
    model.reply = json.dumps({"elements": [{"role": "Figure", "bbox": [117, 116, 281, 243], **picture}, {"role": "P", "text": TEXT, "bbox": [117, 350, 900, 372]}]})
    left, asked, real = list(answers), [], run_vlm.call

    def call(content, *a, **k):
        q = " ".join(x.get("text", "") for x in content)
        if "has no description" not in q:
            return real(content, *a, **k)
        asked.append(q)
        got = left.pop(0)
        if isinstance(got, Exception):
            raise got
        return got, {}
    monkeypatch.setattr(run_vlm, "call", call)
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    said = [x.strip()[9:] for x in listen.listen(st["dest"])["lines"] if x.strip().startswith("picture")]
    return said, len(asked), st["notes"]


def reply(t):
    return json.dumps({"alt": t})


@pytest.mark.parametrize("picture", [{}, {"text": ""}, {"alt": "Figure"}, {"alt": "image"}])
def test_it_is_asked_about_and_described(tmp_path, monkeypatch, model, picture):  # noqa: F811
    assert heard(tmp_path, monkeypatch, model, [reply("A plain red square")], picture)[:2] == (["A plain red square"], 1)


def test_an_answer_that_says_nothing_is_asked_for_once_more(tmp_path, monkeypatch, model):  # noqa: F811
    assert heard(tmp_path, monkeypatch, model, ["sorry", reply("A plain red square")], {})[:2] == (["A plain red square"], 2)


def test_one_with_a_description_is_not_asked_about(tmp_path, monkeypatch, model):  # noqa: F811
    assert heard(tmp_path, monkeypatch, model, [], {"alt": "Red square on white"})[:2] == (["Red square on white"], 0)


def test_the_file_is_still_done_and_says_so_when_there_is_no_answer(tmp_path, monkeypatch, model):  # noqa: F811
    said, _, notes = heard(tmp_path, monkeypatch, model, [OSError("down")] * 3, {})
    assert said == ["Figure"] and any("no description" in n and "page 1" in n for n in notes)


def test_a_file_run_again_is_not_asked_again(tmp_path, monkeypatch, model):  # noqa: F811
    heard(tmp_path, monkeypatch, model, [reply("A plain red square")], {})
    asked = []
    monkeypatch.setattr(run_vlm, "call", lambda content, *a, **k: (asked.append(" ".join(x.get("text", "") for x in content)), ("{}", {}))[1])
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    assert any("A plain red square" in x for x in listen.listen(st["dest"])["lines"]) and not any("has no description" in q for q in asked)


@pytest.mark.parametrize("alt,want", [
    ("Logo of the Harbor Board featuring a blue anchor with colorful handprints and hearts.", "Logo of the Harbor Board"),
    ("Logo for Harbor Board of Mill Bay (HBMB), showing a dark blue anchor. A figure is part of it.", "Logo for Harbor Board of Mill Bay (HBMB)"),
    ("Harbor Board logo showing a blue anchor and the text 'Harbor Board'", "Harbor Board logo"),
    ("Seal of the State of Winter, Division of Boats, featuring a mountain and stars.", "Seal of the State of Winter, Division of Boats"),
    ("Handwritten signature of Ann Reed in blue ink.", "Handwritten signature of Ann Reed"),
    # whose it is stands only in the rest, or it is a picture of something else
    ("Logo featuring a blue anchor", "Logo featuring a blue anchor"),
    ("Logo of a bear showing its teeth", "Logo of a bear showing its teeth"),
    ("A wall with the Harbor Board logo showing a blue anchor", "A wall with the Harbor Board logo showing a blue anchor"),
    ("Photo of Ann Reed showing a blue anchor", "Photo of Ann Reed showing a blue anchor"),
    ("Logos of the Harbor Board and Mill Bay with a bridge between them", "Logos of the Harbor Board and Mill Bay with a bridge between them")])
def test_of_a_logo_or_seal_only_whose_it_is_is_said(tmp_path, monkeypatch, model, alt, want):  # noqa: F811
    assert heard(tmp_path, monkeypatch, model, [], {"alt": alt})[0] == [want]
