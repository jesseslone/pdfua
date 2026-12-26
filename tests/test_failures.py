"""A failed or useless model reply must never look like a finished document."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import cli, jobs, listen, run_vlm, scan, serve

LINES = ["Heading One", "The quick brown fox jumps over the lazy dog today.", "Clause 7: the penalty is 500 dollars."]
GOOD = json.dumps({"doc_title": "Heading One", "elements": [
    {"role": "H1", "text": LINES[0], "bbox": [100, 80, 900, 105]},
    {"role": "P", "text": LINES[1], "bbox": [100, 105, 900, 130]},
    {"role": "P", "text": LINES[2], "bbox": [100, 130, 900, 155]}]})
HIDDEN = json.dumps({"elements": [{"role": "Artifact", "kind": "other", "text": " ".join(LINES), "bbox": [90, 70, 910, 160]}]})


def make_pdf(path, pages=1, extra="", sig=False):
    pdf = pikepdf.new()
    for _ in range(pages):
        pg = pdf.add_blank_page(page_size=(612, 792))
        font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=font))
        ops = "".join(f"BT /F1 12 Tf 72 {792 - 75 - 20 * i} Td ({t}{extra}) Tj ET\n" for i, t in enumerate(LINES))
        pg.Contents = pdf.make_stream(ops.encode())
    if sig:
        s = pdf.make_indirect(Dictionary(Type=Name.Sig, ByteRange=Array([0, 1, 2, 3])))
        pdf.Root.AcroForm = Dictionary(SigFlags=3, Fields=Array([pdf.make_indirect(Dictionary(FT=Name.Sig, V=s))]))
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.save(path)
    return path


@pytest.fixture
def model(monkeypatch):
    """Replace the endpoint: set .reply to a string, or to a function of the call number."""
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "0")  # its calls are counted in test_proofread
    class M:
        reply, calls = GOOD, 0

        def __call__(self, content, max_tokens=0):
            self.calls += 1
            r = self.reply(self.calls) if callable(self.reply) else self.reply
            if isinstance(r, Exception):
                raise r
            return r, {}
    m = M()
    monkeypatch.setattr(run_vlm, "call", m)
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))  # veraPDF passes files with nothing in them
    return m


def test_good_reply_is_clean(tmp_path, model):
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert (st["stage"], st["problems"], jobs.coverage(st["stats"])) == ("done", [], 1.0)


@pytest.mark.parametrize("reply", [OSError("connection refused"), "I cannot help with that.", "", None, '{"elements": null}'])
def test_unusable_replies_fail_and_write_nothing(tmp_path, model, reply):
    model.reply = reply
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert st["stage"] == "failed" and "page 1" in st["error"]
    assert not (tmp_path / "out/a.pdf").exists()


def test_failure_midway_fails_then_resumes(tmp_path, model):
    src = make_pdf(tmp_path / "a.pdf", pages=3)
    model.reply = lambda n: GOOD if n not in (2, 4) else OSError("down")
    st = jobs.process(src, tmp_path / "out")
    assert st["stage"] == "failed" and "page 2 of 3" in st["error"]
    model.reply, model.calls = GOOD, 0
    assert jobs.process(src, tmp_path / "out")["stage"] == "done"
    assert model.calls == 1


def test_a_dead_endpoint_is_not_retried_on_every_page(tmp_path, model):
    model.reply = OSError("down")
    jobs.process(make_pdf(tmp_path / "a.pdf", pages=9), tmp_path / "out")
    assert model.calls == 2


def _heard(path):
    return " ".join(listen.listen(path)["lines"][1:])  # (the first is the title)


def test_text_all_marked_as_decoration_is_read(tmp_path, model):
    model.reply = HIDDEN
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert st["problems"] == [] and all(t in _heard(tmp_path / "out" / "a.pdf") for t in LINES)


PARTLY_HIDDEN = json.dumps({"elements": [
    {"role": "H1", "text": LINES[0], "bbox": [100, 80, 900, 105]},
    {"role": "Artifact", "kind": "header", "text": " ".join(LINES[1:]), "bbox": [100, 105, 900, 155]}]})


def test_body_text_called_a_header_is_a_problem(tmp_path, model):
    model.reply = PARTLY_HIDDEN
    # repeated on every page like a real header, but it is most of the page
    st = jobs.process(make_pdf(tmp_path / "a.pdf", pages=3), tmp_path / "out")
    assert any("header, footer or decoration" in p for p in st["problems"])
    # on one page only: called a header it is restored as a paragraph, and so it is when called decoration
    st = jobs.process(make_pdf(tmp_path / "b.pdf"), tmp_path / "out")
    assert st["problems"] == [] and st["stats"]["text_tagged"] == 3
    model.reply = PARTLY_HIDDEN.replace('"header"', '"other"')
    st = jobs.process(make_pdf(tmp_path / "c.pdf"), tmp_path / "out")
    assert st["problems"] == [] and all(t in _heard(tmp_path / "out" / "c.pdf") for t in LINES)


def test_a_decorative_page_is_not_a_problem(tmp_path, model):
    src = make_pdf(tmp_path / "a.pdf", pages=2)
    with pikepdf.open(src, allow_overwriting_input=True) as p:
        p.pages[0].Contents = p.make_stream(b"0 0 1 rg 0 300 612 200 re f")
        p.save(src)
    deco = json.dumps({"elements": [{"role": "Artifact", "kind": "other", "text": "", "bbox": [0, 300, 1000, 600]}]})
    model.reply = lambda n: deco if n == 1 else GOOD
    assert jobs.process(src, tmp_path / "out")["problems"] == []


def test_cut_off_reply_is_reported(tmp_path, model):
    model.reply = GOOD[: GOOD.rfind("{")]
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert any("cut off" in p for p in st["problems"])
    assert any("cut off" in p for p in jobs.process(tmp_path / "a.pdf", tmp_path / "out")["problems"])  # and from the saved reading


def test_readings_belong_to_one_file(tmp_path, model):
    jobs.process(make_pdf(tmp_path / "a/r.pdf"), tmp_path / "out")
    model.reply = OSError("down")
    assert jobs.process(make_pdf(tmp_path / "b/r.pdf", extra=" changed"), tmp_path / "out")["stage"] == "failed"


def test_input_is_never_overwritten(tmp_path, model):
    src = make_pdf(tmp_path / "a.pdf")
    before = src.read_bytes()
    assert jobs.process(src, tmp_path)["stage"] == "failed"
    assert src.read_bytes() == before


def test_same_names_are_refused(tmp_path, model):
    a, b = make_pdf(tmp_path / "a/r.pdf"), make_pdf(tmp_path / "b/r.pdf")
    with pytest.raises(SystemExit, match="same name"):
        cli.main(["tag", str(a), str(b), "--out", str(tmp_path / "out")])


def test_json_output_with_parallel_documents(tmp_path, model, capsys):
    for i in range(6):
        make_pdf(tmp_path / f"in/d{i}.pdf", pages=i + 1)
    with pytest.raises(SystemExit) as e:
        cli.main(["tag", str(tmp_path / "in"), "--out", str(tmp_path / "out"), "--jobs", "6", "--json"])
    got = json.loads(capsys.readouterr().out)
    assert e.value.code == 0
    assert [g["stats"]["text_tagged"] for g in got] == [3 * (i + 1) for i in range(6)]


@pytest.mark.parametrize("reply,action", [(GOOD, "replaced"), (HIDDEN, "replaced"), (PARTLY_HIDDEN, "replaced"),
                                          (json.dumps({"elements": []}), "kept original"), ("no", "failed")])
def test_scan_replaces_only_good_results(tmp_path, model, monkeypatch, reply, action):
    monkeypatch.setattr(scan.shutil, "which", lambda _: "/bin/true")
    src = make_pdf(tmp_path / "in/a.pdf", pages=2)
    before = src.read_bytes()
    model.reply = reply
    r = scan.run_scan(tmp_path / "in", tmp_path / "bak")["files"][0]
    assert r["action"] == action, r
    if action != "replaced":
        assert src.read_bytes() == before
    else:
        assert src.read_bytes() != before and (tmp_path / "bak/a.pdf").read_bytes() == before
        assert all(_heard(src).count(t) >= 2 for t in LINES)  # what was called decoration too, on both pages
        scan.run_restore(tmp_path / "in", tmp_path / "bak")
        assert src.read_bytes() == before


def test_signed_and_restricted_originals(tmp_path, model, monkeypatch):
    monkeypatch.setattr(scan.shutil, "which", lambda _: "/bin/true")
    make_pdf(tmp_path / "in/signed.pdf", sig=True)
    with pikepdf.open(make_pdf(tmp_path / "x.pdf")) as p:
        p.save(tmp_path / "in/locked.pdf", encryption=pikepdf.Encryption(owner="o", user=""))
    assert jobs.protection(tmp_path / "in/signed.pdf") == ["signed"]
    assert jobs.protection(tmp_path / "in/locked.pdf") == ["restricted"]
    files = scan.run_scan(tmp_path / "in", tmp_path / "bak")["files"]
    assert [f["action"] for f in files] == ["kept original"] * 2
    assert jobs.process(tmp_path / "in/signed.pdf", tmp_path / "out")["notes"] == [jobs.LOSS["signed"]]


def test_server_refuses_other_sites(tmp_path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(serve.Jobs(tmp_path, "auto", 1)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"

    def status(method="GET", path="/api/jobs", **headers):
        req = urllib.request.Request(base + path, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        assert status() == 200
        assert status(Host="evil.example") == 403
        assert status("POST", "/api/settings?concurrency=2", Origin="http://evil.example") == 403
        assert status("POST", "/api/settings?concurrency=2", Origin=base) == 200
    finally:
        httpd.shutdown()


def test_scan_without_a_font_fails_instead_of_losing_text(tmp_path, model, monkeypatch):
    from pdfua import tag
    monkeypatch.setattr(tag, "FONT", None)
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(tmp_path / "scan.pdf")
    st = jobs.process(tmp_path / "scan.pdf", tmp_path / "out")
    assert st["stage"] == "failed" and "font" in st["error"]


def test_attachment_names_and_hidden_ocr_fonts():
    from pdfua import tag
    pdf = pikepdf.new()
    spec = pdf.make_indirect(Dictionary(Type=Name.Filespec, F=pikepdf.String("a.txt"), EF=Dictionary(F=pdf.make_stream(b"x"))))
    desc = pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, FontName=Name.HiddenHorzOCR, FontFile3=pdf.make_stream(b"")))
    cid = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.CIDFontType0, BaseFont=Name.HiddenHorzOCR, FontDescriptor=desc))
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type0, BaseFont=Name.HiddenHorzOCR,
                                        Encoding=Name("/Identity-H"), DescendantFonts=Array([cid])))
    pdf.Root.Keep = Array([spec, font])
    assert tag.fix_filespecs(pdf) == 1 and str(spec.UF) == "a.txt"
    assert tag.fix_hidden_ocr_fonts(pdf) == 1
    assert "/FontFile2" in desc and "/FontFile3" not in desc and cid.CIDToGIDMap.read_bytes()[:4] == b"\0\1\0\1"


def test_scan_keeps_readings_of_a_failed_file(tmp_path, model, monkeypatch):
    monkeypatch.setattr(scan.shutil, "which", lambda _: "/bin/true")
    make_pdf(tmp_path / "in/a.pdf", pages=3)
    model.reply = lambda n: GOOD if n not in (3, 4) else OSError("down")
    assert scan.run_scan(tmp_path / "in", tmp_path / "bak")["files"][0]["action"] == "failed"
    model.reply, model.calls = GOOD, 0
    assert scan.run_scan(tmp_path / "in", tmp_path / "bak")["files"][0]["action"] == "replaced"
    assert model.calls == 1 and not (tmp_path / "bak/.pdfua-work").exists()


def test_a_new_version_retries_a_kept_file_without_reading_it_again(tmp_path, model, monkeypatch):
    monkeypatch.setattr(scan.shutil, "which", lambda _: "/bin/true")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("FAIL", ["7.1-3"]))
    make_pdf(tmp_path / "in/a.pdf", pages=3)
    again = lambda: (setattr(model, "calls", 0), scan.run_scan(tmp_path / "in", tmp_path / "bak")["files"][0]["action"], model.calls)[1:]
    assert again() == ("kept original", 3)
    assert again() == ("kept original", 3)  # the same version: another reading is the only thing that can help
    monkeypatch.setattr(scan, "__version__", "99.0")
    monkeypatch.setattr(jobs, "verapdf", lambda p: ("PASS", []))
    assert again() == ("replaced", 0)       # a fix in pdfua needs no new reading
    assert not (tmp_path / "bak/.pdfua-work").exists()


def test_a_short_hidden_sentence_is_read(tmp_path, model):
    model.reply = json.dumps({"elements": json.loads(GOOD)["elements"][:2] + [
        {"role": "Artifact", "kind": "other", "text": LINES[2], "bbox": [100, 130, 900, 155]}]})
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert st["problems"] == [] and LINES[2] in _heard(tmp_path / "out" / "a.pdf")


def _marks(path):
    with pikepdf.open(path) as p, p.open_outline() as o:
        def walk(items):
            return [(i.title, walk(i.children)) for i in items]
        return walk(o.root)


def test_bookmarks_follow_the_headings(tmp_path, model):
    def page(i):
        els = [{"role": "H1", "text": LINES[0], "bbox": [100, 80, 900, 105]}] if i == 1 else \
              [{"role": "H2", "text": LINES[0], "bbox": [100, 80, 900, 105]}]
        return json.dumps({"elements": els + [
            {"role": "H3" if i == 2 else "P", "text": LINES[1], "bbox": [100, 105, 900, 130]},
            {"role": "P", "text": LINES[2], "bbox": [100, 130, 900, 155]}]})
    model.reply = page
    src = make_pdf(tmp_path / "a.pdf", pages=2)
    st = jobs.process(src, tmp_path / "out")
    assert _marks(st["dest"]) == [(LINES[0], [(LINES[0], [(LINES[1], [])])])] and st["stats"]["bookmarks_added"] == 3
    with pikepdf.open(st["dest"]) as p, p.open_outline() as o:
        d = o.root[0].children[0].destination
        assert d[0].objgen == p.pages[1].objgen and 700 < float(d[3]) <= 792


def test_the_authors_bookmarks_are_kept(tmp_path, model):
    src = make_pdf(tmp_path / "a.pdf", pages=2)
    with pikepdf.open(src, allow_overwriting_input=True) as p:
        with p.open_outline() as o:
            o.root.append(pikepdf.OutlineItem("Mine", 1))
        p.save(src)
    st = jobs.process(src, tmp_path / "out")
    assert _marks(st["dest"]) == [("Mine", [])] and st["stats"]["bookmarks_added"] == 0


def test_a_bare_list_of_elements_is_a_reading():
    from pdfua import post
    one = '[{"role": "P", "text": "Only one."}]'
    assert post.load(one) == (None, [{"role": "P", "text": "Only one."}])
    assert len(post.load('```json\n[{"role": "H1", "text": "A"}, {"role": "P", "text": "[b]"}]\n```')[1]) == 2
    assert post.load('{"doc_title": "T", "elements": []}') == ("T", [])


class _Page:
    def __init__(self, text):
        self._t = text

    def text(self):
        return self._t

    def png(self, dpi=150):
        return b"png"


def test_a_reading_of_the_previous_page_is_noticed():
    from pdfua.run_vlm import of_previous_page
    a = "alpha bravo charlie delta echoes foxtrot golfing hotel india juliet kilogram limas mikes november oscar papas"
    b = "quebec romeo sierra tango uniform victor whiskey xrays yankee zulus amber beige coral denim ebony fuchsia"
    els = [{"role": "P", "text": a}]
    assert of_previous_page(els, _Page(b), _Page(a))
    assert not of_previous_page(els, _Page(a), _Page(b))
    assert not of_previous_page(els, _Page(a), _Page(a))  # a page that repeats the one before
    assert of_previous_page(els, _Page(""), _Page(""), els)  # scans: the same reading twice
    assert not of_previous_page([{"role": "P", "text": b}], _Page(""), _Page(""), els)


def test_a_reply_cut_off_on_the_way_is_asked_again(monkeypatch):
    import http.client
    from pdfua import run_vlm
    tries = []

    def post(body):
        tries.append(1)
        if len(tries) == 1:
            raise http.client.IncompleteRead(b"half", 100)
        return {"choices": [{"message": {"content": "whole"}}]}
    monkeypatch.setattr(run_vlm, "_BASE", "http://x/v1")
    monkeypatch.setattr(run_vlm, "MODEL", "m")
    monkeypatch.setattr(run_vlm, "_post", post)
    monkeypatch.setattr(run_vlm.time, "sleep", lambda s: None)
    assert run_vlm._call("hi")[0] == "whole" and len(tries) == 2


def test_a_reading_that_skipped_a_column_is_asked_again(monkeypatch, tmp_path):
    from pdfua import run_vlm
    left = [f"The left column says something about subject number {w} today" for w in ("one", "two", "three", "four", "five")]
    right = [f"Another passage explains details concerning topic {w} instead" for w in ("red", "blue", "green", "white", "black")]

    class Page:
        class rect:
            width, height = 600, 800

        def words(self):
            return [(50 + 10 * k, 50 * n, 58 + 10 * k, 50 * n + 9, w, 0, n, k)
                    for n, t in enumerate(left + right, 1) for k, w in enumerate(t.split())]
    whole = [{"role": "P", "text": t} for t in left + right]
    assert run_vlm.left_out(whole, Page()) == []
    assert run_vlm.left_out(whole[5:], Page()) == left

    pdf = make_pdf(tmp_path / "a.pdf", pages=1)
    replies = [json.dumps({"doc_title": "T", "elements": [{"role": "P", "text": t}]}) for t in ("part", "whole")]
    monkeypatch.setattr(run_vlm, "call", lambda c, max_tokens=0: (replies.pop(0), {}))
    monkeypatch.setattr(run_vlm, "left_out", lambda els, page: ["lost"] * 5 if els[0]["text"] == "part" else [])
    run_vlm.run_doc(pdf, "v4", tmp_path, progress=lambda *a: None)
    saved = json.loads((tmp_path / "a_p1.json").read_text())
    assert "whole" in saved["content"] and saved["alone"] and not replies

    # a saved reading that skipped text is read again, once, and kept if that fails
    saved.pop("alone")
    saved["content"] = saved["content"].replace("whole", "part")
    (tmp_path / "a_p1.json").write_text(json.dumps(saved))

    def fail(c, max_tokens=0):
        raise OSError("down")
    monkeypatch.setattr(run_vlm, "call", fail)
    r = run_vlm.run_doc(pdf, "v4", tmp_path, progress=lambda *a: None)
    assert not r["errors"] and "part" in json.loads((tmp_path / "a_p1.json").read_text())["content"]


def test_what_the_second_look_silences_is_listed(tmp_path, model, monkeypatch):
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    els = json.loads(GOOD)["elements"] + [{"role": "P", "text": "Page 7", "bbox": [450, 960, 550, 975]}]
    n = len(els)
    model.reply = lambda k: json.dumps({"elements": els}) if k == 1 else json.dumps({"say": [], "move": [], "hush": [n]})
    st = jobs.process(make_pdf(tmp_path / "a.pdf"), tmp_path / "out")
    assert any("silenced" in x and "Page 7" in x for x in st["notes"])
