"""Boxes that are only drawn: a listener hears which of them are marked."""
import json

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import jobs, listen, run_vlm

ITEMS = ["The form is no longer used.", "The form was replaced.", "Other reason:"]
SAID = '{"1": "empty", "2": "marked", "3": "empty"}'


def form(path, scan, sign=""):
    """A page with a drawn box before each line, the second crossed. scan: the words are a picture too."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))))
    ops = [] if scan else ["BT /F1 18 Tf 72 700 Td (Withdrawal) Tj ET"]
    for i, t in enumerate(ITEMS):
        y = 640 - 40 * i
        ops.append(f"72 {y} 10 10 re S" + (f" 72 {y} m 82 {y + 10} l S 82 {y} m 72 {y + 10} l S" if i == 1 else ""))
        ops.append(f"95 {y} 200 9 re f" if scan else f"BT /F1 12 Tf 95 {y} Td ({sign}{t}) Tj ET")
    pg.Contents = pdf.make_stream("\n".join(ops).encode())
    pdf.save(path)
    return path


@pytest.fixture
def tagged(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def go(answers, scan=False, sign="", label=""):
        els = [{"role": "H1", "text": "Withdrawal", "bbox": [115, 95, 400, 120]}]
        els += [{"role": "LI", "label": label, "level": 1, "text": t, "bbox": [115, 178 + 50 * i, 600, 196 + 50 * i]} for i, t in enumerate(ITEMS)]
        left, asked = list(answers), []

        def call(content, max_tokens=0):
            q = " ".join(x.get("text", "") for x in content)
            if "which boxes are marked" not in q:
                return json.dumps({"elements": els}), {}
            asked.append(q)
            r = left.pop(0) if left else SAID
            if isinstance(r, Exception):
                raise r
            return r, {}
        monkeypatch.setattr(run_vlm, "call", call)
        st = jobs.process(form(tmp_path / "a.pdf", scan, sign), tmp_path / "out")
        assert st["stage"] == "done", st
        return [x.strip() for x in listen.listen(st["dest"])["lines"]], asked, st
    return go


@pytest.mark.parametrize("scan", [True, False])
def test_the_marked_box_is_heard(tagged, scan):
    heard, _, st = tagged([SAID, SAID], scan)
    at = heard.index("list, 3 items")
    assert heard[at + 1:at + 4] == [f"\u2610 {ITEMS[0]}", f"\u2612 {ITEMS[1]}", f"\u2610 {ITEMS[2]}"]
    assert any("marked" in n and ITEMS[1] in n for n in st["notes"])  # a person compares it


def test_answers_that_differ_say_nothing(tagged):
    other = '{"1": "marked", "2": "empty", "3": "empty"}'
    heard, asked, st = tagged([SAID, other, '{"1": "marked", "2": "marked", "3": "empty"}'])
    assert len(asked) == 3 and not any("\u2612" in x or "\u2610" in x for x in heard) and any(ITEMS[1] in x for x in heard)
    assert any("boxes" in n and "page 1" in n for n in st["notes"])


def test_bullets_stay_bullets(tagged):
    none = '{"1": "none", "2": "none", "3": "none"}'
    heard, _, st = tagged([none, none])
    assert not any("\u2612" in x or "\u2610" in x for x in heard) and not any("boxes" in n for n in st["notes"])


def test_a_sign_that_is_text_is_not_asked_about(tagged):
    _, asked, _ = tagged([], sign="\\267 ")
    assert asked == []


def test_numbered_items_are_not_asked_about(tagged):
    _, asked, _ = tagged([], label="1.")
    assert asked == []


def test_a_model_that_does_not_answer_costs_nothing_else(tagged):
    heard, _, st = tagged([OSError("down")] * 5)
    assert any(ITEMS[1] in x for x in heard) and any("boxes" in n for n in st["notes"])


@pytest.mark.parametrize("one", ["empty", "marked"])
def test_a_single_box_among_other_lines_is_not_believed(tagged, one):
    """A short line to sign on, or a round bullet, is easily taken for one."""
    said = json.dumps({"1": one, "2": "none", "3": "none"})
    heard, _, st = tagged([said, said])
    assert not any("\u2612" in x or "\u2610" in x for x in heard) and not any("boxes" in n for n in st["notes"])
