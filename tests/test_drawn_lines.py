"""Lines of a paragraph that are drawn as shapes, not written as text, are read in their place."""
import json

import pikepdf
from pikepdf import Dictionary, Name

from pdfua import jobs, listen, run_vlm

LINES = ["The visiting office is open on weekdays from nine", "and every visitor signs the large book at the door",
         "before going upstairs to the waiting room where", "an officer calls the names in order of arrival."]


def _tag(tmp_path, monkeypatch, drawn, says=None, below=()):
    """drawn: numbers of the lines that are shapes."""
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    ops = []
    for i, t in enumerate(LINES):
        y = 700 - 15 * i
        ops.append("\n".join(f"{72 + 5.6 * k:.1f} {y} 3.5 7 re f" for k, c in enumerate(t) if c != " ") if i in drawn
                   else f"BT /F1 12 Tf 72 {y} Td ({t}) Tj ET")
    ops += [f"BT /F1 12 Tf 72 {640 - 15 * i} Td ({t}) Tj ET" for i, t in enumerate(below)]
    pg.Contents = pdf.make_stream("\n".join(ops).encode())
    pdf.save(tmp_path / "in.pdf")
    els = [{"role": "P", "bbox": [110, 100, 660, 178], "text": says or " ".join(LINES)}]
    els += [{"role": "P", "bbox": [110, 182, 660, 210], "text": " ".join(below)}] if below else []
    monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": els}), {}))
    st = jobs.process(tmp_path / "in.pdf", tmp_path / "out")
    assert st["stage"] == "done", st["error"]
    return st["problems"], " ".join(listen.listen(tmp_path / "out" / "in.pdf")["lines"][1:])


def test_a_drawn_line_in_the_middle(tmp_path, monkeypatch):
    problems, said = _tag(tmp_path, monkeypatch, {1})
    assert problems == [] and " ".join(LINES) in said


def test_drawn_lines_at_the_end_and_the_start(tmp_path, monkeypatch):
    for drawn in ({0}, {3}, {1, 2}, {0, 2}):
        problems, said = _tag(tmp_path, monkeypatch, drawn)
        assert problems == [] and " ".join(LINES) in said, drawn


def test_words_the_model_made_up_are_not_put_in(tmp_path, monkeypatch):
    problems, said = _tag(tmp_path, monkeypatch, set(), " ".join(LINES) + " and then everybody goes home happily")
    assert problems == [] and "happily" not in said


def test_words_misread_beside_a_drawing_are_not_said_twice(tmp_path, monkeypatch):
    """The page has other words there (the model read them wrong), and a rule under them."""
    orig = LINES[1]
    monkeypatch.setitem(globals(), "LINES", [LINES[0], orig + ") Tj ET 72 681 300 3 re f BT /F1 1 Tf 72 681 Td (", *LINES[2:]])
    wrong = " ".join([LINES[0], "und effrey wisitar sings tho lorge bock ut tha dour", *LINES[2:]])
    _, said = _tag(tmp_path, monkeypatch, set(), wrong)
    assert orig in said and "wisitar" not in said


def test_a_drawn_line_whose_words_the_next_paragraph_has_too(tmp_path, monkeypatch):
    below = ["The library is near the waiting room and the officer", "who calls the names also stamps every book there."]
    problems, said = _tag(tmp_path, monkeypatch, {2, 3}, below=below)
    assert problems == [] and " ".join(LINES) + " " + " ".join(below) in said, said
