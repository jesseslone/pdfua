"""A plain command gives the best result it can: a page read badly is read once more, tags that came with a file
and are not good enough are replaced, and files an earlier version finished are checked again."""
import json

import pytest
from test_failures import GOOD, LINES, make_pdf, model  # noqa: F401 - a fixture
from test_recheck import _did, _pdf, site  # noqa: F401 - a fixture

from pdfua import jobs, listen, scan

EMPTY = json.dumps({"elements": []})


def _heard(path):
    return " ".join(listen.listen(path)["lines"])


def test_only_the_page_that_was_read_badly_is_read_again(tmp_path, model):  # noqa: F811
    model.reply = lambda n: EMPTY if n in (2, 3) else GOOD  # page 2, and page 2 by itself
    seen = []
    st = jobs.process(make_pdf(tmp_path / "a.pdf", pages=3), tmp_path / "out", on_update=lambda s: seen.append(s["stage"]))
    assert (st["stage"], st["problems"]) == ("done", [])
    assert _heard(st["dest"]).count(LINES[1]) == 3
    assert model.calls == 5
    assert seen.count("done") == 1 and seen[-1] == "done"  # whoever watches takes the file when it says done


def test_it_stops_after_the_second_try(tmp_path, model):  # noqa: F811
    model.reply = EMPTY
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert st["problems"] and model.calls <= 4


def test_a_page_the_model_did_not_answer_for_is_asked_for_again(tmp_path, model):  # noqa: F811
    model.reply = lambda n: OSError("busy") if n == 2 else GOOD
    st = jobs.process(make_pdf(tmp_path / "a.pdf", pages=3), tmp_path / "out")
    assert (st["stage"], st["problems"], model.calls) == ("done", [], 4)


def test_a_server_that_is_down_is_not_asked_twice(tmp_path, model):  # noqa: F811
    model.reply = OSError("connection refused")
    assert jobs.process(make_pdf(tmp_path / "a.pdf", pages=3), tmp_path / "out")["stage"] == "failed"
    assert model.calls == 2


def test_the_first_result_stays_when_the_second_is_worse(tmp_path, model):  # noqa: F811
    half = json.dumps({"elements": json.loads(GOOD)["elements"][:1]})
    model.reply = lambda n: {1: half, 2: half}.get(n, EMPTY)
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert st["stage"] == "done" and LINES[0] in _heard(st["dest"])


@pytest.mark.parametrize("rules,again", [(["7.21.4.1-1"], False), (["7.2-42"], True)])
def test_reading_again_is_for_what_a_reading_can_mend(tmp_path, model, monkeypatch, rules, again):  # noqa: F811
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []) if model.calls > 1 else ("FAIL", rules))
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert (st["verapdf"], model.calls) == (("PASS", 2) if again else ("FAIL", 1))


def _tagged(site, read, monkeypatch, repaired=("PASS", [])):  # noqa: F811
    """A folder with one file that came with tags and fails a check."""
    root, bak, calls = site
    for f in (*root.glob("*.pdf"), *bak.glob("*.pdf"), bak / ".pdfua-scan.json"):
        f.unlink()
    _pdf(root / "a.pdf", read)
    monkeypatch.setattr(jobs, "verapdf", lambda p: repaired if not calls else ("PASS", []))
    return root, bak, calls


def test_good_tags_that_came_with_a_file_are_kept(site, monkeypatch):  # noqa: F811
    root, bak, calls = _tagged(site, (0, 1, 2), monkeypatch)
    assert _did(scan.run_scan(root, bak)) == {"a.pdf": "repaired"} and not calls


@pytest.mark.parametrize("read,repaired", [((0,), ("PASS", [])), ((0, 1, 2), ("FAIL", ["7.2-42"])), ((0, 2), ("PASS", []))])
def test_tags_that_came_with_a_file_and_are_not_enough_are_replaced(site, monkeypatch, read, repaired):  # noqa: F811
    root, bak, calls = _tagged(site, read, monkeypatch, repaired)
    original = (root / "a.pdf").read_bytes()
    r = scan.run_scan(root, bak)
    assert _did(r) == {"a.pdf": "replaced"} and calls and r["files"][0]["was"]
    assert all(t in _heard(root / "a.pdf") for t in ("555-0142", "front door"))
    assert (bak / "a.pdf").read_bytes() == original


def test_tags_can_be_kept_whatever_they_are_like(site, monkeypatch):  # noqa: F811
    root, bak, calls = _tagged(site, (0,), monkeypatch)
    f = scan.run_scan(root, bak, keep_tags=True)["files"][0]
    assert not calls and f["action"] == "repaired" and any("555-0142" in n for n in f["notes"])


def test_finished_files_are_checked_again_without_being_asked(site):  # noqa: F811
    root, bak, calls = site
    assert _did(scan.run_scan(root, bak)) == {"good.pdf": "skipped", "lossy.pdf": "replaced"} and len(calls) == 1


def test_a_finished_file_that_came_with_tags_is_tagged_afresh_when_words_are_missing(site):  # noqa: F811
    root, bak, calls = site
    _pdf(bak / "lossy.pdf", (0, 2))
    man = json.loads((bak / ".pdfua-scan.json").read_text())
    man["files"]["lossy.pdf"]["original_sha256"] = scan._sha256(bak / "lossy.pdf")
    (bak / ".pdfua-scan.json").write_text(json.dumps(man))
    assert _did(scan.run_scan(root, bak))["lossy.pdf"] == "replaced" and "555-0142" in _heard(root / "lossy.pdf")


def test_repaired_tags_stay_when_new_ones_are_no_better(site, monkeypatch):  # noqa: F811
    root, bak, calls = _tagged(site, (0, 2), monkeypatch)
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []) if p.parent.name != "new" else ("FAIL", ["7.21.4.1-1"]))
    f = scan.run_scan(root, bak)["files"][0]
    assert f["action"] == "repaired" and calls and any("555-0142" in n and "7.21.4.1" in n for n in f["notes"])
    assert not (bak / ".pdfua-work").exists()
