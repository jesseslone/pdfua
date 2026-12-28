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

import base64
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
    """[(word, font, size, x, y)] of a page, for finding a heading by its words. The size is the one the file
    states: the letters' own height differs from word to word where a font does not say how tall it is."""
    out, buf = [], []
    sizes = page.sizes()
    stated = len(sizes) == len(page.chars()) and all(z > 0 for z, c in zip(sizes, page.chars()) if not c[0].isspace() and not c[4])

    def flush():
        w = re.sub(r"[\W_]", "", "".join(c[0] for c in buf)).lower()
        if w:
            rs = [c[1] for c in buf]
            out.append((w, buf[0][2], round(max(c[3] for c in buf) if stated else max(r.height for r in rs), 1), rs[0].x0, rs[0].y0))
        buf.clear()
    for k, (ch, r, f, _m, _g) in enumerate(page.chars()):
        if ch.isspace() or ch == "\x00":
            flush()
        else:
            buf.append((ch, r, f, sizes[k] if stated else 0))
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
    whole, at = "".join(want), {}  # as one: the page may print two words without a space ("I.Call")
    for k in range(len(words)):
        n, j = 0, k
        while j < len(words) and n < len(whole) and whole.startswith(words[j][0], n):
            n, j = n + len(words[j][0]), j + 1
        if n == len(whole):
            at[k] = j
    if not at:
        return None
    k = min(at, key=lambda k: abs(words[k][4] - y) + abs(words[k][3] - x))
    got = [w[1:3] for w in words[k:at[k]]]
    return max(dict.fromkeys(got), key=got.count)


def title_block(pages, pdf) -> int:
    """The lines right above and below the document's title that are centred with it in the same print, larger or heavier
    than the text's, are part of it: the body, the date and "Meeting Minutes". Returns how many joined it."""
    from collections import Counter

    from . import pdfpage
    at = next(((p, k) for p, els in enumerate(pages) for k, e in enumerate(els) if e.get("role") == "H1"), None)
    if at is None:
        return 0
    els, k = pages[at[0]], at[1]
    doc, letters = pdfpage.open_pdf(pdf), Counter()
    page = doc[at[0]]
    words = _printed(page)
    for p in range(len(pages)):
        for w in words if p == at[0] else _printed(doc[p]):
            letters[w[1:3]] += len(w[0])
    lines = {}
    for w in page.words():
        lines.setdefault((w[5], w[6]), []).append(w)
    flat = lambda t: re.sub(r"[\W_]", "", t).lower()  # noqa: E731
    lines = [(flat("".join(w[4] for w in v)), min(w[0] for w in v), min(w[1] for w in v), max(w[2] for w in v), max(w[3] for w in v)) for v in lines.values()]


    def place(e):  # an element that is one whole line, printed once
        got = [v for v in lines if v[0] == flat(_text(e))]
        return got[0][1:] if len(got) == 1 else None
    own, st = place(els[k]), _print_of(els[k], page, words)
    if own is None or st is None or not letters or st == letters.most_common(1)[0][0]:
        return 0

    def joins(e, last):
        b = place(e) if re.fullmatch(r"P|H[1-6]", str(e.get("role"))) else None
        near = b and max(b[1] - last[3], last[1] - b[3]) <= 0.8 * min(b[3] - b[1], last[3] - last[1])
        return b if near and abs(b[0] + b[2] - own[0] - own[2]) <= 6 and (abs(b[0] - own[0]) > 3 or abs(b[0] + b[2] - page.rect.x0 - page.rect.x1) <= 6) and _print_of(e, page, words) == st else None
    a = z = k
    last = own
    while a and (b := joins(els[a - 1], last)):
        a, last = a - 1, b
    last = own
    while z + 1 < len(els) and (b := joins(els[z + 1], last)):
        z, last = z + 1, b
    if a == z:
        return 0
    run = els[a:z + 1]
    boxes = [e["bbox"] for e in run if isinstance(e.get("bbox"), list) and len(e["bbox"]) == 4]
    els[k].update(text=" ".join(_text(e) for e in run))
    if boxes:
        els[k]["bbox"] = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
    els[a:z + 1] = [els[k]]
    return z - a


def part_titles(pages, pdf) -> int:
    """A page's own title is a title when it is printed as large as the document's: a second poster, an attached form.
    In smaller print it is a chapter's, and stays a section heading. Returns how many are titles."""
    from . import pdfpage
    own = [(p, e) for p, _, e in listed(pages) if e.pop("_part", None)]
    first = next(((p, e) for p, _, e in listed(pages) if e["role"] == "H1"), None)
    if not own or not first:
        return 0
    doc, n = pdfpage.open_pdf(pdf), 0
    size = [(_print_of(e, doc[p], _printed(doc[p])) or (None, 0))[1] for p, e in [first, *own]]
    for (_, e), z in zip(own, size[1:]):
        if size[0] and z >= 0.98 * size[0]:
            e["role"] = "H1"
            n += 1
    return n


def _numbering(texts) -> list:
    """How each heading is numbered: "upper_roman", "upper_alpha", "decimal2" ..., None for one that is not."""
    from .post import _letter, _walk, marker_style
    stack, prev, out = [], {}, []
    for t in texts:
        st = marker_style(t)
        if st:
            _, st = _walk(stack, st, prev)
            prev[st] = _letter(t)
            if m := re.match(r"\s*(\d+(?:\.\d+)+)", t):
                st += str(m[1].count(".") + 1)
        out.append(st)
    return out


MARKED = re.compile(r"\(?([A-Z]{1,5})[.)]\s+\S")
ROMAN = {"I": 1, "V": 5, "X": 10}


def _places(mark) -> dict:
    """The place a marker can hold in a series: "C." is third of the letters, "I." first of the numerals or ninth letter."""
    out = {}
    if len(mark) == 1:
        out["letter"] = ord(mark) - 64
    if set(mark) <= set(ROMAN):
        v = [ROMAN[c] for c in mark]
        out["numeral"] = sum(-a if a < b else a for a, b in zip(v, v[1:] + [0]))
    return out


PROMPT_SERIES = """One document has the lettered or numbered lines below. Each is shown with the start of the text that stands under it.

{lines}

They stand under the heading "{head}". The pages they are on are shown.

Would a table of contents with one more level of detail list these lines? It would when each line names a topic and the text under it is the rules or explanation on that topic, even if the line is printed plainly. It would not when the lines are things listed, steps to do, people or answers, with a detail added to each.

Answer with one JSON object: {{"why": "one short sentence", "sections": true or false}}"""


def _runs(pages):
    """The elements of a document in order, as (page, element), and its series of lettered or numbered lines: [[(place in it, whether a heading)]]."""
    flow = [(p, e) for p, els in enumerate(pages) for e in els if str(e.get("role")).lower() != "artifact"]
    runs, last = [], {}
    for k, (_, e) in enumerate(flow):
        head = bool(HEAD.fullmatch(str(e.get("role"))))
        if not head and e.get("role") != "LI":
            continue
        m = MARKED.match(_text(e) if head else f"{str(e.get('label') or '').strip()} {_text(e)}")
        at = _places(m[1]) if m else {}
        kind = next((s for s, v in at.items() if s in last and v == last[s][0] + 1), None)
        if kind:
            last[kind][0] += 1
            last[kind][1].append((k, head))
        elif kind := next((s for s in ("numeral", "letter") if at.get(s) == 1), None):
            last[kind] = [1, [(k, head)]]
            runs.append(last[kind][1])
    return flow, runs


def sentences_in_series(pages) -> int:
    """Numbered sentences read as list items on one page and as headings on the next are a list throughout.
    Returns how many headings became items."""
    n = 0
    flow, runs = _runs(pages)
    for run in runs:
        if len({head for _, head in run}) == 2 and all(len(_text(flow[k][1]).split()) >= 10 for k, _ in run):
            level = next(flow[k][1].get("level") or 1 for k, head in run if not head)
            for k, head in run:
                if head:
                    e = flow[k][1]
                    label, text = _text(e).split(None, 1)
                    e.update(role="LI", label=label, text=text, level=level)
                    n += 1
    return n


def _series(pages):
    """The series of lettered or numbered lines of a document: [(those that are headings [(page, heading)], its short list items
    [(page, item, what comes after it)], the heading they stand under (page, heading), whether most have a passage under them, not a few
    words or, as in a table of contents, more titles, its other items [(page, item)])]. Only where each short item has something under it."""
    flow, runs = _runs(pages)
    out = []
    for run in runs:
        its = {k for k, _ in run}
        short = [k for k, head in run if not head and len(_text(flow[k][1]).split()) <= 12 and not re.search(r"[.;,]$", _text(flow[k][1]))]
        if not short or not any(k + 1 in its or k + 1 == len(flow) for k in short):
            above = next((x for x in reversed(flow[:run[0][0]]) if HEAD.fullmatch(str(x[1].get("role")))), None)
            ends = sorted([k for k, _ in run] + [k for k, (_, e) in enumerate(flow) if k > run[-1][0] and HEAD.fullmatch(str(e.get("role")))][:1] + [len(flow)])
            words = [sum(len(_text(e).split()) for _, e in flow[k + 1:next(x for x in ends if x > k)] if re.search(r"[.:;!?][)\"”’]*$", _text(e))) for k in short]
            out.append(([flow[k] for k, head in run if head], [(*flow[k], flow[k + 1][1]) for k in short], above,
                        2 * sum(w >= 12 for w in words) > len(words), [flow[k] for k, head in run if not head and k not in short]))
    return out


def _series_file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_series.json"


def _series_said(pdf, runs) -> dict:
    from .run_vlm import file_id
    try:
        saved = json.loads(_series_file(pdf, runs).read_text())
        return dict(saved["sections"]) if saved.get("source") == file_id(pdf) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _series_key(its) -> str:
    return " | ".join(f"{p + 1} {str(e.get('label') or '').strip()} {_text(e)}" for p, e, _ in its)


def look_at_series(pdf, runs, pages, doc) -> list:
    """Ask whether a series that was read as a list all through is one of sections. It takes two yeses. `pages` as
    loaded, with the series already settled left out. Returns the pages (from 1) of those left without an answer."""
    from . import run_vlm
    said, missed, out = _series_said(pdf, runs), [], _series_file(pdf, runs)
    for heads, its, above, passages, _ in _series(pages):
        if heads or len(its) < 2 or above is None or not passages or (key := _series_key(its)) in said:
            continue
        lines = "\n".join(f"{str(e['label']).strip()} {_text(e)}\n    under it: {(str(a.get('label') or '') + ' ' + _text(a)).strip()[:140] or a.get('role')}"
                          for _, e, a in its[:12])
        ask = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(doc[p].png(dpi=90)).decode()}}
               for p in sorted({p for p, *_ in its})[:3]]
        ask.append({"type": "text", "text": PROMPT_SERIES.format(lines=lines, head=_text(above[1])[:140])})
        yes = 0
        try:
            for _ in range(3):
                got = re.findall(r'"sections"\s*:\s*(true|false)', run_vlm.call(ask)[0] or "")
                if got and got[-1] == "false":
                    said[key] = False
                    break
                yes += bool(got)
                if yes == 2:
                    said[key] = True
                    break
        except Exception:  # noqa: BLE001 - an extra: it stays a list, and when the model is down the rest is not asked
            missed += [p + 1 for p, *_ in its]
            break
        if key not in said:
            missed += [p + 1 for p, *_ in its]
            continue
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps({"source": run_vlm.file_id(pdf), "sections": said}, ensure_ascii=False))
        tmp.replace(out)
    return sorted(set(missed))


def split_sections(pages, pdf) -> int:
    """In a series that has headings, an item read as one with the text below it is cut where the page cuts it: its first
    line stands alone though the next word had room on it. Returns how many were cut."""
    from . import pdfpage, tag
    doc, n = None, 0
    for p, els in enumerate(pages):
        want = [e for e in els if e.get("role") == "LI" and MARKED.match(f"{str(e.get('label') or '').strip()} {_text(e)}") and len(_text(e).split()) > 4]
        if not want:
            continue
        kin = [x for heads, _, _, _, rest in _series(pages) if heads for x in rest]
        want = [e for e in want if any(x is e for _, x in kin)]
        if not want:
            continue
        doc = doc or pdfpage.open_pdf(pdf)
        lines = {}
        for w in doc[p].words():
            lines.setdefault((w[5], w[6]), []).append(w)
        lines = sorted(lines.values(), key=lambda v: min(w[1] for w in v))
        for e in want:
            words, mark = _text(e).split(), str(e["label"]).strip()
            for k, line in enumerate(lines[:-1]):
                said = [w[4] for w in line]
                if said[:1] != [mark] or not 1 <= len(said) - 1 <= min(9, len(words) - 1) or said[1:] != words[:len(said) - 1] or re.search(r"[.;,]$", said[-1]):
                    continue
                after = next((v for v in lines[k + 1:] if v[0][4] == words[len(said) - 1]), None)
                box = tag.rect_of(e, doc[p])
                if after is None:
                    continue
                edge = max(w[2] for w in after)
                if box is not None:  # a reading does not always give one
                    edge = max(edge, box.x1)
                if max(w[2] for w in line) + 1.5 * (after[0][2] - after[0][0]) + 6 > edge:
                    continue  # the line was full
                cut = round(1000 * (max(w[3] for w in line) + min(w[1] for w in after)) / 2 / doc[p].rect.height)
                rest = {"role": "P", "text": " ".join(words[len(said) - 1:])}
                e["text"] = " ".join(said[1:])
                if box is not None:
                    b = e["bbox"]
                    rest["bbox"], e["bbox"] = [b[0], cut, b[2], max(b[3], cut + 5)], [b[0], min(b[1], cut - 5), b[2], cut]
                els.insert(next(i for i, x in enumerate(els) if x is e) + 1, rest)
                n += 1
                break
    return n


def one_series(pages, said=None) -> int:
    """A series ("A. Storage" ... "D. Repairs") read as headings on one page and as list items on another is headings
    throughout, all under the heading they stand under; so is one read as a list that the model, asked about it, `said` is one of sections. Returns how many changed."""
    n = 0
    for heads, its, above, _, _ in _series(pages):
        levels, under = [int(e["role"][1]) for _, e in heads], int(above[1]["role"][1]) if above else 0
        if levels:
            lv = max(levels, key=lambda v: (levels.count(v), v))
            # those on the page of the heading they stand under were read in sight of it; overleaf it is not seen
            here = [int(e["role"][1]) for p, e in heads if above and p == above[0]] or [under + 1] * any(above and p == above[0] for p, *_ in its)
            if lv <= under and here and min(here) > under:
                lv = min(6, max(here, key=lambda v: (here.count(v), v)))
                for _, e in heads:
                    n += e["role"] != f"H{lv}"
                    e["role"] = f"H{lv}"
        elif above and (said or {}).get(_series_key(its)):
            lv = min(6, under + 1)
        else:
            continue
        for _, e, _ in its:
            e.update(role=f"H{lv}", text=f"{str(e.pop('label')).strip()} {_text(e)}")
            n += 1
    return n


def among_items(pages, pdf) -> int:
    """List items that are headings: a series ("A. Repairs", "B. Storage") of short lines, each with something of its
    own under it, printed as at least two headings are and the text below them is not. One level below the heading
    they stand under. Returns how many."""
    from . import pdfpage
    from .post import marker_style
    heads = listed(pages)
    if len(heads) < 2:
        return 0
    doc = pdfpage.open_pdf(pdf)
    words, looks = {}, {}

    def look(p, e):
        if p not in words:
            words[p] = _printed(doc[p])
        return _print_of(e, doc[p], words[p])
    runs, run, lv = [], [], 0
    for p, els in enumerate(pages):
        body = [e for e in els if str(e.get("role")).lower() != "artifact"]
        for k, e in enumerate(body):
            if HEAD.fullmatch(str(e.get("role"))):
                runs.append((lv, run))
                run, lv = [], int(e["role"][1])
            elif e.get("role") == "LI" and lv and marker_style(e.get("label")) in ("upper_alpha", "upper_roman"):  # numbered steps are a list
                after = body[k + 1] if k + 1 < len(body) else None
                run.append((p, e, marker_style(e["label"]), after))
    runs.append((lv, run))

    def heads_like(st):
        return sum(v for k, v in looks.items() if k and k[0] == st[0] and abs(k[1] - st[1]) <= 0.02 * st[1])
    n = 0
    for lv, run in runs:
        for st in dict.fromkeys(x[2] for x in run):
            mine = [x for x in run if x[2] == st]
            if len(mine) < 2 or lv > 5 or any(len(_text(e).split()) > 8 or re.search(r"[.;,:]$", _text(e)) for _, e, *_ in mine) or any(a is not None and a.get("role") == "LI" and marker_style(a.get("label")) == st for *_, a in mine):
                continue
            if not looks:
                for p, _, e in heads:
                    looks[look(p, e)] = looks.get(look(p, e), 0) + 1
            prints = {look(p, e) for p, e, *_ in mine}
            under = {look(p, a) for p, *_, a in mine if a is not None and a.get("role") in ("LI", "P")}
            if None in prints or any(heads_like(x) < 2 for x in prints) \
                    or any(u and u[0] == x[0] and abs(u[1] - x[1]) <= 0.02 * x[1] for u in under for x in prints):
                continue
            for _, e, *_ in mine:
                e.update(role=f"H{lv + 1}", text=f"{str(e.pop('label')).strip()} {_text(e)}")
                n += 1
    return n


PROMPT_ALIKE = """The picture is one page of a document. A listener who cannot see it gets around by its headings. These lines of the page were taken for plain text, not headings:

{lines}

These are its headings so far: {heads}

Which of the numbered lines are headings too? A heading names the section, box or part of a form that comes below it, and is set apart from it: on a line of its own, in bold, capitals, underlined, centered or in a bar. Not a heading: a label for a blank or a value beside it, a line of an address or letterhead, a name, a date, a caption, a sentence, a column head of a table, an item of a list, a slogan.

Reply with JSON only: {{"headings": [numbers], "why": "a few words"}}"""


CLOCK = re.compile(r"\d{1,2}[:.]\d{2}\s*([ap]\.?m\.?)?\s*[:.–—-]?\s*", re.I)


def _line(e) -> str:
    """What a line says. "1:35PM: Public Comment" is no item of a list, its time no label."""
    label = str(e.get("label") or "").strip()
    return f"{label} {_text(e)}" if e.get("role") == "LI" and CLOCK.fullmatch(label) else _text(e)


def _alike(pages, doc) -> dict:
    """{page from 0: [(line, level)]}: short lines of text set in the print of the document's section headings, where that is not the print of its text."""
    from collections import Counter
    heads = [(p, e) for p, _, e in listed(pages) if e["role"] != "H1"]
    if not heads:
        return {}
    words = [_printed(doc[p]) for p in range(len(pages))]
    letters = Counter()
    for w in words:
        for x in w:
            letters[(x[1], x[2])] += len(x[0])
    if not letters:
        return {}
    body, levels, out = letters.most_common(1)[0][0], {}, {}
    for p, e in heads:
        levels.setdefault(_print_of(e, doc[p], words[p]), []).append(int(e["role"][1]))
    for st in (None, body):
        levels.pop(st, None)
    for p, els in enumerate(pages if levels else []):
        said = [e for e in els if str(e.get("role")).lower() != "artifact"]
        for e in said[:-1]:  # (the last has nothing under it)
            t = _line(e)
            timed = CLOCK.match(t)
            t = t[timed.end():] if timed else t
            if ((e.get("role") == "P" or e.get("role") == "LI" and timed) and 1 <= len(t.split()) <= 14 and re.search(r"[^\W\d_]{3}", t)
                    and not re.search(r"[.;,]$|_{3}|\w: \S|@|https?:|\(\d{3}\)|\d{5}", t) and (st := _print_of(e, doc[p], words[p])) in levels):
                out.setdefault(p, []).append((e, max(levels[st], key=lambda v: (levels[st].count(v), v))))
    return out


def _alike_file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_alike.json"


def _alike_said(pdf, runs) -> dict:
    from .run_vlm import file_id
    try:
        saved = json.loads(_alike_file(pdf, runs).read_text())
        return dict(saved["pages"]) if saved.get("source") == file_id(pdf) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def look_at_alike(pdf, runs, pages, doc) -> list:
    """Ask whether lines printed like the headings are headings that were read as text. It takes two yeses.
    Returns the pages (from 1) left without an answer."""
    from . import run_vlm
    said, missed, out = _alike_said(pdf, runs), [], _alike_file(pdf, runs)
    for p, lines in _alike(pages, doc).items():
        known = said.setdefault(str(p + 1), {})
        texts = [t for t in dict.fromkeys(_line(e) for e, _ in lines) if t not in known]
        if not texts:
            continue
        heads = "; ".join(_text(e)[:70] for q, _, e in listed(pages) if q == p) or "(none)"
        ask = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(doc[p].png(dpi=100)).decode()}},
               {"type": "text", "text": PROMPT_ALIKE.format(lines="\n".join(f"{i + 1}. {t[:140]}" for i, t in enumerate(texts)), heads=heads)}]
        yes = set(range(1, len(texts) + 1))
        try:
            for _ in range(2):
                if yes:
                    got = re.findall(r'"headings"\s*:\s*\[([\d\s,]*)\]', run_vlm.call(ask)[0] or "")
                    yes &= {int(n) for n in re.findall(r"\d+", got[-1])} if got else set()
        except Exception:  # noqa: BLE001 - an extra: they stay text, and when the model is down the rest is not asked
            missed.append(p + 1)
            break
        known.update({t: i + 1 in yes for i, t in enumerate(texts)})
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps({"source": run_vlm.file_id(pdf), "pages": said}, ensure_ascii=False))
        tmp.replace(out)
    return missed


def alike(pages, pdf, runs) -> int:
    """Make headings of the lines the model said are. Returns how many."""
    from . import pdfpage
    said, n = _alike_said(pdf, runs), 0
    if not any(True in v.values() for v in said.values()):
        return 0
    for p, lines in _alike(pages, pdfpage.open_pdf(pdf)).items():
        for e, lv in lines:
            if (said.get(str(p + 1)) or {}).get(_line(e)):
                e.update(text=_line(e), role=f"H{lv}")
                e.pop("label", None)
                e.pop("level", None)
                n += 1
    return n


def repeated(pages) -> int:
    """The same heading right after each of three or more sections ("Requirements" under every kind of licence) belongs
    to them: it goes one level below. Returns how many moved."""
    heads = [(e, re.sub(r"[\W_]+", "", _text(e)).lower(), int(e["role"][1])) for _, _, e in listed(pages)]
    n = 0
    for name, lv in dict.fromkeys((t, v) for _, t, v in heads if t and 1 < v < 6):
        at = [k for k, (_, t, _) in enumerate(heads) if t == name]
        if len(at) < 3 or at[0] == 0 or any(heads[k][2] not in (lv, lv + 1) or heads[k - 1][2] != lv for k in at) or len({heads[k - 1][1] for k in at}) < len(at):
            continue
        if any(heads[k][2] <= lv for a, b in zip(at, at[1:]) for k in range(a + 1, b - 1)):
            continue  # a round of equals: before, during, after
        for k in at:
            n += heads[k][2] == lv
            heads[k][0]["role"] = f"H{lv + 1}"
    return n


def below_sections(pages, pdf) -> int:
    """A page that opens in the middle of a section shows no parent, and its items are read as sections. Where all sections
    share a print that stands out (larger, or with a number or the time before them), and what is printed in another way stands right below them in some places and beside them in
    others, it belongs below them everywhere, and what is under it makes room. Returns how many changed."""
    from . import pdfpage
    heads = listed(pages)
    if len(heads) < 6:
        return 0
    doc = pdfpage.open_pdf(pdf)
    words = {p: _printed(doc[p]) for p in {p for p, _, _ in heads}}
    prints = [_print_of(e, doc[p], words[p]) for p, _, e in heads]
    level = [int(e["role"][1]) for _, _, e in heads]
    over = [next((j for j in range(k - 1, -1, -1) if level[j] < level[k]), None) for k in range(len(heads))]
    down, how = set(), _numbering([_text(e) for _, _, e in heads])
    for own in {st for st, lv in zip(prints, level) if st and lv > 1}:
        ks = [k for k, st in enumerate(prints) if st == own and level[k] > 1]
        if len(ks) < 3 or len({level[k] for k in ks}) > 1:
            continue
        at, marked = level[ks[0]], max(sum(bool(CLOCK.match(_text(heads[k][2]))) for k in ks), sum(how[k] is not None for k in ks)) >= max(3, .6 * len(ks))
        for st in {st for st in prints if st and st != own and (own[1] >= 1.05 * st[1] or marked)}:
            its = [k for k, x in enumerate(prints) if x == st and k > ks[0]]
            if sum(level[k] == at + 1 and over[k] in ks for k in its) >= 2:
                down |= {k for k in its if level[k] == at}
    new = list(level)
    moved = {prints[k] for k in down}
    for k in range(len(heads)):
        if k in down:
            new[k] = level[k] + 1
        elif over[k] is not None and new[over[k]] > level[over[k]]:
            # printed like the one above it, and unlike the items: they were one level read as two
            beside = prints[k] and prints[k] == prints[over[k]] and prints[k] not in moved
            new[k] = min(6, max(level[k], new[over[k]] + (not beside)))
    for (_, _, e), lv in zip(heads, new):
        e["role"] = f"H{lv}"
    return sum(a != b for a, b in zip(level, new))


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
    groups, title, like = {}, None, [_print_of(e, doc[p], words[p]) for p, _, e in heads]
    sections = [st for st, (_, _, e) in zip(like, heads) if e["role"] != "H1"]
    for k, (st, (p, _, e)) in enumerate(zip(like, heads)):
        if e["role"] == "H1":
            title = title or st
            # one read as a title, but printed as the sections are and the title is not, is a section
            if not (down and st and st != title and sections.count(st) >= 2):
                continue
        if st:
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
    # "A. Repairs" under "V. Procedures" is not made its equal by being printed like it
    how = _numbering([_text(e) for _, _, e in heads])
    for st, ks in list(groups.items()):
        kinds = {how[k] for k in ks}
        # (nor are "A. Repairs" and "B. Staff" judged with the unnumbered ones printed like them)
        if len(kinds - {None}) > 1 or down and len(kinds) > 1 and sum(how[k] is not None for k in ks) >= 2:
            del groups[st]
            for k in ks:
                groups.setdefault((*st, how[k]), []).append(k)
    part = [sum(e["role"] == "H1" for _, _, e in heads[:k + 1]) for k in range(len(heads))]  # under which title

    def leads(a, b):  # a heading of print a comes before one of print b in the same part
        first = {}
        for k in groups[a]:
            first.setdefault(part[k], k)
        return any(first.get(part[k], k) < k for k in groups[b])
    before, most = list(level), {}
    for st, ks in groups.items():
        ls = [level[k] for k in ks]
        top = max(dict.fromkeys(ls), key=lambda v: (ls.count(v), -v))
        # read at three levels, none of them the most: a print that comes this often still has one
        if len(ks) >= (2 if down else 4) and ls.count(top) >= (.51 if down else .75) * len(ks) or down and len(ks) >= 6:
            most[st] = top
    for st in sorted(most, key=lambda s: -s[1]):
        while down and most[st] < 6 and any(s[1] >= 1.03 * st[1] and most[s] == most[st] and leads(s, st) for s in most):
            most[st] += 1
        larger = [most[s] for s in most if s[1] >= 1.03 * st[1] and leads(s, st)]
        if down and larger:  # smaller print is one level down, however deep it was read
            most[st] = min(most[st], max(larger) + 1)
    for st, lv in most.items():
        for k in groups[st]:
            level[k] = lv
    for st in sorted(most, key=lambda s: groups[s][0]) if down else []:
        k = groups[st][0]
        if k and level[k] > level[k - 1] + 1:  # no room for the first at that level: all go where it fits, not it alone
            for j in groups[st]:
                level[j] = level[k - 1] + 1
    for (_, _, e), lv in zip(heads, level):
        e["role"] = f"H{lv}"
    return sum(a != b for a, b in zip(before, level))
