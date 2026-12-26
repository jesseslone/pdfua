"""Text inside a nested graphic (a Form XObject) is drawn by one operator, so its lines cannot be
tagged one by one. `unwrap_text_forms` puts such a graphic's own operators into the page, where each
line can get its tag. A graphic is left alone when that could change how the page looks."""
from __future__ import annotations

import re

import pikepdf
from pikepdf import Dictionary, Name, Operator

SHOW = {"Tj", "TJ", "'", '"'}
# operator -> (resource category, which operand names it)
USES = {"Tf": ("/Font", 0), "Do": ("/XObject", 0), "gs": ("/ExtGState", 0), "sh": ("/Shading", 0),
        "cs": ("/ColorSpace", 0), "CS": ("/ColorSpace", 0), "scn": ("/Pattern", -1), "SCN": ("/Pattern", -1),
        "BDC": ("/Properties", 1), "DP": ("/Properties", 1)}


def _plain(gs) -> bool:
    """A graphics state that composites nothing: opaque, normal blending, no mask."""
    return float(gs.get("/ca", 1)) == 1 and float(gs.get("/CA", 1)) == 1 and \
        str(gs.get("/BM", "/Normal")) in ("/Normal", "/Compatible") and str(gs.get("/SMask", "/None")) == "/None"


def _only_faint(gs) -> bool:
    """Less than opaque, and nothing else."""
    return _plain(Dictionary({k: v for k, v in gs.items() if k not in ("/ca", "/CA")}))


# what a graphic of text alone may hold: letters do not lie over each other, so they can be faint one by one
TEXT_ONLY = SHOW | {"BT", "ET", "Tf", "Td", "TD", "Tm", "T*", "Tc", "Tw", "Tz", "TL", "Ts", "Tr", "gs", "q", "Q", "cm", "BMC", "BDC", "EMC",
                    "g", "G", "rg", "RG", "k", "K", "cs", "CS", "sc", "SC", "scn", "SCN"}


def _ops(x):
    return [(list(i.operands), i.operator) if not isinstance(i, pikepdf.ContentStreamInlineImage) else i
            for i in pikepdf.parse_content_stream(x)]


def _has_text(x, depth=0) -> bool:
    if depth > 5:
        return False
    for i in _ops(x):
        if isinstance(i, tuple) and str(i[1]) in SHOW:
            return True
    return any(y.get("/Subtype") == "/Form" and _has_text(y, depth + 1)
               for y in (x.get("/Resources", {}).get("/XObject") or {}).values())


def _unwrapped(x, res, tag, faint=False):
    """The operators that draw form x, with its resources added to res under new names; None when it
    has to stay as it is. faint: the graphic as a whole is drawn less than opaque."""
    ops = _ops(x)
    own = x.get("/Resources")
    if any(not isinstance(i, tuple) for i in ops):
        return None  # an inline picture may name colours of its own
    depth = 0
    for _, op in ops:
        depth += {"q": 1, "Q": -1}.get(str(op), 0)
        if depth < 0:
            return None
    if x.get("/Group") is not None:
        states = (own or {}).get("/ExtGState") or {}
        if any(not _plain(g) for g in states.values()):
            return None  # what is inside is blended as a group
        if faint and any(str(op) not in TEXT_ONLY for _, op in ops):
            return None
    names = {}
    if own is not None:
        for cat in {c for c, _ in USES.values()}:
            for k, v in (own.get(cat) or {}).items():
                if cat not in res:
                    res[cat] = Dictionary()
                new = f"/{tag}{re.sub(r'[^A-Za-z0-9]', '', k)}"
                while new in res[cat]:
                    new += "x"
                names[cat, k] = new
                if faint and cat == "/ExtGState":  # "opaque" was meant within the graphic
                    v = Dictionary({a: b for a, b in v.items() if a not in ("/ca", "/CA", "/BM", "/SMask")})
                res[cat][new] = v
    out = [([], Operator("q"))]
    if "/Matrix" in x:
        out.append(([float(v) for v in x.Matrix], Operator("cm")))
    b = [float(v) for v in x.BBox]
    out += [([min(b[0], b[2]), min(b[1], b[3]), abs(b[2] - b[0]), abs(b[3] - b[1])], Operator("re")),
            ([], Operator("W")), ([], Operator("n"))]
    for operands, op in ops:
        cat, at = USES.get(str(op), (None, 0))
        if cat and operands and isinstance(operands[at], pikepdf.Name) and (cat, str(operands[at])) in names:
            operands[at] = Name(names[cat, str(operands[at])])
        out.append((operands, op))
    return out + [([], Operator("Q"))] * (depth + 1)


def unwrap_text_forms(pdf) -> int:
    """Unwrap every form that holds text, forms inside forms too. Returns how many."""
    total = 0
    for pg in pdf.pages:
        for level in range(4):
            forms = pg.resources.get("/XObject") or {}
            try:
                wanted = {k for k, x in forms.items() if x.get("/Subtype") == "/Form" and "/OC" not in x and _has_text(x)}
            except Exception:  # noqa: BLE001 - an unreadable graphic stays as it is
                break
            if not wanted:
                break
            shared = pg.resources
            res = Dictionary({k: Dictionary(dict(v.items())) if isinstance(v, Dictionary) else v for k, v in shared.items()})
            out, stack, plain, faint, done = [], [], True, True, 0  # faint: at most less than opaque
            for i in pikepdf.parse_content_stream(pg):
                if isinstance(i, pikepdf.ContentStreamInlineImage):
                    out.append(i)
                    continue
                operands, op, o = list(i.operands), i.operator, str(i.operator)
                if o == "q":
                    stack.append((plain, faint))
                elif o == "Q" and stack:
                    plain, faint = stack.pop()
                elif o == "gs":
                    gs = (res.get("/ExtGState") or {}).get(str(operands[0]))
                    plain, faint = plain and (gs is None or _plain(gs)), faint and (gs is None or _only_faint(gs))
                if o == "Do" and str(operands[0]) in wanted:
                    x = forms[str(operands[0])]
                    if plain or faint or x.get("/Group") is None:
                        trial = Dictionary({k: Dictionary(dict(v.items())) if isinstance(v, Dictionary) else v for k, v in res.items()})
                        try:
                            new = _unwrapped(x, trial, f"U{level}n{done}", not plain and x.get("/Group") is not None)
                        except Exception:  # noqa: BLE001
                            new = None
                        if new:
                            out += new
                            res = trial
                            done += 1
                            continue
                out.append((operands, op))
            if not done:
                break
            total += done
            pg.obj.Resources = res
            pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    return total
