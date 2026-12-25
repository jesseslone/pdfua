"""A piece beside a displayed formula goes to the passage it is printed in."""
from pdfua import tag
from pdfua.pdfpage import Rect


class Page:
    rect = Rect(0, 0, 1000, 1000)


def els(drift=0):
    at = lambda a, b: [100, a + drift, 900, b + drift]
    return [{"role": "P", "bbox": at(100, 115), "text": "The sum is given by"}, {"role": "Formula", "bbox": at(130, 170), "text": "S"},
            {"role": "P", "bbox": at(185, 200), "text": "where a is positive"}]


def piece(i, m, x, y, n, maths):  # element, mark, place, mathematics, letters
    return (i, m, x, y, None, None, maths, n, False, 10, 0)


def marks(first=0):
    return [piece(first, 0, 100, 108, 18, False), piece(2, 1, 100, 193, 15, False),
            piece(2, 2, 300, 150, 1, True),    # printed in the formula, given to the sentence below it
            piece(1, 3, 180, 193, 1, True),    # printed in the sentence, given to the formula
            piece(1, 4, 250, 150, 2, True), piece(0, 5, 300, 108, 1, True),
            piece(2, 6, 300, 175, 2, True)]    # a limit just under the formula


def test_pieces_go_where_they_are_printed():
    got = marks()
    assert tag.formula_places(els(), got, Page()) == 3
    assert [m[0] for m in got] == [0, 2, 1, 2, 1, 0, 1]


def test_places_that_drift_are_set_right_by_the_running_text():
    got = marks()
    tag.formula_places(els(drift=45), got, Page())
    assert [m[0] for m in got] == [0, 2, 1, 2, 1, 0, 1]


def test_places_that_disagree_are_not_used():
    wrong = els()
    wrong[0]["bbox"], wrong[2]["bbox"] = [100, 600, 900, 615], [100, 20, 900, 300]
    got = marks()
    assert tag.formula_places(wrong, got, Page()) == 0 and got == marks()


def test_running_text_is_never_put_into_a_formula():
    got = marks() + [piece(2, 8, 100, 193, 20, False)] * 12 + [piece(2, 9, 300, 150, 30, False)]
    tag.formula_places(els(), got, Page())
    assert got[-1][0] == 2
