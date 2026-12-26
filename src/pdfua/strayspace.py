"""Spaces that split a word without showing.

Some layout programs draw the "\ufb01" of "Profile" with one font, step back, and draw " le" with the next:
the space lies on top of the letter and nobody sees it, but every reader says "Profi le". Such a space
is replaced by a move of the same width, so nothing on the page changes.
"""
from __future__ import annotations

import pikepdf
from pikepdf import Array, Dictionary, Operator, String


def _widths(font):
    """code -> width (/1000) of a simple font that lists them, else None"""
    if not isinstance(font, Dictionary) or font.get("/Subtype") not in ("/TrueType", "/Type1") or "/Widths" not in font:
        return None
    first, w = int(font.get("/FirstChar", 0)), [float(v) for v in font.Widths]
    return lambda c: w[c - first] if 0 <= c - first < len(w) else None


def _to_next(items, at, k):
    """How far the kerns after letter k of string `at` push the next letter (in text size); None when a
    space or nothing follows."""
    b, gap = bytes(items[at]), 0.0
    if k + 1 < len(b):
        return 0.0 if b[k + 1] != 32 else None
    for v in items[at + 1:]:
        if not isinstance(v, String):
            gap -= float(v) / 1000
        elif len(bytes(v)):
            return gap if bytes(v)[0] != 32 else None
    return None


def drop(pdf, page) -> int:
    """Take the stray spaces out of a page's text. Returns how many."""
    n, _ = _without(page, "q Q Tf Tc Tw TL Tz BT Tm T* ' \" Td TD Tj TJ")  # the text alone is quick to look at
    if n:
        n, out = _without(page, "")
        page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    return n


def _without(page, operators):
    """(how many stray spaces, the operators without them); operators: the ones to look at, or all."""
    fonts = (page.obj.get("/Resources") or {}).get("/Font") or {}
    known, out, n = {}, [], 0
    st = {"font": None, "size": 0.0, "Tc": 0.0, "Tw": 0.0, "Tz": 1.0, "TL": 0.0}
    stack = []
    x = lx = 0.0  # the pen and the start of the line, along the line, in text space
    end = by = None  # where the last visible letter ends (None when it is not on this line), and its font
    for operands, op in pikepdf.parse_content_stream(page, operators):
        o = str(op)
        if o == "q":
            stack.append(dict(st))
        elif o == "Q" and stack:
            st = stack.pop()
        elif o == "Tf":
            st["font"], st["size"] = str(operands[0]), float(operands[1])
        elif o in ("Tc", "Tw", "TL"):
            st[o] = float(operands[0])
        elif o == "Tz":
            st["Tz"] = float(operands[0]) / 100
        elif o in ("BT", "Tm", "T*", "'", '"'):
            x = lx = 0.0
            end = None
        elif o in ("Td", "TD"):
            dx, dy = float(operands[0]), float(operands[1])
            end = end - lx - dx if end is not None and dy == 0 else None  # counted from the new line start
            x = lx = 0.0
        elif o in ("Tj", "TJ"):
            name = st["font"]
            if name not in known:
                known[name] = _widths(fonts.get(name)) if name in fonts else None
            width, size = known[name], st["size"]
            if width is None or size <= 0:
                end = None
                out.append((operands, op))
                continue
            items = list(operands[0]) if o == "TJ" else list(operands)
            new, changed = [], False
            for at, v in enumerate(items):
                if not isinstance(v, String):
                    x -= float(v) / 1000 * size * st["Tz"]
                    new.append(v)
                    continue
                b, kept = bytes(v), b""
                for k, c in enumerate(b):
                    w = width(c)
                    if w is None:
                        w, end = 0.0, None
                    step = (w / 1000 * size + st["Tc"] + (st["Tw"] if c == 32 else 0)) * st["Tz"]
                    if c == 32 and end is not None and by != name and step > 0 and end - x > 0.6 * step \
                            and (gap := _to_next(items, at, k)) is not None \
                            and x + step + gap * size * st["Tz"] - end < 0.05 * size * st["Tz"]:
                        if kept:
                            new.append(String(kept))
                            kept = b""
                        new.append(-round(step / st["Tz"] / size * 1000, 3))
                        changed = True
                        n += 1
                    else:
                        kept += bytes([c])
                    if c != 32:  # without the letter spacing, which a kern may take back
                        end, by = x + w / 1000 * size * st["Tz"] if w else None, name
                    x += step
                if kept:
                    new.append(String(kept))
            if changed:
                out.append(([Array(new)], Operator("TJ")))
                continue
        out.append((operands, op))
    return n, out
