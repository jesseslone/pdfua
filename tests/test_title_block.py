"""A title set over several centred lines is one heading."""
import pytest
from test_alike import page_of
from test_failures import model  # noqa: F401 - a fixture

SAID = "Motion to approve with no changes, moved and seconded by those who were there."


def titles(tmp_path, model, lines, name):  # noqa: F811
    """Titles heard of a page opening with [(x, size, text, role)]."""
    drawn, els, y = [], [], 740
    for x, size, text, role in lines + [(72, 12, "Call to Order", "H2"), (72, 11, SAID, "P")]:
        drawn.append((x, y, size, text))
        wide = {18: 9, 14: 7}.get(size, 5.4) * len(text)
        els.append({"role": role, "text": text, "bbox": [x / .612, (792 - y - size) / .792, (x + wide) / .612, (795 - y) / .792]})
        y -= size + 8
    return [x[17:] for x in page_of(tmp_path, model, [drawn], [els], name) if x.startswith("heading level 1")]


@pytest.mark.parametrize("name", ["Meeting Minutes", "River Institute Governing Body"])
def test_lines_centred_together_in_one_print_are_one_title(tmp_path, model, name):  # noqa: F811
    lines = [(184.0, 18, "River Institute Governing Body", "H1"), (243.5, 18, "March 12, 2024", "P"), (240.0, 18, "Meeting Minutes", "P")]
    assert titles(tmp_path, model, lines, name) == ["River Institute Governing Body March 12, 2024 Meeting Minutes"]


def test_a_first_page_mostly_in_the_print_of_the_title(tmp_path, model):  # noqa: F811
    """What the print of the text is shows in the whole document, not on its first page."""
    block = [(211.1, "River Institute Governing Body"), (254.6, "Meeting Minutes")]
    first = [(x, 740 - 20 * k, 14, t) for k, (x, t) in enumerate(block)] + [(72, 640 - 40 * k, 14, SAID) for k in range(4)]
    second = [(72, 740 - 16 * k, 11, SAID) for k in range(30)]
    els = [[{"role": r, "text": t, "bbox": [x / .612, (778 - y) / .792, 900, (795 - y) / .792]} for (x, y, _, t), r in zip(first, ["H1"] + ["P"] * 9)],
           [{"role": "P", "text": " ".join([SAID] * 30), "bbox": [115, 40, 900, 680]}]]
    heard = page_of(tmp_path, model, [first, second], els, "River Institute Governing Body")
    assert "heading level 1: River Institute Governing Body Meeting Minutes" in heard


def test_centred_lines_of_one_width_are_too(tmp_path, model):  # noqa: F811
    lines = [(243.5, 18, "March 12, 2024", "P"), (240.0, 18, "Meeting Minutes", "H1")]
    lines[0] = (238.8, 18, "March 12, 20245", "P")  # as wide, but for a point
    assert titles(tmp_path, model, lines, "Meeting Minutes") == ["March 12, 20245 Meeting Minutes"]


@pytest.mark.parametrize("other", [(171, 11, "River Institute Governing Body", "P"), (72, 18, "River Institute", "P")])
def test_other_print_or_another_place_is_not_the_title(tmp_path, model, other):  # noqa: F811
    assert titles(tmp_path, model, [other, (240.0, 18, "Meeting Minutes", "H1")], "Meeting Minutes") == ["Meeting Minutes"]
