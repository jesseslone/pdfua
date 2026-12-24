"""One look at all the headings of a document together.

Pages are read one at a time, so the level of a heading can drift from page to page. Here the model
sees the whole list as text (no images), with each heading's page, print size and weight, and settles
the outline. The answer is saved next to the page readings. For lines tagged as headings it can only
change levels: the model also marks lines it thinks are not headings, but it is wrong about those too
often, so they keep their level. Paragraphs printed in the style of the document's headings are listed
in a second question, as candidates, and become headings when the model gives them a level. An answer that does not cover the list exactly is not used. Short documents are left as read:
there is little room for drift, and the review did not help them.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

HEAD = re.compile(r"H[1-6]")
MIN_PAGES = 5
MAX = 300  # more headings than this are left as read

PROMPT = """Below is every line tagged as a heading in one document, in reading order: number, current level, page, print size, whether bold, the text, and the start of what follows it. The levels were chosen one page at a time, so they may be inconsistent, and some lines may not be headings at all.

Settle the outline a reader would use to move around this document. Reply with ONLY JSON, one entry per line, every number exactly once:
{{"headings": [[number, level], ...]}}
- Level 1 is the title of the document (or of a separate document appended to it). Top-level sections are 2, their subsections 3, then 4.
- Headings that play the same part get the same level throughout: the same print size and weight, or the same kind of numbering, usually means the same level.
- Do not skip a level going down.
- Level 0 means it is not a heading: a line that names no section after it, such as a caption, a form field or its label, a line inside a table, a slogan, a date, an address, a "see page 3" note, or a running title repeated on a later page.
- When unsure, keep the current level.

Body text is about {body} pt.
{lines}"""

CANDIDATES = """- Lines marked CANDIDATE are ordinary text now, but are printed like headings of this document. Give one a level only if it names the section of text that follows it, as its sibling headings do. Otherwise answer 0: a label, a list entry, a caption, an emphasized sentence.
"""


def _text(e):
    return re.sub(r"\s+", " ", str(e.get("text") or "")).strip()


def listed(pages):
    return [(p, i, e) for p, els in enumerate(pages) for i, e in enumerate(els) if HEAD.fullmatch(str(e.get("role")))]


def _file(pdf: Path, runs: Path) -> Path:
    return runs / f"{pdf.stem}_headings.json"


def _style(page, e, spans):
    """Print size and weight of the text inside the heading's box."""
    from .tag import rect_of
    r = rect_of(e, page)
    if r is None:
        return None, False
    x0, y0, x1, y1 = r.x0 - 2, r.y0 - 2, r.x1 + 2, r.y1 + 2
    want = set(re.findall(r"\w+", _text(e).lower()))
    n, size, bold = 0, {}, 0
    for t, s, bd, x, y in spans:
        if x0 <= x <= x1 and y0 <= y <= y1 and set(re.findall(r"\w+", t.lower())) & want:
            size[s] = size.get(s, 0) + len(t)
            bold += len(t) * bd
            n += len(t)
    if not n:  # no box, or one that is off: the heading's own words in a row, where the page has them once
        words = [re.sub(r"[\W_]", "", t).lower() for t in _text(e).split()][:6]
        words = [w for w in words if w]
        seen = [(w, s, bd) for w, s, bd in ((re.sub(r"[\W_]", "", t).lower(), s, bd) for t, s, bd, *_ in spans) if w]
        at = [k for k in range(len(seen) - len(words) + 1) if words and all(seen[k + j][0] == w for j, w in enumerate(words))]
        if len(at) == 1:
            got = [seen[at[0] + j][1:] for j in range(len(words))]
            return max(got, key=got.count)
    return (max(size, key=size.get) if n else None), bool(n and bold > n / 2)


def _measured(page, e, spans):
    """Print size read off the picture of a page that has no text of its own."""
    from .tag import rect_of
    r = None if spans else rect_of(e, page)
    return page.print_size(r, long=len(_text(e)) > 60) if r is not None else None


def candidates(pages, doc, spans, body):
    """Short paragraphs in a print style that at least two headings have and the body text does not:
    one page's reading can miss a heading whose siblings on other pages were found."""
    styles = {}
    for p, _, e in listed(pages):
        st = _style(doc[p], e, spans[p])
        styles[st] = styles.get(st, 0) + 1
    out = []
    for p, els in enumerate(pages):
        for i, e in enumerate(els):
            t = _text(e)
            if e.get("role") == "P" and len(t.split()) <= 20 and re.search(r"[^\W\d]{3}", t):
                st = _style(doc[p], e, spans[p])
                if st[0] and st != body and styles.get(st, 0) >= 2:
                    out.append((p, i, e))
    return out


def review(pdf: Path, runs: Path, pages, doc) -> bool:
    """Ask once, save the answer. False when there was nothing to ask or no usable answer."""
    from . import run_vlm
    from .run_vlm import file_id
    out, heads = _file(pdf, runs), listed(pages)
    texts = [_text(e) for _, _, e in heads]
    src = file_id(pdf)
    try:
        old = json.loads(out.read_text())
        if old.get("source") == src and old.get("texts") == texts:
            return True
    except (OSError, ValueError):
        pass
    out.unlink(missing_ok=True)
    if len(pages) < MIN_PAGES or not 3 <= len(heads) <= MAX:
        return False
    spans = [doc[p].styled_words() for p in range(len(pages))]
    sizes, looks = {}, {}
    for sp in spans:
        for t, s, bd, *_ in sp:
            sizes[s] = sizes.get(s, 0) + len(t)
            looks[(s, bool(bd))] = looks.get((s, bool(bd)), 0) + len(t)
    if not sizes:
        seen = [_measured(doc[p], e, spans[p]) for p, els in enumerate(pages[:6]) for e in els if e.get("role") == "P" and len(_text(e)) > 60]
        seen = sorted(v for v in seen if v)
        sizes = {round(seen[len(seen) // 2]): 1} if seen else {}
    body = max(sizes, key=sizes.get) if sizes else "?"
    maybe = candidates(pages, doc, spans, max(looks, key=looks.get)) if looks else []
    if 2 * sum(t.endswith(".") for t in texts) < len(texts):  # "Why it matters." opens a paragraph, unless headings end so here
        maybe = [c for c in maybe if not _text(c[2]).endswith(".")]
    if len(heads) + len(maybe) > MAX:
        maybe = []
    def ask(asked, extra=""):
        lines = []
        for k, (p, i, e, new) in enumerate(asked):
            s, b = _style(doc[p], e, spans[p])
            s = s or _measured(doc[p], e, spans[p])
            nxt = next((x for x in pages[p][i + 1:] if str(x.get("role")).lower() != "artifact"), {})
            after = _text(nxt)[:60] or ("(table)" if nxt.get("role") == "Table" else "(picture)" if nxt.get("role") == "Figure" else "")
            lines.append(f"{k + 1}. {'CANDIDATE' if new else 'H' + e['role'][1]} | p{p + 1} | {f'{s} pt' if s else 'size unknown'}{', bold' if b else ''} | "
                         f"{_text(e)[:140]} | {nxt.get('role') or 'end of page'}: {after}")
        prompt = PROMPT.format(body=body, lines="\n".join(lines)).replace("- When unsure", extra + "- When unsure", 1)
        for _ in range(2):
            reply, usage = run_vlm.call([{"type": "text", "text": prompt}])
            levels = parse(reply, len(asked), len(heads))
            if levels:
                return levels, usage
        return None, None

    t0 = time.time()
    levels, usage = ask([(p, i, e, False) for p, i, e in heads])
    if not levels:
        return False
    # Candidates are asked about separately: in one question they unsettle the levels of the rest.
    # One that is accepted takes the level of the headings printed like it.
    added = []
    if maybe:
        asked = sorted([(p, i, e, False) for p, i, e in heads] + [(p, i, e, True) for p, i, e in maybe], key=lambda x: x[:2])
        try:
            answer = ask(asked, CANDIDATES)[0] or []
        except Exception:  # an extra: without it the outline stands as reviewed
            answer = []
        for lv, (p, i, e, new) in zip(answer, asked):
            if new and lv:
                st = _style(doc[p], e, spans[p])
                like = [v or int(h["role"][1]) for v, (q, _, h) in zip(levels, heads) if _style(doc[q], h, spans[q]) == st]
                added.append([p, i, _text(e), max(dict.fromkeys(like), key=lambda v: (like.count(v), v))])
    tmp = out.with_suffix(".tmp")
    seen = [_style(doc[p], e, spans[p])[0] or _measured(doc[p], e, spans[p]) for p, _, e in heads]
    tmp.write_text(json.dumps({"source": src, "sizes": seen, "secs": round(time.time() - t0, 1), "usage": usage,
                               "texts": texts, "levels": levels, "added": added}))
    tmp.replace(out)
    return True


def parse(reply, n, heads=None):
    """The level of each heading, or None unless the answer covers all of them sensibly."""
    s = re.sub(r"<think>.*?</think>", "", str(reply or ""), flags=re.S)
    try:
        got = json.loads(s[s.index("{"): s.rindex("}") + 1])["headings"]
        d = {int(a): int(b) for a, b in got}
    except (ValueError, KeyError, TypeError):
        return None
    if len(got) != n or set(d) != set(range(1, n + 1)) or not all(0 <= v <= 6 for v in d.values()):
        return None
    levels = [d[k + 1] for k in range(n)]
    return levels if sum(v > 0 for v in levels) >= (heads or n) / 3 else None  # an answer that empties the outline is not trusted


LABEL = re.compile(r"(?:(\d{1,2})|([A-Z]))\.\s+\S")


def series(texts, levels):
    """Levels with the gaps of numbered series filled: a "C." the answer left out stands between or
    after its siblings "B." and "D.", so it has their level. Only when no higher heading intervenes."""
    marks = []
    for t in texts:
        m = LABEL.match(t)
        marks.append((("n", int(m[1])) if m[1] else ("a", ord(m[2]))) if m else None)
    out = list(levels)
    for k, m in enumerate(marks):
        if not m or out[k]:
            continue
        for j in range(k - 1, -1, -1):
            if marks[j] == (m[0], m[1] - 1) and out[j]:
                if all(not out[x] or out[x] > out[j] for x in range(j + 1, k)):
                    out[k] = out[j]
                break
    return out


def sentences(pages, pdf) -> int:
    """For a document too short to review: a bold sentence printed at the size of the text is no heading,
    where the headings of the document are not sentences (in a contract they often are). Returns how many
    became paragraphs."""
    heads = listed(pages)
    ends = sum(_text(e).endswith(".") for _, _, e in heads)
    full = [(p, e) for p, _, e in heads if len(_text(e).split()) >= 6 and re.search(r"[a-z]{2}\.$", _text(e))
            and not re.match(r"(?:[A-Z]|[\dIVX]+(?:\.\d+)*)[.):]\s|\w+ \d+[.:]", _text(e))]
    if not full or len(heads) - ends < 4 or ends >= len(heads) / 2:
        return 0
    from . import pdfpage
    doc, sizes = pdfpage.open_pdf(pdf), {}
    spans = [doc[p].styled_words() for p in range(len(pages))]
    for sp in spans:
        for t, s, *_ in sp:
            sizes[s] = sizes.get(s, 0) + len(t)
    n = 0
    for p, e in full:
        size, _ = _style(doc[p], e, spans[p])
        if size and size <= max(sizes, key=sizes.get):
            e["role"] = "P"
            n += 1
    return n


def below_larger(sizes, given, levels):
    """The level of each heading the answer left out (given 0): one level below the lowest whose
    headings are all printed clearly larger, when that is deeper than it stands. Else unchanged."""
    out = list(levels)
    print_of = {}
    for z, g in zip(sizes, given):
        if z and g > 1:
            print_of.setdefault(g, []).append(z)
    for k, (z, g) in enumerate(zip(sizes, given)):
        if z and not g:
            over = [lv for lv, zs in print_of.items() if len(zs) >= 2 and min(zs) > 1.08 * z]
            if over and max(over) + 1 > out[k]:
                out[k] = min(6, max(over) + 1)
    return out


def reviewed(pdf: Path, runs: Path) -> bool:
    return _file(pdf, runs).exists()


def apply(pdf: Path, runs: Path, pages) -> int:
    """Use the saved answer, if it was given for exactly these headings. Returns how many changed."""
    try:
        r = json.loads(_file(pdf, runs).read_text())
        levels, texts = r["levels"], r["texts"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    heads = listed(pages)
    if [_text(e) for _, _, e in heads] != texts or len(levels) != len(heads):
        return 0
    levels = series(texts, levels)
    changed = 0
    for (_, _, e), lv in zip(heads, levels):
        role = f"H{lv}" if lv else e["role"]
        changed += role != e["role"]
        e["role"] = role
    if len(r.get("sizes") or []) == len(heads):
        now = [int(e["role"][1]) for _, _, e in heads]
        for (_, _, e), old, lv in zip(heads, now, below_larger(r["sizes"], levels, now)):
            changed += old != lv
            e["role"] = f"H{lv}"
    for p, i, text, lv in r.get("added") or []:
        # by its words: the second look may have moved it, or put something before it
        els = pages[p] if p < len(pages) else []
        e = min((x for x in enumerate(els) if x[1].get("role") == "P" and _text(x[1]) == text), key=lambda x: abs(x[0] - i), default=(0, None))[1]
        if e:
            e["role"] = f"H{lv}"
            changed += 1
    return changed


def _printed(page):
    """[(word, font, height, x, y)] of a page, for finding a heading by its words."""
    out, buf = [], []

    def flush():
        w = re.sub(r"[\W_]", "", "".join(c for c, _, _ in buf)).lower()
        if w:
            rs = [r for _, r, _ in buf]
            out.append((w, buf[0][2], round(max(r.height for r in rs), 1), rs[0].x0, rs[0].y0))
        buf.clear()
    for ch, r, f, _m, _g in page.chars():
        if ch.isspace() or ch == "\x00":
            flush()
        else:
            buf.append((ch, r, f))
    flush()
    return out


def _print_of(e, page, words):
    """(font, height) a heading is printed in, found by its words: the model's box can be missing or off.
    Where the words stand more than once on the page, the place nearest its box counts."""
    want = [w for w in (re.sub(r"[\W_]", "", t).lower() for t in _text(e).split()) if w][:6]
    if not want:
        return None
    b = e.get("bbox")
    y = b[1] / 1000 * page.rect.height if isinstance(b, list) and len(b) == 4 else 0
    x = b[0] / 1000 * page.rect.width if y else 0
    at = [k for k in range(len(words) - len(want) + 1) if all(words[k + j][0] == w for j, w in enumerate(want))]
    if not at:
        return None
    k = min(at, key=lambda k: abs(words[k][4] - y) + abs(words[k][3] - x))
    got = [words[k + j][1:3] for j in range(len(want))]
    return max(dict.fromkeys(got), key=got.count)


def by_print(pages, pdf, down=False) -> int:
    """Levels from print, where the page shows them plainly. Headings printed alike take the level most
    of them have. When two print sizes share a level and the smaller comes below the larger, the smaller
    one is a level down. Needs real text: a scan has no print sizes."""
    from . import pdfpage
    heads = listed(pages)
    if len(heads) < 4:
        return 0
    doc = pdfpage.open_pdf(pdf)
    words = {p: _printed(doc[p]) for p in {p for p, _, _ in heads}}
    groups = {}
    for k, (p, _, e) in enumerate(heads):
        st = _print_of(e, doc[p], words[p])
        if st and e["role"] != "H1":
            groups.setdefault(st, []).append(k)
    # one print measures 11.8 here and 11.9 there: sizes of a font within 2% are one
    for font in {f for f, _ in groups}:
        last = None
        for size in sorted(z for f, z in groups if f == font):
            if last and size <= 1.02 * last:
                groups[(font, last)] = sorted(groups[(font, last)] + groups.pop((font, size)))
            else:
                last = size
    level = [int(e["role"][1]) for _, _, e in heads]
    before, most = list(level), {}
    for st, ks in groups.items():
        ls = [level[k] for k in ks]
        top = max(dict.fromkeys(ls), key=lambda v: (ls.count(v), -v))
        if len(ks) >= (2 if down else 4) and ls.count(top) >= (.51 if down else .75) * len(ks):
            most[st] = top
    for st in sorted(most, key=lambda s: -s[1]):
        while down and most[st] < 6 and any(s[1] >= 1.03 * st[1] and most[s] == most[st] and min(groups[s]) < min(groups[st]) for s in most):
            most[st] += 1
    for st, lv in most.items():
        for k in groups[st]:
            level[k] = lv
    for (_, _, e), lv in zip(heads, level):
        e["role"] = f"H{lv}"
    return sum(a != b for a, b in zip(before, level))
