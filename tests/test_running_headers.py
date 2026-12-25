"""A boxed header of several rows, printed on every page, is silent rightly, however the model words it."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import jobs, readback, run_vlm

HEAD = ["SECTION: Food Service", "PAGE: Page {n} of 3", "CHAPTER: 805", "NUMBER: 805.02", "TYPE: Public", "TITLE: Food Service Safety And Sanitation In All Kitchens"]
BODY = ["Meals are cooked by trained staff who wash their hands before every shift and wear clean clothes.",
        "Each kitchen keeps a written record of the temperature of its cold rooms for a full year afterwards.",
        "Visitors enter a kitchen only with leave from the manager on duty and never while food is prepared."]
LAST = "The manager signs this page and keeps one copy of it in the office."
ROWS = [[h.split(": ")[0] + ":", h.split(": ")[1].format(n=1)] for h in HEAD]


def _read(pages, tmp_path, monkeypatch):
    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    for n in range(len(pages)):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=font))
        lines = [h.format(n=n + 1) for h in HEAD] + [BODY[n], LAST]
        pg.Contents = pdf.make_stream("".join(f"BT /F1 10 Tf 60 {750 - 16 * i - (30 if i > 5 else 0)} Td ({t}) Tj ET\n" for i, t in enumerate(lines)).encode())
    pdf.save(tmp_path / "p.pdf")
    replies = iter(pages)
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    monkeypatch.setattr(run_vlm, "call", lambda content, max_tokens=0: (json.dumps({"elements": next(replies)}), {}))
    st = jobs.process(tmp_path / "p.pdf", tmp_path / "out")
    assert st["stage"] == "done", st["error"]
    return st


def _body(n):
    return {"role": "P", "text": BODY[n], "bbox": [90, 200, 950, 220]}


def _last():
    return {"role": "P", "text": LAST, "bbox": [90, 221, 950, 240]}


def _art(text, box=None):
    return {"role": "Artifact", "kind": "header", "text": text, **({"bbox": box} if box else {})}


def _head(n):
    return _art(" ".join(x.format(n=n) for x in HEAD), [90, 40, 900, 165])


def test_a_header_worded_differently_on_each_page_is_a_header(tmp_path, monkeypatch):
    h = [x.format(n=2) for x in HEAD]
    pages = [[{"role": "Table", "bbox": [90, 40, 900, 165], "rows": ROWS}, _body(0), _last()],
             [_art(" ".join(h)), _body(1), _last()],                                                 # without its place
             [_art("\n".join([h[0], h[2], h[3], h[1], *h[4:]]), [90, 40, 900, 165]), _body(2), _last()]]  # in another order
    assert _read(pages, tmp_path, monkeypatch)["problems"] == []


def test_a_header_read_as_a_table_on_the_only_other_page(tmp_path, monkeypatch):
    pages = [[{"role": "Table", "bbox": [90, 40, 900, 165], "rows": ROWS}, _body(0), _last()], [_art(_head(2)["text"]), _body(1), _last()]]
    assert _read(pages, tmp_path, monkeypatch)["problems"] == []


@pytest.mark.parametrize("box", [None, [90, 200, 950, 220]])
def test_a_silenced_paragraph_is_read_or_reported(tmp_path, monkeypatch, box):
    pages = [[_head(1), _body(0), _last()], [_head(2), _art(BODY[1], box), _last()], [_head(3), _body(2), _last()]]
    got = _read(pages, tmp_path, monkeypatch)["problems"]
    said = " ".join(x["text"] or "" for x in readback.walk(tmp_path / "out" / "p.pdf"))
    assert BODY[1] in said or any("page 2" in p for p in got)


def test_a_page_that_is_all_table_is_not_mostly_header(tmp_path, monkeypatch):
    head = " ".join(x for x in HEAD if "PAGE" not in x)
    pages = [[_art(head), {"role": "Table", "bbox": [90, 40, 950, 240], "header_rows": 0, "header_cols": 0,
                           "rows": [["Page", f"Page {n + 1} of 3"], [BODY[n], LAST]]}] for n in range(3)]
    assert _read(pages, tmp_path, monkeypatch)["problems"] == []
