"""The second look points at numbered items; code applies it and refuses what the document disproves."""
import json

import pytest

from pdfua import proofread


@pytest.fixture(autouse=True)
def no_file(monkeypatch):
    class Doc(list):
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(proofread.pdfpage, "open_pdf", lambda p: Doc([type("Pg", (), {"text": lambda s: PRINTED})()] * 2))


PRINTED = "Garden Handbook Water Water in the morning. Tip Mulch keeps the soil wet. Then turn off the tap. Page 1 Page 1 of 9"


def doc():
    def page(n, *els):
        return [{"role": "Artifact", "kind": "header", "text": "Garden Handbook"}, *els, {"role": "Artifact", "text": f"Page {n}"}]
    p = {"role": "P"}
    def at(y, **e): return {**e, "bbox": [100, y, 800, y + 40]}
    return [page(1, {"role": "H1", "text": "Water"}, at(100, **p, text="Water in the morning."), {"role": "Artifact", "text": "Tip"},
                 at(600, **p, text="Mulch keeps the soil wet."), at(150, **p, text="Then turn off the tap."), {**p, "text": "Page 1 of 9"}),
            page(2, at(100, **p, text="Tools are kept in the shed."), at(800, **p, text="Page 2 of 9"), {"role": "Note", "text": "1 See page 3."})]


@pytest.fixture
def answered(tmp_path):
    def go(reply, page=1):
        pages = doc()
        items, silent = proofread._lists(pages[page - 1])
        got = proofread.parse(reply if isinstance(reply, str) else json.dumps(reply), len(items), len(silent))
        (tmp_path / "a_look.json").write_text(json.dumps({"pages": {str(page): {"key": proofread._key(pages[page - 1]), **got}}}))
        changed = proofread.apply(tmp_path / "a.pdf", tmp_path, pages)
        return [e["text"] for e in pages[page - 1] if e["role"] != "Artifact"], changed
    return go


def test_a_label_over_a_box_is_read_and_a_passage_goes_where_it_belongs(answered):
    text, changed = answered("The label is silent.\n" + json.dumps(
        {"say": [{"silent": "S2", "before": 3}], "move": [{"item": 4, "before": 3}], "hush": []}))
    assert text == ["Water", "Water in the morning.", "Tip", "Then turn off the tap.", "Mulch keeps the soil wet.", "Page 1 of 9"]
    assert [c[1] for c in changed] == ["say", "move"]


def test_what_runs_over_the_pages_stays_silent_and_only_that_is_hushed(answered):
    text, changed = answered({"say": [{"silent": "S1", "before": 1}, {"silent": "S3", "before": 1}], "move": [], "hush": [2, 5]})
    assert "Garden Handbook" not in text and "Page 1" not in text and "Page 1 of 9" not in text
    assert "Water in the morning." in text and len(changed) == 1


def test_a_footnote_stays_and_so_does_a_page_where_everything_is_to_move(answered):
    assert answered({"say": [], "move": [{"item": 3, "before": 1}], "hush": []}, page=2)[1] == []
    assert answered({"say": [], "move": [{"item": k, "before": 1} for k in (2, 3, 4, 5, 6)], "hush": []})[1] == []


def test_a_move_away_from_its_neighbours_is_refused(answered):
    assert answered({"say": [], "move": [{"item": 2, "before": 1}], "hush": []}, page=2)[1] == []


def test_the_description_of_a_logo_is_not_read_as_text(answered):
    global PRINTED
    old, PRINTED = PRINTED, "Water in the morning"
    try:
        assert answered({"say": [{"silent": "S2", "before": 3}], "move": [], "hush": []})[1] == []
    finally:
        PRINTED = old


def test_an_answer_for_another_reading_is_not_used(tmp_path):
    (tmp_path / "a_look.json").write_text(json.dumps({"pages": {"1": {"key": ["x"], "say": [], "move": [[1, 0]], "hush": []}}}))
    pages = doc()
    assert proofread.apply(tmp_path / "a.pdf", tmp_path, pages) == [] and pages == doc()


@pytest.mark.parametrize("reply", ["", "no change", '{"elements": []}', "[1, 2]", '{"say": '])
def test_an_unusable_reply_is_no_answer(reply):
    assert proofread.parse(reply, 5, 2) is None


def test_numbers_that_name_nothing_are_left_out():
    got = proofread.parse('{"say": [{"silent": "S9", "before": 1}], "move": [{"item": 2, "before": 0}, {"item": 3}, "x"], "hush": [0, 99]}', 5, 2)
    assert got == {"say": [], "move": [[1, None]], "hush": []}


def test_amounts_years_and_phone_numbers_are_no_page_numbers():
    for t in ("$1,250,000", "2026", "907-555-0142", "12/31/2026", "45%", "$12"):
        assert not proofread._page_number({"text": t}), t
    for t in ("7", "- 12 -", "Page 3", "Page 3 of 9", "3 / 9", "p. 4"):
        assert proofread._page_number({"text": t}), t


def test_the_answer_is_found_among_talk():
    got = proofread.parse('I see {a box}.\n```json\n{"move": [], "hush": [1],\n   "say": []}\n```\nNothing else to "say".', 5, 2)
    assert got == {"say": [], "move": [], "hush": [0]}


def test_a_model_that_stopped_answering_is_not_asked_for_every_page(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(proofread, "ask", lambda png, els: calls.append(1) or 1 / 0)
    (tmp_path / "a.pdf").write_bytes(b"x")
    page = type("Pg", (), {"png": lambda s, dpi: b""})()
    missed = proofread.look(tmp_path / "a.pdf", tmp_path, doc() * 20, [page] * 40, workers=1)
    assert len(calls) == 2 and len(missed) == 40


def test_a_heading_added_by_the_review_is_found_after_the_second_look_moved_it(tmp_path):
    from pdfua import headings
    (tmp_path / "a_headings.json").write_text(json.dumps({"texts": ["Water"], "levels": [1], "added": [[0, 1, "Tools", 2]]}))
    pages = [[{"role": "H1", "text": "Water"}, {"role": "P", "text": "New"}, {"role": "P", "text": "Tools"}]]
    assert headings.apply(tmp_path / "a.pdf", tmp_path, pages) == 1 and pages[0][2]["role"] == "H2"


def test_only_a_number_that_counts_with_the_pages_is_one(answered):
    pages = [[{"text": "3"}], [{"text": "4"}, {"text": "911"}, {"text": "12/31"}, {"text": "Page 9"}]]
    assert [proofread._own_number(e, 1, pages) for e in pages[1]] == [True, False, False, True]
    assert proofread._exact({"text": "Total due: $4,850"}) != proofread._exact({"text": "Total due: $1,200"})
    assert proofread._exact({"text": "Handbook, page 4 of 9"}) == proofread._exact({"text": "Handbook, page 5 of 9"})
