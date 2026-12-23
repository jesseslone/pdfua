"""The review of all headings together: applied when it fits, ignored when it does not."""
import json

import pytest
from test_failures import LINES, make_pdf, model  # noqa: F401 - fixture

from pdfua import jobs, readback


def run(tmp_path, model, answer, pages=5):  # noqa: F811
    def reply(n):
        if n > pages:
            if isinstance(answer, Exception):
                raise answer
            return answer
        return json.dumps({"elements": [
            {"role": "H1" if n == 1 else "H2" if n % 2 else "H3", "text": LINES[0], "bbox": [100, 80, 900, 105]},
            {"role": "P", "text": LINES[1], "bbox": [100, 105, 900, 130]},
            {"role": "P", "text": LINES[2], "bbox": [100, 130, 900, 155]}]})
    model.reply = reply
    st = jobs.process(make_pdf(tmp_path / "a.pdf", pages=pages), tmp_path / "out")
    assert st["stage"] == "done"
    return st, [i["role"] for i in readback.walk(st["dest"]) if i["role"] in ("H1", "H2", "H3")]


def test_levels_become_consistent(tmp_path, model):  # noqa: F811
    st, got = run(tmp_path, model, json.dumps({"headings": [[1, 1], [2, 2], [3, 2], [4, 2], [5, 2]]}))
    assert got == ["H1", "H2", "H2", "H2", "H2"] and st["stats"]["headings_reviewed"]
    calls = model.calls
    jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    assert model.calls == calls  # the saved answer is used again


def test_a_heading_is_never_removed(tmp_path, model):  # noqa: F811
    _, got = run(tmp_path, model, json.dumps({"headings": [[1, 1], [2, 0], [3, 2], [4, 2], [5, 0]]}))
    assert len(got) == 5


@pytest.mark.parametrize("answer", ["sorry", '{"headings": [[1, 1], [2, 2]]}', '{"headings": [[1,1],[2,2],[3,9],[4,2],[5,2]]}',
                                    OSError("endpoint down")])
def test_an_unusable_answer_changes_nothing(tmp_path, model, answer):  # noqa: F811
    st, got = run(tmp_path, model, answer)
    assert len(got) == 5 and not st["stats"]["headings_reviewed"] and st["stats"]["headings_changed"] == 0


def test_short_documents_are_not_reviewed(tmp_path, model):  # noqa: F811
    run(tmp_path, model, "unused", pages=4)
    assert model.calls == 4
