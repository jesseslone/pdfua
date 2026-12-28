"""A folded leaflet lies open in its file: the front cover is often the last panel of its sheet, or a middle one. The model says
where a reader begins; the panels are found by where things stand, and each is read to its end, the cover first."""
from __future__ import annotations

import base64
import json
import random
import re
from collections import Counter
from pathlib import Path

PROMPT = """The picture is one side of a sheet, lying open: perhaps a folded leaflet, perhaps an ordinary page set in columns. It has these parts, each given a name here that says nothing about its place:

{parts}

A person who cannot see the sheet hears the parts one after another. In which order would a sighted reader take them, first to last? The front cover of a folded leaflet is what a reader sees first, wherever it lies on the open sheet; the rest follow as the leaflet is opened, from left to right. On a page that is no folded leaflet the columns simply follow from left to right, and a picture, notice or advertisement at the side is no cover.

Reply with JSON only: {{"order": ["name", "name", ...]}}"""
KINDS = """The picture is one side of a sheet, lying open. Its parts stand side by side. From left to right they begin with:

{parts}

If the sheet is folded to a leaflet, one part can be its front cover; the others are full of text or give addresses. Look at each part by itself and say what it is:
- "cover": what a person sees first when they pick the folded leaflet up: what it is about, or whom it is for, in a few words, with a logo, seal or picture, and no text to read
- "text": sections, lists or paragraphs to read, with or without a picture
- "contact": addresses, phone numbers or links, or a space for a mailing label
- "notice": an advertisement or announcement of something else than the rest of the sheet is about, such as an event or a sale
- "other": none of these

Reply with JSON only, one entry for each of the {n} parts: {{"1": "...", "2": "...", ...}}"""
NAMES = ["fern", "copper", "otter", "violet", "marble", "cedar", "linen", "amber"]
MOST_PAGES = 4
MOST_WORDS = 40  # on a cover: a name, whom it is for, perhaps an address


def _box(e):
    b = e.get("bbox")
    ok = isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[2] > b[0] and b[3] > b[1]
    return b if ok else None


def panels(els, page):
    """(what runs across the top, [each panel from left to right]) of a page that is wider than high, as places in `els`; None
    where it has no panels: something runs across the middle, or a thing has no place."""
    if page.rect.width < 1.15 * page.rect.height or not els:
        return None
    boxes = [_box(e) for e in els]
    if None in boxes:
        return None
    across = [b for b in boxes if b[2] - b[0] > 480]
    # an inner title stands beside the line that runs across: what is no lower than it belongs with it
    foot = max((b[3] for b in across), default=0)
    if foot > 250:
        return None
    top = [k for k, b in enumerate(boxes) if b[3] <= foot + 5]
    groups = []  # [left, right, places]
    for k in sorted(set(range(len(els))) - set(top), key=lambda k: boxes[k][0]):
        b = boxes[k]
        if groups and b[0] < groups[-1][1] + 3:
            groups[-1][1] = max(groups[-1][1], b[2])
            groups[-1][2].append(k)
        else:
            groups.append([b[0], b[2], [k]])
    if not 2 <= len(groups) <= 4 or any(r - x > 520 for x, r, _ in groups):
        return None
    return top, [sorted(ks) for *_, ks in groups]


def _said(e) -> str:
    return re.sub(r"\s+", " ", str(e.get("text") or e.get("alt") or "")).strip()


def _begins(els, groups) -> list:
    """What each panel holds, to name it in the question."""
    out = []
    for ks in groups:
        said = [s for k in sorted(ks, key=lambda k: _box(els[k])[1]) if (s := _said(els[k]))][:3]
        out.append(" / ".join(s[:60] for s in said) or "a picture")
    return out


def _spans(els, groups) -> list:
    return [[min(_box(els[k])[0] for k in ks), max(_box(els[k])[2] for k in ks)] for ks in groups]


def _same(said, els, groups) -> bool:
    """Whether an answer was given for these panels: by their places, for other steps may change their words."""
    now, then = _spans(els, groups), (said or {}).get("panels") or []
    return len(now) == len(then) and all(a[0] < (b[0] + b[1]) / 2 < a[1] for a, b in zip(now, then))


def _file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_leaflet.json"


def _saved(pdf, runs) -> dict:
    from .run_vlm import file_id
    try:
        got = json.loads(_file(pdf, runs).read_text())
        return dict(got["pages"]) if got.get("source") == file_id(pdf) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _ask(page, begins) -> int:
    """The part a reader takes first, from 1: most of up to five answers begin with it, or some do and
    the model twice calls it the cover when asked what each part is; otherwise 0. Each time the parts have other names and are
    listed in another order, so that neither tells the model where to begin."""
    from . import run_vlm
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(page.png(dpi=100)).decode()}}
    first = Counter()
    for k in range(5):
        dice = random.Random(f"{k} {begins}")  # the same file is asked the same way again
        names, order = dice.sample(NAMES, len(begins)), list(range(len(begins)))
        dice.shuffle(order)
        text = PROMPT.format(parts="\n".join(f"- {names[n]}: begins with {begins[n]}" for n in order))
        got = re.findall(r'"order"\s*:\s*\[\s*"(\w+)"', run_vlm.call([image, {"type": "text", "text": text}])[0] or "")
        first[names.index(got[-1]) + 1 if got and got[-1] in names else 0] += 1
        n, times = first.most_common(1)[0]
        if times == 3:
            break
    if times == 3 and n > 1 or not any(k > 1 for k in first):
        return n if times == 3 else 0
    said = set()
    for _ in range(2):
        text = KINDS.format(n=len(begins), parts="\n".join(f"{k + 1}. {t}" for k, t in enumerate(begins)))
        kinds = dict(re.findall(r'"(\d)"\s*:\s*"(\w+)"', run_vlm.call([image, {"type": "text", "text": text}])[0] or ""))
        covers = [int(k) for k, v in kinds.items() if v == "cover"]
        if len(covers) != 1 or covers[0] < 2 or not first[covers[0]]:
            return 0
        said.add(covers[0])
    return said.pop() if len(said) == 1 else 0


def look(pdf, runs, pages, doc) -> list:
    """Ask, page by page, until the cover is found. Returns the pages (from 1) left without an answer."""
    from .run_vlm import file_id
    if len(pages) > MOST_PAGES:
        return []
    said, out = _saved(pdf, runs), _file(pdf, runs)
    for p, els in enumerate(pages):
        got = panels(els, doc[p])
        if not got:
            continue
        if not _same(said.get(str(p + 1)), els, got[1]):
            try:
                n = _ask(doc[p], _begins(els, got[1]))
                # what stands on the left is first anyway; and a part to read through is no cover
                cover = n if n > 1 and sum(len(str(els[k].get("text") or "").split()) for k in got[1][n - 1]) <= MOST_WORDS else 0
            except Exception:  # noqa: BLE001 - an extra: the page is read in the order it was given
                return [p + 1]
            said[str(p + 1)] = {"panels": _spans(els, got[1]), "cover": cover}
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps({"source": file_id(pdf), "pages": said}, ensure_ascii=False))
            tmp.replace(out)
        if said[str(p + 1)]["cover"]:
            break
    return []


def apply(pdf, runs, pages) -> int:
    """Put the pages of a folded leaflet in the order they are read. Returns how many changed."""
    from . import pdfpage
    said = {int(p): one for p, one in _saved(pdf, runs).items() if one.get("cover")}
    if not said:
        return 0
    doc = pdfpage.open_pdf(pdf)
    got = [panels(els, doc[p]) for p, els in enumerate(pages)]
    covers = {p: one["cover"] - 1 for p, one in said.items() if p <= len(pages) and got[p - 1] and _same(one, pages[p - 1], got[p - 1][1])}
    if not covers:
        return 0
    n = 0
    for p, els in enumerate(pages):
        if not got[p]:
            continue
        top, groups = got[p]
        if (c := covers.get(p + 1)) is not None:
            groups = [groups[c], *groups[:c], *groups[c + 1:]]
        new = [els[k] for k in [*top, *(k for ks in groups for k in ks)]]
        if any(a is not b for a, b in zip(new, els)):
            els[:] = new
            n += 1
    return n
