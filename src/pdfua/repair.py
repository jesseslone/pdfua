"""Repair an already-tagged PDF without re-tagging it.

Someone's existing structure tree (their reading order, headings, tables) is kept. Only what
PDF/UA-1 checks fail on is fixed:

  document   Lang, Title, DisplayDocTitle, MarkInfo, the pdfuaid:part mark, a PDF 1.x header
  fonts      unembedded fonts get substitutes; missing Unicode maps completed; stale CIDSet/CharSet
  content    painted content outside any tag is marked as an Artifact (page furniture)
  tables     TH cells without a Scope get one (Column in the first row or a THead, else Row)
  links      annotations without Contents get the text under them; a link tagged as something else
             (a contents entry's Reference) or not at all gets a Link element
  fields     form fields outside the tags get a Form element beside their label, and a name when
             they have none or one a form editor left behind ("undefined", "Check Box3")
  lost text  marked text that no tag refers to is put back beside the text drawn before it
  contents   a heading inside a TOC element moves in front of it
  formulas   Formula elements without Alt get the text they draw
  figures    Figure elements without Alt get one, written by the vision model from a crop (optional)

When most of the text is outside the tags the tree is too thin to keep: `repair` says so
(`retag_advised`), and the caller decides whether to re-tag from scratch.

    python -m pdfua.repair in.pdf out.pdf [--lang en-US] [--no-vlm]
"""
from __future__ import annotations

import argparse
import io
import json
import re
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, String

PAINT = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n", "sh", "Do", "INLINE IMAGE"}
PATH = {"m", "l", "c", "v", "y", "h", "re", "W", "W*"}
SHOW = {"Tj", "TJ", "'", '"'}


# -- measuring ---------------------------------------------------------------------------------

def _content_census(path):
    """Text characters drawn inside an MCID the structure refers to, inside an Artifact, or in neither
    (an MCID that leads nowhere is no tag: nothing in it is read); and the
    bounding box of every MCID's images and paths (for cropping figures), and where its text starts."""
    from pdfminer.pdfdevice import PDFDevice
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.utils import apply_matrix_pt, mult_matrix

    with pikepdf.open(path) as pdf:
        no = {pg.objgen: i for i, pg in enumerate(pdf.pages)}
        held = {(no.get(g), m) for g, m in _mcids(pdf.Root.StructTreeRoot)} if "/StructTreeRoot" in pdf.Root else set()

    class Census(PDFDevice):
        def __init__(self, rsrc):
            super().__init__(rsrc)
            self.stack, self.n, self.boxes = [], {"tagged": 0, "artifact": 0, "untagged": 0}, {}
            self.starts = {}

        def begin_tag(self, tag, props=None):
            m = props.get("MCID") if isinstance(props, dict) else None
            self.stack.append((getattr(tag, "name", str(tag)), m))

        def end_tag(self):
            if self.stack:
                self.stack.pop()

        def _where(self):
            if any(t == "Artifact" for t, _ in self.stack):
                return "artifact", None
            m = next((m for _, m in reversed(self.stack) if m is not None), None)
            return ("tagged", m) if m is not None else ("untagged", None)

        def _box(self, pts):
            k, m = self._where()
            if m is None:
                return
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            b = self.boxes.get(m)
            self.boxes[m] = (min(xs), min(ys), max(xs), max(ys)) if b is None else \
                (min(b[0], *xs), min(b[1], *ys), max(b[2], *xs), max(b[3], *ys))

        def render_string(self, textstate, seq, ncs, graphicstate):
            k, m = self._where()
            if m is not None and m not in self.starts:
                self.starts[m] = apply_matrix_pt(mult_matrix(textstate.matrix, self.ctm), textstate.linematrix)
            if k == "tagged" and (self.page, m) not in held:
                k = "untagged"
            self.n[k] += sum(len(o) for o in seq if isinstance(o, bytes))

        def render_image(self, name, stream):
            self._box([apply_matrix_pt(self.ctm, p) for p in ((0, 0), (1, 0), (0, 1), (1, 1))])

        def paint_path(self, gstate, stroke, fill, evenodd, path):
            pts = []
            for seg in path:
                for i in range(1, len(seg) - 1, 2):
                    pts.append(apply_matrix_pt(self.ctm, (seg[i], seg[i + 1])))
            if pts:
                self._box(pts)

    rsrc = PDFResourceManager()
    total = {"tagged": 0, "artifact": 0, "untagged": 0}
    boxes, starts = [], []
    with open(path, "rb") as f:
        for i, page in enumerate(PDFPage.get_pages(f)):
            dev = Census(rsrc)
            dev.page = i
            PDFPageInterpreter(rsrc, dev).process_page(page)
            for k, v in dev.n.items():
                total[k] += v
            boxes.append(dev.boxes)
            starts.append(dev.starts)
    return total, boxes, starts


# -- content: untagged paint becomes Artifact --------------------------------------------------

def _form_has_tags(pdf, res, name):
    try:
        xo = res.XObject[name]
        return xo.get("/Subtype") == "/Form" and (b"MCID" in xo.read_bytes() or b"BDC" in xo.read_bytes())
    except Exception:
        return False


def artifact_untagged(pdf, pg, seen=None):
    """Wrap painting operators that sit outside every marked-content sequence in /Artifact BMC..EMC.
    A path is wrapped from its first construction operator to its painting operator; text shows are
    wrapped one by one inside their BT..ET; a Form XObject that carries its own tags is gone through
    in the same way. `pg` is a page or such a form."""
    seen = set() if seen is None else seen
    form = isinstance(pg, pikepdf.Stream)
    if not form:
        pg.contents_coalesce()
    ops = pikepdf.parse_content_stream(pg)
    res = pg.get("/Resources", Dictionary()) if form else pg.obj.get("/Resources", Dictionary())
    out, depth, start, wrapped = [], 0, None, 0
    art = [pikepdf.ContentStreamInstruction([Name.Artifact], pikepdf.Operator("BMC"))]
    emc = [pikepdf.ContentStreamInstruction([], pikepdf.Operator("EMC"))]
    for ins in ops:
        op = str(ins.operator) if hasattr(ins, "operator") else "INLINE IMAGE"
        if isinstance(ins, pikepdf.ContentStreamInlineImage):
            op = "INLINE IMAGE"
        if op in ("BDC", "BMC"):
            depth += 1
        elif op == "EMC":
            depth = max(0, depth - 1)
        if depth or op in ("BDC", "BMC", "EMC"):
            out.append(ins)
            continue
        if op in PATH:
            if start is None:
                start = len(out)
            out.append(ins)
            continue
        if op in PAINT or op in SHOW:
            if op == "Do" and _form_has_tags(pdf, res, ins.operands[0]):
                start = None
                out.append(ins)
                x = res.XObject[ins.operands[0]]
                if x.objgen not in seen:
                    seen.add(x.objgen)
                    wrapped += artifact_untagged(pdf, x, seen)
                continue
            at = start if (start is not None and op in PAINT) else len(out)
            out[at:at] = art
            out.append(ins)
            out.extend(emc)
            wrapped += 1
            start = None
            continue
        out.append(ins)
    if wrapped:
        data = pikepdf.unparse_content_stream(out)
        if form:
            pg.write(data)
        else:
            pg.obj.Contents = pdf.make_stream(data)
    return wrapped


# -- structure walks ---------------------------------------------------------------------------

def _kids(e):
    k = e.get("/K")
    if k is None:
        return []
    return list(k) if isinstance(k, Array) else [k]


def _walk(e, parents=()):
    if not isinstance(e, Dictionary):
        return
    yield e, parents
    for k in _kids(e):
        if isinstance(k, Dictionary) and "/S" in k:
            yield from _walk(k, parents + (e,))


def _role_map(pdf):
    rm = pdf.Root.StructTreeRoot.get("/RoleMap", Dictionary())
    return {str(k): str(v) for k, v in rm.items()}


def _std(e, rm):
    s = str(e.get("/S", ""))
    seen = 0
    while s in rm and seen < 5:
        s, seen = rm[s], seen + 1
    return s.lstrip("/")


def _mcids(e, pg=None):
    """(page objgen, mcid) for every marked-content reference under e."""
    pg = e.get("/Pg", pg) if isinstance(e, Dictionary) else pg
    for k in _kids(e):
        if isinstance(k, int) or getattr(k, "_type_code", None) == pikepdf.ObjectType.integer:
            if pg is not None:
                yield pg.objgen, int(k)
        elif isinstance(k, Dictionary):
            if k.get("/Type") == "/MCR":
                p = k.get("/Pg", pg)
                if p is not None:
                    yield p.objgen, int(k.MCID)
            elif "/S" in k:
                yield from _mcids(k, pg)


def _says(e):
    """Whether an element has a text alternative; a blank one is none."""
    return any(str(e.get(k, "")).strip() for k in ("/Alt", "/ActualText"))


def _has_attr(e, key):
    a = e.get("/A")
    for d in (a if isinstance(a, Array) else [a]):
        if isinstance(d, Dictionary) and key in d:
            return True
    return False


def _add_attr(e, owner, key, value):
    a = e.get("/A")
    if isinstance(a, Dictionary) and a.get("/O") == owner:
        a[key] = value
        return
    d = Dictionary(O=owner)
    d[key] = value
    if a is None:
        e.A = d
    elif isinstance(a, Array):
        a.append(d)
    else:
        e.A = Array([a, d])


def fix_th_scope(root, rm):
    n = 0
    for t, _ in _walk(root):
        if _std(t, rm) != "Table":
            continue
        rows = []  # (in_thead, TR)
        for e, par in _walk(t):
            if _std(e, rm) == "TR":
                rows.append((any(_std(p, rm) == "THead" for p in par), e))
        for ri, (head, tr) in enumerate(rows):
            cells = [c for c in _kids(tr) if isinstance(c, Dictionary) and "/S" in c]
            for ci, c in enumerate(cells):
                if _std(c, rm) != "TH" or _has_attr(c, "/Scope") or _has_attr(c, "/Headers"):
                    continue
                scope = Name.Column if (head or ri == 0) else (Name.Row if ci == 0 else Name.Column)
                _add_attr(c, Name.Table, Name.Scope, scope)
                n += 1
    return n


def fix_toc(pdf, rm):
    """A TOC holds only TOC, TOCI and Caption: a heading (or other element) at its start moves in
    front of it, any other becomes an entry."""
    n = 0
    for toc, par in list(_walk(pdf.Root.StructTreeRoot)):
        if _std(toc, rm) != "TOC" or not par:
            continue
        keep, front = [], []
        for k in _kids(toc):
            if not (isinstance(k, Dictionary) and "/S" in k) or _std(k, rm) in ("TOC", "TOCI", "Caption"):
                keep.append(k)
                continue
            n += 1
            if keep:
                k.P = item = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.TOCI, P=toc, K=Array([k])))
                keep.append(item)
            else:
                k.P = par[-1]
                front.append(k)
        if n:
            toc.K = Array(keep)
        if front:
            kids = _kids(par[-1])
            at = next(i for i, k in enumerate(kids) if isinstance(k, Dictionary) and k.objgen == toc.objgen)
            par[-1].K = Array(kids[:at] + front + kids[at:])
    return n


def empty_headings(pdf, root, rm, texts):
    """A heading with no words (a blank line in a heading style) is announced as a heading that says
    nothing: it stays in the tree, but no longer as a heading."""
    pidx = {p.objgen: i for i, p in enumerate(pdf.pages)}
    n = 0
    for e, _ in _walk(root):
        if re.fullmatch(r"H[1-6]?", _std(e, rm)) and not any(_says(k) or _std(k, rm) in ("Figure", "Formula") for k, _ in _walk(e)) \
                and not _says(e) and not any(texts[pidx[g]].get(m, "").strip() for g, m in _mcids(e) if g in pidx):
            e.S = Name.NonStruct
            n += 1
    return n


def fix_heading_steps(root, rm):
    """A heading may not skip a level going down (7.4.2): H1, H4 becomes H1, H2, as the tagger does."""
    last = n = 0
    for e, _ in _walk(root):
        m = re.fullmatch(r"H([1-6])", _std(e, rm))
        if m:
            lv = min(int(m[1]), last + 1)
            if lv != int(m[1]):
                e.S = Name(f"/H{lv}")
                n += 1
            last = lv
    return n


def fix_rows(root, rm):
    """Only cells may stand in a table row (7.2): anything else moves into the cell before it."""
    n = 0
    for tr, _ in list(_walk(root)):
        if _std(tr, rm) != "TR":
            continue
        kids = _kids(tr)
        cells = [k for k in kids if isinstance(k, Dictionary) and "/S" in k and _std(k, rm) in ("TD", "TH")]
        stray = [k for k in kids if isinstance(k, Dictionary) and "/S" in k and _std(k, rm) not in ("TD", "TH")]
        if not cells or not stray:
            continue
        home, keep = cells[0], []
        front = []
        for k in kids:
            if any(k is s for s in stray):
                k.P = home
                if keep:
                    home.K = Array(_kids(home) + [k])
                else:
                    front.append(k)  # before the first cell: it goes to that cell's start
                n += 1
            else:
                keep.append(k)
                if isinstance(k, Dictionary) and "/S" in k:
                    home = k
        if front:
            cells[0].K = Array(front + _kids(cells[0]))
        tr.K = Array(keep)
    return n


def tag_quality(pdf, texts, rm):
    """What veraPDF does not see in tags kept as they were. Returns warnings in plain words."""
    pidx = {p.objgen: i for i, p in enumerate(pdf.pages)}
    total = in_heads = long_heads = heads = 0
    levels = set()
    for e, par in _walk(pdf.Root.StructTreeRoot):
        own = Dictionary(K=Array([k for k in _kids(e) if not (isinstance(k, Dictionary) and "/S" in k)]),
                         **({"Pg": e.Pg} if "/Pg" in e else {}))
        total += sum(len(texts[pidx[g]].get(m, "").strip()) for g, m in _mcids(own) if g in pidx)
        if re.fullmatch(r"H[1-6]?", _std(e, rm)):
            n = sum(len(texts[pidx[g]].get(m, "").strip()) for g, m in _mcids(e) if g in pidx)
            heads += n > 0
            in_heads += n
            long_heads += n > 200
            levels.add(_std(e, rm)) if n else None
    out = []
    if total > 400 and not heads:
        out.append("its tags have no headings, so a reader cannot jump between sections")
    if long_heads >= 3 or total > 1000 and in_heads > 0.4 * total:
        out.append(f"{in_heads / max(total, 1):.0%} of its text is tagged as headings ({long_heads} of them whole paragraphs)")
    if heads > 4 and len(levels) == 1 and levels != {"H"}:
        out.append(f"all of its {heads} headings are on one level")
    return out, heads


def quality(path) -> list:
    """What is wrong with a finished file's headings (see tag_quality)."""
    from . import readback
    with pikepdf.open(path) as pdf:
        return tag_quality(pdf, readback.page_mcid_text(path), _role_map(pdf))[0]


def _parents(pdf):
    """The parent tree as a writable number tree; made when missing."""
    root = pdf.Root.StructTreeRoot
    if "/ParentTree" not in root:
        root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array()))
    return pikepdf.NumberTree(root.ParentTree)


def _is_int(k):
    return isinstance(k, int) or getattr(k, "_type_code", None) == pikepdf.ObjectType.integer


def reattach_lost_text(pdf, texts):
    """Text marked with an MCID that no element refers to is never read. It joins the element that
    holds the marked text before it on the page (or after it, at the top of a page)."""
    root = pdf.Root.StructTreeRoot
    owner = {}
    for e, _ in _walk(root):
        for k in _kids(e):
            pg = e.get("/Pg")
            if isinstance(k, Dictionary) and k.get("/Type") == "/MCR":
                pg, k = k.get("/Pg", pg), k.MCID
            if _is_int(k) and pg is not None:
                owner[pg.objgen, int(k)] = e
    tree, n = _parents(pdf), 0
    for pno, pg in enumerate(pdf.pages):
        held = [m for g, m in owner if g == pg.objgen]
        for m in sorted(texts[pno]):
            if (pg.objgen, m) in owner or not texts[pno][m].strip() or not held:
                continue
            near = max((h for h in held if h < m), default=min(held))
            e = owner[pg.objgen, near]
            kids = _kids(e)
            at = next(i for i, k in enumerate(kids) if (_is_int(k) and int(k) == near) or
                      (isinstance(k, Dictionary) and k.get("/Type") == "/MCR" and int(k.MCID) == near))
            kids.insert(at + (near < m), Dictionary(Type=Name.MCR, Pg=pg.obj, MCID=m))
            e.K = Array(kids)
            owner[pg.objgen, m] = e
            held.append(m)
            _set_parent(tree, pg, m, e)
            n += 1
    return n


def lost_drawing(pdf):
    """Lines and shapes marked with an MCID that no element refers to (Word does this to the legend of a
    chart) become decoration. Only where nothing but lines is drawn: text and pictures say something, so
    those stay as they are, and veraPDF reports them if they are still lost."""
    held = {(pg, m) for pg, m in _mcids(pdf.Root.StructTreeRoot)}
    n = 0
    for pg in pdf.pages:
        ops = list(pikepdf.parse_content_stream(pg))
        open_, plain = [], []
        for i, ins in enumerate(ops):
            op = "INLINE IMAGE" if isinstance(ins, pikepdf.ContentStreamInlineImage) else str(ins.operator)
            if op in ("BDC", "BMC"):
                props = ins.operands[1] if len(ins.operands) > 1 else None
                m = props.get("/MCID") if isinstance(props, Dictionary) else None
                open_.append([i, None if m is None else int(m), False])
                for outer in open_[:-1]:
                    outer[2] = True  # it holds marks of its own
            elif op == "EMC" and open_:
                at, m, says = open_.pop()
                if m is not None and not says and (pg.objgen, m) not in held:
                    plain.append(at)
            elif open_ and (op in SHOW and op not in PAINT or op in ("Do", "INLINE IMAGE", "BI")):
                open_[-1][2] = True
        for at in plain:
            ops[at] = pikepdf.ContentStreamInstruction([Name.Artifact], pikepdf.Operator("BMC"))
        if plain:
            pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(ops))
            n += len(plain)
    return n


def _set_parent(tree, pg, mcid, e):
    sp = pg.obj.get("/StructParents")
    if sp is None or int(sp) not in tree:
        return
    row = tree[int(sp)]
    while len(row) <= mcid:
        row.append(None)
    row[mcid] = e


def place_annotations(pdf, starts, labels):
    """Every link inside a Link element and every form field inside a Form element (7.18.4, 7.18.5).
    Returns (links, fields, names given to fields)."""
    from .tag import SKIP_ANNOTS, _choice, name_fields
    root = pdf.Root.StructTreeRoot
    rm, tree = _role_map(pdf), _parents(pdf)
    owner, held = {}, {}
    for e, par in _walk(root):
        for g, m in _mcids(Dictionary(K=Array([k for k in _kids(e) if not (isinstance(k, Dictionary) and "/S" in k)]),
                                      **({"Pg": e.Pg} if "/Pg" in e else {}))):
            owner[g, m] = e
        for k in _kids(e):
            if isinstance(k, Dictionary) and k.get("/Type") == "/OBJR" and "/Obj" in k:
                held[k.Obj.objgen] = (e, par)
    key = max([int(pdf.Root.StructTreeRoot.get("/ParentTreeNextKey", 0)), *(int(k) + 1 for k in tree.keys())])
    links = fields = 0
    names = name_fields(pdf, labels)

    def under(e, role):
        while isinstance(e, Dictionary) and "/S" in e:
            if _std(e, rm) == role:
                return True
            e = e.get("/P")
        return False

    for pno, pg in enumerate(pdf.pages):
        for a in pg.obj.get("/Annots", []):
            sub = str(a.get("/Subtype", "")) if isinstance(a, Dictionary) else "/Popup"
            if sub in SKIP_ANNOTS or int(a.get("/F", 0)) & 2 or sub not in ("/Link", "/Widget"):
                continue
            role = "Link" if sub == "/Link" else "Form"
            e = held.get(a.objgen, (None, ()))[0]
            if e is not None and under(e, role):
                continue
            el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + role), Pg=pg.obj))
            if sub == "/Widget" and _choice(a) and "/Contents" in a:
                el.Alt = a.Contents
            if e is not None:  # tagged, but not as a link or field: the new element takes over its content
                kids = _kids(e)
                here = [k for k in kids if isinstance(k, Dictionary) and k.get("/Type") == "/OBJR"]
                own = [k for k in kids if isinstance(k, Dictionary) and k.get("/Type") == "/OBJR"
                       and "/Obj" in k and k.Obj.objgen == a.objgen]
                if len(here) == 1:
                    el.K, e.K = Array(kids), Array([el])
                    for g, m in _mcids(Dictionary(K=Array([k for k in kids if not (isinstance(k, Dictionary) and "/S" in k)]),
                                                  **({"Pg": e.Pg} if "/Pg" in e else {}))):
                        page = next((p for p in pdf.pages if p.objgen == g), None)
                        if page is not None:
                            _set_parent(tree, page, m, el)
                    for k in kids:
                        if isinstance(k, Dictionary) and "/S" in k:
                            k.P = el
                    if "/Pg" in e:
                        el.Pg = e.Pg
                else:
                    el.K = Array(own)
                    e.K = Array([el if isinstance(k, Dictionary) and k.get("/Type") == "/OBJR" and "/Obj" in k
                                 and k.Obj.objgen == a.objgen else k for k in kids])
                el.P = e
            else:
                host = _beside(a, starts[pno], owner, pg.objgen) or next((h for h, _ in _walk(root) if "/S" in h), None)
                while host is not None and _std(host, rm) in ("Link", "Form", "Span", "Lbl") and "/S" in host.get("/P", {}):
                    host = host.P
                if host is None:
                    continue
                el.K = Array([Dictionary(Type=Name.OBJR, Obj=a, Pg=pg.obj)])
                el.P = host
                host.K = Array(_kids(host) + [el])
            if "/StructParent" not in a:
                a.StructParent = key
                key += 1
            tree[int(a.StructParent)] = el
            links += role == "Link"
            fields += role == "Form"
    root.ParentTreeNextKey = key
    return links, fields, names


def _beside(a, starts, owner, page):
    """The element whose text stands nearest: on the annotation's line first, else above it."""
    x0, y0, x1, y1 = [float(v) for v in a.get("/Rect", [0, 0, 0, 0])]
    x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)

    def far(m):
        x, y = starts[m]
        off = max(0, y0 - 4 - y, y - y1 - 2)
        return (off > 0, off * (1 if y > y1 else 3), abs(x - x0) + (300 if x > x1 else 0))
    near = sorted((m for m in starts if (page, m) in owner), key=far)
    return owner[page, near[0]] if near else None


# -- the repair --------------------------------------------------------------------------------

def _figure_alt(page_png, box, page_box, dpi):
    """One model call: alt text for the crop of a figure."""
    from PIL import Image
    from . import run_vlm
    import base64
    l, b, r, t = page_box
    s = dpi / 72
    x0, y0, x1, y1 = box
    im = Image.open(io.BytesIO(page_png))
    crop = im.crop((max(0, int((x0 - l) * s) - 4), max(0, int((t - y1) * s) - 4),
                    min(im.width, int((x1 - l) * s) + 4), min(im.height, int((t - y0) * s) + 4)))
    if crop.width < 8 or crop.height < 8:
        return None
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    prompt = ("This image is a figure from a document. Write its alternative text for a screen-reader "
              "user, in the document's language: one short sentence, under 20 words, naming what it shows. "
              "A logo is 'Logo: <name>'. For a chart or diagram, say what it tells the reader (the main "
              "trend or key number). Leave out colours and layout unless they carry meaning, and do not "
              "start with 'Image of' or 'This image'. Reply with the text only.")
    txt, _ = run_vlm.call([{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}],
                     max_tokens=4000)
    txt = txt or ""
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip().strip('"')
    return txt[:600] or None


def repair(src, out, lang="auto", vlm=True, min_tagged=0.5):
    src, out = Path(src), Path(out)
    from . import pdfpage, readback
    from .fonts import embed_fonts, look_alikes, not_embedded
    from .tag import annot_labels, better_labels, redraw_dingbat_checks, complete_tounicode, complete_tounicode_cid, name_symbols, fix_font_dicts, \
        fix_filespecs, fix_hidden_ocr_fonts

    stats = {}
    with pikepdf.open(src) as pdf:
        if "/StructTreeRoot" not in pdf.Root:
            return {"error": "not tagged", "retag_advised": True}
    census, _, _ = _content_census(src)
    drawn = census["tagged"] + census["untagged"]
    share = census["tagged"] / drawn if drawn else 1.0
    stats["text_in_tags_before"] = round(share, 3)
    if share < min_tagged:
        return {**stats, "retag_advised": True,
                "error": f"only {share:.0%} of the text is inside the existing tags"}

    tmp = out.with_suffix(".fonts.pdf")
    fst = embed_fonts(src, tmp)  # copies when every font is embedded
    stats["fonts_embedded"] = fst.get("fonts_substituted", 0)
    stats["fonts_not_embedded"] = not_embedded(fst)
    stats["font_look_alikes"] = look_alikes(fst)

    with pikepdf.open(tmp) as pdf:
        root = pdf.Root.StructTreeRoot
        rm = _role_map(pdf)
        stats["artifacts_marked"] = sum(artifact_untagged(pdf, pg) for pg in pdf.pages)
        stats["th_scope_added"] = fix_th_scope(root, rm)

        stats["lost_text_reattached"] = reattach_lost_text(pdf, readback.page_mcid_text(tmp))
        stats["lost_drawing_marked"] = lost_drawing(pdf)
        stats["toc_elements_moved"] = fix_toc(pdf, rm)
        stats["empty_headings_removed"] = empty_headings(pdf, root, rm, readback.page_mcid_text(tmp))
        stats["heading_levels_fixed"] = fix_heading_steps(root, rm)
        stats["row_contents_fixed"] = fix_rows(root, rm)

        # links and other annotations need Contents (7.18.1, 7.18.5)
        labels = {}
        if any(pg.obj.get("/Annots") for pg in pdf.pages):
            with pdfpage.open_pdf(tmp) as fdoc:
                labels = annot_labels(pdf, list(fdoc))
                if vlm:
                    better_labels(pdf, list(fdoc), labels)
        need = any("/Contents" not in a for pg in pdf.pages for a in pg.obj.get("/Annots", [])
                   if isinstance(a, Dictionary) and a.get("/Subtype") not in ("/Widget", "/Popup"))
        n = 0
        if need:
            for pno, pg in enumerate(pdf.pages):
                for a in pg.obj.get("/Annots", []):
                    if not isinstance(a, Dictionary) or "/Contents" in a or \
                            a.get("/Subtype") in ("/Widget", "/Popup"):
                        continue
                    t = labels.get((pno, a.objgen)) or ""
                    if a.get("/Subtype") == "/Link":
                        uri = a.get("/A", {}).get("/URI") if isinstance(a.get("/A"), Dictionary) else None
                        t = t or (f"Link to {uri}" if uri else "Link")
                    a.Contents = String(t or str(a.get("/Subtype", "/Annotation")).lstrip("/"))
                    n += 1
        stats["annotation_contents_added"] = n
        if labels:
            stats["links_tagged"], stats["fields_tagged"], stats["fields_named"] = \
                place_annotations(pdf, _content_census(tmp)[2], labels)

        # the Tab key follows the tags on pages with annotations (7.18.3)
        n = 0
        for pg in pdf.pages:
            if pg.obj.get("/Annots") and pg.obj.get("/Tabs") != Name.S:
                pg.obj.Tabs = Name.S
                n += 1
        stats["tab_order_set"] = n

        # formulas and figures without a text alternative
        formulas = [e for e, _ in _walk(root) if _std(e, rm) == "Formula"
                    and not _says(e)]
        figures = [e for e, _ in _walk(root) if _std(e, rm) == "Figure"
                   and not _says(e)]
        pidx = {p.objgen: i for i, p in enumerate(pdf.pages)}
        if formulas:
            texts = readback.page_mcid_text(tmp)
            for e in formulas:
                t = " ".join(texts[pidx[g]].get(m, "") for g, m in _mcids(e) if g in pidx)
                t = re.sub(r"[\ufe00-\ufe0f\u200b-\u200d]", "", t)  # variation selectors are noise to a reader
                e.Alt = String(re.sub(r"\s+", " ", t).strip() or "Mathematical expression")
        stats["formula_alt_added"] = len(formulas)
        fig_done = fig_model = 0
        if figures:
            _, boxes, _ = _content_census(tmp)
            fdoc = pdfpage.open_pdf(tmp) if vlm else None
            pngs = {}
            for e in figures:
                bb = e.get("/A", {}).get("/BBox") if isinstance(e.get("/A"), Dictionary) else None
                refs = list(_mcids(e))
                box = [float(v) for v in bb] if bb is not None else None
                pno = pidx.get(refs[0][0]) if refs else pidx.get(e.Pg.objgen) if "/Pg" in e else None
                if box is None and refs:
                    bs = [boxes[pidx[g]].get(m) for g, m in refs if g in pidx]
                    bs = [b for b in bs if b]
                    if bs:
                        box = (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
                alt = None
                if vlm and box is not None and pno is not None:
                    try:
                        if pno not in pngs:
                            pngs[pno] = fdoc[pno].png(dpi=150)
                        cb = [float(v) for v in pdf.pages[pno].obj.get("/CropBox", pdf.pages[pno].obj.MediaBox)]
                        alt = _figure_alt(pngs[pno], box, cb, 150)
                        fig_model += alt is not None
                    except Exception:  # noqa: BLE001 - a missing description falls back to a placeholder
                        alt = None
                e.Alt = String(alt or "Figure")
                fig_done += 1
            if fdoc:
                fdoc.close()
        stats["figure_alt_added"] = fig_done
        stats["figure_alt_by_model"] = fig_model
        stats["figure_alt_placeholder"] = fig_done - fig_model

        # layers: the configuration needs a name (7.10)
        oc = pdf.Root.get("/OCProperties")
        if isinstance(oc, Dictionary):
            for c in [oc.get("/D"), *(oc.get("/Configs") or [])]:
                if isinstance(c, Dictionary) and not str(c.get("/Name", "")).strip():
                    c.Name = String("Default")

        stats["pages"] = len(pdf.pages)
        stats["tag_warnings"], stats["headings"] = tag_quality(pdf, readback.page_mcid_text(tmp), rm)

        # document-level entries
        if "/Lang" not in pdf.Root or not str(pdf.Root.Lang).strip():
            if lang in ("", "auto"):
                from .docmeta import detect_lang
                from . import pdfpage
                d = pdfpage.open_pdf(src)
                try:
                    lang = detect_lang(" ".join(d[i].text() for i in range(min(len(d), 8))))
                finally:
                    d.close()
            pdf.Root.Lang = String(lang)
            stats["lang_set"] = lang
        title = str(pdf.docinfo.get("/Title", "")).strip()
        from .docmeta import modern_metadata
        modern_metadata(pdf)
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            title = title or str(meta.get("dc:title", "") or "").strip()
            if not title:
                texts = readback.page_mcid_text(tmp)
                h = next((e for e, _ in _walk(root) if re.fullmatch(r"H1?|Title", _std(e, rm))), None)
                if h is not None:
                    title = " ".join(texts[pidx[g]].get(m, "") for g, m in _mcids(h) if g in pidx).strip()
                title = re.sub(r"\s+", " ", title)[:200] or src.stem
                stats["title_set"] = title
            meta["dc:title"] = title
            meta["pdfuaid:part"] = "1"
        pdf.docinfo[Name.Title] = title
        vp = pdf.Root.get("/ViewerPreferences")
        if not isinstance(vp, Dictionary):
            pdf.Root.ViewerPreferences = vp = Dictionary()
        vp.DisplayDocTitle = True
        mi = pdf.Root.get("/MarkInfo")
        if not isinstance(mi, Dictionary):
            pdf.Root.MarkInfo = mi = Dictionary()
        mi.Marked = True
        if "/Suspects" in mi:
            mi.Suspects = False

        stats["checkmarks_redrawn"] = redraw_dingbat_checks(pdf)
        stats["tounicode_completed"] = complete_tounicode(pdf) + complete_tounicode_cid(pdf) + name_symbols(pdf)
        fix_font_dicts(pdf)
        stats["hidden_ocr_fonts_fixed"] = fix_hidden_ocr_fonts(pdf)
        stats["attachment_names_added"] = fix_filespecs(pdf)
        v = str(pdf.pdf_version)
        pdf.save(out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
                 force_version="1.7" if v >= "2" or not re.fullmatch(r"1\.[0-7]", v) else None)
    tmp.unlink(missing_ok=True)
    after, _, _ = _content_census(out)
    d = after["tagged"] + after["untagged"]
    stats["text_in_tags"] = round(after["tagged"] / d, 3) if d else 1.0
    stats["text_marked_artifact"] = after["artifact"] - census["artifact"]
    stats["retag_advised"] = False
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pdf")
    ap.add_argument("out")
    ap.add_argument("--lang", default="auto")
    ap.add_argument("--no-vlm", action="store_true", help="no model calls: figures get a placeholder Alt")
    a = ap.parse_args(argv)
    print(json.dumps(repair(a.pdf, a.out, a.lang, not a.no_vlm)))


if __name__ == "__main__":
    main()
