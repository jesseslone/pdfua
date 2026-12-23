"""Read a tagged PDF back as a screen reader would walk it: structure tree order, with the
text of each element's marked content. Prints an outline; --json for machine use.

  python readback.py TAGGED.pdf [--json]
"""
from __future__ import annotations

import json
import re
import sys

import pikepdf
from pdfminer.pdfdevice import PDFDevice
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage


class MCDevice(PDFDevice):
    """Collects decoded text per MCID."""

    def __init__(self, rsrc):
        super().__init__(rsrc)
        self.stack, self.text, self.pos, self.last = [], {}, {}, None

    def begin_tag(self, tag, props=None):
        m = props.get("MCID") if isinstance(props, dict) else None
        self.stack.append(m)

    def end_tag(self):
        if self.stack:
            self.stack.pop()

    def render_string(self, textstate, seq, ncs, graphicstate):
        m = next((x for x in reversed(self.stack) if x is not None), None)
        if m is None:
            return
        font = textstate.font
        out = []
        for obj in seq:
            if isinstance(obj, bytes):
                for cid in font.decode(obj):
                    try:
                        out.append(font.to_unichr(cid))
                    except Exception:
                        pass
            elif isinstance(obj, (int, float)) and obj < -250 and out and not out[-1].isspace():
                out.append(" ")  # a kerning gap wider than a quarter em is a word space (TeX sets no spaces)
        new = "".join(out)
        prev = self.text.get(m, "")
        # a show operator placed by a new text position starts a new word, as a reader infers from the gap
        pos = (tuple(textstate.matrix), tuple(textstate.linematrix))
        if prev and new and pos != self.pos.get(m) and not prev[-1].isspace() and not new[0].isspace() \
                and not prev.endswith("-"):
            new = " " + new
        elif not prev and new and pos != self.last and not new[0].isspace():
            new = " " + new  # the first text of a tagged run, set at a new position: a word boundary
        self.pos[m] = self.last = pos
        self.text[m] = prev + new


def page_mcid_text(path):
    rsrc = PDFResourceManager()
    res = []
    with open(path, "rb") as f:
        for page in PDFPage.get_pages(f):
            dev = MCDevice(rsrc)
            PDFPageInterpreter(rsrc, dev).process_page(page)
            res.append(dev.text)
    return res


def walk(path):
    pdf = pikepdf.open(path)
    texts = page_mcid_text(path)
    pidx = {p.objgen: i for i, p in enumerate(pdf.pages)}
    out = []

    def rec(el, depth, pg):
        s = str(el.get("/S", ""))[1:]
        pg = pidx.get(el.Pg.objgen) if "/Pg" in el else pg  # a page no longer in the file: no content
        kids = el.get("/K")
        kids = kids if isinstance(kids, pikepdf.Array) else ([kids] if kids is not None else [])
        # content and child elements in their order in /K: a paragraph with an inline formula reads
        # "text, formula, more text", so each run of content is its own item between the children
        parts, first = [], True

        def flush():
            nonlocal parts, first
            text = re.sub(r"\s+", " ", "".join(parts)).strip()
            if first or text:
                out.append({"depth": depth, "role": s, "page": pg, "text": text, "el": list(el.objgen)})
            parts, first = [], False

        for k in kids:
            if isinstance(k, int) or (isinstance(k, pikepdf.Object) and k._type_code == pikepdf.ObjectType.integer):
                parts.append(texts[pg].get(int(k), "") if pg is not None else "")
            elif isinstance(k, pikepdf.Dictionary) and k.get("/Type") == "/MCR":
                kp = pidx.get(k.Pg.objgen) if "/Pg" in k else pg  # content on another page
                parts.append(" " + texts[kp].get(int(k.MCID), "") if kp is not None else "")
            elif isinstance(k, pikepdf.Dictionary) and "/S" in k:
                flush()
                rec(k, depth + 1, pg)
        flush()

    top = pdf.Root.StructTreeRoot.get("/K")
    for k in (top if isinstance(top, pikepdf.Array) else [top] if top is not None else []):
        if isinstance(k, pikepdf.Dictionary):
            rec(k, 0, 0)
    return out


if __name__ == "__main__":
    items = walk(sys.argv[1])
    if "--json" in sys.argv:
        print(json.dumps(items, indent=1))
    else:
        for it in items:
            print("  " * it["depth"] + f"{it['role']}" + (f": {it['text'][:90]}" if it["text"] else ""))
