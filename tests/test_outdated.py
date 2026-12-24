"""Which finished files a newer version would improve, and redoing them safely."""
import json

import pytest

from pdfua import jobs, outdated, worklog


@pytest.fixture
def made(tmp_path):
    src, out = tmp_path / "a.pdf", tmp_path / "out" / "a.pdf"
    out.parent.mkdir()
    src.write_bytes(b"original")
    out.write_bytes(b"finished by an old version")
    worklog.add("tag", src, out, {"made_by": {"pdfua": "0.2.0", "model": "m"}, "pages": 3, "stats": {}})
    return src, out


def _process(verdict):
    def process(pdf, out, lang, validate, progress):
        assert pdf.read_bytes() == b"original"  # never starts from the finished file
        dest = out / pdf.name
        out.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"new")
        return {"stage": "done", "verapdf": verdict, "rules": [], "dest": str(dest), "stats": {"bookmarks_added": 2},
                "made_by": {"pdfua": outdated.__version__, "model": "m"}, "pages": 3, "problems": [], "notes": []}
    return process


def test_lists_only_what_concerns_the_file(made):
    (x,) = outdated.outdated()
    assert x["redo"] and any("bookmarks" in w for w in x["why"])
    assert not any("whole document" in w for w in x["why"])  # three pages: levels are not reviewed


def test_a_file_edited_since_is_left_alone(made):
    made[1].write_bytes(b"edited by hand")
    (x,) = outdated.outdated()
    assert not x["redo"] and "changed" in x["blocked"]


def test_redo_replaces_and_is_then_up_to_date(made, monkeypatch):
    monkeypatch.setattr(jobs, "process", _process("PASS"))
    assert outdated.redo(outdated.outdated()[0])["done"]
    assert made[1].read_bytes() == b"new" and made[0].read_bytes() == b"original"
    assert outdated.outdated() == []


def test_redo_keeps_the_old_file_when_the_new_one_fails(made, monkeypatch):
    monkeypatch.setattr(jobs, "process", _process("FAIL"))
    assert not outdated.redo(outdated.outdated()[0])["done"]
    assert made[1].read_bytes() == b"finished by an old version"


def test_repaired_files_and_broken_lines_are_skipped(made):
    worklog.add("repair", made[0], made[1], {"made_by": {"pdfua": "0.2.0", "model": None}, "stats": {}})
    with open(worklog.path(), "a") as f:
        f.write("{broken\n" + json.dumps({"no": "output"}) + "\n")
    assert outdated.outdated() == []
