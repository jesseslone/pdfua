"""A second look at each page before it is tagged: what will be said, beside the picture of the page.

The first reading writes a page down; here the model sees the result as a listener will get it, item by
item, with the text that would stay silent, and says what stands in the wrong place, what must not be
silent and what should be. It only points at numbered items: no wording comes from this step. Plain
code refuses what the document itself disproves. The answers are saved next to the page readings.
"""
from __future__ import annotations

import collections
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import pdfpage

DPI = 110
MAX_MOVES = 4  # more than this on one page is a misunderstanding, not a correction

PROMPT = """The picture is one page of a PDF. Below is what a screen reader will read aloud on this page, item by item in this order, and what it will keep silent. Long text is shortened with "...".

READ ALOUD, in this order:
{items}

KEPT SILENT:
{silent}

Someone who cannot see the page hears only the first list. Compare both lists with the picture:
- "say": a silent text that is content of this page, such as a title, a label over a box, a note, a caption. Page numbers, running headers and footers, watermarks and line numbers are rightly silent.
- "move": an item that is read in the wrong place: it interrupts another passage, or comes away from what it belongs to. Boxes, captions and footnotes may stand before or after the main text; leave them.
- "hush": an item read aloud that is only a page number or a running header or footer.
Most pages need no change. Report only what you are sure of.

First compare in a few short sentences. Then end with ONLY this JSON: {{"say": [{{"silent": "S1", "before": item number}}], "move": [{{"item": number, "before": item number}}], "hush": [item number]}}. Use empty lists where nothing is wrong; "before": 0 means at the end of the page."""

_NAMES = {"LI": "list item", "P": "paragraph", "Caption": "caption", "Note": "footnote", "Formula": "formula", "Title": "title"}


def _file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_look.json"


def _text(e) -> str:
    from .tag import text_of
    return re.sub(r"\s+", " ", text_of(e)).strip()


def _silent(e) -> bool:
    return str(e.get("role")).lower() == "artifact"


def _show(e) -> str:
    if e.get("role") == "Table":
        rows = [x if isinstance(x, list) else [x] for x in e.get("rows") or []]
        return "[table] " + " // ".join(" | ".join(str(c)[:30] for c in r) for r in rows[:5]) + (f" // ... {len(rows)} rows" if len(rows) > 5 else "")
    t = _text(e)
    if e.get("role") == "Figure":
        return "[picture] " + (str(e.get("alt") or "") or t)[:120]
    return f"[{_NAMES.get(str(e.get('role'))) or 'heading ' + str(e.get('role'))[1:]}] {t if len(t) <= 200 else t[:130] + ' ... ' + t[-60:]}"


def _lists(els):
    return [e for e in els if not _silent(e)], [e for e in els if _silent(e) and _text(e)]


def _key(els) -> list:
    """What the answer was given for: it is used for exactly this page only."""
    return [("S " if _silent(e) else "") + _show(e)[:80] for e in els]


def parse(reply, n, m):
    """{say: [[silent, before]], move: [[item, before]], hush: [item]}, counted from 0, before None for the
    end; None when there is no usable answer. What names no item of the lists is left out."""
    s, o = reply or "", None
    for at in re.finditer(r"\{", s):  # the last object with these keys; talk may stand before and after it
        try:
            x = json.JSONDecoder().raw_decode(s, at.start())[0]
        except ValueError:
            continue
        o = x if {"say", "move", "hush"} & set(x) else o
    if o is None:
        return None

    def num(v, top):
        v = re.fullmatch(r"\s*S?(\d+)\s*", str(v))
        return int(v[1]) - 1 if v and 0 < int(v[1]) <= top else None

    def pairs(k, name, top):
        out = []
        for x in o.get(k) if isinstance(o.get(k), list) else []:
            if isinstance(x, dict) and (i := num(x.get(name), top)) is not None and str(x.get("before", "")).strip().isdigit():
                out.append([i, num(x["before"], n)])
        return out
    hush = [i for x in (o.get("hush") if isinstance(o.get("hush"), list) else []) if (i := num(x, n)) is not None]
    return {"say": pairs("say", "silent", m), "move": pairs("move", "item", n), "hush": hush}


def ask(png, els):
    from .review import _call
    items, silent = _lists(els)
    text = PROMPT.format(items="\n".join(f"{i + 1}. {_show(e)}" for i, e in enumerate(items)),
                         silent="\n".join(f"S{i + 1}. {_text(e)[:150]}" for i, e in enumerate(silent)) or "(nothing)")
    for _ in range(2):
        if (got := parse(_call(png, text), len(items), len(silent))) is not None:
            return got
    return None


def look(pdf, runs, pages, doc, workers=8, progress=None) -> list:
    """Ask about every page not asked yet; each answer is saved as it comes. Returns the pages (from 1)
    that got no answer. When the model has stopped answering, the rest are not asked."""
    from .run_vlm import file_id
    out, src = _file(pdf, runs), file_id(pdf)
    try:
        saved = json.loads(out.read_text())
        saved = saved if saved.get("source") == src else {}
    except (OSError, ValueError):
        saved = {}
    saved = {"source": src, "pages": saved.get("pages") or {}}

    def one(p):
        old = saved["pages"].get(str(p + 1))
        if old and old["key"] == _key(pages[p]):
            return p, None
        if len(down) >= 2:
            return p, None
        try:
            got = ask(doc[p].png(dpi=DPI), pages[p])
            down.clear()
            return p, got
        except Exception:  # noqa: BLE001 - a second look is an extra: the page stands as it was read
            down.append(p)
            return p, None
    down = []  # failed calls in a row
    todo, missed = [p for p, els in enumerate(pages) if len(_lists(els)[0]) + len(_lists(els)[1]) > 1], []
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for p, got in ex.map(one, todo):
            if got is not None:
                saved["pages"][str(p + 1)] = {"key": _key(pages[p]), **got}
                tmp = out.with_suffix(".tmp")
                tmp.write_text(json.dumps(saved, ensure_ascii=False))
                tmp.replace(out)
            if (saved["pages"].get(str(p + 1)) or {}).get("key") != _key(pages[p]):
                missed.append(p + 1)
            if progress:
                progress(p + 1, len(pages))
    return missed


def _flat(e) -> str:
    return re.sub(r"[\W\d_]", "", _text(e)).lower()


def _page_number(e) -> bool:
    # (a bare number of four digits can be a year; one with a sign or a comma is an amount)
    t = re.sub(r"^[\s|.()\[\]–—-]+|[\s|.()\[\]–—-]+$", "", _text(e).lower())
    return bool(re.fullmatch(r"\d{1,3}|(page|p\.?|side|seite)\s*\d{1,4}|((page|p\.?|side|seite)\s*)?\d{1,4}\s*(of|/|af|von)\s*\d{1,4}", t))


def _own_number(e, p, pages) -> bool:
    """A page number, and this page's: it says "page", or it counts on with the pages. "911" and "12/31" do not."""
    def first(x):
        return int(re.search(r"\d+", _text(x))[0]) if _page_number(x) else None
    if not _page_number(e):
        return False
    if re.search(r"[a-z]", _text(e).lower()) or first(e) == p + 1:
        return True
    return any(first(x) == first(e) + q - p for q, els in enumerate(pages) if q != p for x in els if len(_text(x)) < 20)


def _exact(e) -> str:
    """The words and figures of a header or footer without its page number: amounts and dates count."""
    return re.sub(r"[\W_]", "", re.sub(r"\b(page|side|seite)\s*\d+(\s*(of|af|von|/)\s*\d+)?", "", _text(e).lower()))


def _runs(e, p, vocab) -> bool:
    """A header or footer made of words another page has too: it was read there (its page number or a
    reading slip makes it look new)."""
    said = re.findall(r"[^\W\d_]{2,}", _text(e).lower())
    return any(sum(w in v for w in said) >= 0.8 * len(said) for q, v in enumerate(vocab) if q != p)


def _box(e):
    b = e.get("bbox")
    ok = isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[2] > b[0] and b[3] > b[1]
    return b if ok else None


def _way(els) -> float:
    """How far the eye travels over the page when it takes these items in this order: from the foot of
    each to the head of the next. Items without a box are passed over."""
    bs = [b for e in els if (b := _box(e))]
    return sum(abs(b[0] - a[0]) + abs(b[1] - a[3]) for a, b in zip(bs, bs[1:]))


def _printed(e, words) -> bool:
    """Whether a silent text stands on the page; a logo's description does not. On a scan nobody can tell."""
    said = [w for w in re.findall(r"\w+", _text(e).lower()) if len(w) > 1]
    return not words or not said or sum(w in words for w in said) >= 0.7 * len(said)


def apply(pdf, runs, pages) -> list:
    """Correct the pages with the saved answers. Returns [(page, what, text)] of what was changed."""
    try:
        saved = json.loads(_file(pdf, runs).read_text())["pages"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    seen = collections.Counter(t for els in pages for t in {_flat(e) for e in els if len(_text(e)) < 200})
    same = collections.Counter(t for els in pages for t in {_exact(e) for e in els if len(_text(e)) < 200})
    vocab = [set(re.findall(r"[^\W\d_]{2,}", " ".join(_text(e) for e in els).lower())) for els in pages]
    changed, words = [], {}
    if any(x.get("say") for x in saved.values()):
        with pdfpage.open_pdf(pdf) as d:
            words = {p: set(re.findall(r"\w+", d[p].text().lower())) for p in range(len(d)) if (saved.get(str(p + 1)) or {}).get("say")}
    for p, els in enumerate(pages):
        got = saved.get(str(p + 1))
        if not got or got.get("key") != _key(els):
            continue
        items, silent = _lists(els)

        def put(e, before):
            if any(x is e for x in els):
                els.pop(next(i for i, x in enumerate(els) if x is e))
            els.insert(next((i for i, x in enumerate(els) if before is not None and x is items[before]), len(els)), e)
        for i, before in got["say"]:
            e = silent[i]
            if len(_flat(e)) < 3 or seen[_flat(e)] > 1 or _page_number(e) or p and _runs(e, p, vocab):
                continue
            if not _printed(e, words.get(p)):
                continue
            e["role"] = "P"
            e.pop("kind", None)
            put(e, before)
            changed.append((p + 1, "say", _text(e)[:80]))
        moves = [(i, b) for i, b in got["move"] if i != b and (i + 1 != b if b is not None else i + 1 < len(items))
                 and items[i].get("role") != "Note" and not re.match(r"[⁰¹²³⁴-⁹*†‡]", _text(items[i]))]
        for i, before in moves if len(moves) <= min(MAX_MOVES, max(1, len(items) // 3)) else []:
            old, now = list(els), _way([e for e in els if not _silent(e)])
            put(items[i], before)
            if _box(items[i]) is None or _way([e for e in els if not _silent(e)]) > now - 20:
                els[:] = old  # no nearer to its neighbours there than here
                continue
            changed.append((p + 1, "move", _text(items[i])[:80]))
        for i in got["hush"]:
            e = items[i]
            edge = (b := _box(e)) is None or b[3] < 120 or b[1] > 880
            if e.get("role") in ("P", "Caption", "Note") and len(_text(e)) < 200 and edge \
                    and (_own_number(e, p, pages) or not re.search(r"\w", _text(e).replace("_", "")) or p and same[_exact(e)] > 1):
                e["role"] = "Artifact"
                changed.append((p + 1, "hush", _text(e)[:80]))
    return changed
