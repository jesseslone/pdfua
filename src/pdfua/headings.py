"""One look at all the headings of a document together.

Pages are read one at a time, so the level of a heading can drift from page to page. Here the model
sees the whole list as text (no images), with each heading's page, print size and weight, and settles
the outline. The answer is saved next to the page readings. It can only change levels: the model also
marks lines it thinks are not headings, but it is wrong about those too often, so they keep their
level. An answer that does not cover the list exactly is not used. Short documents are left as read:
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
    return (max(size, key=size.get) if n else None), bool(n and bold > n / 2)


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
    spans = [doc[p].styled_words() if any(q == p for q, _, _ in heads) else [] for p in range(len(pages))]
    sizes = {}
    for sp in spans:
        for t, s, *_ in sp:
            sizes[s] = sizes.get(s, 0) + len(t)
    body = max(sizes, key=sizes.get) if sizes else "?"
    lines = []
    for k, (p, i, e) in enumerate(heads):
        s, b = _style(doc[p], e, spans[p])
        nxt = next((x for x in pages[p][i + 1:] if str(x.get("role")).lower() != "artifact"), {})
        after = _text(nxt)[:60] or ("(table)" if nxt.get("role") == "Table" else "(picture)" if nxt.get("role") == "Figure" else "")
        lines.append(f"{k + 1}. H{e['role'][1]} | p{p + 1} | {f'{s} pt' if s else 'size unknown'}{', bold' if b else ''} | "
                     f"{texts[k][:140]} | {nxt.get('role') or 'end of page'}: {after}")
    t0 = time.time()
    for _ in range(2):
        reply, usage = run_vlm.call([{"type": "text", "text": PROMPT.format(body=body, lines="\n".join(lines))}])
        levels = parse(reply, len(heads))
        if levels:
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps({"source": src, "secs": round(time.time() - t0, 1), "usage": usage,
                                       "texts": texts, "levels": levels}))
            tmp.replace(out)
            return True
    return False


def parse(reply, n):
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
    return levels if sum(v > 0 for v in levels) >= n / 3 else None  # an answer that empties the outline is not trusted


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
    changed = 0
    for (_, _, e), lv in zip(heads, levels):
        role = f"H{lv}" if lv else e["role"]
        changed += role != e["role"]
        e["role"] = role
    return changed
