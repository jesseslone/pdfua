"""Which rows of a table are its head, and one-word page titles."""
from pdfua import post, tag


def heads(rows, head=1):
    e = {"role": "Table", "rows": [list(r) for r in rows], "header_rows": head}
    post.table_heads([e])
    return e["header_rows"], len(e["rows"])


def test_a_title_row_is_followed_by_the_names_of_the_columns():
    assert heads([["Spending"], ["Item", "Number", "Year"], ["Visit", "963", "2028"], ["Drug", "121", "2028"]]) == (2, 4)


def test_column_names_over_two_rows_are_one_head():
    rows = [["Register"], ["ID", "Current", "", "Owner", "Status"], ["", "Likelihood", "Impact", "", ""],
            ["1", "", "", "", ""], ["2", "", "", "", ""]]
    assert heads(rows) == (3, 5)


def test_a_row_of_data_under_a_group_name_stays_data():
    assert heads([["Week one"], ["Monday", "Open", "Closed"], ["Tuesday", "Open", "Closed"], ["Friday", "Shut", "Open"]]) == (1, 4)
    assert heads([["Group"], ["Smith", "25", "Yes"], ["Jones", "31", "No"], ["Hall", "44", "No"]]) == (1, 4)
    assert heads([["Item", "Number", "Year"], ["Visit", "", ""], ["Drug", "", ""], ["Bed", "", ""]]) == (1, 4)


def test_an_empty_first_row_is_no_head():
    assert heads([["", "", ""], ["Price", "$1", "$2"], ["Tax", "$3", "$4"]]) == (0, 2)
    assert heads([["", "", ""], ["", "", ""]]) == (1, 2)


def test_a_one_word_page_title(monkeypatch):
    class Pg:
        def __init__(s, *words): s.w = words
        def styled_words(s): return [*s.w] + [("body", 10, False, 5, 5)] * 50
    big = lambda t: (t, 30, True, 1, 1)
    pgs = [Pg(), Pg(big("PROTECT")), Pg(big("IDENTIFY"), ("Identify", 10, False, 5, 9)), Pg(("DRAFT", 10, False, 1, 1))]
    monkeypatch.setattr(tag.pdfpage, "open_pdf", lambda p: pgs)
    monkeypatch.setattr(tag.headings, "_style", lambda pg, e, sp: (sp[0][1], False))
    head = lambda t: {"role": "Artifact", "kind": "header", "text": t}
    one, small = head("IDENTIFY"), head("DRAFTS")
    p = [[{"role": "H1", "text": "The guide"}, {"role": "TOCI", "text": "Identify the assets 3"}],
         [{"role": "H1", "text": "PROTECT"}], [one], [small]]
    assert tag.page_titles(p, "x.pdf", least=2) == 1
    assert one["role"] == "H1" and small["role"] == "Artifact"  # like the other titles of its size
