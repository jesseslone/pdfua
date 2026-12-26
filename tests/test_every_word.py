"""Every word printed on a page is read aloud, or the file says which are not."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, listen, run_vlm

BODY = ["The visiting office is open on weekdays from nine to four.", "Every visitor signs the book at the front door first."]


@pytest.fixture
def tag(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))

    def go(pages, left_out=(), kinds=()):
        """pages: [[(x, y, text)]]; the model reads every line but those left out; kinds: those it calls decoration."""
        pdf = pikepdf.new()
        for lines in pages:
            pg = pdf.add_blank_page(page_size=(612, 792))
            pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
            pg.Contents = pdf.make_stream("".join(f"BT /F1 11 Tf {x} {y} Td ({t}) Tj ET\n" for x, y, t in lines).encode())
        pdf.save(tmp_path / "in.pdf")
        replies = iter([json.dumps({"elements": [
            {**({"role": "Artifact", "kind": "other"} if t in kinds else {"role": "P"}), "text": t,
             "bbox": [round(x / .612), round((792 - y - 10) / .792), round((x + 6 * len(t)) / .612), round((792 - y + 4) / .792)]}
            for x, y, t in lines if t not in left_out]}) for lines in pages])
        monkeypatch.setenv("PDFUA_VLM_CONCURRENCY", "1")
        monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (next(replies), {}))
        st = jobs.process(tmp_path / "in.pdf", tmp_path / "out")
        assert st["stage"] == "done", st["error"]
        return st["problems"], " ".join(listen.listen(tmp_path / "out" / "in.pdf")["lines"])
    return go


def _page(*more):
    return [(72, 700, BODY[0]), (72, 500, BODY[1]), *more]


def test_a_phone_number_the_model_left_out_is_read_where_it_stands(tag):
    problems, said = tag([_page((400, 600, "555-0142"))], left_out=["555-0142"])
    assert problems == [] and said.index(BODY[0]) < said.index("555-0142") < said.index(BODY[1])


def test_a_short_line_taken_for_decoration_is_read(tag):
    problems, said = tag([_page((300, 600, "Bring identification"))], kinds=["Bring identification"])
    assert problems == [] and "Bring identification" in said


def test_a_footer_the_model_gave_in_pieces_is_read(tag):
    pieces = [(72, 30, "Form 103"), (200, 30, "Page 1 of 1"), (300, 30, "Rev: 07/11/16")]
    problems, said = tag([_page(*pieces)], kinds=[t for *_, t in pieces])
    assert problems == [] and "Rev: 07/11/16" in said and "Page 1" not in said


def test_running_heads_and_page_numbers_stay_silent(tag):
    pages = [_page((72, 760, "Visitor rules"), (300, 30, f"Page {n} of 3")) for n in (1, 2, 3)]
    hide = ["Visitor rules", *(f"Page {n} of 3" for n in (1, 2, 3))]
    problems, said = tag(pages, kinds=hide)
    assert problems == [] and "Visitor rules" not in said and "of 3" not in said


@pytest.mark.parametrize("words, held", [("555-0142", True), ("Bring one form of identification", True), ("welcome", False)])
def test_what_still_is_not_read_is_reported(monkeypatch, words, held):
    """A number, or a handful of words, holds the file back; a word or two is listed."""
    st = {"stage": "done", "stats": {"text_tagged": 100, "text_orphan": 0, "words_lost": [(2, words)]}}
    assert any(words in p and "page 2" in p for p in jobs.problems(st)) == held


def test_unreadable_text_that_was_replaced_does_not_count(tmp_path):
    """Letters a file calls by wrong names get a readable copy over them: the copy is what is read."""
    from pdfua import everyword
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    pg.Contents = pdf.make_stream(b"/Artifact BMC BT /F1 12 Tf 72 700 Td (7KH RIILFH LV RSHQ) Tj ET EMC\n"
                                  b"/P <</MCID 0>> BDC BT 3 Tr /F1 12 Tf 72 700 Td (The office is open) Tj ET EMC")
    el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=0, Pg=pg.obj))
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=el))
    pdf.save(tmp_path / "a.pdf")
    assert everyword.lost(tmp_path / "a.pdf") == []


def test_a_sentence_that_runs_over_the_page_is_read_once(tag):
    """Its last line starts with a number and ends as other lines of the page before do."""
    a = [(72, 700, BODY[0]), (72, 600, "July 2017 Issue"), (72, 100, "The best of all is in the paper of October")]
    b = [(72, 700, "2018 Issue"), (72, 600, BODY[1])]
    problems, said = tag([a, b])
    assert problems == [] and "2018 Issue" in said


def test_narrow_gaps_between_words_are_heard(tmp_path):
    """Justified text moved apart by a little less than a quarter of the type size, without space characters."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/Times-Roman"))))
    pg.Contents = pdf.make_stream(b"/P <</MCID 0>> BDC BT /F1 12 Tf 72 700 Td [(When) -239.8 (should) -230 (we) -245.9 (inter) 12 (v) 25 (iew) -40 (A) 130 (V)] TJ ET EMC")
    el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=0, Pg=pg.obj))
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=el))
    pdf.save(tmp_path / "a.pdf")
    from pdfua import readback
    assert readback.walk(tmp_path / "a.pdf")[0]["text"] == "When should we interviewAV"


def test_letters_set_one_by_one_are_no_lost_words(tmp_path):
    """The label up the side of a chart, a letter at a time: the picture's description stands for it."""
    from pdfua import everyword
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    up = "\n".join(f"BT /F1 9 Tf 50 {300 + 14 * i} Td ({c}) Tj ET" for i, c in enumerate("Population"))
    pg.Contents = pdf.make_stream(f"/Artifact BMC {up} EMC /P <</MCID 0>> BDC BT /F1 12 Tf 72 700 Td (The office is open) Tj ET EMC".encode())
    el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=0, Pg=pg.obj))
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=el))
    pdf.save(tmp_path / "a.pdf")
    assert everyword.lost(tmp_path / "a.pdf") == []


def test_labels_the_picture_s_description_says_are_not_lost(tmp_path):
    from pdfua import everyword
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    pg.Contents = pdf.make_stream(b"/Artifact BMC BT /F1 12 Tf 72 500 Td (Motor Vehicle) Tj 200 0 Td (Weapons) Tj ET EMC\n"
                                  b"/Figure <</MCID 0>> BDC 72 520 40 90 re f EMC")
    top = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document))
    top.K = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Figure, K=0, Pg=pg.obj, P=top, Alt="Bar chart. Motor Vehicle: 34; Property: 12"))
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=top))
    pdf.save(tmp_path / "a.pdf")
    assert [t for *_, t in everyword.lost(tmp_path / "a.pdf")] == ["Weapons"]


def test_a_word_here_and_there_does_not_hold_a_long_document():
    st = {"stage": "done", "stats": {"text_tagged": 900, "text_orphan": 0, "words_lost": [(p, "north") for p in range(1, 9)]}}
    assert jobs.problems(st) == []


def test_pieces_of_formulas_are_not_taken_for_lost_words(tmp_path):
    """A formula is written in another way than it is read; its pieces make no paragraphs of their own."""
    from pdfua import everyword
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    show = lambda y, t: f" BT /F1 12 Tf 72 {y} Td ({t}) Tj ET "  # noqa: E731
    pg.Contents = pdf.make_stream(("/P <</MCID 0>> BDC " + show(500, "The inequality of the first lemma then follows from") + " EMC /Artifact BMC "
                                   + show(480, "10l+m") + show(460, "\\(d1-d2\\)10l") + show(440, "z\\)s") + show(420, "Call 555-0142") + show(400, "8/20")
                                   + show(380, "\\(online\\)") + " EMC").encode())
    top = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document))
    top.K = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=0, Pg=pg.obj, P=top))
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=top))
    pdf.save(tmp_path / "a.pdf")
    assert [t for *_, t in everyword.lost(tmp_path / "a.pdf")] == ["Call 555-0142", "8/20", "(online)"]
