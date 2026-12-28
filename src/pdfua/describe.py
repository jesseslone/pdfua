"""A picture the reading left without a description is asked about by itself: "Figure" tells a listener nothing."""
from __future__ import annotations

import copy
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROMPT = """The first picture is one page of a document, the second is a picture cut from that page. It has no description yet for people who cannot see it. Write one: what it shows and what it is there for on this page, in one short sentence, in English. Of a logo, seal or signature say only what it is and whose. Name a person, place or organization only when the page does. Do not guess, and do not begin with "This image shows": the listener is told that it is a picture.

Reply with JSON only: {"alt": "..."}"""

_NAME = r"(?:the\s+)?[A-Z(][^.;:]*?"  # whose it is: a name
_LOOKS = r"\s*,?\s+(?:featuring|showing|depicting|displaying|consisting of|with|in (?:\w+ )?ink)\b.*"
_WHOSE = re.compile(rf"((?:(?:[Tt]he |[Oo]fficial )*(?:[Ll]ogo|[Ss]eal|[Ee]mblem)|(?:[Hh]andwritten )?[Ss]ignature) (?:of|for) {_NAME}"
                    rf"|(?:The )?[A-Z][\w&'’.-]*(?: (?:[A-Z(][\w&'’.()-]*|of|the|and|for|&))* (?:logo|seal|emblem)){_LOOKS}", re.S)


def short(pages) -> int:
    """Of a logo, seal or signature a listener wants to know whose it is, not how it looks. Returns how many were cut."""
    n = 0
    for e in (e for els in pages for e in els):
        if e.get("role") == "Figure" and (m := _WHOSE.fullmatch(str(e.get("alt") or "").strip())):
            e["alt"] = m[1]
            n += 1
    return n


def _file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_described.json"


def _key(p, e) -> str:
    return f"{p + 1} {e.get('bbox')}"


def _saved(pdf, runs) -> dict:
    from .run_vlm import file_id
    try:
        got = json.loads(_file(pdf, runs).read_text())
        return dict(got["said"]) if got.get("source") == file_id(pdf) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _bare(e) -> bool:
    from .ownalt import written
    return e.get("role") == "Figure" and not written(e.get("alt")) and not written(e.get("text"))


def _ask(page, r):
    from . import run_vlm
    from .ownalt import _image, cut
    ask = [_image(page.png(dpi=100)), _image(cut(page, r)), {"type": "text", "text": PROMPT}]
    for _ in range(2):
        got = re.findall(r'"alt"\s*:\s*("(?:[^"\\]|\\.)*")', run_vlm.call(ask)[0] or "")
        try:
            said = " ".join(json.loads(got[-1], strict=False).split()) if got else ""
        except ValueError:
            continue
        if 2 <= len(said.split()) <= 60:
            return said
    return None


def look(pdf, runs, pages, doc, workers=8) -> list:
    """Ask about each picture that would be heard without a description. Returns the pages (from 1) left without an answer."""
    from . import ownalt
    from .run_vlm import file_id
    from .tag import rect_of
    new = copy.deepcopy(pages)
    if any(map(_bare, (e for els in new for e in els))):
        ownalt.keep(pdf, new, list(doc))  # the file may bring one itself
    said, out = _saved(pdf, runs), _file(pdf, runs)
    todo = [(p, e, r) for p, els in enumerate(new) for e in els if _bare(e) and (r := rect_of(e, doc[p])) is not None
            and r.width > 1 and r.height > 1 and _key(p, e) not in said]
    down = []  # failed calls in a row: when the model has stopped answering, the rest are not asked

    def one(x):
        if len(down) >= 2:
            return x, None
        try:
            got = _ask(doc[x[0]], x[2])
            down.clear()
            return x, got
        except Exception:  # noqa: BLE001 - an extra: the file is still tagged
            down.append(x)
            return x, None
    missed = []
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for (p, e, _), got in ex.map(one, todo):
            if got is None:
                missed.append(p + 1)
                continue
            said[_key(p, e)] = got
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps({"source": file_id(pdf), "said": said}, ensure_ascii=False))
            tmp.replace(out)
    return sorted(set(missed))


def apply(pdf, runs, pages) -> int:
    """Give the pictures the descriptions saved for them. Returns how many got one."""
    said, n = _saved(pdf, runs), 0
    for p, els in enumerate(pages) if said else []:
        for e in els:
            if _bare(e) and (t := said.get(_key(p, e))):
                e["alt"] = t
                n += 1
    return n
