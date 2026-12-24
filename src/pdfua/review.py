"""`pdfua review`: a second reading of a finished PDF, for the checks a validator cannot make.

Each page's picture is compared with what a screen reader reads there. Small questions find
possible problems; plain code drops the ones the file itself disproves; one more look at the
picture must agree before a problem is reported. Text that is drawn but read by nothing is found
without a model, which only says whether a reader needs it.

The result is a list for a person, not a verdict: these checks miss things, and can be wrong.
"""
from __future__ import annotations

import base64
import collections
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pikepdf
from pikepdf import Dictionary

from . import pdfpage, readback
from .repair import _kids, _mcids, _role_map, _std, _walk

DPI = 110
CHECKED_BY = "checked by a model, not confirmed by a person"
TITLE = {"heading": "Title not tagged as a heading", "not_heading": "Tagged as a heading, but is not one",
         "order": "Read in the wrong place", "missing": "On the page, but never read",
         "table": "Table headers or cells look wrong", "description": "Picture description does not fit"}

_BLOCK = re.compile(r"(H[1-6]?|Title|P|LI|Figure|Caption|Note|Table|Formula|TOCI|BlockQuote)$")
_NAMES = {"LI": "list item", "P": "paragraph", "Caption": "caption", "Note": "footnote", "Formula": "formula",
          "TOCI": "contents entry", "BlockQuote": "quotation", "Title": "heading 1", "H": "heading"}


def _squash(t) -> str:
    return "".join(re.findall(r"[^\W_]", t or "")).lower()


def _heading(b) -> bool:
    return b["role"] == "Title" or b["role"][0] == "H"


# -- what a screen reader reads on each page ---------------------------------------------------

def blocks(path) -> list[list[dict]]:
    """Per page, the items in reading order: {role, text} | {role: Figure, alt} | {role: Table, rows}."""
    texts = readback.page_mcid_text(path)
    with pikepdf.open(path) as pdf:
        pages = [[] for _ in pdf.pages]
        root = pdf.Root.get("/StructTreeRoot")
        if root is None:
            return pages
        rm, num = _role_map(pdf), {p.objgen: i for i, p in enumerate(pdf.pages)}

        def text(e, page=None):
            return re.sub(r"\s+", " ", "".join(texts[num[g]].get(m, "") for g, m in _mcids(e)
                                               if g in num and page in (None, num[g]))).strip()

        def where(e):
            on = sorted({num[g] for g, _ in _mcids(e) if g in num})
            return on or ([num[e.Pg.objgen]] if "/Pg" in e and e.Pg.objgen in num else [])

        def visit(e):
            role = _std(e, rm)
            if not _BLOCK.match(role):
                for k in _kids(e):
                    if isinstance(k, Dictionary) and "/S" in k:
                        visit(k)
                return
            on = where(e)
            if role == "Table":
                for p in on:
                    rows = [[(_std(c, rm), text(c, p)) for c in _kids(t) if isinstance(c, Dictionary) and "/S" in c]
                            for t, _ in _walk(e) if _std(t, rm) == "TR" and p in where(t)]
                    pages[p].append({"role": role, "rows": rows})
            elif role == "Figure":
                if on:
                    pages[on[0]].append({"role": role, "alt": str(e.get("/Alt", "")), "text": text(e)})
            elif role == "LI":
                inner = [k for k, _ in _walk(e) if _std(k, rm) == "L"]
                whole = text(e)
                for k in inner:
                    whole = whole.replace(text(k), "", 1) if text(k) else whole
                if on and whole.strip():
                    pages[on[0]].append({"role": role, "text": whole.strip()})
                for k in inner[:1]:
                    visit(k)
            else:
                for p in on:
                    if text(e, p):
                        pages[p].append({"role": role, "text": text(e, p)})

        for k in _kids(root):
            if isinstance(k, Dictionary) and "/S" in k:
                visit(k)
    return pages


def no_headers(b) -> bool:
    """A table of some size in which no cell is a header: worth a look whatever the model says."""
    return b["role"] == "Table" and len(b["rows"]) > 1 and max(map(len, b["rows"])) > 1 and \
        not any(r == "TH" for row in b["rows"] for r, _ in row)


def _said(b) -> str:
    return " ".join(t for row in b["rows"] for _, t in row) if b["role"] == "Table" else b.get("text", "") + " " + b.get("alt", "")


def _show(b) -> str:
    if b["role"] == "Figure":
        return f"[picture] description: {b['alt'][:400]}"
    if b["role"] == "Table":
        rows = [" | ".join(("<header> " if r == "TH" else "") + t[:40] for r, t in row) for row in b["rows"][:12]]
        return "[table] " + " // ".join(rows) + (f" // ... {len(b['rows'])} rows" if len(b["rows"]) > 12 else "")
    t = b["text"]
    return f"[{_NAMES.get(b['role']) or 'heading ' + b['role'][1:]}] {t if len(t) <= 220 else t[:150] + ' ... ' + t[-60:]}"


# -- the questions -----------------------------------------------------------------------------

_HEAD = ("The picture is one page of a PDF. The numbered list is what a screen reader reads on this page, in the "
         "order it reads it, with the kind of each item. Long text is shortened with \"...\". Page numbers, running "
         "headers and footers are left out on purpose.\n\n")
_TAIL = ("\n\nReply with ONLY JSON: {\"problems\": [{\"kind\": \"...\", \"item\": number, \"quote\": \"the first 6 to 12 "
         "words of the item or title concerned, exactly as printed\", \"why\": \"one short sentence\"}]}. If there are "
         "none, reply {\"problems\": []}.\n\n")
QUESTIONS = {
    "headings": (("heading", "not_heading"), """Check only the headings. Someone who cannot see the page jumps from heading to heading.
First find in the picture every line printed as a title: larger, bolder, coloured or set on its own line above the text it introduces, including the title of the document. Look each one up in the list.
- "heading": the item is a title in the picture, but its kind is paragraph or list item.
- "not_heading": the item's kind is heading, but it names no section: a sentence of body text, a table or figure caption, a date, a printer's note.
Do not report the level of a heading."""),
    "order": (("order",), """Check only the reading order.
Go through the list and find each item in the picture, column by column. Check that each item follows from the one before it.
- "order": an item read in the wrong place: it interrupts another passage, or comes far from the text it belongs to. Give the number of the misplaced item. A sidebar, box, caption or footnote read before or after the main text is fine."""),
    "objects": (("table", "description"), """Check only the tables and the picture descriptions in the list.
- "table": a table whose top row or first column holds headings in the picture, but none of its cells is marked <header>; or whose cells are in the wrong row or column. Row labels marked <header> are right.
- "description": a picture's description that is about something else, is plainly wrong, or says nothing useful. Small omissions are fine."""),
}
# the second look: (question, answer that confirms the problem)
CONFIRM = {
    "heading": ('Is "{text}" printed in the picture as the title of the document or of a section below it (larger, bolder, coloured, or on its own line above the text it introduces)? Words in bold at the start of a sentence are not a title.', "YES"),
    "not_heading": ('Is "{text}" printed in the picture as a title: of the document, of a section, or of a box or part of the page? A sentence of body text, a caption under or over a table or figure, a date or a printer\'s note is not a title.', "NO"),
    "missing": ('Is the text "{text}" really printed in this picture, as content a reader needs (not a page number, running header or footer, logo or button decoration)?', "YES"),
    "order": ("A screen reader reads these passages in this order:\n{around}\nThe one marked >> is suspected to be in the wrong place. Look at where each stands in the picture. Is the marked one clearly out of place, so that a listener would be misled?", "YES"),
    "table": ("A screen reader is told this about a table in the picture:\n{text}\n<header> marks header cells; row labels marked so are right. Are its header cells clearly wrong or missing, or its cells in the wrong rows or columns?", "YES"),
    "no_headers": ("The page has a table with these rows:\n{rows}\n\nThe first row is: {first}\nIs that row a row of column titles, or already data like the rows below it? And the first column: does it name each row? Answer YES if one of them holds titles or names, NO if neither does.", "YES"),
    "description": ('Does this description fit a picture, logo, chart or drawing on this page, and tell someone who cannot see it what it shows? Small mistakes or omissions are fine.\nDescription: "{text}"', "NO"),
}


def _call(png, text) -> str:
    from . import run_vlm
    url = "data:image/png;base64," + base64.b64encode(png).decode()
    reply, _ = run_vlm.call([{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": text}])
    return re.sub(r"<think>.*?</think>", "", reply or "", flags=re.S)


def _parse(s):
    """The list of problems in a reply, also when the model sends the bare list; None if unusable."""
    for a, b in (("{", "}"), ("[", "]")):
        try:
            o = json.loads(s[s.index(a):s.rindex(b) + 1])
        except ValueError:
            continue
        o = o.get("problems") if isinstance(o, dict) else o
        if isinstance(o, list):
            return [x for x in o if isinstance(x, dict)]
    return None


def ask(png, items, question):
    """Possible problems of one kind of question on one page; None when no usable answer came."""
    kinds, text = QUESTIONS[question]
    if not items or question == "objects" and not any(b["role"] in ("Table", "Figure") for b in items):
        return []
    listed = "\n".join(f"{i + 1}. {_show(b)}" for i, b in enumerate(items))
    for _ in range(2):
        got = _parse(_call(png, _HEAD + text + _TAIL + listed))
        if got is not None:
            return [x for x in (check(g, items) for g in got if g.get("kind") in kinds) if x]
    return None


def check(x, items):
    """The flag with its item settled, or None when the file itself disproves it."""
    kind, quote = x["kind"], _squash(x.get("quote"))
    i = int(x["item"]) - 1 if str(x.get("item")).isdigit() else -1
    if quote and kind in ("heading", "not_heading") and not (0 <= i < len(items) and _squash(items[i].get("text"))[:30] == quote[:30]):
        same = [j for j, b in enumerate(items) if _squash(b.get("text"))[:30] == quote[:30]]
        i = same[0] if len(same) == 1 else i  # a slip of the item number
    if not 0 <= i < len(items):
        return None
    b = items[i]
    if kind in ("heading", "not_heading"):
        if b["role"] in ("Table", "Figure", "Formula"):
            return None
        kind = "not_heading" if _heading(b) else "heading"  # the file says which of the two it can be
        n = len(b["text"].split())
        if kind == "heading" and (n > 25 or n > 8 and b["text"].rstrip().endswith(".")):
            return None  # a passage or a full sentence, however large it is printed
    if kind == "table" and b["role"] != "Table" or kind == "description" and b["role"] != "Figure":
        return None
    return {"kind": kind, "item": i + 1, "text": (b.get("alt") if kind == "description" else _show(b).split("] ", 1)[-1])[:700],
            "why": str(x.get("why") or "")[:300]}


def confirm(png, x, items) -> bool:
    """A second look at one flag: must agree, or it is dropped."""
    question, yes = CONFIRM["no_headers" if x["kind"] == "table" and no_headers(items[x["item"] - 1]) else x["kind"]]
    i = x["item"] - 1
    around = "\n".join((">> " if j == i else "") + _show(items[j]) for j in range(max(0, i - 3), min(len(items), i + 4)))
    table = items[i].get("rows") or [[]] if 0 <= i < len(items) else [[]]
    rows = "\n".join(" | ".join(t[:40] for _, t in row) for row in table[:6])
    first = " | ".join(t[:60] or "(empty)" for _, t in table[0])
    said = re.findall(r"\b(YES|NO)\b", _call(png, "The picture is one page of a PDF.\n" + question.format(text=x["text"], around=around, rows=rows, first=first)
                                             + "\n\nFirst say in one or two sentences what you see in the picture at that very place and what it "
                                             "means for the question. Then end with a line that is only YES or NO."))
    return bool(said) and said[-1] == yes


# -- text nothing reads ------------------------------------------------------------------------

def _lines(page):
    r, out = page.rect, collections.OrderedDict()
    for w in page.words():
        if r.x0 <= w[0] < r.x1 and r.y0 <= w[1] < r.y1:
            out.setdefault((w[5], w[6]), []).append(w)
    return list(out.values())


def _letters(t) -> str:
    return re.sub(r"\d+", "", _squash(t))  # without numbers: line numbers and note marks sit between words


def _plain(line) -> str:
    return _letters(" ".join(w[4] for w in line))


def running(pages_lines, height) -> set:
    """Lines that repeat near the top or bottom of other pages, page numbers aside."""
    seen = collections.Counter()
    for lines in pages_lines:
        seen.update({_plain(ln) for ln in lines if ln[0][1] < 0.12 * height or ln[0][3] > 0.88 * height})
    return {t for t, n in seen.items() if n > 1}


def unread(lines, items, skip=()) -> list[str]:
    """Blocks of text drawn on the page whose words no item reads."""
    have, out, last = _letters(" ".join(_said(b) for b in items)), [], None
    for ln in lines:
        words, text = [t for t in (_letters(w[4]) for w in ln) if t], " ".join(w[4] for w in ln)
        flat = "".join(words)
        # a few letters, or mostly digits and signs (a formula, an axis), say too little to judge
        if len(flat) < 6 or len(flat) < 0.6 * len(_squash(text)) or _plain(ln) in skip:
            continue
        runs = ["".join(words[i:i + 3]) for i in range(max(1, len(words) - 2))]
        if sum(r not in have for r in runs) < 0.7 * len(runs):
            last = None
            continue
        if last is not None and 0 <= ln[0][1] - last < 2 * (ln[0][3] - ln[0][1]):
            out[-1] += " " + text
        else:
            out.append(text)
        last = ln[0][1]
    return out


def _place(b, lines):
    """(left, top, right) of the line where a passage starts, when only one line starts that way."""
    start = _squash(b.get("text"))[:24]
    if len(start) < 12 or b["role"] in ("Table", "Figure", "Formula", "Note", "Caption"):
        return None
    at = [ln for ln, flat in lines if start in flat or len(flat) >= 12 and start.startswith(flat)]
    return (min(w[0] for w in at[0]), at[0][0][1], max(w[2] for w in at[0])) if len(at) == 1 else None


def out_of_step(lines, items, reach=3) -> list[int]:
    """Items read out of turn in their column: between two neighbours but above or below both, or
    first (last) although they stand below (above) the two items read next (before)."""
    flat = [(ln, _squash(" ".join(w[4] for w in ln))) for ln in lines]
    at = [(i, p) for i, b in enumerate(items) if (p := _place(b, flat))]
    out = []

    def column(*ps):
        return max(p[0] for p in ps) < min(p[2] for p in ps)
    for k, (i, b) in enumerate(at):
        before = [p for _, p in reversed(at[max(0, k - reach):k]) if column(p, b)][:2]
        after = [p for _, p in at[k + 1:k + 1 + reach] if column(p, b)][:2]
        if before and after:
            a, c = before[0], after[0]
            wrong = column(a, c) and a[1] < c[1] and not a[1] - 3 <= b[1] <= c[1] + 3
        elif len(after) == 2:
            wrong = column(*after) and after[0][1] < after[1][1] < b[1] - 3
        elif len(before) == 2:
            wrong = column(*before) and b[1] + 3 < before[1][1] < before[0][1]
        else:
            wrong = False
        if wrong:
            out.append(i)
    return out


def by_code(lines, items) -> list[dict]:
    """Possible problems the file itself shows, for the model to confirm or drop."""
    def flag(kind, i, why):
        return {"kind": kind, "item": i + 1, "text": _show(items[i]).split("] ", 1)[-1][:700], "why": why}
    return [flag("table", i, "No cell is marked as a header.") for i, b in enumerate(items) if no_headers(b)] + \
           [flag("order", i, "It stands elsewhere in the column than the passages read before and after it.") for i in out_of_step(lines, items)]


# -- a whole file ------------------------------------------------------------------------------

def review(path, progress=None, workers=8) -> dict:
    """{file, pages, pages_not_checked, problems: [{page, kind, item, text, why}], checked_by}"""
    from . import run_vlm
    items = blocks(path)
    if not any(items):
        raise ValueError(f"{Path(path).name} has no tags to review: run `pdfua tag` first")
    with pdfpage.open_pdf(path) as doc:
        lines = [_lines(doc[p]) for p in range(len(doc))]
        height = doc[0].rect.height if len(doc) else 0
        errors = []
        skip, failed, found, done = running(lines, height), set(), [], 0

        def page(p):
            try:
                return look(p)
            except run_vlm.NotConfigured:
                raise
            except Exception as e:  # one page lost to a failed call: say so, keep the rest
                errors.append(e)
                return p, True, []

        def look(p):
            png, out, bad = doc[p].png(dpi=DPI), [], False
            for q in QUESTIONS:
                got = ask(png, items[p], q)
                bad = bad or got is None
                out += got or []
            out += [{"kind": "missing", "item": 0, "text": t[:300], "why": "Drawn on the page, but nothing reads it."}
                    for t in unread(lines[p], items[p], skip)]
            out += by_code(lines[p], items[p])
            uniq = {(x["kind"], x["item"], x["text"] if x["kind"] == "missing" else ""): x for x in out}.values()
            return p, bad, [{"page": p + 1, **x} for x in uniq if confirm(png, x, items[p])]

        with ThreadPoolExecutor(max(1, workers)) as ex:
            for p, bad, got in ex.map(page, range(len(items))):
                found += got
                done += 1
                if bad:
                    failed.add(p + 1)
                if progress:
                    progress(done, len(items))
    if len(errors) == len(items):
        raise errors[0]
    return {"file": str(path), "pages": len(items), "pages_not_checked": sorted(failed), "problems": found, "checked_by": CHECKED_BY}


def report(r) -> str:
    """The review as Markdown, for a person to go through."""
    out = [f"# Review of {Path(r['file']).name}", "",
           f"{len(r['problems'])} possible problem{'s' * (len(r['problems']) != 1)} on {r['pages']} pages ({r['checked_by']}). "
           "Look at each one on the page. A clean list does not prove the file is right."]
    if r["pages_not_checked"]:
        out += ["", "Not fully checked, no usable answer: page " + ", ".join(map(str, r["pages_not_checked"])) + "."]
    for p in sorted({x["page"] for x in r["problems"]}):
        group = [x for x in r["problems"] if x["page"] == p]
        out += ["", f"## Page {p}", ""]
        for x in group:
            t = re.sub(r"\s+", " ", x["text"])
            out.append(f"- [ ] **{TITLE[x['kind']]}:** \"{t if len(t) < 160 else t[:157] + '...'}\". {x['why']}")
    return "\n".join(out) + "\n"
