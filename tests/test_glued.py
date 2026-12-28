"""Words the page prints without a space between them, which a reader sees as two."""
import pytest
from test_alike import page_of
from test_failures import model  # noqa: F401 - a fixture

SAID = "Motion to approve with no changes, moved and seconded."


def test_a_numeral_printed_against_its_title_stays_with_it(tmp_path, model):  # noqa: F811
    titles = ["I. Call to Order", "II. Introduction and Roll Call", "III. Review of the Agenda", "IV. Review of the Minutes", "V. New Business", "VI. Public Comment"]
    drawn, els = [(72, 740, 18, "Meeting Minutes")], [{"role": "H1", "text": "Meeting Minutes", "bbox": [115, 40, 400, 72]}]
    for k, t in enumerate(titles):
        y = 700 - 60 * k
        drawn += [(72, y, 12, t.replace(". ", ".", 1)), (72, y - 12, 12, SAID)]  # "III.Review"
        els += [{"role": "H2", "text": t, "bbox": [115, (782 - y) / .792, 420, (795 - y) / .792]},
                {"role": "P", "text": SAID, "bbox": [115, (794 - y) / .792, 700, (808 - y) / .792]}]
    heard = page_of(tmp_path, model, [drawn], [els])
    got = [x[17:].replace(". ", ".", 1) for x in heard if x.startswith("heading level 2")]
    assert got == [t.replace(". ", ".", 1) for t in titles]
    assert heard.count(SAID) == len(titles)


def test_words_printed_without_a_space_stay_in_their_own_line(tmp_path, model):  # noqa: F811
    drawn = [(72, 740, 18, "Meeting Minutes"), (72, 700, 12, "Seat Holder will be taking a seat on the Governing Body in May."), (72, 688, 12, "OurGoverning Body - StaffAppreciation"),
             (72, 676, 12, "The Governing Body thanked the staff for the work they do."), (72, 664, 12, SAID)]
    els = [("H1", "Meeting Minutes", 40, 72), ("P", drawn[1][3], 102, 118), ("H2", "Our Governing Body - Staff Appreciation", 118, 133), ("P", f"{drawn[3][3]} {SAID}", 133, 164)]
    heard = page_of(tmp_path, model, [drawn], [[{"role": r, "text": t, "bbox": [115, a, 700, b]} for r, t, a, b in els]])
    assert heard[-3:] == [drawn[1][3], "heading level 2: OurGoverning Body - StaffAppreciation", els[3][1]]


@pytest.mark.parametrize("numerals", [13, 13.3])  # in the print of the others, or one of their own that is no larger to the eye
def test_lettered_titles_stay_under_a_numeral_printed_against_its_title(tmp_path, model, numerals):  # noqa: F811
    """All in one print, most of them read at level 2: "A. Budget" still belongs to "III.New Business"."""
    lines = [("H1", 18, "Meeting Minutes"), ("H2", 13, "I. Call to Order"), ("H2", 13, "Present:"), ("H2", 13, "Absent:"), ("H2", 13, "Guests:"), ("H2", 13, "Visitors:"),
             ("H2", 13, "II. Public Comment"), ("H2", 13, "III. New Business"), ("H3", 13, "A. Budget"), ("H3", 13, "B. Staff"), ("H3", 13, "C. Repairs"), ("H2", 13, "IV. Adjourned")]
    drawn, els, y = [], [], 750
    for role, size, t in lines:
        roman = t[0] in "IV" and t[:2] != "Vi"
        drawn += [(72, y, numerals if roman else size, t.replace(". ", ".", 1) if roman else t), (72, y - 16, 11, SAID)]
        els += [{"role": role, "text": t, "bbox": [115, (782 - y) / .792, 420, (795 - y) / .792]}, {"role": "P", "text": SAID, "bbox": [115, (798 - y) / .792, 700, (811 - y) / .792]}]
        y -= 50
    heard = page_of(tmp_path, model, [drawn], [els])
    got = {x[17:]: x[14] for x in heard if x.startswith("heading level")}
    assert [got[t] for t in ("A. Budget", "B. Staff", "C. Repairs")] == ["3"] * 3 and got["III. New Business" if "III. New Business" in got else "III.New Business"] == "2"
