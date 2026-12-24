"""`pdfua listen`: what a screen reader says for a tagged PDF, line by line, and what would sound wrong.

Follows the tags the way a reader does: headings with their level, lists with their length and each
item's marker, table cells with the column and row heads that apply, links, pictures, form fields,
changes of language. Readers word these differently and people set how much is said; the order, and
what is said at all, come from the file. The points listed are things code can hear: a skipped
number, a marker that is not a label, a cell without a head, a link or picture that says nothing.

Keep the output of a file a person has checked: `pdfua listen new.pdf --against checked.txt` shows
what has changed since.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name

from . import readback
from .repair import _role_map, _std
from .tag import BULLETS, COUNTED, list_numbering

SKIP = {"NonStruct", "Private", "Artifact"}
GROUPS = {"Document", "Part", "Art", "Sect", "Div", "TOC", "Index"}
INLINE = {"Span", "Quote", "Em", "Strong", "Code", "Reference", "BibEntry", "Sub"}
FIELD = {"/Btn": "button", "/Tx": "text field", "/Ch": "choice", "/Sig": "signature field"}


def _attr(e, key):
    a = e.get("/A")
    for x in a if isinstance(a, Array) else [a]:
        if isinstance(x, Dictionary) and key in x:
            return x[key]
    return None


def _squeeze(t) -> str:
    return re.sub(r"\s+", " ", re.sub("\u00ad\\s*", "", t)).strip()


def _up(d, key):
    while isinstance(d, Dictionary):
        if key in d:
            return d[key]
        d = d.get("/Parent")
    return None


class Reading:
    def __init__(self, path):
        self.pdf = pikepdf.open(path)
        self.texts = readback.page_mcid_text(path)
        self.pages = {p.objgen: i for i, p in enumerate(self.pdf.pages)}
        self.roles = _role_map(self.pdf) if "/StructTreeRoot" in self.pdf.Root else {}
        self.lines, self.points = [], []
        self.page = None
        self.last_heading = 0
        self.lang = str(self.pdf.Root.get("/Lang", "") or "")

    # -- output
    def say(self, text, depth=0):
        self.lines.append("  " * depth + text)

    def point(self, text):
        self.points.append((self.page, text))

    def turn_to(self, e, page):
        """The page an element is on, said when it changes."""
        page = self.pages.get(e.Pg.objgen, page) if "/Pg" in e else page
        if page is not None and page != self.page and any(isinstance(k, int) for k in self.kids(e)):
            self.page = page
            self.lines.append(f"-- page {page + 1} --")
        return page

    # -- the tree
    @staticmethod
    def kids(e):
        k = e.get("/K")
        return list(k) if isinstance(k, Array) else [] if k is None else [k]

    def elements(self, e, *names):
        return [k for k in self.kids(e) if isinstance(k, Dictionary) and "/S" in k and (not names or _std(k, self.roles) in names)]

    def first_page(self, e, page=None):
        page = self.pages.get(e.Pg.objgen, page) if "/Pg" in e else page
        if page is not None:
            return page
        return next((p for k in self.elements(e) if (p := self.first_page(k)) is not None), None)

    def text(self, e, page=None, mark=True) -> str:
        """The words of an element in the order they are read; links, pictures, maths and fields inside
        say what they are when mark is set."""
        page = self.pages.get(e.Pg.objgen, page) if "/Pg" in e else page
        if "/ActualText" in e:
            return str(e.ActualText)
        out = []
        for k in self.kids(e):
            if isinstance(k, int):
                out.append(self.texts[page].get(int(k), "") if page is not None else "")
            elif not isinstance(k, Dictionary):
                continue
            elif k.get("/Type") == "/MCR":
                p = self.pages.get(k.Pg.objgen) if "/Pg" in k else page
                out.append(" " + self.texts[p].get(int(k.MCID), "") if p is not None else "")
            elif "/S" in k:
                role = _std(k, self.roles)
                if role in SKIP or role == "L":
                    continue
                inner = self.text(k, page, mark)
                if not mark:
                    out.append(inner)
                elif role == "Link":
                    out.append(self.link(k, inner))
                elif role in ("Figure", "Formula"):
                    out.append(f" [{'picture' if role == 'Figure' else 'formula'}: {str(k.get('/Alt', '')) or inner or 'no description'}] ")
                elif role == "Form":
                    out.append(f" [{self.field(k)}] ")
                else:
                    out.append(("" if role in INLINE else " ") + inner)
        return "".join(out)

    def objects(self, e):
        return [k.Obj for k in self.kids(e) if isinstance(k, Dictionary) and k.get("/Type") == "/OBJR" and "/Obj" in k]

    def link(self, e, inner):
        words = _squeeze(inner)
        name = words or str(e.get("/Alt", "")) or next((str(o.Contents) for o in self.objects(e) if "/Contents" in o), "")
        if not name.strip():
            self.point("a link says nothing")
        pad = inner[:1].isspace() and " " or ""
        return f"{pad}[link: {name.strip() or 'no words'}]" + (" " if inner[-1:].isspace() else "")

    def field(self, e):
        for o in self.objects(e):
            kind = str(_up(o, "/FT"))
            flags = int(_up(o, "/Ff") or 0)
            what = FIELD.get(kind, "field")
            if kind == "/Btn" and not flags & 1 << 16:
                what = "radio button" if flags & 1 << 15 else "check box"
            name = str(_up(o, "/TU") or "").strip()
            if not name:
                name = str(e.get("/Alt", "")).strip()
            if not name:
                self.point(f"a {what} has no name")
            return f"{what}: {name or 'no name'}"
        return f"field: {e.get('/Alt', '')}"

    # -- reading
    def read(self, e, page=None, depth=0):
        role = _std(e, self.roles)
        if role in SKIP:
            return
        page = self.turn_to(e, page)
        lang = str(e.get("/Lang", "") or "")
        if lang and lang.split("-")[0].lower() != self.lang.split("-")[0].lower() and role not in ("Figure",):
            self.say(f"({lang})", depth)
        if role == "Title" or re.fullmatch(r"H[1-6]?", role):
            return self.heading(e, role, page, depth)
        if role == "L":
            return self.list(e, page, depth)
        if role == "Table":
            return self.table(e, page, depth)
        if role in ("Figure", "Formula"):
            alt = str(e.get("/Alt", "")).strip()
            words = _squeeze(self.text(e, page))
            if role == "Figure" and (not alt or alt.lower() in ("figure", "image", "picture")):
                self.point("a picture has no description")
            self.say(f"{'picture' if role == 'Figure' else 'formula'}: {alt or words or 'no description'}", depth)
        elif role == "Link":
            self.say(self.link(e, self.text(e, page)).strip(), depth)
        elif role == "Form":
            self.say(self.field(e), depth)
        elif role in GROUPS and not any(isinstance(k, int) for k in self.kids(e)):
            for k in self.elements(e):
                self.read(k, page, depth)
        else:
            blocks = [k for k in self.elements(e) if _std(k, self.roles) not in INLINE | {"Link", "Figure", "Formula", "Form", "Lbl", "Annot"}]
            own = any(isinstance(k, int) for k in self.kids(e)) or len(blocks) < len(self.elements(e))
            if own:
                words = _squeeze(self.text(e, page)) if not blocks else _squeeze(self.text_without(e, page, blocks))
                if words:
                    self.say({"Note": "footnote: ", "Caption": "caption: ", "BlockQuote": "quotation: ", "TOCI": "contents: "}.get(role, "") + words, depth)
            for k in blocks:
                self.read(k, page, depth)

    def text_without(self, e, page, blocks):
        gone = {b.objgen for b in blocks}
        kids = [k for k in self.kids(e) if not (isinstance(k, Dictionary) and "/S" in k and k.objgen in gone)]
        d = Dictionary(S=e.S, K=Array(kids))
        if "/Pg" in e:
            d.Pg = e.Pg
        return self.text(d, page)

    def heading(self, e, role, page, depth):
        level = int(role[1]) if len(role) == 2 else 1
        words = _squeeze(self.text(e, page))
        if not words:
            self.point("an empty heading")
        if level > self.last_heading + 1:
            self.point(f"heading level {level} after level {self.last_heading or 'none'}: \"{words[:60]}\"")
        self.last_heading = level
        self.say(f"heading level {level}: {words}", depth)

    def list(self, e, page, depth):
        items = self.elements(e, "LI")
        page = self.first_page(e, page)
        said, n = [], 0
        self.say(f"list, {len(items)} item{'s' * (len(items) != 1)}", depth)
        for k in self.elements(e):
            role = _std(k, self.roles)
            if role != "LI":
                self.read(k, page, depth + (role == "L"))
                continue
            n += 1
            p = self.first_page(k, page)
            if p is not None and p != self.page:
                self.page = p
                self.lines.append(f"-- page {p + 1} --")
            label = _squeeze(" ".join(self.text(x, p) for x in self.elements(k, "Lbl")))
            bodies = self.elements(k, "LBody")
            blocks = [x for b in bodies for x in self.elements(b)
                      if _std(x, self.roles) not in INLINE | {"Link", "Figure", "Formula", "Form", "Lbl", "Annot"}]
            words = _squeeze(" ".join(self.text_without(b, p, blocks) for b in bodies))
            if label:
                said.append(label)
            elif words and (words.split()[0] in BULLETS or COUNTED.fullmatch(words.split()[0])):
                self.point(f'a list marker is read as part of the text: "{words[:50]}"')
            self.say(f"{label or '-'} {words}".rstrip(), depth + 1)
            if not words and not blocks:
                self.point(f"list item {label or n} is empty")
            for x in blocks:
                self.read(x, p, depth + 2)
        self.say("end of list", depth)
        if said:
            self.markers(e, said)

    def markers(self, e, said):
        want, have = list_numbering(said), str(_attr(e, "/ListNumbering") or "/None")[1:]
        kinds = {"Disc": "bullet", "Circle": "bullet", "Square": "bullet"}
        if have == "None":
            self.point(f'a list marked "{said[0]}" does not say how it is numbered')
        elif kinds.get(want, want) != kinds.get(have, have) and have not in ("Ordered", "Unordered"):
            self.point(f'a list marked "{said[0]}" says it is numbered {have}')
        at = [_count(t, want) for t in said]
        for a, b, t in zip(at, at[1:], said[1:]):
            if a is not None and b is not None and b != a + 1:
                self.point(f'"{t}" follows "{said[at.index(a)]}" in a list')
                break

    def table(self, e, page, depth):
        rows = []

        def collect(x):
            for k in self.elements(x):
                r = _std(k, self.roles)
                if r == "TR":
                    rows.append(k)
                elif r in ("THead", "TBody", "TFoot"):
                    collect(k)
                elif r == "Caption":
                    self.read(k, page, depth)
        page = self.first_page(e, page)
        if page is not None and page != self.page:
            self.page = page
            self.lines.append(f"-- page {page + 1} --")
        collect(e)
        grid, taken = [], {}
        for r, tr in enumerate(rows):
            c, line = 0, []
            for cell in self.elements(tr, "TH", "TD"):
                while (r, c) in taken:
                    c += 1
                cs, rs = (int(_attr(cell, k) or 1) for k in ("/ColSpan", "/RowSpan"))
                line.append((c, cs, cell))
                for i in range(rs):
                    for j in range(cs):
                        taken[r + i, c + j] = cell
                c += cs
            grid.append(line)
        width = max((c + n for line in grid for c, n, _ in line), default=0)
        self.say(f"table, {len(rows)} row{'s' * (len(rows) != 1)}, {width} column{'s' * (width != 1)}", depth)
        heads, bare = {}, 0
        for line in grid:
            row_head = ""
            new = {}
            for c, n, cell in line:
                words = _squeeze(self.text(cell, page))
                th, scope = _std(cell, self.roles) == "TH", str(_attr(cell, "/Scope") or "")
                if th and scope != "/Row":
                    for j in range(c, c + n):
                        new[j] = words
                    if words:
                        self.say(f"column head: {words}", depth + 1)
                elif th:
                    row_head = words
                    self.say(f"row head: {words}", depth + 1)
                else:
                    over = [h for h in dict.fromkeys(heads.get(j, "") for j in range(c, c + n)) if h]
                    if words and not over and not row_head:
                        bare += 1
                    self.say(f"{', '.join(over) or f'column {c + 1}'}: {words or 'blank'}", depth + 1)
            if new and len(new) == sum(n for _, n, _ in line):  # a row of heads: a new one below another adds to it
                for j, w in new.items():
                    heads[j] = w or heads.get(j, "")
        self.say("end of table", depth)
        if bare:
            self.point(f"{bare} table cell{'s are' if bare > 1 else ' is'} read without a column or row head")


def _count(t, kind):
    """The place in its row of a marker: 3 for "3.", "c)" or "iii."; None for what does not count."""
    n = re.sub(r"[^0-9A-Za-z.]", "", t).strip(".")
    if kind == "Decimal":
        return int(n) if n.isdigit() else None
    if kind.endswith("Alpha"):
        return ord(n.lower()) - 96 if len(n) == 1 and n.isalpha() else None
    if kind.endswith("Roman"):
        v = [{"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}.get(ch) for ch in n.lower()]
        return None if None in v or not v else sum(-a if a < b else a for a, b in zip(v, v[1:] + [0]))
    return None


def listen(path):
    """{lines: [what is said], points: [(page from 1 or None, what would sound wrong)]}"""
    r = Reading(path)
    root = r.pdf.Root.get("/StructTreeRoot")
    title = str((r.pdf.docinfo.get("/Title") if r.pdf.trailer.get("/Info") is not None else "") or "")
    r.say(f"document: {title or Path(path).stem}" + (f" ({r.lang})" if r.lang else ""))
    if root is None:
        r.point("the file has no tags: a screen reader guesses")
    else:
        for e in r.kids(root):
            if isinstance(e, Dictionary) and "/S" in e:
                r.read(e)
    if not r.lang:
        r.point("the document does not say its language")
    r.pdf.close()
    return {"lines": r.lines, "points": [(None if p is None else p + 1, t) for p, t in r.points]}


def changes(old: str, new: list[str]) -> list[str]:
    """What is said differently from a reading a person has checked."""
    return [x for x in difflib.unified_diff(old.splitlines(), new, "checked", "now", lineterm="", n=1)]
