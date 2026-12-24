"""Read a tagged PDF back as a screen reader would walk it: structure tree order, with the
text of each element's marked content. Prints an outline; --json for machine use.

  python readback.py TAGGED.pdf [--json]
"""
from __future__ import annotations

import json
import math
import re
import sys

import pikepdf
from pdfminer.pdfdevice import PDFDevice
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.utils import apply_matrix_norm, apply_matrix_pt, mult_matrix


class MCDevice(PDFDevice):
    """Collects decoded text per MCID."""

    def __init__(self, rsrc):
        super().__init__(rsrc)
        self.said = []  # the text given for a piece in place of its letters: read once, at its first letter
        self.stack, self.text, self.end, self.last, self.ctm = [], {}, {}, None, (1, 0, 0, 1, 0, 0)

    def set_ctm(self, ctm):
        self.ctm = ctm

    @staticmethod
    def _apart(a, b):
        """Whether text starting at b reads as a new word after text that ended at a: on another line, or
        after a gap. Many files place every few letters by a position of their own."""
        if a is None:
            return True
        dx, dy = b[0] - a[0], b[1] - a[1]
        along, off = dx * a[2] + dy * a[3], abs(dy * a[2] - dx * a[3])
        size = min(a[4], b[4])
        return off > 0.3 * size or not -0.5 * size < along < 0.15 * size

    def begin_tag(self, tag, props=None):
        m = props.get("MCID") if isinstance(props, dict) else None
        self.stack.append(m)
        said = props.get("ActualText") if isinstance(props, dict) and m is None else None
        self.said.append(None if said is None else said.decode("utf-16", "ignore") if said[:2] in (b"\xfe\xff", b"\xff\xfe")
                         else said.decode("latin-1") if isinstance(said, bytes) else str(said))

    def end_tag(self):
        if self.stack:
            self.stack.pop()
            self.said.pop()

    def render_string(self, textstate, seq, ncs, graphicstate):
        m = next((x for x in reversed(self.stack) if x is not None), None)
        font, size, scale = textstate.font, textstate.fontsize, textstate.scaling * 0.01
        mat, (x, y) = mult_matrix(textstate.matrix, self.ctm), textstate.linematrix
        out, adv, upright = [], 0.0, font.is_vertical()
        for obj in seq:
            if isinstance(obj, bytes):
                for cid in font.decode(obj):
                    adv += font.char_width(cid) * size + textstate.charspace + (textstate.wordspace if cid == 32 else 0)
                    try:
                        out.append(font.to_unichr(cid))
                    except Exception:
                        pass
            elif isinstance(obj, (int, float)):
                adv -= obj * 0.001 * size
                if obj < -250 and out and not out[-1].isspace():
                    out.append(" ")  # a kerning gap wider than a quarter em is a word space (TeX sets no spaces)
        ex, ey = (x, y + adv) if upright else (x + adv * scale, y)
        textstate.linematrix = (ex, ey)
        ux, uy = apply_matrix_norm(mat, (0, 1) if upright else (1, 0))
        n = math.hypot(ux, uy) or 1
        em = abs(size) * math.hypot(*apply_matrix_norm(mat, (0, 1)))
        start = (*apply_matrix_pt(mat, (x, y + textstate.rise)), ux / n, uy / n, em or 1)
        end = (*apply_matrix_pt(mat, (ex, ey + textstate.rise)), ux / n, uy / n, em or 1)
        if m is None:
            return
        new = "".join(out)
        k = next((k for k, v in enumerate(self.said) if v is not None), None)
        if k is not None:
            new, self.said[k] = self.said[k], ""
        prev = self.text.get(m, "")
        if prev and new and not prev[-1].isspace() and not new[0].isspace() \
                and new[0] != "\u00ad" and not prev.endswith("-") and self._apart(self.end.get(m), start):
            new = " " + new
        elif not prev and new and new[0] != "\u00ad" and not new[0].isspace() and self._apart(self.last, start):
            new = " " + new  # the first text of a tagged run: a word boundary
        self.end[m] = self.last = end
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
            text = re.sub("\u00ad\\s*", "", "".join(parts))  # a soft hyphen only breaks the line: the word is one
            text = re.sub(r"\s+", " ", text).strip()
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
