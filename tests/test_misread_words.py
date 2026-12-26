"""Words the model reads otherwise than the page's own text says are no loss when that text is heard."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, listen, run_vlm

LINES = ["Tailuni qanercetagvigmun cuiklligmi yuvrikatru pillri", "qanercetarumalriim wall ciuklligmi nangreskan manuani",
         "waten yuvgiskumayugngat pinerllugcimalriit apcugngat"]
READ = ["Tailuni qanercetagvigmun cuikligmi yuvrikatru pilri", "qanercetarumarlim wall ciukligmi nangreksan manuani",
        "waten yuvgiskumayungnat pinerllugcimalriit apcungnat"]


@pytest.fixture
def tag(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def go(says, extra=""):
        """The three lines as one paragraph the model reads as `says`; extra: drawn in the same paragraph's box."""
        pdf = pikepdf.new()
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        pg.Contents = pdf.make_stream(("".join(f"BT /F1 12 Tf 72 {700 - 16 * i} Td ({t}) Tj ET\n" for i, t in enumerate(LINES)) + extra).encode())
        pdf.save(tmp_path / "in.pdf")
        els = [{"role": "P", "bbox": [110, 98, 900, 180], "text": says}]
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": els}), {}))
        st = jobs.process(tmp_path / "in.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return st["problems"], " ".join(listen.listen(tmp_path / "out" / "in.pdf")["lines"][1:])
    return go


def test_words_spelled_wrong_by_the_model_are_no_loss(tag):
    problems, said = tag(" ".join(READ))
    assert problems == [] and all(t in said for t in LINES)


INVENTED = " and every other visitor should wait outside until called"


def test_an_ending_the_model_made_up_is_no_loss(tag):
    assert tag(" ".join(LINES) + INVENTED)[0] == []


def test_words_drawn_without_letters_are_read(tag):
    """The same reading, but something is drawn there that is not text: the words are in it."""
    shapes = "".join(f"{72 + 9 * i} 650 5 9 re f\n" for i in range(40))
    problems, said = tag(" ".join(LINES) + INVENTED, shapes)
    assert problems == [] and " ".join(LINES) + INVENTED in said
