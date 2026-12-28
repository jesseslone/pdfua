"""Prototype: write a PDF/UA structure tree from VLM page elements.

  python -m pdfua.tag IN.pdf PAGES_DIR OUT.pdf [--lang en-US]   (or: pdfua tag, which also runs the model)

RUNS_DIR holds <stem>_p<N>.json page results (run_vlm.py format). Elements are cleaned
(post.clean) and re-levelled across pages (post.relevel) first.

Approach, the same for digital and scanned pages:
  1. A page with no usable text layer gets an invisible text layer (render mode 3) written
     from the model's transcription, each element's text inside its own box.
  2. Every content-stream operator that paints something is wrapped in marked content:
     text-showing operators get an MCID and belong to the element whose box holds their
     start point; header/footer text, rules, backgrounds and full-page scan images are
     /Artifact.
  3. The structure tree follows the model's reading order: H1-H4, P, L/LI/LBody (nested by
     level), Table/TR/TH/TD, Figure.
"""
from __future__ import annotations

import argparse
import io
import difflib
import json
import math
import re
import shutil
import unicodedata
import sys
import threading
from collections import Counter
from pathlib import Path

from . import pdfpage
from .bookmarks import add_bookmarks
from .forms import unwrap_text_forms
from .pdfpage import Matrix, Point, Rect
import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, String

from . import blanks, describe, everyword, headings, leaflet, ownalt, post, strayspace, tables, ticks

FONT = next((p for p in [Path.home() / "Library/Fonts/LiberationSans-Regular.ttf",
                         Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
                         Path("/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf"),
                         Path("/usr/share/fonts/liberation/LiberationSans-Regular.ttf"),
                         Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
                         Path("C:/Windows/Fonts/arial.ttf"),
                         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")] if p.exists()), None)

SHOW = {"Tj", "TJ", "'", '"'}
PATH_BUILD = {"m", "l", "c", "v", "y", "h", "re"}
PATH_PAINT = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}
CLIP = {"W", "W*"}


# ---------------------------------------------------------------- loading
_told = threading.local()  # what the steps of one document report; documents run side by side


def load_pages(pdf: Path, runs: Path, n: int, reviewed: bool = True, proofed: bool = True):
    from . import proofread, run_vlm
    pages = []
    doc = pdfpage.open_pdf(pdf)
    for i in range(n):
        f = runs / f"{pdf.stem}_p{i + 1}.json"
        els = []
        if f.exists():
            t, e = post.load(json.load(open(f))["content"])
            if i and e:
                away = set(run_vlm.copied(e, doc[i], doc[i - 1]))  # transcribed from the page before
                e = [x for k, x in enumerate(e) if k not in away]
            els = post.clean(t, e) if (t and e) else post.repair(None, e or [])
        pages.append(post.table_heads(post.columns_in_turn([e for e in els if isinstance(e, dict)])))
    post.one_title(pages)
    post.titles_of_objects(pages)
    post.relevel(pages)
    post.same_kind_levels(pages)
    unhide_long_artifacts(pages)
    page_titles(pages, pdf)
    unhide_unrepeated_headers(pages)
    read_running_text_once(pages)
    footnotes(pages)
    post.two_line_heads(pages)
    post.label_then_title(pages)  # after footnotes: a footnote between label and title is a Note by now
    _told.proofread = proofread.apply(pdf, runs, pages) if proofed else []
    if proofed:
        leaflet.apply(pdf, runs, pages)
    _told.tables_seen = tables.apply(pdf, runs, pages) if proofed else []
    _told.boxes_marked = ticks.apply(pdf, runs, pages) if proofed else []
    if proofed:
        describe.apply(pdf, runs, pages)
    describe.short(pages)
    headings.title_block(pages, pdf)
    headings.part_titles(pages, pdf)
    said = headings._series_said(pdf, runs) if proofed else None
    headings.sentences_in_series(pages)
    headings.split_sections(pages, pdf)
    headings.one_series(pages, said)  # before the review, which sees what it finds
    if headings.split_sections(pages, pdf):  # items read with their text, in a series only now known to be of sections
        headings.one_series(pages, said)
    if proofed:
        headings.alike(pages, pdf, runs)
    _told.headings_changed = headings.apply(pdf, runs, pages) if reviewed else 0
    if reviewed:
        _told.headings_changed += post.missing_outline(pages)
        _told.headings_changed += headings.among_items(pages, pdf)
        _told.headings_changed += headings.below_sections(pages, pdf)
        _told.headings_changed += headings.by_print(pages, pdf, down=not headings.reviewed(pdf, runs))
        if not headings.reviewed(pdf, runs):
            _told.headings_changed += headings.sentences(pages, pdf)
        _told.headings_changed += headings.repeated(pages)
    return pages


def unhide_unrepeated_headers(pages):
    """A running header or footer repeats on other pages; one whose words appear on no other page
    (an invoice's letterhead, a cover's banner) is content, not decoration, and is read."""
    def toks(e):
        return [w for w in post._t(text_of(e)) if not w.isdigit()]
    for k, els in enumerate(pages):
        others = [t for j, o in enumerate(pages) if j != k for t in (toks(x) for x in o) if t]
        for e in els:
            if str(e.get("role")).lower() != "artifact" or str(e.get("kind") or "").lower() not in ("header", "footer"):
                continue
            t = toks(e)
            if len(t) >= 3 and not any(post._f1(t, o) >= 0.6 or post._contains(o, t) for o in others):
                e["role"] = "P"
                e["_unhidden"] = True
                e.pop("kind", None)


def page_titles(pages, pdf, least=5):
    """A large title at the top of a page can be taken for a running header because the contents list
    says the same words. When no other page has it as a header or a heading, and it is printed clearly
    larger than the body text, it is that page's heading."""
    def toks(e):
        return [w for w in post._t(text_of(e)) if not w.isdigit()]
    found = []
    for k, els in enumerate(pages if len(pages) >= least else []):  # a short form's second page has a letterhead
        for e in els:
            if str(e.get("role")).lower() != "artifact" or str(e.get("kind") or "").lower() != "header":
                continue
            t = toks(e)
            if not 1 <= len(t) <= 10 or sum(map(len, t)) < 6:
                continue
            rivals = [toks(x) for j, o in enumerate(pages) for x in o if x is not e
                      and re.fullmatch(r"artifact|h[1-6]", str(x.get("role")).lower())]
            # a single word ("IDENTIFY") may well be part of other headings
            if not any(r and (post._f1(t, r) >= 0.6 or len(t) > 1 and post._contains(r, t)) for r in rivals):
                found.append((k, e))
    if not found:
        return 0
    n, sizes = 0, {}
    doc = pdfpage.open_pdf(pdf)
    spans = [doc[p].styled_words() for p in range(len(pages))]
    for sp in spans:
        for t, s, *_ in sp:
            sizes[s] = sizes.get(s, 0) + len(t)
    body = max(sizes, key=sizes.get) if sizes else None
    alike = {}  # what headings of each print size are elsewhere
    for k, els in enumerate(pages if found else []):
        for x in els:
            if re.fullmatch(r"H[1-6]", str(x.get("role"))):
                alike.setdefault(headings._style(doc[k], x, spans[k])[0], []).append(x["role"])
    for k, e in found:
        t = toks(e)
        if len(t) > 1:
            size, _ = headings._style(doc[k], e, spans[k])
        else:  # the word itself, where it is printed largest
            size = max((s for w, s, *_ in spans[k] if post._t(w) == t), default=None)
        if size and body and size >= (1.4 if len(t) > 1 else 1.8) * body:
            same = alike.get(size, [])
            e["role"] = max(sorted(same), key=same.count) if same else \
                "H2" if any(x.get("role") == "H1" for o in pages for x in o) else "H1"
            e.pop("kind", None)
            n += 1
    return n


def read_running_text_once(pages, least=4):
    """A running header or footer is hidden because it repeats, but its words should be read once: the
    first one is read when nothing in the document says the same ("Next due for review: ...")."""
    def toks(e):
        return [w for w in post._t(text_of(e)) if not w.isdigit() and w not in ("page", "of")]
    def numbered(e, p):  # carries the page number, so it is not worth reading
        return re.search(rf"\bpage\b|(?<![\d/.-]){p + 1}(?![\d/.-])", text_of(e), re.I)

    def open_end(p):  # the page's last paragraph runs on: nothing may be read between it and the rest
        t = [text_of(e).strip() for e in pages[p] if str(e.get("role")).lower() != "artifact"] if 0 <= p < len(pages) - 1 else []
        return bool(t) and not re.search(r"[.!?:;)\]\"\u201d]$", t[-1])

    said = [toks(e) for els in pages for e in els if str(e.get("role")).lower() != "artifact"]
    everything = set(w for t in said for w in t)
    n = 0
    for p, els in enumerate(pages):
        for e in els:
            kind = str(e.get("kind") or "").lower()
            if str(e.get("role")).lower() != "artifact" or kind not in ("header", "footer"):
                continue
            if numbered(e, p) or open_end(p if kind == "footer" else p - 1):
                continue
            t = toks(e)
            if len(t) < least or sum(w in everything for w in t) > 0.7 * len(t) or any(post._f1(t, s) >= 0.6 for s in said):
                continue
            line = e.get("bbox")
            for x in els:  # what stands on the same printed line belongs to it: the date after its label
                b = x.get("bbox")
                if x is e or str(x.get("role")).lower() == "artifact" and str(x.get("kind") or "").lower() in ("header", "footer") \
                        and isinstance(b, list) and len(b) == 4 and isinstance(line, list) and len(line) == 4 \
                        and min(b[3], line[3]) - max(b[1], line[1]) > 0.5 * (b[3] - b[1]) \
                        and not numbered(x, p):
                    x["role"] = "P"
                    x.pop("kind", None)
            said.append(t)
            everything.update(t)
            n += 1
    return n


def unhide_long_artifacts(pages, other=25, running=40):
    """The model sometimes marks real content as decoration (a cover's sidebar, a contents page,
    a disclosure note). Decoration is never read aloud, so a long one is restored as a paragraph:
    over `other` words for kind "other", over `running` words for a header or footer."""
    for els in pages:
        for e in els:
            if str(e.get("role")).lower() != "artifact":
                continue
            n = len(str(e.get("text") or "").split())
            kind = str(e.get("kind") or "other").lower()
            limit = running if kind in ("header", "footer") else (10**6 if kind == "page_number" else other)
            if n > limit:
                e["role"] = "P"
                e.pop("kind", None)


FOOTMARK = re.compile(r"^\s*(\*{1,4}|†{1,3}|‡{1,3}|§{1,3}|¶{1,3})\s*\S")


SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
NUMMARK = re.compile(r"\s*(?:([⁰¹²³⁴⁵⁶⁷⁸⁹]{1,3})|(\d{1,3})(?![\d.,):%]))\s*[^\W\d_]")


def numbered_notes(els, runs_on=False):
    """The numbered footnotes that end a page. A raised number says so itself; a plain one ("6Last year",
    "6 Last year") only when the text above refers to it ("each use6", "each use.⁶") or the next one follows."""
    found, other = [], 0
    for k in range(len(els) - 1, -1, -1):
        e, role = els[k], str(els[k].get("role"))
        t = text_of(e) or ""
        m = NUMMARK.match(t) if role in ("P", "Artifact") else None
        if m and (role == "P" or len(t.split()) >= 4):
            found.append((k, e, int((m[1] or m[2]).translate(SUPER)), bool(m[1]) and role == "P"))
        elif role == "P":  # a second paragraph of a note, a source line
            other += 1
            if other > 2:
                break
        elif role not in ("Artifact", "Note"):
            break
    out, sure, seq = [], set(), {}
    for k, e, n, raised in found:
        above = " ".join(text_of(x) or "" for x in els[:k] if str(x.get("role")) != "Artifact")
        up = str(n).translate(str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹"))
        t = text_of(e)
        if e.get("role") == "P" and t != t.upper():
            seq[n] = e
        if raised or up in above or \
                re.search(rf"[^\W\d_][.,;:)\"'”’]*{n}(?![\d.]\d|\d|\w)", above):
            out.append(e)
            sure.add(n)
    if runs_on and found:  # they stand in the middle of a sentence that goes on on the next page
        sure.update(n for n, e in seq.items() if e not in out)
        out += [e for e in seq.values() if e not in out]
    # the numbers before and after a sure one belong to the same notes; numbered paragraphs that nothing
    # refers to (a judgment's, a recipe's "2 eggs") are body text
    more = list(sure)
    while more:
        n = more.pop()
        for m in (n - 1, n + 1):
            if m in seq and m not in sure:
                sure.add(m)
                more.append(m)
                out.append(seq[m])
    return out


def footnotes(pages):
    """Paragraphs that open with a footnote mark (*, †, ‡, §, ¶) become Note elements read at the
    end of their page, after the body text they annotate, instead of between body paragraphs."""
    for k, els in enumerate(pages):
        body = [text_of(e).strip() for e in els if str(e.get("role")) == "P" and not NUMMARK.match(text_of(e) or "")]
        nxt = next((text_of(e).strip() for e in (pages[k + 1] if k + 1 < len(pages) else []) if str(e.get("role")) != "Artifact"), "")
        runs_on = bool(body and body[-1]) and body[-1][-1] not in ".!?:;\"”’)" and nxt[:1].islower()
        for e in numbered_notes(els, runs_on):
            e["role"] = "Note"
        notes = [e for e in els if str(e.get("role")) == "P" and FOOTMARK.match(text_of(e) or "")]
        if not notes or len(notes) == len([e for e in els if str(e.get("role")) == "P"]):
            continue  # a page of only marked paragraphs is a list of notes, leave it
        for e in notes:
            e["role"] = "Note"  # moved to the page's end when the tree is built, not here:
            # the model's order stays intact for word alignment


def rect_of(e, page):
    b = e.get("bbox")
    if not (isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)):
        return None
    r = page.rect
    return Rect(r.x0 + b[0] / 1000 * r.width, r.y0 + b[1] / 1000 * r.height,
                     r.x0 + b[2] / 1000 * r.width, r.y0 + b[3] / 1000 * r.height)


def text_of(e):
    t = e.get("text")
    if isinstance(t, list):
        t = " ".join(map(str, t))
    t = str(t or "")
    if e.get("role") == "LI" and e.get("label") and not t.lstrip().startswith(str(e["label"])):
        t = f"{e['label']} {t}"
    return t


# ---------------------------------------------------------------- step 1: invisible text on scans
def needs_text_layer(page) -> bool:
    return len(page.text().strip()) < 50


def _own_words(page) -> set:
    """The words a page shows as real text: a cover's title, a slide's heading over a picture of its text."""
    if not any(c[3] != 3 and c[0].isalnum() for c in page.chars()):
        return set()
    return _model_words([{"text": " ".join(w[4] for w in page.words())}]) - {""}


def _model_words(els):
    out = set()
    for e in els:
        rows = e.get("rows") if e.get("role") == "Table" else None
        txt = " ".join(" ".join(map(str, r)) if isinstance(r, list) else str(r) for r in rows) if rows else text_of(e)
        out.update(re.sub(r"\W", "", w.lower()) for w in txt.split())
    return out


def _unembedded_fonts(pg):
    fonts = pg.obj.get("/Resources", {}).get("/Font", {})
    out = []
    for k in (fonts.keys() if hasattr(fonts, "keys") else []):
        f = fonts[k]
        if str(f.get("/Subtype")) == "/Type0":
            df = f.get("/DescendantFonts")
            f = df[0] if df is not None and len(df) else f
        fd = f.get("/FontDescriptor")
        if fd is None or not any(x in fd for x in ("/FontFile", "/FontFile2", "/FontFile3")):
            out.append(str(k))
    return out


def poor_ocr_layer(page, els, threshold=0.85, pg=None):
    """True when the page's only text is an invisible OCR layer that disagrees with the model's
    reading (a scan with bad OCR), or is set in fonts the file does not embed (its glyphs cannot
    be checked and often hit .notdef, PDF/UA 7.21.8). Replacing it changes nothing visible."""
    chars = [c for c in page.chars() if not c[4] and not c[0].isspace()]
    if not chars or not els or any(c[3] != 3 for c in chars):
        return False
    if any(c[0] in ("\x00", "\ufffd") for c in chars):  # unmapped glyphs (PDF/UA 7.21.8)
        return True
    if pg is not None and _unembedded_fonts(pg):
        return True
    pw = [w for w in (re.sub(r"\W", "", w[4].lower()) for w in page.words()) if len(w) > 1]
    if len(pw) < 20:
        return False
    mw = _model_words(els)
    return sum(w in mw for w in pw) / len(pw) < threshold


def unreadable_text(page, els, threshold=0.6):
    """True when a page's visible text cannot be read back as what the page shows: most of its
    words are unmapped glyphs or match nothing in the model's reading of the rendered page
    (broken or missing Unicode maps, Type 3 fonts drawn as pictures). Such a page is handled
    like a scan: the printed glyphs stay and become artifacts, and the model's reading is laid
    over them as invisible text that carries the tags."""
    chars = [c for c in page.chars() if not c[4] and not c[0].isspace() and c[3] != 3]
    if len(chars) < 80 or not els:
        return False
    bad = sum(c[0] in ("\x00", "\ufffd") or 0xE000 <= ord(c[0]) <= 0xF8FF for c in chars)
    if bad / len(chars) > 0.15:
        return True
    allw = [re.sub(r"\W", "", w[4].lower()) for w in page.words()]
    allw = [w for w in allw if w]
    pw = [w for w in allw if len(w) > 1]
    # text the model simply left out (chart labels, notices inside a map) is not broken text:
    # broken text is letter-spaced ("T o t a l") or glued into runs that match no word
    run, spaced = 0, 0  # words inside runs of 4+ single letters: "T o t a l", not maths' "x" and "j"
    for w in allw + [""]:
        if len(w) == 1 and w.isalpha():
            run += 1
        else:
            spaced += run if run >= 4 else 0
            run = 0
    singles = spaced / max(1, len(allw))
    if len(allw) < 30 or singles < 0.3:
        return False
    mw = _model_words(els)
    return not pw or sum(w in mw for w in pw) / len(pw) < threshold


def _norm_words(t):
    return [w for w in (re.sub(r"\W", "", x.lower()) for x in t.split()) if len(w) > 1]


def cell_boxes(e, r):
    """[(box, text)] of a table's cells, evenly laid out in its box."""
    rows, out = [x if isinstance(x, list) else [x] for x in e["rows"]], []
    h = r.height / len(rows)
    for i, row in enumerate(rows):
        w = r.width / max(1, len(row))
        for j, cell in enumerate(row):
            if str(cell).strip():
                out.append((Rect(r.x0 + j * w, r.y0 + i * h, r.x0 + (j + 1) * w, r.y0 + (i + 1) * h), str(cell)))
    return out


def own_boxes(i, e, r) -> list:
    """[(box, text, whose)] of element i's text for the invisible layer: one box, or one for each cell."""
    if e.get("role") == "Table" and isinstance(e.get("rows"), list) and e["rows"]:
        rows = [x if isinstance(x, list) else [x] for x in e["rows"]]
        at = [(a, b) for a, row in enumerate(rows) for b, cell in enumerate(row) if str(cell).strip()]
        return [(box, t, (i, a, b, 0)) for (box, t), (a, b) in zip(cell_boxes(e, r), at)]
    t = text_of(e)
    first = t.split()[:1]
    label = str(e.get("role")) == "LI" and len(t.split()) > 1 and first and _is_marker(first[0], e.get("label"))
    return [(r, t, (i, None, None, int(bool(label))))] if t.strip() else []


def _pieces(letters):
    """Wording in pieces of twelve letters (all of it when shorter), to be looked for on a page."""
    return [letters[k:k + 12] for k in range(0, max(1, len(letters) - 11), 6)]


def words_in_pictures(rdoc, pages, share=0.25):
    """Names and addresses printed inside the picture at the head of a letter: the model reads them as a
    header, without a place, and the page's text does not have them. They are said with the picture they
    stand next to in the reading. Returns how many."""
    letters = lambda t: re.sub(r"[\W_]", "", str(t)).lower()  # noqa: E731
    n = 0
    for page, els in zip(rdoc, pages):
        have = letters(page.text())
        if not have or needs_text_layer(page):
            continue  # a scan gets a text layer

        def pictured(e):
            t = letters(text_of(e))
            return (e.get("_unhidden") and e.get("role") == "P" and not e.get("bbox") and len(t) >= 4
                    and sum(b in have for b in _pieces(t)) < share * len(_pieces(t)))
        at = [k for k, e in enumerate(els) if pictured(e)]
        for k in at:
            # (other lines of the letterhead may stand between, printed as text)
            near = [j for step in (-1, 1) for j in [next((j for j in range(k + step, len(els) if step > 0 else -1, step)
                                                          if not els[j].get("_unhidden")), None)]
                    if j is not None and str(els[j].get("role")) == "Figure"]
            if not near:
                continue
            fig, words = els[near[0]], " ".join(text_of(els[k]).split())
            alt = str(fig.get("alt") or fig.get("text") or "").strip()
            if letters(words) not in letters(alt):
                fig["alt"] = f"{alt.rstrip('.')}. {words}" if alt else words
            els[k]["_gone"] = True
            n += 1
        els[:] = [e for e in els if not e.pop("_gone", None)]
    return n


def missing_text_boxes(page, els, share=0.25, prev_text=""):
    """(box, text, whose) for what is drawn as pixels on a page that also has real text: its box holds ink but
    (almost) no text, and the page's text does not have its wording. It gets invisible text in its box."""
    words = page.words()
    if not _norm_words(" ".join(w[4] for w in words)):
        return []
    letters = lambda t: re.sub(r"[\W_]", "", str(t)).lower()  # noqa: E731
    have, out = letters("".join(w[4] for w in words)), []
    for i, e in enumerate(els):
        role = str(e.get("role") or "")
        if role.lower() in ("figure", "formula", "artifact"):
            continue
        r = rect_of(e, page)
        table = role == "Table"
        if table and not (isinstance(e.get("rows"), list) and e["rows"]):
            continue
        t = " ".join(str(c) for x in e["rows"] for c in (x if isinstance(x, list) else [x])) if table else text_of(e)
        said, ws = letters(t), _norm_words(t)
        if r is None or r.is_empty or len(said) < 4 or 100 * len(re.findall(r"[=^\\\\]|\w_\w", t)) > len(t) and not table:
            continue  # (mathematics is written one way in a reading and another in the file)
        bits = _pieces(said)
        if table:  # cell by cell: the file may hold them in another order
            bits = [c for c in (letters(c) for x in e["rows"] for c in (x if isinstance(x, list) else [x])) if len(c) > 2] or bits
        if sum(b in have for b in bits) >= share * len(bits):
            continue
        # text-layer words already in the box (a garbled OCR layer) would be read twice
        inside = sum(len(w[4]) for w in words if r.contains_point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))
        if inside >= (0.1 if table or len(ws) < 4 else 0.3) * len(t.replace(" ", "")):
            continue
        # the model sometimes repeats text from the page before (its context); and text that
        # is only pixels still leaves ink in its box
        runs = [f" {' '.join(ws[k:k + 3])} " for k in range(len(ws) - 2)]
        if prev_text and len(ws) >= 4 and sum(x in prev_text for x in runs) >= 0.8 * len(runs):
            continue
        if page.drawn(r) < 0.02:
            continue
        out += own_boxes(i, e, r)
    return out


def missing_lines(page, els, least=3):
    """[(box, text)] of the parts of paragraphs that are drawn as shapes while the rest is text: a run of words
    the model read and the page's text lacks, between words it has, where something other than text is drawn."""
    words = [w for w in page.words() if _norm(w[4])]
    if not words:
        return []
    have, out = "".join(_norm(w[4]) for w in words), []
    lines, owns = {}, [{_norm(t) for t in text_of(e).split()} for e in els]
    for w in words:
        lines.setdefault(w[5:7], []).append(_norm(w[4]))
    # a line belongs to the paragraph that has most of its words, though others may have some
    share = [{k: sum(t in own for t in ln) / len(ln) for k, ln in lines.items()} for own in owns]
    most = {k: max((s[k] for s in share), default=0) for k in lines}
    for e, mine_of in zip(els, share):
        r = rect_of(e, page)
        if r is None or r.is_empty or str(e.get("role")).lower() in ("artifact", "figure", "formula", "table"):
            continue
        said = [t for t in text_of(e).split() if _norm(t)]
        if len(said) <= least or all(_norm(" ".join(said[k:k + least])) in have for k in range(0, len(said) - least + 1, least)):
            continue
        slack = 0.03 * page.rect.height
        near = [w for w in words if r.x0 - 12 <= (w[0] + w[2]) / 2 <= r.x1 + 12 and r.y0 - slack <= (w[1] + w[3]) / 2 <= r.y1 + slack]
        near = [w for w in near if mine_of[w[5:7]] >= max(0.5, 0.9 * most[w[5:7]])]
        got = difflib.SequenceMatcher(None, [_norm(t) for t in said], [_norm(w[4]) for w in near], autojunk=False)
        blocks = [b for b in got.get_matching_blocks() if b.size >= 2 or b.size and len(_norm(said[b.a])) >= 6]
        if not blocks:
            continue
        mine = [w for b in blocks for w in near[b.b:b.b + b.size]]
        x0, x1, high = min(r.x0, *(w[0] for w in mine)), max(r.x1, *(w[2] for w in mine)), sorted(w[3] - w[1] for w in mine)[len(mine) // 2]
        edges = [(0, None, 0), *((b.a + b.size, near[b.b + b.size - 1], b.b + b.size) for b in blocks)]
        starts = [*((b.a, near[b.b], b.b) for b in blocks), (len(said), None, None)]
        for (a, before, i), (z, after, j) in zip(edges, starts):
            text = " ".join(said[a:z])
            bits = _pieces(_norm(text))
            if z - a < least or len(_norm(text)) < 10 or sum(b in have for b in bits) >= 0.5 * len(bits):
                continue
            if before and after and sum(len(_norm(w[4])) for w in near[i:j]) >= 0.3 * len(_norm(text)):
                continue  # other words stand there: the model misread them
            top = before[3] if before else min(r.y0, after[1]) - high
            low = after[1] if after else max(r.y1, before[3]) + high
            if low - top >= 0.6 * high:
                box = Rect(x0, max(0, top), x1, low)  # lines of their own
            elif before and x1 - before[2] >= 30:
                box = Rect(before[2] + 2, before[1], after[0] - 2 if after and abs(after[1] - before[1]) < 3 else x1, before[3])
            elif after and after[0] - x0 >= 30:
                box = Rect(x0, after[1], after[0] - 2, after[3])
            else:
                continue
            if not box.is_empty and page.bare(box) >= 0.02:
                out.append((box, text))
    return out


def definition_lists(pages, rdoc, min_run=2):
    """Paragraphs that open with a short term in its own font ("leqno Place equation numbers
    on the left.", the option name in typewriter), two or more in a row at the same left edge,
    are a definition list: each becomes a list item whose label is the term."""
    for page, els in zip(rdoc, pages):
        words = page.words()
        chars = [(c[1], c[2]) for c in page.chars() if not c[0].isspace() and not c[1].is_empty and c[2]]

        def font_at(w):
            cx = [f for r, f in chars if w[0] - 0.5 <= (r.x0 + r.x1) / 2 <= w[2] + 0.5 and w[1] - 0.5 <= (r.y0 + r.y1) / 2 <= w[3] + 0.5]
            return max(dict.fromkeys(cx), key=cx.count) if cx else None
        cand = []
        for k, e in enumerate(els):
            r = rect_of(e, page) if e.get("role") == "P" else None
            t = text_of(e).split()
            if r is None or len(t) < 3 or len(t[0]) > 32:
                continue
            first = [w for w in words if r.contains_point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)]
            if len(first) < 2:
                continue
            y0 = min(w[1] for w in first)
            h = max(1.0, min(w[3] - w[1] for w in first if w[1] - y0 < 3))
            line = sorted((w for w in first if w[1] - y0 < 0.6 * h), key=lambda w: w[0])
            if len(line) < 3:
                continue
            fonts = [font_at(w) for w in line]
            body = max(dict.fromkeys(fonts[1:]), key=fonts[1:].count)
            # the term: up to three leading words in another font than the line's own
            cut = next((j for j in range(1, min(4, len(line))) if fonts[j] == body), None)
            if cut is None or None in fonts[:cut] or any(f == body for f in fonts[:cut]) or len(t) - cut < 2:
                continue
            term = " ".join(w[4] for w in line[:cut])
            # a section number ("3.1  Introduction") or a leader-dotted TOC line is not a term
            if re.fullmatch(r"[\d.()]+|[IVXivx]+\.?|[A-Za-z]\.?", line[0][4]) or "..." in text_of(e).replace(" ", ""):
                continue
            if _norm(term) != _norm(" ".join(t[:cut])):
                continue
            cand.append((k, line[0][0], cut))
        runs, cur = [], []
        for k, x, n in cand:
            if cur and k == cur[-1][0] + 1 and abs(x - cur[-1][1]) < 4:
                cur.append((k, x, n))
            else:
                if len(cur) >= min_run:
                    runs.append(cur)
                cur = [(k, x, n)]
        if len(cur) >= min_run:
            runs.append(cur)
        for run in runs:
            for k, _, n in run:
                e = els[k]
                w = text_of(e).split()
                e["role"], e["label"], e["text"] = "LI", " ".join(w[:n]), " ".join(w[n:])
    return pages


def add_text_layers(pdf, rdoc, pages, replaced=None, overlaid=None, partial=None):
    """Write each element's text, invisibly, into its box on pages without a text layer. A scan
    whose invisible OCR layer disagrees with the model's reading gets that layer replaced.
    pdf: pikepdf document (written); rdoc: pdfpage document of the same file (read)."""
    added = []
    writer = pdfpage.InvisibleText(pdf, FONT) if FONT else None
    for pno, (page, els) in enumerate(zip(rdoc, pages)):
        pg = pdf.pages[pno]
        stripped = False
        poor = poor_ocr_layer(page, els, pg=pg)
        if writer is None and els and (poor or needs_text_layer(page)):
            raise RuntimeError("a scanned page needs a font for its text layer and none was found: "
                               "install the Liberation fonts (package fonts-liberation)")
        if poor:
            pdfpage.strip_text(pdf, pg)
            stripped = True
            if replaced is not None:
                replaced.append(pno)
        overlay = not stripped and not needs_text_layer(page) and writer is not None and unreadable_text(page, els)
        if overlay and overlaid is not None:
            overlaid.add(pno)
        if not (stripped or overlay or needs_text_layer(page)) or not els or writer is None:
            # a page with a text layer can still show text that is only pixels (a scanned inset,
            # a pasted picture of a paragraph): what the model read there would vanish untagged
            prev = f" {' '.join(_norm_words(' '.join(text_of(e) for e in pages[pno - 1])))} " if pno else ""
            boxes = missing_text_boxes(page, els, prev_text=prev) + missing_lines(page, els) if els and writer is not None else []
            own = {b[2][0] for b in boxes if len(b) > 2}
            boxes += [(Rect(r.x0, r.y0, r.x0 + 12, r.y0 + 13), e["label"], (i, None, None, 1)) for i, e in enumerate(els) if e.get("_drawn")
                      and i not in own and writer is not None and (r := rect_of(e, page)) is not None]  # a box that is drawn, before words that are text
            if boxes:
                writer.write(pg, page, boxes)
                if partial is not None:
                    partial[pno] = len(boxes)
            continue
        rects = [rect_of(e, page) for e in els]
        # elements without a box: place them in the gap between the neighbouring boxes
        m = 50
        for k, r in enumerate(rects):
            if r is None or r.is_empty:
                prev = next((rects[j] for j in range(k - 1, -1, -1) if rects[j] is not None and not rects[j].is_empty), None)
                nxt = next((rects[j] for j in range(k + 1, len(rects)) if rects[j] is not None and not rects[j].is_empty), None)
                y0 = prev.y1 if prev else m
                y1 = nxt.y0 if nxt and nxt.y0 > y0 + 8 else y0 + 14
                rects[k] = Rect(m, y0, page.rect.width - m, y1)
        boxes = []
        own = set() if stripped or overlay else _own_words(page)
        for i, (e, r) in enumerate(zip(els, rects)):
            if r is None or r.is_empty:
                continue
            said = _model_words([e]) - {""}
            if own and said and len(said & own) >= 0.8 * len(said):
                continue  # real text already: a second, invisible copy would be read again
            if str(e.get("role")).lower() != "figure":
                boxes += own_boxes(i, e, r)
        if boxes or not own:
            added.append(pno)
            writer.write(pg, page, boxes)
    if writer is not None:
        writer.finish()
    _told.unwritten = writer.unwritten if writer else 0
    return added


# ---------------------------------------------------------------- step 2: content-stream walk
def mul(a, b):
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def strip_marked(ops):
    """The operators without old marks. The marks that put content on a layer stay: without them, what is
    on a hidden layer would show."""
    out, kept = [], []
    for o, op in ops:
        n = str(op)
        if n in ("BDC", "BMC"):
            kept.append(n == "BDC" and str(o[0]) in ("/OC", pdfpage.OWN))
            if not kept[-1]:
                continue
        elif n == "EMC":
            if not kept or not kept.pop():
                continue
        elif n in ("MP", "DP"):
            continue
        out.append((o, op))
    return out


def layer_hidden(pdf, oc) -> bool:
    """Whether what belongs to this layer (or group of layers) is hidden when the file is opened."""
    if not isinstance(oc, pikepdf.Dictionary):
        return False
    if oc.get("/Type") == "/OCMD":
        gs = oc.get("/OCGs")
        gs = [g for g in (gs if isinstance(gs, Array) else [gs]) if isinstance(g, pikepdf.Dictionary)]
        off = [layer_hidden(pdf, g) for g in gs]
        return bool(off) and {"/AllOn": any(off), "/AnyOff": not any(off), "/AllOff": not all(off)}.get(str(oc.get("/P")), all(off))
    d = (pdf.Root.get("/OCProperties") or {}).get("/D") or {}

    def listed(k):
        return any(isinstance(g, pikepdf.Dictionary) and g.objgen == oc.objgen for g in d.get(k) or [])
    return not listed("/ON") if str(d.get("/BaseState", "/ON")) == "/OFF" else listed("/OFF")


_W = re.compile(r"[^\W_]+")  # letters and digits of any script


def _norm(w):
    """The letters and digits of a word, to find it on the page. Left out are what the page draws or stores in
    another way than a model writes it: lowered digits, the italics of mathematics, a Greek letter or two."""
    if not w.isascii():
        w = unicodedata.normalize("NFKC", "".join(c for c in w if not unicodedata.decomposition(c).startswith("<sub")
                                                  and not 0x1D400 <= ord(c) <= 0x1D7FF))
        greek = [c for c in w if "\u0370" <= c <= "\u03ff"]
        if 0 < len(greek) < 3:
            w = "".join(c for c in w if c not in greek)
    return "".join(_W.findall(w.lower()))


BULLETS = {"o", "•", "▪", "–", "■", "◦", "‣", "\uf0b7", "\uf0a7"}


COUNTED = re.compile(r"\(?(?:\d+(?:\.\d+)*|[A-Za-z]|[ivxlcdm]+|[IVXLCDM]+)[.)]|\[\d+\]")


def _is_marker(t, label="") -> bool:
    """Whether a word at the start of a list item is its bullet, or the number or letter the model read there."""
    if t in BULLETS or len(t) == 1 and unicodedata.category(t)[0] in "SCP" and t not in "\"'“”‘’«»([{¿¡$€£#&@":
        return True
    return bool(COUNTED.fullmatch(t)) and _norm(t) == _norm(str(label or ""))


def list_markers(els, words, lab, tok, on_page) -> dict:
    """{element: (box, text)} of the bullet, number or letter in front of each list item, as printed."""
    first = {}
    for k, i in enumerate(lab):
        if i is not None and tok[k] is not None and str(els[i].get("role")) == "LI" and _norm(words[k][4]) \
                and (i not in first or tok[k] < tok[first[i]]):
            first[i] = k
    out = {}
    for i, k in first.items():
        w = words[k]
        if not _is_marker(w[4], els[i].get("label")):
            left = [v for v in on_page if v[2] <= w[0] + 1 and _gap_after(v, w) < 45
                    and min(v[3], w[3]) - max(v[1], w[1]) > 0.5 * min(v[3] - v[1], w[3] - w[1])]
            w = max(left, key=lambda v: v[2], default=None)
            if w is None or not _is_marker(w[4], els[i].get("label")):
                continue
        out[i] = (Rect(*w[:4]), w[4])
    return out


def _stands_in(box, p) -> bool:
    """Whether text drawn from p is in this marker's box and on its line: the line above can reach into the box."""
    return box.x0 - 1 <= p.x <= box.x1 + 0.5 and abs(p.y - box.y0 - 0.8 * box.height) <= 0.35 * box.height


def list_numbering(labels) -> str:
    """The ListNumbering value that says how these items are marked."""
    first = labels[0]
    if len(first) == 1 and not first.isalnum() or first == "o":
        return "Circle" if first in "o◦○" else "Square" if first in "▪■□❑\uf0a7" else "Disc"
    names = [re.sub(r"[^0-9A-Za-z]", "", t) for t in labels]
    if names[0][:1].isdigit():
        return "Decimal"
    case = "Upper" if names[0].isupper() else "Lower"
    roman = all(re.fullmatch(r"[ivxlcdm]+", n.lower()) for n in names) and \
        (names[0].lower() == "i" or any(len(n) > 1 for n in names))
    return case + ("Roman" if roman else "Alpha")


def _gap_after(a, b) -> float:
    """Room between the end of word a and the start of word b on one line."""
    return b[0] - a[2]


def margin_line_numbers(words, els, least=8) -> set:
    """Boxes of printed line numbers (drafts, bills, pleadings): a column of whole numbers counting up by
    one outside all other text, which the model did not read as content. Read aloud they would land in
    the middle of sentences."""
    nums = [w for w in words if w[4].isdigit() and len(w[4]) <= 4]
    if len(nums) < least:
        return set()
    said = set(t for e in els if str(e.get("role")).lower() != "artifact"
               for x in [text_of(e)] + [str(c) for row in e.get("rows") or [] for c in (row if isinstance(row, list) else [row])]
               for t in x.split())
    for side in (2, 0):  # right-aligned numbers first
        for w in nums:
            col = sorted((v for v in nums if abs(v[side] - w[side]) <= 1.5), key=lambda v: v[1])
            if len(col) < least:
                continue
            steps = [int(b[4]) - int(a[4]) for a, b in zip(col, col[1:])]
            if sum(d == 1 for d in steps) < 0.9 * len(steps) or sum(v[4] in said for v in col) > 0.5 * len(col):
                continue
            x0, x1 = min(v[0] for v in col), max(v[2] for v in col)
            rest = [v for v in words if v not in col and v[3] > col[0][1] and v[1] < col[-1][3]]
            if rest and (all(v[0] > x1 + 6 for v in rest) or all(v[2] < x0 - 6 for v in rest)):
                return set(tuple(v[:4]) for v in col)
    return set()


SHY = "\u00ad"


def soft_hyphens(page, els):
    """[Rect] of the word parts on a page whose hyphen only breaks the word at the end of a line: the reading
    has the word whole ("undervisning") and nowhere with a hyphen, as it would "long-term"."""
    words = page.words()
    ends = [k for k, w in enumerate(words[:-1]) if len(w[4]) > 2 and w[4][-1] in "-\u2010\u00ad" and w[4][-2].isalpha()
            and words[k + 1][4][0].isalpha() and (words[k + 1][1] > w[1] + 0.5 * (w[3] - w[1]) or words[k + 1][3] < w[1])]
    if not ends:
        return []
    said = " ".join(" ".join([text_of(e)] + [str(c) for r in e.get("rows") or [] for c in (r if isinstance(r, list) else [r])])
                    for e in els if isinstance(e, dict)).lower().replace("\u2010", "-").replace("\u2011", "-")
    whole = set(re.findall(r"[^\W\d_]+", said))
    split = set(re.findall(r"(?=(?<![^\W\d_])([^\W\d_]+-\s?[^\W\d_]+))", said))
    split = {x.replace(" ", "") for x in split}
    out = []
    for k in ends:
        a, b = re.search(r"([^\W\d_]+)\W$", words[k][4].lower()), re.match(r"[^\W\d_]+", words[k + 1][4].lower())
        if a and b and a[1] + b[0] in whole and f"{a[1]}-{b[0]}" not in split:
            x0, y0, x1, y1 = words[k][:4]
            out.append(Rect(x0, y0, x1, y1 + 1))
    return out


def _with_soft_hyphen(operands, op, wide):
    """The same text operator with its last letter, a line-end hyphen, marked as a soft hyphen: a reader
    joins the word, and the page looks as before."""
    kerned = str(op) == "TJ"
    arr = list(operands[0]) if kerned else [operands[-1]]
    step = 2 if wide else 1
    for k in range(len(arr) - 1, -1, -1):
        if not isinstance(arr[k], pikepdf.String):
            continue
        b = bytes(arr[k])
        n = len(b)
        while not wide and n and b[n - 1] == 32:
            n -= 1
        if n < step:
            continue
        if n % step:  # not whole letters: leave it as it is
            break
        head, tail = arr[:k] + ([pikepdf.String(b[:n - step])] if n > step else []), [pikepdf.String(b[n - step:])] + arr[k + 1:]
        put = lambda a: ([Array(a)], Operator("TJ")) if kerned else ([a[0]], Operator("Tj"))  # noqa: E731
        return ([put(head)] if head else []) + [([Name("/Span"), Dictionary(ActualText=String(SHY))], Operator("BDC")),
                                                put(tail), ([], Operator("EMC"))]
    return [(operands, op)]


def _broken_addresses(words, ws, known, least=12):
    """{word: the word it goes on from} for long words (web addresses) that stand on several lines and
    are one word in the model's text. Their first piece becomes the whole in ws, the others match nothing."""
    from difflib import SequenceMatcher
    long, tails = [t for t in known if len(t) >= least], {}

    def below(k):
        """The word after k when it opens the next line. By position: a line that ends in a hyphen has
        the same line number as the one after it."""
        if k + 1 >= len(words) or ws[k + 1] == "\x00":
            return None
        a, b = words[k], words[k + 1]
        return k + 1 if 0.5 < (b[1] - a[1]) / max(a[3] - a[1], 1) < 2.5 else None

    for k in range(len(words)):
        if len(ws[k]) < 3 or ws[k] == "\x00" or below(k) is None or not re.search(r"/|www|\w\.\w", words[k][4]):
            continue
        want = [t for t in long if len(t) > len(ws[k]) and t.startswith(ws[k])]
        joined, parts, at = ws[k], [], k
        while want and len(parts) < 6:
            j = below(at)  # None also when more words follow on the line: the address ended there
            if j is None:
                break
            joined += ws[j]
            parts.append(j)
            # the model may misread a letter or two of a long address
            near = [(t == joined, SequenceMatcher(None, joined, t, autojunk=False).ratio(), t)
                    for t in want if abs(len(t) - len(joined)) <= 0.1 * len(t)]
            _, like, whole = max(near, default=(False, 0, None))  # of two much alike, the closer one
            if like >= 0.93:
                ws[k] = whole
                for j in parts:
                    ws[j] = "\x00"
                    tails[j] = k
                break
            want = [t for t in want if len(t) > len(joined)]
            at = j
    return tails


def _twins_in_place(words, ws, seq, owner, boxes, run=4) -> dict:
    """{word: token} for elements that are much alike (titles that differ in a word: half of the shorter
    one is runs of the other's words), by where they stand. A page may store them in any order, and
    matching by order alone then gives one the words of another. Left to the order when the boxes have
    drifted: when the words in an element's place are more like another one's."""
    import difflib
    mine, holds = {}, {}
    for j, i in enumerate(owner):
        if i in boxes:
            mine.setdefault(i, []).append(j)
    for i, js in mine.items():
        for n in range(len(js) - run + 1):
            holds.setdefault(tuple(seq[j] for j in js[n:n + run]), set()).add(i)
    group = {i: i for i in mine}

    def head(i):
        while group[i] != i:
            i = group[i]
        return i
    shared = Counter()
    for who in holds.values():
        shared.update((a, b) for a in who for b in who if a < b)
    for (a, b), n in shared.items():
        if n + run - 1 >= 0.5 * min(len(mine[a]), len(mine[b])):
            group[head(b)] = head(a)
    groups = {}
    for i in mine:
        groups.setdefault(head(i), []).append(i)
    out = {}
    for like in groups.values():
        if len(like) < 2:
            continue
        there = {i: [] for i in like}
        for k, w in enumerate(words):
            if ws[k] == "\x00":
                continue
            cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
            far, i = min((max(b[0] - cx, cx - b[2], 0) + max(b[1] - cy, cy - b[3], 0), i) for i in like for b in [boxes[i]])
            if far == 0:
                # boxes are drawn wide and may overlap: the one whose middle is nearer, by its height
                i = min((abs(cy - (b[1] + b[3]) / 2) / (b[3] - b[1]), i) for i in like for b in [boxes[i]]
                        if b[0] <= cx <= b[2] and b[1] <= cy <= b[3])[1]
                there[i].append(k)
        said = {i: Counter(seq[j] for j in mine[i]) for i in like}
        got, drifted = {}, False
        for i in like:
            seen = Counter(ws[k] for k in there[i])
            hit = {o: (seen & said[o]).total() for o in like}
            if any(hit[o] > hit[i] and hit[o] / said[o].total() > hit[i] / said[i].total() for o in like):
                drifted = True
                break
            if hit[i] < 0.8 * len(mine[i]):
                continue
            ks, js = there[i], mine[i]
            for _ in range(4):
                blocks = [b for b in difflib.SequenceMatcher(None, [ws[k] for k in ks], [seq[j] for j in js], autojunk=False)
                          .get_matching_blocks() if b.size]
                if not blocks:
                    break
                pairs = {ks[b.a + n]: js[b.b + n] for b in blocks for n in range(b.size)}
                got.update(pairs)
                ks, js = [k for k in ks if k not in pairs], [j for j in js if j not in set(pairs.values())]
        if not drifted:
            out.update(got)
    return out


def leader_dots(page, least=5) -> list:
    """The boxes of leader dots: five or more dots in a row, evenly spaced. They lead the eye from an
    entry to its page number and are never read."""
    out, run = [], []

    def close():
        if len(run) >= least:
            out.append(Rect(run[0].x0, min(r.y0 for r in run), run[-1].x1, max(r.y1 for r in run)))
        run.clear()
    for c in page.chars():
        if c[0].isspace():
            continue
        if c[0] not in ".\u2024\u00b7\u2026":
            close()
            continue
        r = c[1]
        if run and not (abs(r.y1 - run[-1].y1) < 1 and 0 < r.x0 - run[-1].x0 < 15
                        and (len(run) < 2 or abs((r.x0 - run[-1].x0) - (run[-1].x0 - run[-2].x0)) < 1)):
            close()
        run.append(r)
    close()
    return out


class Assigner:
    """Maps a point in PDF user space to an element index (or artifact / orphan).

    Snap step: the page's own words (native text layer, or the invisible layer we wrote) are
    aligned to the model's element texts by token sequence (difflib), so every word knows
    its element even when the model gave no box. A text-showing operator then belongs to
    the element of the word under its start point."""

    def __init__(self, page, els):
        import difflib
        self.tm = page.matrix
        self.soft = soft_hyphens(page, els)
        self.leaders = leader_dots(page)
        # dots with words close behind them are a blank in a sentence, to be filled in: they are read
        self.leaders = [r for r in self.leaders if not any(
            w[1] < (r.y0 + r.y1) / 2 < w[3] and r.x1 - 1 <= w[0] < r.x1 + 12 and re.match(r"[^\W\d_]{2,}", w[4])
            and not re.fullmatch(r"[ivxlc]+|page|side|seite", w[4], re.I)
            or w[0] < r.x0 and w[2] > r.x1 and w[1] < (r.y0 + r.y1) / 2 < w[3] and re.search(r"\.{5,}[^\W\d_]{2,}", w[4])
            for w in page.words())]
        # the model's figure boxes (page space): an image drawn inside one is that Figure's content
        self.figures = [(i, rect_of(e, page)) for i, e in enumerate(els)
                        if str(e.get("role")) == "Figure" and rect_of(e, page) is not None]
        pr = page.rect
        # text outside the visible page (a printer's proof line above the crop) is never read
        self.visible = (pr.x0, pr.y0, pr.x1, pr.y1)
        words = [w for w in page.words() if _norm(w[4]) and w[2] > pr.x0 and w[0] < pr.x1 and w[3] > pr.y0 and w[1] < pr.y1]
        self.line_numbers = margin_line_numbers(words, els)
        self.table_ids = {i for i, e in enumerate(els) if str(e.get("role")) == "Table"}
        words = [w for w in words if w[:4] not in self.line_numbers]
        seq, owner = [], []
        self.cell_of = {}  # token position -> (row, column) of the model's table cell holding it
        for i, e in enumerate(els):
            if e.get("role") == "Table":
                for r, row in enumerate(e.get("rows") or []):
                    for c, cell in enumerate(row if isinstance(row, list) else [row]):
                        for t in str(cell).split():
                            if _norm(t):
                                self.cell_of[len(seq)] = (r, c)
                                seq.append(_norm(t))
                                owner.append(i)
                continue
            for t in text_of(e).split():
                if _norm(t):
                    seq.append(_norm(t))
                    owner.append(i)
        # Words printed without a space between them ("III.Review", "OurGoverning") are two to the model: cut, or they
        # match nothing and fall to the line below
        known, every, cut = set(seq), range(len(seq)), []
        for w in words:
            js = _run_of(_norm(w[4]), seq, every) if len(_norm(w[4])) >= 4 and _norm(w[4]) not in known else None
            cut += js and _cut_word(page, w, [seq[j] for j in js]) or [w]
        words = cut
        ws = [_norm(w[4]) for w in words]
        # A drop cap ("T" set large beside "his year...") is a separate word in the PDF but one
        # word ("This") to the model: align the joined form, then give the cap its word's place.
        caps = {}
        hs = sorted(w[3] - w[1] for w in words)
        med = hs[len(hs) // 2] if hs else 0
        for k, w in enumerate(words):
            if len(ws[k]) == 1 and ws[k].isalpha() and med and (w[3] - w[1]) > 2.2 * med:
                nxt = [j for j, v in enumerate(words) if j != k and -3 <= v[0] - w[2] <= 12
                       and w[1] - 2 <= v[1] <= w[1] + (w[3] - w[1]) / 2]
                if nxt:
                    j = min(nxt, key=lambda j: (words[j][1], words[j][0]))
                    caps[k] = j
                    ws[j] = ws[k] + ws[j]
                    ws[k] = "\x00"  # matches no token
        # A web address broken over lines is one long word to the model: align it joined, or its last
        # line falls to whatever stands below
        tails = _broken_addresses(words, ws, set(seq))
        # A word hyphenated across lines ("mis-" / "sion") is one word to the model: align it joined
        for k, w in enumerate(words):
            if w[4].endswith("-") and len(w[4]) > 2 and ws[k] != "\x00":
                same = [v for v in words if v[5:7] == w[5:7] and v[0] > w[0]]
                if same:
                    continue  # not at the end of its line
                nxt = [j for j, v in enumerate(words) if v[5] == w[5] and v[6] == w[6] + 1 and v[7] == 0]
                if nxt and ws[nxt[0]] != "\x00":
                    j = nxt[0]
                    tails[j] = k
                    ws[k] = ws[k] + ws[j]
                    ws[j] = "\x00"
        # One word drawn in spaced pieces ("HE" "ADI" "NG", a letter-spaced heading): when the pieces
        # are no words of the model's but joined they are, align them joined
        known = set(seq)
        k = 0
        while k < len(words):
            n = 0
            if ws[k] != "\x00" and ws[k] not in known:
                joined = ws[k]
                for m in range(k + 1, min(k + 8, len(words))):
                    if words[m][5:7] != words[k][5:7] or ws[m] == "\x00":
                        break
                    joined += ws[m]
                    if len(joined) >= 4 and joined in known:
                        n = m - k
                        break
            if n:
                ws[k] = joined
                for m in range(k + 1, k + n + 1):
                    ws[m] = "\x00"
                    tails[m] = k
            k += n + 1
        lab = [None] * len(words)
        tok = [None] * len(words)  # position of the matched token in the model's text
        # Align in passes: a PDF often stores text out of reading order (a TOC's page numbers
        # before its titles, columns interleaved), so one pass matches only the longest in-order
        # run. Each later pass aligns the still-unmatched words with the still-unused tokens.
        used = [False] * len(seq)
        self.matched = 0
        # the model's boxes (0-1000 of the page) where given: a short run of common words ("NVDA",
        # "free of charge") can match text in another column; it is refused when the word sits
        # clearly outside its element's box and inside another element's
        pw, ph = page.rect.width, page.rect.height
        boxes = {}
        for i, e in enumerate(els):
            b = e.get("bbox")
            if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[2] > b[0] and b[3] > b[1]:
                boxes[i] = (b[0] * pw / 1000 - 0.03 * pw, b[1] * ph / 1000 - 0.03 * ph,
                            b[2] * pw / 1000 + 0.03 * pw, b[3] * ph / 1000 + 0.03 * ph)

        def inside(k, i):
            w = words[k]
            cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
            b = boxes[i]
            return b[0] <= cx <= b[2] and b[1] <= cy <= b[3]

        def misplaced(k, i):
            if i not in boxes or inside(k, i):
                return False
            return any(inside(k, o) for o in boxes if o != i)
        for _ in range(4):
            wi = [k for k in range(len(ws)) if lab[k] is None]
            ti = [j for j in range(len(seq)) if not used[j]]
            if not wi or not ti:
                break
            sm = difflib.SequenceMatcher(None, [ws[k] for k in wi], [seq[j] for j in ti], autojunk=False)
            got = 0
            blocks = [b for b in sm.get_matching_blocks() if b.size]
            for n, blk in enumerate(blocks):
                if blk.size < 2 and self.matched:  # later passes: ignore single-word coincidences
                    continue
                # a run that carries straight on from the match before it to the one after, on the page and
                # in the model's text, is certain whatever its box says (boxes can drift down a page)
                fits = 0 < n < len(blocks) - 1 and all(
                    wi[y.a] - wi[x.a + x.size - 1] <= 3 and ti[y.b] - ti[x.b + x.size - 1] <= 2 and max(x.size, y.size) >= 4
                    for x, y in ((blocks[n - 1], blk), (blk, blocks[n + 1])))
                if blk.size < 6 and not fits and boxes and sum(misplaced(wi[blk.a + k], owner[ti[blk.b + k]])
                                                  for k in range(blk.size)) * 2 > blk.size:
                    continue
                for k in range(blk.size):
                    lab[wi[blk.a + k]] = owner[ti[blk.b + k]]
                    tok[wi[blk.a + k]] = ti[blk.b + k]
                    used[ti[blk.b + k]] = True
                got += blk.size
            self.matched += got
            if not got:
                break
        # what went to a like title by its place in the order goes to the one it stands in
        titles = {i: b for i, b in boxes.items() if re.fullmatch(r"H[1-6]?|Title|Caption", str(els[i].get("role")))}
        place = {k: j for k, j in _twins_in_place(words, ws, seq, owner, titles).items()
                 if lab[k] in titles and lab[k] != owner[j]}
        swaps = Counter(i for k, j in place.items() for i in (lab[k], owner[j]))
        place = {k: j for k, j in place.items() if max(swaps[lab[k]], swaps[owner[j]]) >= 4}  # a word or two proves nothing
        for k, j in place.items():
            if used[j]:  # the two trade places: they are the same word
                o = next(o for o in range(len(words)) if tok[o] == j)
                lab[o], tok[o] = lab[k], tok[k]
            elif tok[k] is not None:
                used[tok[k]] = False
            lab[k], tok[k], used[j] = owner[j], j, True
        for k, j in caps.items():
            if lab[j] is not None:
                lab[k], tok[k] = lab[j], tok[j] - 0.5
        for j, k in tails.items():
            if lab[k] is not None:
                lab[j], tok[j] = lab[k], tok[k] + 0.5
        # unmatched words (a drop cap, a stray glyph) take the label of the nearest matched word on
        # the page, never the previous word in storage order (a drop cap is often stored elsewhere)
        # an unmatched word inside an element's box, equal to one of that element's still-unused
        # words (a lone page number "7" and its artifact), is that word: single-word matches are
        # too weak for the alignment passes, but the box makes them safe
        def claim():
            for k in range(len(words)):
                if lab[k] is not None or ws[k] == "\x00":
                    continue
                hits = [j for j in range(len(seq)) if not used[j] and seq[j] == ws[k]
                        and owner[j] in boxes and inside(k, owner[j])]
                if len({owner[j] for j in hits}) == 1:
                    j = hits[0]
                    lab[k], tok[k], used[j] = owner[j], j, True
        claim()
        # In a table, where the wrong place is the wrong cell: two cells' words printed so close that they
        # read as one ("OwnerStatus") are cut where the model's words meet, and a word spelt a little
        # differently (a slip the model put right) is the unused word it is most like
        for k in range(len(words)):
            if lab[k] is not None or len(ws[k]) < 5:
                continue
            free = [j for j in range(len(seq)) if not used[j] and owner[j] in self.table_ids
                    and (owner[j] not in boxes or inside(k, owner[j]))]
            js = _run_of(ws[k], seq, free)
            if js and (parts := _cut_word(page, words[k], [seq[j] for j in js])):
                words[k] = parts[0]
                words += parts[1:]
                ws[k:k + 1] = [seq[js[0]]]
                ws += [seq[j] for j in js[1:]]
                lab += [owner[j] for j in js[1:]]
                tok += js[1:]
            elif free:
                if any(c.isdigit() for c in ws[k]):
                    continue
                m, js, high = difflib.SequenceMatcher(None, "", ws[k]), None, 0.85
                for t in dict.fromkeys(seq[j] for j in free if abs(len(seq[j]) - len(ws[k])) <= 0.35 * len(ws[k])):
                    m.set_seq1(t)
                    if m.quick_ratio() >= high and (q := m.ratio()) >= high and (js is None or q > high):
                        js, high = [next(j for j in free if seq[j] == t)], q
                if js is None:
                    continue
            else:
                continue
            lab[k], tok[k] = owner[js[0]], js[0]
            for j in js:
                used[j] = True
        # and words matched to an element whose box they lie outside go to the one they are inside,
        # when they complete it ("What is" of another heading, beside this one's "ICT?")
        for i in boxes:
            mine = [j for j in range(len(seq)) if owner[j] == i]
            free = [j for j in mine if not used[j]]
            if not free or len(free) == len(mine):
                continue
            take = {}
            for k in range(len(words)):
                if lab[k] in boxes and lab[k] != i and tok[k] is not None and tok[k] == int(tok[k]) and inside(k, i) and not inside(k, lab[k]):
                    j = next((j for j in free if seq[j] == ws[k] and j not in take), None)
                    if j is not None:
                        take[j] = k
            if len(mine) - len(free) + len(take) >= 0.8 * len(mine):
                for j, k in take.items():
                    used[int(tok[k])] = False
                    lab[k], tok[k], used[j] = i, j, True
        claim()  # a word that moved leaves its place to its like ("(907)" of the next column)
        # two like words, each in the box of the other's element and outside its own, trade places
        alike = {}
        for k in range(len(words)):
            if lab[k] in boxes and tok[k] is not None and tok[k] == int(tok[k]) and not inside(k, lab[k]):
                alike.setdefault(ws[k], []).append(k)
        for ks in alike.values():
            while ks:
                a = ks.pop()
                b = next((b for b in ks if lab[a] != lab[b] and inside(a, lab[b]) and inside(b, lab[a])), None)
                if b is not None:
                    ks.remove(b)
                    lab[a], tok[a], lab[b], tok[b] = lab[b], tok[b], lab[a], tok[a]
        # a word drawn twice in one place (a shadow, a heavier look) belongs where its twin does
        twins = {}
        for k, w in enumerate(words):
            if lab[k] is not None:
                twins.setdefault((ws[k], round(w[0] / 3), round(w[1] / 3)), k)
        for k, w in enumerate(words):
            if lab[k] is None and ws[k] != "\x00":
                at = (round(w[0] / 3), round(w[1] / 3))
                j = next((twins[t] for dx in (0, -1, 1) for dy in (0, -1, 1) if (t := (ws[k], at[0] + dx, at[1] + dy)) in twins), None)
                if j is not None and abs(words[j][0] - w[0]) < 2 and abs(words[j][1] - w[1]) < 2:
                    lab[k], tok[k] = lab[j], tok[j]
        # unmatched words inside the model's figure box (a chart's axis labels and data values,
        # which the model describes in alt text rather than transcribes) belong to the Figure
        fig_boxes = [(i, r) for i, r in self.figures if r is not None and not r.is_empty]
        other_rects = [rect_of(e, page) for e in els if str(e.get("role")) != "Figure"]
        for k, w in enumerate(words):
            if lab[k] is not None or not fig_boxes:
                continue
            cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
            inf = [i for i, r in fig_boxes if r.contains_point(cx, cy)]
            if inf and not any(r is not None and r.contains_point(cx, cy) for r in other_rects):
                lab[k] = inf[0]
        # a bullet standing alone at the start of a line goes with the words after it, not with the
        # line above, which can be nearer
        marks = []
        for w in page.words():
            if w[4] not in BULLETS or w[:4] in self.line_numbers:
                continue
            line = [k for k, v in enumerate(words) if v[:4] != w[:4] and min(v[3], w[3]) - max(v[1], w[1]) > 0.5 * min(v[3] - v[1], w[3] - w[1])]
            after = [k for k in line if _gap_after(w, words[k]) >= 0]
            if not after or any(0 <= _gap_after(words[k], w) < 15 for k in line):
                continue
            j = min(after, key=lambda k: words[k][0])
            if _gap_after(w, words[j]) > 45 or lab[j] is None or tok[j] is None or lab[j] in self.table_ids:
                continue
            own = next((k for k, v in enumerate(words) if v[:4] == w[:4]), None)
            if own is None:
                marks.append((Rect(*w[:4]), lab[j], tok[j] - 0.5))
            elif lab[own] is None:
                lab[own], tok[own] = lab[j], tok[j] - 0.5
        matched = [k for k in range(len(words)) if lab[k] is not None]
        # what leader dots lead to (a page number the model left out) goes with what they lead from
        for r in self.leaders:
            line = [k for k, w in enumerate(words) if min(w[3], r.y1 + 3) - max(w[1], r.y0 - 3) > 0 and w[1] < (r.y0 + r.y1) / 2 < w[3]]
            before = [k for k in line if lab[k] is not None and words[k][0] < r.x0]
            after = [k for k in line if re.fullmatch(r"\W*([A-Za-z]{0,2}[-.]?\d{1,4}([-.–]\d{1,4})*|[ivxlc]{1,7})\W*", words[k][4], re.I) and -2 <= words[k][0] - r.x1 < 25
                     # and nothing follows it closely: "2." opens "2. Date of birth"
                     and not any(j != k and -1 <= words[j][0] - words[k][2] < 8 for j in line)]
            if before and after:
                i, k = max(before, key=lambda k: words[k][0]), min(after, key=lambda k: words[k][0])
                if lab[k] != lab[i]:  # (also when it was taken for the "2." that opens the next entry)
                    lab[k], tok[k] = lab[i], tok[i] + 0.5 if tok[i] is not None else None
        matched = [k for k in range(len(words)) if lab[k] is not None]
        for k, w in enumerate(words):
            if lab[k] is None and matched:
                cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
                j = min(matched, key=lambda j: max(0, max(words[j][0] - w[2], w[0] - words[j][2]))
                        + max(0, max(words[j][1] - w[3], w[1] - words[j][3])) * 2
                        + 0.01 * (abs((words[j][0] + words[j][2]) / 2 - cx) + abs((words[j][1] + words[j][3]) / 2 - cy)))
                lab[k] = lab[j]
                # reading position: after the matched word to its left on the same line (a hyphen
                # fragment "sion"), else before the nearest matched word (a drop cap)
                left = [i for i in matched if words[i][5:7] == w[5:7] and words[i][2] <= w[0] + 1]
                if left:
                    i = max(left, key=lambda i: words[i][2])
                    tok[k] = tok[i] + 0.5 if tok[i] is not None else None
                else:
                    tok[k] = tok[j] - 0.5 if tok[j] is not None else None
        self.markers = list_markers(els, words, lab, tok, page.words())
        for i, (box, _) in self.markers.items():  # a marker is its own item's, however near the line above
            for k, w in enumerate(words):
                if lab[k] != i and w[:4] == (box.x0, box.y0, box.x1, box.y1):
                    lab[k], tok[k] = i, min((t for j, t in enumerate(tok) if lab[j] == i and t is not None), default=1) - 0.5
        self.words = [(Rect(*w[:4]), l, t) for w, l, t in zip(words, lab, tok)] + marks
        at = {(b.x0, b.y0, b.x1, b.y1) for b, _ in self.markers.values()}
        self.marker_words = {k for k, (b, *_) in enumerate(self.words) if (b.x0, b.y0, b.x1, b.y1) in at}
        for e in els:
            e.pop("_lbl", None)
            e.pop("_own", None)
        for i, (_, t) in self.markers.items():
            els[i]["_marker"] = t
        self.last_tok = None
        # where a drop cap is read: just before the word it begins (page space)
        self.read_at = {k: (words[j][0] - 1, words[j][1] + 0.75 * (words[j][3] - words[j][1])) for k, j in caps.items()}  # ~baseline
        self.last_at = None
        self.art = {i for i, e in enumerate(els) if str(e.get("role")).lower() == "artifact"}
        self.tables = {i for i, e in enumerate(els) if str(e.get("role")) == "Table"}
        self.nwords = len(words)

    def _around(self, y):
        """The numbers of the words whose line is within 5 points of this height."""
        if (bands := getattr(self, "bands", None)) is None:
            bands = self.bands = {}
            for wk, (r, l, _) in enumerate(self.words):
                if l is not None:
                    for b in range(math.floor((r.y0 - 6) / 10), math.floor((r.y1 + 6) / 10) + 1):
                        bands.setdefault(b, []).append(wk)
        return bands.get(math.floor(y / 10), ())

    def __call__(self, x, y):
        line = p = Point(x, y) * self.tm
        # probe inside the letters, not on the baseline: loose word boxes of the next line start
        # right at this line's baseline and would tie with it
        size = getattr(self, "size", 0) or 0
        if size:
            p = Point(p.x, p.y - 0.3 * size)
        if any(x0 - 1 <= p.x <= x1 and y0 - 1 <= p.y <= y1 + 1 for x0, y0, x1, y1 in self.line_numbers):
            self.last_tok, self.last_gap, self.last_at = None, 0, None
            return ("art", None)
        best, near = None, self._around(p.y)

        def closest(among, best):
            for wk in among:
                r, l, t = self.words[wk]
                if l is None:
                    continue
                dy = 0 if r.y0 - 1 <= p.y <= r.y1 + 1 else min(abs(p.y - r.y0), abs(p.y - r.y1))
                if best is not None and 3 * dy >= best[0]:
                    continue  # no nearer, wherever it stands along its line
                dx = 0 if r.x0 - 1 <= p.x <= r.x1 else min(abs(p.x - r.x0), abs(p.x - r.x1))
                # tie-break among boxes at the point: the one whose height fits the font size drawing here
                d = dx + 3 * dy + (0.01 * abs(r.height - 1.15 * size) if size else 0.001 * r.height)
                if best is None or d < best[0]:
                    best = (d, l, t, wk, dx)
            return best
        best = closest(near, None)
        if best is None or best[0] >= 15:  # a word of another line, 5 points off or more, may be nearer
            best = closest(range(len(self.words)), None)
        # where a marker's box and a word of the line above or below overlap, the one on this line has it
        here = [(abs(line.y - r.y0 - 0.8 * r.height), wk) for wk in near for r, l, _ in [self.words[wk]]
                if l is not None and r.x0 - 1 <= p.x <= r.x1 and r.y0 - 1 <= p.y <= r.y1 + 1]
        if len(here) > 1 and (at := min(here)[1]) in self.marker_words and _stands_in(self.words[at][0], line):
            best = (0, self.words[at][1], self.words[at][2], at, 0)
        self.last_tok = best[2] if best else None
        self.last_gap = best[4] if best else 0  # over 3 points: beside that word, not on it (a sign)
        self.last_at = self.read_at.get(best[3]) if best else None
        if best is None or best[0] > 30:
            return ("orphan", None)
        return ("art", best[1]) if best[1] in self.art else ("el", best[1])


def _simple_widths(font):
    """code -> advance (text space units /1000) for a simple font; None for Type0 or unknown."""
    try:
        font = font.get_object() if hasattr(font, "get_object") else font
        if font is None or str(font.get("/Subtype")) == "/Type0" or "/Widths" not in font:
            return None
        first = int(font.get("/FirstChar", 0))
        fd = font.get("/FontDescriptor")
        miss = float(fd.get("/MissingWidth", 0)) if fd is not None else 0.0
        w = {first + i: float(v) for i, v in enumerate(font.Widths)}
        return lambda c: w.get(c, miss) / 1000
    except Exception:
        return None


def _cid_widths(font):
    """code -> advance (/1000) for an Identity-H Type0 font, from its descendant's W and DW."""
    try:
        font = font.get_object() if hasattr(font, "get_object") else font
        if font is None or str(font.get("/Subtype")) != "/Type0" or str(font.get("/Encoding")) != "/Identity-H":
            return None
        d = font.DescendantFonts[0]
        dw = float(d.get("/DW", 1000))
        w, arr, i = {}, list(d.get("/W") or []), 0
        while i < len(arr):
            c = int(arr[i])
            if isinstance(arr[i + 1], pikepdf.Array):
                for k, v in enumerate(arr[i + 1]):
                    w[c + k] = float(v)
                i += 2
            else:
                for k in range(c, int(arr[i + 1]) + 1):
                    w[k] = float(arr[i + 2])
                i += 3
        return lambda c: w.get(c, dw) / 1000
    except Exception:
        return None


def _glyphs(items, kerned, fs, tc, tw, th, fwidths, cwidths):
    """[(code, x offset in text space)] of the letters one text operator draws, spaces left out;
    [] when the font's widths are unknown."""
    out, x = [], 0.0
    if not (fwidths or cwidths):
        return out
    for v in items:
        if isinstance(v, pikepdf.String):
            b = bytes(v)
            for c in b if fwidths else [b[i] << 8 | b[i + 1] for i in range(0, len(b) - 1, 2)]:
                if not (fwidths and c == 32):
                    out.append((c, x))
                x += ((fwidths or cwidths)(c) * fs + tc + (tw if fwidths and c == 32 else 0)) * th
        elif kerned:
            x -= float(v) / 1000 * fs * th
    return out


def _drawn_at(drawn, g, tol=0.5):
    font, c, x, y = g
    for i in (-1, 0, 1):
        for j in (-1, 0, 1):
            p = drawn.get((font, c, round(x) + i, round(y) + j))
            if p and abs(p[0] - x) < tol and abs(p[1] - y) < tol:
                return True
    return False


def _cut_at_links(items, kerned, inside, width, wide, fs, tc, tw, th, letters=False):
    """Cut one text operator where it enters or leaves a link, so the link holds its own words only.
    `inside(x)` names the link at a text-space x. Returns [(centre x of its first letter, sub-array)],
    or [] when nothing needs cutting; `letters`: cut inside words too; drawn one after another the pieces look exactly as before."""
    # a word goes where its middle is: one whose last letter touches the link's box stays whole
    words, x, new = [], 0.0, True  # [first letter's start, last letter's end]
    for v in items:
        if not isinstance(v, pikepdf.String):
            if kerned:
                x -= float(v) / 1000 * fs * th
                new = new or float(v) < -200
            continue
        b, step = bytes(v), 2 if wide else 1
        for i in range(0, len(b) - step + 1, step):
            code = b[i] << 8 | b[i + 1] if wide else b[i]
            adv = (width(code) * fs + tc + (tw if code == 32 and not wide else 0)) * th
            if not wide and code == 32:
                new = True
            elif new or wide or letters:
                words.append([x, x + adv])
                new = False
            else:
                words[-1][1] = x + adv
            x += adv
    owner = [(a, b, inside((a + b) / 2)) for a, b in words]
    runs, x, at = [], 0.0, 0  # [link, first letter's centre, array, any letters]
    for v in items:
        if not isinstance(v, pikepdf.String):
            if kerned:
                if runs:
                    runs[-1][2].append(v)
                else:
                    runs.append([None, None, [v], False])
                x -= float(v) / 1000 * fs * th
            continue
        b, step = bytes(v), 2 if wide else 1
        for i in range(0, len(b) - step + 1, step):
            code = b[i] << 8 | b[i + 1] if wide else b[i]
            adv = (width(code) * fs + tc + (tw if code == 32 and not wide else 0)) * th
            blank = not wide and code == 32
            mid = x + adv / 2
            while at < len(owner) - 1 and mid > owner[at][1]:
                at += 1
            here = owner[at][2] if owner else None
            if not runs or runs[-1][1] is not None and here != runs[-1][0] and not blank:
                runs.append([here, mid, [], True])
            elif runs[-1][1] is None and not blank:
                runs[-1][0], runs[-1][1] = here, mid
            arr = runs[-1][2]
            if arr and isinstance(arr[-1], bytearray):
                arr[-1] += b[i:i + step]
            else:
                arr.append(bytearray(b[i:i + step]))
            x += adv
        if runs and runs[-1][2] and isinstance(runs[-1][2][-1], bytearray):
            runs[-1][2][-1] = pikepdf.String(bytes(runs[-1][2][-1]))
        for r in runs:
            r[2][:] = [pikepdf.String(bytes(u)) if isinstance(u, bytearray) else u for u in r[2]]
    if len(runs) < 2:
        return []
    return [(r[1] or 0.0, r[2]) for r in runs]


def _run_of(word, seq, free):
    """Positions of two or more unused words, one after the other in the model's text, that make up `word`."""
    left = set(free)
    for j in free:
        n, js = 0, []
        while j in left and seq[j] and word.startswith(seq[j], n):
            n += len(seq[j])
            js.append(j)
            j += 1
            if n == len(word):
                return js if len(js) > 1 else None
    return None


def _cut_word(page, w, parts):
    """The word w (as page.words() gives it) cut into these parts, each with the box of its letters."""
    r = Rect(*w[:4])
    marks = [(c, b) for c, b, *_ in page.chars() if not c.isspace() and not b.is_empty
             and r.contains_point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2)]
    out, at = [], 0
    for n, part in enumerate(parts):
        got, mine = "", []
        while at < len(marks) and (len(got) < len(part) or not _norm(marks[at][0]) or n == len(parts) - 1):
            got += _norm(marks[at][0])
            mine.append(marks[at])
            at += 1
        if got != part:
            return None
        out.append((min(b.x0 for _, b in mine), w[1], max(b.x1 for _, b in mine), w[3],
                    "".join(c for c, _ in mine), *w[5:]))
    return out


def _cut_at_spaces(arr):
    """The strings of a TJ array cut before words that follow three or more spaces: columns set with the
    space bar. Drawn one after the other the pieces look the same."""
    out = []
    for v in arr:
        if isinstance(v, pikepdf.String):
            out += [pikepdf.String(b) for b in re.findall(rb".+?(?: {3,}(?=[^ ])|$)", bytes(v), re.S)] or [v]
        else:
            out.append(v)
    return out


def _split_tj(arr, fs, tc, tw, th, width, gap_em=0.6):
    """Split a TJ array at kerning gaps wider than gap_em. Returns [(x offset in text space,
    sub-array)]; each sub-array after the first starts at its own offset, so drawing the pieces
    one after another (each a TJ continuing from the last) renders exactly as the original."""
    parts, cur, x, start = [], [], 0.0, 0.0
    for v in _cut_at_spaces(arr):
        if isinstance(v, pikepdf.String):
            if cur and isinstance(cur[-1], pikepdf.String) and bytes(cur[-1]).endswith(b"   "):
                parts.append((start, cur))
                cur = []
            if not any(isinstance(u, pikepdf.String) for u in cur):
                start = x  # past any gap before the first letter
            cur.append(v)
            for c in bytes(v):
                x += (width(c) * fs + tc + (tw if c == 32 else 0)) * th
        else:
            n = float(v)
            if n < -1000 * gap_em and cur:
                parts.append((start, cur))
                cur = [v]  # the gap travels with the next piece, keeping positions identical
                start = x
                x += -n / 1000 * fs * th
                start = x
                continue
            cur.append(v)
            x += -n / 1000 * fs * th
    if cur:
        parts.append((start, cur))
    # add each piece's drawn width, for its centre
    out = []
    for st, a in parts:
        w = sum((width(c) * fs + tc + (tw if c == 32 else 0)) * th
                for v in a if isinstance(v, pikepdf.String) for c in bytes(v).rstrip(b" "))
        out.append((st, a, w))
    parts = out
    # a piece that begins with its gap starts drawing after it: offset already past the gap
    return parts


def _figure_for(assign, ctm, pg, operands, o):
    """The Figure element whose box holds most of this image (drawn in the unit square under the
    current matrix), or None. Form XObjects count only when they hold no text (a vector chart)."""
    figs = getattr(assign, "figures", None)
    if not figs:
        return None
    if o == "Do":
        try:
            xo = pg.obj.Resources.XObject[str(operands[0])]
        except Exception:
            return None
        st = str(xo.get("/Subtype"))
        if st == "/Form":
            try:
                if b"BT" in xo.read_bytes():
                    return None
            except Exception:
                return None
        elif st != "/Image":
            return None
    pts = [Point(*apply(ctm, a, b)) * assign.tm for a, b in ((0, 0), (1, 0), (0, 1), (1, 1))]
    ir = Rect(min(p.x for p in pts), min(p.y for p in pts), max(p.x for p in pts), max(p.y for p in pts))
    area = max(1e-6, ir.width * ir.height)
    best, best_ov = None, 0.0
    for i, fr in figs:
        ov = max(0.0, min(ir.x1, fr.x1) - max(ir.x0, fr.x0)) * max(0.0, min(ir.y1, fr.y1) - max(ir.y0, fr.y0))
        if ov / area > best_ov:
            best, best_ov = i, ov / area
    return best if best_ov >= 0.5 else None


def _figures_on_scan(assign, ctm, pg, operands, fig) -> list:
    """[(figure, its corners in the image's own space)] when this opaque image is the whole scanned page.
    None are given when one figure is the page (fig, and no other): then the image as it is belongs to it."""
    try:
        xo = pg.obj.Resources.XObject[str(operands[0])]
        if str(xo.get("/Subtype")) != "/Image" or any(k in xo for k in ("/SMask", "/Mask")) or xo.get("/ImageMask"):
            return []
    except Exception:  # noqa: BLE001 - an image that cannot be read stays as it is
        return []
    if not ctm[0] * ctm[3] - ctm[1] * ctm[2]:
        return []
    m = Matrix(*ctm) * assign.tm
    back = m.inverse()
    ir = Rect(0, 0, 1, 1) * m
    x0, y0, x1, y1 = assign.visible
    if ir.width * ir.height < 0.8 * (x1 - x0) * (y1 - y0):
        return []
    on = []
    for i, r in assign.figures:
        c = Rect(max(r.x0, ir.x0), max(r.y0, ir.y0), min(r.x1, ir.x1), min(r.y1, ir.y1))
        if c.x1 > c.x0 and c.y1 > c.y0 and c.width * c.height >= 0.8 * r.width * r.height:
            on.append((i, [(q.x, q.y) for q in (Point(x, y) * back for x, y in ((c.x0, c.y0), (c.x1, c.y0), (c.x1, c.y1), (c.x0, c.y1)))]))
    return [] if fig is not None and len(on) == 1 else on


def _unread_text(pdf, pg, operands) -> int:
    """How many pieces of text stand in a graphic that is drawn as one."""
    from .forms import SHOW as shows
    from .forms import _has_text
    try:
        x = pg.obj.Resources.XObject[str(operands[0])]
        if x.get("/Subtype") != "/Form" or layer_hidden(pdf, x.get("/OC")) or not _has_text(x):
            return 0
        return max(1, sum(str(op) in shows and any(bytes(v).strip() for v in (o[0] if str(op) == "TJ" else o)
                                                   if isinstance(v, pikepdf.String)) for o, op in pikepdf.parse_content_stream(x)))
    except Exception:  # noqa: BLE001 - an unreadable graphic
        return 0


def _blank(raw: bytes, font) -> bool:
    """Whether a string draws only spaces, by the font's own table of letters when it has one.
    A code the table does not know is not a space: it may be a letter nobody could read."""
    if not raw:
        return True
    try:
        wide = font is not None and str(font.get("/Subtype")) == "/Type0"
        codes = [int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw), 2)] if wide else list(raw)
        table = font.get("/ToUnicode") if font is not None else None
        if isinstance(table, pikepdf.Stream):
            from .fonts import _parse_tounicode_cmap
            known = _parse_tounicode_cmap(table.read_bytes())
            if any(c in known for c in codes):
                return all(chr(known[c]).isspace() if known.get(c, -1) in range(0x110000) else False for c in codes)
        return not wide and all(c == 32 for c in codes)
    except Exception:  # noqa: BLE001 - a font that cannot be read: count it as text
        return False


def tag_page(pdf, pg, els, assign, page_index, mcid_sink, stats, overlay=False):
    """Rewrite one page's content stream with marked content. Returns nothing; fills mcid_sink:
    list of (element_index, mcid, text_xy) and stats counters."""
    ops = strip_marked(pikepdf.parse_content_stream(pg))
    out = []
    ctm = (1, 0, 0, 1, 0, 0)
    stack = []
    tm = tlm = (1, 0, 0, 1, 0, 0)
    tl = 0.0
    fsize = 0.0
    tc = tw = 0.0
    th = 1.0
    fwidths = None  # code -> width/1000 for the current simple font, None if unknown
    cwidths = None  # the same for an Identity-H composite font (two-byte codes)
    math_font = False  # the current font sets mathematics (TeX math fonts, OpenType math fonts)
    cur_font = ""
    fonts = pg.obj.get("/Resources", {}).get("/Font", {}) if hasattr(pg, "obj") else {}
    path = []
    own_like = 0
    whose = None  # the owner of the text that follows, when it is our own
    layers = []  # for each layer the operators stand in: is it hidden
    drawn = {}  # letters already tagged: (font, code, rounded x, rounded y) -> (x, y)
    mcid = 0
    last_el = None
    page_area = float(pg.mediabox[2]) * float(pg.mediabox[3])

    def art(chunk, kind="Layout"):
        out.append(([Name.Artifact, Dictionary(Type=Name.Pagination if kind == "Pagination" else Name.Layout)]
                    if kind == "Pagination" else [Name.Artifact], Operator("BDC" if kind == "Pagination" else "BMC")))
        out.extend(chunk)
        out.append(([], Operator("EMC")))

    for operands, op in ops:
        o = str(op)
        if o == "q":
            stack.append((ctm, tl, fsize, tc, tw, th, fwidths, cwidths, math_font, cur_font))
        elif o == "Q":
            if stack:
                ctm, tl, fsize, tc, tw, th, fwidths, cwidths, math_font, cur_font = stack.pop()
        elif o == "BDC" and str(operands[0]) == pdfpage.OWN:  # our own text: it says whose it is
            x = operands[1]  # (a file can use the same name for something else)
            whose = x if cur_font == "/FPdfuaTL" and isinstance(x, pikepdf.Dictionary) and isinstance(x.get("/E"), int) \
                and 0 <= x.E < len(els) else None
            layers.append(False)
            if whose is None:
                own_like += 1
            continue
        elif o == "EMC" and (whose is not None or own_like and layers and not layers[-1]):
            own_like -= whose is None
            whose = None
            layers.pop()
            continue
        elif o == "BDC":  # apart from that only a layer's marks are left here
            props = (pg.obj.get("/Resources", {}).get("/Properties") or {}).get(str(operands[1])) \
                if isinstance(operands[1], pikepdf.Name) else None
            layers.append(layer_hidden(pdf, props))
        elif o == "EMC" and layers:
            layers.pop()
        elif o == "cm":
            ctm = mul(tuple(float(v) for v in operands), ctm)
        elif o == "BT":
            tm = tlm = (1, 0, 0, 1, 0, 0)
        elif o == "Tm":
            tm = tlm = tuple(float(v) for v in operands)
        elif o in ("Td", "TD"):
            tx, ty = float(operands[0]), float(operands[1])
            if o == "TD":
                tl = -ty
            tm = tlm = mul((1, 0, 0, 1, tx, ty), tlm)
        elif o == "TL":
            tl = float(operands[0])
        elif o == "Tf" and len(operands) == 2:
            fsize = float(operands[1])
            fwidths = _simple_widths(fonts.get(str(operands[0])) if hasattr(fonts, "get") else None)
            cwidths = None if fwidths else _cid_widths(fonts.get(str(operands[0])) if hasattr(fonts, "get") else None)
            cur_font = str(operands[0])
            fdict = fonts.get(str(operands[0])) if hasattr(fonts, "get") else None
            math_font = bool(MATH_FONT.search(str(fdict.get("/BaseFont", "")))) if isinstance(fdict, pikepdf.Dictionary) else False
        elif o == "Tc":
            tc = float(operands[0])
        elif o == "Tw":
            tw = float(operands[0])
        elif o == "Tz":
            th = float(operands[0]) / 100
        elif o == "T*":
            tm = tlm = mul((1, 0, 0, 1, 0, -tl), tlm)

        if o in PATH_BUILD or o in CLIP:
            path.append((operands, op))
            continue
        if o in PATH_PAINT:
            chunk = path + [(operands, op)]
            path = []
            if o == "n":  # clipping-only path: no paint, no marking needed
                out.extend(chunk)
            else:
                art(chunk)
            continue
        if o in SHOW and overlay and cur_font != "/FPdfuaTL":
            # unreadable printed text under an overlay: shown, never read
            if o in ("'", '"'):
                tm = tlm = mul((1, 0, 0, 1, 0, -tl), tlm)
            art([(operands, op)])
            stats["text_overlaid"] = stats.get("text_overlaid", 0) + 1
            continue
        if o in SHOW:
            if o in ("'", '"'):
                tm = tlm = mul((1, 0, 0, 1, 0, -tl), tlm)
            m = mul(tm, ctm)
            lead = 0.0  # a gap set before the first letter moves where the text starts
            if o == "TJ":
                for v in operands[0]:
                    if isinstance(v, pikepdf.String):
                        break
                    lead -= float(v) / 1000 * fsize * th
            x, y = apply(m, lead, 0)
            a, b = Point(*apply(m, 0, 0)) * assign.tm, Point(*apply(m, 1, 0)) * assign.tm
            turn = 0 if abs(b.y - a.y) <= 2 * abs(b.x - a.x) else 1 if b.y > a.y else -1  # set down or up the page
            assign.size = abs(fsize * (m[3] if m[3] else m[1]))  # rendered size: picks a drop cap's box
            kind, idx = assign(x, y)
            if whose is not None:
                idx = int(whose.E)
                kind = "art" if str(els[idx].get("role")).lower() == "artifact" else "el"
                assign.last_at = None
            off = Point(x, y) * assign.tm
            vis = getattr(assign, "visible", None)
            # the same letters drawn again in the same place (a heavier look) are read once
            glyphs = _glyphs(operands[0] if o == "TJ" else operands[-1:], o == "TJ", fsize, tc, tw, th, fwidths, cwidths)
            placed = glyphs
            if kind == "orphan" and glyphs:
                # a line indented with spaces, or opening with a blank to fill in ("______ or, my home
                # address"), has its place where its first letter stands: after a code said three times or more
                same = next((n for n, g in enumerate(glyphs) if g[0] != glyphs[0][0]), 0)
                first = glyphs[same if same >= 3 else 0][1]
                if first - lead > 1 and (at := assign(*apply(m, first, 0)))[0] == "el":
                    (x, y), (kind, idx) = apply(m, first, 0), at
            glyphs = [(cur_font, c, *apply(m, gx, 0)) for c, gx in glyphs]
            soft = False
            if glyphs and o in ("Tj", "TJ") and getattr(assign, "soft", None):
                c, gx = placed[-1]
                end = Point(*apply(m, gx + (fwidths or cwidths)(c) * fsize * th, 0)) * assign.tm
                soft = any(abs(end.x - r.x1) <= 0.15 * assign.size and r.y0 <= end.y <= r.y1 for r in assign.soft) \
                    and not (fwidths and chr(c).isalnum())  # it ends where the word ends: the hyphen itself
            marker = getattr(assign, "markers", {}).get(idx) if kind == "el" and whose is None else None

            # leader dots are drawing; a string that holds more than its dots is cut where they start and end
            dotted = 0
            if kind != "art" and getattr(assign, "leaders", None) and placed and (fwidths or cwidths):
                at = [Point(*apply(m, gx + 0.1 * abs(fsize) * th, 0)) * assign.tm for c, gx in placed if not (fwidths and c == 32)]
                dotted = sum(_in_leader(assign.leaders, p) for p in at)
                if at and dotted == len(at):
                    kind, dotted = "orphan_dots", 0

            def is_marker(p):  # (the text may have turned out to be another item's since)
                return marker is not None and assign.markers.get(idx) is marker and _stands_in(marker[0], p)
            # (a bullet drawn twice for a heavier look is one bullet)
            if kind == "el" and whose is None and glyphs and (len(glyphs) >= 3 or marker and els[idx].get("_lbl")) \
                    and all(_drawn_at(drawn, g) for g in glyphs):
                kind, idx = "art", None
            if any(layers) or whose is None and vis and (off.y < vis[1] - 1 or off.y - assign.size > vis[3] + 1 or off.x > vis[2] + 1):
                kind, idx = "art", None
            # where the pen stands afterwards: the next piece may follow without being placed anew
            if fwidths or cwidths:
                adv = 0.0
                for v in (operands[0] if o == "TJ" else operands[-1:]):
                    if isinstance(v, pikepdf.String):
                        b = bytes(v)
                        if fwidths:
                            adv += sum((fwidths(c) * fsize + tc + (tw if c == 32 else 0)) * th for c in b)
                        else:
                            adv += sum((cwidths(b[i] << 8 | b[i + 1]) * fsize + tc) * th for i in range(0, len(b) - 1, 2))
                    elif o == "TJ":
                        adv -= float(v) / 1000 * fsize * th
                tm = mul((1, 0, 0, 1, adv, 0), tm)
            if kind == "el" and whose is None and (fwidths or cwidths) and o in ("TJ", "Tj"):
                # The start point can sit in the gap before the first glyph (TeX positions words by
                # kerning), next to the previous element's last word. Vote along the drawn width.
                wd = 0.0
                for v in (operands[0] if o == "TJ" else operands[-1:]):
                    if isinstance(v, pikepdf.String):
                        b = bytes(v)
                        if fwidths:
                            wd += sum((fwidths(c) * fsize + tc + (tw if c == 32 else 0)) * th for c in b)
                        else:
                            wd += sum((cwidths(b[i] << 8 | b[i + 1]) * fsize + tc) * th for i in range(0, len(b) - 1, 2))
                    elif o == "TJ":
                        wd -= float(v) / 1000 * fsize * th
                if wd > 2 * abs(fsize):
                    votes = {}
                    for f in (0.2, 0.4, 0.6, 0.8):
                        px, py = apply(mul((1, 0, 0, 1, lead + f * (wd - lead), 0), m), 0, 0)
                        k3, i3 = assign(px, py)
                        if k3 == "el":
                            votes.setdefault(i3, []).append((px, py))
                    if votes:
                        win = max(votes, key=lambda i: len(votes[i]))
                        if win != idx and len(votes[win]) >= 3:
                            idx = win
                        assign(*(votes[idx][0] if idx in votes else (x, y)))  # leave last_tok/last_at for the winner
            if o in ("TJ", "Tj") and kind == "el" and idx in getattr(assign, "tables", ()) and fwidths is not None:
                # one TJ drawing a whole table row ("1957" gap "79,990" gap ...): split it at the
                # wide gaps so each cell's text is its own piece. Same advances, same rendering.
                parts = _split_tj(operands[0] if o == "TJ" else operands, fsize, tc, tw, th, fwidths)
                if len(parts) > 1:
                    for dx, arr, wd in parts:
                        px, py = apply(mul((1, 0, 0, 1, dx, 0), m), 0, 0)
                        cx, _ = apply(mul((1, 0, 0, 1, dx + wd / 2, 0), m), 0, 0)
                        k2, i2 = assign(px, py)
                        tk2, gap2 = getattr(assign, "last_tok", None), getattr(assign, "last_gap", 0)
                        if k2 != "el":
                            k2, i2 = "el", idx
                        fp2 = Point(cx, py) * assign.tm  # centre: right-aligned numbers
                        txt = b"".join(bytes(v) for v in arr if isinstance(v, pikepdf.String))
                        if txt.strip(b". ") == b"" and txt.strip():
                            art([([pikepdf.Array(arr)], Operator("TJ"))])  # leader dots
                            stats["text_artifact"] += 1
                            continue
                        out.append(([Name("/Span"), Dictionary(MCID=mcid)], Operator("BDC")))
                        out.append(([pikepdf.Array(arr)], Operator("TJ")))
                        out.append(([], Operator("EMC")))
                        if tk2 is not None and gap2 > 3:
                            tk2 += 0.25  # a sign: no word of its own was matched
                        mcid_sink.append((i2, mcid, fp2.x, fp2.y, tk2,
                                          assign.cell_of.get(round(tk2)) if tk2 is not None else None,
                                          False, len(txt.strip()), False, assign.size, turn))
                        last_el = i2
                        mcid += 1
                        stats["text_tagged"] += 1
                    continue
            links = getattr(assign, "links", ())
            if (links or marker or dotted) and kind == "el" and o in ("TJ", "Tj") and (fwidths or cwidths) and idx not in getattr(assign, "tables", ()):
                def inside(gx):
                    p = Point(*apply(mul((1, 0, 0, 1, gx, 0), m), 0, 0)) * assign.tm
                    if is_marker(p):
                        return "marker"
                    if dotted and _in_leader(assign.leaders, p):
                        return "dots"
                    return next((n for n, r in enumerate(links) if r.x0 <= p.x <= r.x1 and _on_line(r, p.y)), None)
                parts = _cut_at_links(operands[0] if o == "TJ" else operands[-1:], o == "TJ", inside,
                                      fwidths or cwidths, not fwidths, fsize, tc, tw, th, letters=bool(dotted))
                for mid, arr in parts:
                    fp2 = Point(*apply(mul((1, 0, 0, 1, mid, 0), m), 0, 0)) * assign.tm
                    if dotted and _in_leader(assign.leaders, fp2):
                        art([([pikepdf.Array(arr)], Operator("TJ"))])
                        stats["text_artifact"] += 1
                        continue
                    out.append(([Name("/Span"), Dictionary(MCID=mcid)], Operator("BDC")))
                    piece = ([pikepdf.Array(arr)], Operator("TJ"))
                    out.extend(_with_soft_hyphen(*piece, not fwidths) if soft and arr is parts[-1][1] else [piece])
                    out.append(([], Operator("EMC")))
                    n_chars = sum(len(bytes(v).strip()) for v in arr if isinstance(v, pikepdf.String))
                    if is_marker(fp2) and n_chars:
                        els[idx].setdefault("_lbl", []).append(mcid)
                    mcid_sink.append((idx, mcid, fp2.x, fp2.y, None, None, math_font, n_chars, False, assign.size, turn))
                    if whose is not None:
                        els[idx].setdefault("_own", {})[mcid] = None
                    last_el = idx
                    mcid += 1
                    stats["text_tagged"] += 1
                if parts:
                    continue
            raw = b"".join(bytes(v) for v in (operands[0] if o == "TJ" else operands[-1:])
                           if isinstance(v, pikepdf.String))
            # digits and operators in a simple text font: the "0" of "n > 0" when TeX sets it in roman
            numeric = bool(fwidths) and bool(raw.strip()) and all(c in b"0123456789.,;:()[]+-=<>/|' " for c in raw)
            if raw.strip(b". ") == b"" and (raw.count(b".") >= 4 or (kind == "orphan" and b"." in raw)):
                kind = "orphan_dots"  # leader dots: decoration, not content
            if kind == "orphan" and raw.strip() == b"" and last_el is not None:
                kind, idx = "el", last_el  # a lone space between words stays with its text
            fp = Point(x, y) * assign.tm
            if kind == "el" and idx in getattr(assign, "tables", ()) and fwidths is not None and o == "Tj":
                wd = sum((fwidths(c) * fsize + tc + (tw if c == 32 else 0)) * th for c in raw.rstrip(b" "))
                cx, _ = apply(mul((1, 0, 0, 1, wd / 2, 0), m), 0, 0)
                fp = Point(cx, y) * assign.tm  # table cells are placed by centre
            if kind == "el":
                for g in glyphs:
                    drawn[(g[0], g[1], round(g[2]), round(g[3]))] = g[2:]
                if marker and is_marker(Point(*apply(m, (next((gx for c, gx in placed if c != 32), 0.0) if glyphs else 0.0)
                                                     + 0.2 * abs(fsize) * th, 0)) * assign.tm):
                    els[idx].setdefault("_lbl", []).append(mcid)
                out.append(([Name("/Span"), Dictionary(MCID=mcid)], Operator("BDC")))
                out.extend(_with_soft_hyphen(operands, op, not fwidths) if soft else [(operands, op)])
                stats["hyphens_softened"] = stats.get("hyphens_softened", 0) + soft
                out.append(([], Operator("EMC")))
                at = getattr(assign, "last_at", None)
                tk = getattr(assign, "last_tok", None)
                if tk is not None and idx in getattr(assign, "tables", ()) and getattr(assign, "last_gap", 0) > 3:
                    tk += 0.25
                if whose is not None:
                    els[idx].setdefault("_own", {})[mcid] = (int(whose.R), int(whose.C)) if "/R" in whose else None
                    if whose.get("/L"):
                        els[idx].setdefault("_lbl", []).append(mcid)
                        els[idx]["_marker"] = text_of(els[idx]).split()[0]
                mcid_sink.append((idx, mcid, at[0] if at else fp.x, at[1] if at else fp.y, tk,
                                  assign.cell_of.get(round(tk)) if tk is not None else None,
                                  math_font, len(raw.strip()), numeric, assign.size, turn))
                last_el = idx
                mcid += 1
                stats["text_tagged"] += 1
            elif kind == "art":
                art([(operands, op)], "Pagination")
                stats["text_artifact"] += 1
            elif kind == "orphan_dots":
                art([(operands, op)])
                stats["text_artifact"] += 1
            else:
                art([(operands, op)])
                if _blank(raw, fonts.get(cur_font) if cur_font and hasattr(fonts, "get") else None):
                    continue  # the spaces of an empty line: nothing to read, so nothing left out
                mark = raw.strip()  # a lone symbol (a map's markers, a chart's points) is drawing, not text
                stats["text_artifact" if fwidths is not None and len(mark) == 1 and not mark.isalnum() else "text_orphan"] += 1
            continue
        if o in ("Do", "INLINE IMAGE", "BI"):
            fig = None if any(layers) else _figure_for(assign, ctm, pg, operands, o)
            parts = () if any(layers) or o != "Do" or not getattr(assign, "scan", False) else _figures_on_scan(assign, ctm, pg, operands, fig)
            if parts:
                # the page is one image and its figures are parts of it: each gets its part, drawn
                # again in the same place, so its description belongs to something on the page
                art([(operands, op)])
                stats["xobj_artifact"] += 1
                for i, corners in parts:
                    out.append(([Name("/Figure"), Dictionary(MCID=mcid)], Operator("BDC")))
                    out.append(([], Operator("q")))
                    for n, (x, y) in enumerate(corners):
                        out.append(([round(x, 6), round(y, 6)], Operator("l" if n else "m")))
                    out += [([], Operator("h")), ([], Operator("W")), ([], Operator("n")), (operands, op), ([], Operator("Q")), ([], Operator("EMC"))]
                    x0, y0 = apply(ctm, *corners[0])
                    mcid_sink.append((i, mcid, x0, y0, None, None, False, 0, False))
                    mcid += 1
                    stats["figures_with_image"] = stats.get("figures_with_image", 0) + 1
                continue
            if fig is not None:
                # the picture itself becomes the Figure's content, so its Alt describes something
                x0, y0 = apply(ctm, 0, 0)
                out.append(([Name("/Figure"), Dictionary(MCID=mcid)], Operator("BDC")))
                out.append((operands, op))
                out.append(([], Operator("EMC")))
                mcid_sink.append((fig, mcid, x0, y0, None, None, False, 0, False))
                mcid += 1
                stats["figures_with_image"] = stats.get("figures_with_image", 0) + 1
                continue
        if o in ("Do", "INLINE IMAGE", "sh", "BI"):
            art([(operands, op)])
            stats["xobj_artifact"] += 1
            if o == "Do" and not any(layers) and (n := _unread_text(pdf, pg, operands)):
                stats["text_orphan"] += n  # text inside a graphic that could not be opened up
                stats["graphics_text_unread"] = stats.get("graphics_text_unread", 0) + 1
            continue
        out.append((operands, op))
    pg.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    return mcid


# ---------------------------------------------------------------- step 3: structure tree
def _split(vals, k):
    """Cut sorted values into k groups at the k-1 largest gaps; returns the cut points."""
    v = sorted(set(round(x, 1) for x in vals))
    if k <= 1 or len(v) < 2:
        return []
    gaps = sorted(((v[i + 1] - v[i], (v[i + 1] + v[i]) / 2) for i in range(len(v) - 1)), reverse=True)
    return sorted(c for _, c in gaps[:k - 1])


def _cell_by_place(ms, hdr, nc, short=()):
    """piece -> (row, column). A piece whose own word was matched keeps the model's cell. One that
    only follows its neighbour (a sign, half of a hyphenated word) goes where it stands: to the
    column and row whose matched pieces are clearly nearer. So does a matched piece that stands
    among another column's or row's pieces and away from its own: a number that occurs several
    times ("8.4") can be matched to the wrong one. short: rows with a cell spanning columns."""
    cols, heads, rows = {}, {}, {}
    exact = [it for it in ms if len(it) > 5 and it[5] is not None and it[4] == int(it[4])]
    for it in exact:
        r, c = it[5][0], min(it[5][1], nc - 1)
        (heads if r < hdr else cols).setdefault(c, []).append(it[2])
        rows.setdefault(r, []).append(it[3])
    cols = {c: (min(v), max(v)) for c, v in {**heads, **cols}.items()}
    rows = {r: (min(v), max(v)) for r, v in rows.items()}

    def middle(v, share):
        v = sorted(v)
        k = int(len(v) * share)
        return v[k], v[len(v) - 1 - k]
    body = [it for it in exact if it[5][0] >= hdr and it[5][0] not in short]
    by_col, by_row = {}, {}
    for it in body:
        by_col.setdefault(min(it[5][1], nc - 1), []).append(it[2])
        by_row.setdefault(it[5][0], []).append(it[3])
    core_c = {c: middle(v, 0.15) for c, v in by_col.items() if len(v) >= 5}
    core_r = {r: middle(v, 0.4) for r, v in by_row.items() if len(v) >= 3}

    def moved(core, now, v, near, far):
        if now not in core or away(core[now], v) <= far:
            return now
        fits = [k for k in core if k != now and away(core[k], v) <= near]
        return fits[0] if len(fits) == 1 else now

    def away(span, v):
        return max(span[0] - v, v - span[1], 0)

    def nearest(spans, now, v, margin):
        if not spans:
            return now
        best = min(spans, key=lambda k: away(spans[k], v))
        return best if now not in spans or away(spans[best], v) + margin < away(spans[now], v) else now

    def shifted(it):
        r, c = it[5][0], min(it[5][1], nc - 1)
        return moved(core_r, r, it[3], 2, 6), moved(core_c, c, it[2], 2, 12)

    # letters drawn one at a time stand or move together: a line's first ones lie outside the middle of their
    # column, and would go to the next column's cell without the rest
    stay, run = set(), []
    for it in [*sorted(body, key=lambda it: (it[5], round(it[3]), it[2])), None]:
        if run and (it is None or it[5] != run[-1][5] or abs(it[3] - run[-1][3]) > 1 or it[2] - run[-1][2] > 1.2 * (it[9] if len(it) > 9 else 0)):
            if len(run) > 1 and any(shifted(x) == (x[5][0], min(x[5][1], nc - 1)) for x in run):
                stay |= {x[1] for x in run}
            run = []
        if it is not None:
            run.append(it)

    def cell(it):
        r, c = it[5][0], min(it[5][1], nc - 1)
        if it[4] == int(it[4]):
            return (r, c) if r < hdr or r in short or it[1] in stay else shifted(it)
        return nearest(rows, r, it[3], 1), nearest(cols, c, it[2], 6)
    return cell


def _printed_above(e, els) -> bool:
    """Whether body text or a heading is printed above this element, wherever the model listed it."""
    b = e.get("bbox")
    if not (isinstance(b, list) and len(b) == 4):
        return False
    return any(x is not e and str(x.get("role")).lower() != "artifact" and isinstance(x.get("bbox"), list)
               and len(x["bbox"]) == 4 and x["bbox"][3] <= b[1] + 5 and not CONT_NOTE.match(text_of(x) or "") for x in els)


def build_table(e, ms, parent, elem, pg, pmap, into=None):
    """Table > TR > TH|TD. Row and column counts come from the model; the cut lines between
    them come from the gaps in where the tagged text actually sits."""
    rows = [r if isinstance(r, list) else [r] for r in (e.get("rows") or [])] or [[""]]
    nr, nc = len(rows), max(len(r) for r in rows)
    hdr = int(e.get("header_rows") or 0) if str(e.get("header_rows", "")).isdigit() else 0
    if e.get("continued_from_previous") and not e.get("header_rows"):
        hdr = 0
    hcols = int(e.get("header_cols") or 0) if str(e.get("header_cols", "")).isdigit() else 0
    hcols = min(hcols, max(0, nc - 1))
    ycuts = _split([m[3] for m in ms], nr)
    # columns from the body rows: header text is centred over spans and would add false cuts
    body = [m for m in ms if sum(m[3] > c for c in ycuts) >= max(hdr, 1)] if nr > 2 else ms
    # rows the model wrote with every column filled place the cuts best: a shorter row's last cell
    # spans the rest of the table and its long text would fill the gaps between columns
    full = [m for m in body if len(rows[min(nr - 1, sum(m[3] > c for c in ycuts))]) == nc]
    if nc > 1 and len(set(round(m[2]) for m in full)) >= nc and len(full) < len(body):
        body = full
    xcuts = _split([m[2] for m in (body if len(set(round(m[2]) for m in body)) >= nc else ms)], nc)
    if into is not None:  # the rest of a table begun on an earlier page: its rows join that table
        t = into
    else:
        t = elem("Table", parent)
        t.Pg = pg.obj
    cells = {}
    cent = {}
    for _, m, x, y, *_ in ms:
        r = sum(y > c for c in ycuts)
        if r >= hdr:
            cent.setdefault(sum(x > cc for cc in xcuts), []).append(x)
    cent = {c: sum(v) / len(v) for c, v in cent.items()}
    # the model's own cell for each piece, when alignment found one for nearly all of them:
    # multi-line cells and spanning rows defeat cuts drawn from gaps in the layout
    known = [it[5] for it in ms if len(it) > 5 and it[5] is not None]
    model_cells = len(known) >= 0.8 * len(ms)
    short = {r for r, row in enumerate(rows) if len(row) < nc}
    place = _cell_by_place(ms, hdr, nc, short) if model_cells else None
    for it in ms:
        _, m, x, y = it[:4]
        if e.get("_own", {}).get(m):
            r, c = e["_own"][m]
        elif model_cells and len(it) > 5 and it[5] is not None:
            r, c = place(it)
        else:
            r = sum(y > c for c in ycuts)
            c = sum(x > cc for cc in xcuts)
            if r < hdr and len(cent) == nc:  # a centred header: nearest body column
                c = min(cent, key=lambda k: abs(cent[k] - x))
        cells.setdefault((r, c), []).append(m)
    def span(r, c):
        # a header label followed by empty cells, over a row that fills them, spans those columns
        # (the model writes "Total", "", "" over Receipts / Outlays / Surplus)
        row = rows[r] + [""] * (nc - len(rows[r]))
        if c == 0 and r < hdr and nc > 1 and str(row[0]).strip() and not any(str(x).strip() for x in row[1:]):
            return nc  # the table's title, over all of it
        if r >= hdr - 1 or not str(row[c]).strip():
            return 1
        below = rows[r + 1] + [""] * (nc - len(rows[r + 1]))
        n = 1
        while c + n < nc and not str(row[c + n]).strip() and str(below[c + n]).strip():
            n += 1
        return n
    for r in range(nr):
        tr = elem("TR", t)
        c = 0
        while c < nc:
            th = r < hdr
            row_head = not th and c < hcols  # a cell that labels its row
            n = span(r, c) if th else 1
            # a body row the model wrote short ("11:30", "Coffee break" in a four-column table):
            # its last cell spans the remaining columns
            if not th and 1 < len(rows[r]) < nc and c == len(rows[r]) - 1:
                n = nc - c
            cell = elem("TH" if th or row_head else "TD", tr)
            cell.Pg = pg.obj
            if row_head:
                cell.A = Dictionary(O=Name.Table, Scope=Name.Row)
            elif th:
                cell.A = Dictionary(O=Name.Table, Scope=Name.Column, **({"ColSpan": n} if n > 1 else {}))
            elif n > 1:
                cell.A = Dictionary(O=Name.Table, ColSpan=n)
            for cc in range(c, c + n):
                for m in cells.get((r, cc), []):
                    cell.K.append(m)
                    pmap[m] = cell
            c += n
    return t, nc


import os as _os
# fonts that set mathematics: TeX's (CMMI, CMSY, CMEX, AMS, Euler, RSFS) and OpenType math fonts
MATH_FONT = re.compile(r"(?:^|\+)(?:CMMI|CMSY|CMEX|CMBSY|CMMIB|MSAM|MSBM|EUFM|EURM|EUSM|RSFS|LMMath|LatinModernMath"
                       r"|[A-Za-z]*Math\b|[A-Za-z]*-?Math-|STIXMath|STIXTwoMath|CambriaMath|Cambria-Math|XITSMath|TeXGyre\w*Math)", re.I)
ALT_LANG = _os.environ.get("PDFUA_ALT_LANG", "en")

SKIP_ANNOTS = ("/Popup", "/PrinterMark", "/TrapNet")


def _in_tree(root_el):
    seen, stack = set(), [root_el]
    while stack:
        el = stack.pop()
        seen.add(el.objgen)
        for k in el.get("/K", []):
            if isinstance(k, pikepdf.Dictionary) and "/S" in k:
                stack.append(k)
    return seen


# names a form editor gives by itself: they tell a listener nothing
EDITOR_NAME = re.compile(r"(undefined|untitled|text|check ?box|button|radio|field|fill|combo ?box|list ?box|group|"
                         r"dropdown|signature|image|date\d*_af_\w+)[\W_\d]*(af_\w+)?", re.I)


FIELD_PROMPT = """The picture is one page of a form. Each fillable field has a red box with a number. For each number, give the name a screen reader should announce for that field, taken from the words printed beside, above or below it.
- A text field: its label, short ("Home telephone", "Date of signature").
- A circle or check box: the choice it stands for, in at most 12 words ("Permanent part-time"), never the words of the choice next to it.
- When the same label occurs more than once on the page, add what tells them apart ("Work address: city").
Reply with JSON only: {"1": "name", "2": "name"}. Leave out a number when nothing on the page names it."""


SAME_NAME_PROMPT = """The picture is one page of a form. Some of its fields share a name, so someone who cannot see the page cannot tell them apart. Each of these fields has a red box with a number:
{names}
For each number, say which one it is: the heading of the group or section it stands in, the person or number printed at its row, or for a check box the words beside it. Copy words that are printed on the page, at most 12, without the field's own name.
Reply with JSON only: {{"1": "which one", "2": "which one"}}. Leave out a number when nothing on the page tells."""


def which_field(page, rects, names) -> dict:
    """{index: words} that tell fields with the same name apart, read by the vision model. Only words
    printed on the page count, and only when they stand level with the field or above it."""
    listed = "\n".join(f"{i}: {n}" for i, n in enumerate(names, 1))
    got = field_names_seen(page, rects, SAME_NAME_PROMPT.format(names=listed))
    parts, out = lambda t: re.findall(r"\w+", t.lower()), {}
    printed = [(w[1], parts(w[4])) for w in page.words()]
    for i, t in got.items():
        if i < len(rects) and set(parts(t)) <= {p for y, ps in printed if y <= rects[i].y1 for p in ps}:
            out[i] = re.sub(r"[\s:]+$", "", t)
    return out


def field_names_seen(page, rects, prompt=FIELD_PROMPT) -> dict:
    """{index: name} for the form fields at rects (page space, y down), read by the vision model from
    a picture of the page with the fields numbered."""
    import base64
    from PIL import Image, ImageDraw, ImageFont
    from . import run_vlm
    dpi = 150
    im = Image.open(io.BytesIO(page.png(dpi=dpi))).convert("RGB")
    d, s, font = ImageDraw.Draw(im), im.width / page.rect.width, ImageFont.load_default(size=20)
    for n, r in enumerate(rects, 1):
        box = [r.x0 * s, r.y0 * s, r.x1 * s, r.y1 * s]
        d.rectangle(box, outline="red", width=3)
        d.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), str(n), fill="red", font=font, anchor="mm")
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    reply, _ = run_vlm.call([{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": prompt}])
    m = re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", reply or "", flags=re.S), re.S)
    try:
        got = json.loads(m.group(0)) if m else {}
    except ValueError:
        return {}
    return {int(k) - 1: re.sub(r"\s+", " ", v).strip()[:200] for k, v in got.items()
            if str(k).isdigit() and 0 < int(k) <= len(rects) and isinstance(v, str) and re.search(r"[^\W_]", v)}


def _choice(widget) -> bool:
    """One of several buttons of a group: the group has the name, each button stands for a choice."""
    return "/T" not in widget and "/Parent" in widget


def _same_named(pg) -> set:
    """The fields of a page (objgen) that share their name with another field: "Name" for each of
    four people, or a page of check boxes all called "Tick here"."""
    by = {}
    for a in pg.obj.get("/Annots", []):
        if isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == "/Widget" and not int(a.get("/F", 0)) & 2 and \
                not _choice(a) and str(a.get("/TU", "")).strip():
            by.setdefault(re.sub(r"[\W_]+", " ", str(a.TU)).strip().lower(), set()).add(a.objgen)
    return {g for v in by.values() if len(v) > 1 for g in v}


def fields_to_name(pg) -> bool:
    """Whether a page has fields whose own name says nothing, or groups of choices."""
    return any(isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == "/Widget" and not int(a.get("/F", 0)) & 2 and
               (_choice(a) or not str(a.get("/TU", "")).strip() or EDITOR_NAME.fullmatch(str(a.TU).strip()))
               for a in pg.obj.get("/Annots", []))


def better_labels(pdf, fpages, labels, progress=None) -> int:
    """Replace the labels of form fields on pages that need it with names read by the model. A page
    whose call fails keeps the text beside the field. Returns how many names were read."""
    from . import run_vlm
    n = 0
    for pno, pg in enumerate(pdf.pages):
        twice = _same_named(pg)
        if twice:
            same = [a for a in pg.obj.Annots if a.objgen in twice and (pno, a.objgen) in labels.rects]
            try:
                which = which_field(fpages[pno], [labels.rects[(pno, a.objgen)] for a in same],
                                    [re.sub(r"[\s:]+$", "", str(a.TU)) for a in same])
            except run_vlm.NotConfigured:
                return n
            except Exception:  # noqa: BLE001 - the author's names still serve
                which = {}
            for i, words in which.items():
                labels.which[(pno, same[i].objgen)] = words
                n += 1
        if not fields_to_name(pg):
            continue
        ws = [a for a in pg.obj.Annots if isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == "/Widget"
              and not int(a.get("/F", 0)) & 2 and (pno, a.objgen) in labels.rects]
        try:
            names = field_names_seen(fpages[pno], [labels.rects[(pno, a.objgen)] for a in ws])
        except run_vlm.NotConfigured:
            return n
        except Exception:  # noqa: BLE001 - the text beside the field still serves
            continue
        for i, name in names.items():
            labels[(pno, ws[i].objgen)] = name
            labels.seen.add((pno, ws[i].objgen))
            n += 1
    return n


def field_name(widget, label) -> bool:
    """Give a form field a name (TU) from its label on the page when it has none, or only one the
    form editor made up. True when a name was set."""
    f = widget.Parent if _choice(widget) else widget
    if "/TU" in f and str(f.TU).strip() and not EDITOR_NAME.fullmatch(str(f.TU).strip()):
        return False
    own = str(f.get("/T", "")).strip()
    label = re.sub(r"[\s_:]+$", "", re.sub(r"_{2,}", " ", label)).strip()
    if not re.search(r"[^\W\d_]", label):
        label = ""
    if not label and "/TU" in f and str(f.TU).strip():
        return False
    f.TU = String(label or (own if own and not EDITOR_NAME.fullmatch(own) else "Form field"))
    return True


def _tell_apart(pg, pno, labels) -> int:
    """Fields with the same name keep it and add what tells them apart ("Name: Primary contact"); those
    still alike get a number, in the order of the page. Returns how many names changed."""
    which, twice = getattr(labels, "which", {}), _same_named(pg)
    same = [a for a in pg.obj.get("/Annots", []) if isinstance(a, pikepdf.Dictionary) and a.objgen in twice]
    if not any((pno, a.objgen) in which for a in same):
        return 0
    plain = lambda t: re.sub(r"[\W_]+", " ", t).strip().lower()
    names = {}
    for a in same:
        own, more = re.sub(r"[\s:]+$", "", str(a.TU)), which.get((pno, a.objgen), "")
        names[a.objgen] = own if not more or plain(more) == plain(own) else more if plain(own) in plain(more) else f"{own}: {more}"
    rects = getattr(labels, "rects", {})
    at = lambda a: (rects[(pno, a.objgen)].y0, rects[(pno, a.objgen)].x0) if (pno, a.objgen) in rects else (0, 0)
    count = {}
    for a in sorted(same, key=at):
        name = names[a.objgen]
        if sum(plain(v) == plain(name) for v in names.values()) > 1:
            count[plain(name)] = count.get(plain(name), 0) + 1
            name += f" ({count[plain(name)]})"
        a.TU = String(name)
    return len(same)


def name_fields(pdf, labels) -> int:
    """Names for form fields (see field_name). The buttons of a group share the group's name, so each
    also says which choice it is; a group named with a stray sentence is named after its choices."""
    n, groups = 0, {}
    for pno, pg in enumerate(pdf.pages):
        n += _tell_apart(pg, pno, labels)
        for a in pg.obj.get("/Annots", []):
            if not isinstance(a, pikepdf.Dictionary) or a.get("/Subtype") != "/Widget":
                continue
            at = (pno, a.objgen)
            if _choice(a) and at in getattr(labels, "seen", ()):
                a.Contents = String(labels[at])
                groups.setdefault(a.Parent.objgen, (a.Parent, []))[1].append(labels[at])
                n += 1
            else:
                n += field_name(a, labels.get(at) or "")
    for f, choices in groups.values():
        tu = str(f.get("/TU", "")).strip()
        if len(choices) > 1 and (not tu or len(tu) > 60 or EDITOR_NAME.fullmatch(tu)):
            f.TU = String("Choose one: " + "; ".join(c if len(c) <= 80 else c[:77] + "..." for c in choices))
    return n


def _in_leader(leaders, p) -> bool:
    # p is on the line the letters stand on, which is in the lower part of the dots' own box: the line above ends higher
    return any(r.x0 - 1 <= p.x <= r.x1 + 0.5 and r.y0 + 0.5 * (r.y1 - r.y0) <= p.y <= r.y1 + 1 for r in leaders)


def _on_line(r, y) -> bool:
    """Whether a baseline at y belongs to this link's box: the line above ends near the box's top."""
    h = r.y1 - r.y0
    # in a small box, as over a raised footnote number, the text stands higher
    return r.y0 + (0.2 * h if h < 9 else min(5, 0.38 * h)) <= y <= r.y1 + 2


def _in_box(r, p) -> bool:
    """Whether a piece of text that starts at p belongs to a link's box."""
    w, h = r.x1 - r.x0, r.y1 - r.y0
    if h > 3 * w and h > 20:  # text set up the side of the page
        return r.x0 - 3 <= p[0] <= r.x1 + 1 and r.y0 - 2 <= p[1] <= r.y1 + 2
    return r.x0 - 3 <= p[0] < max(r.x1 - min(1.5, 0.3 * w), r.x0 + 1) and _on_line(r, p[1])


def _mcid(k, pg=None):
    """The number of a piece of marked content among an element's kids; None for anything else, or
    when it stands on another page than pg."""
    if isinstance(k, int) or getattr(k, "_type_code", None) == pikepdf.ObjectType.integer:
        return int(k)
    if isinstance(k, pikepdf.Dictionary) and k.get("/Type") == "/MCR" and (pg is None or "/Pg" not in k or k.Pg.objgen == pg.objgen):
        return int(k.MCID)
    return None


def _link_words(host, pno, a, annot_text, mcid_xy, pg=None):
    """The host's marked-content pieces that start inside the link's box (page space)."""
    r = getattr(annot_text, "rects", {}).get((pno, a.objgen))
    xy = (mcid_xy or {}).get(pno, {})
    if r is None or not xy or not isinstance(host.get("/K"), Array):
        return []
    other = pg is not None and "/Pg" in host and host.Pg.objgen != pg.objgen  # begun on the page before
    out = []
    for k in host.K:
        m = _mcid(k, pg)
        if m is None or other and not isinstance(k, pikepdf.Dictionary):
            continue
        if xy.get(m) and _in_box(r, xy[m]):
            out.append(k)
    return out


def _link_owner(pno, a, annot_text, mcid_xy, row):
    """The element that holds the text in a link's box, wherever it is: a table cell, a paragraph
    that began on the page before."""
    r = getattr(annot_text, "rects", {}).get((pno, a.objgen))
    held = [row[m] for m, p in (mcid_xy or {}).get(pno, {}).items()
            if r is not None and _in_box(r, p) and m < len(row) and isinstance(row[m], pikepdf.Dictionary)]
    ids = [e.objgen for e in held]
    return max(held, key=lambda e: ids.count(e.objgen)) if held else None


def _goes_to(a):
    """Where a link leads, comparable."""
    act = a.get("/A")
    t = (act.get("/URI") or act.get("/D")) if isinstance(act, pikepdf.Dictionary) else a.get("/Dest")
    return None if t is None else t.unparse() if isinstance(t, pikepdf.Object) else str(t)


def _column_of(cell, r, xy, row):
    """The cell of a table row in whose column a field stands, judged by where the text of each column
    starts in the rows that have a cell for every column. None when that does not tell."""
    tr = cell.P
    t = tr.P
    while str(t.get("/S")) != "/Table" and "/S" in t.get("/P", {}):
        t = t.P
    if str(t.get("/S")) != "/Table":
        return None
    rows, stack = [], [t]
    while stack:
        e = stack.pop()
        if str(e.get("/S")) == "/TR":
            rows.append(list(e.K))
        else:
            stack += [k for k in e.get("/K", []) if isinstance(k, pikepdf.Dictionary) and "/S" in k]
    n = max(len(k) for k in rows)
    if len(tr.K) != n:
        return None
    left = {}
    for m, p in xy.items():
        left[row[m].objgen] = min(p[0], left.get(row[m].objgen, 1e9))
    full = [k for k in rows if len(k) == n]
    starts = [min((left[k[c].objgen] for k in full if k[c].objgen in left), default=None) for c in range(n)]
    if None in starts or any(b - a < 10 for a, b in zip(starts, starts[1:])):
        return None
    return tr.K[max((c for c in range(n) if starts[c] <= (r.x0 + r.x1) / 2), default=0)]


def _field_places(pg, pno, annot_text, mcid_xy, row, said=None):
    """Where each form field on a page belongs, from the page itself: the marked text beside it (to the
    left on its line; for a circle or box the nearest text on either side; else just above). Text that
    stands beside another field first belongs to that one.
    said: {objgen of an element: its text}.
    {objgen: (element, its marked content to follow or None)}, in the order the fields are read."""
    rects = getattr(annot_text, "rects", {})
    xy = {m: p for m, p in (mcid_xy or {}).get(pno, {}).items() if m < len(row) and isinstance(row[m], pikepdf.Dictionary)}
    boxes = {a.objgen: rects.get((pno, a.objgen)) for a in pg.obj.get("/Annots", [])
             if isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == "/Widget"}
    words = lambda t: set(re.findall(r"[^\W\d_]{3,}", str(t).lower()))
    found, first = [], set()
    for a in pg.obj.get("/Annots", []):
        r = boxes.get(a.objgen) if isinstance(a, pikepdf.Dictionary) else None
        if r is None or not xy:
            continue
        kind = a.get("/FT") or (a.Parent.get("/FT") if "/Parent" in a else None)
        box = _choice(a) or kind == "/Btn" and r.x1 - r.x0 <= 20 and r.y1 - r.y0 <= 20  # a circle or check box

        def far(m):
            x, y = xy[m]
            if r.y0 + min(4, 0.3 * (r.y1 - r.y0)) <= y <= r.y1 + 1 and r.x0 - 3 <= x <= r.x1 and not box:
                return (-1, 0, abs(x - r.x0))  # printed inside the field's own box
            if r.y0 + 2 <= y <= r.y1 + 7:  # on the field's own line
                # with rows set close, the line above or below comes near too: the one level with the box wins
                off = abs(y - 3.5 - (r.y0 + r.y1) / 2) // 5
                if x <= r.x0 + 2:
                    return (0, off, r.x0 - x + (12 if box else 0))
                return (0, off, x - r.x1) if box and x - r.x1 < 30 else (2, 0, x - r.x1)
            if y < r.y0 + 2:  # above, preferring what stands over the field
                return (1, 0, max(0, r.y0 - y) * 3 + abs(x - r.x0) / 4)
            return (3, 0, y - r.y1)
        best = min(xy, key=far)
        if far(best)[0] == 0 and xy[best][0] <= r.x0:
            # fields between that text and this one, from the left
            y = (r.y0 + r.y1) / 2
            between = sorted((b.x0, b.x1) for g, b in boxes.items() if b is not None and g != a.objgen and
                             b.y0 < y < b.y1 and b.x0 >= xy[best][0] - 3 and b.x1 <= r.x0 + 2)
            over = [m for m in xy if xy[m][1] < r.y0 and r.x0 - 8 <= xy[m][0] <= r.x1 and
                    str(row[m].get("/S")) not in ("/TD", "/TH")]
            if between and over and str(row[best].get("/S")) not in ("/TD", "/TH"):
                name = words(a.get("/TU", "") or annot_text.get((pno, a.objgen), ""))
                has = lambda m: len(name & words((said or {}).get(row[m].objgen, "")))
                named = [m for m in over if has(m) > has(best)]
                if named:  # a column of blanks under its own heading
                    best = max(named, key=lambda m: (has(m), xy[m][1], -abs(xy[m][0] - r.x0)))
                elif r.x0 - between[-1][1] > 60:  # another column of the page
                    best = max(over, key=lambda m: (round(xy[m][1]), xy[m][0]))
        if far(best)[0] == 1:  # after the whole line above, not after its first piece
            best = max((m for m in xy if row[m].objgen == row[best].objgen and abs(xy[m][1] - xy[best][1]) < 3),
                       key=lambda m: xy[m][0])
        elif box and xy[best][0] > (r.x0 + r.x1) / 2 and isinstance(row[best].get("/K"), Array):
            # a check box stands before its words, not inside their sentence
            kids = list(row[best].K)
            at = next((i for i, k in enumerate(kids) if _mcid(k, pg) == best), None)
            before = _mcid(kids[at - 1], pg) if at else None
            if at == 0:
                first.add(a.objgen)
            elif before is not None and before in xy:
                best = before
        found.append((round(r.y1 / 4), r.x0, a.objgen, row[best], best))
    found.sort(key=lambda f: f[:2])
    cells, rows = {}, {}
    for _, _, g, el, m in found:
        if str(el.get("/S")) in ("/TD", "/TH"):
            cells.setdefault(el.objgen, []).append(g)
            rows.setdefault(el.P.objgen, []).append((g, el))
    out, cols = {}, {}
    for mine in rows.values():  # one field to a cell, each under the text of its own column
        at = {g: _column_of(el, boxes[g], xy, row) for g, el in mine}
        if None not in at.values() and len({c.objgen for c in at.values()}) == len(mine):
            cols.update(at)
    for _, _, g, el, m in found:
        mine = cells.get(el.objgen)
        if g in cols:
            # before the words of its cell when it is printed before them ("___ months")
            own = [k for k in xy if row[k].objgen == cols[g].objgen]
            left = [k for k in own if xy[k][0] <= boxes[g].x0 + 2 or xy[k][1] < boxes[g].y0 + 2]
            out[g] = (cols[g], max(left, key=lambda k: (xy[k][1], xy[k][0])) if left else FIRST if own else None)
            continue
        if mine:
            # a row whose cells are blanks to fill in: one field for each empty cell after the label
            tds = list(el.P.K)
            at = next((i for i, c in enumerate(tds) if c.objgen == el.objgen), len(tds))
            free = [c for c in tds[at + 1:] if len(c.get("/K", [])) == 0 or c.objgen in cells.get("free", ())]
            if len(free) == len(mine) - 1:  # the label's own cell has a blank too ("1. ____")
                free = [el] + free
            if len(free) == len(mine):
                cells.setdefault("free", set()).update(c.objgen for c in free)
                out[g] = (free[mine.index(g)], None)
                continue
        while str(el.get("/S")) in ("/Link", "/Span", "/Formula", "/Form") and "/S" in el.get("/P", {}):
            el, m, first = el.P, None, first - {g}
        out[g] = (el, FIRST if g in first else m)
    return out


FIRST = -1  # a field that stands before the words of its element


def _put_field(host, after, el):
    """Place a Form element in its host, right after the words it belongs to and any field already there."""
    if re.fullmatch(r"/(H[1-6]?|Figure)", str(host.get("/S"))) and "/K" in host.get("/P", {}):
        host, after = host.P, host  # a heading or picture holds no fields: they follow it
    kids = list(host.K) if isinstance(host.get("/K"), Array) else [host.K] if "/K" in host else []

    def same(k):
        if isinstance(after, pikepdf.Dictionary):
            return isinstance(k, pikepdf.Dictionary) and k.objgen == after.objgen
        if isinstance(k, pikepdf.Dictionary):
            return k.get("/Type") == "/MCR" and int(k.MCID) == after
        return int(k) == after
    at = 0 if after == FIRST else next((i + 1 for i, k in enumerate(kids) if after is not None and same(k)), len(kids))
    while at < len(kids) and isinstance(kids[at], pikepdf.Dictionary) and kids[at].get("/S") == "/Form":
        at += 1
    kids.insert(at, el)
    host.K = Array(kids)
    el.P = host


def _one_label(a, b, said=""):
    """The words of a link that goes on on the next line: an address is joined as it is, and a word
    broken with a hyphen is whole again when the text (said) has it so."""
    a, b = a.rstrip(), b.lstrip()
    cut = re.search(r"([^\W\d_]+)-$", a), re.match(r"[^\W\d_]+", b)
    if all(cut) and re.search(rf"\b{cut[0][1]}{cut[1][0]}\b", said, re.I):
        return a[:-1] + b
    address = re.match(r"\W*(https?:|www\.|[\w-]+(\.[\w-]+)+/)", a, re.I) and not re.search(r"\s", a)
    return a + ("" if address or a.endswith("-") else " ") + b


def join_cut_links(pg, pno, annot_text, row, nums, named, blank=lambda m: False, said=""):
    """A link broken at the end of a line is drawn as two boxes that lead to the same place. When
    nothing stands between their words, they are one link: one element that holds both boxes.
    named: the annotations whose Contents were made here; blank: whether a piece of marked content
    shows nothing; said: the page's text. Returns how many boxes joined another."""
    rects, n = getattr(annot_text, "rects", {}), 0
    hosts = {}
    for e in nums:
        if isinstance(e, pikepdf.Dictionary) and e.get("/S") == "/Link" and "/Pg" in e and e.Pg.objgen == pg.obj.objgen:
            hosts[e.P.objgen] = e.P

    def boxes(e):
        return [k.Obj for k in e.K if isinstance(k, pikepdf.Dictionary) and "/Obj" in k]

    def worded(e):
        return any(_mcid(k, pg) is not None for k in e.K)

    def goes_on(a, b):
        p, q = rects.get((pno, a.objgen)), rects.get((pno, b.objgen))
        if p is None or q is None:
            return False
        h = max(p.y1 - p.y0, 1)
        if abs(p.y1 - q.y1) < 0.4 * h:  # the same line, side by side
            return -1 <= q.x0 - p.x1 < 0.5 * h
        return 0 < q.y1 - p.y1 < 2.2 * h and q.x0 < p.x1  # the next line

    for host in hosts.values():
        kids, i = list(host.K) if isinstance(host.get("/K"), Array) else [], 0
        while i + 1 < len(kids):
            j = i + 1
            while j + 1 < len(kids) and _mcid(kids[j], pg) is not None and blank(_mcid(kids[j], pg)):
                j += 1  # a space drawn on its own
            e, f, gap = kids[i], kids[j], kids[i + 1:j]
            if not all(isinstance(k, pikepdf.Dictionary) and k.get("/S") == "/Link" for k in (e, f)):
                i += 1
                continue
            a, b = boxes(e), boxes(f)
            if not (a and b and worded(e) and worded(f) and _goes_to(a[-1]) is not None
                    and _goes_to(a[-1]) == _goes_to(b[0]) and goes_on(a[-1], b[0])):
                i += 1
                continue
            words = [k for x in (e.K, gap, f.K) for k in x if not (isinstance(k, pikepdf.Dictionary) and "/Obj" in k)]
            for k in gap:
                row[_mcid(k)] = e
            objs = [k for x in (e, f) for k in x.K if isinstance(k, pikepdf.Dictionary) and "/Obj" in k]
            e.K = Array(words + objs)
            for k in words:
                if isinstance(k, pikepdf.Dictionary) and "/S" in k:
                    k.P = e
            for m, x in enumerate(row):
                if isinstance(x, pikepdf.Dictionary) and x.objgen == f.objgen:
                    row[m] = e
            for m, x in enumerate(nums):
                if isinstance(x, pikepdf.Dictionary) and x.objgen == f.objgen:
                    nums[m] = e
            if all(x.objgen in named for x in a + b):
                whole = String(_one_label(str(a[0].Contents), str(b[0].Contents), said))
                for x in a + b:
                    x.Contents = whole
            del kids[i + 1:j + 1]
            host.K = Array(kids)
            n += 1
    return n


def tag_annotations(pdf, doc_el, page_targets, annot_text, key, nums, mcid_xy=None, ptree=None, fpages=None):
    """PDF/UA 7.18: every visible annotation sits in the structure tree through an OBJR.
    Links go in a Link element (with Contents), widgets in a Form element (field needs TU),
    anything else in an Annot element. Each is nested in the page element whose text holds
    the annotation's text, else after the page's last element."""
    live = _in_tree(doc_el)
    for pno, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        targets = [(t, txt) for t, txt in page_targets.get(pno, []) if t.objgen in live]
        places = _field_places(pg, pno, annot_text, mcid_xy, ptree[pno],
                               {t.objgen: txt for t, txt in targets}) if ptree and pno < len(ptree) else {}
        turn = {g: n for n, g in enumerate(places)}
        made, named = [], set()
        for a in sorted((a for a in annots), key=lambda a: turn.get(a.objgen, -1) if isinstance(a, pikepdf.Dictionary) else -1):
            if not isinstance(a, pikepdf.Dictionary):
                continue
            sub = str(a.get("/Subtype", ""))
            if sub in SKIP_ANNOTS or int(a.get("/F", 0)) & 2:  # hidden
                continue
            label = annot_text.get((pno, a.objgen), "")
            low = re.sub(r"\s+", " ", label).lower().strip()
            place = places.get(a.objgen)
            host = place[0] if place else None
            if sub == "/Link" and mcid_xy:
                # by position first: the element whose words lie inside the link's box
                best = max(((len(_link_words(t, pno, a, annot_text, mcid_xy, pg)), t) for t, _ in targets),
                           key=lambda x: x[0], default=(0, None))
                host = best[1] if best[0] else None
                if host is None and ptree and pno < len(ptree):
                    host = _link_owner(pno, a, annot_text, mcid_xy, ptree[pno])
                    if host is not None and host.get("/S") == "/Link":
                        first = next((k.Obj for k in host.K if isinstance(k, pikepdf.Dictionary) and "/Obj" in k), None)
                        if first is not None and _goes_to(first) is not None and _goes_to(first) == _goes_to(a):
                            # the same link drawn twice over the same words: one element holds both
                            if "/Contents" not in a:
                                a.Contents = first.get("/Contents") or String(label or "Link")
                            host.K.append(Dictionary(Type=Name.OBJR, Obj=a, Pg=pg.obj))
                            a.StructParent = key
                            nums.append(key)
                            nums.append(host)
                            key += 1
                            continue
                        host = host.P  # another link's words: this one stands beside it
            if host is None:
                host = next((t for t, txt in targets if low and low in txt), None)
            if host is None:
                host = targets[-1][0] if targets else doc_el
            if sub == "/Link":
                role = "Link"
                if "/Contents" not in a:
                    uri = a.get("/A", {}).get("/URI") if isinstance(a.get("/A"), pikepdf.Dictionary) else None
                    mark = re.fullmatch(r"\W*(\d{1,3}|[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,3})\W*", label) if uri is None else None
                    small = getattr(annot_text, "rects", {}).get((pno, a.objgen))
                    if mark and small is not None and small.y1 - small.y0 < 9:
                        label = "Footnote " + mark[1].translate(SUPER)
                    if label:
                        named.add(a.objgen)
                    a.Contents = String(label or (str(uri) if uri is not None else "Link"))
            elif sub == "/Widget":
                role = "Form"
                alt = a.get("/Contents") if _choice(a) else None
            else:
                role = "Annot"
                if "/Contents" not in a:
                    a.Contents = String(label or sub.strip("/"))
            el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + role), P=host, Pg=pg.obj,
                                              K=Array([Dictionary(Type=Name.OBJR, Obj=a, Pg=pg.obj)])))
            if role == "Form" and alt is not None:
                el.Alt = alt
            words = _link_words(host, pno, a, annot_text, mcid_xy, pg) if role == "Link" and ptree else []
            if words:
                # the link's own words move into it, in place: "see [the guide] for details"
                kids = list(host.K)
                at = min(kids.index(m) for m in words)
                for m in words:
                    kids.remove(m)
                    ptree[pno][_mcid(m)] = el
                el.K = Array(words + [Dictionary(Type=Name.OBJR, Obj=a, Pg=pg.obj)])
                kids.insert(at, el)
                host.K = Array(kids)
            elif place:
                _put_field(host, place[1], el)
            else:
                host.K.append(el)
            a.StructParent = key
            nums.append(key)
            nums.append(el)
            made.append((len(nums) - 1, el))
            key += 1
        if made and ptree and pno < len(ptree):
            printed = fpages[pno].words() if fpages else None

            def blank(m):
                p = (mcid_xy or {}).get(pno, {}).get(m)
                return p is not None and printed is not None and not any(
                    w[0] - 0.5 <= p[0] < w[2] - 0.5 and w[1] <= p[1] <= w[3] + 1 for w in printed)
            at, els = [n for n, _ in made], [e for _, e in made]
            if join_cut_links(pg, pno, annot_text, ptree[pno], els, named, blank, " ".join(t for _, t in targets)):
                for n, e in zip(at, els):
                    nums[n] = e
    return key


def _columns(items, gap=40.0):
    """An element whose text runs down one column and continues in the next (a paragraph
    across a column break): split its pieces into side-by-side columns, left to right, but only
    when the model's reading confirms that order (median matched position rises column to
    column and each column's positions lie before the next one's). Else None."""
    if len(items) < 2 or any(len(t) < 4 for t in items):
        return None
    # the rest of a paragraph stands at the top of the next column: all of it higher up and further right
    ys = sorted({t[2] for t in items})
    for a, b in zip(ys, ys[1:]):
        if b - a > 25:
            low, high = [t for t in items if t[2] >= b], [t for t in items if t[2] <= a]
            tl, th = (sorted(t[3] for t in g if t[3] is not None) for g in (low, high))
            if tl and th and min(t[1] for t in high) > max(t[1] for t in low) and \
                    min(t[1] for t in high) > min(t[1] for t in low) + 100 and tl[(3 * len(tl)) // 4] < th[len(th) // 4]:
                return [low, high]
    if len(items) < 4:
        return None
    xs = sorted(items, key=lambda t: t[1])
    groups, cur = [], [xs[0]]
    for it in xs[1:]:
        if it[1] - cur[-1][1] > gap:
            groups.append(cur)
            cur = [it]
        else:
            cur.append(it)
    groups.append(cur)
    # a column has at least three lines; a piece that starts in the middle of a line (a link, a raised
    # number) belongs to the column on its left
    cols = []
    for g in groups:
        if len({round(t[2]) for t in g}) >= 3 or not cols:
            cols.append(g)
        else:
            cols[-1] = cols[-1] + g
    if len(cols) < 2:
        return None
    if len(cols) < len(groups):  # then its lines must also start at one left edge, unlike words here and there
        for g in cols:
            first = {}
            for t in g:
                first[round(t[2] / 3)] = min(t[1], first.get(round(t[2] / 3), t[1]))
            edges = sorted(first.values())
            if max(sum(e <= x <= e + 3 for x in edges) for e in edges) < max(4, 0.6 * len(edges)):
                return None
    groups = cols
    med = []
    for g in groups:
        if len({round(t[2]) for t in g}) < 2:
            return None  # one line: a tab stop or a label, not a column
        tk = sorted(t[3] for t in g if len(t) > 3 and t[3] is not None)
        if len(tk) < 2:
            return None
        if len({round(t[2]) for t in g}) < 3:
            return None  # a column has at least three lines
        med.append((tk[len(tk) // 4], tk[(3 * len(tk)) // 4]))  # quartiles: robust to a stray match
    for a, b in zip(med, med[1:]):
        if not a[1] < b[0]:  # (nearly) every piece of a column is read before the next column
            return None
    return groups


def _scripts(items):
    """{mcid: (item, body size)} of an element's short pieces set clearly smaller than its text."""
    sized = [t for t in items if len(t) > 8 and t[8]]
    if len(sized) < 2:
        return {}
    weight = {}
    for t in sized:
        weight[round(t[8], 1)] = weight.get(round(t[8], 1), 0) + t[6]
    body = max(weight, key=lambda s: (weight[s], s))
    return {t[0]: (t, body) for t in sized if t[8] < 0.85 * body and t[6] <= 12}


def _side_label(items, gap=25.0):
    """A label that stands beside several lines, level with their middle ("Choose one:" left of its
    options), is read before them when the model read it so: (label, the rest), or None."""
    if len(items) < 3 or any(len(t) < 4 for t in items):
        return None
    xs = sorted(items, key=lambda t: t[1])
    for k in range(1, len(xs)):
        label, rest = xs[:k], xs[k:]
        if max(t[2] for t in label) - min(t[2] for t in label) > 3:
            return None  # more than one line
        toks = [[t[3] for t in g if t[3] is not None] for g in (label, rest)]
        starts = {}  # the options all start at one left edge
        for t in rest:
            y = next((y for y in starts if abs(y - t[2]) <= 4), t[2])
            starts[y] = min(t[1], starts.get(y, t[1]))
        # (in a full item, place 5 says that it is mathematics, place 6 how many letters it has)
        if len(starts) < 2 or max(starts.values()) - min(starts.values()) > 20 or any(len(t) > 6 and t[5] for t in items) \
                or len(label[0]) > 6 and sum(t[6] for t in label) < 3:
            continue
        if rest[0][1] - label[-1][1] > gap and min(t[2] for t in rest) < label[0][2] - 3 < max(t[2] for t in rest) \
                and all(toks) and max(toks[0]) < min(toks[1]):
            return label, rest
    return None


def reading_order(items, tol=3.0):
    """MCIDs of one element in reading order: lines top to bottom, left to right in a line.
    items: (mcid, x, y) with y down. Content-stream order is kept when positions are missing."""
    if not items or len(items[0]) < 3:
        return [it[0] for it in items]
    turns = [it[9] if len(it) > 9 else 0 for it in items]
    turn = max((1, -1), key=turns.count)
    if turns.count(turn) > len(items) / 2:  # set sideways: its lines stand side by side, each read along the page
        items = [(it[0], it[2] * turn, -it[1] * turn, *it[3:9]) for it in items]
    cols = _columns(items)
    if cols:
        return [m for c in cols for m in reading_order([(*it[:3], None, *it[4:]) for it in c], tol)]
    if side := _side_label(items):
        return [m for part in side for m in reading_order([(*it[:3], None, *it[4:]) for it in part], tol)]
    rows, out = [], []
    small = _scripts(items)
    for it in sorted((t for t in items if t[0] not in small), key=lambda t: t[2]):
        if rows and abs(it[2] - rows[-1][-1][2]) <= tol:
            rows[-1].append(it)
        else:
            rows.append([it])
    for it, body in small.values():  # an exponent, index or note mark is read in the line it is set on
        near = [r for r in rows if -0.6 * body <= it[2] - r[0][2] <= 0.4 * body]
        if near:
            min(near, key=lambda r: abs(it[2] - r[0][2])).append(it)
        else:
            rows.append([it])
    rows.sort(key=lambda r: r[0][2])

    for r in rows:
        out += [t[0] for t in sorted(r, key=lambda t: t[1])]
    return out


def _only_misread(run, e, page, said) -> bool:
    """The model read these words of element e, and the page's own text says otherwise: it has nearly the same
    ones, and they are heard, or nothing is drawn there besides text that could hold them."""
    w = re.findall(r"(?:[^\W_]|[\x00\ufffd])+", unicodedata.normalize("NFKC", page.text()).lower())
    want = "".join(run)
    if want in "".join(w):
        return False  # printed so, and yet not heard
    best = max((w[i:i + n] for n in range(max(1, len(run) - 1), len(run) + 2) for i in range(len(w) - n + 1)),
               key=lambda x: _alike("".join(x), want), default=[])
    near = "".join(best)
    if _alike(near, want) >= 0.75:
        return not re.search(r"[\x00\ufffd]", near) and near in said
    r = rect_of(e, page)
    return r is not None and not r.is_empty and page.bare(r) < 0.002


def _alike(a, b) -> float:
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return m.ratio() if m.real_quick_ratio() >= 0.7 and m.quick_ratio() >= 0.7 else 0.0


def words_not_heard(path, pages, least=5, own=None) -> list:
    """[(page, words)] the model read as content that the finished file does not give to a listener:
    five or more words in a row, whatever the reason. Mathematics and tables are written in another way
    than they are read, so they are left out. own: {page index: page} of the pages whose text is their own,
    which settles what the model misread."""
    from . import readback

    def words(t):  # ("ffi" can be one sign in the file)
        return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", t).lower())
    said = "".join("".join(words(i["text"] or "")) for i in readback.walk(path))
    out = []
    for p, els in enumerate(pages):
        for e in els:
            if str(e.get("role")).lower() in ("artifact", "figure", "formula", "table"):
                continue
            w, run = words(text_of(e)), []
            for k in range(len(w) + 1):
                # a word is heard when it is in some run of three words that is
                if k < len(w) and not any("".join(w[max(0, j):j + 3]) in said for j in (k - 2, k - 1, k)):
                    run.append(w[k])
                    continue
                if len(run) >= least and sum(len(x) > 2 for x in run) >= 0.6 * len(run) \
                        and not (own and p in own and _only_misread(run, e, own[p], said)):
                    out.append((p + 1, " ".join(run)))
                run = []
    return out


def drop_empty_headings(path) -> int:
    """A heading the model imagined (often the title of the page before) holds only blanks: it is
    not a place to jump to, so it stops being a heading."""
    from . import readback
    texts = readback.page_mcid_text(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pidx = {p.objgen: i for i, p in enumerate(pdf.pages)}

        def nothing(e, pg=None):  # neither text nor anything with a description inside
            pg = pidx.get(e.Pg.objgen) if "/Pg" in e else pg
            if "/Alt" in e or "/ActualText" in e:
                return False
            kids = e.get("/K", [])
            for k in kids if isinstance(kids, Array) else [kids]:  # one kid may stand without a list
                if isinstance(k, pikepdf.Dictionary) and "/S" in k:
                    if not nothing(k, pg):
                        return False
                    continue
                at = pg
                if isinstance(k, pikepdf.Dictionary):
                    if "/MCID" not in k:
                        return False
                    at, k = pidx.get(k.Pg.objgen) if "/Pg" in k else pg, k.MCID
                if at is None or texts[at].get(int(k), "").strip():
                    return False
            return True
        gone = [o for o in pdf.objects if isinstance(o, pikepdf.Dictionary) and "/P" in o
                and re.fullmatch(r"/H[1-6]", str(o.get("/S"))) and nothing(o)]
        for o in gone:
            o.S = Name.P
        if gone:
            pdf.save(path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
                     force_version="1.7" if str(pdf.pdf_version) >= "2" else None)
    return len(gone)


def _formula_alts(path):
    """PDF/UA 7.7: a Formula needs a text alternative. Inline formulas get the text they draw,
    read back from the saved file (fonts' own Unicode maps)."""
    from . import readback
    texts = readback.page_mcid_text(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pidx = {p.objgen: i for i, p in enumerate(pdf.pages)}
        for o in pdf.objects:
            if isinstance(o, pikepdf.Dictionary) and o.get("/S") == "/Formula" and str(o.get("/Alt", "")) == "\x00formula":
                pg = pidx.get(o.Pg.objgen) if "/Pg" in o else None
                t = "".join(texts[pg].get(int(k), "") for k in o.K if isinstance(k, int)
                            or getattr(k, "_type_code", None) == pikepdf.ObjectType.integer) if pg is not None else ""
                t = re.sub(r"[\ufe00-\ufe0f\u200b-\u200d]", "", t)
                o.Alt = String(re.sub(r"\s+", " ", t).strip() or "formula")
        pdf.save(path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
                 force_version="1.7" if str(pdf.pdf_version) >= "2" else None)


CONT_NOTE = re.compile(r"\W*(cont(inue)?['’]?d|continued|continues)\b", re.I)  # "(cont'd next page)", "Continued"


def formula_places(els, mcids, page):
    """Give each piece near a displayed formula to the passage it is printed in. Letters and signs
    look alike everywhere, so matching by text hands parts of a formula to the sentence beside it
    (read twice: the formula has its own description) and parts of a sentence to the formula (never
    read). The reading says where each stands; that is used only on pages where its places are right
    for the running text, and running text itself is never moved. Returns how many were moved."""
    boxes = {i: r for i, e in enumerate(els) if str(e.get("role")) in ("Formula", "P", "LI") and not e.get("_own")
             and (r := rect_of(e, page)) is not None}
    maths = [i for i in boxes if els[i].get("role") == "Formula"]
    if not maths:
        return 0
    # running text: long pieces in a text font
    prose = [m for m in mcids if m[0] in boxes and len(m) > 7 and els[m[0]]["role"] != "Formula" and not m[6] and m[7] >= 12]
    # the places read drift down a page, by up to some lines: running text shows by how much
    shifts = []
    for i, r in boxes.items():
        ys = [m[3] for m in prose if m[0] == i]
        if ys and abs((top := min(ys) - 8 - r.y0) - (end := max(ys) + 7 - r.y1)) <= 12:
            shifts.append(((r.y0 + r.y1) / 2, (top + end) / 2))
    if len(shifts) < 2:
        return 0
    shifts.sort()

    def true(y):
        for (a, da), (b, db) in zip(shifts, shifts[1:]):
            if y <= b:
                return y + (da if y <= a or b == a else da + (db - da) * (y - a) / (b - a))
        return y + shifts[-1][1]
    boxes = {i: Rect(r.x0, true(r.y0), r.x1, true(r.y1)) for i, r in boxes.items()}
    off = lambda i, x, y: max(boxes[i].y0 - y, y - boxes[i].y1, 0)
    beside = lambda i, x: boxes[i].x0 - 15 <= x <= boxes[i].x1 + 15
    if sum(off(m[0], m[2], m[3]) <= 4 for m in prose) < 0.9 * len(prose):
        return 0
    moved = 0
    for k, m in enumerate(mcids):
        i, x, y = m[0], m[2], m[3]
        if i not in boxes or len(m) < 8 or m[1] in els[i].get("_lbl", ()):
            continue
        here = off(i, x, y)
        if here == 0 and beside(i, x):
            continue
        if els[i]["role"] == "Formula":  # part of a sentence, or of another formula?
            to = [j for j in boxes if j != i and off(j, x, y) == 0 and beside(j, x)] if here > 3 else []
        else:
            if not m[6] and m[7] >= 12:
                continue
            to = [j for j in maths if (d := off(j, x, y)) < here and (d == 0 or d < 8 and m[7] <= 3)
                  and (beside(j, x) or beside(i, x))]
        if to:
            best = min(to, key=lambda j: (off(j, x, y), abs((boxes[j].y0 + boxes[j].y1) / 2 - y)))
            mcids[k] = (best, *m[1:])
            moved += 1
    return moved


def build_tree(pdf, pages, per_page_mcids, title, lang, annot_text=None, fpages=None):
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc_el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root, K=Array()))
    root.K = Array([doc_el])
    parent_tree = []

    def elem(s, parent, **kw):
        d = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + s), P=parent, K=Array(), **kw))
        parent.K.append(d)
        return d

    page_targets = {}
    list_labels = {}  # list element -> (it, the labels of its items)
    list_stack = []  # [(level, L elem, last LI)]
    page_math = {pno: {m: (r[4], r[5], r[6] if len(r) >= 7 else False) for _, m, *r in mc if len(r) >= 6}
                 for pno, mc in enumerate(per_page_mcids)}
    stats_formulas = _told.formulas = [0]
    stats_places = _told.formula_places = [0]
    stats_tables_merged = _told.tables_merged = [0]
    open_table = None  # [page, Table element, columns] of a table that ended its page
    page_headings, recent_headings = set(), []
    really = {}  # Table element -> what it is instead of a table
    last_table = {}  # page -> (page, Table element, columns, its header row text) of its last table
    last_h = 0
    heading_at = {}  # heading element -> (text, page index, where its first line sits)
    # headings that never use H1 (a document whose top sections are H2) are shifted up as a whole,
    # so siblings stay siblings: H2 H2 H2 becomes H1 H1 H1, not H1 H2 H2
    hl = [int(str(e.get("role"))[1]) for els in pages for e in els
          if re.fullmatch(r"H[1-6]", str(e.get("role")))]
    h_shift = min(hl) - 1 if hl else 0
    last_p = None  # (page, P element, text) of the last paragraph, for one cut by a page break
    for pno, (els, pg) in enumerate(zip(pages, pdf.pages)):
        mcids = per_page_mcids[pno]
        if fpages:
            stats_places[0] += formula_places(els, mcids, fpages[pno])
        by_el = {}
        for idx, m, *xy in mcids:
            by_el.setdefault(idx, []).append((m, *xy))
        # (our own text was written in the order it is read)
        by_el = {i: [t[0] for t in v] if all(t[0] in els[i].get("_own", ()) for t in v) else reading_order(v)
                 for i, v in by_el.items()}
        pmap = {}
        page_targets[pno] = []
        order = [i for i, e in enumerate(els) if str(e.get("role")) != "Note"] + \
                [i for i, e in enumerate(els) if str(e.get("role")) == "Note"]
        recent_headings = (recent_headings + [page_headings])[-3:]
        prev_headings = set().union(*recent_headings)
        page_headings = {_norm(text_of(x) or "") for x in els if isinstance(x, dict)
                         and str(x.get("role", "")).upper() in ("H1", "H2", "H3", "H4", "H5", "H6")}
        first_body = True
        seen_table_on_page = False
        heading_on_page = False  # a heading before a table starts a new table, whatever its header
        for i in order:
            e = els[i]
            role = str(e.get("role"))
            if role.lower() == "artifact":
                continue
            ms = by_el.get(i, [])
            if role == "LI":
                lvl = int(e.get("level") or 1) if str(e.get("level", "")).isdigit() else 1
                while list_stack and list_stack[-1][0] > lvl:
                    list_stack.pop()
                if not list_stack or list_stack[-1][0] < lvl:
                    parent = list_stack[-1][2] if list_stack else doc_el
                    L = elem("L", parent)
                    list_stack.append([lvl, L, None])
                li = elem("LI", list_stack[-1][1])
                target = elem("LBody", li)
                list_stack[-1][2] = target  # a deeper list nests inside this item's LBody
            else:
                # a paragraph, table or figure followed by a sub-item belongs to the item above it:
                # it stays inside that item, and the sub-list continues instead of starting over
                pos = order.index(i)
                nxt = next((els[j] for j in order[pos + 1:] if str(els[j].get("role")).lower() != "artifact"), None)
                inside = (list_stack and list_stack[-1][2] is not None and role in ("P", "Table", "Figure", "Formula")
                          and nxt is not None and str(nxt.get("role")) == "LI"
                          and str(nxt.get("level", "")).isdigit() and int(nxt["level"]) > 1)
                home = list_stack[-1][2] if inside else doc_el
                # (a footnote does not end the list: the items go on at the top of the next page)
                if not inside and role != "Note" and not e.get("continued_from_previous"):
                    list_stack = []
                if role == "Table":
                    target = None
                    rows_e = [r if isinstance(r, list) else [r] for r in (e.get("rows") or [])] or [[""]]
                    into = None
                    nc_e = max(len(r) for r in rows_e)
                    head_e = _norm(" ".join(map(str, rows_e[0])))
                    prev_t = last_table.get(pno - 1)
                    if (prev_t and not seen_table_on_page and not heading_on_page and prev_t[2] == nc_e
                            and open_table and first_body  # it ended its page, and this one begins the next
                            and (head_e == prev_t[3]  # the header row repeated on the next page
                                 or e.get("continued_from_previous"))
                            and not _printed_above(e, els)):
                        into = prev_t[1]
                    t_el, t_nc = build_table(e, [m for m in mcids if m[0] == i], home, elem, pg, pmap, into)
                    if into is not None:
                        really.pop(into.objgen, None)  # it goes on over a page: a table after all
                    elif e.get("_really"):
                        really[t_el.objgen] = (t_el, e["_really"])
                    open_table = [pno, t_el, t_nc]
                    last_table[pno] = (pno, t_el, t_nc, head_e if into is None else prev_t[3])
                    seen_table_on_page = True
                    stats_tables_merged[0] += into is not None
                    first_body = False
                    continue
                elif role in ("H1", "H2", "H3", "H4", "H5", "H6"):
                    # a title repeated from the previous page (a running section title) starts nothing new
                    if _norm(text_of(e) or "") not in prev_headings:
                        heading_on_page = True
                    lv = min(int(role[1]) - h_shift, last_h + 1)  # PDF/UA 7.4.2: no skipped heading levels
                    last_h = lv
                    target = elem(f"H{lv}", doc_el)
                    heading_at[target.objgen] = (text_of(e) or "", pno, min(((r[3], r[2]) for r in mcids if r[0] == i and len(r) > 3), default=None))
                elif role == "Note":
                    target = elem("Note", doc_el)
                    target.ID = String(f"note-{pno + 1}-{i + 1}")  # PDF/UA 7.9: a Note has an ID
                elif role == "P" and first_body and last_p is not None and last_p[0] == pno - 1 \
                        and re.match(r"^[a-z]", (text_of(e) or "").lstrip()) \
                        and not re.search(r"[.?!:;\"”)]\s*$", last_p[2]):
                    # a paragraph cut by the page break: the same P continues, its content on two pages
                    target = last_p[1]
                    for m in ms:
                        target.K.append(Dictionary(Type=Name.MCR, Pg=pg.obj, MCID=m))
                        pmap[m] = target
                    first_body = False
                    continue
                elif role in ("P", "Figure", "Caption", "Formula"):
                    target = elem(role, home)
                    if role == "Formula":  # PDF/UA 7.7: a Formula has a text alternative
                        target.Alt = String(str(e.get("alt") or e.get("text") or "formula"))
                    if role == "Figure":
                        target.Alt = String(str(e.get("alt") or e.get("text") or "Figure"))
                        # the model describes figures in ALT_LANG (English by default); in a document
                        # in another language, say so, so a screen reader reads it with the right voice
                        if ALT_LANG and lang and lang.split("-")[0].lower() != ALT_LANG.split("-")[0].lower():
                            target.Lang = String(ALT_LANG)
                else:
                    target = elem("P", doc_el)
            if target is None:
                continue
            target.Pg = pg.obj
            if e.get("lang"):
                target.Lang = String(e["lang"])
            first_body = False
            if role != "Note":  # a table or a sentence runs on to the next page past the footnotes
                if not CONT_NOTE.match(text_of(e) or ""):
                    open_table = None  # body text after a table: it does not run on to the next page
                last_p = (pno, target, text_of(e) or "") if role == "P" else None
            page_targets[pno].append((target, re.sub(r"\s+", " ", text_of(e)).lower()))
            mark = [m for m in ms if m in e.get("_lbl", ())] if role == "LI" else []
            if mark and len(mark) < len(ms):  # the item's bullet or number is its label
                li = target.P
                lbl = elem("Lbl", li)
                lbl.Pg = pg.obj
                li.K = Array([lbl, target])
                for m in mark:
                    lbl.K.append(m)
                    pmap[m] = lbl
                ms = [m for m in ms if m not in mark]
                list_labels.setdefault(li.P.objgen, (li.P, []))[1].append(e["_marker"])
            info = page_math.get(pno, {})
            if str(target.get("/S")) in ("/P", "/LBody") and any(info.get(m, (False, 0, False))[0] for m in ms):
                # maths inside a sentence: each run of pieces set in a math font becomes a Formula
                # child (short pieces in a text font between two math pieces, "= 2", join the run)
                flag = [info.get(m, (False, 0, False))[0] for m in ms]
                for k in range(1, len(ms) - 1):
                    if not flag[k] and flag[k - 1] and flag[k + 1] and info.get(ms[k], (False, 9, False))[1] <= 3:
                        flag[k] = True
                # digits and brackets in the text font next to maths belong to it, on either side
                for rng in (range(len(ms)), range(len(ms) - 1, -1, -1)):
                    for k in rng:
                        if not flag[k] and info.get(ms[k], (False, 0, False))[2]:
                            nb = [j for j in (k - 1, k + 1) if 0 <= j < len(ms)]
                            if any(flag[j] for j in nb):
                                flag[k] = True
                f_el = None
                for m, f in zip(ms, flag):
                    if f:
                        if f_el is None:
                            f_el = elem("Formula", target)
                            f_el.Pg = pg.obj
                            f_el.Alt = String("\x00formula")  # filled from the saved text below
                            stats_formulas[0] += 1
                        f_el.K.append(m)
                        pmap[m] = f_el
                    else:
                        f_el = None
                        target.K.append(m)
                        pmap[m] = target
                continue
            for m in ms:
                target.K.append(m)
                pmap[m] = target
        n = max(pmap) + 1 if pmap else 0
        parent_tree.append(Array([pmap.get(k, pikepdf.Object.parse(b"null")) for k in range(n)]))
        pg.obj.StructParents = pno
        pg.obj.Tabs = Name.S

    for L, said in list_labels.values():
        L.A = Dictionary(O=Name.List, ListNumbering=Name("/" + list_numbering(said)))

    # drop structure elements that ended up with no content (cells stay: tables must be regular)
    def prune(el):
        kids = el.get("/K")
        if not isinstance(kids, Array):
            return
        keep = Array()
        for k in kids:
            if isinstance(k, pikepdf.Dictionary) and "/S" in k:
                prune(k)
                empty = len(k.get("/K", [])) == 0 and str(k.S) not in ("/TD", "/TH", "/TR", "/Figure")
                if empty:
                    continue
            keep.append(k)
        el.K = keep
    prune(doc_el)
    # re-clamp heading levels after pruning (PDF/UA 7.4.2: the first heading is H1, no skips)
    last = 0
    marks = []
    for k in doc_el.K:
        if isinstance(k, pikepdf.Dictionary) and str(k.get("/S", "")) in ("/H1", "/H2", "/H3", "/H4", "/H5", "/H6"):
            lv = min(int(str(k.S)[2]), last + 1)
            k.S = Name(f"/H{lv}")
            last = lv
            text, page, at = heading_at[k.objgen]
            top = None
            if at and fpages:  # from the page as displayed to the PDF's own coordinates, a little above the line
                top = round((Point(at[1], max(0, at[0] - 24)) * fpages[page].matrix.inverse()).y, 1)
            marks.append((lv, text, page, top))
    _told.bookmarks = add_bookmarks(pdf, marks)

    nums = Array()
    ptree = []
    for k, arr in enumerate(parent_tree):
        nums.append(k)
        ptree.append(pdf.make_indirect(arr))
        nums.append(ptree[-1])
    mcid_xy = {pno: {m[1]: (m[2], m[3]) for m in mc} for pno, mc in enumerate(per_page_mcids)}
    next_key = tag_annotations(pdf, doc_el, page_targets, annot_text or {}, len(parent_tree), nums, mcid_xy, ptree, fpages)
    for t_el, what in really.values():  # last, when every word and field has its cell
        tables.relabel(pdf, t_el, what)
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=nums))
    root.ParentTreeNextKey = next_key
    pdf.Root.StructTreeRoot = root
    pdf.Root.MarkInfo = Dictionary(Marked=True)
    ocp = pdf.Root.get("/OCProperties")
    if ocp is not None:  # PDF/UA 7.10: every optional-content configuration needs a Name
        for k, cfg in enumerate([ocp.get("/D")] + list(ocp.get("/Configs", []))):
            if cfg is not None and "/Name" not in cfg:
                cfg.Name = String(f"Layer config {k}")
            if cfg is not None and "/AS" in cfg:
                del cfg.AS
    pdf.Root.Lang = String(lang)
    pdf.Root.ViewerPreferences = Dictionary(DisplayDocTitle=True)
    from .docmeta import modern_metadata
    modern_metadata(pdf)
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["dc:title"] = title
        meta["pdfuaid:part"] = "1"
    pdf.docinfo[Name.Title] = title


def fix_filespecs(pdf):
    """PDF/UA 7.11: an embedded file's specification needs both names, F and UF."""
    n = 0
    for o in pdf.objects:
        if isinstance(o, Dictionary) and "/EF" in o:
            name = str(o.get("/UF", "") or o.get("/F", "") or "attachment")
            for k in ("/F", "/UF"):
                if not str(o.get(k, "")):
                    o[k] = String(name)
                    n += 1
    return n


def fix_hidden_ocr_fonts(pdf):
    """PDF/UA 7.21.8: Acrobat writes a scan's recognised text in HiddenHorzOCR, an invisible font whose
    embedded program has no glyphs, so every character is a reference to .notdef. Give it a program
    with one blank glyph for all codes; the text itself (ToUnicode) is untouched."""
    todo = [o for o in pdf.objects if isinstance(o, Dictionary) and o.get("/Subtype") == "/Type0"
            and "HiddenHorzOCR" in str(o.get("/BaseFont", ""))]
    if not todo:
        return 0
    import io
    from fontTools.fontBuilder import FontBuilder
    from fontTools.ttLib.tables._g_l_y_f import Glyph
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "blank"])
    fb.setupCharacterMap({32: "blank"})
    fb.setupGlyf({".notdef": Glyph(), "blank": Glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "blank": (500, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "HiddenHorzOCR", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    program = pdf.make_stream(buf.getvalue(), Length1=len(buf.getvalue()))
    gids = pdf.make_stream(b"\x00\x01" * 65536)
    for font in todo:
        d = font.DescendantFonts[0]
        for k in ("/FontFile", "/FontFile3", "/CIDSet"):
            if k in d.FontDescriptor:
                del d.FontDescriptor[k]
        d.FontDescriptor.FontFile2 = program
        d.Subtype = Name.CIDFontType2
        d.CIDToGIDMap = gids
    return len(todo)


def fix_font_dicts(pdf):
    """Font-dictionary fixes PDF/UA asks for: CIDToGIDMap, subtype/program agreement, encodings,
    stale CharSet/CIDSet, widths matching the program."""
    for obj in pdf.objects:  # PDF/UA 7.21.3.2: embedded Type2 CIDFonts need a CIDToGIDMap
        if isinstance(obj, pikepdf.Dictionary) and obj.get("/Subtype") == "/CIDFontType2" \
                and "/CIDToGIDMap" not in obj:
            obj.CIDToGIDMap = Name.Identity
        # a Type1 font whose substitute program is TrueType (FontFile2) must say TrueType
        if isinstance(obj, pikepdf.Dictionary) and obj.get("/Subtype") == "/Type1" \
                and "/FontFile2" in obj.get("/FontDescriptor", {}):
            obj.Subtype = Name.TrueType
        # PDF/UA 7.21.6: a non-symbolic TrueType font must use WinAnsi or MacRoman encoding
        if isinstance(obj, pikepdf.Dictionary) and obj.get("/Subtype") == "/TrueType" \
                and not int(obj.get("/FontDescriptor", {}).get("/Flags", 0)) & 4 \
                and obj.get("/Encoding") not in (Name.WinAnsiEncoding, Name.MacRomanEncoding):
            enc = obj.get("/Encoding")
            if isinstance(enc, pikepdf.Dictionary):
                if enc.get("/BaseEncoding") not in (Name.WinAnsiEncoding, Name.MacRomanEncoding):
                    enc.BaseEncoding = Name.WinAnsiEncoding  # Differences (AGL names) may stay
            elif enc is None or isinstance(enc, Name):
                obj.Encoding = Name.WinAnsiEncoding
        # PDF/UA 7.21.4.2: an optional CharSet / CIDSet that lists the wrong glyphs fails; drop them
        if isinstance(obj, pikepdf.Dictionary) and obj.get("/Type") == "/FontDescriptor":
            for k in ("/CharSet", "/CIDSet"):
                if k in obj:
                    del obj[k]
        # PDF/UA 7.21.5: Widths must match the embedded program (substitutes can leave 0s)
        if isinstance(obj, pikepdf.Dictionary) and obj.get("/Subtype") == "/TrueType" \
                and "/Widths" in obj and "/FontFile2" in obj.get("/FontDescriptor", {}):
            _fix_widths(obj)


def _fix_widths(font):
    import io
    from fontTools.ttLib import TTFont
    try:
        tt = TTFont(io.BytesIO(font.FontDescriptor.FontFile2.read_bytes()))
        cmap, hmtx = tt.getBestCmap() or {}, tt["hmtx"]
        upm = tt["head"].unitsPerEm
    except Exception:
        return
    first = int(font.get("/FirstChar", 0))
    w = [float(x) for x in font.Widths]
    diffs = {}
    enc = font.get("/Encoding")
    base = enc.get("/BaseEncoding") if isinstance(enc, pikepdf.Dictionary) else enc
    codec = "mac_roman" if base == Name.MacRomanEncoding else "cp1252"
    if isinstance(enc, pikepdf.Dictionary) and isinstance(enc.get("/Differences"), Array):
        from fontTools.agl import toUnicode
        code = 0
        for v in enc.Differences:
            if isinstance(v, pikepdf.Name):
                u = toUnicode(str(v)[1:])
                if u:
                    diffs[code] = ord(u[0])
                code += 1
            else:
                code = int(v)
    for i in range(len(w)):
        code = first + i
        try:  # the font's own remapping first, then the standard meaning of the code
            uni = diffs[code] if code in diffs else ord(bytes([code]).decode(codec))
        except Exception:
            continue
        g = cmap.get(uni)
        if g is not None:
            real = hmtx[g][0] * 1000 / upm
            if abs(real - w[i]) > 1:
                w[i] = round(real, 2)
    font.Widths = Array(w)


def _ap_streams(a):
    ap = a.get("/AP")
    if not isinstance(ap, pikepdf.Dictionary):
        return
    for kind in ("/N", "/D", "/R"):
        v = ap.get(kind)
        if isinstance(v, pikepdf.Stream):
            yield v
        elif isinstance(v, pikepdf.Dictionary):
            for st in v.values():
                if isinstance(st, pikepdf.Stream):
                    yield st


def redraw_dingbat_checks(pdf):
    """PDF/UA 7.21.4.1 / 7.21.7: checkbox and radio appearances usually draw a ZapfDingbats glyph
    with an unembedded font. Redraw each as a vector check mark so no font is needed."""
    n = 0
    for pg in pdf.pages:
        for a in pg.obj.get("/Annots", []):
            if not isinstance(a, pikepdf.Dictionary) or a.get("/Subtype") != "/Widget":
                continue
            for st in _ap_streams(a):
                fonts = st.get("/Resources", {}).get("/Font", {})
                zd = [k for k, f in fonts.items() if "Dingbats" in str(f.get("/BaseFont", ""))]
                if not zd:
                    continue
                ops = pikepdf.parse_content_stream(st)
                if not any(str(o) == "Tf" and str(x[0]) in zd for x, o in ops):
                    continue
                bx = [float(v) for v in st.get("/BBox", [0, 0, 10, 10])]
                w, h = bx[2] - bx[0], bx[3] - bx[1]
                fill = "0 g"
                for x, o in ops:  # keep the glyph's colour
                    if str(o) in ("g", "rg", "k"):
                        fill = " ".join(f"{float(v):g}" for v in x) + " " + str(o)
                pts = [(0.2, 0.52), (0.42, 0.28), (0.8, 0.75)]
                xy = [(bx[0] + w * u, bx[1] + h * v) for u, v in pts]
                body = (f"q {fill} {fill.replace(' g', ' G').replace(' rg', ' RG').replace(' k', ' K')} "
                        f"{max(1.0, min(w, h) * 0.12):.2f} w 1 J 1 j "
                        f"{xy[0][0]:.2f} {xy[0][1]:.2f} m {xy[1][0]:.2f} {xy[1][1]:.2f} l "
                        f"{xy[2][0]:.2f} {xy[2][1]:.2f} l S Q")
                # keep everything outside the glyph's BT..ET (borders, backgrounds)
                keep, in_bt = [], False
                for x, o in ops:
                    if str(o) == "BT":
                        in_bt = True
                    elif str(o) == "ET":
                        in_bt = False
                    elif not in_bt:
                        keep.append((x, o))
                st.write(pikepdf.unparse_content_stream(keep) + b"\n" + body.encode())
                for k in zd:
                    del st.Resources.Font[k]
                n += 1
    return n


def name_missing_glyph_boxes(pdf):
    """PDF/UA 7.21.8: text may not draw a font's "missing character" glyph, yet some files use its
    empty box as a checkbox. Give the font a copy of that box as a character of its own, meaning
    a ballot box, and draw the copy: the page looks the same. Returns the fonts changed."""
    import io
    from fontTools.ttLib import TTFont
    copies = {}  # font objgen -> code of the copy, or None when the font can't be helped

    def copy_box(font):
        try:
            d = font.DescendantFonts[0]
            fd = d.FontDescriptor
            if str(font.Encoding) != "/Identity-H" or str(d.get("/CIDToGIDMap", "/Identity")) != "/Identity":
                return None
            tt = TTFont(io.BytesIO(bytes(fd.FontFile2.read_bytes())))
            order, glyf = tt.getGlyphOrder(), tt["glyf"]
            box = glyf[order[0]]
            if not box.numberOfContours:
                return None  # draws nothing: not a box anyone sees
            new, metrics = len(order), tt["hmtx"].metrics[order[0]]
            name = "pdfua.box"
            tt.setGlyphOrder([*order, name])
            glyf.glyphs[name] = box
            glyf.glyphOrder = tt.getGlyphOrder()
            tt["hmtx"].metrics[name] = metrics
            for t in ("hdmx", "LTSH", "VDMX"):  # optional device tables, sized by glyph count
                if t in tt:
                    del tt[t]
            buf = io.BytesIO()
            tt.save(buf)
            width = _cid_widths(font)(0) * 1000
            fd.FontFile2 = pdf.make_stream(buf.getvalue(), Length1=len(buf.getvalue()))
            if "/CIDSet" in fd:
                del fd["/CIDSet"]
            d.W = Array([*(d.get("/W") or []), new, Array([width])])
            entry = b"1 beginbfchar\n<%04X> <2610>\nendbfchar\n" % new
            tu = font.get("/ToUnicode")
            if isinstance(tu, pikepdf.Stream) and b"endcmap" in tu.read_bytes():
                font.ToUnicode = pdf.make_stream(tu.read_bytes().replace(b"endcmap", entry + b"endcmap", 1))
            else:
                font.ToUnicode = pdf.make_stream(
                    b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n"
                    b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n" + entry + b"endcmap end end")
            return new
        except Exception:
            return None

    for pg in pdf.pages:
        fonts = pg.obj.get("/Resources", {}).get("/Font", {})
        if not any(str(f.get("/Subtype")) == "/Type0" for f in fonts.values()):
            continue
        if not any(isinstance(v, pikepdf.String) and b"\0\0" in bytes(v) for args, op in pikepdf.parse_content_stream(pg, "Tj TJ")
                   for v in (args[0] if str(op) == "TJ" else args)):
            continue
        ops, cur, saved, changed = list(pikepdf.parse_content_stream(pg)), None, [], False
        for n, (args, op) in enumerate(ops):
            o = str(op)
            if o == "q":
                saved.append(cur)
            elif o == "Q":
                cur = saved.pop() if saved else cur
            elif o == "Tf":
                cur = fonts.get(str(args[0]))
            elif o in ("Tj", "TJ") and cur is not None and str(cur.get("/Subtype")) == "/Type0":
                parts = list(args[0]) if o == "TJ" else [args[0]]
                if not any(isinstance(v, pikepdf.String) and b"\0\0" in bytes(v) for v in parts):
                    continue
                key = cur.objgen if cur.is_indirect else id(cur)
                if key not in copies:
                    copies[key] = copy_box(cur)
                if (new := copies[key]) is None:
                    continue

                def swap(v):
                    if not isinstance(v, pikepdf.String):
                        return v
                    b = bytes(v)
                    return pikepdf.String(b"".join(new.to_bytes(2, "big") if b[i:i + 2] == b"\0\0" else b[i:i + 2]
                                                   for i in range(0, len(b), 2)))
                parts = [swap(v) for v in parts]
                ops[n] = ([Array(parts)] if o == "TJ" else parts, op)
                changed = True
        if changed:
            pg.Contents = pdf.make_stream(pikepdf.unparse_content_stream(ops))
    return sum(v is not None for v in copies.values())


def _code_names(font):
    """code -> glyph name for a simple font: Differences over the base encoding, else the
    embedded program's own encoding (Type 1 built-in encoding, TrueType cmap)."""
    import io
    from fontTools.encodings.StandardEncoding import StandardEncoding
    names = {}
    fd = font.get("/FontDescriptor", {})
    try:
        if "/FontFile" in fd:  # Type 1 program: built-in encoding in the cleartext header
            ff = fd.FontFile
            head = bytes(ff.read_bytes())[: int(ff.get("/Length1", 0)) or None]
            for c, n in re.findall(rb"dup\s+(\d+)\s*/([^\s/\[\]{}()<>]+)\s+put", head):
                if n != b".notdef":
                    names[int(c)] = n.decode("latin-1")
        elif "/FontFile2" in fd:  # TrueType program: (3,0) / (1,0) cmap
            from fontTools.ttLib import TTFont
            tt = TTFont(io.BytesIO(bytes(fd.FontFile2.read_bytes())))
            for sub in tt["cmap"].tables:
                if (sub.platformID, sub.platEncID) in ((3, 0), (1, 0)):
                    for c, g in sub.cmap.items():
                        names.setdefault(c & 0xFF, g)
    except Exception:
        pass
    enc = font.get("/Encoding")
    base = enc.get("/BaseEncoding") if isinstance(enc, pikepdf.Dictionary) else enc
    if base == Name.StandardEncoding or (base is None and not names and str(font.get("/Subtype")) == "/Type1"):
        names.update({c: n for c, n in enumerate(StandardEncoding) if n != ".notdef"})
    if isinstance(enc, pikepdf.Dictionary) and isinstance(enc.get("/Differences"), Array):
        code = 0
        for v in enc.Differences:
            if isinstance(v, int):
                code = int(v)
            else:
                names[code] = str(v).lstrip("/")
                code += 1
    return names


TEX_NAMES = {"prime": "\u2032", "negationslash": "\u0338", "turnstileleft": "\u22a2", "circledot": "\u2299",
             "circleplus": "\u2295", "circlemultiply": "\u2297", "openbullet": "\u25e6", "angbracketleft": "\u27e8",
             "angbracketright": "\u27e9", "bardbl": "\u2016", "ff": "ff", "ffi": "ffi", "ffl": "ffl", "dotlessj": "\u0237",
             # the names Wingdings 2 gives its boxes and marks
             "xmark": "\u2717", "check": "\u2713", "boxxmark": "\u2612", "boxcheck": "\u2611", "boxx": "\u2612", "boxxbld": "\u2612",
             **{f"box{i}": "\u2610" for i in range(1, 8)}, **{f"boxbutton{i}": "\u2610" for i in range(1, 4)},
             **{f"square{i}": "\u25aa" for i in range(1, 8)}, **{f"circle{i}": "\u2022" for i in range(1, 8)},
             **{f"ring{i}": "\u25cb" for i in range(1, 8)}}


# what the common codes of the Wingdings font draw; its glyph names often do not say
WINGDINGS = {0x46: "\u261e", 0x6C: "\u25cf", 0x6E: "\u25a0", 0x6F: "\u2610", 0x71: "\u2751", 0x72: "\u2752", 0x75: "\u25c6",
             0x76: "\u2756", 0x9F: "\u2022", 0xA1: "\u25cb", 0xA7: "\u25aa", 0xA8: "\u2610", 0xD8: "\u27a2", 0xDF: "\u2190",
             0xE0: "\u2192", 0xFB: "\u2717", 0xFC: "\u2714", 0xFD: "\u2612", 0xFE: "\u2611"}


WINGDINGS2 = {0x4F: "\u2717", 0x50: "\u2713", 0x51: "\u2612", 0x52: "\u2611", 0x53: "\u2612", 0x54: "\u2612", 0xA3: "\u2610"}


def name_symbols(pdf) -> int:
    """Word processors embed Wingdings with a table that gives each mark a private code (U+F0xx), which a screen
    reader passes over or calls unknown. The box, check or bullet it draws is said instead. Returns fonts changed."""
    from .fonts import _parse_tounicode_cmap
    n = 0
    for font in pdf.objects:
        if not (isinstance(font, pikepdf.Dictionary) and font.get("/Type") == "/Font" and isinstance(font.get("/ToUnicode"), pikepdf.Stream)):
            continue
        name = re.fullmatch(r"wingdings ?(2?)(-?regular)?", _base(font).lower())
        if not name:
            continue
        marks, wide = WINGDINGS2 if name[1] else WINGDINGS, font.get("/Subtype") == "/Type0"
        data = font.ToUnicode.read_bytes()
        try:
            have = _parse_tounicode_cmap(data)
        except Exception:  # noqa: BLE001 - a table that cannot be read stays as it is
            continue
        code = lambda u: u if isinstance(u, int) else ord(u) if u and len(u) == 1 else 0  # noqa: E731
        say = {c: marks[code(u) - 0xF000] for c, u in have.items() if code(u) - 0xF000 in marks}
        if not say or b"endcmap" not in data or len(say) > 100:
            continue
        k = data.rindex(b"endcmap")
        block = f"{len(say)} beginbfchar\n" + "".join(f"<{c:0{4 if wide else 2}X}> <{ord(u):04X}>\n" for c, u in sorted(say.items())) + "endbfchar\n"
        font.ToUnicode = pdf.make_stream(data[:k] + block.encode() + data[k:])  # later entries win
        n += 1
    return n


def _symbol(font, code):
    return WINGDINGS.get(code) if re.fullmatch(r"wingdings(-?regular)?", _base(font).lower()) else None


def _base(font):
    return str(font.get("/BaseFont", "")).lstrip("/").split("+")[-1]


def unresolved_codes(pdf):
    """BaseFont (subset prefix dropped) -> codes with a glyph but no Unicode value, simple fonts."""
    from fontTools.agl import toUnicode
    from .fonts import _parse_tounicode_cmap
    out = {}
    for font in pdf.objects:
        if not (isinstance(font, pikepdf.Dictionary) and font.get("/Type") == "/Font"
                and font.get("/Subtype") in ("/Type1", "/TrueType", "/MMType1")):
            continue
        have = {}
        if isinstance(font.get("/ToUnicode"), pikepdf.Stream):
            try:
                have = _parse_tounicode_cmap(font.ToUnicode.read_bytes())
            except Exception:
                pass
        miss = {c for c, n in _code_names(font).items()
                if c not in have and not toUnicode(n) and n not in TEX_NAMES and not _symbol(font, c)}
        if miss:
            out.setdefault(_base(font), set()).update(miss)
    return out


def infer_codes(fpages, pages, unresolved):
    """Fill unmapped glyphs (typically ligatures such as "ti", "fi") from the model's reading of
    the page: a page word in that font shows the code as a stray character; the model's word
    that matches around it supplies the missing letters. Returns {(base, code): text}."""
    votes = {}
    for fp, els in zip(fpages, pages):
        model = " ".join(text_of(e) for e in els if isinstance(e, dict))
        model_words = set(re.findall(r"[^\W_]+(?:['’-][^\W_]+)*", model))
        for spfont, word in fp.spans():
            if True:
                if True:
                    base = (spfont or "").split("+")[-1]
                    codes = unresolved.get(base)
                    if not codes:
                        continue
                    for tok in word.split():
                        for code in codes:
                            ch = chr(code)
                            if ch not in tok or tok.count(ch) > 2:
                                continue
                            if sum(x.isalnum() for x in tok.replace(ch, "")) < 2:
                                continue  # alone, any short word would seem to match it
                            pat = re.compile("^" + "(\\w{1,3})".join(re.escape(x) for x in tok.split(ch)) + "$")
                            for w in model_words:
                                m = pat.match(w)
                                if m and len(set(m.groups())) == 1:
                                    votes.setdefault((base, code), {}).setdefault(m.group(1), 0)
                                    votes[(base, code)][m.group(1)] += 1
    return {k: max(v, key=v.get) for k, v in votes.items()}


def _unnamed(font, codes) -> set:
    """The drawn codes of a composite font that its own table does not name, or names "unknown"."""
    from .fonts import _parse_tounicode_cmap
    have = _parse_tounicode_cmap(font.ToUnicode.read_bytes()) if isinstance(font.get("/ToUnicode"), pikepdf.Stream) else {}
    return {c for c in codes if have.get(c, 0xFFFD) in (0, 0xFFFD, 0xFFFE, 0xFEFF)}


def infer_joined(pdf, fpages, pages):
    """Letters joined in one glyph ("ti", "tt") that a composite font calls unknown, from the model's reading
    of the words they stand in. The unknown characters of a page stand in the order they are drawn, so the
    n-th one in the text is the n-th code. Returns {(font name without its subset mark, code): letters}."""
    unnamed = {f.objgen: _unnamed(f, codes) for f, codes in _used_cids(pdf)}
    if not any(unnamed.values()):
        return {}
    votes = {}
    for pg, fp, els in zip(pdf.pages, fpages, pages):
        drawn = {}  # font name -> its unnamed codes as drawn
        for font, codes in _shown_cids(pg):
            drawn.setdefault(_base(font), []).extend(c for c in codes if c in unnamed.get(font.objgen, ()))
        drawn = {b: iter(c) for b, c in drawn.items() if c and len(c) == sum(
            ch in "\x00\ufffd" and (fn or "").split("+")[-1] == b for ch, _, fn, *_ in fp.chars())}
        if not drawn:
            continue
        said = set(re.findall(r"[^\W_]+", " ".join(text_of(e) for e in els if isinstance(e, dict))))
        word = []  # letters, and (font name, code) for the unnamed
        for ch, _, fn, *_ in [*fp.chars(), (" ", None, "", 0, True)]:
            base = (fn or "").split("+")[-1]
            if ch in "\x00\ufffd":
                word.append((base, next(drawn[base])) if base in drawn else None)
                continue
            if ch.isalnum():
                word.append(ch)
                continue
            gaps = {x for x in word if not isinstance(x, str)}
            if gaps and None not in gaps and sum(isinstance(x, str) for x in word) >= 2:
                group = {g: f"g{i}" for i, g in enumerate(gaps)}
                seen, pat = set(), ""
                for x in word:
                    pat += re.escape(x) if isinstance(x, str) else f"(?P={group[x]})" if x in seen else f"(?P<{group[x]}>[^\\W\\d_]{{1,3}})"
                    seen.add(x)
                for m in filter(None, (re.fullmatch(pat, w) for w in said)):
                    for g, i in group.items():
                        v = votes.setdefault(g, {})
                        v[m[i]] = v.get(m[i], 0) + 1
            word = []
    return {g: max(v, key=v.get) for g, v in votes.items()}


def complete_tounicode(pdf, hints=None):
    """PDF/UA 7.21.7: every used code needs a Unicode value. For simple fonts, add the codes the
    existing ToUnicode lacks, from glyph names via the Adobe Glyph List. Returns fonts changed."""
    from fontTools.agl import toUnicode
    from .fonts import _parse_tounicode_cmap
    changed = 0
    for font in pdf.objects:
        if not (isinstance(font, pikepdf.Dictionary) and font.get("/Type") == "/Font"
                and font.get("/Subtype") in ("/Type1", "/TrueType", "/MMType1")):
            continue
        have = {}
        if isinstance(font.get("/ToUnicode"), pikepdf.Stream):
            try:
                have = _parse_tounicode_cmap(font.ToUnicode.read_bytes())
            except Exception:
                have = {}
        add = {}
        for code, name in _code_names(font).items():
            if code in have or not (0 <= code <= 255):
                continue
            u = _symbol(font, code) or toUnicode(name) or TEX_NAMES.get(name) or (hints or {}).get((_base(font), code))
            if u:
                add[code] = u
        if not add:
            continue
        def hexu(u):
            out = ""
            for ch in u:
                o = ord(ch)
                out += f"{o:04X}" if o < 0x10000 else f"{0xD800 + ((o - 0x10000) >> 10):04X}{0xDC00 + ((o - 0x10000) & 0x3FF):04X}"
            return out
        items = sorted(add.items())
        block = "".join(f"{len(items[i:i + 100])} beginbfchar\n" + "".join(f"<{c:02X}> <{hexu(u)}>\n" for c, u in items[i:i + 100])
                        + "endbfchar\n" for i in range(0, len(items), 100))
        old = font.get("/ToUnicode")
        if isinstance(old, pikepdf.Stream) and b"endcmap" in old.read_bytes():
            data = old.read_bytes()
            k = data.rindex(b"endcmap")
            font.ToUnicode = pdf.make_stream(data[:k] + block.encode() + data[k:])  # existing entries untouched
            changed += 1
            continue
        cmap = ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
                "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
                "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
                "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n" + block +
                "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n")
        font.ToUnicode = pdf.make_stream(cmap.encode())
        changed += 1
    return changed


def _shown_cids(page, seen=None):
    """(Type0 font, two-byte codes) of each string shown in an Identity-encoded font, in drawing order, graphics
    included. seen: drawings to pass over, for a caller that wants each once."""
    def walk(owner, res, inside):
        if res is None or owner.objgen in inside or seen is not None and owner.objgen in seen:
            return
        if seen is not None:
            seen.add(owner.objgen)
        fonts, forms = res.get("/Font") or {}, res.get("/XObject") or {}
        cur = None
        try:
            ops = pikepdf.parse_content_stream(owner, "Tf Tj TJ ' \" Do")
        except Exception:
            return
        for operands, op in ops:
            o = str(op)
            if o == "Tf" and operands:
                f = fonts.get(str(operands[0]))
                cur = f if isinstance(f, pikepdf.Dictionary) and f.get("/Subtype") == "/Type0" \
                    and str(f.get("/Encoding")) == "/Identity-H" else None
            elif cur is not None and o in ("Tj", "TJ", "'", '"'):
                for v in operands[0] if o == "TJ" else operands[-1:]:
                    if isinstance(v, pikepdf.String):
                        b = bytes(v)
                        yield cur, [b[i] << 8 | b[i + 1] for i in range(0, len(b) - 1, 2)]
            elif o == "Do" and operands:
                x = forms.get(str(operands[0]))
                if isinstance(x, pikepdf.Stream) and x.get("/Subtype") == "/Form":
                    yield from walk(x, x.get("/Resources") or res, inside | {owner.objgen})
    yield from walk(page.obj, page.obj.get("/Resources"), frozenset())


def _used_cids(pdf):
    """Two-byte codes each Identity-encoded Type0 font actually draws, across pages and forms."""
    used, seen = {}, set()
    for page in pdf.pages:
        for font, codes in _shown_cids(page, seen):
            used.setdefault(font.objgen, (font, set()))[1].update(codes)
    return used.values()


def complete_tounicode_cid(pdf, joined=None):
    """PDF/UA 7.21.7 for Identity-H Type0 fonts: every drawn code gets a Unicode value, from the
    embedded font's own cmap or glyph name; a code whose glyph the font lacks draws nothing and
    gets a zero-width space. Existing entries are kept, unless they say "unknown" and `joined`
    (see infer_joined) knows better. Returns fonts changed."""
    import io
    from fontTools.agl import toUnicode
    from fontTools.ttLib import TTFont
    from .fonts import _parse_tounicode_cmap
    changed = 0
    for font, codes in _used_cids(pdf):
        have = {}
        if isinstance(font.get("/ToUnicode"), pikepdf.Stream):
            try:
                have = _parse_tounicode_cmap(font.ToUnicode.read_bytes())
            except Exception:
                have = {}
        bad = {c for c, u in have.items() if (u if isinstance(u, int) else (ord(u[0]) if u else 0)) in (0, 0xFEFF, 0xFFFE)}
        known = {c: t for c in _unnamed(font, codes) if (t := (joined or {}).get((_base(font), c)))}
        missing = {c for c in codes if c not in have or c in bad or c in known}
        if not missing:
            continue
        names, rev = None, {}
        try:
            d = font.DescendantFonts[0]
            ff = d.FontDescriptor.get("/FontFile2")
            if ff is not None and str(d.get("/CIDToGIDMap", "/Identity")) == "/Identity":
                tt = TTFont(io.BytesIO(ff.read_bytes()))
                names = tt.getGlyphOrder()
                rev = {g: chr(u) for u, g in (tt.getBestCmap() or {}).items()}
        except Exception:
            names = None
        add = {}
        for c in sorted(missing):
            if c in known:
                add[c] = known[c]
                continue
            if names is not None and c >= len(names):
                add[c] = "\u200b"  # no such glyph: nothing is drawn
                continue
            g = names[c] if names is not None else None
            u = rev.get(g) or (toUnicode(g) if g else "") or ""
            add[c] = u if u and ord(u[0]) not in (0, 0xFEFF, 0xFFFE) else "\u200b"
        def hexu(u):
            out = ""
            for ch in u:
                o = ord(ch)
                out += f"{o:04X}" if o < 0x10000 else f"{0xD800 + ((o - 0x10000) >> 10):04X}{0xDC00 + ((o - 0x10000) & 0x3FF):04X}"
            return out
        items = sorted(add.items())
        block = "".join(f"{len(items[i:i + 100])} beginbfchar\n" + "".join(f"<{c:04X}> <{hexu(u)}>\n" for c, u in items[i:i + 100])
                        + "endbfchar\n" for i in range(0, len(items), 100))
        old = font.get("/ToUnicode")
        if isinstance(old, pikepdf.Stream) and b"endcmap" in old.read_bytes():
            data = old.read_bytes()
            k = data.rindex(b"endcmap")
            font.ToUnicode = pdf.make_stream(data[:k] + block.encode() + data[k:])  # later entries win
        else:
            font.ToUnicode = pdf.make_stream((
                "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
                "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
                "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
                "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n" + block +
                "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n").encode())
        changed += 1
    return changed


class _Labels(dict):
    """annotation -> label text; .rects: annotation -> its box in page space; .seen: form fields
    whose label was read by the model"""
    def __init__(self):
        super().__init__()
        self.rects = {}
        self.seen = set()
        self.which = {}


def annot_labels(pdf, fpages):
    """Text under each link, or the label left of / above each form field."""
    out = _Labels()
    for pno, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        fp = fpages[pno]
        for a in annots:
            if not isinstance(a, pikepdf.Dictionary) or not isinstance(a.get("/Rect"), Array) or len(a.Rect) != 4:
                continue
            x0, y0, x1, y1 = [float(v) for v in a.Rect]
            r = Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)) * fp.matrix
            out.rects[(pno, a.objgen)] = r
            if str(a.get("/Subtype")) == "/Widget":
                left = Rect(max(0, r.x0 - 220), r.y0 - 2, r.x0, r.y1 + 2)
                t = fp.textbox(left).strip() or fp.textbox(Rect(r.x0, r.y0 - 14, r.x1 + 120, r.y0)).strip()
                t = t.splitlines()[-1] if t else ""
            else:
                t = " ".join(fp.textbox(r).split())
                if not t and r.y1 - r.y0 < 9 and r.x1 - r.x0 < 12:  # a raised number at the end of its word
                    end = [w[4] for w in fp.words() if abs(w[2] - r.x1) < 2 and w[1] < r.y1 and w[3] > r.y0]
                    m = re.search(r"\d{1,3}$", end[0]) if len(end) == 1 else None
                    t = m[0] if m else ""
            out[(pno, a.objgen)] = t[:200]
    return out


def running(e, pages, i, page, band=0.12) -> bool:
    """A header, footer or number: it stands at the top or foot of page i (from 0), and its words
    (if it has any) are on another page too."""
    key = lambda x: re.sub(r"[\W\d_]+", " ", text_of(x).lower()).strip()  # noqa: E731
    r, h = rect_of(e, page), page.rect.height
    return (str(e.get("role", "")).lower() == "artifact" and r is not None and (r.y1 <= band * h or r.y0 >= (1 - band) * h)
            and (not key(e) or any(key(x) == key(e) for j, els in enumerate(pages) if j != i for x in els)))


def only_running_text(pages, i, page, band=0.12) -> bool:
    """Page i (from 0) is blank but for its running header, footer or number."""
    h = page.rect.height
    return (bool(pages[i]) and all(running(e, pages, i, page, band) for e in pages[i])
            and page.drawn(Rect(0, band * h, page.rect.width, (1 - band) * h)) < 0.0005)


def silenced(pages, rects, band=0.12):
    """For each page, what the model called a header, footer or decoration though it stands like body
    text: neither in a margin nor repeated on another page."""
    key = lambda e: re.sub(r"[\W\d_]+", " ", text_of(e).lower()).strip()  # noqa: E731
    is_art = lambda e: str(e.get("role", "")).lower() == "artifact"  # noqa: E731
    on = {}
    for i, els in enumerate(pages):
        for e in els:
            if is_art(e):
                on.setdefault(key(e), set()).add(i)
    # a boxed header is worded a little differently on each page (a row left out, another order) and
    # read as a table on the first: it is the same when most of its pairs of words stand together elsewhere
    pairs = lambda t: set(zip(w := re.findall(r"[^\W\d_]+", t.lower()), w[1:]))  # noqa: E731
    said = [set().union(*(pairs(text_of(e)) for e in els)) for els in pages]
    # (a statement alone on its page may say what a paragraph of another page says; that makes it no header)
    unsaid = [set().union(*(pairs(text_of(e)) for e in els if e.get("role") != "P")) for els in pages]

    def elsewhere(e, i):
        p = pairs(text_of(e))
        others = unsaid if all(map(is_art, pages[i])) else said
        return len(p) >= 4 and any(len(p & q) >= 0.6 * len(p) for j, q in enumerate(others) if j != i)

    def margin(e, i):
        r, h, w = rect_of(e, rects[i]), rects[i].rect.height, rects[i].rect.width
        return r is not None and (r.y1 <= band * h or r.y0 >= (1 - band) * h  # or a strip up the side
                                  or r.height > 3 * r.width and (r.x1 <= band * w or r.x0 >= (1 - band) * w))
    return [[e for e in els if is_art(e) and len(on[key(e)]) < 2 and not margin(e, i) and not elsewhere(e, i)]
            for i, els in enumerate(pages)]


def read_silenced(rdoc, pages, min_words=15) -> int:
    """Decoration that hidden_body_text would hold the file back for is read instead when the page's own
    text has its words. When the page has none of them and a picture stands there, they are what the model
    says of the picture (a seal), so they become its description. Returns how many."""
    letters = lambda t: re.sub(r"[\W_]", "", str(t)).lower()  # noqa: E731
    n = 0
    for page, els, odd in zip(rdoc, pages, silenced(pages, list(rdoc))):
        alone = all(str(e.get("role", "")).lower() == "artifact" for e in els)  # else the page says nothing
        if not alone and sum(len(text_of(e).split()) for e in odd) < min_words:
            continue
        have = letters(page.text())
        for e in odd:
            bits, r = _pieces(letters(text_of(e))), rect_of(e, page)
            printed = sum(b in have for b in bits) / len(bits)
            if printed >= 0.6 and len(text_of(e).split()) >= 2:
                e["role"] = "P"
            elif (len(text_of(e).split()) >= 4 and printed < 0.25 and r is not None and not needs_text_layer(page) and page.drawn(r) >= 0.02
                  and not any(r.x0 < (w[0] + w[2]) / 2 < r.x1 and r.y0 < (w[1] + w[3]) / 2 < r.y1 for w in page.words())):
                e.update(role="Figure", alt=" ".join(text_of(e).split()))
            else:
                continue
            e.pop("kind", None)
            n += 1
    return n


def hidden_body_text(pages, rects, band=0.12, min_words=15):
    """Pages (from 1) where text the model called a header, footer or decoration looks like body text
    (see silenced), or is most of the page.
    Such text is hidden from screen readers, so a person should confirm it. Returns those pages, and
    the shorter pieces (page, text) that are too common to stop for but worth listing."""
    def cells(e):
        return " ".join(str(c.get("text", "") if isinstance(c, dict) else c) for row in e.get("rows") or [] if isinstance(row, list) for c in row)
    out, short = [], []
    for i, (els, odd) in enumerate(zip(pages, silenced(pages, rects, band))):
        count = lambda es: sum(len(text_of(e).split()) for e in es)  # noqa: E731
        arts = [e for e in els if str(e.get("role", "")).lower() == "artifact"]
        art = count(e for e in arts if not running(e, pages, i, rects[i], band))
        body = count(els) - count(arts) + sum(len(cells(e).split()) for e in els if str(e.get("role", "")).lower() != "artifact")
        if count(odd) >= min_words or (art >= min_words and art > body):
            out.append(i + 1)
        else:
            short += [(i + 1, " ".join(text_of(e).split())) for e in odd if len(text_of(e).split()) >= 4]
    return out, short


_TAG_LOCK = threading.Lock()


def run(pdf, runs, out, lang="auto"):
    """Tag one PDF from its saved page readings; returns the stats. One document at a time: this is
    pure Python work, so threads gain nothing, and build_tree keeps per-document counts on itself."""
    with _TAG_LOCK:
        return _run(argparse.Namespace(pdf=str(pdf), runs=str(runs), out=str(out), lang=lang))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("runs")
    ap.add_argument("out")
    ap.add_argument("--lang", default="auto")
    a = ap.parse_args(argv)
    print(json.dumps(run(a.pdf, a.runs, a.out, a.lang)))


def _run(a):
    stats = _run_once(a)
    lost, given = everyword.lost(a.out), 0
    if lost:  # what nobody reads gets a place of its own, and the file is tagged again
        first = Path(a.out).with_suffix(".~first.pdf")
        shutil.copyfile(a.out, first)
        again = _run_once(a, lost)
        left = everyword.lost(a.out)
        if sum(len(t.split()) for *_, t in left) < sum(len(t.split()) for *_, t in lost):
            stats, given, lost = again, len(lost), left
        else:
            shutil.copyfile(first, a.out)
        first.unlink()
    stats["lines_given_a_place"] = given
    stats["words_lost"] = [(p + 1, t) for p, _, t in lost]
    return stats


def _run_once(a, more=()):
    opened = []
    try:
        return _run_open(a, opened, more)
    finally:
        for d in opened:
            d.close()
        for suffix in (".~source.pdf", ".~stage1.pdf", ".~stage1.fonts.pdf"):
            Path(a.out).with_suffix(suffix).unlink(missing_ok=True)


def turn_upright(pdf, src) -> list:
    """Pages whose print lies on its side or upside down open the right way up: the page's rotation is
    set, its content stays as it is. Returns their numbers."""
    turned = []
    with pdfpage.open_pdf(src) as doc:
        for n, (page, pg) in enumerate(zip(doc, pdf.pages), 1):
            if page.turn:
                pg.obj.Rotate = page.rotation
                turned.append(n)
    return turned


def _run_open(a, opened, more=()):
    src = Path(a.pdf)
    rep = Path(a.out).with_suffix(".~source.pdf")
    with pikepdf.open(src) as raw:  # qpdf rebuilds a broken xref that MuPDF refuses
        unwrapped = unwrap_text_forms(raw)
        turned = turn_upright(raw, src)
        strays = sum(strayspace.drop(raw, pg) for pg in raw.pages)
        raw.save(rep)
    rdoc = pdfpage.open_pdf(rep)
    opened.append(rdoc)
    pages = load_pages(src, Path(a.runs), len(rdoc))
    headings_changed, proofed, tables_seen, boxes_marked = _told.headings_changed, _told.proofread, _told.tables_seen, _told.boxes_marked
    definition_lists(pages, rdoc)
    alts_wrong = []
    own_alts, alts_left = ownalt.keep(rep, pages, list(rdoc), ownalt.misfits(src, a.runs), alts_wrong)
    in_pictures = words_in_pictures(rdoc, pages)
    read_silenced(rdoc, pages)
    everyword.give_a_place(more, pages, list(rdoc))
    replaced = []
    tmp = Path(a.out).with_suffix(".~stage1.pdf")
    with pikepdf.open(rep) as wdoc:
        overlaid = set()
        partial = {}
        added = add_text_layers(wdoc, rdoc, pages, replaced, overlaid, partial)
        unwritten = _told.unwritten
        wdoc.save(tmp, compress_streams=True)
    rdoc.close()
    # PDF/UA 7.21.4.1: embed substitutes for unembedded fonts (old pipeline's fonts.py)
    from .fonts import embed_fonts, fit_cid_programs, look_alikes, not_embedded
    tmp2 = tmp.with_suffix(".fonts.pdf")
    fstats = embed_fonts(tmp, tmp2)
    tmp2.replace(tmp)
    fdoc_r = pdfpage.open_pdf(tmp)  # kept open: its pages read from it
    opened.append(fdoc_r)
    fdoc_pages_rects = list(fdoc_r)

    pdf = pikepdf.open(tmp)
    if "/StructTreeRoot" in pdf.Root:
        del pdf.Root.StructTreeRoot
    for x in list(pdf.objects):  # a drawing that several pages share keeps no marks of the old structure
        if isinstance(x, pikepdf.Stream) and x.get("/Subtype") == "/Form" and b"/MCID" in x.read_bytes():
            x.write(pikepdf.unparse_content_stream(strip_marked(pikepdf.parse_content_stream(x))))
            if "/StructParents" in x:
                del x.StructParents
    for pg in pdf.pages:  # links and fields are told apart by their object number, so each needs one
        an = pg.obj.get("/Annots")
        for k, x in enumerate(an if isinstance(an, Array) else []):
            if isinstance(x, pikepdf.Dictionary) and not x.is_indirect:
                an[k] = pdf.make_indirect(x)
    stats = {"text_tagged": 0, "text_artifact": 0, "text_orphan": 0, "xobj_artifact": 0, "graphics_unwrapped": unwrapped,
             "stray_spaces_dropped": strays}
    per_page = []
    pages_empty = []  # pages that show something but give a screen reader nothing
    blank = set()  # pages with nothing on them but their running header
    for pno, pg in enumerate(pdf.pages):
        pg.contents_coalesce()
        sink = []
        assign = Assigner(fdoc_pages_rects[pno], pages[pno])
        assign.links = []
        for an in pg.obj.get("/Annots") or []:
            if isinstance(an, pikepdf.Dictionary) and an.get("/Subtype") == "/Link" and len(an.get("/Rect", [])) == 4:
                x0, y0, x1, y1 = [float(v) for v in an.Rect]
                assign.links.append(Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)) * fdoc_pages_rects[pno].matrix)
        assign.scan = pno in added
        tag_page(pdf, pg, pages[pno], assign, pno, sink, stats, pno in overlaid)
        per_page.append(sink)
        els = pages[pno]
        if not sink and not any(e.get("role") == "Figure" and (e.get("alt") or e.get("text")) for e in els):
            fp = fdoc_pages_rects[pno]
            if only_running_text(pages, pno, fp):
                blank.add(pno + 1)
                continue
            # a page the model read as pure decoration (a cover's colour bands) is fine; one with text,
            # or with something on it the model said nothing about, is not
            said = " ".join(text_of(e) for e in els).split()
            if (len(fp.text().split()) >= 10 or len(said) >= 10
                    or any(str(e.get("role", "")).lower() != "artifact" for e in els)
                    or not els and fp.ink(Rect(0, 0, fp.rect.width, fp.rect.height)) > 0.005):
                pages_empty.append(pno + 1)
    stats["pages_empty"] = pages_empty
    stats["descriptions_kept"], stats["descriptions_left"], stats["descriptions_wrong"] = own_alts, alts_left, alts_wrong
    stats["letters_not_written"] = unwritten
    stats["pages_turned"] = turned
    hidden, stats["hidden_short_text"] = hidden_body_text(pages, fdoc_pages_rects)
    stats["pages_hidden_text"] = [p for p in hidden if p not in pages_empty and p not in blank]
    # pages that are a picture and nothing else (a scanned chart): their description is all that is read
    said = [[e for e in els if str(e.get("role", "")).lower() != "artifact"] for els in pages]
    stats["pages_only_pictures"] = [i + 1 for i, els in enumerate(said) if els and all(str(e.get("role")) == "Figure" for e in els)]
    stats["figures_undescribed"] = sum(str(e.get("role")) == "Figure" and len(str(e.get("alt") or e.get("text") or "").split()) < 3
                                       for els in said for e in els)
    from .docmeta import detect_lang, mark_passages, meta_title, pick_title
    title = pick_title(pages, text_of, meta_title(pdf), src.stem)
    lang = a.lang
    if lang in ("", "auto"):
        own = str(pdf.Root.get("/Lang", "") or "").strip()
        lang = own or detect_lang(" ".join(text_of(e) for els in pages for e in els))
    stats["lang"] = lang
    stats["headings_changed"] = headings_changed
    stats["proofread"] = proofed
    stats["words_in_pictures"] = in_pictures
    stats["tables_seen"] = tables_seen
    stats["boxes_marked"] = boxes_marked
    labels = annot_labels(pdf, fdoc_pages_rects)
    better_labels(pdf, fdoc_pages_rects, labels)
    name_fields(pdf, labels)
    mark_passages(pages, text_of, lang)
    build_tree(pdf, pages, per_page, title, lang, labels, fdoc_pages_rects)
    stats["bookmarks_added"] = _told.bookmarks
    stats["checkmarks_redrawn"] = redraw_dingbat_checks(pdf)
    stats["missing_glyph_boxes_named"] = name_missing_glyph_boxes(pdf)
    hints = infer_codes(fdoc_pages_rects, pages, unresolved_codes(pdf))
    joined = infer_joined(pdf, fdoc_pages_rects, pages)
    stats["tounicode_completed"] = complete_tounicode(pdf, hints) + complete_tounicode_cid(pdf, joined) + name_symbols(pdf)
    stats["glyphs_inferred"] = {f"{b}:{c}": t for (b, c), t in {**hints, **joined}.items()}
    fit_cid_programs(pdf, _used_cids(pdf))
    fix_font_dicts(pdf)
    stats["hidden_ocr_fonts_fixed"] = fix_hidden_ocr_fonts(pdf)
    stats["blanks_said"] = 0  # (after the fonts: their tables tell which code is an underscore)
    for pno, pg in enumerate(pdf.pages):
        if per_page[pno] and blanks.LEAST * "_" in re.sub(r"\s", "", fdoc_pages_rects[pno].text()):
            fields = [Rect(min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3])) * fdoc_pages_rects[pno].matrix
                      for x in pg.obj.get("/Annots") or [] if isinstance(x, pikepdf.Dictionary) and x.get("/Subtype") == "/Widget"
                      and len(x.get("/Rect", [])) == 4 for r in [[float(v) for v in x.Rect]]]
            stats["blanks_said"] += blanks.say(pdf, pg, lang, per_page[pno], fields)
    stats["attachment_names_added"] = fix_filespecs(pdf)
    # PDF/UA-1 (6.1) wants a PDF 1.x header: a PDF 2.0 input is written as 1.7
    pdf.save(a.out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
             force_version="1.7" if str(pdf.pdf_version) >= "2" else None)
    stats["tables_merged"] = getattr(_told, "tables_merged", [0])[0]
    stats["formula_pieces_placed"] = _told.formula_places[0]
    if getattr(_told, "formulas", [0])[0]:
        _formula_alts(a.out)
        stats["inline_formulas"] = _told.formulas[0]
    stats["empty_headings_dropped"] = drop_empty_headings(a.out)
    stats["words_not_heard"] = words_not_heard(a.out, pages, own={i: p for i, p in enumerate(fdoc_pages_rects) if i not in added and i not in overlaid})
    return {"out": a.out, "scan_pages_given_text": added, "ocr_layers_replaced": replaced, "pages_overlaid": sorted(overlaid), "pixel_text_given": partial, "fonts": {**{k: v for k, v in fstats.items() if isinstance(v, (int, bool))}, "not_embedded": not_embedded(fstats), "look_alikes": look_alikes(fstats)}, **stats}


if __name__ == "__main__":
    main()
