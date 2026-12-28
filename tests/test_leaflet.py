"""A folded leaflet is read from its front cover, then panel by panel."""
import json
import re

import pikepdf
import pytest
from pikepdf import Dictionary, Name
from test_failures import model  # noqa: F401 - a fixture

from pdfua import jobs, listen, run_vlm

SAY = ["Bring a card with a picture.", "Leave your bag in the car.", "Ring the bell at the gate."]
#        role, x, y from the top, width, text
LEFT = [("H2", 30, 60, 200, "Contacts"), ("P", 30, 90, 200, SAY[0]), ("H2", 30, 300, 200, "What to Expect"), ("P", 30, 330, 200, SAY[1])]
MIDDLE = [("H2", 290, 60, 200, "How Do I Visit?"), ("P", 290, 90, 200, SAY[2]), ("P", 290, 300, 200, "Visits are on Sunday.")]
COVER = [("H1", 560, 200, 200, "River House"), ("P", 560, 240, 200, "12 Mill Road")]
OUTSIDE = LEFT[:2] + MIDDLE + LEFT[2:] + COVER  # as a reading lists them: to and fro, the cover last
BANNER = [("P", 290, 30, 470, "We help people find their way back home and stay there."), ("H2", 30, 30, 200, "Our Mission")]
INSIDE = BANNER[::-1] + [("H2", 30, 100, 200, "History"), ("H2", 290, 100, 200, "Partners"), ("P", 290, 130, 200, "The school works with us."),
                         ("P", 30, 130, 200, "The house was built in 1960."), ("H2", 560, 100, 200, "Safety"), ("P", 560, 130, 200, "Everyone is safe here.")]


def heard(tmp_path, monkeypatch, model, answers, pages=(OUTSIDE, INSIDE), size=(792, 612), more=(), kinds=()):  # noqa: F811
    """(what is heard, line by line; the questions asked; notes). answers: the part taken first, by its opening words, each time."""
    pdf = pikepdf.new()
    for els in pages:
        pg = pdf.add_blank_page(page_size=size)
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        pg.Contents = pdf.make_stream("\n".join(f"BT /F1 {18 if r == 'H1' else 13 if r == 'H2' else 11} Tf {x} {size[1] - y} Td ({t}) Tj ET" for r, x, y, w, t in els).encode())
    pdf.save(tmp_path / "a.pdf")
    model.reply = lambda n: json.dumps({"elements": [{"role": r, "text": t, "bbox": [1000 * x / size[0], 1000 * (y - 14) / size[1], 1000 * (x + w) / size[0], 1000 * (y + 4) / size[1]]}
                                                     for r, x, y, w, t in pages[n - 1]] + list(more if n == 1 else ())})
    left, asked, real, what = list(answers), [], run_vlm.call, list(kinds)

    def call(content, *a, **k):
        q = " ".join(x.get("text", "") for x in content)
        if "front cover" not in q:
            return real(content, *a, **k)
        if "say what it is" in q:
            return json.dumps(dict(enumerate(what.pop(0).split(), 1)) if what else {}), {}
        asked.append(q)
        got = left.pop(0)
        if isinstance(got, Exception):
            raise got
        names = dict((t, n) for n, t in re.findall(r"(?m)^- (\w+): begins with (.*)$", q))
        first = [n for t, n in names.items() if got and t.startswith(got)]
        return json.dumps({"order": first + [n for n in names.values() if n not in first]} if got else {"order": []}), {}
    monkeypatch.setattr(run_vlm, "call", call)
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    said = [x.strip().split(": ", 1)[-1] for x in listen.listen(st["dest"])["lines"]]
    known = [t for els in pages for *_, t in els]
    return [t for t in said if t in known], asked, st["notes"]


def words(*parts):
    return [t for els in parts for *_, t in els]


def test_the_cover_is_read_first_then_each_panel_to_its_end(tmp_path, monkeypatch, model):  # noqa: F811
    got, asked, _ = heard(tmp_path, monkeypatch, model, ["River House"] * 3 + [None] * 5)
    assert got[:len(OUTSIDE)] == words(COVER, LEFT, MIDDLE)
    # inside, what runs across the top is first, and then too each panel
    assert got[len(OUTSIDE):] == ["Our Mission", BANNER[0][4], "History", "The house was built in 1960.", "Partners", "The school works with us.", "Safety", "Everyone is safe here."]


@pytest.mark.parametrize("answers", [[None] * 10, ["River House", "Contacts", "River House", "How Do I Visit?", "Contacts"] + [None] * 5, [OSError("down")]])
def test_the_order_stays_unless_most_answers_begin_with_the_cover(tmp_path, monkeypatch, model, answers):  # noqa: F811
    got, _, notes = heard(tmp_path, monkeypatch, model, answers)
    assert got == words(OUTSIDE, INSIDE)
    assert any("folded" in n for n in notes) == isinstance(answers[0], OSError)


def test_the_cover_can_lie_in_the_middle(tmp_path, monkeypatch, model):  # noqa: F811
    at = lambda els, dx: [(r, x + dx, *rest) for r, x, *rest in els]  # noqa: E731
    left, cover, right = LEFT, at(COVER, -270), at(MIDDLE, 270)
    got, _, _ = heard(tmp_path, monkeypatch, model, ["River House"] * 3, (left[:2] + right + left[2:] + cover,))
    assert got == words(cover, left, right)


def test_a_part_full_of_text_is_no_cover(tmp_path, monkeypatch, model):  # noqa: F811
    full = MIDDLE + [("P", 290, 340 + 20 * k, 200, f"Line {k} of the rules for a visit.") for k in range(8)]
    page = LEFT[:2] + full + LEFT[2:] + COVER
    got, _, _ = heard(tmp_path, monkeypatch, model, ["How Do I Visit?"] * 5, (page,))
    assert got == words(page)


@pytest.mark.parametrize("pages,size", [((OUTSIDE,), (792, 900)), ((OUTSIDE[:3] + [("P", 30, 200, 700, "A line across the middle of the sheet belongs to no panel.")] + OUTSIDE[3:],), (792, 612))])
def test_an_upright_page_or_one_without_panels_is_not_asked_about(tmp_path, monkeypatch, model, pages, size):  # noqa: F811
    got, asked, _ = heard(tmp_path, monkeypatch, model, [], pages, size)
    assert not asked and got == words(*pages)


def test_the_question_does_not_give_the_order_away(tmp_path, monkeypatch, model):  # noqa: F811
    """The parts have names that are no numbers, listed in another order each time."""
    _, asked, _ = heard(tmp_path, monkeypatch, model, ["River House", "Contacts", "River House", "Contacts", "River House"] + [None] * 5)
    parts = [re.findall(r"(?m)^- (\w+): begins with (\w+)", q) for q in asked[:5]]
    assert len({tuple(t for _, t in p) for p in parts}) > 1 and len({tuple(sorted(p)) for p in parts}) > 1
    assert not any(re.search(r"\d|left|right|first|second|third", n) for p in parts for n, _ in p)


def test_a_cover_whose_words_are_changed_later_is_still_first(tmp_path, monkeypatch, model):  # noqa: F811
    """What the logo looks like is cut from its description after the panels were named by their first words."""
    logo = {"role": "Figure", "alt": "Logo of the River House featuring a blue boat", "bbox": [710, 100, 900, 250]}
    got, asked, _ = heard(tmp_path, monkeypatch, model, ["Logo of the River House"] * 3 + [None] * 5, more=[logo])
    assert asked and got[:len(OUTSIDE)] == words(COVER, LEFT, MIDDLE)


A, B, C = "Contacts", "How Do I Visit?", "River House"


@pytest.mark.parametrize("answers,kinds,first", [
    ([A, C, A, C, A], ["text contact cover"] * 2, True),
    ([A, A, C, A], ["text contact cover"] * 2, True),
    ([A, C, A, C, A], ["text contact cover", "text contact notice"], False),
    ([A, C, A, C, A], ["text cover text"] * 2, False),  # another part than the one taken first
    ([A, C, A, C, A], ["cover text cover"] * 2, False),
    ([A, A, A], ["text contact cover"] * 2, False)])  # no answer began with it
def test_when_the_answers_differ_the_model_says_what_each_part_is(tmp_path, monkeypatch, model, answers, kinds, first):  # noqa: F811
    got, _, _ = heard(tmp_path, monkeypatch, model, answers + [None] * 5, (OUTSIDE,), kinds=kinds)
    assert got == (words(COVER, LEFT, MIDDLE) if first else words(OUTSIDE))
