"""List items keep their marker as a label, and `listen` says a file the way a screen reader does."""
import re

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from pdfua import listen, pdfpage, tag


def test_numbering_follows_the_markers():
    for said, want in ((["1.", "2."], "Decimal"), (["A.", "B."], "UpperAlpha"), (["(a)", "(b)"], "LowerAlpha"),
                       (["i.", "ii."], "LowerRoman"), (["I.", "II."], "UpperRoman"), (["c.", "d."], "LowerAlpha"),
                       (["•", "•"], "Disc"), (["o"], "Circle"), (["▪"], "Square"), (["–"], "Disc")):
        assert tag.list_numbering(said) == want, said


def drawn(tmp_path, content, els):
    """Tag one page of text and return the list of (role, text) and the file."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Contents = pdf.make_stream(content.encode("latin-1"))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(Dictionary(
        Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Courier, Encoding=Name.WinAnsiEncoding,
        FirstChar=32, LastChar=255, Widths=Array([600] * 224)))))
    pdf.save(tmp_path / "in.pdf")
    pdf = pikepdf.open(tmp_path / "in.pdf")
    doc = pdfpage.open_pdf(tmp_path / "in.pdf")
    sink = []
    assign = tag.Assigner(doc[0], els)
    assign.links = []
    tag.tag_page(pdf, pdf.pages[0], els, assign, 0, sink, dict.fromkeys(("text_tagged", "text_artifact", "text_orphan", "xobj_artifact"), 0), False)
    tag.build_tree(pdf, [els], [sink], "Test", "en-US", {}, list(doc))
    pdf.save(tmp_path / "out.pdf")
    doc.close()
    return tmp_path / "out.pdf"


def item(label, text, level=1):
    return {"role": "LI", "label": label, "level": level, "text": text, "bbox": [0, 0, 1000, 1000]}


def test_a_marker_is_cut_from_its_string_and_becomes_the_label(tmp_path):
    out = drawn(tmp_path, "BT /F1 10 Tf 72 700 Td (A. Purpose of the plan) Tj 0 -20 Td (B. Who it covers) Tj ET "
                          "BT /F1 10 Tf 90 660 Td (\x95) Tj 12 0 Td (Staff on site) Tj ET BT /F1 10 Tf 90 660 Td (\x95) Tj ET",
                [item("A.", "Purpose of the plan"), item("B.", "Who it covers"), item("•", "Staff on site", 2)])
    got = listen.listen(out)
    body = [x.strip() for x in got["lines"] if not x.startswith("--")]
    assert body[2:4] == ["A. Purpose of the plan", "B. Who it covers"] and "• Staff on site" in body  # drawn twice, said once
    assert got["points"] == []
    with pikepdf.open(out) as pdf:
        lists = [o for o in pdf.objects if isinstance(o, Dictionary) and o.get("/S") == "/L"]
        assert sorted(str(o.A.ListNumbering) for o in lists) == ["/Disc", "/UpperAlpha"]


def test_a_line_that_touches_the_marker_from_above_is_not_part_of_it(tmp_path):
    # "with" ends the item above, on a line set half a line higher than the "9." of this one
    out = drawn(tmp_path, "BT /F1 12 Tf 72 720 Td (8. Mail that comes in must be marked) Tj ET "
                          "BT /F1 12 Tf 72 705 Td (with) Tj ET BT /F1 12 Tf 72 700 Td (9.) Tj ET "
                          "BT /F1 12 Tf 110 700 Td (Ninth of all the rules that apply) Tj ET",
                [item("8.", "Mail that comes in must be marked with"), item("9.", "Ninth of all the rules that apply")])
    said = [x.strip() for x in listen.listen(out)["lines"]]
    assert "8. Mail that comes in must be marked with" in said and "9. Ninth of all the rules that apply" in said, said


@pytest.fixture
def tree(tmp_path):
    """A file built from (role, attributes, text or children)."""
    def build(node, lang="en-US"):
        pdf = pikepdf.new()
        pg = pdf.add_blank_page()
        words = []

        def make(n, parent):
            role, attrs, inside = n
            e = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + role), P=parent, Pg=pg.obj, K=Array(), **attrs))
            if isinstance(inside, str):
                if inside:
                    e.K.append(len(words))
                    words.append(inside)
            else:
                for k in inside:
                    e.K.append(make(k, e))
            return e
        root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
        root.K = make(node, root)
        pdf.Root.StructTreeRoot = root
        pdf.Root.Lang = String(lang)
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        pg.obj.Contents = pdf.make_stream(" ".join(
            f"/Span <</MCID {k}>> BDC BT /F1 10 Tf 20 {700 - 14 * k} Td ({t}) Tj ET EMC" for k, t in enumerate(words)).encode())
        pdf.save(tmp_path / "t.pdf")
        return listen.listen(tmp_path / "t.pdf")
    return build


def test_what_would_sound_wrong_is_listed(tree):
    li = lambda a, b: ("LI", {}, [("Lbl", {}, a), ("LBody", {}, b)])
    got = tree(("Document", {}, [
        ("H1", {}, "Rules"), ("H3", {}, "Skipped"),
        ("L", {"A": Dictionary(O=Name.List, ListNumbering=Name.Decimal)}, [li("A.", "one"), li("B.", "two"), li("D.", "four")]),
        ("Table", {}, [("TR", {}, [("TD", {}, "x"), ("TD", {}, "y")])]),
        ("Figure", {}, ""), ("P", {}, [("Link", {}, "")])]))
    said = " | ".join(t for _, t in got["points"])
    for want in ("heading level 3 after level 1", 'marked "A." says it is numbered Decimal', '"D." follows "B."',
                 "2 table cells are read without", "a picture has no description", "a link says nothing"):
        assert want in said, (want, said)


def test_a_cell_is_said_with_its_heads(tree):
    col, row = ({"A": Dictionary(O=Name.Table, Scope=s)} for s in (Name.Column, Name.Row))
    got = tree(("Document", {}, [("Table", {}, [("TR", {}, [("TH", col, "Name"), ("TH", col, "Hours")]),
                                                ("TR", {}, [("TH", row, "Ann"), ("TD", {}, "12")])])]))
    assert [x.strip() for x in got["lines"] if ":" in x][1:] == ["column head: Name", "column head: Hours", "row head: Ann", "Hours: 12"]
    assert got["points"] == [] and re.match(r"table, 2 rows, 2 columns", got["lines"][2])


def test_changes_since_a_checked_reading():
    assert listen.changes("a\nb\n", ["a", "b"]) == []
    assert "+c" in listen.changes("a\nb\n", ["a", "c"])


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
@pytest.mark.parametrize("whole", [True, False])
def test_leader_dots_are_silent_and_page_numbers_stay_with_their_entry(tmp_path, whole):
    """The page numbers stored after all the titles, the dots one by one or in the title's own string."""
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    w = pdfpage.InvisibleText(pdf, tag.FONT)
    pdf.save(tmp_path / "blank.pdf")
    doc = pdfpage.open_pdf(tmp_path / "blank.pdf")
    names, boxes = ["Scope", "Trail Classes", "Inspection"], []
    for k, n in enumerate(names):
        dots = "." * 60
        boxes += [(tag.Rect(60, 100 + 14 * k, 560, 113 + 14 * k), n + " " + dots)] if whole else \
            [(tag.Rect(60, 100 + 14 * k, 200, 113 + 14 * k), n), (tag.Rect(200, 100 + 14 * k, 560, 113 + 14 * k), dots)]
    ends = [(60 + w.width(n + " ", 11) if whole else 200) + w.width("." * 60, 11) + 4 for n in names]
    boxes += [(tag.Rect(x, 100 + 14 * k, x + 20, 113 + 14 * k), str(k + 2)) for k, x in enumerate(ends)]
    w.write(pdf.pages[0], doc[0], boxes)
    w.finish()
    pdf.save(tmp_path / "in.pdf")
    doc = pdfpage.open_pdf(tmp_path / "in.pdf")
    els = [{"role": "LI", "text": n, "level": 1} for n in names]
    pdf, sink, assign = pikepdf.open(tmp_path / "in.pdf"), [], tag.Assigner(doc[0], els)
    assign.links = []
    tag.tag_page(pdf, pdf.pages[0], els, assign, 0, sink, dict.fromkeys(("text_tagged", "text_artifact", "text_orphan", "xobj_artifact"), 0))
    tag.build_tree(pdf, [els], [sink], "Test", "en-US", {}, list(doc))
    pdf.save(tmp_path / "out.pdf")
    said = [x.strip(" -") for x in listen.listen(tmp_path / "out.pdf")["lines"]]
    assert [x for x in said if x[:5] in ("Scope", "Trail", "Inspe")] == ["Scope 2", "Trail Classes 3", "Inspection 4"]


def test_only_the_line_of_the_dots_is_leader():
    dots = [tag.Rect(200, 100, 400, 112)]  # their letters stand at about y = 109
    assert tag._in_leader(dots, tag.Point(300, 109)) and not tag._in_leader(dots, tag.Point(300, 98.5))
    assert not tag._in_leader(dots, tag.Point(300, 120)) and not tag._in_leader(dots, tag.Point(300, 101))


def test_a_file_without_tags_is_said_to_have_none(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.save(tmp_path / "bare.pdf")
    assert (None, "the file has no tags: a screen reader guesses") in listen.listen(tmp_path / "bare.pdf")["points"]


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
def test_dots_to_fill_in_within_a_sentence_are_read_and_those_before_a_page_number_are_not(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    w = pdfpage.InvisibleText(pdf, tag.FONT)
    pdf.save(tmp_path / "blank.pdf")
    doc = pdfpage.open_pdf(tmp_path / "blank.pdf")
    w.write(pdf.pages[0], doc[0], [(tag.Rect(60, 100, 560, 113), "I agree to pay .......... dollars"), (tag.Rect(60, 140, 560, 153), "Dues .......... 3")])
    w.finish()
    pdf.save(tmp_path / "in.pdf")
    els = [{"role": "P", "text": "I agree to pay dollars"}, {"role": "P", "text": "Dues"}]
    boxes = tag.Assigner(pdfpage.open_pdf(tmp_path / "in.pdf")[0], els).leaders
    assert len(boxes) == 1 and boxes[0].y0 > 130
