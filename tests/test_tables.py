"""Tables read without heads: the model says what they are; code checks it and tags them as that."""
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


def test_only_tables_without_heads_are_asked_about_and_once(tmp_path, monkeypatch):
    from pdfua import run_vlm
    asked = []
    monkeypatch.setattr(run_vlm, "file_id", lambda p: "x")
    monkeypatch.setattr(tables, "ask", lambda png, e: asked.append(e) or {"kind": "rows", "row": 0, "order": None})
    page = type("Pg", (), {"png": lambda s, dpi: b""})()
    pages = [[{"role": "Table", "rows": COSTS}, {"role": "Table", "rows": COSTS, "header_rows": 1},
              {"role": "Table", "rows": BLOCK, "continued_from_previous": True}, {"role": "P", "text": "x"}]]
    for _ in range(2):
        assert tables.look(tmp_path / "in.pdf", tmp_path, pages, [page]) == []
    assert len(asked) == 1


def test_a_reply_without_an_answer_is_none():
    assert tables.parse("") is None and tables.parse('{"kind": "poem"}') is None
