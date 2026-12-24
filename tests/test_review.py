"""The review's own checks, and that both looks at the picture must agree (no model needed)."""
from pdfua import review

ITEMS = [{"role": "H1", "text": "Annual Report"}, {"role": "P", "text": "Our Mission"},
         {"role": "P", "text": "We keep the lights on for everyone in the valley."},
         {"role": "Figure", "alt": "Logo: Valley Power", "text": ""}]


def test_check_settles_the_item_and_the_kind():
    # wrong number, right quote; and a heading cannot be "a title not tagged as a heading"
    assert review.check({"kind": "heading", "item": 3, "quote": "Our Mission"}, ITEMS)["item"] == 2
    assert review.check({"kind": "heading", "item": 1, "quote": "Annual Report"}, ITEMS)["kind"] == "not_heading"


def test_check_drops_what_the_file_disproves():
    assert review.check({"kind": "table", "item": 2, "quote": ""}, ITEMS) is None
    assert review.check({"kind": "description", "item": 1, "quote": ""}, ITEMS) is None
    assert review.check({"kind": "order", "item": 99, "quote": ""}, ITEMS) is None


def test_a_full_sentence_is_not_a_missed_title():
    items = [{"role": "P", "text": "The Detect Function helps you find and analyze possible attacks."}]
    assert review.check({"kind": "heading", "item": 1, "quote": "The Detect Function helps"}, items) is None


def _line(text, y, n):
    return [(72 + 40 * i, y, 100 + 40 * i, y + 10, w, 0, n, i) for i, w in enumerate(text.split())]


def test_unread_text_is_found_and_running_heads_are_not():
    pages = [[_line("Valley Power Report 1", 20, 0), _line("Our Mission", 100, 1), _line("Call before you dig anywhere", 300, 2)],
             [_line("Valley Power Report 2", 20, 0)]]
    skip = review.running(pages, 792)
    assert review.unread(pages[0], ITEMS, skip) == ["Call before you dig anywhere"]


def test_parse_takes_a_bare_list_and_refuses_noise():
    assert review._parse('```json\n[{"kind": "order"}]\n```') == [{"kind": "order"}]
    assert review._parse('{"problems": []}') == []
    assert review._parse("I see no problems") is None


def test_confirm_reads_the_last_word(monkeypatch):
    flag = {"kind": "description", "item": 4, "text": "Logo: Valley Power"}
    monkeypatch.setattr(review, "_call", lambda png, text: "It shows a chart, not a logo.\nNO")
    assert review.confirm(b"", flag, ITEMS)
    monkeypatch.setattr(review, "_call", lambda png, text: "The logo is there.\nYES")
    assert not review.confirm(b"", flag, ITEMS)
    monkeypatch.setattr(review, "_call", lambda png, text: "")
    assert not review.confirm(b"", flag, ITEMS)


def test_a_table_without_headers_is_always_looked_at():
    assert review.no_headers({"role": "Table", "rows": [[("TD", "a"), ("TD", "b")]] * 2})
    assert not review.no_headers({"role": "Table", "rows": [[("TH", "a"), ("TD", "b")]] * 2})


def test_line_numbers_in_the_margin_are_not_missing_text():
    assert review.unread([_line("108 Applicants", 300, 2)], [{"role": "P", "text": "studied. Applicants should discuss"}]) == []
    note = _line("6 See generally 21 CFR 201.56 for details", 300, 2)
    assert review.unread([note], [{"role": "Note", "text": "6 See generally 21 CFR 201.56 for details"}]) == []


def test_an_item_read_against_its_column_is_noticed():
    text = ["The first paragraph opens here", "Then a second paragraph follows", "After it comes the third one", "And a fourth one ends it"]
    lines = [_line(t, 100 + 50 * i, i) for i, t in enumerate(text)]
    right = [{"role": "P", "text": t} for t in text]
    assert review.out_of_step(lines, right) == []
    assert review.out_of_step(lines, [right[0], right[3], right[1], right[2]]) == [1]
    assert review.out_of_step(lines, [right[3], right[0], right[1], right[2]]) == [0]  # moved to the start
    assert review.out_of_step(lines, [right[1], right[2], right[3], right[0]]) == [3]  # or to the end


def test_one_failed_page_does_not_lose_the_review(monkeypatch, tmp_path):
    import pikepdf
    pdf = pikepdf.new()
    for _ in range(2):
        pdf.add_blank_page()
    pdf.save(tmp_path / "a.pdf")
    monkeypatch.setattr(review, "blocks", lambda path: [ITEMS, ITEMS[:3]])

    def ask(png, items, q):
        if len(items) == 3:
            raise OSError("connection lost")
        return []
    monkeypatch.setattr(review, "ask", ask)
    r = review.review(tmp_path / "a.pdf")
    assert r["pages_not_checked"] == [2] and r["problems"] == []
