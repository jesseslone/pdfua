

def test_a_word_set_in_two_pieces_is_read_as_one():
    from pdfua.readback import MCDevice
    a = (0, 0, 1, 0, 10)
    assert not MCDevice._apart(a, (0.4, 0, 1, 0, 10))  # touching
    assert MCDevice._apart(a, (2.5, 0, 1, 0, 10))  # a word space
    assert MCDevice._apart(a, (0, -12, 1, 0, 10))  # the next line


class _Page:
    def __init__(self, text):
        self._t = text

    def text(self):
        return self._t


OLD = ("Gardeners should clean the tool shed and the plot at least once a month. Report the plot to the desk when conditions "
       "change. Label the tool shed before the end of the day, and return the plot after each use of the shed.")
NEW = ("Clean the plot before the end of the month. Gardeners should report the tool shed when the day changes, and label the desk "
       "once each use of the shed ends. Return conditions to the plot at least after the tool shed is clean.")


def test_a_reading_of_the_page_before_is_noticed_though_the_pages_share_their_words():
    from pdfua import run_vlm
    assert run_vlm.of_previous_page([{"role": "P", "text": OLD}], _Page(NEW), _Page(OLD))
    assert not run_vlm.of_previous_page([{"role": "P", "text": NEW}], _Page(NEW), _Page(OLD))


def test_single_elements_copied_from_the_page_before_are_found():
    from pdfua import run_vlm
    els = [{"role": "P", "text": NEW}, {"role": "P", "text": "Report the plot to the desk when conditions change."},
           {"role": "P", "text": "Words that are on neither page, in a picture"}]
    assert run_vlm.copied(els, _Page(NEW), _Page(OLD)) == [1]
    assert run_vlm.copied(els, _Page(""), _Page(OLD)) == []  # a scan


def test_roman_numerals_with_a_bracket_are_their_own_level():
    from pdfua import post
    els = [{"role": "LI", "label": m, "text": "x", "level": lv} for m, lv in
           (("1)", 1), ("a)", 2), ("i)", 3), ("ii)", 3), ("b)", 2), ("2)", 1))]
    assert [e["level"] for e in post.relevel([els])[0]] == [1, 2, 3, 3, 2, 1]


def test_numbered_footnotes_at_the_end_of_a_page_become_notes():
    P = lambda t, r="P": {"role": r, "text": t}  # noqa: E731
    from pdfua import tag
    page = [P("Return the plot after each use.⁵ Report the shed when it changes.6 Then stop."), P("3 Gardens were open."),
            P("⁵Last year the shed was closed."), P("6The shed is open."), P("Page 4", "Artifact")]
    tag.footnotes([page])
    assert [e["role"] for e in page] == ["P", "P", "Note", "Note", "Artifact"]
    plain = [P("The report covers the year."), P("12 Gardeners took part in it.")]  # no reference to a 12
    tag.footnotes([plain])
    assert [e["role"] for e in plain] == ["P", "P"]


def test_passages_in_another_language_are_marked():
    from pdfua.docmeta import mark_passages
    da = "Hvis du er flyttet til kommunen, kan du få et tilbud om undervisning, og det er ikke for sent at begynde, når du har fået en bolig og et job her."
    en = "If you have moved to the city you can have an offer of classes, and it is not too late to start when you have a home and a job in it."
    P = lambda t, r="P": {"role": r, "text": t}  # noqa: E731
    text = lambda e: e["text"]  # noqa: E731
    page = [P("HOVEDREGEL", "H2"), P(da), P("GENERAL RULE", "H2"), P(en)] * 5
    assert mark_passages([page], text, "en-US") == 9  # all but the very first heading
    assert [e.get("lang") for e in page[4:8]] == ["da-DK", "da-DK", None, None]
    quote = [P(en)] * 9 + [P(da)]  # one quotation proves too little
    assert mark_passages([[dict(e) for e in quote]], text, "en-US") == 0


def test_a_hyphen_that_only_breaks_the_line_is_soft():
    import pikepdf

    from pdfua import tag

    class Page:
        def words(self):
            lines = [["A", "long-"], ["term", "plan", "for", "under-"], ["visning", "and", "well-"], ["being"]]
            return [(50 + 60 * k, 100 + 14 * n, 100 + 60 * k, 112 + 14 * n, w, 0, n, k) for n, ws in enumerate(lines) for k, w in enumerate(ws)]
    els = [{"role": "P", "text": "A long-term plan for undervisning and well-being"}]
    got = tag.soft_hyphens(Page(), els)
    assert [round(r.y0) for r in got] == [114]  # only under-/visning
    ops = tag._with_soft_hyphen([pikepdf.Array([pikepdf.String("under"), -20, pikepdf.String("s-"), 5])], pikepdf.Operator("TJ"), False)
    assert [str(o) for _, o in ops] == ["TJ", "BDC", "TJ", "EMC"]
    assert [bytes(v) for v in ops[0][0][0] if isinstance(v, pikepdf.String)] == [b"under", b"s"]
    assert bytes(ops[2][0][0][0]) == b"-" and str(ops[1][0][1].ActualText) == "\u00ad"
