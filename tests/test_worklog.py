"""Every finished file is recorded privately; nothing is left in the scanned folder or the PDF."""
import json
import os
import time

import pytest
from test_failures import make_pdf, model  # noqa: F401 - fixture

from pdfua import __version__, cli, scan, serve, worklog


def entries():
    return [json.loads(x) for x in worklog.path().read_text().splitlines()] if worklog.path().exists() else []


def test_tag_is_logged(tmp_path, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr("pdfua.run_vlm.MODEL", "some-model")
    src = make_pdf(tmp_path / "a.pdf")
    with pytest.raises(SystemExit):
        cli.main(["tag", str(src), "--out", str(tmp_path / "out")])
    e, = entries()
    assert (e["command"], e["pdfua"], e["model"], e["verapdf"], e["pages"]) == ("tag", __version__, "some-model", "PASS", 1)
    assert e["source_sha256"] == scan._sha256(src) and e["output_sha256"] == scan._sha256(tmp_path / "out/a.pdf")
    if os.name == "posix":
        assert worklog.path().stat().st_mode & 0o077 == 0
    made = (tmp_path / "out/a.pdf").read_bytes()
    assert b"some-model" not in made and b"pdfua " + __version__.encode() not in made


def test_failed_file_is_not_logged(tmp_path, model):  # noqa: F811
    model.reply = "no"
    with pytest.raises(SystemExit):
        cli.main(["tag", str(make_pdf(tmp_path / "a.pdf")), "--out", str(tmp_path / "out")])
    assert entries() == []


def test_unwritable_log_does_not_lose_the_file(tmp_path, model, monkeypatch, capsys):  # noqa: F811
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("PDFUA_LOG_DIR", str(tmp_path / "file/x"))
    with pytest.raises(SystemExit) as e:
        cli.main(["tag", str(make_pdf(tmp_path / "a.pdf")), "--out", str(tmp_path / "out")])
    assert e.value.code == 0 and (tmp_path / "out/a.pdf").exists() and "work log" in capsys.readouterr().err


def test_scan_leaves_nothing_in_the_folder(tmp_path, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(scan.shutil, "which", lambda _: "/bin/true")
    site, bak = tmp_path / "site", tmp_path / "bak"
    h = scan._sha256(make_pdf(site / "docs/a.pdf"))
    r = scan.run_scan(site, bak)
    assert r["warnings"] == [] and r["files"][0]["action"] == "replaced"
    assert [p.name for p in site.rglob("*") if p.is_file()] == ["a.pdf"]
    e, = entries()
    assert (e["command"], e["source_sha256"], e["output_sha256"]) == ("scan", h, scan._sha256(site / "docs/a.pdf"))
    assert e["backup"] == str((bak / "docs/a.pdf").resolve())
    assert scan.load_manifest(site.resolve(), bak.resolve())["files"][os.path.join("docs", "a.pdf")]["pdfua"] == __version__
    assert scan.run_scan(site, bak)["files"][0]["action"] == "skipped"
    make_pdf(tmp_path / "other/a.pdf")
    with pytest.raises(SystemExit):  # two folders sharing one backup folder would mix their originals
        scan.run_scan(tmp_path / "other", bak)


def test_backup_inside_the_scanned_folder_warns(tmp_path, model):  # noqa: F811
    make_pdf(tmp_path / "in/a.pdf")
    assert "inside the scanned folder" in scan.run_scan(tmp_path / "in", tmp_path / "in/bak", dry_run=True)["warnings"][0]


def test_web_page_job_is_logged(tmp_path, model):  # noqa: F811
    j = serve.Jobs(tmp_path / "out", "auto", 1)
    j.add("a.pdf", make_pdf(tmp_path / "a.pdf").read_bytes())
    for _ in range(100):
        if entries():
            break
        time.sleep(0.1)
    assert [e["command"] for e in entries()] == ["serve"]
    assert j.snapshot()[0]["made_by"]["pdfua"] == __version__
