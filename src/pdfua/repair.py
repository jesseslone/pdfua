"""Repair an already-tagged PDF without re-tagging it.

Someone's existing structure tree (their reading order, headings, tables) is kept. Only what
PDF/UA-1 checks fail on is fixed:

  document   Lang, Title, DisplayDocTitle, MarkInfo, the pdfuaid:part mark, a PDF 1.x header
  fonts      unembedded fonts get substitutes; missing Unicode maps completed; stale CIDSet/CharSet
  content    painted content outside any tag is marked as an Artifact (page furniture)
  tables     TH cells without a Scope get one (Column in the first row or a THead, else Row)
  links      annotations without Contents get the text under them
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
    """Text characters drawn inside a tagged MCID, inside an Artifact, or in neither; and the
    bounding box of every MCID's images and paths (for cropping figures)."""
    from pdfminer.pdfdevice import PDFDevice
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.utils import apply_matrix_pt

    class Census(PDFDevice):
        def __init__(self, rsrc):
            super().__init__(rsrc)
            self.stack, self.n, self.boxes = [], {"tagged": 0, "artifact": 0, "untagged": 0}, {}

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
            k, _ = self._where()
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
    boxes = []
    with open(path, "rb") as f:
        for page in PDFPage.get_pages(f):
            dev = Census(rsrc)
            PDFPageInterpreter(rsrc, dev).process_page(page)
            for k, v in dev.n.items():
                total[k] += v
            boxes.append(dev.boxes)
    return total, boxes


# -- content: untagged paint becomes Artifact --------------------------------------------------

def _form_has_tags(pdf, res, name):
    try:
        xo = res.XObject[name]
        return xo.get("/Subtype") == "/Form" and (b"MCID" in xo.read_bytes() or b"BDC" in xo.read_bytes())
    except Exception:
        return False


def artifact_untagged(pdf, pg):
    """Wrap painting operators that sit outside every marked-content sequence in /Artifact BMC..EMC.
    A path is wrapped from its first construction operator to its painting operator; text shows are
    wrapped one by one inside their BT..ET; a Form XObject that carries its own tags is left alone."""
    pg.contents_coalesce()
    ops = pikepdf.parse_content_stream(pg)
    res = pg.obj.get("/Resources", Dictionary())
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
        pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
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
    from .fonts import embed_fonts
    from .tag import annot_labels, redraw_dingbat_checks, complete_tounicode, complete_tounicode_cid, fix_font_dicts, \
        fix_filespecs, fix_hidden_ocr_fonts

    stats = {}
    with pikepdf.open(src) as pdf:
        if "/StructTreeRoot" not in pdf.Root:
            return {"error": "not tagged", "retag_advised": True}
    census, _ = _content_census(src)
    drawn = census["tagged"] + census["untagged"]
    share = census["tagged"] / drawn if drawn else 1.0
    stats["text_in_tags_before"] = round(share, 3)
    if share < min_tagged:
        return {**stats, "retag_advised": True,
                "error": f"only {share:.0%} of the text is inside the existing tags"}

    tmp = out.with_suffix(".fonts.pdf")
    fst = embed_fonts(src, tmp)  # copies when every font is embedded
    stats["fonts_substituted"] = fst.get("fonts_substituted", 0)

    with pikepdf.open(tmp) as pdf:
        root = pdf.Root.StructTreeRoot
        rm = _role_map(pdf)
        stats["artifacts_marked"] = sum(artifact_untagged(pdf, pg) for pg in pdf.pages)
        stats["th_scope_added"] = fix_th_scope(root, rm)

        # links and other annotations need Contents (7.18.1, 7.18.5)
        need = any("/Contents" not in a for pg in pdf.pages for a in pg.obj.get("/Annots", [])
                   if isinstance(a, Dictionary) and a.get("/Subtype") not in ("/Widget", "/Popup"))
        n = 0
        if need:
            with pdfpage.open_pdf(tmp) as fdoc:
                labels = annot_labels(pdf, list(fdoc))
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

        # formulas and figures without a text alternative
        formulas = [e for e, _ in _walk(root) if _std(e, rm) == "Formula"
                    and "/Alt" not in e and "/ActualText" not in e]
        figures = [e for e, _ in _walk(root) if _std(e, rm) == "Figure"
                   and "/Alt" not in e and "/ActualText" not in e]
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
            _, boxes = _content_census(tmp)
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
        stats["tounicode_completed"] = complete_tounicode(pdf) + complete_tounicode_cid(pdf)
        fix_font_dicts(pdf)
        stats["hidden_ocr_fonts_fixed"] = fix_hidden_ocr_fonts(pdf)
        stats["attachment_names_added"] = fix_filespecs(pdf)
        v = str(pdf.pdf_version)
        pdf.save(out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
                 force_version="1.7" if v >= "2" or not re.fullmatch(r"1\.[0-7]", v) else None)
    tmp.unlink(missing_ok=True)
    after, _ = _content_census(out)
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
