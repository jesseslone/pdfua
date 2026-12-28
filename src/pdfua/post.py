"""Deterministic clean-up of VLM page output (applied for prompts that return doc_title)."""
from __future__ import annotations

import json
import re

TOK = re.compile(r"[a-z0-9]+")


def _t(x):
    return TOK.findall(str(x or "").lower())


def _f1(a, b):
    from collections import Counter
    ca, cb = Counter(a), Counter(b)
    i = sum((ca & cb).values())
    return 0.0 if not i else 2 * i / (len(a) + len(b))


def _contains(hay, needle):
    n = len(needle)
    return n > 0 and any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def _loose_in(needle, hay):
    """Most title tokens appear in hay, comparing 5-letter stems (Transfer ~ Transfers)."""
    h = {w[:5] for w in hay}
    return bool(needle) and sum(w[:5] in h for w in needle) / len(needle) >= 0.8


def _remove(text, title):
    i = text.lower().find(title.lower())
    return (text[:i] + text[i + len(title):]).strip() if i >= 0 else text


def load(content: str):
    """Return (doc_title or None, elements or None)."""
    title, els = _load(content)
    for e in els or []:  # a cell left empty is null in the reply, and is not the word "None"
        if isinstance(e, dict) and isinstance(e.get("rows"), list):
            e["rows"] = [["" if c is None else c for c in r] if isinstance(r, list) else "" if r is None else r for r in e["rows"]]
    return title, els


def _load(content: str):
    s = content.strip()
    try:
        o = json.loads(s[s.find("{"): s.rfind("}") + 1])
        if isinstance(o, dict) and "elements" in o:
            return o.get("doc_title"), o["elements"]
    except Exception:
        pass
    try:  # the bare list of elements, without its wrapper
        o = json.loads(s[s.find("["): s.rfind("]") + 1])
        if isinstance(o, list) and all(isinstance(e, dict) for e in o):
            return None, o
    except Exception:
        pass
    return salvage(s)


def salvage(s: str):
    """A reply cut off mid-way (the model looping on leader dots until the token limit): keep
    every element that was written out whole. Returns (doc_title, elements) or (None, None)."""
    m = re.search(r'"elements"\s*:\s*\[', s)
    if not m:
        return None, None
    t = re.search(r'"doc_title"\s*:\s*("(?:[^"\\]|\\.)*"|null)', s[:m.start()])
    title = json.loads(t.group(1)) if t else None
    dec, i, els = json.JSONDecoder(), m.end(), []
    while True:
        while i < len(s) and s[i] in " \t\r\n,":
            i += 1
        try:
            o, i = dec.raw_decode(s, i)
        except ValueError:
            break
        if isinstance(o, dict):
            els.append(o)
    return (title, els) if els else (None, None)


def _rows(e):
    return [r if isinstance(r, list) else [r] for r in (e.get("rows") or [])]


def _boxes(rows):
    """[(row, column, is a title)] in reading order for a grid of boxes, as in a newsletter: rows of titles taking turns
    with rows of passages, two times or more, or one column of them. None for anything that may be a table."""
    said = [["" if c is None else str(c).strip() for c in r] for r in rows]
    used = sorted({j for r in said for j, c in enumerate(r) if c})

    def title(c):
        return 1 <= len(c.split()) <= 9 and not re.search(r"[.,;]$|^[\d$€£.,% -]+$", c)

    def passage(c):
        return len(c.split()) >= 25
    if len(used) == 1:
        col = [r[used[0]] if used[0] < len(r) else "" for r in said]
        heads = [i for i, c in enumerate(col) if title(c) and i + 1 < len(col) and passage(col[i + 1])]
        if len(heads) >= 2 and heads[0] == 0 and sum(map(passage, col)) >= len(col) / 2 - 0.5:
            return [(i, used[0], i in heads) for i, c in enumerate(col) if c]
        return None
    pairs = list(zip(said[::2], said[1::2]))
    if len(used) < 2 or len(pairs) < 2 or len(said) % 2:
        return None
    if not all(all(title(c) for c in a if c) and any(a) and all(passage(c) for c in b if c) and any(b) for a, b in pairs):
        return None
    return [(2 * i + k, j, k == 0) for i, (a, b) in enumerate(pairs) for j in used for k, x in enumerate((a, b)) if j < len(x) and x[j]]


def repair(doc_title, els):
    """Structural repairs for known model quirks, before title/heading clean-up."""
    out = []
    tt = _t(re.sub(r"^(subject|title|memo title)\s*:\s*", "", str(doc_title or ""), flags=re.I))
    for e in els:
        if e.get("role") == "Table":
            rows = _rows(e)
            if boxes := _boxes(e.get("rows") if isinstance(e.get("rows"), list) and all(isinstance(r, list) for r in e["rows"]) else []):
                b = e.get("bbox") if isinstance(e.get("bbox"), list) and len(e["bbox"]) == 4 else None
                above = next((int(x["role"][1]) for x in reversed(out) if re.fullmatch(r"H[1-6]", str(x.get("role")))), 1)
                nc, tall = max(map(len, rows)), [max([len(str(c or "").split()) for c in r] + [8]) for r in rows]
                for i, j, head in boxes:
                    place = b and [round(b[0] + (b[2] - b[0]) * j / nc), round(b[1] + (b[3] - b[1]) * sum(tall[:i]) / sum(tall)),
                                   round(b[0] + (b[2] - b[0]) * (j + 1) / nc), round(b[1] + (b[3] - b[1]) * sum(tall[:i + 1]) / sum(tall))]
                    out.append({"role": f"H{min(6, above + 1)}" if head else "P", "text": str(e["rows"][i][j]), "bbox": place})
                continue
            # a title block drawn as a grid is not a data table: flatten it into one P per cell
            if tt and any(_loose_in(tt, _t(c)) for r in rows for c in r) and len(rows) <= 8:
                b = e.get("bbox") if isinstance(e.get("bbox"), list) and len(e["bbox"]) == 4 else None
                for i, r in enumerate(rows):
                    for j, c in enumerate(r):
                        if not str(c).strip():
                            continue
                        ct = _t(re.sub(r"^\s*(subject|title|memo title)\s*:\s*", "", str(c), flags=re.I))
                        if any(x.get("role") == "H1" and _f1(ct, _t(x.get("text"))) >= 0.9 for x in els):
                            continue  # the title is already its own H1 element: don't say it twice
                        cb = None
                        if b:
                            h, w = (b[3] - b[1]) / len(rows), (b[2] - b[0]) / len(r)
                            cb = [round(b[0] + j * w), round(b[1] + i * h), round(b[0] + (j + 1) * w), round(b[1] + (i + 1) * h)]
                        out.append({"role": "P", "text": str(c), "bbox": cb})
                continue
            # column headers emitted as separate short elements right before the table: put them back
            nc = max((len(r) for r in rows), default=0)
            prev = out[-nc:] if nc else []
            if nc >= 2 and len(prev) == nc and all(
                    p.get("role") in ("H2", "H3", "H4", "P") and len(str(p.get("text", ""))) < 40 for p in prev) \
                    and [str(c).strip() for c in rows[0]] != [str(p.get("text")).strip() for p in prev]:
                del out[-nc:]
                e = dict(e, rows=[[str(p.get("text")) for p in prev]] + rows, header_rows=1)
        out.append(e)
    return out


def join_title_lines(doc_title, els):
    """A cover sets its title over several lines, and the model lists each as a passage of its own:
    when lines that follow one another spell out the document's title, they are one element."""
    def flat(t):
        return re.sub(r"[\W_]+", "", str(t or "").lower())
    want = flat(doc_title)
    if len(want) < 8:
        return els
    for i in range(len(els)):
        got = ""
        for j in range(i, len(els)):
            e = els[j]
            if not re.fullmatch(r"P|H[1-6]", str(e.get("role"))) or not flat(e.get("text")):
                break
            got += flat(e.get("text"))
            if not want.startswith(got):
                break
            if got == want and j > i:
                run = els[i:j + 1]
                boxes = [e["bbox"] for e in run if isinstance(e.get("bbox"), list) and len(e["bbox"]) == 4]
                title = {"role": "H1", "text": " ".join(str(e["text"]).strip() for e in run)}
                if boxes:
                    title["bbox"] = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                                     max(b[2] for b in boxes), max(b[3] for b in boxes)]
                return els[:i] + [title] + els[j + 1:]
    return els


def clean(doc_title, els):
    els = repair(doc_title, [e for e in els if isinstance(e, dict)])
    els = join_title_lines(doc_title, els)
    # 1. the H1 is whichever element carries the document title; nothing else is H1
    if doc_title:
        tt = _t(re.sub(r"^(subject|title|memo title)\s*:\s*", "", str(doc_title), flags=re.I))
        best, bs = None, 0.0
        # "III. Spray Administration:" of a document of that name is its third section, not its title, with its text or without
        named = [e for e in els if e.get("role") == "LI" and re.fullmatch(r"\(?([A-Za-z]{1,5}|\d{1,3})[.)]", str(e.get("label") or "").strip())]
        for e in els:
            if str(e.get("role")).lower() == "artifact" or any(e is x for x in named):
                continue
            s = _f1(tt, _t(re.sub(r"^\s*(subject|title|memo title)\s*:\s*", "", str(e.get("text") or ""), flags=re.I))) + (0.01 if e.get("role") == "H1" else 0)
            if s > bs:
                best, bs = e, s
        for e in els:  # only the title element may be H1; remember what the model said
            e.setdefault("_was", e.get("role"))
            if e.get("role") == "H1":
                e["role"] = "P"
        if best is not None and bs >= 0.6:
            best["role"] = "H1"
        elif tt:
            # title is buried inside a bigger element (e.g. "Subject: X Chapter: Y"): split it out
            host = None
            for e in els:
                et = _t(e.get("text"))
                if str(e.get("role")).lower() != "artifact" and _contains(et, tt) and not any(e is x for x in named):
                    host = e
                    break
            title_el = {"role": "H1", "_inserted": True, "text": re.sub(r"^(subject|title|memo title)\s*:\s*", "", str(doc_title), flags=re.I)}
            if host is not None:
                title_el["bbox"] = host.get("bbox")
                host["text"] = _remove(str(host.get("text", "")), title_el["text"])
                els.insert(els.index(host) + 1, title_el)
            else:
                # not transcribed as content (e.g. the title block was marked Artifact): add it;
                # one_title() later drops it on pages where it only repeats a running header.
                # A title that is nowhere on this page is remembered from another one: not added
                if not any(_contains(_t(e.get("text")), tt) or _f1(tt, _t(e.get("text"))) >= 0.6 for e in els if not any(e is x for x in named)):
                    own = [e for e in els if e.get("_was") == "H1"]
                    if len(own) == 1:  # and what the page has for a title is a heading; see headings.part_titles
                        own[0].update(role="H2", _part=True)
                    return _first_continues(els)
                k = next((i for i, e in enumerate(els) if str(e.get("role")) in ("H2", "H3", "LI")), len(els))
                els.insert(k, title_el)
    else:
        for e in els:
            if e.get("role") == "H1":
                e["role"] = "P"
    return _first_continues(els)


def _first_continues(els):
    """Continuation is only possible for the first content element on the page."""
    first = True
    for e in els:
        if str(e.get("role")).lower() == "artifact":
            continue
        if not first:
            e["continued_from_previous"] = False
        first = False
    return els


# ---- cross-page level assignment from marker styles ----
_MARK = [
    (re.compile(r"^\(\s*\d+\s*\)"), "paren_num"),
    (re.compile(r"^\(\s*[ivx]+\s*\)"), "paren_roman"),
    (re.compile(r"^\(\s*[A-Za-z]\s*\)"), "paren_alpha"),
    (re.compile(r"^\d+(?:\.\d+){3}"), "decimal3"),  # 1.1.1.1
    (re.compile(r"^\d+(?:\.\d+){2}"), "decimal2"),  # 1.1.1 sits below 1.1
    (re.compile(r"^\d+\.\d+"), "decimal"),
    (re.compile(r"^\d+[.)]"), "num_dot"),
    (re.compile(r"^[IVX]+[.)]"), "upper_roman"),
    (re.compile(r"^[A-Z][.)]"), "upper_alpha"),
    (re.compile(r"^[ivx]+[.)]"), "lower_roman"),
    (re.compile(r"^[a-z][.)]"), "lower_alpha"),
    (re.compile(r"^[•▪·▸○◦–—\-\*]"), "bullet"),
]


def marker_style(s):
    s = str(s or "").strip()
    for p, st in _MARK:
        if p.match(s):
            return st
    return None


def _letter(s):
    """The marker's letter: "(h)" -> "h", "H." -> "H"."""
    s = str(s or "").strip().lstrip("(").strip()
    return s[:1]


def _walk(stack, style, prev):
    """Marker-stack step: returns depth (0-based). Disambiguates I/V/X vs alpha by the previous sibling."""
    # i, v and x are letters too: right after h, u or w (or another such letter) they continue
    # the alphabetical list rather than start a roman one: (g) (h) (i) (j), (u) (v) (w) (x)
    for roman, alpha, follows in (("upper_roman", "upper_alpha", "HUVWX"), ("lower_roman", "lower_alpha", "huvwx"),
                                  ("paren_roman", "paren_alpha", "huvwxHUVWX")):
        if style == roman and alpha in stack and (prev.get(alpha) or "") and prev.get(alpha) in follows:
            style = alpha
    if style is None:
        return max(0, len(stack) - 1), style
    if style in stack:
        d = stack.index(style)
        del stack[d + 1:]
        return d, style
    stack.append(style)
    return len(stack) - 1, style


def columns_in_turn(els):
    """The left column, then the right, where the model listed two columns of text by height, going
    back and forth between them. Only where the passages of the two sides do not line up in rows,
    as they do in a table, a set of cards or the same text in two languages."""
    def box(e):
        b = e.get("bbox")
        ok = isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)
        return b if ok else None

    def zigzag(run, right):
        text = [(box(els[i]), right[i], els[i]) for i in run if box(els[i]) and els[i].get("role") != "Figure"]
        sides = [[t for t in text if t[1] == s] for s in (False, True)]
        turns = sum(a[1] != b[1] for a, b in zip(text, text[1:]))
        long = min((sum(len(str(t[2].get("text") or "").split()) for t in s) for s in sides), default=0) >= 150
        if (turns < 3 or min(map(len, sides)) < 2) if long else (turns < 5 or min(map(len, sides)) < 4):
            return False  # a few long passages a side show two columns as well as many short ones
        def head(s):  # one heading, at the top: a section to a side
            return [bool(re.fullmatch(r"H[1-6]", str(t[2].get("role")))) for t in s] == [True] + [False] * (len(s) - 1)
        if long and all(map(head, sides)):
            return True
        for one, other in (sides, sides[::-1]):
            tops = [t[0][1] for t in one][long:]  # both columns start at the same height anyway
            if any(b < a - 6 for a, b in zip(tops, tops[1:])) or \
                    sum(any(abs(y - t[0][1]) <= 5 for t in other) for y in tops) >= 0.5 * len(tops) or \
                    sum(len(str(t[2].get("text") or "").split()) for t in one) < 80:
                return False
        return True

    body = [i for i, e in enumerate(els) if e.get("role") != "Artifact"]
    for gutter in sorted({box(els[i])[0] for i in body if box(els[i])})[1:]:
        run, right = [], {}
        for i in body + [None]:
            b = box(els[i]) if i is not None else None
            if i is not None and (b is None and run or b and (b[2] <= gutter + 4 or b[0] >= gutter - 4)):
                right[i] = b[0] >= gutter - 4 if b else right[run[-1]]  # no place given: with the one before
                run.append(i)
                continue
            if run and zigzag(run, right):
                def note(j):  # a footnote under the left column stays at the page's end
                    return bool(re.match(r"\s*(\d{1,3}|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[*†‡§¶]+)\s*[^\W\d_]", str(els[j].get("text") or ""))) \
                        and els[j].get("role") in ("P", "Note") and box(els[j]) and box(els[j])[1] > 700
                order = sorted(run, key=lambda j: (note(j), right[j]))  # keeps the order within each side
                new = list(els)
                for at, j in zip(run, order):
                    new[at] = els[j]
                return new
            run, right = [], {}
    return els


def one_title(pages):
    """An inserted H1 that repeats an earlier title of the document (a running header on a
    continuation page) is dropped; real title blocks of attached parts are kept."""
    seen = []
    for els in pages:
        for e in els:
            if e.get("role") != "H1":
                continue
            tt = _t(e.get("text"))
            if any(_f1(tt, s) >= 0.6 for s in seen) and e.get("_was") != "H1":
                if e.get("_inserted"):
                    e["_drop"] = True
                else:  # promoted only for resembling the title: give back the model's role
                    e["role"] = e["_was"] if e.get("_was") in ("H2", "H3", "H4", "P", "LI") else "P"
            else:
                seen.append(tt)
    for k, els in enumerate(pages):
        pages[k][:] = [e for e in els if not e.get("_drop")]
    return pages


def relevel(pages):
    """pages: list of element lists for one document, in order. Rewrites H2-H4 and LI levels in place."""
    hstack, lstack, hprev, lprev = [], [], {}, {}
    # headings are re-levelled only with evidence: at least two numbered heading styles in the document
    hstyles = {marker_style(e.get("text")) for els in pages for e in els if e.get("role") in ("H2", "H3", "H4")}
    fix_headings = len(hstyles - {None}) >= 2
    for els in pages:
        for e in els:
            r = e.get("role")
            if r == "H1":  # a new document part (e.g. appended policy) restarts the outline
                hstack, lstack, hprev, lprev = [], [], {}, {}
            elif r in ("H2", "H3", "H4"):
                lstack, lprev = [], {}
                if not fix_headings:
                    continue
                txt = str(e.get("text", ""))
                st = marker_style(txt) or ("caps" if txt.strip().upper() == txt.strip() else "plain")
                if st in ("plain", "caps") and hstack and hstack[0] not in ("plain", "caps"):
                    # "References" after numbered sections: a top-level section, not a subsection
                    d = 0
                    del hstack[1:]
                else:
                    d, st = _walk(hstack, st, hprev)
                hprev[st] = _letter(txt)
                e["role"] = f"H{min(4, 2 + d)}"
                lstack, lprev = [], {}
            elif r == "LI":
                lab = e.get("label") or e.get("text")
                st = marker_style(lab)
                read = e.get("level")
                d, st = _walk(lstack, st, lprev)
                lprev[st] = _letter(lab)
                e["level"] = min(4, d + 1)
                e["_read"] = int(read) if str(read).isdigit() else 1
        _nest_as_read(els)
    return pages


def _nest_as_read(els):
    """Bullets and unmarked items say nothing about their depth, and the model sees the page: an item it
    read as deeper than one above it belongs to that item. Its boxes are too loose to check this with.
    Numbered items keep the depth their numbering gives."""
    path = []  # (level as read, level) of the items this one could belong to
    for e in els:
        r = str(e.get("role") or "")
        read = e.pop("_read", 1)
        if re.fullmatch(r"H[1-6]", r):
            path = []
        if r != "LI":
            continue
        while path and path[-1][0] >= read:
            path.pop()
        if path and marker_style(e.get("label") or e.get("text")) in (None, "bullet"):
            e["level"] = min(4, path[-1][1] + 1)
        path.append((read, e["level"]))


KIND = re.compile(r"\s*([A-Za-z]{3,})\s+([IVXLCDM]+|[ivxlcdm]+|\d+|[A-Z])(?![\w.])", re.U)


def same_kind_levels(pages):
    """Headings of one kind ("Scene ii", "Scene iii", "Chapter 4") are siblings: when the model
    gave them different levels, all take the level most of them have (the higher on a tie)."""
    groups = {}
    for els in pages:
        for e in els:
            r = str(e.get("role") or "")
            m = KIND.match(str(e.get("text") or "")) if re.fullmatch(r"H[1-6]", r) else None
            if m:
                num = m.group(2)
                kind = "roman" if re.fullmatch(r"[IVXLCDMivxlcdm]+", num) else "arabic" if num.isdigit() else "letter"
                groups.setdefault((m.group(1).lower(), kind), []).append(e)
    for es in groups.values():
        levels = [int(e["role"][1]) for e in es]
        if len(es) < 2 or len(set(levels)) == 1:
            continue
        best = max(dict.fromkeys(levels), key=lambda lv: (levels.count(lv), -lv))
        for e in es:
            e["role"] = f"H{best}"
    return pages


def two_line_heads(pages):
    """"Article I" with "NAME" right below it, read as two headings and set alike, is one heading."""
    def box(e):
        b = e.get("bbox")
        return b if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) else None
    for els in pages:
        k = 0
        while k + 1 < len(els):
            a, b = els[k], els[k + 1]
            t, (p, q) = str(a.get("text") or "").strip(), (box(a), box(b))
            m = KIND.match(t)
            if m and not re.sub(r"[\W_]", "", t[m.end():]) and re.fullmatch(r"H[1-6]", str(a.get("role"))) \
                    and b.get("role") in (a["role"], f"H{int(a['role'][1]) + 1}") \
                    and p and q and str(b.get("text") or "").strip() and not KIND.match(str(b["text"])):
                high, low = p[3] - p[1], q[3] - q[1]
                if q[1] >= p[1] + high / 2 and q[1] - p[3] <= 0.8 * high and low <= 1.4 * high and high <= 1.4 * low:
                    a["text"] = f"{t} {str(b['text']).strip()}"
                    a["bbox"] = [min(p[0], q[0]), p[1], max(p[2], q[2]), q[3]]
                    del els[k + 1]
            k += 1
    return pages


def label_then_title(pages):
    """A part label ("ESSAY I", "Chapter 3") followed directly by another heading at the same
    or a higher level is that part's title: the title goes one level below the label."""
    prev = None
    shift = None  # (old title level, levels moved, label level): the title's subsections follow it
    for els in pages:
        for e in els:
            r = str(e.get("role") or "")
            if re.fullmatch(r"H[1-6]", r):
                txt = str(e.get("text") or "").strip(" *\u2217")
                lv = int(r[1])
                if prev is not None and lv <= int(prev["role"][1]) < 6 and not KIND.match(txt):
                    new = int(prev["role"][1]) + 1
                    shift = (lv, new - lv, int(prev["role"][1]))
                    e["role"] = f"H{new}"
                elif shift is not None and lv > shift[0] and not KIND.match(txt):
                    e["role"] = f"H{min(6, lv + shift[1])}"
                elif shift is not None:
                    shift = None
                m = KIND.match(txt)
                # a bare label ("ESSAY I"), not a numbered heading with its title ("Checkpoint 06: Metadata")
                prev = e if m and not re.sub(r"[\W_]", "", txt[m.end():]) else None
            elif r.lower() not in ("artifact", "note") and str(e.get("text") or "").strip():
                prev = None
    return pages


def missing_outline(pages):
    """Fill in headings only where a document has none of that kind, so nothing the model decided is
    overruled. Without a title, a short first line above the first section is the title. Without any
    section, at least three short labels at one left edge, each opening a list, are the sections."""
    body = [(p, e) for p, els in enumerate(pages) for e in els
            if str(e.get("role")).lower() != "artifact" and (str(e.get("text") or "").strip() or e.get("rows"))]
    heads = [e for _, e in body if re.fullmatch(r"H[1-6]", str(e.get("role")))]
    n = 0
    if len(heads) >= 2 and not any(e["role"] == "H1" for e in heads):
        p, e = body[0]
        words = str(e.get("text") or "").split()
        if p == 0 and e["role"] == "P" and 2 <= len(words) <= 20 and not str(e["text"]).rstrip().endswith((":", ",", ";")) \
                and not re.match(r"\W*(to|from|dear|date)\b", str(e["text"]), re.I):
            e["role"] = "H1"
            n += 1
    if len(heads) == 1 and heads[0]["role"] == "H1":
        labels = []
        for (_, a), (_, b) in zip(body, body[1:]):
            t = str(a.get("text") or "").strip()
            if a["role"] == "P" and b["role"] == "LI" and 1 <= len(t.split()) <= 12 and t[:1].isupper() \
                    and not re.search(r"[.;,!?]$|_{3}", t) and isinstance(a.get("bbox"), list) and len(a["bbox"]) == 4 \
                    and not re.search(r"\b(is|are|was|were|include|includes|including|following|may|must|shall|should|will|can)\b", t, re.I):
                labels.append(a)
        edge = [a["bbox"][0] for a in labels]
        same = [a for a in labels if sum(abs(a["bbox"][0] - x) <= 10 for x in edge) >= 3]
        for a in same:
            a["role"] = "H2"
            n += 1
    return n


LABEL = re.compile(r"\s*(table|figure|fig|chart|exhibit)\.?\s+[A-Z]?[-.]?\d+(?:[-.]\d+)*[A-Za-z]?\s*[.:]?(?=\s|$)", re.I)


def titles_of_objects(pages):
    """The printed title of a table or figure ("Table 2. Peak flows", or "Table A-2." with its title on
    the next line) standing next to it is its caption, not a heading of the document."""
    n = 0
    for els in pages:
        body = [e for e in els if str(e.get("role")).lower() != "artifact"]
        gone = []
        for k, e in enumerate(body):
            m = LABEL.match(str(e.get("text") or ""))
            if not m or not re.fullmatch(r"H[1-6]|P|Caption", str(e.get("role"))):
                continue
            kind = "Table" if m.group(1).lower() == "table" else "Figure"
            bare = not str(e["text"])[m.end():].strip()
            nxt = body[k + 1] if k + 1 < len(body) else {}
            j = k + 2  # the object, after a title and perhaps a line in brackets ("(in thousands)")
            if j < len(body) and re.fullmatch(r"\(.*\)", str(body[j].get("text") or "").strip(), re.S):
                j += 1
            if bare and re.fullmatch(r"H[1-6]|P|Caption", str(nxt.get("role"))) and j < len(body) \
                    and body[j].get("role") == kind and len(str(nxt.get("text") or "").split()) <= 30:
                for x in body[k + 1:j]:
                    e["text"] = f"{str(e['text']).strip()} {str(x['text']).strip()}"
                    a, b = e.get("bbox"), x.get("bbox")
                    if all(isinstance(v, list) and len(v) == 4 for v in (a, b)):
                        e["bbox"] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    gone.append(id(x))
                e["role"] = "Caption"
                n += 1
            elif re.fullmatch(r"H[1-6]", str(e["role"])) and not bare \
                    and kind in (nxt.get("role"), body[k - 1].get("role") if k else None):
                e["role"] = "Caption"
                n += 1
        if gone:
            els[:] = [e for e in els if id(e) not in gone]
    return n


def table_heads(els):
    """Which rows of a table are its head. The title printed as the first row is often called the only
    head row, with the column names left among the data; names split over two rows ("Current
    assessment" over "Likelihood", "Impact") are one head; and a first row with nothing in it is none."""
    filled = lambda row: [i for i, c in enumerate(row) if str(c).strip()]
    for e in els:
        rows = e.get("rows")
        if e.get("role") != "Table" or not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            continue
        try:
            head = int(e.get("header_rows") or 0)
        except (TypeError, ValueError):
            continue
        if len(rows) > 1 and rows[0] and not filled(rows[0]) and filled(rows[1]):
            rows = e["rows"] = rows[1:]
            head = e["header_rows"] = max(0, head - 1)
        nc = max((len(r) for r in rows), default=0)
        if head != 1 or nc < 3 or len(rows) < 4 or filled(rows[0]) != [0]:
            continue
        names, data = rows[1] + [""] * (nc - len(rows[1])), [r + [""] * (nc - len(r)) for r in rows[2:]]
        if len(filled(names)) < 0.7 * nc or any(re.search(r"\d", str(c)) or len(str(c).split()) > 6 for c in names):
            continue
        # names stand over something of another kind: blanks to fill in, numbers, longer text
        other = sum(sum(not str(r[c]).strip() or bool(re.search(r"\d", str(r[c]))) or len(str(r[c])) > 2 * len(str(names[c])) + 5
                        for r in data) > len(data) / 2 for c in filled(names))
        if other < len(filled(names)) / 2:
            continue
        head = 2
        gaps = [c for c in range(nc) if c not in filled(names)]
        under = filled(data[0])
        if len(under) >= 2 and len(data) > 1 and under[0] > 0 and gaps and set(under) <= set(gaps) | {gaps[0] - 1} and \
                not any(re.search(r"\d", str(data[0][c])) for c in under):
            head = 3
        e["header_rows"] = head
    return els
