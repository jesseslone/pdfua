"""Where text really sits on the page decides what is read, and in what order."""
import json

import pikepdf

from pdfua import readback, tag


FILL = "This page carries a full paragraph so that it counts as a page of real text."


def _read(tmp_path, content, reading):
    """Tag a one-page PDF drawing `content` with a saved reading; returns [(role, text)]."""
    content += "".join(f" BT /F1 9 Tf 72 {y} Td ({FILL}) Tj ET" for y in (300, 280, 260))
    reading = reading + [{"role": "P", "text": " ".join([FILL] * 3)}]
    pdf = pikepdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Courier,
        Encoding=pikepdf.Name.WinAnsiEncoding, FirstChar=32, LastChar=126, Widths=pikepdf.Array([600] * 95)))
    pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
        Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792], Contents=pdf.make_stream(content.encode()),
        Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)))))
    src, runs, out = tmp_path / "doc.pdf", tmp_path / "pages", tmp_path / "out.pdf"
    pdf.save(src)
    runs.mkdir()
    (runs / "doc_p1.json").write_text(json.dumps({"content": json.dumps({"doc_title": "T", "elements": reading})}))
    tag.main([str(src), str(runs), str(out)])
    return [(i["role"], " ".join(i["text"].split())) for i in readback.walk(str(out)) if (i["text"] or "").strip()
            and "full paragraph" not in i["text"]]


def test_text_outside_the_page_is_not_read(tmp_path):
    got = _read(tmp_path, "BT /F1 12 Tf 72 850 Td (Fileid: proof 12:43) Tj ET BT /F1 12 Tf 72 700 Td (Read this line.) Tj ET",
                [{"role": "P", "text": "Read this line."}])
    assert got == [("P", "Read this line.")]


def test_text_drawn_twice_is_read_once(tmp_path):
    got = _read(tmp_path, "BT /F1 12 Tf 72 700 Td (Discussions began today.) Tj ET "
                          "BT /F1 12 Tf 72 700 Td (Discussions b) Tj (egan today.) Tj ET",
                [{"role": "P", "text": "Discussions began today."}])
    assert got == [("P", "Discussions began today.")]


def test_repeated_words_elsewhere_are_kept(tmp_path):
    got = _read(tmp_path, "BT /F1 12 Tf 72 700 Td (Yes please) Tj 0 -20 Td (Yes please) Tj ET",
                [{"role": "P", "text": "Yes please"}, {"role": "P", "text": "Yes please"}])
    assert sum(t.count("Yes please") for _, t in got) == 2


def test_pieces_that_follow_without_being_placed(tmp_path):
    # the second heading starts after a gap inside its own operator, on the same line
    got = _read(tmp_path, "BT /F1 12 Tf 72 700 Td (LEARN D) Tj (ANISH) Tj [-20000 (VISIT DENMARK)] TJ ET",
                [{"role": "H1", "text": "LEARN DANISH"}, {"role": "H2", "text": "VISIT DENMARK"}])
    assert [t.replace(" ", "") for _, t in got] == ["LEARNDANISH", "VISITDENMARK"]


def test_exponent_is_read_in_its_line():
    item = lambda m, x, y, n, size: (m, x, y, None, None, False, n, False, size)
    line = [item(0, 72, 100, 20, 10), item(1, 200, 95.5, 2, 7), item(2, 210, 100, 9, 10), item(3, 72, 112, 20, 10)]
    assert tag.reading_order(line) == [0, 1, 2, 3]
    # a smaller line of its own stays a line
    assert tag.reading_order([item(0, 72, 100, 20, 10), item(1, 72, 90, 8, 7)]) == [1, 0]


def test_signs_in_a_table_go_to_the_column_they_stand_in():
    def piece(m, x, y, tok, cell):
        return (0, m, x, y, tok, cell)
    ms = [piece(0, 100, 10, 1, (0, 1)), piece(1, 200, 10, 2, (0, 2)), piece(2, 20, 30, 3, (1, 0)),
          piece(3, 100, 30, 4, (1, 1)), piece(4, 200, 30, 4.25, (1, 1)), piece(5, 100, 50, 5, (2, 1)),
          piece(6, 101, 49, 4.5, (1, 1))]
    cell = tag._cell_by_place(ms, 1, 3)
    assert cell(ms[3]) == (1, 1)
    assert cell(ms[4]) == (1, 2)  # the "+" under the second column
    assert cell(ms[6]) == (2, 1)  # half a word on the next row


def test_a_repeated_number_goes_to_the_column_it_stands_in():
    ms, tok = [], 0
    for r in range(1, 9):
        for c in range(4):
            ms.append((0, tok, 100 * c, 20 * r, tok, (r, c)))
            tok += 1
    wrong = (0, 99, 200, 20, 1, (1, 3))  # stands in column 2 of row 1, matched to column 3
    cell = tag._cell_by_place(ms + [wrong], 1, 4)
    assert cell(wrong) == (1, 2)
    assert all(cell(it) == it[5] for it in ms)
    assert tag._cell_by_place(ms + [wrong], 1, 4, short={1})(wrong) == (1, 3)  # a row with a spanning cell


def test_columns_listed_by_height_are_read_one_after_the_other():
    from pdfua import post

    def cell(x, y, t):
        return {"role": "P", "text": t + " and some more words that fill the whole passage up nicely to its end here", "bbox": [x, y, x + 400, y + 40]}
    left = [cell(50, 100 + 100 * i, f"L{i}") for i in range(6)]
    right = [cell(500, 140 + 100 * i, f"R{i}") for i in range(6)]
    title = {"role": "H1", "text": "Title", "bbox": [50, 20, 900, 60]}
    mixed = [title] + [e for pair in zip(left, right) for e in pair]
    assert post.columns_in_turn(mixed) == [title] + left + right
    assert post.columns_in_turn([title] + left + right) == [title] + left + right
    # the same in rows (cards, two languages side by side) is left as the model read it
    cards = [title] + [e for i in range(6) for e in (cell(50, 100 + 100 * i, "A"), cell(500, 100 + 100 * i, "B"))]
    assert post.columns_in_turn(cards) == cards


def test_a_title_set_over_several_lines_is_one_heading():
    from pdfua import post
    lines = ["State Workers", "of", "Example County", "CONSTITUTION"]
    els = [{"role": "H1" if i == 2 else "P", "text": t, "bbox": [100, 50 * i, 300, 50 * i + 40]} for i, t in enumerate(lines)]
    out = post.clean("State Workers of Example County - Constitution", els + [{"role": "P", "text": "Adopted in spring"}])
    assert [(e["role"], e["text"]) for e in out] == [("H1", "State Workers of Example County CONSTITUTION"), ("P", "Adopted in spring")]
    assert out[0]["bbox"] == [100, 0, 300, 190]


def test_a_heading_with_nothing_in_it_is_no_heading(tmp_path):
    got = _read(tmp_path, "BT /F1 12 Tf 72 700 Td (Real heading here) Tj ET BT /F1 12 Tf 72 650 Td (   ) Tj ET",
                [{"role": "H2", "text": "Real heading here"}, {"role": "H2", "text": "Imagined", "bbox": [100, 170, 400, 190]}])
    assert [t for r, t in got if r.startswith("H")] == ["Real heading here"]


def test_a_heading_whose_only_content_stands_without_a_list(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page()
    root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
    h = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.H1, P=root, Pg=pdf.pages[0].obj, K=0))
    root.K = h
    pdf.Root.StructTreeRoot = root
    pdf.save(tmp_path / "a.pdf")
    assert tag.drop_empty_headings(tmp_path / "a.pdf") == 1


def test_sections_are_filled_in_only_where_a_document_has_none():
    from pdfua import post
    def page(first):
        out = [{"role": first, "text": "Annual meeting minutes", "bbox": [100, 50, 500, 70]}]
        for k, t in enumerate(("President's report", "Treasurer's report", "Staff report:")):
            out += [{"role": "P", "text": t, "bbox": [100, 100 * k + 100, 300, 100 * k + 120]}, {"role": "LI", "text": "An item."}]
        return out
    p = [page("H1")]
    assert post.missing_outline(p) == 3 and [e["role"] for e in p[0]] == ["H1", "H2", "LI", "H2", "LI", "H2", "LI"]
    p = [page("H1") + [{"role": "H2", "text": "Next"}]]
    assert post.missing_outline(p) == 0
    p = [[{"role": "P", "text": "Board meeting 22 April"}, {"role": "H2", "text": "Old business"},
          {"role": "H2", "text": "New business"}]]
    assert post.missing_outline(p) == 1 and p[0][0]["role"] == "H1"


def test_a_running_footer_is_read_once_when_nothing_else_says_it():
    foot = lambda: [{"role": "Artifact", "kind": "footer", "text": "This policy next due for review on:", "bbox": [50, 950, 500, 965]},
                    {"role": "Artifact", "kind": "footer", "text": "03/01/22", "bbox": [800, 950, 900, 965]}]
    p = [[{"role": "P", "text": "Staff wear the uniform."}] + foot(), foot()]
    assert tag.read_running_text_once(p) == 1
    assert [e["role"] for e in p[0]] == ["P", "P", "P"] and [e["role"] for e in p[1]] == ["Artifact", "Artifact"]


def test_a_running_footer_never_splits_a_paragraph_or_reads_a_page_number():
    foot = lambda t: {"role": "Artifact", "kind": "footer", "text": t, "bbox": [50, 950, 500, 965]}
    p = [[{"role": "P", "text": "However, the certifications on the form"}, foot("Instructions for the request form, revised")],
         [{"role": "P", "text": "must state this."}]]
    assert tag.read_running_text_once(p) == 0
    p = [[{"role": "P", "text": "Done."}, foot("Travel and expenses company policy Page 1 of 3")], []]
    assert tag.read_running_text_once(p) == 0


def test_a_bullet_the_model_read_as_nested_stays_nested():
    from pdfua import post
    def li(level, x, text="Something"):
        return {"role": "LI", "level": level, "text": text, "bbox": [x, 0, 900, 10]}
    p = [[li(2, 100), li(1, 100), li(2, 130), li(3, 130), li(1, 100), li(2, 100)]]
    post.relevel(p)
    assert [e["level"] for e in p[0]] == [1, 1, 2, 3, 1, 2] and "_read" not in p[0][1]


def test_a_large_page_title_is_not_a_running_header(tmp_path, monkeypatch):
    class Pg:
        def __init__(s, big): s.big = big
        def styled_words(s): return [("STRATEGIC", 24 if s.big else 10, False, 1, 1)] + [("body", 10, False, 5, 5)] * 50
    from pdfua import headings
    monkeypatch.setattr(tag.pdfpage, "open_pdf", lambda p: [Pg(False), Pg(True)])
    monkeypatch.setattr(headings, "_style", lambda pg, e, sp: (sp[0][1], False))
    title = {"role": "Artifact", "kind": "header", "text": "STRATEGIC PRIORITIES"}
    p = [[{"role": "H1", "text": "The plan"}, {"role": "TOCI", "text": "Strategic priorities 2"}], [title]]
    assert tag.page_titles(p, "x.pdf", least=2) == 1 and title["role"] == "H2"
    p = [[{"role": "Artifact", "kind": "header", "text": "Strategic priorities"}], [{"role": "Artifact", "kind": "header", "text": "STRATEGIC PRIORITIES"}]]
    assert tag.page_titles(p, "x.pdf", least=2) == 0


def test_margin_line_numbers_are_told_from_list_numbers():
    col = [(42.0, 14.0 * k, 54.0, 14.0 * k + 11, str(31 + k), 0, k, 0) for k in range(12)]
    body = [(90.0, 14.0 * k, 400.0, 14.0 * k + 11, "words", 1, k, 0) for k in range(12)]
    assert len(tag.margin_line_numbers(col + body, [{"role": "P", "text": "words words"}])) == 12
    read = [{"role": "LI", "label": str(31 + k), "text": "words"} for k in range(12)]
    assert tag.margin_line_numbers(col + body, read) == set()


def test_a_lone_bullet_goes_with_the_line_it_opens():
    class Pg:
        rect = tag.Rect(0, 0, 600, 800)
        matrix = tag.pdfpage.Matrix(1, 0, 0, 1, 0, 0)
        def chars(s): return []
        def words(s):
            return [(100, 100, 160, 112, "expertise", 0, 0, 0), (163, 100, 175, 112, "in:", 0, 0, 1),
                    (105, 114, 111, 126, "o", 0, 1, 0), (130, 114, 190, 126, "Project", 0, 1, 1), (193, 114, 260, 126, "management;", 0, 1, 2)]
    a = tag.Assigner(Pg(), [{"role": "LI", "text": "expertise in:"}, {"role": "LI", "text": "Project management;"}])
    assert a(106, 122) == ("el", 1) and a(101, 108) == ("el", 0)


def test_a_table_title_is_its_caption_not_a_heading():
    from pdfua import post
    p = [[{"role": "P", "text": "Table A-2."}, {"role": "H1", "text": "Uninsured by state"}, {"role": "P", "text": "(in thousands)"}, {"role": "Table", "rows": [["a"]]}],
         [{"role": "H2", "text": "Table 2. Peak flows"}, {"role": "Table", "rows": [["a"]]}],
         [{"role": "H2", "text": "Table 2 and how to read it"}, {"role": "P", "text": "Words."}]]
    assert post.titles_of_objects(p) == 2
    assert [e["role"] for e in p[0]] == ["Caption", "Table"] and p[0][0]["text"] == "Table A-2. Uninsured by state (in thousands)"
    assert p[1][0]["role"] == "Caption" and p[2][0]["role"] == "H2"


def test_headings_printed_alike_take_one_level(monkeypatch):
    from pdfua import headings
    monkeypatch.setattr(headings, "_printed", lambda pg: [])
    monkeypatch.setattr(headings, "_print_of", lambda e, pg, w: ("F", 14.0) if e["text"][0] == "S" else ("F", 11.0))
    monkeypatch.setattr(tag.pdfpage, "open_pdf", lambda p: [None])
    def doc(*heads): return [[{"role": r, "text": t} for r, t in heads]]
    p = doc(("H2", "Sa"), ("H2", "Sb"), ("H3", "Sc"), ("H2", "Sd"), ("H2", "x"))
    assert headings.by_print(p, "a.pdf") == 1 and [e["role"] for e in p[0]] == ["H2"] * 5
    p = doc(("H2", "Sa"), ("H2", "x"), ("H2", "y"), ("H2", "Sb"))
    assert headings.by_print(p, "a.pdf", down=True) == 2 and [e["role"] for e in p[0]] == ["H2", "H3", "H3", "H2"]


def test_a_short_match_that_fills_the_gap_is_kept_when_its_box_is_off():
    lines = ["Review the laptop by the first of March", "Check the desk", "Clean the whole store room today"]
    class Pg:
        rect = tag.Rect(0, 0, 600, 1000)
        matrix = tag.pdfpage.Matrix(1, 0, 0, 1, 0, 0)
        def chars(s): return []
        def words(s):
            return [(60 + 40 * k, 100 + 15 * n, 95 + 40 * k, 111 + 15 * n, w, 0, n, k) for n, t in enumerate(lines) for k, w in enumerate(['o'] + t.split())]
    els = [{"role": "LI", "text": t, "bbox": b} for t, b in zip(lines, ([50, 95, 900, 130], [50, 700, 900, 720], [50, 125, 900, 145]))]
    assert tag.Assigner(Pg(), els)(102, 123) == ("el", 1)


def test_a_raised_footnote_number_belongs_to_its_link():
    box = tag.Rect(421.2, 564.6, 426.3, 571.1)
    assert tag._on_line(box, 566.8)
    assert not tag._on_line(box, 564.9)  # the line above ends here
    assert not tag._on_line(tag.Rect(42, 100, 140, 114), 103)  # an ordinary link keeps its margin


def test_a_table_drawn_as_a_picture_gets_its_cells_and_a_real_one_does_not():
    class Pg:
        rect = tag.Rect(0, 0, 1000, 1000)
        def __init__(s, words): s.w = words
        def chars(s): return []
        def words(s): return [(100 + 60 * k, 100, 150 + 60 * k, 112, w, 0, 0, k) for k, w in enumerate(s.w)]
        def drawn(s, r): return 0.1
    e = {"role": "Table", "bbox": [90, 300, 900, 500], "rows": [["Risk", "Owner"], ["Flooding", "Facilities"]]}
    got = tag.missing_text_boxes(Pg("The register is shown below for this year".split()), [e])
    assert [t for _, t, _ in got] == ["Risk", "Owner", "Flooding", "Facilities"]
    # the same table as text, stored column by column, its box a little off
    assert tag.missing_text_boxes(Pg("Risk Flooding Owner Facilities".split()), [e]) == []


def test_a_paragraph_across_columns_with_a_piece_in_mid_line():
    left = [(k, 50, 500 + 12 * k, 10 * k) for k in range(5)]
    right = [(10 + k, 300, 100 + 12 * k, 60 + 10 * k) for k in range(5)]
    link, raised = (20, 200, 548, 45), (21, 430, 124, 85)  # a link and a note mark, each alone in mid-line
    assert tag.reading_order(left + right + [link, raised]) == [0, 1, 2, 3, 4, 20, 10, 11, 12, 21, 13, 14]
    # words here and there in the lines of one column are not a column
    loose = [(30 + k, 200 + 25 * k, 512 + 12 * k, 60 + k) for k in range(3)]
    assert tag._columns(left + loose + [(40, 420, 500, 70)]) is None


def test_a_link_in_a_table_cell_is_found_by_its_owner():
    import pikepdf
    pdf = pikepdf.new()
    cell = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.TD, K=pikepdf.Array([0])))
    a = pdf.make_indirect(pikepdf.Dictionary(Subtype=pikepdf.Name.Link))

    class Labels(dict):
        rects = {(0, a.objgen): tag.Rect(100, 200, 180, 212)}
    assert tag._link_owner(0, a, Labels(), {0: {0: (101, 209)}}, [cell]).objgen == cell.objgen
    assert tag._link_owner(0, a, Labels(), {0: {0: (300, 209)}}, [cell]) is None


def test_a_symbol_is_not_guessed_from_a_short_word():
    class Page:
        def spans(self):
            return [("ABCDEF+Signs", "o"), ("ABCDEF+Text", "ac?on"), ("ABCDEF+Text", "?")]
    els = [{"role": "P", "text": "DATE OF action"}]
    assert tag.infer_codes([Page()], [els], {"Signs": {ord("o")}, "Text": {ord("?")}}) == {("Text", ord("?")): "ti"}
    import pikepdf
    font = pikepdf.Dictionary(BaseFont=pikepdf.Name("/ABCDEF+Wingdings"))
    assert tag._symbol(font, ord("o")) == "\u2610" and tag._symbol(pikepdf.Dictionary(BaseFont=pikepdf.Name("/Arial")), ord("o")) is None


def test_a_paragraph_that_goes_on_at_the_top_of_the_next_column():
    low = [(0, 54, 718, 494), (1, 42, 727, 503), (2, 108, 727, 507), (3, 42, 737, 513)]
    high = [(4, 315, 36, 525), (5, 315, 46, 535)]
    assert tag.reading_order(low + high) == [0, 1, 2, 3, 4, 5]
    # the model read the upper right one first: it is not the rest of the lower one
    assert tag._columns([(*t[:3], 1000 - t[3]) for t in low + high]) is None


def test_numbered_paragraphs_are_not_footnotes():
    def roles(*texts, after=()):
        pages = [[{"role": "P", "text": t} for t in texts], [{"role": "P", "text": t} for t in after]]
        tag.footnotes(pages)
        return [e["role"] for e in pages[0]]
    assert roles("1 The appellant rented the house.", "2 The landlord gave notice.", "He gave no reason.",
                 "3 The tenant refused to leave.") == ["P"] * 4
    assert roles("As shown elsewhere.1 And more.", "1 A first note.", "2 A second note.") == ["P", "Note", "Note"]
    assert roles("A sentence that goes on", "1 A first note.", "2 A second note.", after=("over the page.",)) == ["P", "Note", "Note"]


def _page(content, **resources):
    import pikepdf
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(300, 300))
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
                                                Encoding=pikepdf.Name.WinAnsiEncoding))
    pg.obj.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font), **resources)
    pg.obj.Contents = pdf.make_stream(content)
    return pdf


def test_a_hidden_layer_stays_hidden_and_unread(tmp_path):
    import json

    import pikepdf

    from pdfua import readback
    pdf = _page(b"BT /F1 12 Tf 40 200 Td (Shown words here) Tj ET /OC /L BDC BT /F1 12 Tf 40 150 Td (SECRET DRAFT) Tj ET EMC")
    layer = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name=pikepdf.String("notes")))
    pdf.pages[0].obj.Resources.Properties = pikepdf.Dictionary(L=layer)
    pdf.Root.OCProperties = pikepdf.Dictionary(OCGs=pikepdf.Array([layer]), D=pikepdf.Dictionary(OFF=pikepdf.Array([layer])))
    pdf.save(tmp_path / "a.pdf")
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "a_p1.json").write_text(json.dumps({"content": json.dumps({"elements": [{"role": "P", "text": "Shown words here"}]})}))
    tag.run(tmp_path / "a.pdf", runs, tmp_path / "out.pdf")
    assert " ".join(i["text"] for i in readback.walk(str(tmp_path / "out.pdf"))).split() == ["Shown", "words", "here"]
    with pikepdf.open(tmp_path / "out.pdf") as out:
        assert any(str(op) == "BDC" and str(o[0]) == "/OC" for o, op in pikepdf.parse_content_stream(out.pages[0]))


def test_a_short_page_of_real_text_is_read_once(tmp_path):
    import json

    from pdfua import readback
    _page(b"BT /F1 20 Tf 40 250 Td (Annual Report 2025) Tj ET").save(tmp_path / "a.pdf")
    runs = tmp_path / "runs"
    runs.mkdir()

    def read(*els):
        (runs / "a_p1.json").write_text(json.dumps({"content": json.dumps({"elements": list(els)})}))
        tag.run(tmp_path / "a.pdf", runs, tmp_path / "out.pdf")
        return " ".join(" ".join(i["text"] for i in readback.walk(str(tmp_path / "out.pdf"))).split())
    title = {"role": "H1", "text": "Annual Report 2025", "bbox": [100, 90, 900, 180]}
    assert read(title) == "Annual Report 2025"
    # the rest of the page is a picture of text: only that gets an invisible copy
    assert read(title, {"role": "P", "text": "words in a picture", "bbox": [100, 400, 900, 450]}) == \
        "Annual Report 2025 words in a picture"


def test_a_word_drawn_twice_stays_with_its_twin():
    class Page:
        rect = tag.Rect(0, 0, 1000, 1000)
        matrix = None

        def chars(s): return []
        def words(self):
            ws = "In addition the archive hosts other data".split()
            return [(100 + 60 * k, 700, 150 + 60 * k, 712, w, n, 0, k) for n in (0, 1) for k, w in enumerate(ws)]
    els = [{"role": "Figure", "bbox": [0, 600, 1000, 1000], "alt": "racks"}, {"role": "P", "text": "In addition the archive hosts other data"}]
    assert {lab for _, lab, _ in tag.Assigner(Page(), els).words} == {1}


def test_sideways_text_is_read_along_its_own_lines():
    # two lines of two pieces each, set up the page: the first line stands left, its end higher up
    up = [(0, 100, 700), (1, 100, 600), (2, 114, 700), (3, 114, 600)]
    item = lambda t, turn: (*t, None, None, False, 9, False, 12, turn)
    assert tag.reading_order([item(t, -1) for t in up]) == [0, 1, 2, 3]
    down = [(0, 500, 80), (1, 500, 200), (2, 486, 80), (3, 486, 200)]
    assert tag.reading_order([item(t, 1) for t in down]) == [0, 1, 2, 3]
    assert tag.reading_order([item(t, 0) for t in up]) == [1, 3, 0, 2]  # upright text goes by its lines


def test_a_label_beside_its_options_is_read_first_when_the_model_read_it_so():
    # (id, x, y, place in the model's text): "Choose one:" stands level with the middle of three options
    options = [(k + 1, 200, 100 + 14 * k, 3 + k) for k in range(3)]
    assert tag.reading_order([options[0], (0, 60, 114, 0), *options[1:]]) == [0, 1, 2, 3]
    # words that merely stand further left in a paragraph are no label
    assert tag.reading_order([(1, 120, 100, 2), (0, 60, 114, 0), (2, 200, 114, 3), (3, 90, 128, 5)]) == [1, 0, 2, 3]
    # without the model's word for it, by lines
    assert tag.reading_order([options[0], (0, 60, 114, 9), *options[1:]]) == [1, 0, 2, 3]
    # full items as a page gives them: (id, x, y, place, cell, mathematics, letters, numeric), a blank before each option
    full = [(0, 82, 409, 43, None, False, 10, False), (1, 165, 402, 45, None, False, 0, False), (2, 170, 400, 45, None, False, 19, False),
            (3, 165, 421, 46, None, False, 0, False), (4, 170, 419, 46, None, False, 12, False)]
    assert tag.reading_order(full)[0] == 0
    assert tag.reading_order([(*t[:5], True, *t[6:]) for t in full])[0] != 0  # a formula's parts are no label and options
