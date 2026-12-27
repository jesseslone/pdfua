"""A page of a form that was read as one table is read again, told that its boxes are only layout."""
import json

import pytest
from test_failures import make_pdf, model  # noqa: F401 - a fixture

from pdfua import jobs, listen, tables

LINES = ["Heading One", "The quick brown fox jumps over the lazy dog today.", "Clause 7: the penalty is 500 dollars."]
TABLE = json.dumps({"elements": [{"role": "Table", "header_rows": 1, "bbox": [90, 70, 910, 160],
                                  "rows": [[LINES[0], ""], [LINES[2], ""], [LINES[1], ""], ["", ""]]}]})
FORM = json.dumps({"elements": [{"role": "H1", "text": LINES[0], "bbox": [100, 80, 900, 105]}, {"role": "P", "text": LINES[1], "bbox": [100, 105, 900, 130]},
                                {"role": "P", "text": LINES[2], "bbox": [100, 130, 900, 155]}]})
SHORT = json.dumps({"elements": json.loads(FORM)["elements"][:1]})


@pytest.mark.parametrize("second,read", [(FORM, True), (SHORT, False), (TABLE, False), ("no", False)])
def test_a_form_read_as_a_table_is_read_again(tmp_path, model, monkeypatch, second, read):  # noqa: F811
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    monkeypatch.setattr(tables, "ask", lambda png, e: {"kind": "blocks", "row": 0, "order": None})
    monkeypatch.setattr("pdfua.proofread.ask", lambda *a, **k: None, raising=False)
    said = []

    def reply(n):
        said.append(n)
        return TABLE if n == 1 else second
    model.reply = reply
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    heard = [x for x in listen.listen(st["dest"])["lines"] if any(t in x for t in LINES) and not x.startswith("document")]
    assert not any("table" in x or "column" in x for x in listen.listen(st["dest"])["lines"])
    assert (heard == [f"heading level 1: {LINES[0]}", *LINES[1:]]) is read
    assert all(any(t in x for x in heard) for t in LINES)
