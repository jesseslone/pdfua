"""Blanks to fill in, printed as rows of underscores, are read as "blank".

Some readers say "underscore" for every sign and some say nothing, and a listener needs to hear that
something is missing there. Each row of underscores is cut out as a piece of its own with the word to say.
Nothing moves on the page. Where a form field stands on the blank, the field speaks for it.
"""
from __future__ import annotations

import re

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, String

WORD = {"en": "blank"}
LEAST = 3  # underscores in a row


def _codes(font) -> tuple[set, int]:
    """(the codes that print an underscore, bytes to a code)"""
    wide = font.get("/Subtype") == "/Type0"
    tu = font.get("/ToUnicode")
    found = set()
    if isinstance(tu, pikepdf.Stream):
        cmap = tu.read_bytes().decode("latin-1")
        for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
            found |= {int(c, 16) for c, u in re.findall(r"<\s*([0-9A-Fa-f]+)\s*>\s*<\s*([0-9A-Fa-f]+)\s*>", block) if int(u, 16) == 0x5F}
        for block in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
            for a, b, u in re.findall(r"<\s*([0-9A-Fa-f]+)\s*>\s*<\s*([0-9A-Fa-f]+)\s*>\s*<\s*([0-9A-Fa-f]+)\s*>", block):
                if len(u) <= 4 and int(u, 16) <= 0x5F <= int(u, 16) + int(b, 16) - int(a, 16):
                    found.add(int(a, 16) + 0x5F - int(u, 16))
            for a, us in re.findall(r"<\s*([0-9A-Fa-f]+)\s*>\s*<[^>]*>\s*\[(.*?)\]", block, re.S):
                found |= {int(a, 16) + n for n, u in enumerate(re.findall(r"<\s*([0-9A-Fa-f]+)\s*>", us)) if int(u, 16) == 0x5F}
    if not found and not wide:
        enc = font.get("/Encoding")
        if not (isinstance(enc, Dictionary) and "/Differences" in enc) and "Symbol" not in str(font.get("/BaseFont", "")) \
                and "Dingbat" not in str(font.get("/BaseFont", "")) and tu is None:
            found = {0x5F}
        elif isinstance(enc, Dictionary):
            at = 0
            for v in enc.get("/Differences", []):
                if isinstance(v, Name):
                    if str(v) == "/underscore":
                        found.add(at)
                    at += 1
                else:
                    at = int(v)
    return found, 2 if wide else 1


def cut(items, codes, step, least=LEAST) -> list:
    """[(is a blank, items)] of the strings and gaps of one text operator."""
    flat = []  # (kind, value): kind True underscore, False letter, None gap or space
    for v in items:
        if isinstance(v, pikepdf.String):
            b = bytes(v)
            if len(b) % step:
                return [(False, list(items))]
            for i in range(0, len(b), step):
                c = int.from_bytes(b[i:i + step], "big")
                flat.append((True if c in codes else None if step == 1 and c == 32 else False, b[i:i + step]))
        else:
            flat.append((None, v))
    spans, k = [], 0
    while k < len(flat):
        if flat[k][0] is True:
            end = n = k
            count = 0
            while n < len(flat) and flat[n][0] is not False:
                if flat[n][0]:
                    end, count = n + 1, count + 1
                elif isinstance(flat[n][1], bytes) and not (n + 1 < len(flat) and flat[n + 1][0] and flat[n - 1][0]):
                    break  # one space inside "_ _ _" belongs to the blank, a wider one ends it
                elif not isinstance(flat[n][1], bytes) and float(flat[n][1]) < -1000:
                    break  # a wide gap: another blank
                n += 1
            if count >= least:
                spans.append((k, end))
            k = end
        else:
            k += 1

    def back(part):
        out = []
        for _, v in part:
            if isinstance(v, bytes) and out and isinstance(out[-1], bytes):
                out[-1] += v
            else:
                out.append(v)
        return [String(v) if isinstance(v, bytes) else v for v in out]
    parts, at = [], 0
    for a, b in spans:
        if a > at:
            parts.append((False, back(flat[at:a])))
        parts.append((True, back(flat[a:b])))
        at = b
    if at < len(flat):
        parts.append((False, back(flat[at:])))
    return parts


def _rows(ops, fonts, known) -> set:
    """The operators that draw only underscores and stand next to others that do, together a row; and
    the ones a row runs into or out of."""
    seen, font, stack = [], None, []
    for at, (operands, op) in enumerate(ops):
        o = str(op)
        if o == "q":
            stack.append(font)
        elif o == "Q" and stack:
            font = stack.pop()
        elif o == "Tf":
            font = str(operands[0])
        elif o in ("Tj", "TJ") and font in fonts:
            if font not in known:
                known[font] = _codes(fonts[font])
            codes, step = known[font]
            b = b"".join(bytes(v) for v in (operands[0] if o == "TJ" else operands) if isinstance(v, pikepdf.String))
            signs = ["_" if int.from_bytes(b[i:i + step], "big") in codes else "x" for i in range(0, len(b), step)
                     if step == 2 or b[i] != 32]
            if signs:
                seen.append((at, "".join(signs)))
    out = set()
    for (a, s), (b, t) in zip(seen, seen[1:]):
        if s[-1] == t[0] == "_" and ("x" not in s or "x" not in t) \
                and len(s) - len(s.rstrip("_")) + len(t) - len(t.lstrip("_")) >= LEAST:
            out |= {a, b}
    return out


def say(pdf, page, lang, sink=(), fields=()) -> int:
    """Rewrite the content of a tagged page. sink: its marked pieces (element, MCID, x, y, ...);
    fields: places of its form fields, seen as displayed. Returns the number of blanks said."""
    word = WORD.get(str(lang).split("-")[0].lower())
    fonts = (page.obj.get("/Resources") or {}).get("/Font") or {}
    known = {}
    if not word:
        return 0
    place = {m[1]: m for m in sink}
    out, said, changed = [], 0, False
    font, stack, mcid, depth = None, [], None, []
    before = None  # the element whose blank was the last thing said
    ops = list(pikepdf.parse_content_stream(page))
    whole = _rows(ops, fonts, known)
    for at, (operands, op) in enumerate(ops):
        o = str(op)
        if o == "q":
            stack.append(font)
        elif o == "Q" and stack:
            font = stack.pop()
        elif o == "Tf":
            font = str(operands[0])
        elif o in ("BDC", "BMC"):
            p = operands[1] if len(operands) > 1 else None
            depth.append(mcid)
            if isinstance(p, Dictionary):
                mcid = int(p.MCID) if "/MCID" in p else -1 if "/ActualText" in p else mcid
        elif o == "EMC" and depth:
            mcid = depth.pop()
        elif o in ("Tj", "TJ") and mcid is not None and mcid >= 0 and font in fonts:
            codes, step = known[font]
            parts = cut(operands[0] if o == "TJ" else operands, codes, step, 1 if at in whole else LEAST) if codes else []
            el = place[mcid][0] if mcid in place else mcid
            n = sum(b for b, _ in parts)
            if n:
                held = _fields_on(place.get(mcid), sink, fields) >= n
                for blank, items in parts:
                    show = (([Array(items)], Operator("TJ")))
                    if blank:
                        again = before == el  # the next line of the same blank
                        out += [([Name("/Span"), Dictionary(ActualText=String(" " if held or again else f" {word} "))], Operator("BDC")),
                                show, ([], Operator("EMC"))]
                        said += not (held or again)
                        before = el
                    else:
                        out.append(show)
                        if any(bytes(v).strip(b" \x00") for v in items if isinstance(v, pikepdf.String)):
                            before = None
                changed = True
                continue
            if any(bytes(v).strip(b" \x00") for v in (operands[0] if o == "TJ" else operands) if isinstance(v, pikepdf.String)):
                before = None
        out.append((operands, op))
    if changed:
        page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    return said


def _fields_on(piece, sink, fields) -> int:
    """How many fields stand on the line of this piece, before the next piece of that line."""
    if piece is None:
        return 0
    x, y = piece[2], piece[3]
    end = min((m[2] for m in sink if abs(m[3] - y) < 3 and m[2] > x + 1), default=1e9)
    return sum(f.y0 - 4 <= y <= f.y1 + 4 and x - 5 <= (f.x0 + f.x1) / 2 < end for f in fields)
