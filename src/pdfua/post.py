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
    s = content.strip()
    try:
        o = json.loads(s[s.find("{"): s.rfind("}") + 1])
        if isinstance(o, dict):
            return o.get("doc_title"), o.get("elements")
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


def repair(doc_title, els):
    """Structural repairs for known model quirks, before title/heading clean-up."""
    out = []
    tt = _t(re.sub(r"^(subject|title|memo title)\s*:\s*", "", str(doc_title or ""), flags=re.I))
    for e in els:
        if e.get("role") == "Table":
            rows = _rows(e)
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


def clean(doc_title, els):
    els = repair(doc_title, [e for e in els if isinstance(e, dict)])
    # 1. the H1 is whichever element carries the document title; nothing else is H1
    if doc_title:
        tt = _t(re.sub(r"^(subject|title|memo title)\s*:\s*", "", str(doc_title), flags=re.I))
        best, bs = None, 0.0
        for e in els:
            if str(e.get("role")).lower() == "artifact":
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
                if str(e.get("role")).lower() != "artifact" and _contains(et, tt):
                    host = e
                    break
            title_el = {"role": "H1", "_inserted": True, "text": re.sub(r"^(subject|title|memo title)\s*:\s*", "", str(doc_title), flags=re.I)}
            if host is not None:
                title_el["bbox"] = host.get("bbox")
                host["text"] = _remove(str(host.get("text", "")), title_el["text"])
                els.insert(els.index(host) + 1, title_el)
            else:
                # not transcribed as content (e.g. the title block was marked Artifact): add it;
                # one_title() later drops it on pages where it only repeats a running header
                k = next((i for i, e in enumerate(els) if str(e.get("role")) in ("H2", "H3", "LI")), len(els))
                els.insert(k, title_el)
    else:
        for e in els:
            if e.get("role") == "H1":
                e["role"] = "P"
    # 2. continuation is only possible for the first content element on the page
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
    (re.compile(r"^[IVX]+\."), "upper_roman"),
    (re.compile(r"^[A-Z]\."), "upper_alpha"),
    (re.compile(r"^[ivx]+\."), "lower_roman"),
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
                d, st = _walk(lstack, st, lprev)
                lprev[st] = _letter(lab)
                e["level"] = min(4, d + 1)
    return pages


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
        best = max(set(levels), key=lambda lv: (levels.count(lv), -lv))
        for e in es:
            e["role"] = f"H{best}"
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
