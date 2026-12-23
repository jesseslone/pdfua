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
import json
import re
import sys
import threading
from pathlib import Path

from . import pdfpage
from .bookmarks import add_bookmarks
from .pdfpage import Point, Rect
import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, String

from . import headings, post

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
def load_pages(pdf: Path, runs: Path, n: int, reviewed: bool = True):
    pages = []
    for i in range(n):
        f = runs / f"{pdf.stem}_p{i + 1}.json"
        els = []
        if f.exists():
            t, e = post.load(json.load(open(f))["content"])
            els = post.clean(t, e) if (t and e) else post.repair(None, e or [])
        pages.append([e for e in els if isinstance(e, dict)])
    post.one_title(pages)
    post.relevel(pages)
    post.same_kind_levels(pages)
    unhide_long_artifacts(pages)
    unhide_unrepeated_headers(pages)
    footnotes(pages)
    post.label_then_title(pages)  # after footnotes: a footnote between label and title is a Note by now
    load_pages.headings_changed = headings.apply(pdf, runs, pages) if reviewed else 0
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
                e.pop("kind", None)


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


def footnotes(pages):
    """Paragraphs that open with a footnote mark (*, †, ‡, §, ¶) become Note elements read at the
    end of their page, after the body text they annotate, instead of between body paragraphs."""
    for els in pages:
        notes = [e for e in els if str(e.get("role")) == "P" and FOOTMARK.match(text_of(e) or "")]
        if not notes or len(notes) == len([e for e in els if str(e.get("role")) == "P"]):
            continue  # a page of only marked paragraphs is a list of notes, leave it
        for e in notes:
            e["role"] = "Note"  # moved to the page's end when the tree is built, not here:
            # the model's order stays intact for word alignment


def rect_of(e, page):
    b = e.get("bbox")
    if not (isinstance(b, list) and len(b) == 4):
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


def missing_text_boxes(page, els, share=0.25, prev_text=()):
    """(box, text) for text elements whose words are almost all absent from the page's text
    layer: they are drawn as pixels, so they get invisible text in their box."""
    have = set(_norm_words(" ".join(w[4] for w in page.words())))
    if not have:
        return []
    out = []
    for e in els:
        role = str(e.get("role") or "")
        if role.lower() in ("figure", "table", "formula", "artifact"):
            continue
        r = rect_of(e, page)
        t = text_of(e)
        ws = _norm_words(t)
        if r is None or r.is_empty or len(ws) < 4:
            continue
        if sum(w in have for w in ws) / len(ws) >= share:
            continue
        # text-layer words already in the box (a garbled OCR layer) would be read twice
        inside = sum(len(w[4]) for w in page.words()
                     if r.contains_point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))
        if inside >= 0.3 * len(t.replace(" ", "")):
            continue
        # the model sometimes repeats text from the page before (its context); and text that
        # is only pixels still leaves ink in its box
        if prev_text and sum(w in prev_text for w in ws) >= 0.8 * len(ws):
            continue
        if page.ink(r) < 0.02:
            continue
        out.append((r, t))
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
            return max(set(cx), key=cx.count) if cx else None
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
            body = max(set(fonts[1:]), key=fonts[1:].count)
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
            prev = set(_norm_words(" ".join(text_of(e) for e in pages[pno - 1]))) if pno else set()
            boxes = missing_text_boxes(page, els, prev_text=prev) if els and writer is not None else []
            if boxes:
                writer.write(pg, page, boxes)
                if partial is not None:
                    partial[pno] = len(boxes)
            continue
        added.append(pno)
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
        for e, r in zip(els, rects):
            if r is None or r.is_empty:
                continue
            if e.get("role") == "Table" and isinstance(e.get("rows"), list) and e["rows"]:
                rows = e["rows"]
                h = r.height / len(rows)
                for i, row in enumerate(rows):
                    row = row if isinstance(row, list) else [row]
                    w = r.width / max(1, len(row))
                    for j, cell in enumerate(row):
                        if str(cell).strip():
                            boxes.append((Rect(r.x0 + j * w, r.y0 + i * h, r.x0 + (j + 1) * w, r.y0 + (i + 1) * h), str(cell)))
            elif str(e.get("role")).lower() != "figure":
                t = text_of(e)
                if t.strip():
                    boxes.append((r, t))
        writer.write(pg, page, boxes)
    if writer is not None:
        writer.finish()
    return added


# ---------------------------------------------------------------- step 2: content-stream walk
def mul(a, b):
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def strip_marked(ops):
    return [(o, op) for o, op in ops if str(op) not in ("BDC", "BMC", "EMC", "MP", "DP")]


_W = re.compile(r"[a-z0-9]+")


def _norm(w):
    return "".join(_W.findall(w.lower()))


class Assigner:
    """Maps a point in PDF user space to an element index (or artifact / orphan).

    Snap step: the page's own words (native text layer, or the invisible layer we wrote) are
    aligned to the model's element texts by token sequence (difflib), so every word knows
    its element even when the model gave no box. A text-showing operator then belongs to
    the element of the word under its start point."""

    def __init__(self, page, els):
        import difflib
        self.tm = page.matrix
        # the model's figure boxes (page space): an image drawn inside one is that Figure's content
        self.figures = [(i, rect_of(e, page)) for i, e in enumerate(els)
                        if str(e.get("role")) == "Figure" and rect_of(e, page) is not None]
        words = [w for w in page.words() if _norm(w[4])]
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
        # A word hyphenated across lines ("mis-" / "sion") is one word to the model: align it joined
        tails = {}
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
            for blk in sm.get_matching_blocks():
                if blk.size < 2 and self.matched:  # later passes: ignore single-word coincidences
                    continue
                if blk.size < 6 and boxes and sum(misplaced(wi[blk.a + k], owner[ti[blk.b + k]])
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
        for k, w in enumerate(words):
            if lab[k] is not None or ws[k] == "\x00":
                continue
            hits = [j for j in range(len(seq)) if not used[j] and seq[j] == ws[k]
                    and owner[j] in boxes and inside(k, owner[j])]
            if len({owner[j] for j in hits}) == 1:
                j = hits[0]
                lab[k], tok[k], used[j] = owner[j], j, True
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
        self.words = [(Rect(*w[:4]), l, t) for w, l, t in zip(words, lab, tok)]
        self.last_tok = None
        # where a drop cap is read: just before the word it begins (page space)
        self.read_at = {k: (words[j][0] - 1, words[j][1] + 0.75 * (words[j][3] - words[j][1])) for k, j in caps.items()}  # ~baseline
        self.last_at = None
        self.art = {i for i, e in enumerate(els) if str(e.get("role")).lower() == "artifact"}
        self.tables = {i for i, e in enumerate(els) if str(e.get("role")) == "Table"}
        self.nwords = len(words)

    def __call__(self, x, y):
        p = Point(x, y) * self.tm
        # probe inside the letters, not on the baseline: loose word boxes of the next line start
        # right at this line's baseline and would tie with it
        size = getattr(self, "size", 0) or 0
        if size:
            p = Point(p.x, p.y - 0.3 * size)
        best = None
        for wk, (r, l, t) in enumerate(self.words):
            if l is None:
                continue
            dx = 0 if r.x0 - 1 <= p.x <= r.x1 else min(abs(p.x - r.x0), abs(p.x - r.x1))
            dy = 0 if r.y0 - 1 <= p.y <= r.y1 + 1 else min(abs(p.y - r.y0), abs(p.y - r.y1))
            size = getattr(self, "size", 0) or 0
            # tie-break among boxes at the point: the one whose height fits the font size drawing here
            d = dx + 3 * dy + (0.01 * abs(r.height - 1.15 * size) if size else 0.001 * r.height)
            if best is None or d < best[0]:
                best = (d, l, t, wk)
        self.last_tok = best[2] if best else None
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


def _split_tj(arr, fs, tc, tw, th, width, gap_em=0.6):
    """Split a TJ array at kerning gaps wider than gap_em. Returns [(x offset in text space,
    sub-array)]; each sub-array after the first starts at its own offset, so drawing the pieces
    one after another (each a TJ continuing from the last) renders exactly as the original."""
    parts, cur, x, start = [], [], 0.0, 0.0
    for v in arr:
        if isinstance(v, pikepdf.String):
            if not cur:
                start = x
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
            stack.append(ctm)
        elif o == "Q":
            ctm = stack.pop() if stack else ctm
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
            x, y = apply(m, 0, 0)
            assign.size = abs(fsize * (m[3] if m[3] else m[1]))  # rendered size: picks a drop cap's box
            kind, idx = assign(x, y)
            if kind == "el" and (fwidths or cwidths) and o in ("TJ", "Tj"):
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
                        px, py = apply(mul((1, 0, 0, 1, f * wd, 0), m), 0, 0)
                        k3, i3 = assign(px, py)
                        if k3 == "el":
                            votes.setdefault(i3, []).append((px, py))
                    if votes:
                        win = max(votes, key=lambda i: len(votes[i]))
                        if win != idx and len(votes[win]) >= 3:
                            idx = win
                        assign(*(votes[idx][0] if idx in votes else (x, y)))  # leave last_tok/last_at for the winner
            if o == "TJ" and kind == "el" and idx in getattr(assign, "tables", ()) and fwidths is not None:
                # one TJ drawing a whole table row ("1957" gap "79,990" gap ...): split it at the
                # wide gaps so each cell's text is its own piece. Same advances, same rendering.
                parts = _split_tj(operands[0], fsize, tc, tw, th, fwidths)
                if len(parts) > 1:
                    for dx, arr, wd in parts:
                        px, py = apply(mul((1, 0, 0, 1, dx, 0), m), 0, 0)
                        cx, _ = apply(mul((1, 0, 0, 1, dx + wd / 2, 0), m), 0, 0)
                        k2, i2 = assign(px, py)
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
                        mcid_sink.append((i2, mcid, fp2.x, fp2.y))
                        last_el = i2
                        mcid += 1
                        stats["text_tagged"] += 1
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
                out.append(([Name("/Span"), Dictionary(MCID=mcid)], Operator("BDC")))
                out.append((operands, op))
                out.append(([], Operator("EMC")))
                at = getattr(assign, "last_at", None)
                tk = getattr(assign, "last_tok", None)
                mcid_sink.append((idx, mcid, at[0] if at else fp.x, at[1] if at else fp.y, tk,
                                  assign.cell_of.get(round(tk)) if tk is not None else None,
                                  math_font, len(raw.strip()), numeric))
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
                mark = raw.strip()  # a lone symbol (a map's markers, a chart's points) is drawing, not text
                stats["text_artifact" if fwidths is not None and len(mark) == 1 and not mark.isalnum() else "text_orphan"] += 1
            continue
        if o in ("Do", "INLINE IMAGE", "BI"):
            fig = _figure_for(assign, ctm, pg, operands, o)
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
    for it in ms:
        _, m, x, y = it[:4]
        if model_cells and len(it) > 5 and it[5] is not None:
            r, c = it[5]
            c = min(c, nc - 1)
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


def _link_words(host, pno, a, annot_text, mcid_xy):
    """The host's marked-content pieces that start inside the link's box (page space)."""
    rects = getattr(annot_text, "rects", {})
    r = rects.get((pno, a.objgen))
    xy = (mcid_xy or {}).get(pno, {})
    if r is None or not xy or not isinstance(host.get("/K"), Array):
        return []
    out = []
    for k in host.K:
        if isinstance(k, int) or getattr(k, "_type_code", None) == pikepdf.ObjectType.integer:
            p = xy.get(int(k))
            if p and r.x0 - 2 <= p[0] <= r.x1 + 1 and r.y0 - 2 <= p[1] <= r.y1 + 2:
                out.append(k)
    return out


def tag_annotations(pdf, doc_el, page_targets, annot_text, key, nums, mcid_xy=None, ptree=None):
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
        for a in annots:
            if not isinstance(a, pikepdf.Dictionary):
                continue
            sub = str(a.get("/Subtype", ""))
            if sub in SKIP_ANNOTS or int(a.get("/F", 0)) & 2:  # hidden
                continue
            label = annot_text.get((pno, a.objgen), "")
            low = re.sub(r"\s+", " ", label).lower().strip()
            host = None
            if sub == "/Link" and mcid_xy:
                # by position first: the element whose words lie inside the link's box
                best = max(((len(_link_words(t, pno, a, annot_text, mcid_xy)), t) for t, _ in targets),
                           key=lambda x: x[0], default=(0, None))
                host = best[1] if best[0] else None
            if host is None:
                host = next((t for t, txt in targets if low and low in txt), None)
            if host is None:
                host = targets[-1][0] if targets else doc_el
            if sub == "/Link":
                role = "Link"
                if "/Contents" not in a:
                    uri = a.get("/A", {}).get("/URI") if isinstance(a.get("/A"), pikepdf.Dictionary) else None
                    a.Contents = String(label or (str(uri) if uri is not None else "Link"))
            elif sub == "/Widget":
                role = "Form"
                field = a if "/T" in a or "/Parent" not in a else a.Parent
                if "/TU" not in field:
                    field.TU = String(label or str(field.get("/T", "Form field")))
            else:
                role = "Annot"
                if "/Contents" not in a:
                    a.Contents = String(label or sub.strip("/"))
            el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + role), P=host, Pg=pg.obj,
                                              K=Array([Dictionary(Type=Name.OBJR, Obj=a, Pg=pg.obj)])))
            words = _link_words(host, pno, a, annot_text, mcid_xy) if role == "Link" and ptree else []
            if words:
                # the link's own words move into it, in place: "see [the guide] for details"
                kids = list(host.K)
                at = min(kids.index(m) for m in words)
                for m in words:
                    kids.remove(m)
                    ptree[pno][int(m)] = el
                el.K = Array(words + [Dictionary(Type=Name.OBJR, Obj=a, Pg=pg.obj)])
                kids.insert(at, el)
                host.K = Array(kids)
            else:
                host.K.append(el)
            a.StructParent = key
            nums.append(key)
            nums.append(el)
            key += 1
    return key


def _columns(items, gap=40.0):
    """An element whose text runs down one column and continues in the next (a paragraph
    across a column break): split its pieces into side-by-side columns, left to right, but only
    when the model's reading confirms that order (median matched position rises column to
    column and each column's positions lie before the next one's). Else None."""
    if len(items) < 4 or any(len(t) < 4 for t in items):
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
    if len(groups) < 2:
        return None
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


def reading_order(items, tol=3.0):
    """MCIDs of one element in reading order: lines top to bottom, left to right in a line.
    items: (mcid, x, y) with y down. Content-stream order is kept when positions are missing."""
    if not items or len(items[0]) < 3:
        return [it[0] for it in items]
    cols = _columns(items)
    if cols:
        return [m for c in cols for m in reading_order([it[:3] for it in c], tol)]
    rows, out = [], []
    for it in sorted(items, key=lambda t: t[2]):
        if rows and abs(it[2] - rows[-1][-1][2]) <= tol:
            rows[-1].append(it)
        else:
            rows.append([it])

    for r in rows:
        out += [t[0] for t in sorted(r, key=lambda t: t[1])]
    return out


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
    list_stack = []  # [(level, L elem, last LI)]
    page_math = {pno: {m: (r[4], r[5], r[6] if len(r) >= 7 else False) for _, m, *r in mc if len(r) >= 6}
                 for pno, mc in enumerate(per_page_mcids)}
    stats_formulas = build_tree.formulas = [0]
    stats_tables_merged = build_tree.tables_merged = [0]
    open_table = None  # [page, Table element, columns] of a table that ended its page
    page_headings, recent_headings = set(), []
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
        by_el = {}
        for idx, m, *xy in mcids:
            by_el.setdefault(idx, []).append((m, *xy))
        by_el = {i: reading_order(v) for i, v in by_el.items()}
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
                if not inside and not e.get("continued_from_previous"):
                    list_stack = []
                if role == "Table":
                    target = None
                    rows_e = [r if isinstance(r, list) else [r] for r in (e.get("rows") or [])] or [[""]]
                    into = None
                    nc_e = max(len(r) for r in rows_e)
                    head_e = _norm(" ".join(map(str, rows_e[0])))
                    prev_t = last_table.get(pno - 1)
                    if (prev_t and not seen_table_on_page and not heading_on_page and prev_t[2] == nc_e
                            and (head_e == prev_t[3]  # the header row repeated on the next page
                                 or (e.get("continued_from_previous") and (first_body or open_table)))):
                        into = prev_t[1]
                    t_el, t_nc = build_table(e, [m for m in mcids if m[0] == i], home, elem, pg, pmap, into)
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
            first_body = False
            if not CONT_NOTE.match(text_of(e) or ""):
                open_table = None  # body text after a table: it does not run on to the next page
            last_p = (pno, target, text_of(e) or "") if role == "P" else None
            page_targets[pno].append((target, re.sub(r"\s+", " ", text_of(e)).lower()))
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
    build_tree.bookmarks = add_bookmarks(pdf, marks)

    nums = Array()
    ptree = []
    for k, arr in enumerate(parent_tree):
        nums.append(k)
        ptree.append(pdf.make_indirect(arr))
        nums.append(ptree[-1])
    mcid_xy = {pno: {m[1]: (m[2], m[3]) for m in mc} for pno, mc in enumerate(per_page_mcids)}
    next_key = tag_annotations(pdf, doc_el, page_targets, annot_text or {}, len(parent_tree), nums, mcid_xy, ptree)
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
            uni = diffs[code] if code in diffs else ord(bytes([code]).decode("cp1252"))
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
             "angbracketright": "\u27e9", "bardbl": "\u2016", "ff": "ff", "ffi": "ffi", "ffl": "ffl", "dotlessj": "\u0237"}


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
                if c not in have and not toUnicode(n) and n not in TEX_NAMES}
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
                            pat = re.compile("^" + "(\\w{1,3})".join(re.escape(x) for x in tok.split(ch)) + "$")
                            for w in model_words:
                                m = pat.match(w)
                                if m and len(set(m.groups())) == 1:
                                    votes.setdefault((base, code), {}).setdefault(m.group(1), 0)
                                    votes[(base, code)][m.group(1)] += 1
    return {k: max(v, key=v.get) for k, v in votes.items()}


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
            u = toUnicode(name) or TEX_NAMES.get(name) or (hints or {}).get((_base(font), code))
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


def _used_cids(pdf):
    """Two-byte codes each Identity-encoded Type0 font actually draws, across pages and forms."""
    used, seen = {}, set()

    def walk(owner, res):
        if res is None or owner.objgen in seen:
            return
        seen.add(owner.objgen)
        fonts = res.get("/Font") or {}
        cur = None
        try:
            ops = pikepdf.parse_content_stream(owner)
        except Exception:
            ops = []
        for operands, op in ops:
            o = str(op)
            if o == "Tf" and operands:
                f = fonts.get(str(operands[0]))
                cur = f if isinstance(f, pikepdf.Dictionary) and f.get("/Subtype") == "/Type0" \
                    and str(f.get("/Encoding")) == "/Identity-H" else None
            elif cur is not None and o in ("Tj", "TJ", "'", '"'):
                arr = operands[0] if o == "TJ" else operands[-1:]
                for v in arr:
                    if isinstance(v, pikepdf.String):
                        b = bytes(v)
                        used.setdefault(cur.objgen, (cur, set()))[1].update(
                            b[i] << 8 | b[i + 1] for i in range(0, len(b) - 1, 2))
        for x in (res.get("/XObject") or {}).values():
            if isinstance(x, pikepdf.Stream) and x.get("/Subtype") == "/Form":
                walk(x, x.get("/Resources") or res)

    for page in pdf.pages:
        walk(page.obj, page.obj.get("/Resources"))
    return used.values()


def complete_tounicode_cid(pdf):
    """PDF/UA 7.21.7 for Identity-H Type0 fonts: every drawn code gets a Unicode value, from the
    embedded font's own cmap or glyph name; a code whose glyph the font lacks draws nothing and
    gets a zero-width space. Existing entries are kept. Returns fonts changed."""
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
        missing = {c for c in codes if c not in have or c in bad}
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
    """annotation -> label text; .rects: annotation -> its box in page space"""
    def __init__(self):
        super().__init__()
        self.rects = {}


def annot_labels(pdf, fpages):
    """Text under each link, or the label left of / above each form field."""
    out = _Labels()
    for pno, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        fp = fpages[pno]
        for a in annots:
            if not isinstance(a, pikepdf.Dictionary) or "/Rect" not in a:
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
            out[(pno, a.objgen)] = t[:200]
    return out


def hidden_body_text(pages, rects, band=0.12, min_words=15):
    """Pages (from 1) where text the model called a header, footer or decoration looks like body text:
    it is neither in a margin nor repeated on another page, or it is most of the page.
    Such text is hidden from screen readers, so a person should confirm it. Returns those pages, and
    the shorter pieces (page, text) that are too common to stop for but worth listing."""
    key = lambda e: re.sub(r"[\W\d_]+", " ", text_of(e).lower()).strip()
    is_art = lambda e: str(e.get("role", "")).lower() == "artifact"
    on = {}
    for i, els in enumerate(pages):
        for e in els:
            if is_art(e):
                on.setdefault(key(e), set()).add(i)
    out, short = [], []
    for i, els in enumerate(pages):
        odd = art = body = 0
        bits = []
        for e in els:
            n = len(text_of(e).split())
            if not is_art(e):
                body += n
                continue
            art += n
            r = rect_of(e, rects[i])
            h = rects[i].rect.height
            w = rects[i].rect.width
            margin = r is not None and (r.y1 <= band * h or r.y0 >= (1 - band) * h  # or a strip up the side
                                        or r.height > 3 * r.width and (r.x1 <= band * w or r.x0 >= (1 - band) * w))
            if len(on[key(e)]) < 2 and not margin:
                odd += n
                if n >= 4:
                    bits.append((i + 1, " ".join(text_of(e).split())))
        if odd >= min_words or (art >= min_words and art > body):
            out.append(i + 1)
        else:
            short += bits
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
    opened = []
    try:
        return _run_open(a, opened)
    finally:
        for d in opened:
            d.close()
        for suffix in (".repaired.pdf", ".stage1.pdf", ".stage1.fonts.pdf"):
            Path(a.out).with_suffix(suffix).unlink(missing_ok=True)


def _run_open(a, opened):
    src = Path(a.pdf)
    rep = Path(a.out).with_suffix(".repaired.pdf")
    with pikepdf.open(src) as raw:  # qpdf rebuilds a broken xref that MuPDF refuses
        raw.save(rep)
    rdoc = pdfpage.open_pdf(rep)
    opened.append(rdoc)
    pages = load_pages(src, Path(a.runs), len(rdoc))
    headings_changed = load_pages.headings_changed
    definition_lists(pages, rdoc)
    replaced = []
    tmp = Path(a.out).with_suffix(".stage1.pdf")
    with pikepdf.open(rep) as wdoc:
        overlaid = set()
        partial = {}
        added = add_text_layers(wdoc, rdoc, pages, replaced, overlaid, partial)
        wdoc.save(tmp, compress_streams=True)
    rdoc.close()
    # PDF/UA 7.21.4.1: embed substitutes for unembedded fonts (old pipeline's fonts.py)
    from .fonts import embed_fonts
    tmp2 = tmp.with_suffix(".fonts.pdf")
    fstats = embed_fonts(tmp, tmp2)
    tmp2.replace(tmp)
    fdoc_r = pdfpage.open_pdf(tmp)  # kept open: its pages read from it
    opened.append(fdoc_r)
    fdoc_pages_rects = list(fdoc_r)

    pdf = pikepdf.open(tmp)
    if "/StructTreeRoot" in pdf.Root:
        del pdf.Root.StructTreeRoot
    stats = {"text_tagged": 0, "text_artifact": 0, "text_orphan": 0, "xobj_artifact": 0}
    per_page = []
    pages_empty = []  # pages that show something but give a screen reader nothing
    for pno, pg in enumerate(pdf.pages):
        pg.contents_coalesce()
        sink = []
        tag_page(pdf, pg, pages[pno], Assigner(fdoc_pages_rects[pno], pages[pno]), pno, sink, stats, pno in overlaid)
        per_page.append(sink)
        els = pages[pno]
        if not sink and not any(e.get("role") == "Figure" and (e.get("alt") or e.get("text")) for e in els):
            fp = fdoc_pages_rects[pno]
            # a page the model read as pure decoration (a cover's colour bands) is fine; one with text,
            # or with something on it the model said nothing about, is not
            said = " ".join(text_of(e) for e in els).split()
            if (len(fp.text().split()) >= 10 or len(said) >= 10
                    or any(str(e.get("role", "")).lower() != "artifact" for e in els)
                    or not els and fp.ink(Rect(0, 0, fp.rect.width, fp.rect.height)) > 0.005):
                pages_empty.append(pno + 1)
    stats["pages_empty"] = pages_empty
    hidden, stats["hidden_short_text"] = hidden_body_text(pages, fdoc_pages_rects)
    stats["pages_hidden_text"] = [p for p in hidden if p not in pages_empty]
    from .docmeta import detect_lang, meta_title, pick_title
    title = pick_title(pages, text_of, meta_title(pdf), src.stem)
    lang = a.lang
    if lang in ("", "auto"):
        own = str(pdf.Root.get("/Lang", "") or "").strip()
        lang = own or detect_lang(" ".join(text_of(e) for els in pages for e in els))
    stats["lang"] = lang
    stats["headings_changed"] = headings_changed
    build_tree(pdf, pages, per_page, title, lang, annot_labels(pdf, fdoc_pages_rects), fdoc_pages_rects)
    stats["bookmarks_added"] = build_tree.bookmarks
    stats["checkmarks_redrawn"] = redraw_dingbat_checks(pdf)
    hints = infer_codes(fdoc_pages_rects, pages, unresolved_codes(pdf))
    stats["tounicode_completed"] = complete_tounicode(pdf, hints) + complete_tounicode_cid(pdf)
    stats["glyphs_inferred"] = {f"{b}:{c}": t for (b, c), t in hints.items()}
    fix_font_dicts(pdf)
    stats["hidden_ocr_fonts_fixed"] = fix_hidden_ocr_fonts(pdf)
    stats["attachment_names_added"] = fix_filespecs(pdf)
    # PDF/UA-1 (6.1) wants a PDF 1.x header: a PDF 2.0 input is written as 1.7
    pdf.save(a.out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
             force_version="1.7" if str(pdf.pdf_version) >= "2" else None)
    stats["tables_merged"] = getattr(build_tree, "tables_merged", [0])[0]
    if getattr(build_tree, "formulas", [0])[0]:
        _formula_alts(a.out)
        stats["inline_formulas"] = build_tree.formulas[0]
    return {"out": a.out, "scan_pages_given_text": added, "ocr_layers_replaced": replaced, "pages_overlaid": sorted(overlaid), "pixel_text_given": partial, "fonts": {k: v for k, v in fstats.items() if isinstance(v, (int, bool))}, **stats}


if __name__ == "__main__":
    main()
