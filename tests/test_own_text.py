"""On a scan the words are our own invisible text: each line goes to the passage it was written for."""
import pikepdf
import pytest

from pdfua import listen, pdfpage, tag

ITEMS = ["The offender must report to the officer once a week and after every change of address",
         "A court or the board may revoke the sentence and then no credit is earned for that time",
         "Credit earned before the report was filed is kept unless the charge is later proven"]


@pytest.mark.skipif(not tag.FONT, reason="no font for the text layer")
def test_lines_of_boxes_that_overlap_stay_with_their_own_item(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(tmp_path / "in.pdf")
    # boxes read a little off: each reaches into the next, and the last has no room at all for its text
    els = [{"role": "LI", "label": f"{n}.", "level": 1, "text": t, "bbox": b} for n, t, b in
           zip((1, 2, 3), ITEMS, ([120, 100, 420, 160], [120, 118, 420, 170], [120, 150, 135, 152]))]
    els.append({"role": "Table", "header_rows": 1, "rows": [["Name", "Days"], ["Ann", ""], ["", "12"]], "bbox": [100, 300, 500, 330]})
    els.append({"role": "Artifact", "text": "Page 1 of 1", "bbox": [120, 100, 420, 160]})
    with pikepdf.open(tmp_path / "in.pdf") as pdf:
        doc = pdfpage.open_pdf(tmp_path / "in.pdf")
        tag.add_text_layers(pdf, doc, [els])
        pdf.save(tmp_path / "mid.pdf")
        doc.close()
    pdf, doc, sink = pikepdf.open(tmp_path / "mid.pdf"), pdfpage.open_pdf(tmp_path / "mid.pdf"), []
    assign = tag.Assigner(doc[0], els)
    assign.links = []
    tag.tag_page(pdf, pdf.pages[0], els, assign, 0, sink, dict.fromkeys(("text_tagged", "text_artifact", "text_orphan", "xobj_artifact"), 0), False)
    tag.build_tree(pdf, [els], [sink], "Test", "en-US", {}, list(doc))
    pdf.save(tmp_path / "out.pdf")
    page = doc[0].rect
    assert all(0 <= w[0] and w[2] <= page.width and w[3] <= page.height for w in doc[0].words())
    assert pdfpage.OWN.encode() not in pdf.pages[0].Contents.read_bytes()
    said = [x.strip() for x in listen.listen(tmp_path / "out.pdf")["lines"]]
    assert [x for x in said if x[:2] in ("1.", "2.", "3.")] == [f"{n}. {t}" for n, t in zip((1, 2, 3), ITEMS)]
    assert "Name: Ann" in said and "Days: blank" in said and "Name: blank" in said and "Days: 12" in said
    assert not any("Page 1 of 1" in x for x in said)


def test_words_that_never_reach_a_listener_are_noticed(monkeypatch):
    from pdfua import readback
    monkeypatch.setattr(readback, "walk", lambda p: [{"text": "Rules 2"}, {"text": "The board meets in May."}])
    pages = [[{"role": "LI", "text": "Rules for the election of officers and members 2"}, {"role": "P", "text": "The board meets in May."},
              {"role": "Artifact", "text": "A header that is meant to stay silent here"}]]
    assert tag.words_not_heard("x", pages) == [(1, "for the election of officers and members")]
