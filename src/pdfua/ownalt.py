"""Descriptions of pictures that came with a file: when its tags are replaced, what a person wrote is kept."""
from __future__ import annotations

import base64
import copy
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pikepdf

PROMPT = """The first picture is one page of a document, the second is a picture cut from that page. The document came with this description of the picture, for people who cannot see it:

"{alt}"

Was this description written for this picture? It may be short, plain or wrong in a detail, may cover only a part, and may give names, places or a purpose that cannot be seen.

- "yes": it was.
- "partly": it names some of what the picture shows, but details are wrong or missing.
- "no": it is about something else altogether; nothing it names is in the picture.

Reply with JSON only: {{"fits": "yes"}}, {{"fits": "partly"}} or {{"fits": "no"}}"""

# what programs put in by themselves
_MADE_UP = re.compile(r"description (automatically )?generated|\.(png|jpe?g|gif|bmp|tiff?|svg|emf|wmf|eps|ai|psd|pdf)\s*$|"
                      r"^\W*(figure|image|picture|photo|graphic|logo|icon|object|shape|diagram|chart|text ?box|group)?[\s\d_.:-]*$|"
                      r"^\W*(https?:|file:|[a-z]:\\)\S*$|\ufffd", re.I)


def written(alt) -> str:
    """The description, tidied, when a person seems to have written it; otherwise empty."""
    t = re.sub(r"[\s\x00-\x1f]+", " ", str(alt or "")).strip()
    return "" if _MADE_UP.search(t) or len(re.findall(r"[^\W\d_]{2,}", t)) < 2 else t


def collect(path, rects) -> dict:
    """{page from 0: [(box in page space or None, description)]} of the tagged pictures of a file."""
    from .repair import _content_census, _mcids, _role_map, _std, _walk
    from .pdfpage import Rect
    out = {}
    with pikepdf.open(path) as pdf:
        if "/StructTreeRoot" not in pdf.Root:
            return out
        rm, pidx = _role_map(pdf), {p.objgen: i for i, p in enumerate(pdf.pages)}
        own = [(e, t) for e, _ in _walk(pdf.Root.StructTreeRoot) if _std(e, rm) == "Figure" and (t := written(e.get("/Alt")))]
        if not own:
            return out
        drawn = _content_census(path)[1]
        for e, t in own:
            refs = [(pidx[g], m) for g, m in _mcids(e) if g in pidx]
            pno = refs[0][0] if refs else pidx.get(e.Pg.objgen) if "/Pg" in e else None
            if pno is None:
                continue
            a = e.get("/A")
            box = next(([float(v) for v in x.BBox] for x in (a if isinstance(a, pikepdf.Array) else [a])
                        if isinstance(x, pikepdf.Dictionary) and "/BBox" in x), None)
            if box is None and (bs := [b for p, m in refs if p == pno and (b := drawn[p].get(m))]):
                box = [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)]
            out.setdefault(pno, []).append((Rect(*box) * rects[pno].matrix if box else None, t))
    return out


def _shared(a, b) -> float:
    """How much of the larger of two boxes both cover."""
    w, h = min(a.x1, b.x1) - max(a.x0, b.x0), min(a.y1, b.y1) - max(a.y0, b.y0)
    big = max(a.width * a.height, b.width * b.height)
    return w * h / big if w > 0 and h > 0 and big else 0.0


def _away(a, b):
    """The distance between the middles of two boxes; None when they are too far apart, or too unlike in size,
    to be the same picture."""
    d = ((a.x0 + a.x1 - b.x0 - b.x1) ** 2 + (a.y0 + a.y1 - b.y0 - b.y1) ** 2) ** 0.5 / 2
    big = sorted((max(a.width, a.height), max(b.width, b.height)))
    return d if d <= big[1] <= 72 and big[0] * 2.5 >= big[1] else None


_PLAIN = set("""a an and are as at by for from has have in into is it its near of on or over shows showing that the their this to with
    image picture photo photograph icon graphic illustration logo representing depicting titled containing person people""".split())


def _alike(a, b) -> int:
    """How many telling words two descriptions share."""
    words = [{w[:5] for w in re.findall(r"[^\W\d_]{3,}", t.lower()) if w not in _PLAIN} for t in (a, b)]
    return len(words[0] & words[1])


def _file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_alts.json"


def _key(p, e, alt) -> str:
    return f"{p + 1} {e.get('bbox')} {alt}"


def _answers(pdf, runs) -> dict:
    from .run_vlm import file_id
    try:
        saved = json.loads(_file(pdf, runs).read_text())
        return dict(saved["fits"]) if saved.get("source") == file_id(pdf) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def misfits(pdf, runs) -> set:
    """The descriptions the model said belong to another picture, as `keep` wants them."""
    return {k for k, fits in _answers(pdf, runs).items() if fits is False}


def _image(png) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def cut(page, r) -> bytes:
    """What stands in r on the page, as a PNG."""
    from PIL import Image
    img = Image.open(io.BytesIO(page.png(dpi=150)))
    sc = img.width / page.rect.width
    part = img.crop((max(0, int(r.x0 * sc) - 6), max(0, int(r.y0 * sc) - 6), min(img.width, int(r.x1 * sc) + 6), min(img.height, int(r.y1 * sc) + 6)))
    buf = io.BytesIO()
    part.save(buf, format="PNG")
    return buf.getvalue()


def _ask(page, r, alt):
    from . import run_vlm
    whole, part, said = page.png(dpi=100), cut(page, r), []
    for _ in range(3):
        reply, _usage = run_vlm.call([_image(whole), _image(part), {"type": "text", "text": PROMPT.format(alt=alt)}])
        if got := re.findall(r'"fits"\s*:\s*"(yes|partly|no)"', reply or ""):
            if got[-1] != "no":
                return True
            said.append("no")
            if len(said) == 2:  # what a person wrote is not set aside on one answer
                return False
    return None


def look(pdf, runs, pages, doc, workers=8) -> list:
    """Ask whether each description that would be kept fits its picture. Returns the pages (from 1) left without an
    answer: their descriptions stand."""
    from .run_vlm import file_id
    from .tag import rect_of
    new = copy.deepcopy(pages)
    if not keep(pdf, new, list(doc))[0]:
        return []
    fits = _answers(pdf, runs)
    todo = [(p, e, r) for p, els in enumerate(new) for was, e in zip(pages[p], els)
            if e.get("role") == "Figure" and was.get("alt") and e.get("alt") != was["alt"] and (r := rect_of(e, doc[p])) is not None
            and r.width > 1 and r.height > 1 and _key(p, e, e["alt"]) not in fits]
    down = []  # failed calls in a row: when the model has stopped answering, the rest are not asked

    def one(x):
        if len(down) >= 2:
            return x, None
        try:
            got = _ask(doc[x[0]], x[2], x[1]["alt"])
            down.clear()
            return x, got
        except Exception:  # noqa: BLE001 - an extra: the description stands
            down.append(x)
            return x, None
    missed, out = [], _file(pdf, runs)
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for (p, e, _), got in ex.map(one, todo):
            if got is None:
                missed.append(p + 1)
                continue
            fits[_key(p, e, e["alt"])] = got
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps({"source": file_id(pdf), "fits": fits}, ensure_ascii=False))
            tmp.replace(out)
    return sorted(set(missed))


def keep(path, pages, rects, wrong=(), swapped=None) -> tuple:
    """Give the pictures the model found the descriptions the file had for them: (number kept,
    [(page, description)] whose picture was not found). Those in `wrong` are not used; they are added to `swapped`."""
    from .tag import rect_of
    kept, left = 0, []
    try:
        own = collect(path, rects)
    except Exception:  # noqa: BLE001 - tags too broken to read: the model's descriptions stand
        return 0, []
    for p, mine in own.items():
        figs = [(e, r) for e in pages[p] if e.get("role") == "Figure" and (r := rect_of(e, rects[p])) is not None]
        before = [e.get("alt") for e, _ in figs]
        pairs = sorted(((_shared(b, r), i, j) for i, (b, _) in enumerate(mine) if b for j, (_, r) in enumerate(figs)), reverse=True)
        used, gone = set(), set()
        for s, i, j in pairs:
            if s >= 0.4 and i not in used and j not in gone:
                figs[j][0]["alt"] = mine[i][1]
                used.add(i)
                gone.add(j)
        # several read as one picture are all said with it
        for j, (e, r) in enumerate(figs):
            inside = [i for i, (b, _) in enumerate(mine) if b and i not in used and j not in gone
                      and r.x0 - 9 <= b.x0 and b.x1 <= r.x1 + 9 and r.y0 - 9 <= b.y0 and b.y1 <= r.y1 + 9]
            if 2 <= len(inside) <= 12:
                e["alt"] = " ".join(mine[i][1].rstrip(". ") + "." for i in inside[:-1]) + " " + mine[inside[-1]][1]
                used.update(inside)
                gone.add(j)
        # a small one is read a little off its place: the nearest of about its size, when that is so both ways
        away = {(i, j): d for i, (b, _) in enumerate(mine) if b and i not in used for j, (_, r) in enumerate(figs)
                if j not in gone and (d := _away(b, r)) is not None}
        for (i, j), d in away.items():
            if d == min(v for (a, _), v in away.items() if a == i) == min(v for (_, c), v in away.items() if c == j):
                figs[j][0]["alt"] = mine[i][1]
                used.add(i)
                gone.add(j)
        # the rest are known by what they say, when no other picture says nearly as much of it
        says = {(i, j): _alike(mine[i][1], str(figs[j][0].get("alt") or "")) for i in range(len(mine)) if i not in used
                for j in range(len(figs)) if j not in gone}
        for (i, j), n in says.items():
            if n >= 3 and all(v < n for (a, c), v in says.items() if (a == i) != (c == j)):
                figs[j][0]["alt"] = mine[i][1]
                used.add(i)
                gone.add(j)
        rest = [i for i in range(len(mine)) if i not in used]
        if len(mine) == len(figs) == len(rest) == 1 and mine[0][0] is None:  # one picture, one description
            figs[0][0]["alt"] = mine[0][1]
            used, rest = {0}, []
        for was, (e, _) in zip(before, figs):
            if was and e["alt"] != was and _key(p, e, e["alt"]) in wrong:
                used -= {i for i in used if mine[i][1].rstrip(". ") in e["alt"]}
                if swapped is not None:
                    swapped.append((p + 1, e["alt"]))
                e["alt"] = was
        kept += len(used)
        left += [(p + 1, mine[i][1]) for i in rest]
    return kept, left
