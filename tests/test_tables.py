"""Tables: the model says what they are; code checks it and tags them as that."""
import json

import pikepdf
import pytest

from pdfua import listen, pdfpage, tables, tag

BLOCK = [["CHAPTER:", "902", "NUMBER:", "902.09"], ["TITLE:", "Mail", "", ""]]
CITES = [["12 AAC 05", "AS 34.45"], ["12 AAC 40", "AS 44.28"], ["AS 33.05", "Policy 302"]]
COSTS = [["Books", "81"], ["Films", "27"], ["Events", "24"]]


def test_an_empty_place_in_a_list_is_no_item():
    pdf = pikepdf.new()
    el = lambda s, *k: pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name("/" + s), K=pikepdf.Array(k)))
    table = el("Table", el("TR", el("TD", 0), el("TD", 1)), el("TR", el("TD", 2), el("TD", 3)))
    tables.relabel(pdf, table, ("list", "down", [["a", "c"], ["b", ""]]))
    assert table.S == "/L" and [len(li.K[0].K) for li in table.K] == [1, 1, 2]


def answer(tmp_path, rows, **got):
    pages = [[{"role": "Table", "rows": rows, "bbox": [100, 300, 900, 500]}]]
    if got:
        got = tables.parse("I see it. " + json.dumps(got))
        (tmp_path / "in_tables.json").write_text(json.dumps({"tables": {f"1 {tables._key(pages[0][0])}": got}}))
    return pages, tables.apply(tmp_path / "in.pdf", tmp_path, pages)


def heard(tmp_path, pages):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(tmp_path / "in.pdf")
    with pikepdf.open(tmp_path / "in.pdf") as pdf:
        doc = pdfpage.open_pdf(tmp_path / "in.pdf")
        tag.add_text_layers(pdf, doc, pages)
        pdf.save(tmp_path / "mid.pdf")
        doc.close()
    pdf, doc, sink = pikepdf.open(tmp_path / "mid.pdf"), pdfpage.open_pdf(tmp_path / "mid.pdf"), []
    assign = tag.Assigner(doc[0], pages[0])
    assign.links = []
    tag.tag_page(pdf, pdf.pages[0], pages[0], assign, 0, sink, dict.fromkeys(("text_tagged", "text_artifact", "text_orphan", "xobj_artifact"), 0), False)
    tag.build_tree(pdf, pages, [sink], "Test", "en-US", {}, list(doc))
    pdf.save(tmp_path / "out.pdf")
    got = listen.listen(tmp_path / "out.pdf")
    return [x.strip() for x in got["lines"] if not x.startswith(("--", "document:"))], got["points"]


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
@pytest.mark.parametrize("rows,got,want", [
    (BLOCK, {"kind": "pairs"}, ["CHAPTER: 902", "NUMBER: 902.09", "TITLE: Mail"]),
    (COSTS, {"kind": "blocks"}, ["Books", "81", "Films", "27", "Events", "24"]),
])
def test_what_is_no_table_is_read_as_passages(tmp_path, rows, got, want):
    pages, done = answer(tmp_path, rows, **got)
    lines, points = heard(tmp_path, pages)
    assert done == [(1, got["kind"])] and not points
    assert [" ".join(x.split()) for x in lines] == want


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
def test_a_list_in_columns_is_a_list_read_the_way_it_is_sorted(tmp_path):
    pages, _ = answer(tmp_path, CITES, kind="list", order="across")
    lines, _ = heard(tmp_path, pages)
    assert "list, 6 items" in lines[0]
    assert [x.lstrip("•- ") for x in lines if x[-1:].isdigit()] == ["12 AAC 05", "12 AAC 40", "AS 33.05", "AS 34.45", "AS 44.28", "Policy 302"]


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
def test_the_first_cell_names_its_row(tmp_path):
    pages, _ = answer(tmp_path, COSTS, kind="rows")
    lines, points = heard(tmp_path, pages)
    assert "row head: Books" in lines and not points


@pytest.mark.parametrize("rows,got", [
    (COSTS, {"kind": "list", "order": "down"}),       # figures belong to their items
    (COSTS, {"kind": "columns", "row": 9}),           # there is no such row
    ([["a", "1"], ["a", "2"]], {"kind": "rows"}),     # a name for two rows names neither
    (COSTS, {"kind": "grid"}),
])
def test_an_answer_the_table_disproves_changes_nothing(tmp_path, rows, got):
    pages, done = answer(tmp_path, rows, **got)
    assert not done and set(pages[0][0]) == {"role", "rows", "bbox"}


def test_each_table_is_asked_about_once(tmp_path, monkeypatch):
    from pdfua import run_vlm
    asked = []
    monkeypatch.setattr(run_vlm, "file_id", lambda p: "x")
    monkeypatch.setattr(tables, "ask", lambda png, e: asked.append(e) or {"kind": "rows", "row": 0, "order": None})
    page = type("Pg", (), {"png": lambda s, dpi: b""})()
    pages = [[{"role": "Table", "rows": COSTS, "header_rows": 1}, {"role": "Table", "rows": COSTS}],
             [{"role": "Table", "rows": BLOCK, "continued_from_previous": True}, {"role": "P", "text": "x"}]]
    for _ in range(2):
        assert tables.look(tmp_path / "in.pdf", tmp_path, pages, [page, page]) == []
    assert len(asked) == 2


def test_a_reply_without_an_answer_is_none():
    assert tables.parse("") is None and tables.parse('{"kind": "poem"}') is None


FORM = [["PRINT NAME", "UNIT", "LOG #"], ["", "", ""], ["1. Attach a copy. 2. Say what happened.", "Yes No", "Return within 10 days"]]


def headed(tmp_path, rows, **got):
    pages = [[{"role": "Table", "rows": rows, "header_rows": 1, "bbox": [100, 300, 900, 500]}]]
    key = f"1 {tables._key(pages[0][0])}"
    (tmp_path / "in_tables.json").write_text(json.dumps({"tables": {key: tables.parse(json.dumps(got))}}))
    return pages, tables.apply(tmp_path / "in.pdf", tmp_path, pages)


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
@pytest.mark.parametrize("kind", ["blocks", "pairs"])
def test_a_form_set_in_boxes_is_no_table_though_its_labels_look_like_heads(tmp_path, kind):
    pages, done = headed(tmp_path, FORM, kind=kind)
    lines, _ = heard(tmp_path, pages)
    assert done == [(1, kind)] and not any("table" in x or "column" in x for x in lines)
    assert [" ".join(x.split()) for x in lines] == ["PRINT NAME", "UNIT", "LOG #", *FORM[2]]


@pytest.mark.parametrize("rows,kind", [
    (FORM, "data"),
    ([["Contact", "Phone"], ["Bank", "555-0101"], ["Lawyer", "555-0102"]], "pairs"),  # a name and its value: heads help
    ([["Who", "Day", "Hours"], ["Ana", "Mon", "8"], ["Bo", "Tue", "6"]], "list"),     # with heads it was no plain list
])
def test_a_real_table_keeps_its_heads(tmp_path, rows, kind):
    pages, done = headed(tmp_path, rows, kind=kind)
    assert not done and pages[0][0]["header_rows"] == 1 and "_really" not in pages[0][0]


def test_tables_with_heads_are_asked_about_too_unless_they_go_on_over_a_page(tmp_path, monkeypatch):
    from pdfua import run_vlm
    asked = []
    monkeypatch.setattr(run_vlm, "file_id", lambda p: "x")
    monkeypatch.setattr(tables, "ask", lambda png, e: asked.append(e["rows"]) or {"kind": "data", "row": 0, "order": None})
    page = type("Pg", (), {"png": lambda s, dpi: b""})()
    pages = [[{"role": "Table", "rows": FORM, "header_rows": 1}, {"role": "P", "text": "x"}, {"role": "Table", "rows": COSTS, "header_rows": 1}],
             [{"role": "Table", "rows": BLOCK, "continued_from_previous": True}]]
    for _ in range(2):
        assert tables.look(tmp_path / "in.pdf", tmp_path, pages, [page, page]) == []
    assert asked == [FORM]


@pytest.mark.parametrize("kind", ["data", "pairs"])
def test_labels_over_one_empty_row_are_a_form(tmp_path, kind):
    pages, done = headed(tmp_path, [["Employee ID", "Last Name", "First Name"], ["", "", ""]], kind=kind)
    assert done == [(1, "pairs")]
    pages, done = headed(tmp_path, [["Name", "Age", "Relationship"], ["", "", ""], ["", "", ""]], kind="data")
    assert not done  # a list of people to be filled in


def test_labels_with_colons_in_two_columns_are_a_block_of_labels(tmp_path):
    block = [["J. Doe, Director", "DATE: 01/01/22"], ["AUTHORITY / REFERENCES:", "12 ABC 05.105"], ["SECTION:", "PAGE: 1 of 4"], ["CHAPTER: 300", "NUMBER: 304.01"]]
    assert headed(tmp_path, block, kind="pairs")[1] == [(1, "pairs")]
    assert not headed(tmp_path, [["Task", "Time"], ["Reading: the form", "5 min"], ["Writing", "10 min"], ["Sending", "2 min"]], kind="pairs")[1]


def test_a_label_or_nothing_in_the_place_of_a_head_makes_two_columns_a_form(tmp_path):
    rows = [["Request form", "REFERENCES:"], ["12 ABC 05", "XY 33.16"], ["12 ABC 06", "XY 33.30"]]
    assert headed(tmp_path, rows, kind="pairs")[1] == [(1, "pairs")]
    assert headed(tmp_path, [["What we must protect", ""], ["Who depends on us", ""]], kind="pairs")[1] == [(1, "pairs")]
    assert not headed(tmp_path, [["Step:", "Time:"], ["Read", "5 min"], ["Write", "2 min"]], kind="data")[1]


@pytest.mark.parametrize("first,second,kind", [
    ("columns", "blocks", "blocks"), ("rows", "blocks", "blocks"), ("grid", "blocks", "blocks"), ("columns", "pairs", "pairs"),
    ("columns", "data", "columns"), ("columns", None, "columns"), ("rows", "pairs", "rows")])
def test_a_table_read_without_heads_is_also_asked_whether_it_is_a_table(monkeypatch, first, second, kind):
    said = [json.dumps({"kind": first, "row": 1})] + [json.dumps({"kind": second}) if second else "no idea"] * 2
    monkeypatch.setattr("pdfua.review._call", lambda png, text: said.pop(0))
    got = tables.ask(b"", {"role": "Table", "rows": [["NAME", "UNIT", "LOG"], ["", "", ""], ["1. Did you ask?", "Yes No", ""]]})
    assert got["kind"] == kind and (kind != "columns" or got["row"] == 1)


def test_a_long_form_is_no_table_either(tmp_path):
    rows = [["NAME", "UNIT", "LOG"], *[[f"{i}. Did you ask?", "Yes No", ""] for i in range(33)]]
    assert answer(tmp_path, rows, kind="blocks")[1] == [(1, "blocks")]


@pytest.mark.parametrize("before,asked", [("P", True), ("Table", False)])
def test_a_table_goes_on_from_the_page_before_only_when_that_page_ends_in_one(tmp_path, monkeypatch, before, asked):
    from pdfua import run_vlm
    monkeypatch.setattr(run_vlm, "file_id", lambda p: "x")
    seen = []
    monkeypatch.setattr(tables, "ask", lambda png, e: seen.append(e["rows"]) or {"kind": "pairs", "row": 0, "order": None})
    first = {"role": before, "text": "Signature:"} if before == "P" else {"role": "Table", "header_rows": 1, "rows": [["Name", "Unit", "Log"], ["Ana", "B", "7"]]}
    rows = [["NAME", "UNIT", "LOG"], ["", "", ""]]
    pages = [[first, {"role": "Artifact", "text": "Page 1"}], [{"role": "Table", "header_rows": 1, "rows": rows, "continued_from_previous": True}]]

    class Page:
        def png(self, dpi):
            return b""
    tables.look(tmp_path / "in.pdf", tmp_path, pages, [Page(), Page()])
    assert (rows in seen) is asked and (tables.apply(tmp_path / "in.pdf", tmp_path, pages) == [(2, "pairs")]) is asked
