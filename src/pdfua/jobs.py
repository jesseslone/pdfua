"""One document through the whole pipeline, reporting progress as it goes. Shared by the
command line and the local web page."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import subprocess
import threading
import time
from pathlib import Path

STAGES = ("queued", "reading", "checking", "tagging", "validating", "done", "failed")


# each check starts a Java program of its own: a few at a time, however many files are in work
_VERAPDF = threading.BoundedSemaphore(max(1, min(4, os.cpu_count() or 1)))


def verapdf(path: Path):
    """("PASS"|"FAIL", [failed rule ids]) or None when veraPDF is not installed."""
    exe = shutil.which("verapdf")
    if not exe:
        return None
    with _VERAPDF:
        r = subprocess.run([exe, "-f", "ua1", "--format", "text", "-v", str(path)], capture_output=True, text=True)
    lines = r.stdout.strip().splitlines()
    if not lines:
        return ("ERROR", [])
    verdict = lines[0].split()[0]
    rules = sorted({ln.split()[1] for ln in lines[1:] if ln.strip().startswith("FAIL") and len(ln.split()) > 1})
    return (verdict, rules)


def _page_list(ps):
    ps = [str(p) for p in ps]
    return ("page " if len(ps) == 1 else "pages ") + ", ".join(ps[:8]) + (f" and {len(ps) - 8} more" if len(ps) > 8 else "")


def protection(pdf: Path):
    """What a rewritten copy would lose: "signed" and/or "restricted" (owner-password permissions)."""
    import pikepdf
    out = []
    with pikepdf.open(pdf) as p:
        if p.is_encrypted:
            out.append("restricted")
        form = p.Root.get("/AcroForm")
        flags = int(form.get("/SigFlags", 0)) if isinstance(form, pikepdf.Dictionary) else 0
        if flags & 1 and any(isinstance(o, pikepdf.Dictionary) and "/ByteRange" in o for o in p.objects) \
                or "/Perms" in p.Root:
            out.append("signed")
    return out


LOSS = {"signed": "the original is digitally signed; the new copy is not",
        "restricted": "the original restricts printing or editing; the new copy does not"}


def too_many(unread) -> bool:
    """Whether what is printed and not read, [(page, words)], is worth stopping for: a number or a handful of
    words on a page is, a word or two is only listed."""
    return any(sum(c.isdigit() for c in t) >= 4 or sum(len(u.split()) for q, u in unread if q == p) >= 5 for p, t in unread)


def problems(st, min_tagged=0.9):
    """Why a document needs a person before it is used, beyond the checks every document needs.
    veraPDF cannot see these: a file whose text is all hidden still passes it."""
    s, out = st.get("stats") or {}, []
    if s.get("pages_empty"):
        out.append(f"nothing on {_page_list(s['pages_empty'])} reaches a screen reader")
    if s.get("pages_hidden_text"):
        out.append(f"text on {_page_list(s['pages_hidden_text'])} was taken for a header, footer or decoration "
                   "and is hidden from screen readers; check that it is")
    unread = s.get("words_lost") or []
    if lost := [*(s.get("words_not_heard") or []), *(unread if too_many(unread) else [])]:
        out.append("words on the page that a screen reader does not get: " + "; ".join(
            f'page {p} "{t[:60]}{"..." if len(t) > 60 else ""}"' for p, t in lost[:3]) + (f"; and {len(lost) - 3} more" if len(lost) > 3 else ""))
    if s.get("letters_not_written", 0) > 20:
        out.append(f"{s['letters_not_written']} letters on scanned pages are missing from the font for the text layer "
                   "(a script such as Chinese or Arabic) and are not read")
    if st.get("partial"):
        out.append(f"the model's reply was cut off on {_page_list(st['partial'])}; text may be missing")
    cov = coverage(s)
    if cov is not None and cov < min_tagged:
        out.append(f"only {cov:.0%} of the text was tagged; the rest is hidden from screen readers")
    if st.get("stage") == "done" and cov is None and not s.get("figures_with_image"):
        out.append("no text was found to tag")
    return out


def _proofread(pdf, pages_dir, st):
    """A second look at what will be read aloud. The file is still tagged if this fails."""
    from . import pdfpage, proofread, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = proofread.look(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False, proofed=False), d)
        if missed:
            st["notes"].append(f"no second look at the reading order of {_page_list(missed)}: the model gave no answer")
    except Exception as e:  # noqa: BLE001 - the pages stand as they were read
        st["notes"].append(f"the reading order was not looked at a second time ({type(e).__name__})")


def _look_at_tables(pdf, pages_dir, st):
    """What the tables really are. The file is still tagged if this fails."""
    from . import pdfpage, run_vlm, tables, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            pages = tag.load_pages(pdf, pages_dir, len(d), reviewed=False)
            missed = tables.look(pdf, pages_dir, pages, d)
            # taken apart, a form that was read as one table would be heard out of order: it is read again as a form
            pages = tag.load_pages(pdf, pages_dir, len(d), reviewed=False, proofed=False)
            if [n for n in tables.boxed(pdf, pages_dir, pages) if run_vlm.as_boxes(pdf, pages_dir, n, d)]:
                _proofread(pdf, pages_dir, st)
                pages = tag.load_pages(pdf, pages_dir, len(d), reviewed=False)
                missed = sorted({*missed, *tables.look(pdf, pages_dir, pages, d)})
        if missed:
            st["notes"].append(f"tables on {_page_list(missed)} were not looked at again: the model gave no answer")
    except Exception as e:  # noqa: BLE001 - the tables stand as they were read
        st["notes"].append(f"the tables were not looked at again ({type(e).__name__})")


def _look_at_folds(pdf, pages_dir, st):
    """Which panel of a folded leaflet is its cover, to be read first. The file is still tagged if this fails."""
    from . import leaflet, pdfpage, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = leaflet.look(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
        if missed:
            st["notes"].append(f"whether {_page_list(missed)} is a folded leaflet, to be read from its cover, was not asked: the model gave no answer")
    except Exception as e:  # noqa: BLE001 - it is read in the order it was given
        st["notes"].append(f"whether this is a folded leaflet, to be read from its cover, was not asked ({type(e).__name__})")


def _look_at_series(pdf, pages_dir, st):
    """Whether lettered or numbered lines read as a list are the headings of sections. The file is still tagged if this fails."""
    from . import headings, pdfpage, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = headings.look_at_series(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
        if missed:
            st["notes"].append(f"whether lettered or numbered lines on {_page_list(missed)} are headings was not asked: the model gave no answer")
    except Exception as e:  # noqa: BLE001 - they stay a list
        st["notes"].append(f"whether lettered or numbered lines are headings was not asked ({type(e).__name__})")


def _look_at_alike(pdf, pages_dir, st):
    """Whether lines printed like the headings are headings that were read as text. The file is still tagged if this fails."""
    from . import headings, pdfpage, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = headings.look_at_alike(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
        if missed:
            st["notes"].append(f"whether lines printed like headings on {_page_list(missed)} are headings was not asked: the model gave no answer")
    except Exception as e:  # noqa: BLE001 - they stay text
        st["notes"].append(f"whether lines printed like headings are headings was not asked ({type(e).__name__})")


def _look_at_boxes(pdf, pages_dir, st):
    """Which of the boxes drawn before the lines of a list are marked. The file is still tagged if this fails."""
    from . import pdfpage, tag, ticks
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = ticks.look(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
        if missed:
            st["notes"].append(f"if there are boxes before the lines of a list on {_page_list(missed)}, a listener is not told which are marked: "
                               "the model gave no clear answer")
    except Exception as e:  # noqa: BLE001 - the list is heard without them
        st["notes"].append(f"boxes before the lines of a list were not looked at ({type(e).__name__})")


def _look_at_descriptions(pdf, pages_dir, st):
    """Whether the picture descriptions the file came with fit their pictures. The file is still tagged if this fails."""
    from . import ownalt, pdfpage, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = ownalt.look(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
        if missed:
            st["notes"].append(f"picture descriptions that came with the file were not compared with the pictures on {_page_list(missed)}: "
                               "the model gave no answer")
    except Exception as e:  # noqa: BLE001 - the descriptions stand
        st["notes"].append(f"the picture descriptions that came with the file were not compared with the pictures ({type(e).__name__})")


def _look_at_undescribed(pdf, pages_dir, st):
    """Describe the pictures the reading said nothing about. The file is still tagged if this fails."""
    from . import describe, pdfpage, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            missed = describe.look(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
        if missed:
            st["notes"].append(f"pictures have no description on {_page_list(missed)}: the model gave no answer")
    except Exception as e:  # noqa: BLE001 - they are heard as "Figure"
        st["notes"].append(f"pictures without a description were not asked about ({type(e).__name__})")


def _review_headings(pdf, pages_dir, st):
    """Settle the heading levels over the whole document. The file is still tagged if this fails."""
    from . import headings, pdfpage, tag
    try:
        with pdfpage.open_pdf(pdf) as d:
            return headings.review(pdf, pages_dir, tag.load_pages(pdf, pages_dir, len(d), reviewed=False), d)
    except Exception as e:  # noqa: BLE001 - the levels read page by page are kept
        st["notes"].append(f"heading levels were not reviewed as a whole ({type(e).__name__})")
        return False


def _to_read_again(st) -> list:
    """The pages (from 1) another reading may mend what is wrong on; [] when none can. A page whose text was
    not read, or a table or list put together wrongly, comes from the reading. A missing font does not."""
    s, pages = st.get("stats") or {}, st.get("pages") or 0
    if st["stage"] == "failed":  # pages without an answer; when there was none for any page, the server is down
        return sorted(st["unread"]) if len(st["unread"]) < pages else []
    every = list(range(1, pages + 1))
    if st.get("verapdf") == "FAIL":
        rules = st.get("rules") or []
        return every if rules and all(re.match(r"7\.(2|4|5)(\.|-)", r) for r in rules) else []
    if not st["problems"]:
        return []
    named = {*(s.get("pages_empty") or []), *(s.get("pages_hidden_text") or []), *(st.get("partial") or []),
             *(p for k in ("words_not_heard", "words_lost") for p, _ in s.get(k) or [])}
    if named:
        return sorted(named & set(every))
    cov = coverage(s)
    return every if cov is not None and cov < 0.9 else []


def _worth(st) -> tuple:
    """To compare two tries at a file: higher is better."""
    return (st["stage"] == "done", st.get("verapdf") != "FAIL", not st["problems"], coverage(st.get("stats") or {}) or 0,
            -len((st.get("stats") or {}).get("words_lost") or []))


def _readings(folder: Path, pdf: Path) -> list:
    """What was saved for this file. The folder also has the readings of files that are worked on at the same time."""
    mine = re.compile(re.escape(pdf.stem) + r"_(p\d+|look|leaflet|tables|series|alike|ticks|alts|described|headings)\.json")
    return [f for f in folder.iterdir() if mine.fullmatch(f.name)]


def process(pdf: Path, out: Path, lang="auto", validate=True, on_update=None):
    """Read, tag and validate one PDF; pages that did not come out well are read once more and the better
    result is kept. on_update(state) is called with a dict:
    name, stage, page, pages, pages_done, secs, and at the end dest, verapdf, stats, error."""
    began, cb = time.time(), on_update or (lambda s: None)

    def told(s):  # an end is told once, when there is no other try to come
        s["secs"] = time.time() - began
        if s["stage"] not in ("done", "failed"):
            cb(s)

    st = _process(pdf, out, lang, validate, told)
    if again := _to_read_again(st):
        pages_dir, first = out / "pages", Path(tempfile.mkdtemp(prefix=".first-try-", dir=out))
        for f in _readings(pages_dir, pdf):
            shutil.copy2(f, first)
        if st["dest"]:
            shutil.copy2(st["dest"], first / "result.pdf")
        for n in again:
            (pages_dir / f"{pdf.stem}_p{n}.json").unlink(missing_ok=True)
        try:
            new = _process(pdf, out, lang, validate, told)
            if _worth(new) > _worth(st):
                new["read_again"] = again
                st = new
            else:
                for f in _readings(pages_dir, pdf):
                    f.unlink(missing_ok=True)
                for f in _readings(first, pdf):
                    shutil.copy2(f, pages_dir)
                if st["dest"]:
                    shutil.copy2(first / "result.pdf", st["dest"])
        finally:
            shutil.rmtree(first, ignore_errors=True)
    st["secs"] = time.time() - began
    cb(st)
    return st


def _process(pdf, out, lang, validate, on_update):
    """One try at a file."""
    from . import run_vlm, tag

    pages_dir = out / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    st = {"name": pdf.name, "stage": "reading", "page": 0, "pages": 0, "pages_done": 0,
          "started": time.time(), "secs": 0.0, "dest": None, "verapdf": None, "rules": [],
          "stats": {}, "error": None, "unread": [], "partial": [], "problems": [], "notes": [], "page_secs": [], "page_status": []}
    cb = on_update or (lambda s: None)

    def push(s):
        s["secs"] = time.time() - s["started"]
        cb(s)
    t_page = [time.time()]

    def page_progress(i, n, status):
        st["pages"] = n
        st["page"] = i + 1
        if len(st["page_status"]) != n:
            st["page_status"] = (st["page_status"] + ["waiting"] * n)[:n]
        st["page_status"][i] = status
        if status == "reading":
            t_page[0] = time.time()
        if status in ("done", "cached", "error"):
            st["pages_done"] = i + 1
            if status == "done":
                st["page_secs"].append(time.time() - t_page[0])
        st["secs"] = time.time() - st["started"]
        push(st)

    try:
        push(st)
        dest = out / pdf.name
        if dest.exists() and dest.samefile(pdf):
            raise ValueError("the output would overwrite the input; choose another --out folder")
        from .worklog import made_by
        st["made_by"] = made_by()
        st["notes"] = [LOSS[k] for k in protection(pdf)]
        got = run_vlm.run_doc(pdf, os.environ.get("PDFUA_PROMPT_VARIANT", "v4"), pages_dir, progress=page_progress)
        if got["errors"]:
            st["unread"] = list(got["errors"])
            why = next(iter(got["errors"].values()))
            raise RuntimeError(f"{_page_list(got['errors'])} of {st['pages']} could not be read ({why}). "
                               "Nothing was written; run it again to read only what is missing")
        st["partial"] = got["partial"]
        if os.environ.get("PDFUA_SECOND_LOOK", "1") != "0":
            st["stage"] = "checking"
            push(st)
            _proofread(pdf, pages_dir, st)
            _look_at_folds(pdf, pages_dir, st)
            _look_at_tables(pdf, pages_dir, st)
            _look_at_series(pdf, pages_dir, st)
            _look_at_alike(pdf, pages_dir, st)
            _look_at_boxes(pdf, pages_dir, st)
            _look_at_descriptions(pdf, pages_dir, st)
            _look_at_undescribed(pdf, pages_dir, st)
        reviewed = _review_headings(pdf, pages_dir, st)
        st["stage"] = "tagging"
        push(st)
        st["stats"] = tag.run(pdf, pages_dir, dest, lang)
        st["stats"]["headings_reviewed"] = reviewed
        if marked := st["stats"].get("boxes_marked"):
            st["notes"].append("heard as marked boxes, compare them with the page: " + "; ".join(f'page {p} "{t[:60]}"' for p, t in marked[:8])
                               + (f" and {len(marked) - 8} more" if len(marked) > 8 else ""))
        if fonts := st["stats"]["fonts"]["look_alikes"]:
            st["notes"].append(stood_in(fonts))
        if turned := st["stats"].get("pages_turned"):
            st["notes"].append(f"turned upright: {_page_list(turned)}, which lay sideways or upside down")
        if unread := st["stats"].get("words_lost"):
            st["notes"].append("printed but not read aloud: " + "; ".join(f'page {p} "{t[:60]}"' for p, t in unread[:5])
                               + (f"; and {len(unread) - 5} more" if len(unread) > 5 else ""))
        if left := st["stats"].get("descriptions_left"):
            st["notes"].append("descriptions that came with the file, for pictures not found again: " + "; ".join(
                f'page {p} "{t[:80]}"' for p, t in left[:5]) + (f"; and {len(left) - 5} more" if len(left) > 5 else ""))
        if wrong := st["stats"].get("descriptions_wrong"):
            st["notes"].append("descriptions that came with the file but describe something else than their picture, so a new one was written: " + "; ".join(
                f'page {p} "{t[:80]}"' for p, t in wrong[:5]) + (f"; and {len(wrong) - 5} more" if len(wrong) > 5 else ""))
        if short := st["stats"].get("hidden_short_text"):
            st["notes"].append("left out as page decoration (fine for a header or logo): " + "; ".join(
                f'page {p} "{t[:60]}{"..." if len(t) > 60 else ""}"' for p, t in short[:5])
                + (f"; and {len(short) - 5} more" if len(short) > 5 else ""))
        if hushed := [(p, t) for p, what, t in st["stats"].get("proofread") or [] if what == "hush"]:
            st["notes"].append("silenced as a page number, header or footer: " + "; ".join(f'page {p} "{t[:60]}"' for p, t in hushed[:5])
                               + (f"; and {len(hushed) - 5} more" if len(hushed) > 5 else ""))
        if only := st["stats"].get("pages_only_pictures"):
            st["notes"].append(f"nothing but pictures on {_page_list(only)}: the description is all that is read there, so compare it with the picture")
        for suffix in (".~source.pdf", ".~stage1.pdf"):
            p = dest.with_suffix(suffix)
            if p.exists():
                p.unlink()
        st["dest"] = str(dest)
        if validate:
            st["stage"] = "validating"
            push(st)
            v = verapdf(dest)
            if v:
                st["verapdf"], st["rules"] = v
        st["stage"] = "done"
        st["problems"] = problems(st)
    except Exception as e:  # report, don't crash the batch
        st["stage"] = "failed"
        st["error"] = str(e) if type(e) in (RuntimeError, ValueError, run_vlm.NotConfigured) else f"{type(e).__name__}: {e}"
    st["secs"] = time.time() - st["started"]
    push(st)
    return st


def stood_in(fonts):
    return (f"an open look-alike stands in for {', '.join(fonts)}, not installed here or not licensed for "
            "embedding; the layout is kept")


def explain(rules, fonts=()):
    """Failed veraPDF rules, with what to do about the one people meet most."""
    out = "veraPDF rules " + ", ".join(rules)
    if any(r.startswith("7.21.4.1") for r in rules):
        names = f" the PDF names ({', '.join(fonts)}) and run this again" if fonts else " the PDF names"
        out += (f" (7.21.4.1: a font is not embedded. Install the font{'s' if len(fonts) > 1 else ''}{names} (in Docker, "
                "run setup.sh or setup.ps1 to give the container your fonts). An open look-alike is used "
                "where there is one, unless PDFUA_EMBED_FONTS is set to installed or off. Wingdings and barcode "
                "fonts have none; see Troubleshooting in the README)")
    return out


def coverage(stats):
    """Share of the page text that ended up tagged (the rest is marked as decoration)."""
    t, o = stats.get("text_tagged", 0), stats.get("text_orphan", 0)
    if not t + o and stats.get("figures_with_image") and stats.get("pages_only_pictures") and not (
            stats.get("figures_undescribed") or stats.get("pages_hidden_text") or stats.get("pages_empty") or stats.get("hidden_short_text")):
        return 1.0  # only pictures, all described; at most a page number or a header is silent
    if not t + o and stats.get("text_artifact"):
        return 0.0  # every word was taken for a header, footer or decoration
    return t / (t + o) if t + o else None
