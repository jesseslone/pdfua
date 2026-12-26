"""Whether every word printed on a page is read aloud. A finished file's pages are compared with what its
tags say, so this needs no model and no original. Running headers, footers and page numbers stay silent on
purpose and do not count."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

BAND = 0.12  # share of the page's height at its top and bottom where running headers and page numbers stand
PAGE_NUMBER = re.compile(r"\W*(page|p|pg|seite|página)?\W*(\d{1,4}|[ivxlc]{1,7})(\W*(of|/|von|de)?\W*\d{1,4})?\W*", re.I)


def _flat(t) -> str:
    return "".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(t)).lower()))


def printed(page) -> list:
    """The page's lines, as lists of words. Nothing on a page read from a layer nobody sees: that of a scan, or
    the readable copy of text whose letters the file calls by wrong names."""
    r, lines = page.rect, {}
    unseen = Counter(c[3] == 3 for c in page.chars() if not c[0].isspace())
    if unseen[True] >= 0.5 * unseen[False]:
        return []
    for w in page.words():
        if r.x0 <= (w[0] + w[2]) / 2 < r.x1 and r.y0 <= (w[1] + w[3]) / 2 < r.y1:
            lines.setdefault((w[5], w[6]), []).append(w)
    lines = list(lines.values())
    # letters each set on a spot of their own (up the side of a chart, around a curve) make no words here
    single = [len(ln) == 1 and len(_flat(ln[0][4])) <= 2 for ln in lines]
    if sum(single) > 0.3 * len(lines):
        lines = [ln for ln, one in zip(lines, single) if not one]
    return lines


def spoken(path) -> dict:
    """{page from 0: what is read on it}, the descriptions of pictures and formulas too."""
    import pikepdf
    from . import readback
    out = {}
    with pikepdf.open(path) as pdf:
        for i in readback.walk(path):
            if i["page"] is not None:
                el = pdf.get_object(tuple(i["el"])) if i["el"][0] else {}
                said = [i["text"], *(str(el[k]) for k in ("/Alt", "/ActualText") if k in el)]
                out[i["page"]] = " ".join([out.get(i["page"], ""), *said])
    return out


def _mathematical(t) -> bool:
    """A piece of a formula: no word in it, but a sign of mathematics, a Greek letter or a bracket between letters."""
    return not re.search(r"[^\W\d_]{3,}", t) and bool(
        re.search(r"[+=<>|\u00b7\u00d7\u0370-\u03ff\u2113\u2200-\u22ff\U0001d400-\U0001d7ff]|[)\]][a-z\d]|[a-z][(\[]", t, re.I)
        and re.search(r"[^\W\d_]|[\u2200-\u22ff]", t))


def _parts(line) -> list:
    """[(word box, letters, as printed)]: "Name____Date" is two words around a blank to fill in."""
    return [(w, f, t) for w in line for t in re.split(r"_{2,}", w[4]) if (f := _flat(t))]


def _without_number(ps) -> list:
    k = next((k for k in range(len(ps) - 1) if ps[k][1] in ("page", "seite", "página") and ps[k + 1][1].isdigit()), None)
    if k is None:
        return ps
    n = 4 if len(ps) > k + 3 and ps[k + 2][1] in ("of", "von", "de") and ps[k + 3][1].isdigit() else 2
    return ps[:k] + ps[k + n:]


NUMERAL = re.compile(r"\d{1,4}|(?=[ivxlc])(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})")  # 12, or xii


def _page_numeral(word):
    """The page number this word may be, as (kind, number), else None."""
    w = word.strip("-\u2013\u2014.|[]() ").lower()
    if not NUMERAL.fullmatch(w):
        return None
    if w.isdigit():
        return "1", int(w)
    v = [{"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}[c] for c in w]
    return "i", sum(-a if a < b else a for a, b in zip(v, v[1:] + [0]))


def _numbered(lines) -> set:
    """{(page, line)} of the first and last lines that open or end with a number which counts along with the
    pages: running heads and page numbers, however far into the page they stand."""
    found, steps = [], Counter()
    for n, page in enumerate(lines):
        if len(page) < 3:
            continue
        for k in {min(range(len(page)), key=lambda k: page[k][0][1]), max(range(len(page)), key=lambda k: page[k][0][3])}:
            for w in {page[k][0][4], page[k][-1][4]}:
                if (v := _page_numeral(w)) and len(page[k]) <= 12:
                    found.append((n, k, (v[0], v[1] - n)))
    for step in {(n, step) for n, _, step in found}:
        steps[step[1]] += 1
    return {(n, k) for n, k, step in found if steps[step] > 1}


def lost(path) -> list:
    """[(page from 0, (x0, y0, x1, y1), words)] printed and not read, line by line."""
    from . import pdfpage
    with pdfpage.open_pdf(path) as doc:
        return _lost(list(doc), spoken(path))


def _lost(pages, said) -> list:
    from .tag import margin_line_numbers
    lines = []
    for p in pages:
        numbers = margin_line_numbers([w for w in p.words() if _flat(w[4])], [])
        lines.append([left for ln in printed(p) if (left := [w for w in ln if tuple(w[:4]) not in numbers])])
    numbered = _numbered(lines)

    def key(ln):
        ws = [w[4] for w in ln]
        if len(ws) > 1:  # "Preface iii" and "iv Preface" are one running head
            ws = [w for k, w in enumerate(ws) if k not in (0, len(ws) - 1) or not _page_numeral(w)]
        return re.sub(r"\d", "", _flat(" ".join(ws)))
    seen = Counter(k for page in lines for k in {key(ln) for ln in page})
    whole = lambda ln: _flat(" ".join(w[4] for w in ln))  # noqa: E731
    on = [{whole(ln) for ln in page} for page in lines]
    out = []
    for n, page in enumerate(lines):
        def heard(js):
            near = " ".join(said.get(j, "") for j in js)
            return _flat(near), {_flat(t) for t in near.split()}
        texts = {}
        formulas = sum(_mathematical(w[4]) for ln in page for w in ln) >= 3
        height = pages[n].rect.height
        for k, ln in enumerate(page):
            text = " ".join(w[4] for w in ln)
            if (n, k) in numbered or re.fullmatch(r"\s*[-\u2013\u2014]\s*\d{1,4}\s*[-\u2013\u2014]\s*", text):
                continue
            edge = ln[0][3] <= BAND * height or ln[0][1] >= (1 - BAND) * height
            if re.match(r"\W*page\b", text, re.I) and PAGE_NUMBER.fullmatch(text):
                continue
            if edge and (seen[key(ln)] > 1 or PAGE_NUMBER.fullmatch(text)) or seen[key(ln)] > max(2, len(lines) / 2):
                continue
            # a paragraph that runs over the page's end is read whole on one of the two; what the other
            # page prints as well, it reads for itself
            js = (n, *(j for j in (n - 1, n + 1) if 0 <= j < len(lines) and whole(ln) not in on[j]))
            flat, have = texts.get(js) or texts.setdefault(js, heard(js))
            ps, gone = _parts(ln), []
            if edge:  # "Form 7 .... Page 1 of 2 .... Rev. 3/21": the rest of the line counts
                ps = _without_number(ps)
            ws = [f for _, f, _ in ps]
            for k, (box, w, t) in enumerate(ps):
                if "\ufffd" in t or "\x00" in t or w in have or len(w) >= 5 and w in flat:
                    continue
                if _mathematical(t) or formulas and not re.search(r"[^\W\d_]{4,}|\d[-/]\d", t):
                    continue  # it is said as part of its formula, in another way
                if (bare := w.rstrip("0123456789")) != w and len(bare) >= 5 and bare in have:
                    continue  # a note's mark behind the word
                if len(ws) > 1 and "".join(ws[max(0, k - 1):k + 2]) in flat:
                    continue  # read, but cut into words another way
                gone.append((box, t))
            if any(t not in "oO" for _, t in gone):  # (circles to tick)
                out.append((n, (min(w[0] for w, _ in gone), min(w[1] for w, _ in gone), max(w[2] for w, _ in gone),
                                max(w[3] for w, _ in gone)), " ".join(t for _, t in gone)))
    return out


def _broken_up(pages, said) -> list:
    """[(page from 0, line)] whose words are all read, but apart from one another: the text around them is
    read out of order. (Two columns that share a line are read apart too, so a few of these prove nothing.)"""
    out = []
    for n, page in enumerate(pages):
        near = _flat(" ".join(said.get(j, "") for j in (n - 1, n, n + 1)))
        for ln in printed(page):
            ws = [f for _, f, _ in _parts(ln)]
            if len(ws) >= 4 and sum(map(len, ws)) >= 16 and all(w in near for w in ws) \
                    and sum(a + b not in near for a, b in zip(ws, ws[1:])) >= 2:
                out.append((n, " ".join(w[4] for w in ln)))
    return out


def faults(path, broken=3) -> str:
    """What is wrong with how a finished file is read, in words; empty when nothing is."""
    from . import pdfpage
    said, out = spoken(path), []
    with pdfpage.open_pdf(path) as doc:
        pages = list(doc)
        gone, apart = [(n, t) for n, _, t in _lost(pages, said)], _broken_up(pages, said)
    unknown = [(n, m[0]) for n, t in said.items() for m in re.finditer(r"\w*\ufffd[\w\ufffd]*", t)]
    for what, found, least in (("printed but not read", gone, 1), ("read out of order", apart, broken), ("letters read as unknown", unknown, 1)):
        if len(found) >= least:
            out.append(f"{what}: " + "; ".join(f'page {n + 1} "{t[:60]}"' for n, t in found[:3])
                       + (f"; and {len(found) - 3} more" if len(found) > 3 else ""))
    return ". ".join(out)


def give_a_place(more, pages, rects, most=0.3):
    """Put what a first tagging left unread (see lost) into the model's readings, where it is printed. What the
    model called decoration is read; the rest becomes a paragraph, unless it is much of the page: then the model
    did not read the page, and nobody knows what is a heading or a table there."""
    from .tag import rect_of, text_of
    much = Counter()
    for n, _, text in more:
        much[n] += len(text.split())
    much = {n for n, k in much.items() if k > max(6, most * len(rects[n].words()))}
    for n, box, text in more:
        els, page = pages[n], rects[n]
        words = [t for t in text.split() if _flat(t)]
        for e in els:  # one line can hold several things the model called decoration
            if str(e.get("role")).lower() != "artifact" or not (own := _flat(text_of(e))):
                continue
            mine = [t for t in words if _flat(t) in own]
            if mine and (len(mine) == len(words) or len("".join(map(_flat, mine))) >= 0.6 * len(own)):
                e["role"] = "P"
                e.pop("kind", None)
                words = [t for t in words if t not in mine]
        if not words:
            continue
        text = " ".join(words)
        if n in much:
            continue
        w, h = page.rect.width, page.rect.height
        new = {"role": "P", "text": text, "bbox": [max(0, round(box[0] * 1000 / w)), max(0, round(box[1] * 1000 / h)),
                                                   min(1000, round(box[2] * 1000 / w) + 1), min(1000, round(box[3] * 1000 / h) + 1)]}
        # after what stands to its left on the same line, else after the nearest thing above it
        at, best = 0, None
        for k, e in enumerate(els):
            r = rect_of(e, page)
            if r is None or r.is_empty or str(e.get("role")).lower() == "artifact":
                continue
            level = min(r.y1, box[3]) - max(r.y0, box[1]) > 0.5 * (box[3] - box[1])
            if level and r.x0 < box[0]:
                d = (0, box[0] - r.x1)
            elif r.y1 <= box[1] + 3:
                aside = max(0, r.x0 - box[2], box[0] - r.x1)
                d = (1, box[1] - r.y1 + aside)
            else:
                continue
            if best is None or d <= best:
                at, best = k + 1, d
        els.insert(at, new)
