"""Names and addresses printed inside the picture at the head of a letter are said with that picture."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, listen, run_vlm

SEAL = {"role": "Figure", "bbox": [100, 40, 900, 160], "alt": "Seal of the City of Fairview"}
WHO = "Pat Rivers\nDirector\n12 Harbor Road, Fairview\nwww.fairview.example"
BODY = "The library opens an hour earlier on weekdays from the first of March."
PRINTED = "Office of the City Clerk, second floor of the town hall"


@pytest.fixture
def letter(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    im = pdf.make_stream(bytes(range(256)) * 3, Type=Name.XObject, Subtype=Name.Image, Width=16, Height=16,
                         ColorSpace=Name.DeviceRGB, BitsPerComponent=8)
    pg.obj.Resources = Dictionary(XObject=Dictionary(Im0=im), Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    pg.Contents = pdf.make_stream(f"q 490 0 0 95 61 665 cm /Im0 Do Q BT /F1 11 Tf 72 640 Td ({PRINTED}) Tj ET BT /F1 11 Tf 72 560 Td ({BODY}) Tj ET".encode())
    pdf.save(tmp_path / "letter.pdf")

    def run(*els):
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": list(els)}), {}))
        st = jobs.process(tmp_path / "letter.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return st["problems"], listen.listen(tmp_path / "out" / "letter.pdf")["lines"][1:]  # (the first is the title)
    return run


def _head(text):
    return {"role": "Artifact", "kind": "header", "text": text}


P = {"role": "P", "bbox": [110, 280, 900, 300], "text": BODY}


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_the_words_in_the_picture_are_said_with_it(letter, order):
    head = [SEAL, _head(WHO)]
    problems, said = letter(*[head[i] for i in order], _head(PRINTED), P)
    assert problems == []
    assert sum("Pat Rivers Director 12 Harbor Road" in s and "Seal of the City" in s for s in said) == 1
    assert " ".join(said).count("second floor of the town hall") == 1


def test_without_a_picture_the_words_are_reported(letter):
    problems, _ = letter(_head(WHO), _head(PRINTED), P)
    assert any("pat rivers" in p for p in problems)


def test_names_on_both_sides_of_the_picture_are_said_with_it(letter):
    """A second block of names, read after a line that the page prints as text, belongs to the picture too."""
    other = "Sam Woods\nAssistant Director\n555 0142"
    problems, said = letter(_head(WHO), SEAL, _head(PRINTED), _head(other), P)
    assert problems == []
    assert any("Pat Rivers Director" in s and "Sam Woods Assistant Director 555 0142" in s for s in said)
