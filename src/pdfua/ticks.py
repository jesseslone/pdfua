"""Boxes and circles before the lines of a list that are only drawn: the model says which are marked, and they are heard."""
from __future__ import annotations

import base64
import json
import re
import unicodedata
from pathlib import Path

PROMPT = """The picture is a page. These lines of it stand in a list:

{lines}

A person who cannot see the page has to know which boxes are marked. For each line say what stands directly before its words: "marked" (a box or circle with a cross, a check mark or filled in), "empty" (a box or circle with nothing in it) or "none" (no box or circle: a bullet, a number, a dash, nothing).

Reply with JSON only: {{"1": "marked" or "empty" or "none", ...}}"""

SIGN = {"marked": "\u2612", "empty": "\u2610"}
_BOXES = set("\u2610\u2611\u2612\u25a1\u25a0\u25cb\u25cf\u25ef\u274f\u2750\u2751\u2752")


def _items(els) -> list:
    """The items of a page whose sign the reading leaves open: no label, or one that is a box or circle."""
    out = [e for e in els if e.get("role") == "LI" and str(e.get("text") or "").strip() and set(str(e.get("label") or "").strip()) <= _BOXES]
    return out if 2 <= len(out) <= 40 else []


def _texts(items) -> list:
    return [re.sub(r"\s+", " ", str(e["text"])).strip() for e in items]


def _signed(text, words) -> bool:
    """Whether the page's own text has a bullet or box before this item: then that is heard."""
    plain = lambda t: re.sub(r"[\W_]", "", t).lower()  # noqa: E731
    want = [x for t in text.split() if (x := plain(t))][:3]
    have = [(plain(w[4]), k) for k, w in enumerate(words) if plain(w[4])]
    for a in range(len(have) - len(want) + 1):
        if want and [t for t, _ in have[a:a + len(want)]] == want:
            k = have[a][1]
            before = words[k - 1] if k else None
            for t, near in ((words[k][4], True), (before[4] if before else "", before is not None and before[1] < words[k][3] and before[3] > words[k][1])):
                if near and t and unicodedata.category(t[0]) in ("So", "Sm", "Co", "Po", "Pd") and t[0] not in "\"'(&#@":
                    return True
    return False


def _file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_ticks.json"


def _saved(pdf, runs) -> dict:
    from .run_vlm import file_id
    try:
        got = json.loads(_file(pdf, runs).read_text())
        return dict(got["pages"]) if got.get("source") == file_id(pdf) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _ask(page, texts):
    """What stands before each line, when two answers agree in full; otherwise None."""
    from . import run_vlm
    ask = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(page.png(dpi=150)).decode()}},
           {"type": "text", "text": PROMPT.format(lines="\n".join(f"{i + 1}. {t[:120]}" for i, t in enumerate(texts)))}]
    said = []
    for _ in range(3):
        got = dict(re.findall(r'"(\d+)"\s*:\s*"(marked|empty|none)"', run_vlm.call(ask)[0] or ""))
        one = [got.get(str(i + 1)) for i in range(len(texts))]
        if None in one:
            continue
        if one in said:
            return one
        said.append(one)
    return None


def look(pdf, runs, pages, doc) -> list:
    """Ask about the pages with such items. Returns the pages (from 1) left without a clear answer."""
    import pikepdf

    from .run_vlm import file_id
    said, missed, out = _saved(pdf, runs), [], _file(pdf, runs)
    with pikepdf.open(pdf) as d:  # real check boxes say themselves whether they are checked
        fields = {n for n, p in enumerate(d.pages) for a in p.obj.get("/Annots") or [] if isinstance(a, pikepdf.Dictionary)
                  and "/Btn" in (str(a.get("/FT")), str((a.get("/Parent") or {}).get("/FT")))}
    for p, els in enumerate(pages):
        texts = _texts(_items(els))
        if not texts or p in fields or (said.get(str(p + 1)) or {}).get("lines") == texts:
            continue
        words = doc[p].words()
        if any(_signed(t, words) for t in texts):
            continue
        try:
            got = _ask(doc[p], texts)
        except Exception:  # noqa: BLE001 - an extra: the list is heard without them, and when the model is down the rest is not asked
            missed.append(p + 1)
            break
        if got is None:
            missed.append(p + 1)
            continue
        said[str(p + 1)] = {"lines": texts, "before": got}
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps({"source": file_id(pdf), "pages": said}, ensure_ascii=False))
        tmp.replace(out)
    return missed


def apply(pdf, runs, pages) -> list:
    """Give the items their signs. Returns [(page from 1, line)] of those heard as marked."""
    marked = []
    for p, one in _saved(pdf, runs).items():
        items = _items(pages[int(p) - 1]) if int(p) <= len(pages) else []
        if not items or _texts(items) != one.get("lines"):
            continue
        if sum(was in SIGN for was in one["before"]) < 2:
            continue  # one alone is more likely a line to sign on, or a round bullet
        for e, was in zip(items, one["before"]):
            if was in SIGN:
                e["label"], e["_drawn"] = SIGN[was], True
                if was == "marked":
                    marked.append((int(p), str(e["text"])))
    return marked
