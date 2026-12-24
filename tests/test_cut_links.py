"""A link broken at the end of a line is one link."""
import pikepdf
from pikepdf import Array, Dictionary, Name, String

from pdfua import tag


def links(boxes, targets=None, between=()):
    """One paragraph of links with one piece of text each; between: pieces after the first link."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page()
    host = pdf.make_indirect(Dictionary(S=Name.P, K=Array([])))
    labels, els, row = tag._Labels(), [], []
    for i, box in enumerate(boxes):
        a = pdf.make_indirect(Dictionary(Subtype=Name.Link, Contents=String("Part-" if i == 0 else "ner page"),
                                         A=Dictionary(S=Name.URI, URI=String((targets or ["x"] * 9)[i]))))
        labels.rects[(0, a.objgen)] = tag.Rect(*box)
        e = pdf.make_indirect(Dictionary(S=Name.Link, P=host, Pg=pg.obj, K=Array([len(row), Dictionary(Type=Name.OBJR, Obj=a)])))
        els.append(e)
        host.K.append(e)
        row.append(e)
        for _ in between if i == 0 else ():
            host.K.append(len(row))
            row.append(host)
    named = {k.Obj.objgen for e in els for k in e.K if isinstance(k, pikepdf.Dictionary)}
    KEEP.append(pdf)  # its objects die with it
    return pg, host, labels, row, els, named


KEEP = []
TWO = [(300, 100, 500, 112), (72, 114, 160, 126)]


def test_two_lines_are_one_link_with_both_boxes():
    pg, host, labels, row, els, named = links(TWO)
    assert tag.join_cut_links(pg, 0, labels, row, els, named, said="the partner page") == 1
    assert len(host.K) == 1 and [k if isinstance(k, int) else "box" for k in host.K[0].K] == [0, 1, "box", "box"]
    assert els[0].objgen == els[1].objgen == row[1].objgen  # both boxes lead to the element that holds them
    assert [str(k.Obj.Contents) for k in host.K[0].K if isinstance(k, pikepdf.Dictionary)] == ["Partner page"] * 2


def test_a_drawn_space_between_the_halves_does_not_part_them():
    pg, host, labels, row, els, named = links(TWO, between=[1])
    assert tag.join_cut_links(pg, 0, labels, row, els, named) == 0  # a word stands between
    assert tag.join_cut_links(pg, 0, labels, row, els, named, blank=lambda m: m == 1) == 1
    assert row[1].objgen == host.K[0].objgen


def test_links_that_only_stand_near_each_other_stay_apart():
    for boxes, to in ((TWO, ["x", "y"]), ([TWO[0], (72, 160, 160, 172)], None), ([(72, 100, 160, 112), (200, 114, 300, 126)], None)):
        pg, host, labels, row, els, named = links(boxes, to)
        assert tag.join_cut_links(pg, 0, labels, row, els, named) == 0 and len(host.K) == 2


def test_the_words_of_a_joined_link():
    assert tag._one_label("https://doi.org/", "10.3133/tm4") == "https://doi.org/10.3133/tm4"
    assert tag._one_label("Annual", "report") == "Annual report"
    assert tag._one_label("the well-", "known rule", "a well-known rule") == "the well-known rule"


def test_an_address_over_three_lines_stays_with_its_own_note():
    def line(n, y, *ts):
        return [(50 + 80 * i, y, 125 + 80 * i, y + 10, t, 0, n, i) for i, t in enumerate(ts)]

    class Pg:
        rect = tag.Rect(0, 0, 600, 800)
        matrix = tag.pdfpage.Matrix(1, 0, 0, 1, 0, 0)

        def chars(s): return []
        def words(s):
            return (line(0, 100, "Refer", "to", "<www.census.gov/newsroom/") + line(1, 111, "blogs/research/2026/insights-")
                    + line(2, 122, "from-question-update.html>.") + line(3, 133, "For", "more", "see"))
    els = [{"role": "Note", "text": "Refer to <www.census.gov/newsroom/blogs/research/2026/insights-from-questions-update.html>."},
           {"role": "Note", "text": "For more see"}]
    a = tag.Assigner(Pg(), els)
    assert [a(52, y)[1] for y in (108, 119, 130, 141)] == [0, 0, 0, 1]


def test_a_line_end_that_only_starts_like_an_address_is_left_alone():
    words = [(50, 100, 90, 110, "census", 0, 0, 0), (50, 111, 90, 121, "takers", 0, 1, 0)]
    ws = ["census", "takers"]
    assert tag._broken_addresses(words, ws, {"censusgovnewsroomblogs"}) == {} and ws == ["census", "takers"]
    words = [(50, 100, 90, 110, "contact", 0, 0, 0), (50, 111, 90, 121, "details", 0, 1, 0)]  # a heading of two lines
    ws = ["contact", "details"]
    assert tag._broken_addresses(words, ws, {"contactdetails"}) == {} and ws == ["contact", "details"]
