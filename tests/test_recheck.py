"""`scan` after an update: finished files are checked for words nobody reads, without the model; only those are done again."""
import json

import pikepdf
import pytest
from pikepdf import Dictionary, Name

from pdfua import __version__, jobs, listen, run_vlm, scan

LINES = [(72, 700, "The visiting office is open on weekdays from nine to four."), (400, 600, "555-0142"),
         (72, 500, "Every visitor signs the book at the front door first.")]


def _pdf(path, read=None):
    """The page; read: the numbers of the lines its tags give to a screen reader (None: it has no tags)."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    ops = []
    for i, (x, y, t) in enumerate(LINES):
        show = f"BT /F1 11 Tf {x} {y} Td ({t}) Tj ET"
        ops.append(show if read is None else f"/P <</MCID {i}>> BDC {show} EMC" if i in read else f"/Artifact BMC {show} EMC")
    pg.Contents = pdf.make_stream("\n".join(ops).encode())
    if read is not None:
        top = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document))
        top.K = pikepdf.Array([pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=i, Pg=pg.obj, P=top)) for i in read])
        pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=top))
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.save(path)


def _state(path):
    with pikepdf.open(path) as pdf:
        return ("tagged" if "/StructTreeRoot" in pdf.Root else "untagged"), []


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A folder an earlier version finished: one file reads everything, the other leaves out a phone number."""
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    monkeypatch.setattr(scan, "tag_state", _state)
    monkeypatch.setattr(scan.shutil, "which", lambda _: "/bin/true")
    root, bak = tmp_path / "in", tmp_path / "bak"
    files = {}
    for name, read in (("good.pdf", (0, 1, 2)), ("lossy.pdf", (0, 2))):
        _pdf(root / name, read)
        _pdf(bak / name)
        files[name] = {"sha256": scan._sha256(root / name), "original_sha256": scan._sha256(bak / name), "state": "remediated", "pdfua": "0.3.5"}
    (bak / ".pdfua-scan.json").write_text(json.dumps({"root": str(root), "files": files}))
    calls = []
    els = [{"role": "P", "text": t, "bbox": [round(x / .612), round((792 - y - 10) / .792), round((x + 6 * len(t)) / .612), round((792 - y + 4) / .792)]}
           for x, y, t in LINES]

    def call(content, max_tokens=0):
        calls.append(1)
        return json.dumps({"elements": els}), {}
    monkeypatch.setattr(run_vlm, "call", call)
    return root, bak, calls


def _did(r):
    return {f["file"]: f["action"] for f in r["files"]}


def test_only_the_file_that_lost_something_is_done_again(site):
    root, bak, calls = site
    good, original = (root / "good.pdf").read_bytes(), (bak / "lossy.pdf").read_bytes()
    r = scan.run_scan(root, bak, recheck=True)
    assert _did(r) == {"good.pdf": "skipped", "lossy.pdf": "replaced"} and len(calls) == 1
    assert "555-0142" in " ".join(listen.listen(root / "lossy.pdf")["lines"])
    assert (root / "good.pdf").read_bytes() == good and (bak / "lossy.pdf").read_bytes() == original
    assert json.loads((bak / ".pdfua-scan.json").read_text())["files"]["lossy.pdf"]["pdfua"] == __version__
    assert _did(scan.run_scan(root, bak, recheck=True)) == {"good.pdf": "skipped", "lossy.pdf": "skipped"} and len(calls) == 1


def test_finished_files_can_be_left_alone(site):
    root, bak, calls = site
    assert set(_did(scan.run_scan(root, bak, recheck=False)).values()) == {"skipped"} and not calls


def test_a_dry_run_says_what_was_lost_and_changes_nothing(site):
    root, bak, calls = site
    before = (root / "lossy.pdf").read_bytes()
    f = next(f for f in scan.run_scan(root, bak, dry_run=True, recheck=True)["files"] if f["file"] == "lossy.pdf")
    assert f["action"] == "would redo" and "555-0142" in f["why"] and not calls and (root / "lossy.pdf").read_bytes() == before


def test_a_finished_file_stays_when_doing_it_again_fails(site, monkeypatch):
    root, bak, _ = site
    before = (root / "lossy.pdf").read_bytes()
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("FAIL", ["7.1-1"]))
    f = next(f for f in scan.run_scan(root, bak, recheck=True)["files"] if f["file"] == "lossy.pdf")
    assert "555-0142" in f["why"] and (root / "lossy.pdf").read_bytes() == before
    assert json.loads((bak / ".pdfua-scan.json").read_text())["files"]["lossy.pdf"]["state"] == "remediated"


def test_without_its_original_a_file_is_only_reported(site):
    root, bak, calls = site
    (bak / "lossy.pdf").unlink()
    f = next(f for f in scan.run_scan(root, bak, recheck=True)["files"] if f["file"] == "lossy.pdf")
    assert f["action"] == "skipped" and "555-0142" in f["why"] and not calls
