"""`pdfua scan` starts on the first files while it is still checking the others."""
import threading

import pikepdf

from pdfua import jobs, scan


def test_reading_starts_before_every_file_is_checked(tmp_path, monkeypatch):
    site = tmp_path / "in"
    site.mkdir()
    for n in "abc":
        pdf = pikepdf.new()
        pdf.add_blank_page()
        pdf.save(site / f"{n}.pdf")
    reading, seen = threading.Event(), []

    def state(p):
        if p.name == "c.pdf":
            seen.append(reading.wait(20))  # the last check ends only once a page is being read
            return "accessible", None
        return "untagged", None

    def process(p, out, lang, validate, progress):
        reading.set()
        return {"stage": "failed", "error": "stop here", "stats": {}}
    monkeypatch.setattr(scan.shutil, "which", lambda n: "/bin/true")
    monkeypatch.setattr(scan, "tag_state", state)
    monkeypatch.setattr(jobs, "process", process)
    r = scan.run_scan(site, tmp_path / "bak", jobs=2)
    assert seen == [True]
    assert r["summary"] == {"failed": 2, "skipped": 1}
    assert [f["file"] for f in scan.run_scan(site, tmp_path / "bak2", dry_run=True, jobs=3)["files"]] == ["a.pdf", "b.pdf", "c.pdf"]
    assert not (tmp_path / "bak2" / scan.MANIFEST).exists()
