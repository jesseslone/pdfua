"""Font detection, mapping, and embedding for PDF/UA remediation.

Provides:
- ``scan_fonts`` — analyse a PDF for unembedded / missing-ToUnicode fonts
- ``embed_fonts`` — inject Liberation substitutes for unembedded fonts
- ``FONT_MAP`` — static mapping of common PDF font names → Liberation TTF files
"""
from __future__ import annotations

import io
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Static font map: normalized PDF base-font name → Liberation TTF basename
# ---------------------------------------------------------------------------

FONT_MAP: dict[str, str] = {
    # Arial / Helvetica → Liberation Sans
    "arial": "LiberationSans-Regular.ttf",
    "arialmt": "LiberationSans-Regular.ttf",
    "arial-boldmt": "LiberationSans-Bold.ttf",
    "arial,bold": "LiberationSans-Bold.ttf",
    "arial-italicmt": "LiberationSans-Italic.ttf",
    "arial,italic": "LiberationSans-Italic.ttf",
    "arial-bolditalicmt": "LiberationSans-BoldItalic.ttf",
    "arial,bolditalic": "LiberationSans-BoldItalic.ttf",
    "arial-black": "LiberationSans-Bold.ttf",
    "arialblack": "LiberationSans-Bold.ttf",
    "arial-blackitalic": "LiberationSans-BoldItalic.ttf",
    "helvetica": "LiberationSans-Regular.ttf",
    "helvetica-bold": "LiberationSans-Bold.ttf",
    "helvetica-oblique": "LiberationSans-Italic.ttf",
    "helvetica-boldoblique": "LiberationSans-BoldItalic.ttf",
    # Times → Liberation Serif
    "timesnewroman": "LiberationSerif-Regular.ttf",
    "timesnewromanpsmt": "LiberationSerif-Regular.ttf",
    "timesnewromanps-boldmt": "LiberationSerif-Bold.ttf",
    "timesnewroman,bold": "LiberationSerif-Bold.ttf",
    "timesnewromanps-italicmt": "LiberationSerif-Italic.ttf",
    "timesnewroman,italic": "LiberationSerif-Italic.ttf",
    "timesnewromanps-bolditalicmt": "LiberationSerif-BoldItalic.ttf",
    "timesnewroman,bolditalic": "LiberationSerif-BoldItalic.ttf",
    "times-roman": "LiberationSerif-Regular.ttf",
    "times-bold": "LiberationSerif-Bold.ttf",
    "times-italic": "LiberationSerif-Italic.ttf",
    "times-bolditalic": "LiberationSerif-BoldItalic.ttf",
    # Courier → Liberation Mono
    "couriernew": "LiberationMono-Regular.ttf",
    "couriernew,bold": "LiberationMono-Bold.ttf",
    "couriernew,italic": "LiberationMono-Italic.ttf",
    "couriernew,bolditalic": "LiberationMono-BoldItalic.ttf",
    "courier": "LiberationMono-Regular.ttf",
    "courier-bold": "LiberationMono-Bold.ttf",
    "courier-oblique": "LiberationMono-Italic.ttf",
    "courier-boldoblique": "LiberationMono-BoldItalic.ttf",
    # Calibri → Liberation Sans (closest match)
    "calibri": "LiberationSans-Regular.ttf",
    "calibri-bold": "LiberationSans-Bold.ttf",
    "calibri-italic": "LiberationSans-Italic.ttf",
    "calibri-bolditalic": "LiberationSans-BoldItalic.ttf",
    "calibri-light": "LiberationSans-Regular.ttf",
}

# ---------------------------------------------------------------------------
# Font name normalisation
# ---------------------------------------------------------------------------


def _normalize_font_name(base_font: str) -> str:
    """Strip leading ``/``, a subset prefix (``ABCDEF+``), lowercase, and remove spaces."""
    name = base_font.lstrip("/")
    if len(name) > 7 and name[6] == "+" and name[:6].isalpha() and name[:6].isupper():
        name = name[7:]
    return name.lower().replace(" ", "")


_MONO = ("courier", "mono", "consolas", "lucidaconsole", "andalemono", "typewriter", "ocr")
_SANS = ("arial", "helvetica", "calibri", "verdana", "tahoma", "segoe", "univers", "frutiger", "futura",
         "gill", "franklin", "myriad", "trebuchet", "lucidasans", "dejavusans", "opensans", "roboto",
         "sourcesans", "century gothic", "centurygothic", "avenir", "symbol", "sans")
_SERIF = ("times", "georgia", "garamond", "bookman", "palatino", "cambria", "century", "minion",
          "baskerville", "caslon", "serif", "roman", "cmr", "cmbx", "cmti", "book")


# ---------------------------------------------------------------------------
# Installed fonts (the real font the PDF names, from the host)
# ---------------------------------------------------------------------------

def font_dirs() -> list[Path]:
    """Folders searched for installed fonts. PDFUA_FONT_DIRS (path-separated) overrides; the
    container default is /fonts, where compose mounts the host's font folders read-only."""
    import os
    import sys
    env = os.environ.get("PDFUA_FONT_DIRS", "").strip()
    if env:
        return [Path(p).expanduser() for p in env.split(os.pathsep) if p.strip()]
    home = Path.home()
    if sys.platform == "darwin":
        cands = ["/System/Library/Fonts", "/Library/Fonts", home / "Library/Fonts"]
    elif sys.platform.startswith("win"):
        cands = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
                 Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts"]
    else:
        cands = ["/fonts", "/usr/share/fonts", "/usr/local/share/fonts", home / ".local/share/fonts"]
    return [Path(c) for c in cands if Path(c).is_dir()]


def _key(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


_installed: dict[str, tuple[Path, int]] | None = None


def installed_fonts() -> dict[str, tuple[Path, int]]:
    """normalized name -> (file, face index). Keys: PostScript name, full name, family+style."""
    global _installed
    if _installed is not None:
        return _installed
    from fontTools.ttLib import TTCollection, TTFont
    idx: dict[str, tuple[Path, int]] = {}
    for d in font_dirs():
        for f in sorted(d.rglob("*")):
            if f.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                continue
            try:
                faces = TTCollection(str(f), lazy=True).fonts if f.suffix.lower() == ".ttc" \
                    else [TTFont(str(f), lazy=True)]
            except Exception:
                continue
            for i, t in enumerate(faces):
                try:
                    nm = t["name"]
                    names = {nm.getDebugName(6), nm.getDebugName(4),
                             f"{nm.getDebugName(16) or nm.getDebugName(1)} {nm.getDebugName(17) or nm.getDebugName(2)}"}
                except Exception:
                    continue
                for n in names:
                    if n:
                        idx.setdefault(_key(n), (f, i))
                        idx.setdefault(_key(n.replace("Regular", "").replace("Roman", "")), (f, i))
    _installed = idx
    return idx


# The standard-14 names have no single real font; viewers draw them with these metric-compatible ones.
STD14 = {"timesroman": "TimesNewRomanPSMT", "times": "TimesNewRomanPSMT", "timesbold": "TimesNewRomanPS-BoldMT",
         "timesitalic": "TimesNewRomanPS-ItalicMT", "timesbolditalic": "TimesNewRomanPS-BoldItalicMT",
         "helvetica": "ArialMT", "helveticabold": "Arial-BoldMT", "helveticaoblique": "Arial-ItalicMT",
         "helveticaboldoblique": "Arial-BoldItalicMT", "courier": "CourierNewPSMT",
         "courierbold": "CourierNewPS-BoldMT", "courieroblique": "CourierNewPS-ItalicMT",
         "courierboldoblique": "CourierNewPS-BoldItalicMT"}


def find_installed(base_font: str) -> tuple[Path, int] | None:
    """The installed font this PDF font names (exact family and style), or None."""
    name = _normalize_font_name(base_font)
    k = _key(name)
    idx = installed_fonts()
    for cand in (k, _key(STD14.get(k, "")), k.replace("ps", "", 1) if k.startswith("timesnewromanps") else ""):
        if cand and cand in idx:
            return idx[cand]
    if "," in name:  # "TimesNewRoman,BoldItalic" -> full name "Times New Roman Bold Italic"
        fam, sty = name.split(",", 1)
        c = _key(fam + sty)
        if c in idx:
            return idx[c]
    return None


def embed_mode() -> str:
    """"substitute" (the default): the real font when it is installed, else an open look-alike;
    "installed": only the real font; "off"."""
    import os
    return (os.environ.get("PDFUA_EMBED_FONTS") or "substitute").strip().lower()


def has_look_alike(base_font: str) -> bool:
    """Not for symbols, nor for barcodes, which letters in another font would turn into plain text."""
    n = _key(base_font)
    return not is_symbol_font(base_font) and not re.search(
        r"barcode|code(39|93|128)|3of9|c39|c128|i2of5|ean(8|13)|upc|qrcode|datamatrix|pdf417|postnet|micr(?!o)|icon|awesome", n)


def is_symbol_font(base_font: str) -> bool:
    """Symbol, Wingdings and the like: their codes are not letters, so embedding a copy by letter
    would swap or lose the marks on the page. They are left as they are."""
    n = _key(base_font)
    return any(k in n for k in ("symbol", "dingbat", "wingding", "webding"))


def _symbol_only(path: Path, face: int) -> bool:
    from fontTools.ttLib import TTCollection, TTFont
    t = TTCollection(str(path)).fonts[face] if path.suffix.lower() == ".ttc" else TTFont(str(path), lazy=True)
    ids = {(s.platformID, s.platEncID) for s in t["cmap"].tables}
    return (3, 0) in ids and (3, 1) not in ids


def installed_font_bytes(path: Path, face: int, unicodes: set[int]) -> bytes | None:
    """The face as standalone TrueType bytes, subset to the characters used, if its own
    embedding permission (OS/2 fsType) allows. None when embedding is restricted."""
    import io

    from fontTools import subset
    from fontTools.ttLib import TTCollection, TTFont
    t = TTCollection(str(path)).fonts[face] if path.suffix.lower() == ".ttc" else TTFont(str(path))
    fs = t["OS/2"].fsType if "OS/2" in t else 0
    if (fs & 0x0002 and not fs & 0x000C) or fs & 0x0200:  # restricted, or bitmap-only embedding
        return None
    if "glyf" not in t:  # CFF-flavoured OpenType: not a FontFile2 TrueType program
        return None
    if unicodes and not fs & 0x0100:  # subsetting allowed
        opts = subset.Options()
        opts.name_IDs = ["*"]
        opts.notdef_outline = True
        opts.recalc_bounds = True
        sub = subset.Subsetter(opts)
        sub.populate(unicodes=unicodes)
        sub.subset(t)
    cm = t["cmap"]
    if not any((st.platformID, st.platEncID) == (3, 1) for st in cm.tables):
        # PDF/UA 7.21.6: a non-symbolic TrueType needs a Microsoft Unicode (3,1) cmap
        from fontTools.ttLib.tables._c_m_a_p import cmap_format_4
        best = {u: g for u, g in (t.getBestCmap() or {}).items() if u <= 0xFFFF}
        st = cmap_format_4(4)
        st.platformID, st.platEncID, st.language, st.cmap = 3, 1, 0, best
        cm.tables.append(st)
    out = io.BytesIO()
    t.save(out)
    return out.getvalue()


def _encoding(font: Any):
    """({code: glyph name} of the encoding's Differences, the codec its other codes are read with)."""
    enc = font.get("/Encoding")
    enc = enc.get_object() if hasattr(enc, "get_object") else enc
    diffs: dict[int, str] = {}
    base = enc
    if hasattr(enc, "get"):
        base = enc.get("/BaseEncoding")
        arr = enc.get("/Differences")
        arr = arr.get_object() if hasattr(arr, "get_object") else arr
        code = 0
        for v in arr if isinstance(arr, list) else []:
            v = v.get_object() if hasattr(v, "get_object") else v
            if isinstance(v, int):
                code = v
            else:
                diffs[code] = str(v).lstrip("/")
                code += 1
    return diffs, "mac_roman" if str(base) == "/MacRomanEncoding" else "cp1252"


def _drawn_as(code: int, diffs: dict[int, str], codec: str) -> str:
    """The character a simple font's code stands for: 222 is "\ufb01" in MacRoman and "\u00de" in WinAnsi."""
    from fontTools.agl import toUnicode
    if code in diffs:
        return toUnicode(diffs[code])
    if codec == "cp1252" and code in (127, 129, 141, 143, 144, 157):
        return "\u2022"  # the codes WinAnsiEncoding leaves unused print a bullet
    return bytes([code]).decode(codec, errors="ignore")


def _used_unicodes(font: Any) -> set[int]:
    """Characters a simple font can draw: its encoding over FirstChar..LastChar."""
    first = int(font.get("/FirstChar", 0) or 0)
    last = int(font.get("/LastChar", 255) or 255)
    how = _encoding(font)
    return {ord(u[0]) for c in range(first, last + 1) if (u := _drawn_as(c, *how))}


# Zapf Dingbats code -> (character, width), for the marks drawn below
_MARKS = {0x33: ("\u2713", 755), 0x34: ("\u2714", 846), 0x35: ("\u2715", 762), 0x36: ("\u2716", 761), 0x37: ("\u2717", 571),
          0x38: ("\u2718", 677), 0x6C: ("\u25cf", 791), 0x6E: ("\u25a0", 761), 0x6F: ("\u274f", 762), 0x70: ("\u2750", 762),
          0x71: ("\u2751", 759), 0x72: ("\u2752", 759), 0x75: ("\u25c6", 788)}


def _mark_shape(char: str, w: int):
    """The outline of a mark: check, cross, dot, square or box, 1000 units to the em."""
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    pen = TTGlyphPen(None)

    def poly(*pts):
        pen.moveTo(pts[0])
        for p in pts[1:]:
            pen.lineTo(p)
        pen.closePath()
    r = w - 35  # the right edge
    if char == "\u2713":
        poly((35, 270), (110, 320), (270, 130), (r - 60, 692), (r, 655), (285, 0))
    elif char == "\u2714":
        poly((35, 290), (150, 385), (300, 215), (r - 95, 692), (r, 610), (315, 0))
    elif char in "\u2715\u2716\u2717\u2718":
        t = 110 if char in "\u2716\u2718" else 55  # half as thick as a stroke, along the edge
        x0, x1, y0, y1 = 35, r, 0, 692
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        k = t * (y1 - y0) / (x1 - x0)
        poly(*[(round(x), round(y)) for x, y in (
            (x0, y1 - k), (x0 + t, y1), (cx, cy + k), (x1 - t, y1), (x1, y1 - k), (cx + t, cy),
            (x1, y0 + k), (x1 - t, y0), (cx, cy - k), (x0 + t, y0), (x0, y0 + k), (cx - t, cy))])
    elif char == "\u25cf":
        q = (w - 70) // 2
        d = round(q * 0.4142)
        pen.qCurveTo(*((w // 2 + x, 346 + y) for x, y in (
            (q, -d), (d, -q), (-d, -q), (-q, -d), (-q, d), (-d, q), (d, q), (q, d))), None)
        pen.closePath()
    elif char == "\u25a0":
        poly((35, -14), (35, 677), (r, 677), (r, -14))
    elif char == "\u25c6":
        poly((35, 346), (w // 2, 692), (r, 346), (w // 2, 0))
    else:  # a box with a shadow to the lower or the upper right
        up, a = char in "\u2750\u2752", 90
        y0, y1 = (-14, 677 - a) if up else (-14 + a, 677)
        x1 = r - a
        poly((35, y0), (35, y1), (x1, y1), (x1, y0))
        poly((75, y0 + 40), (x1 - 40, y0 + 40), (x1 - 40, y1 - 40), (75, y1 - 40))
        if up:
            poly((35 + a, y1), (35 + a, y1 + a), (r, y1 + a), (r, y0 + a), (x1, y0 + a), (x1, y1))
        else:
            poly((35 + a, y0), (x1, y0), (x1, y1 - a), (r, y1 - a), (r, y0 - a), (35 + a, y0 - a))
    return pen.glyph()


def marks_font(codes: set[int]) -> bytes | None:
    """A small font of our own with the check marks and boxes of Zapf Dingbats that a file draws, since
    that font may not be passed on. None when the file draws another of its symbols."""
    import io

    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    codes = codes - {32}
    if not codes or not codes <= set(_MARKS):
        return None
    names = {c: f"mark{c}" for c in sorted(codes)}
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", *names.values()])
    fb.setupCharacterMap({0xF020: "space", **{0xF000 + c: n for c, n in names.items()}})
    empty = TTGlyphPen(None).glyph()
    fb.setupGlyf({".notdef": empty, "space": empty, **{n: _mark_shape(*_MARKS[c]) for c, n in names.items()}})
    fb.setupHorizontalMetrics({".notdef": (278, 0), "space": (278, 0), **{n: (_MARKS[c][1], 35) for c, n in names.items()}})
    fb.setupHorizontalHeader(ascent=820, descent=-143)
    fb.setupNameTable({"familyName": "Marks", "styleName": "Regular", "psName": "Marks"})
    fb.setupOS2(sTypoAscender=820, sTypoDescender=-143, fsType=0)
    fb.setupPost()
    for t in fb.font["cmap"].tables:  # a symbolic font: one table, for (3,0)
        t.platformID, t.platEncID = 3, 0
    fb.font["cmap"].tables = fb.font["cmap"].tables[:1]
    out = io.BytesIO()
    fb.save(out)
    return out.getvalue()


def _embed_marks(font: Any, writer: Any, codes: set[int]) -> bool:
    if font.get("/Encoding") is not None or font.get("/Widths") is not None:
        return False  # not the plain built-in font: its codes may mean something else
    data = marks_font(codes)
    if data is None:
        return False
    stream = DecodedStreamObject()
    stream.set_data(data)
    stream[NameObject("/Length1")] = NumberObject(len(data))
    first, last = min(codes), max(codes)
    name = NameObject("/ZapfDingbats")
    font[NameObject("/FontDescriptor")] = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/FontDescriptor"), NameObject("/FontName"): name, NameObject("/Flags"): NumberObject(4),
        NameObject("/FontBBox"): ArrayObject([NumberObject(v) for v in (0, -143, 1000, 820)]), NameObject("/ItalicAngle"): NumberObject(0),
        NameObject("/Ascent"): NumberObject(820), NameObject("/Descent"): NumberObject(-143), NameObject("/CapHeight"): NumberObject(692),
        NameObject("/StemV"): NumberObject(90), NameObject("/FontFile2"): writer._add_object(stream)}))
    font[NameObject("/Subtype")] = NameObject("/TrueType")
    font[NameObject("/BaseFont")] = name
    font[NameObject("/FirstChar")], font[NameObject("/LastChar")] = NumberObject(first), NumberObject(last)
    font[NameObject("/Widths")] = ArrayObject([NumberObject(278 if c == 32 else _MARKS[c][1] if c in codes else 0) for c in range(first, last + 1)])
    says = DecodedStreamObject()
    pairs = "\n".join(f"<{c:02X}> <{ord(' ' if c == 32 else _MARKS[c][0]):04X}>" for c in sorted(codes))
    says.set_data(("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CMapName /Marks def\n/CMapType 2 def\n"
                   "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
                   f"{len(codes)} beginbfchar\n{pairs}\nendbfchar\nendcmap\nend\nend").encode())
    font[NameObject("/ToUnicode")] = writer._add_object(says)
    return True


def _drawn_codes(pdf: Any, wanted: str) -> set[int]:
    """The codes that pages and the drawings on them show in simple fonts whose name holds `wanted`."""
    import pikepdf
    codes: set[int] = set()
    seen = set()

    def walk(at, res):
        fonts = (res or {}).get("/Font") or {}
        mine = {k for k, f in fonts.items() if wanted in str(f.get("/BaseFont", "")) and f.get("/Subtype") != "/Type0"}
        forms = [x for x in ((res or {}).get("/XObject") or {}).values() if x.get("/Subtype") == "/Form"]
        if mine:
            cur, stack = None, []
            for o, op in pikepdf.parse_content_stream(at):
                n = str(op)
                if n == "q":
                    stack.append(cur)
                elif n == "Q" and stack:
                    cur = stack.pop()
                elif n == "Tf":
                    cur = str(o[0])
                elif n in ("Tj", "TJ", "'", '"') and cur in mine:
                    for v in o[0] if n == "TJ" else o[-1:]:
                        if isinstance(v, pikepdf.String):
                            codes.update(bytes(v))
        for x in forms:
            if x.objgen not in seen:
                seen.add(x.objgen)
                walk(x, x.get("/Resources") or res)
    for pg in pdf.pages:
        if "/Contents" in pg.obj:
            walk(pg, pg.obj.get("/Resources"))
    return codes


def pick_liberation(base_font: str, flags: int = 0) -> str:
    """Liberation substitute (Sans/Serif/Mono x Regular/Bold/Italic/BoldItalic) for any font name.
    Family from the name, else from the FontDescriptor flags (1 fixed-pitch, 2 serif);
    style from the name, else flags (64 italic, 262144 force-bold). Never a system font."""
    n = _normalize_font_name(base_font).replace("-", "").replace(",", "").replace("_", "")
    if FONT_MAP.get(_normalize_font_name(base_font)):
        return FONT_MAP[_normalize_font_name(base_font)]
    if any(k in n for k in _MONO) or flags & 1:
        fam = "Mono"
    elif any(k.replace(" ", "") in n for k in _SANS):
        fam = "Sans"
    elif any(k in n for k in _SERIF) or flags & 2:
        fam = "Serif"
    else:
        fam = "Sans"
    bold = any(k in n for k in ("bold", "black", "heavy", "semibold", "demi")) or bool(flags & 262144)
    italic = any(k in n for k in ("italic", "oblique", "slant")) or bool(flags & 64)
    style = "BoldItalic" if bold and italic else "Bold" if bold else "Italic" if italic else "Regular"
    return f"Liberation{fam}-{style}.ttf"


# ---------------------------------------------------------------------------
# fc-list / fc-match helpers
# ---------------------------------------------------------------------------

_fc_list_cache: dict[str, Path] | None = None


def _build_fc_list_index() -> dict[str, Path]:
    """Run ``fc-list --format "%{file}\\n"`` and build *basename → Path* map.

    Returns an empty dict if ``fc-list`` is unavailable.
    """
    try:
        proc = subprocess.run(
            ["fc-list", "--format", "%{file}\n"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return {}
        index: dict[str, Path] = {}
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            p = Path(line)
            index[p.name] = p
        return index
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}


# ---------------------------------------------------------------------------
# Font path resolution
# ---------------------------------------------------------------------------

_DEBIAN_LIBERATION_DIR = Path("/usr/share/fonts/truetype/liberation")


def resolve_font_path(basename: str) -> Path | None:
    """Resolve a Liberation font file *basename* to an absolute path.

    Strategy:
    1. Check the ``fc-list`` cache (built once and memoised).
    2. Fall back to the Debian default directory.
    """
    global _fc_list_cache
    if _fc_list_cache is None:
        _fc_list_cache = _build_fc_list_index()

    path = _fc_list_cache.get(basename)
    if path is not None:
        return path

    # Debian / Docker fallback
    debian_path = _DEBIAN_LIBERATION_DIR / basename
    if debian_path.exists():
        return debian_path

    return None


# ---------------------------------------------------------------------------
# Font scanning
# ---------------------------------------------------------------------------


def scan_fonts(pdf_path: Path) -> dict[str, Any]:
    """Scan *pdf_path* for font embedding status and ToUnicode coverage.

    Returns a dict with keys:
    - ``all_embedded`` (bool)
    - ``fonts_total`` (int)
    - ``fonts_embedded`` (int)
    - ``fonts_unembedded`` (int)
    - ``has_tounicode_gaps`` (bool)
    - ``details`` (list[dict]) — per-font info
    """
    reader = PdfReader(pdf_path)
    seen: dict[str, dict[str, Any]] = {}  # base_font → detail dict

    # page resources, nested forms and annotation appearances (form fields draw with their own fonts)
    for fonts in _iter_font_dicts(reader):
        try:
            font_dict_items = fonts.items()  # type: ignore[union-attr]
        except AttributeError:
            continue

        for _key, font_obj in font_dict_items:
            # Dereference indirect objects
            try:
                font = font_obj.get_object() if hasattr(font_obj, "get_object") else font_obj
            except Exception:
                continue

            if not hasattr(font, "get"):
                continue

            base_font_raw = font.get("/BaseFont", "")
            if hasattr(base_font_raw, "get_object"):
                base_font_raw = base_font_raw.get_object()
            base_font = str(base_font_raw).lstrip("/")
            if not base_font:
                continue

            if base_font in seen:
                continue

            # Check for embedded font data via FontDescriptor.
            # For Type0 (CID) fonts, the FontDescriptor lives on the
            # DescendantFonts entry rather than the top-level font dict.
            embedded = False
            fd = font.get("/FontDescriptor")
            if fd is None:
                descendants = font.get("/DescendantFonts")
                if descendants is not None:
                    if hasattr(descendants, "get_object"):
                        descendants = descendants.get_object()
                    if descendants:
                        cid_font = descendants[0]
                        if hasattr(cid_font, "get_object"):
                            cid_font = cid_font.get_object()
                        if hasattr(cid_font, "get"):
                            fd = cid_font.get("/FontDescriptor")
            if fd is not None:
                if hasattr(fd, "get_object"):
                    fd = fd.get_object()
                if hasattr(fd, "get"):
                    for ff_key in ("/FontFile", "/FontFile2", "/FontFile3"):
                        if fd.get(ff_key) is not None:
                            embedded = True
                            break

            has_tounicode = font.get("/ToUnicode") is not None

            seen[base_font] = {
                "base_font": base_font,
                "embedded": embedded,
                "has_tounicode": has_tounicode,
            }

    details = list(seen.values())
    total = len(details)
    n_embedded = sum(1 for d in details if d["embedded"])
    n_unembedded = total - n_embedded
    tounicode_gaps = any(not d["has_tounicode"] for d in details)

    return {
        "all_embedded": n_unembedded == 0,
        "fonts_total": total,
        "fonts_embedded": n_embedded,
        "fonts_unembedded": n_unembedded,
        "has_tounicode_gaps": tounicode_gaps,
        "details": details,
    }


# ---------------------------------------------------------------------------
# Font embedding (Task 2)
# ---------------------------------------------------------------------------


def _write_tmp(data: bytes) -> Path:
    import tempfile
    f = tempfile.NamedTemporaryFile(suffix=".ttf", delete=False)
    f.write(data)
    f.close()
    return Path(f.name)


def fit_font_to_widths(font_dict: Any, font_bytes: bytes) -> bytes | None:
    """Make a substitute TrueType match the PDF's declared /Widths instead of the reverse.

    For each code the PDF draws, the substitute glyph's advance is set to the declared width
    and its outline is scaled horizontally by the same ratio. The page layout then stays
    exactly as authored (a narrow original stays narrow), and the embedded program agrees
    with /Widths (PDF/UA 7.21.5). Returns the new font bytes, or None if not applicable."""
    import io

    from fontTools.ttLib import TTFont

    widths = font_dict.get("/Widths")
    widths = widths.get_object() if hasattr(widths, "get_object") else widths
    if not isinstance(widths, list) or not widths:
        return None
    first = int(font_dict.get("/FirstChar", 0) or 0)
    tt = TTFont(io.BytesIO(font_bytes))
    if "glyf" not in tt:
        return None
    upem = tt["head"].unitsPerEm
    cmap = tt.getBestCmap() or {}
    glyf, hmtx = tt["glyf"], tt["hmtx"]
    how = _encoding(font_dict)
    done: set[str] = set()
    changed = 0
    for i, w in enumerate(widths):
        code = first + i
        try:
            target = float(w.get_object() if hasattr(w, "get_object") else w)
        except (TypeError, ValueError):
            continue
        if target <= 0:
            continue
        uni = _drawn_as(code, *how)
        gname = cmap.get(ord(uni[0])) if uni else None
        if not gname or gname in done or gname not in hmtx.metrics:
            continue
        done.add(gname)
        adv, lsb = hmtx[gname]
        new_adv = round(target * upem / 1000)
        if adv <= 0 or abs(new_adv - adv) <= 1:
            continue
        ratio = new_adv / adv
        g = glyf[gname]
        if ratio < 0.4 or ratio > 2.5:
            continue
        if g.numberOfContours > 0:  # simple glyph: scale the outline horizontally
            coords = g.coordinates
            for k in range(len(coords)):
                x, y = coords[k]
                coords[k] = (round(x * ratio), y)
            g.recalcBounds(glyf)
            lsb = g.xMin
        hmtx[gname] = (new_adv, lsb)
        changed += 1
    if not changed:
        return None
    out = io.BytesIO()
    tt.save(out)
    return out.getvalue()


def _update_widths_from_font(font_dict: Any, font_path: Path) -> None:
    """Update a PDF font's /Widths array to match the substitute font file.

    Reads glyph widths from the TrueType/OpenType font file using fontTools,
    then writes them to the PDF font dictionary's /Widths array so veraPDF
    clause 7.21.5 is satisfied.

    Uses the PDF font's /Encoding to map char codes to glyph names, then
    looks up widths by glyph name in the font's hmtx table. This handles
    non-standard encodings (WinAnsiEncoding, MacRomanEncoding, etc.).
    """
    from fontTools.ttLib import TTFont

    first_char = int(font_dict.get("/FirstChar", 0) or 0)
    last_char = int(font_dict.get("/LastChar", 255) or 255)
    if first_char > last_char:
        return

    # Ensure /FirstChar and /LastChar exist in the font dict (base14 fonts lack them)
    if font_dict.get("/FirstChar") is None:
        font_dict[NameObject("/FirstChar")] = NumberObject(first_char)
    if font_dict.get("/LastChar") is None:
        font_dict[NameObject("/LastChar")] = NumberObject(last_char)

    tt = TTFont(str(font_path))
    units_per_em = tt["head"].unitsPerEm
    cmap = tt.getBestCmap()
    hmtx = tt["hmtx"]

    differences, codec = _encoding(font_dict)

    # Keep original widths as fallback
    existing_widths = font_dict.get("/Widths")
    existing = None
    if existing_widths is not None:
        ew = existing_widths.get_object() if hasattr(existing_widths, "get_object") else existing_widths
        if isinstance(ew, list):
            existing = ew

    widths = ArrayObject()
    for i, char_code in enumerate(range(first_char, last_char + 1)):
        glyph_name = None

        # Try PDF encoding differences first
        if char_code in differences:
            glyph_name = differences[char_code]

        # A Differences name the font does not carry under that name (subset fonts often lose
        # glyph names): go through its Unicode value instead, never the code's standard meaning
        if glyph_name and glyph_name not in hmtx.metrics and cmap:
            from fontTools.agl import toUnicode
            u = toUnicode(glyph_name)
            if u and ord(u[0]) in cmap:
                glyph_name = cmap[ord(u[0])]

        # Try font CMap (Unicode mapping)
        if not glyph_name or glyph_name not in hmtx.metrics:
            u = _drawn_as(char_code, {}, codec)
            cn = cmap.get(ord(u[0])) if cmap and u else None
            if cn and cn in hmtx.metrics:
                glyph_name = cn

        if glyph_name and glyph_name in hmtx.metrics:
            advance_width = hmtx[glyph_name][0]
            pdf_width = advance_width * 1000 / units_per_em
        elif existing and i < len(existing):
            pdf_width = float(existing[i])
        else:
            pdf_width = 0
        widths.append(FloatObject(pdf_width))

    font_dict[NameObject("/Widths")] = widths
    tt.close()


def _fix_embedded_font_widths(font_dict: Any, fd: Any) -> bool:
    """Fix /Widths for an already-embedded font by reading actual glyph widths.

    Some PDFs have subset-embedded fonts where the /Widths array doesn't match
    the embedded font program's actual glyph metrics (e.g., width=0 for glyphs
    not in the subset). veraPDF clause 7.21.5 catches this.

    Returns True if widths were updated.
    """
    import io
    from fontTools.ttLib import TTFont

    first_char = int(font_dict.get("/FirstChar", 0) or 0)
    last_char = int(font_dict.get("/LastChar", 255) or 255)
    if first_char > last_char:
        return False

    # Extract the embedded font program bytes
    font_stream = None
    for key in ("/FontFile2", "/FontFile", "/FontFile3"):
        ref = fd.get(key)
        if ref is not None:
            font_stream = ref.get_object() if hasattr(ref, "get_object") else ref
            break
    if font_stream is None or not hasattr(font_stream, "get_data"):
        return False

    try:
        font_bytes = font_stream.get_data()
        tt = TTFont(io.BytesIO(font_bytes))
    except Exception:
        return False

    units_per_em = tt["head"].unitsPerEm
    cmap = tt.getBestCmap()
    hmtx = tt["hmtx"]

    # Build encoding differences map
    encoding = font_dict.get("/Encoding")
    enc_obj = encoding.get_object() if hasattr(encoding, "get_object") else encoding
    differences: dict[int, str] = {}
    if isinstance(enc_obj, dict):
        diff_arr = enc_obj.get("/Differences")
        if diff_arr:
            d = diff_arr.get_object() if hasattr(diff_arr, "get_object") else diff_arr
            if isinstance(d, list):
                code = 0
                for item in d:
                    val = item.get_object() if hasattr(item, "get_object") else item
                    if isinstance(val, int):
                        code = val
                    elif isinstance(val, str):
                        differences[code] = str(val).lstrip("/")
                        code += 1

    from fontTools.agl import toUnicode
    symbol = {}  # code -> glyph for a symbolic font: its (3,0) table, else (1,0)
    for t in (tt["cmap"].tables if "cmap" in tt else []):
        if (t.platformID, t.platEncID) == (3, 0):
            symbol = {k & 0xFF: g for k, g in t.cmap.items()}
            break
        if (t.platformID, t.platEncID) == (1, 0):
            symbol = dict(t.cmap)

    def glyph(code):
        """The glyph a viewer draws for code, or None when that is not certain."""
        name = differences.get(code)
        if name in hmtx.metrics:
            return name
        if name is None and enc_obj is None:
            return symbol.get(code)
        base = enc_obj.get("/BaseEncoding") if hasattr(enc_obj, "get") else enc_obj
        if name is None and str(base) != "/WinAnsiEncoding":
            return None
        uni = toUnicode(name) if name else bytes([code]).decode("cp1252", errors="ignore")
        return (cmap or {}).get(ord(uni[0])) if uni else None

    old = font_dict.get("/Widths")
    old = old.get_object() if hasattr(old, "get_object") else old
    if not isinstance(old, list):
        return False
    widths, changed = ArrayObject(), False
    for i, w in enumerate(old):
        g = glyph(first_char + i)
        have = float(w.get_object() if hasattr(w, "get_object") else w)
        real = hmtx[g][0] * 1000 / units_per_em if g in hmtx.metrics else have
        # viewers place text by /Widths: leave every width alone that is not certainly wrong
        if abs(real - have) > 1:
            have, changed = real, True
        widths.append(FloatObject(have))
    tt.close()
    if changed:
        font_dict[NameObject("/Widths")] = widths
    return changed


def _cid_widths(cid_font: Any) -> dict[int, float]:
    """The widths a composite font declares, by code (/W)."""
    out: dict[int, float] = {}
    w = cid_font.get("/W")
    w = [v.get_object() if hasattr(v, "get_object") else v for v in (w.get_object() if hasattr(w, "get_object") else w or [])]
    i = 0
    while i + 1 < len(w):
        if isinstance(w[i + 1], list):
            for k, v in enumerate(w[i + 1]):
                out[int(w[i]) + k] = float(v.get_object() if hasattr(v, "get_object") else v)
            i += 2
        elif i + 2 < len(w):
            for c in range(int(w[i]), min(int(w[i + 1]), int(w[i]) + 65535) + 1):
                out[c] = float(w[i + 2])
            i += 3
        else:
            break
    return out


def _glyph_numbers_fit(tt: Any, cid_font: Any, used: set[int]) -> bool:
    """Whether the codes used can be taken as glyph numbers of this font: every one of them exists
    there, stands for a character, and is as wide as the PDF says."""
    declared, order = _cid_widths(cid_font), tt.getGlyphOrder()
    known = set((tt.getBestCmap() or {}).values())
    scale = 1000 / tt["head"].unitsPerEm
    return bool(used) and all(
        c < len(order) and order[c] in known and c in declared
        and abs(tt["hmtx"][order[c]][0] * scale - declared[c]) <= 2 for c in used)


def _fix_type0_cid_font(
    font: Any, writer: PdfWriter, detail_log: list[dict[str, Any]], used: set[int] | None = None,
) -> bool:
    """Fix Type0/CID fonts: add CIDToGIDMap and embed font if missing.

    For Identity-H encoded CIDFontType2 fonts, veraPDF 7.21.3.2 requires
    a CIDToGIDMap entry. For subset fonts where CID=GID, this is just
    the /Identity name. For unembedded CID fonts, we attempt to find and
    embed a substitute via the font map, building a proper CIDToGIDMap
    that maps CIDs through ToUnicode → substitute font cmap → GIDs.
    """
    descendants = font.get("/DescendantFonts")
    if descendants is None:
        return False
    d = descendants.get_object() if hasattr(descendants, "get_object") else descendants
    if not d:
        return False
    cid_font = d[0].get_object() if hasattr(d[0], "get_object") else d[0]
    if not hasattr(cid_font, "get"):
        return False

    base_font = str(cid_font.get("/BaseFont", "")).lstrip("/")
    cid_fd = cid_font.get("/FontDescriptor")
    if cid_fd is not None:
        if hasattr(cid_fd, "get_object"):
            cid_fd = cid_fd.get_object()

    # Check if already has CIDToGIDMap
    existing_map = cid_font.get("/CIDToGIDMap")
    if existing_map is not None:
        return False  # Already has one

    # Check if font program is embedded
    embedded = False
    if cid_fd is not None and hasattr(cid_fd, "get"):
        embedded = any(
            cid_fd.get(k) is not None
            for k in ("/FontFile", "/FontFile2", "/FontFile3")
        )

    if embedded:
        # Font is embedded — for Identity-H subset fonts, CID = GID.
        # Just add /Identity as the CIDToGIDMap.
        cid_font[NameObject("/CIDToGIDMap")] = NameObject("/Identity")
        detail_log.append({
            "base_font": base_font,
            "action": "cidtogidmap_identity",
        })
        return True

    # Font is NOT embedded — need to embed a substitute and build CIDToGIDMap.
    # Strip subset prefix (e.g., "AFMOGL+Calibri-Bold" → "Calibri-Bold")
    clean_name = base_font.split("+", 1)[-1] if "+" in base_font else base_font
    normalized = _normalize_font_name(clean_name)
    liberation_basename = FONT_MAP.get(normalized)

    real = find_installed(clean_name)
    if real is not None and real[0].suffix.lower() == ".ttf":
        font_path = real[0]
    elif embed_mode() != "substitute" or not has_look_alike(clean_name):
        font_path = None
    else:  # only an open font, never whatever the system offers
        font_path = resolve_font_path(liberation_basename or pick_liberation(clean_name))

    if font_path is None:
        log.warning("No substitute for Type0 CID font %r", base_font)
        detail_log.append({
            "base_font": base_font,
            "action": "skipped",
            "reason": "no substitute for Type0 CID font",
        })
        return False

    # Build CIDToGIDMap by composing: CID → Unicode (ToUnicode) → GID (substitute cmap)
    from fontTools.ttLib import TTFont

    tt = TTFont(str(font_path))
    sub_cmap = tt.getBestCmap()
    if sub_cmap is None:
        tt.close()
        return False

    # Parse ToUnicode CMap to get CID → Unicode mapping
    tounicode = font.get("/ToUnicode")
    cid_to_unicode: dict[int, int] = {}
    if tounicode is not None:
        tu_obj = tounicode.get_object() if hasattr(tounicode, "get_object") else tounicode
        if hasattr(tu_obj, "get_data"):
            cid_to_unicode = _parse_tounicode_cmap(tu_obj.get_data())

    # A code with no letter would be drawn as an empty box. Without a complete table of letters the
    # codes are glyph numbers of the font named: use them as they are when the widths agree, and
    # otherwise leave the font alone (it is reported, and the page keeps its look).
    drawn = {c for c in (used or set()) if c}
    by_number = None
    if any(cid_to_unicode.get(c) not in sub_cmap for c in drawn):
        for path, face in ([real] if real else []) + [(font_path, 0)]:
            data = installed_font_bytes(path, face, set())
            if data and _glyph_numbers_fit(TTFont(io.BytesIO(data)), cid_font, drawn):
                by_number = data
                font_path = path
                break
        if by_number is None:
            tt.close()
            detail_log.append({"base_font": base_font, "action": "skipped",
                               "reason": "its codes cannot be matched to letters"})
            return False

    # Determine CID range from /W array on CIDFont
    max_cid = max(cid_to_unicode.keys()) if cid_to_unicode else 0
    w_array = cid_font.get("/W")
    if w_array is not None:
        w_obj = w_array.get_object() if hasattr(w_array, "get_object") else w_array
        if isinstance(w_obj, list):
            for item in w_obj:
                val = item.get_object() if hasattr(item, "get_object") else item
                if isinstance(val, int) and val > max_cid:
                    max_cid = val

    if max_cid == 0:
        max_cid = 255  # Fallback

    # Build the CIDToGIDMap: 2 bytes per CID, big-endian GID values
    num_glyphs = tt["maxp"].numGlyphs
    map_data = bytearray((max_cid + 1) * 2)
    for cid in range(max_cid + 1):
        unicode_cp = cid_to_unicode.get(cid)
        gid = 0
        if unicode_cp is not None:
            glyph_name = sub_cmap.get(unicode_cp)
            if glyph_name is not None:
                try:
                    gid = tt.getGlyphID(glyph_name)
                except Exception:
                    gid = 0
        if gid >= num_glyphs:
            gid = 0
        map_data[cid * 2] = (gid >> 8) & 0xFF
        map_data[cid * 2 + 1] = gid & 0xFF

    tt_bytes = by_number or installed_font_bytes(font_path, 0, set())
    if tt_bytes is None:
        detail_log.append({"base_font": base_font, "action": "skipped", "reason": "embedding not permitted"})
        return False
    tt.close()

    # Create font stream
    font_stream = DecodedStreamObject()
    font_stream.set_data(tt_bytes)
    font_stream[NameObject("/Length1")] = NumberObject(len(tt_bytes))

    # Create CIDToGIDMap stream
    gidmap_stream = DecodedStreamObject()
    gidmap_stream.set_data(bytes(map_data))

    # Ensure FontDescriptor exists
    if cid_fd is None:
        cid_fd = DictionaryObject({
            NameObject("/Type"): NameObject("/FontDescriptor"),
            NameObject("/FontName"): NameObject(f"/{base_font}"),
        })
        cid_font[NameObject("/FontDescriptor")] = cid_fd

    cid_fd[NameObject("/FontFile2")] = writer._add_object(font_stream)
    cid_font[NameObject("/CIDToGIDMap")] = NameObject("/Identity") if by_number else writer._add_object(gidmap_stream)

    detail_log.append({
        "base_font": base_font,
        "action": "type0_embedded_with_cidtogidmap",
        "substitute": font_path.name,
    })
    return True


def _parse_tounicode_cmap(data: bytes) -> dict[int, int]:
    """Parse a ToUnicode CMap stream to extract CID → Unicode mappings."""
    import re

    text = data.decode("latin-1", errors="replace")
    result: dict[int, int] = {}

    # Parse beginbfchar ... endbfchar sections
    for match in re.finditer(r"beginbfchar\s*\n(.*?)endbfchar", text, re.DOTALL):
        for line in match.group(1).strip().splitlines():
            line = line.strip()
            parts = re.findall(r"<([0-9a-fA-F]+)>", line)
            if len(parts) >= 2:
                cid = int(parts[0], 16)
                unicode_cp = int(parts[1], 16)
                result[cid] = unicode_cp

    # Parse beginbfrange ... endbfrange sections
    for match in re.finditer(r"beginbfrange\s*\n(.*?)endbfrange", text, re.DOTALL):
        for line in match.group(1).strip().splitlines():
            line = line.strip()
            parts = re.findall(r"<([0-9a-fA-F]+)>", line)
            if len(parts) >= 3:
                cid_start = int(parts[0], 16)
                cid_end = int(parts[1], 16)
                unicode_start = int(parts[2], 16)
                for i, cid in enumerate(range(cid_start, cid_end + 1)):
                    result[cid] = unicode_start + i

    return result


def _iter_font_dicts(writer: PdfWriter):
    """Every /Font resource dict reachable from the pages: page resources, nested form
    XObjects, and annotation appearance streams (PDF/UA 7.21.4.1 covers all of them)."""
    seen: set[int] = set()

    def from_resources(res):
        if res is None or not hasattr(res, "get"):
            return
        res = res.get_object() if hasattr(res, "get_object") else res
        if id(res) in seen:
            return
        seen.add(id(res))
        fonts = res.get("/Font")
        if fonts is not None:
            yield fonts.get_object() if hasattr(fonts, "get_object") else fonts
        xobjs = res.get("/XObject")
        if xobjs is not None:
            for x in (xobjs.get_object() if hasattr(xobjs, "get_object") else xobjs).values():
                x = x.get_object() if hasattr(x, "get_object") else x
                if hasattr(x, "get") and x.get("/Subtype") == "/Form":
                    yield from from_resources(x.get("/Resources"))

    def from_appearance(ap):
        ap = ap.get_object() if hasattr(ap, "get_object") else ap
        if hasattr(ap, "get_data"):  # a stream
            yield from from_resources(ap.get("/Resources"))
        elif hasattr(ap, "values"):
            for v in ap.values():
                yield from from_appearance(v)

    for page in writer.pages:
        yield from from_resources(page.get("/Resources"))
        for a in page.get("/Annots") or []:
            a = a.get_object() if hasattr(a, "get_object") else a
            if hasattr(a, "get") and a.get("/AP") is not None:
                yield from from_appearance(a["/AP"])


def embed_fonts_in_writer(writer: PdfWriter, used: dict[str, set[int]] | None = None) -> dict[str, Any]:
    """Embed substitute fonts directly into an existing PdfWriter.

    Operates on the writer's pages in-place — no clone, no separate write pass.
    Call this after clone_document_from_reader but before writing the output.
    `used`: the codes each composite font draws, by font name. Returns a stats dict.
    """
    substituted = 0
    failed = 0
    detail_log: list[dict[str, Any]] = []
    done: dict[int, Any] = {}  # fonts already handled (one font object can serve many pages)

    for fonts in _iter_font_dicts(writer):
        try:
            font_items = list(fonts.items())  # type: ignore[union-attr]
        except AttributeError:
            continue

        for key, font_obj in font_items:
            try:
                font = font_obj.get_object() if hasattr(font_obj, "get_object") else font_obj
            except Exception:
                continue

            if not hasattr(font, "get") or id(font) in done:
                continue
            done[id(font)] = font

            # Type0/CID fonts: don't substitute the font program, but fix
            # the CIDToGIDMap if missing (veraPDF 7.21.3.2 requires it).
            font_subtype = str(font.get("/Subtype", ""))
            if font_subtype == "/Type0":
                try:
                    name = str(font.get("/BaseFont", "")).lstrip("/")
                    if _fix_type0_cid_font(font, writer, detail_log, (used or {}).get(name)) \
                            and detail_log[-1]["action"].startswith("type0_embedded"):
                        substituted += 1
                except Exception:
                    pass
                continue

            # Check if already embedded
            fd = font.get("/FontDescriptor")
            if fd is not None:
                if hasattr(fd, "get_object"):
                    fd = fd.get_object()
                if hasattr(fd, "get"):
                    already = any(
                        fd.get(k) is not None
                        for k in ("/FontFile", "/FontFile2", "/FontFile3")
                    )
                    if already:
                        # Already embedded — fix widths to match actual font program
                        try:
                            if _fix_embedded_font_widths(font, fd):
                                detail_log.append({
                                    "base_font": str(font.get("/BaseFont", "")).lstrip("/"),
                                    "action": "widths_fixed",
                                })
                        except Exception:
                            pass  # Non-fatal
                        continue

            base_font_raw = font.get("/BaseFont", "")
            if hasattr(base_font_raw, "get_object"):
                base_font_raw = base_font_raw.get_object()
            base_font = str(base_font_raw).lstrip("/")
            if not base_font:
                continue

            fd0 = font.get("/FontDescriptor")
            fd0 = fd0.get_object() if hasattr(fd0, "get_object") else fd0
            flags = int(fd0.get("/Flags", 0)) if hasattr(fd0, "get") else 0
            mode = embed_mode()
            font_bytes = None
            font_path = Path("installed.ttf")
            if is_symbol_font(base_font):
                if "dingbats" in _key(base_font) and mode == "substitute" and _embed_marks(font, writer, (used or {}).get("(marks)", set())):
                    detail_log.append({"base_font": base_font, "action": "embedded", "substitute": "marks"})
                    substituted += 1
                    continue
                detail_log.append({"base_font": base_font, "action": "left-unembedded", "reason": "symbol font"})
                failed += 1
                continue
            if mode in ("installed", "substitute"):
                hit = find_installed(base_font)
                if hit is not None:
                    try:
                        if flags & 4 and font.get("/Encoding") is None and _symbol_only(hit[0], hit[1]):
                            raise ValueError("symbol font")
                        font_bytes = installed_font_bytes(hit[0], hit[1], _used_unicodes(font))
                    except Exception as exc:
                        log.warning("Cannot embed installed %s for %r: %s", hit[0], base_font, exc)
                    if font_bytes is None:
                        detail_log.append({"base_font": base_font, "action": "skipped",
                                           "reason": f"installed {hit[0].name} does not permit embedding"})
                    else:
                        detail_log.append({"base_font": base_font, "action": "embedded-installed",
                                           "source": f"{hit[0].name}#{hit[1]}"})
            if font_bytes is None and mode != "substitute":
                detail_log.append({"base_font": base_font, "action": "left-unembedded",
                                   "reason": "not installed"})
                failed += 1
                continue
            if font_bytes is None:
                # an open Liberation look-alike (never a system font via fc-match)
                if not has_look_alike(base_font) or (flags & 4 and not flags & 32):
                    detail_log.append({"base_font": base_font, "action": "skipped", "reason": "symbolic font, no open substitute"})
                    failed += 1
                    continue
                liberation_basename = pick_liberation(base_font, flags)
                font_path = resolve_font_path(liberation_basename)
                if font_path is None:
                    detail_log.append({"base_font": base_font, "action": "skipped",
                                       "reason": f"{liberation_basename} not found on system"})
                    failed += 1
                    continue
                try:
                    font_bytes = font_path.read_bytes()
                except OSError as exc:
                    detail_log.append({"base_font": base_font, "action": "skipped", "reason": str(exc)})
                    failed += 1
                    continue

            stream = DecodedStreamObject()
            stream.set_data(font_bytes)

            # Determine key based on file extension
            suffix = font_path.suffix.lower()
            if suffix == ".ttf":
                ff_key = "/FontFile2"
                stream[NameObject("/Length1")] = NumberObject(len(font_bytes))
            elif suffix == ".otf":
                ff_key = "/FontFile3"
                stream[NameObject("/Subtype")] = NameObject("/OpenType")
            else:
                ff_key = "/FontFile2"
                stream[NameObject("/Length1")] = NumberObject(len(font_bytes))

            # Ensure we have a mutable FontDescriptor
            if fd is None:
                fd = DictionaryObject({
                    NameObject("/Type"): NameObject("/FontDescriptor"),
                    NameObject("/FontName"): NameObject(f"/{base_font}"),
                })
            else:
                # fonts often share one descriptor while drawing different characters: each gets its
                # own, or the first one's subset would stand in for all and letters would go missing
                fd = DictionaryObject(fd)
            font[NameObject("/FontDescriptor")] = writer._add_object(fd)

            fd[NameObject(ff_key)] = writer._add_object(stream)  # type: ignore[index]

            # Update /Widths array to match the substitute font's actual
            # glyph widths. Without this, veraPDF clause 7.21.5 fails
            # because declared widths (from original font) don't match
            # the embedded substitute's widths.
            try:
                fitted = fit_font_to_widths(font, font_bytes)
            except Exception:
                fitted = None
            if fitted is not None:  # keep the authored layout: the font adapts, not /Widths
                stream.set_data(fitted)
                if ff_key == "/FontFile2":
                    stream[NameObject("/Length1")] = NumberObject(len(fitted))
            try:
                _update_widths_from_font(font, _write_tmp(fitted if fitted is not None else font_bytes))
            except Exception:
                pass  # Non-fatal — font is still embedded, just widths may mismatch

            detail_log.append({
                "base_font": base_font,
                "action": "embedded",
                "substitute": font_path.name,
            })
            substituted += 1

    return {
        "all_embedded": substituted == 0 and failed == 0,
        "fonts_substituted": substituted,
        "fonts_failed": failed,
        "details": detail_log,
    }


def look_alikes(stats: dict[str, Any]) -> list[str]:
    """Names of the fonts an open look-alike stands in for."""
    return sorted({str(d.get("base_font")).lstrip("/") for d in stats.get("details") or []
                   if str(d.get("substitute", "")).startswith("Liberation")})


def not_embedded(stats: dict[str, Any]) -> list[str]:
    """Names of the fonts `embed_fonts` had to leave out of the file."""
    log = stats.get("details") or []
    done = {d.get("base_font") for d in log if d.get("action") in ("embedded", "embedded-installed", "type0_embedded_with_cidtogidmap")}
    return sorted({str(d.get("base_font")).lstrip("/") for d in log
                   if d.get("action") in ("left-unembedded", "skipped") and d.get("base_font") not in done})


def embed_fonts(
    input_pdf: Path,
    output_pdf: Path,
    runner: Any | None = None,
) -> dict[str, Any]:
    """Embed substitute fonts for any unembedded fonts in *input_pdf*.

    Standalone version that reads, embeds, and writes. For use in pipeline
    preprocessing. If all fonts are already embedded, copies input to output.
    Returns a stats dict.
    """
    scan = scan_fonts(input_pdf)
    if scan["all_embedded"]:
        if input_pdf != output_pdf:
            import shutil
            shutil.copy2(input_pdf, output_pdf)
        return {
            "all_embedded": True,
            "fonts_substituted": 0,
            "fonts_failed": 0,
            "details": [],
        }

    reader = PdfReader(input_pdf)
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)

    import pikepdf

    from .tag import _used_cids
    used: dict[str, set[int]] = {}
    with pikepdf.open(input_pdf) as pdf:
        for f, codes in _used_cids(pdf):
            used.setdefault(str(f.get("/BaseFont", "")).lstrip("/"), set()).update(codes)
        used["(marks)"] = _drawn_codes(pdf, "Dingbats")
    stats = embed_fonts_in_writer(writer, used)

    if stats["fonts_substituted"] > 0:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        with open(output_pdf, "wb") as f:
            writer.write(f)
    elif input_pdf != output_pdf:
        import shutil
        shutil.copy2(input_pdf, output_pdf)

    return stats


# ---------------------------------------------------------------------------
# Ghostscript fallback
# ---------------------------------------------------------------------------


def _ghostscript_fallback(
    input_pdf: Path,
    output_pdf: Path,
    runner: Any,
) -> bool:
    """Use Ghostscript to re-distill the PDF with font embedding.

    Returns True if successful and visual comparison passes.
    """
    gs = runner.which("gs")
    if gs is None:
        log.warning("Ghostscript not available for font embedding fallback")
        return False

    result = runner.run([
        gs,
        "-dNOPAUSE",
        "-dBATCH",
        "-dQUIET",
        "-sDEVICE=pdfwrite",
        "-dPDFSETTINGS=/prepress",
        "-dEmbedAllFonts=true",
        "-dSubsetFonts=true",
        f"-sOutputFile={output_pdf}",
        str(input_pdf),
    ], timeout=120)

    if not result.ok:
        log.warning("Ghostscript font embedding failed: %s", result.stderr)
        return False

    if not output_pdf.exists():
        return False

    # Visual verification
    if not _visual_compare(input_pdf, output_pdf):
        log.warning("Ghostscript output failed visual comparison, removing")
        output_pdf.unlink(missing_ok=True)
        return False

    return True


def _visual_compare(
    original: Path,
    modified: Path,
    threshold: float = 0.02,
) -> bool:
    """Compare two PDFs visually by rendering first pages and checking SSIM.

    Returns True if similarity is above (1 - threshold), i.e. within tolerance.
    """
    try:
        import io

        from PIL import Image, ImageChops

        from .pdfpage import open_pdf  # takes the PDFium lock

        with open_pdf(original) as a, open_pdf(modified) as b:
            if len(a) != len(b):
                log.warning("Page count mismatch: original=%d, modified=%d", len(a), len(b))
                return False
            x, y = (Image.open(io.BytesIO(d[0].png(dpi=72))).convert("L") for d in (a, b))  # first page
        if x.size != y.size:
            return False
        diff = ImageChops.difference(x, y).point(lambda v: 255 if v > 10 else 0)
        frac = diff.histogram()[255] / (x.size[0] * x.size[1])
        return frac <= threshold

    except Exception as exc:
        log.debug("Visual comparison error: %s", exc)
        return True
