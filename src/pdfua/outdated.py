"""`pdfua outdated`: files in the work log that this version would do better, and why.

    pdfua outdated              list them
    pdfua outdated --redo       do them again from their originals

Each release adds to IMPROVED what it changed in the finished files. A file is listed only when a
change since its version concerns it. Redoing starts from the original (for `scan`, the backup),
never from the finished file, and leaves alone any file changed since pdfua made it. The new file
takes the old one's place only if it passes veraPDF.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from . import __version__, worklog

# (version, what got better, which log entries it concerns)
IMPROVED = [
    ("0.2.1", "bookmarks made from the headings", lambda r: not r["did"].get("bookmarks_added")),
    ("0.2.1", "heading levels checked across the whole document",
     lambda r: (r.get("pages") or 0) >= 5 and not r["did"].get("headings_reviewed")),
    ("0.3.0", "text read where it is really drawn: no split words, hidden proof lines or lines read twice", lambda r: True),
    ("0.3.0", "table values in the column they stand in; columns read in turn; pages the model misread or skipped part of are read again", lambda r: True),
    ("0.3.0", "text inside nested graphics (often a cover or a footer) is read; form fields say what they are", lambda r: True),
    ("0.3.0", "sub-items of bulleted lists are nested; printed margin line numbers are not read; large page titles, and headings missed on one page but printed like the others, are headings", lambda r: True),
    ("0.3.0", "numbered footnotes are footnotes, and lists, tables and sentences continue past them to the next page", lambda r: True),
    ("0.3.0", "text and tables that are only pictures on a page are read; titles of tables and figures are captions", lambda r: True),
    ("0.3.0", "passages in another language are marked with it; heading levels follow the print more closely, on scans too", lambda r: True),
    ("0.3.1", "pages that lie sideways or upside down are read, and open, the right way up", lambda r: True),
    ("0.3.1", "form fields stand next to their own label; a link over two lines is one link; column heads below a table's title row are heads", lambda r: True),
    ("0.3.2", "lines on scanned pages that earlier versions could leave out or mix up are read", lambda r: True),
    ("0.3.2", "contents lists read each page number with its entry; list markers are labels; table words stand in their own cell", lambda r: True),
    ("0.3.3", "titles that differ in a word keep their own words; tables printed without heads are tagged as what they are; blanks to fill in are read as \"blank\"", lambda r: True),
    ("0.3.3", "letters of older Mac-made files that could show as a box are drawn; words a hidden space had split are whole", lambda r: True),
    ("0.3.5", "statements and captions taken for decoration are read; names printed inside a letterhead's picture are said with it", lambda r: True),
    ("0.3.5", "check marks, crosses and boxes of a missing symbol font are drawn and read; pages of scanned charts give each chart its own place", lambda r: True),
    ("0.3.6", "every printed word is checked against what is read; faint, drawn and letter-by-letter text is read; text in fonts that claim very tall letters is in order", lambda r: True),
    ("0.3.6", "a page that was not read well is read once more before the file is given up", lambda r: True),
    ("0.3.6", "text in Cyrillic, Korean and other scripts is matched to its place", lambda r: True),
    ("0.3.7", "tags a file came with are replaced by new ones, not repaired; descriptions people wrote are kept", lambda r: True),
    ("0.3.7", "forms and boxes that were read as tables with heads are tagged as passages", lambda r: True),
    ("0.3.7", "an empty table cell is no longer heard as \"None\"; boxes of a newsletter are read one after the other, each title with its text", lambda r: True),
    ("0.3.7", "files tagged side by side no longer lose each other's readings when one of them is read a second time", lambda r: r.get("command") == "tag"),
    ("0.3.7", "boxes and bullets set in Wingdings are heard as what they are; which boxes are marked is heard on scans too", lambda r: True),
    ("0.3.7", "heading levels follow numbering and print size more closely; lettered and numbered section headings are no longer read as a list", lambda r: True),
    ("0.3.8", "headings that were read as plain text are found by their print; sections printed alike stay on one level; numbered sections read with their text are headings; like words side by side are not swapped; words printed without a space stay in their line; a title of several lines is one; a folded leaflet is read from its cover, then panel by panel; items on a page that opens in the middle of a section stay below it; pictures left without a description get one; of a logo only whose it is is said", lambda r: True),
]


def _version(v) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in str(v or "0").split("."))


def entries() -> list[dict]:
    """The latest log entry for each finished file; unreadable lines are skipped."""
    last = {}
    try:
        lines = worklog.path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    for ln in lines:
        try:
            r = json.loads(ln)
            r["did"] = r.get("did") or {}
            last[r["output"]] = r
        except (ValueError, KeyError, TypeError):
            continue
    return list(last.values())


def _repaired(r) -> bool:
    return r["command"] == "repair" or "text_in_tags" in r["did"]


def outdated() -> list[dict]:
    """[{output, original, pdfua, why: [...], redo: bool, blocked}] for files an update would improve."""
    out = []
    for r in entries():
        if _repaired(r):
            continue  # nothing here has changed for files that kept their own tags
        why = [what for v, what, concerns in IMPROVED
               if _version(r.get("pdfua")) < _version(v) <= _version(__version__) and concerns(r)]
        if not why or not Path(r["output"]).exists():
            continue
        original = Path(r.get("backup") or r["file"])
        blocked = None
        if worklog._sha(r["output"]) != r.get("output_sha256"):
            blocked = "changed since pdfua made it"
        elif worklog._sha(original) != r.get("source_sha256"):
            blocked = "its original is gone or has changed"
        out.append({"output": r["output"], "original": str(original), "pdfua": r.get("pdfua"), "why": why,
                    "redo": blocked is None, "blocked": blocked, "record": r})
    return out


def _manifest(record):
    """(backup folder, relative path) of a scanned file, or None."""
    from .scan import MANIFEST
    if not record.get("backup"):
        return None
    b = Path(record["backup"])
    for p in b.parents:
        if (p / MANIFEST).exists():
            return p, b.relative_to(p).as_posix()
    return None


def redo(item, lang="auto", progress=None) -> dict:
    """Tag one file again from its original. {output, done, why}"""
    from .jobs import process
    from .scan import load_manifest, save_manifest
    output, original, rec = Path(item["output"]), Path(item["original"]), item["record"]
    with tempfile.TemporaryDirectory(prefix="pdfua-redo-") as tmp:
        tmp = Path(tmp)
        src = tmp / "in" / output.name
        src.parent.mkdir()
        shutil.copyfile(original, src)
        kept = output.parent / "pages"  # the model's readings, kept by `tag`: no page is read twice
        if rec["command"] != "scan" and kept.is_dir():
            (tmp / "out" / "pages").mkdir(parents=True)
            for f in kept.glob(f"{src.stem}_*.json"):
                shutil.copyfile(f, tmp / "out" / "pages" / f.name)
        st = process(src, tmp / "out", lang, True, progress)
        if st["stage"] != "done":
            return {"output": str(output), "done": False, "why": st["error"]}
        if st["verapdf"] != "PASS":
            return {"output": str(output), "done": False, "why": "the new file does not pass veraPDF" if st["verapdf"]
                    else "veraPDF is not installed, so the new file could not be checked"}
        if worklog._sha(output) != rec["output_sha256"]:
            return {"output": str(output), "done": False, "why": "changed while it was being redone"}
        fd, new = tempfile.mkstemp(dir=output.parent, prefix=".pdfua-", suffix=".tmp")
        os.close(fd)
        shutil.copyfile(st["dest"], new)
        shutil.copymode(output, new)
        os.replace(new, output)
    if at := _manifest(rec):
        man = load_manifest(Path(json.loads((at[0] / ".pdfua-scan.json").read_text())["root"]), at[0])
        if at[1] in man["files"]:
            man["files"][at[1]].update(sha256=worklog._sha(output), **(st.get("made_by") or {}))
            save_manifest(at[0], man)
    worklog.add(rec["command"], rec["file"], output, st, source_sha256=rec["source_sha256"],
                **({"backup": rec["backup"]} if rec.get("backup") else {}), redone=True)
    return {"output": str(output), "done": True, "why": None}
