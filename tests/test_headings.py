"""The review of all headings together: applied when it fits, ignored when it does not."""
import json

import pytest
from test_failures import LINES, make_pdf, model  # noqa: F401 - fixture

from pdfua import jobs, readback


def run(tmp_path, model, answer, pages=5):  # noqa: F811
    def reply(n):
        if n > pages:
            if isinstance(answer, Exception):
                raise answer
            return answer
        return json.dumps({"elements": [
            {"role": "H1" if n == 1 else "H2" if n % 2 else "H3", "text": LINES[0], "bbox": [100, 80, 900, 105]},
            {"role": "P", "text": LINES[1], "bbox": [100, 105, 900, 130]},
            {"role": "P", "text": LINES[2], "bbox": [100, 130, 900, 155]}]})
    model.reply = reply
    st = jobs.process(make_pdf(tmp_path / "a.pdf", pages=pages), tmp_path / "out")
    assert st["stage"] == "done"
    return st, [i["role"] for i in readback.walk(st["dest"]) if i["role"] in ("H1", "H2", "H3")]


def test_levels_become_consistent(tmp_path, model):  # noqa: F811
    st, got = run(tmp_path, model, json.dumps({"headings": [[1, 1], [2, 2], [3, 2], [4, 2], [5, 2]]}))
    assert got == ["H1", "H2", "H2", "H2", "H2"] and st["stats"]["headings_reviewed"]
    calls = model.calls
    jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    assert model.calls == calls  # the saved answer is used again


def test_a_heading_is_never_removed(tmp_path, model):  # noqa: F811
    _, got = run(tmp_path, model, json.dumps({"headings": [[1, 1], [2, 0], [3, 2], [4, 2], [5, 0]]}))
    assert len(got) == 5


@pytest.mark.parametrize("answer", ["sorry", '{"headings": [[1, 1], [2, 2]]}', '{"headings": [[1,1],[2,2],[3,9],[4,2],[5,2]]}',
                                    OSError("endpoint down")])
def test_an_unusable_answer_changes_nothing(tmp_path, model, answer):  # noqa: F811
    st, got = run(tmp_path, model, answer)
    assert len(got) == 5 and not st["stats"]["headings_reviewed"] and st["stats"]["headings_changed"] == 0


def test_short_documents_are_not_reviewed(tmp_path, model):  # noqa: F811
    run(tmp_path, model, "unused", pages=4)
    assert model.calls == 4


def test_a_paragraph_that_looks_like_the_headings_is_offered_and_can_become_one(tmp_path, monkeypatch):
    from pathlib import Path
    from pdfua import headings, run_vlm
    class Pg:
        def styled_words(self):
            return [("text", 10, False, 0, 0)] * 40
    pages = [[{"role": "H2", "text": f"Goal {k}"}, {"role": "P", "text": "Some text."}] for k in range(5)]
    pages[1][0] = {"role": "P", "text": "Goal one"}
    pages[2].append({"role": "P", "text": "Name:", "big": 1})
    monkeypatch.setattr(headings, "_style", lambda pg, e, sp: (14, True) if e["text"][:4] in ("Goal", "Name") else (10, False))
    seen = []
    def call(content, *a, **k):
        seen.append(content[0]["text"])
        if len(seen) == 1:
            return json.dumps({"headings": [[1, 2], [2, 2], [3, 2], [4, 2]]}), {}
        return json.dumps({"headings": [[1, 1], [2, 4], [3, 1], [4, 0], [5, 1], [6, 1]]}), {}
    monkeypatch.setattr(run_vlm, "call", call)
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"x")
    assert headings.review(pdf, tmp_path, pages, [Pg()] * 5) and ["CANDIDATE |" in x for x in seen] == [False, True]
    assert headings.apply(pdf, tmp_path, pages) == 1
    assert pages[1][0]["role"] == pages[0][0]["role"] == "H2" and pages[2][2]["role"] == "P"


def test_a_numbered_sibling_the_answer_left_out_gets_the_level_of_its_series():
    from pdfua import headings
    texts = ["I. SCOPE", "A. One", "1. First", "B. Two", "2. Stray", "C. Three", "II. MORE", "D. Four"]
    assert headings.series(texts, [2, 3, 4, 3, 0, 0, 2, 0]) == [2, 3, 4, 3, 0, 3, 2, 0]


def test_a_bold_sentence_is_no_heading_unless_headings_are_sentences(monkeypatch):
    from pdfua import headings, pdfpage
    names, said = ["Overview", "Hours", "Visitors", "Staff"], "The gallery is recorded by the first of March."
    size = {}

    class Page:
        def styled_words(self):
            return [("text" * 50, 11, False)]
    monkeypatch.setattr(pdfpage, "open_pdf", lambda f: [Page()])
    monkeypatch.setattr(headings, "_style", lambda page, e, spans: (size.get(e["text"], 11), True))
    H = lambda t: {"role": "H2", "text": t}  # noqa: E731
    pages = [[H(t) for t in names + [said, "3. The parties agree to meet every single month."]]]
    assert headings.sentences(pages, "x.pdf") == 1
    assert [e["role"] for e in pages[0]] == ["H2"] * 4 + ["P", "H2"]
    size[said] = 14  # printed larger than the text
    assert headings.sentences([[H(t) for t in names + [said]]], "x.pdf") == 0
    assert headings.sentences([[H(said), H("Members shall be paid for all hours worked."), H("Overview")]], "x.pdf") == 0


def test_a_heading_left_out_of_the_answer_stands_below_the_larger_ones():
    from pdfua import headings
    sizes = [24, 18, 14, 11, 18, 14, 11, None]
    assert headings.below_larger(sizes, [1, 2, 3, 0, 2, 3, 0, 0], [1, 2, 3, 2, 2, 3, 4, 2]) == [1, 2, 3, 4, 2, 3, 4, 2]
    assert headings.below_larger([24, 18, 18, 18], [1, 2, 2, 0], [1, 2, 2, 2]) == [1, 2, 2, 2]
