"""A page that opens in the middle of a section shows no parent: what is printed like the items of other sections is an item too."""
import json
import re

import pikepdf
import pytest
from pikepdf import Dictionary, Name
from test_failures import model  # noqa: F401 - a fixture

from pdfua import jobs, listen

SAY = "The board heard the report and thanked the staff for their work."
#        size, level it has, heading; each list is a page
MINUTES = [[(18, 1, "Harbor Board Minutes"), (14, 2, "Call to Order"), (12, 3, "Attendance"), (12, 4, "Present"), (12, 4, "Absent")],
           [(14, 2, "Old Business"), (12, 3, "Dock Repairs"), (12, 3, "Boat Storage")],
           [(12, 3, "Fuel Prices"), (12, 4, "Diesel"), (12, 4, "Petrol")],
           [(14, 2, "Standing Items"), (12, 3, "Report of the Harbor Master")],
           [(12, 3, "Report of the Treasurer"), (14, 2, "Next Meeting")]]


def heard(tmp_path, model, pages, read):  # noqa: F811
    """[(level, heading)] heard when the pages, and the review of the whole outline, give the levels `read`."""
    pdf, replies, levels = pikepdf.new(), [], iter(read)
    for heads in pages:
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary({f"/F{b}": Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=n) for b, n in ((0, Name.Helvetica), (1, Name("/Helvetica-Bold")), (2, Name("/Times-Bold")))}))
        ops, els, y = [], [], 720
        for size, _, text, *font in heads:
            for f, z, t, role in (((*font, 1)[0], size, text, f"H{next(levels)}"), (0, 10, SAY, "P")):
                ops.append(f"BT /F{f} {z} Tf 72 {y} Td ({t}) Tj ET")
                els.append({"role": role, "text": t, "bbox": [110, (792 - y - z) / .792, 880, (792 - y + 3) / .792]})
                y -= z + 12
        pg.Contents = pdf.make_stream("\n".join(ops).encode())
        replies.append(json.dumps({"elements": els}))
    pdf.save(tmp_path / "a.pdf")
    review = json.dumps({"headings": [[k + 1, lv] for k, lv in enumerate(read)]})
    model.reply = lambda n: replies[n - 1] if n <= len(replies) else review
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    assert st["stats"]["headings_reviewed"]
    return [(int(m[1]), m[2]) for x in listen.listen(st["dest"])["lines"] if (m := re.match(r"\s*heading level (\d): (.*)", x))]


def key(pages):
    return [(lv, t) for heads in pages for _, lv, t, *_ in heads]


@pytest.mark.parametrize("read", [
    [1, 2, 3, 4, 4, 2, 3, 3, 3, 4, 4, 2, 3, 3, 2],
    [1, 2, 3, 4, 4, 2, 3, 3, 2, 3, 3, 2, 3, 2, 2],  # pages 3 and 5 open without a parent
    [1, 2, 2, 3, 3, 2, 3, 3, 2, 3, 3, 2, 3, 3, 2]])
def test_items_stand_below_the_sections_on_every_page(tmp_path, model, read):  # noqa: F811
    assert heard(tmp_path, model, MINUTES, read) == key(MINUTES)


def test_sections_in_two_prints_stay_when_none_is_ever_below_the_other(tmp_path, model):  # noqa: F811
    read = [1, 2, 2, 3, 3, 2, 2, 2, 2, 3, 3, 2, 2, 2, 2]
    assert [lv for lv, _ in heard(tmp_path, model, MINUTES, read)] == read


def test_sections_that_are_not_printed_larger_do_not_push_others_down(tmp_path, model):  # noqa: F811
    same = [[(12 if lv > 1 else z, lv, t) for z, lv, t in heads] for heads in MINUTES]
    read = [1, 2, 3, 4, 4, 2, 3, 3, 2, 3, 3, 2, 3, 2, 2]
    assert [lv for lv, _ in heard(tmp_path, model, same, read)] == read


@pytest.mark.parametrize("timed", [3, 0])
def test_sections_in_a_print_of_the_same_size_count_when_most_open_with_the_time(tmp_path, model, timed):  # noqa: F811
    pages, n = [], 0
    for heads in MINUTES:
        pages.append([])
        for z, lv, t in heads:
            n += lv == 2
            pages[-1].append((12, lv, f"{n}:30 PM: {t}" if lv == 2 and n <= timed else t, 2) if lv == 2 else (z, lv, t))
    read = [1, 2, 3, 4, 4, 2, 3, 3, 2, 3, 3, 2, 3, 2, 2]
    assert [lv for lv, _ in heard(tmp_path, model, pages, read)] == ([lv for lv, _ in key(MINUTES)] if timed else read)


def test_what_is_under_an_item_goes_down_only_as_far_as_it_must(tmp_path, model):  # noqa: F811
    first = [(10.5 if lv == 4 else z, lv, t) for z, lv, t in MINUTES[0]]
    pages = [first, MINUTES[1]] + [[(12, 3, "Fuel Prices"), (10.5, 4, "Diesel"), (10.5, 4, "Petrol"), (10.5, 4, "Oil"), (10.5, 4, "Gas")]] + MINUTES[3:]
    read = [1, 2, 3, 4, 4, 2, 3, 3, 2, 3, 4, 4, 4, 2, 3, 2, 2]  # below "Fuel Prices" at 2, one stands at 3 and the rest at 4
    assert heard(tmp_path, model, pages, read) == key(pages)


def test_sections_in_a_print_of_the_same_size_count_when_they_are_numbered(tmp_path, model):  # noqa: F811
    marks = iter(["I.", "II.", "III.", "IV."])
    pages = [[(12, lv, f"{next(marks)} {t}", 2) if lv == 2 else (z, lv, t) for z, lv, t in heads] for heads in MINUTES]
    read = [1, 2, 3, 4, 4, 2, 3, 3, 2, 3, 3, 2, 3, 2, 2]
    assert [lv for lv, _ in heard(tmp_path, model, pages, read)] == [lv for lv, _ in key(MINUTES)]
