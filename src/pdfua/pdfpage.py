"""Page reading for the tagger on pypdfium2 (PDFium, Apache-2.0/BSD) and pikepdf (MPL-2.0).

Everything is in *page space*: points from the top-left corner of the visible (cropped,
rotated) page, y growing downward, the way the page is seen and rendered for the model.
`Page.matrix` maps PDF user space into page space.
"""
from __future__ import annotations

import ctypes
import math
import re
import io
from dataclasses import dataclass

import threading

import pypdfium2 as pdfium
import pypdfium2.raw as raw

# PDFium is not thread-safe: every call into it holds this lock (model requests, which run in
# parallel threads, do not touch PDFium; only page reads take turns).
_LOCK = threading.RLock()


def _locked(fn):
    def wrap(*a, **k):
        with _LOCK:
            return fn(*a, **k)
    wrap.__name__, wrap.__doc__ = fn.__name__, fn.__doc__
    return wrap


# What was not closed is closed by Python's garbage collector, on whatever thread is running: that waits for its turn too.
for _name in ("FPDF_CloseDocument", "FPDF_ClosePage", "FPDFText_ClosePage", "FPDFBitmap_Destroy", "FPDFPageObj_Destroy",
              "FPDFFont_Close", "FPDF_CloseXObject", "FORM_OnBeforeClosePage", "FPDFDOC_ExitFormFillEnvironment"):
    if hasattr(raw, _name):
        setattr(raw, _name, _locked(getattr(raw, _name)))


# ------------------------------------------------------------------ geometry
@dataclass(frozen=True)
class Matrix:
    a: float = 1
    b: float = 0
    c: float = 0
    d: float = 1
    e: float = 0
    f: float = 0

    def __mul__(self, o: "Matrix") -> "Matrix":  # self then o
        return Matrix(self.a * o.a + self.b * o.c, self.a * o.b + self.b * o.d,
                      self.c * o.a + self.d * o.c, self.c * o.b + self.d * o.d,
                      self.e * o.a + self.f * o.c + o.e, self.e * o.b + self.f * o.d + o.f)

    def inverse(self) -> "Matrix":
        det = self.a * self.d - self.b * self.c
        a, b, c, d = self.d / det, -self.b / det, -self.c / det, self.a / det
        return Matrix(a, b, c, d, -(self.e * a + self.f * c), -(self.e * b + self.f * d))


@dataclass
class Point:
    x: float
    y: float

    def __mul__(self, m: Matrix) -> "Point":
        return Point(m.a * self.x + m.c * self.y + m.e, m.b * self.x + m.d * self.y + m.f)


@dataclass
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def height(self):
        return self.y1 - self.y0

    @property
    def is_empty(self):
        return self.x1 <= self.x0 or self.y1 <= self.y0

    def __mul__(self, m: Matrix) -> "Rect":
        ps = [Point(x, y) * m for x in (self.x0, self.x1) for y in (self.y0, self.y1)]
        return Rect(min(p.x for p in ps), min(p.y for p in ps), max(p.x for p in ps), max(p.y for p in ps))

    def contains_point(self, x, y):
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1


# ------------------------------------------------------------------ which way up
def _print_direction(img) -> int:
    """How far (0, 90, 180, 270 clockwise) a grey picture of a page must be turned for its print to be
    upright; 0 when that is not clear. Lines of print make stripes; across them, more strokes stand up
    from the small letters (b, d, h, k, l, t, capitals) than hang down (g, p, q, y)."""
    from PIL import Image

    def rows(im):
        w, px = im.width, im.point(lambda v: 1 if v < 140 else 0).tobytes()
        return [sum(px[k:k + w]) for k in range(0, len(px), w)]

    def stripes(v):  # how sharply ink changes from one row to the next
        total = sum(v)
        return sum((a - b) ** 2 for a, b in zip(v, v[1:])) / total ** 2 * len(v) if total else 0

    def lean(im):
        """(lines that lean up, lines that lean down) among the lines of print."""
        up = down = 0
        step = max(40, im.width // 8)  # in narrow strips: the lines of two columns seldom stand level
        for x in range(0, im.width - step + 1, step):
            v, top = rows(im.crop((x, 0, x + step, im.height))), None
            for y, n in enumerate(v + [0]):
                if n and top is None:
                    top = y
                elif not n and top is not None:
                    line, top = v[top:y], None
                    if not 8 <= len(line) <= 40:
                        continue
                    peak = max(line)
                    full = [i for i, k in enumerate(line) if k >= 0.45 * peak]
                    over, under = full[0], len(line) - 1 - full[-1]
                    up += over > under + 1
                    down += under > over + 1
        return up, down

    def straight(im):
        """(stripes, picture) at the small angle where its lines lie most level: sheets go in askew."""
        small = im.resize((max(1, im.width // 2), max(1, im.height // 2)))
        level = lambda t: stripes(rows(small.rotate(t, fillcolor=255)))
        t = max((k / 2 for k in range(-8, 9)), key=level)
        t = max((t - 0.25, t, t + 0.25), key=level)
        return level(t), im.rotate(t, Image.Resampling.BILINEAR, fillcolor=255) if t else im

    img = img.convert("L")
    (a, level), (b, side) = straight(img), straight(img.transpose(Image.Transpose.ROTATE_270))  # and turned by 90
    if max(a, b) < 2 * min(a, b):
        return 0
    base, im = (0, level) if a > b else (90, side)
    up, down = lean(im)
    if up + down < 12 or max(up, down) < 3 * min(up, down):
        return 0
    return base if up > down else base + 180


def reading_turn(page) -> int:
    """How far a page must be turned clockwise, beyond its own rotation, to be read upright: a table set
    sideways on an upright page, a sheet that went through the scanner on its side. The file keeps
    showing the page as it does; only our reading of it is turned."""
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        count = {}
        for i in range(0, n, max(1, n // 1500)):
            u = raw.FPDFText_GetUnicode(tp.raw, i)
            if u > 32 and not raw.FPDFText_IsGenerated(tp.raw, i):
                deg = round(math.degrees(raw.FPDFText_GetCharAngle(tp.raw, i)) / 90) * 90 % 360
                count[deg] = count.get(deg, 0) + 1
    finally:
        tp.close()
    letters = sum(count.values())
    if letters >= 50:
        way = max(count, key=count.get)
        # the angle runs with the clock, on the page before its own rotation
        return (-way - page.get_rotation()) % 360 if count[way] >= 0.8 * letters else 0
    if letters >= 5 or not any(o.type == raw.FPDF_PAGEOBJ_IMAGE for o in page.get_objects(max_depth=3)):
        return 0
    w, h = page.get_size()
    return _print_direction(page.render(scale=min(100 / 72, 1600 / max(w, h, 1))).to_pil())


# ------------------------------------------------------------------ pages
class Page:
    @_locked
    def __init__(self, doc: pdfium.PdfDocument, number: int):
        self.number = number
        self._page = doc[number]
        l, b, r, t = self._page.get_cropbox()
        self.turn = reading_turn(self._page)
        self.rotation = (self._page.get_rotation() + self.turn) % 360
        w, h = r - l, t - b
        m = Matrix(1, 0, 0, -1, -l, t)  # unrotated, top-left origin
        if self.rotation == 90:
            m = m * Matrix(0, 1, -1, 0, h, 0)
        elif self.rotation == 180:
            m = m * Matrix(-1, 0, 0, -1, w, h)
        elif self.rotation == 270:
            m = m * Matrix(0, -1, 1, 0, 0, w)
        self.matrix = m
        self.rect = Rect(0, 0, h, w) if self.rotation in (90, 270) else Rect(0, 0, w, h)
        self._chars = None
        self._words = None
        self._gray = None

    # -- rendering
    @_locked
    def png(self, dpi=150) -> bytes:
        # a poster or plan sheet is scaled down: the model shrinks it anyway, and memory is finite
        scale = min(dpi / 72, 4000 / max(self.rect.width, self.rect.height, 1))
        img = self._page.render(scale=scale, rotation=self.turn).to_pil()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    @_locked
    def ink(self, r: "Rect", dpi=50) -> float:
        """Share of dark pixels inside r (page space, top-left origin)."""
        sc = dpi / 72
        img = self._page.render(scale=sc, rotation=self.turn).to_pil().convert("L")
        box = (int(r.x0 * sc), int(r.y0 * sc), int(r.x1 * sc) + 1, int(r.y1 * sc) + 1)
        px = list(img.crop(box).getdata())
        return sum(v < 160 for v in px) / len(px) if px else 0.0

    @_locked
    def drawn(self, r: "Rect", dpi=72) -> float:
        """Share of pixels inside r that stand out from its ground: small grey print too."""
        sc = dpi / 72
        img = self._page.render(scale=sc, rotation=self.turn).to_pil().convert("L")
        px = img.crop((max(0, int(r.x0 * sc)), max(0, int(r.y0 * sc)),  # (past the page's edge everything is black)
                       min(img.width, int(r.x1 * sc) + 1), min(img.height, int(r.y1 * sc) + 1))).histogram()
        ground = max(range(256), key=px.__getitem__)
        return sum(n for v, n in enumerate(px) if abs(v - ground) > 32) / max(1, sum(px))

    @_locked
    def bare(self, r: "Rect", dpi=72) -> float:
        """Share of pixels inside r that stand out from its ground where the page has no text: a word drawn as
        a shape or a picture."""
        words, sc = self.words(), dpi / 72
        img = self._page.render(scale=sc, rotation=self.turn).to_pil().convert("L")
        x0, y0 = max(0, int(r.x0 * sc)), max(0, int(r.y0 * sc))
        img = img.crop((x0, y0, min(img.width, int(r.x1 * sc) + 1), min(img.height, int(r.y1 * sc) + 1)))
        px = img.histogram()
        ground = max(range(256), key=px.__getitem__)
        for w in words:
            box = [round((w[0] - 2) * sc) - x0, round((w[1] - 2) * sc) - y0, round((w[2] + 2) * sc) - x0, round((w[3] + 2) * sc) - y0]
            if box[2] > 0 and box[3] > 0 and box[0] < img.width and box[1] < img.height:
                img.paste(ground, tuple(box))
        px = img.histogram()
        return sum(n for v, n in enumerate(px) if abs(v - ground) > 32) / max(1, sum(px))

    @_locked
    def print_size(self, r: "Rect", long=False) -> float | None:
        """Print size of the line of text in r (page space), measured on the page's picture: a scan has no
        fonts to ask. From the top of the capitals to the line the letters stand on, as points of type."""
        sc = min(200 / 72, 4000 / max(self.rect.width, self.rect.height, 1))
        if self._gray is None:
            self._gray = self._page.render(scale=sc, rotation=self.turn).to_pil().convert("L")
        im = self._gray
        x0, y0 = max(0, int((r.x0 - 4) * sc)), max(0, int((r.y0 - 6) * sc))
        x1, y1 = min(im.width, int((r.x1 + 4) * sc)), min(im.height, int((r.y1 + 6) * sc))
        x1 = min(x1, x0 + 6 * (y1 - y0))  # the start of the line: a page can be slightly askew
        if x1 - x0 < 10 or y1 - y0 < 8:
            return None
        w, px = x1 - x0, im.crop((x0, y0, x1, y1)).tobytes()
        rows = [sum(v < 150 for v in px[k:k + w]) for k in range(0, len(px), w)]
        runs, top = [], None
        for y, v in enumerate(rows + [0]):
            if v >= 2 and top is None:
                top = y
            elif v < 2 and top is not None:
                if y - top >= 8:
                    runs.append((top, y))
                top = None
        if not runs:
            return None
        a, b = runs[0] if long else min(runs, key=lambda q: abs(q[0] + q[1] - len(rows)))
        line = rows[a:b]
        base = max(i for i, v in enumerate(line) if v >= 0.35 * max(line))
        return round((base + 1) / sc / 0.7, 1)

    # -- characters
    @staticmethod
    def _cell(tp, i):
        """The advance box of character i, like a glyph cell. Its height is what the font claims for its tallest
        sign: Cambria's is over five lines tall. Such a box is cut to the height of a line of type."""
        l, b, r, t = tp.get_charbox(i, loose=True)
        m = raw.FS_MATRIX()
        if not raw.FPDFText_GetMatrix(tp.raw, i, ctypes.byref(m)):
            return l, b, r, t
        up = math.hypot(m.c, m.d)
        size = raw.FPDFText_GetFontSize(tp.raw, i) * up
        if size <= 0 or min(abs(m.c), abs(m.d)) > 0.1 * up:  # set askew: the box is as wide as it is high
            return l, b, r, t
        upright = abs(m.d) > abs(m.c)
        if (t - b if upright else r - l) <= 2 * size:
            return l, b, r, t
        ox, oy = ctypes.c_double(), ctypes.c_double()
        raw.FPDFText_GetCharOrigin(tp.raw, i, ctypes.byref(ox), ctypes.byref(oy))
        x, y = ox.value, oy.value
        tight = tp.get_charbox(i)  # what is drawn stays inside: a large sign may well be that tall
        way = math.copysign(size, m.d if upright else m.c)
        a, z = sorted((-0.25 * way, 0.95 * way))
        if upright:
            return l, min(y + a, tight[1]), r, max(y + z, tight[3])
        return min(x + a, tight[0]), b, max(x + z, tight[2]), t

    @_locked
    def chars(self):
        """[(char, Rect, font name, render mode, generated)] in PDFium's text order."""
        if self._chars is not None:
            return self._chars
        tp = self._page.get_textpage()
        out = []
        buf = ctypes.create_string_buffer(256)
        flags = ctypes.c_int()
        try:
            for i in range(tp.count_chars()):
                u = raw.FPDFText_GetUnicode(tp.raw, i)
                gen = bool(raw.FPDFText_IsGenerated(tp.raw, i))
                l, b, r, t = self._cell(tp, i)
                n = raw.FPDFText_GetFontInfo(tp.raw, i, buf, 256, ctypes.byref(flags))
                font = buf.raw[:max(0, n - 1)].decode("utf-8", "replace") if n else ""
                obj = raw.FPDFText_GetTextObject(tp.raw, i)
                mode = raw.FPDFTextObj_GetTextRenderMode(obj) if obj else 0
                rect = Rect(l, b, r, t) * self.matrix
                c = chr(u) if u else "\x00"
                if c == "\x02":  # PDFium's code for a soft (end-of-line) hyphen
                    c = "-"
                out.append((c, rect, font, mode, gen))
        finally:
            tp.close()
        self._chars = out
        return out

    @_locked
    def sizes(self) -> list:
        """The size each character of `chars` is printed in, as the file states it; 0 where it does not."""
        tp, out = self._page.get_textpage(), []
        try:
            for i in range(tp.count_chars()):
                m = raw.FS_MATRIX()
                up = math.hypot(m.c, m.d) if raw.FPDFText_GetMatrix(tp.raw, i, ctypes.byref(m)) else 0
                out.append(raw.FPDFText_GetFontSize(tp.raw, i) * up)
        finally:
            tp.close()
        return out

    def words(self):
        """[(x0, y0, x1, y1, text, block, line, word)] like a word list: split at spaces and line
        breaks; lines numbered within blocks, a new block at a large vertical or horizontal jump."""
        if self._words is not None:
            return self._words
        words, cur, line_words = [], [], []
        lines = []

        def flush():
            if cur:
                txt = "".join(c[0] for c in cur)
                r = [c[1] for c in cur if not c[1].is_empty] or [cur[0][1]]
                line_words.append((min(x.x0 for x in r), min(x.y0 for x in r), max(x.x1 for x in r),
                                   max(x.y1 for x in r), txt))
                cur.clear()

        def end_line():
            flush()
            if line_words:
                lines.append(line_words[:])
                line_words.clear()

        prev = broken = None  # broken: the letter before a line break, until the next letter shows whether it is one
        for ch, rect, _f, _m, gen in self.chars():
            if ch in "\r\n":
                if prev is None and broken is None:
                    end_line()
                broken, prev = prev or broken, None
                continue
            if broken is not None and not ch.isspace():
                # drawn (Type 3) fonts written letter by letter get a break after each letter, and lose their
                # spaces: a letter close by on the same line goes on with it
                high, gap = max(1, broken.height), rect.x0 - broken.x1
                if rect.is_empty or min(rect.y1, broken.y1) - max(rect.y0, broken.y0) < 0.6 * high or not -0.5 * high < gap < high:
                    end_line()
                elif gap > 0.15 * high:
                    flush()
                broken = None
            if ch.isspace() or ch == "\x00" and gen:
                flush()
                prev = None
                continue
            # a wide gap without a space character still ends the word
            if prev is not None and not rect.is_empty and (rect.x0 - prev.x1 > max(1.5, 0.25 * rect.height)
                                                           or abs(rect.y0 - prev.y0) > 0.6 * max(1, rect.height)):
                flush()
            cur.append((ch, rect))
            prev = rect if not rect.is_empty else prev
        end_line()
        if self.rotation and len(lines) > 2:  # on a turned page PDFium can list the lines from the bottom up
            tops = [min(w[1] for w in ln) for ln in lines]
            if sum(b < a for a, b in zip(tops, tops[1:])) > 0.7 * (len(tops) - 1):
                lines.reverse()
        block, lno, last = 0, 0, None
        for ln in lines:
            x0 = min(w[0] for w in ln)
            y0 = min(w[1] for w in ln)
            h = max(w[3] - w[1] for w in ln)
            if last is not None:
                lx0, ly1, lh = last
                if y0 - ly1 > 1.2 * max(h, lh) or y0 < ly1 - 2 * max(h, lh) or abs(x0 - lx0) > 4 * max(h, lh):
                    block, lno = block + 1, 0
                else:
                    lno += 1
            for k, w in enumerate(ln):
                words.append((*w[:4], w[4], block, lno, k))
            last = (x0, max(w[3] for w in ln), h)
        self._words = words
        return words

    @_locked
    def text(self) -> str:
        tp = self._page.get_textpage()
        try:
            return tp.get_text_range()
        finally:
            tp.close()

    def textbox(self, r: Rect) -> str:
        """Text of the words whose centre lies in r, lines joined by newlines."""
        out, key = [], None
        for w in self.words():
            if r.contains_point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2):
                k = (w[5], w[6])
                out.append(("\n" if key is not None and k != key else (" " if out else "")) + w[4])
                key = k
        return "".join(out)

    def styled_words(self):
        """[(word, print height, bold, x, y)], x and y at the middle of the word."""
        out, buf = [], []

        def flush():
            if buf:
                rs = [r for _, r, _ in buf]
                bold = re.search(r"bold|black|heavy|demi", buf[0][2], re.I) is not None
                out.append(("".join(c for c, _, _ in buf), round(max(r.height for r in rs)), bold,
                            (rs[0].x0 + rs[-1].x1) / 2, sum(r.y0 + r.y1 for r in rs) / 2 / len(rs)))
                buf.clear()
        for ch, r, f, _m, _g in self.chars():
            if ch.isspace() or ch == "\x00":
                flush()
            else:
                buf.append((ch, r, f))
        flush()
        return out

    def spans(self):
        """[(font, text)] runs of one font within a line, for per-font checks."""
        out, font, buf = [], None, []
        for ch, _r, f, _m, _g in self.chars():
            if ch in "\r\n" or f != font:
                if buf:
                    out.append((font, "".join(buf)))
                buf = []
                font = f
            if ch not in "\r\n":
                buf.append(ch)
        if buf:
            out.append((font, "".join(buf)))
        return out


class Document:
    @_locked
    def __init__(self, path):
        self._doc = pdfium.PdfDocument(str(path))
        self.pages = [Page(self._doc, i) for i in range(len(self._doc))]

    def __len__(self):
        return len(self.pages)

    def __iter__(self):
        return iter(self.pages)

    def __getitem__(self, i):
        return self.pages[i]

    @_locked
    def close(self):
        """Always close: PDFium objects left to the garbage collector are freed in whatever thread
        it runs in, outside the lock, which can crash another thread's PDFium call."""
        for p in self.pages:
            p._page.close()
        self.pages = []
        self._doc.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def open_pdf(path) -> Document:
    return Document(path)


# ------------------------------------------------------------------ writing invisible text
OWN = "/PdfuaOwn"  # marks a line of our own invisible text with the element it belongs to; gone when tagged


# box signs that text fonts lack, and the character whose shape stands in for them: nothing of it is seen
STAND_IN = {"\u2610": "\u2550", "\u2611": "\u2551", "\u2612": "\u2552"}


class InvisibleText:
    """Writes text invisibly (render mode 3) into page-space boxes, in an embedded TrueType
    font as a Type0/Identity-H font with a ToUnicode map, so any Unicode text extracts exactly."""

    def __init__(self, pdf, font_path):
        from fontTools.ttLib import TTFont
        self.pdf = pdf
        self.path = font_path
        self.tt = TTFont(str(font_path))
        self.cmap = dict(self.tt.getBestCmap())
        for sign, shape in STAND_IN.items():
            if ord(sign) not in self.cmap and ord(shape) in self.cmap:
                self.cmap[ord(sign)] = self.cmap.pop(ord(shape))
        self.upem = self.tt["head"].unitsPerEm
        self.hmtx = self.tt["hmtx"]
        self.order = self.tt.getGlyphOrder()
        self.used = {}  # gid -> unicode text
        self.unwritten = 0  # letters the font does not have
        self.font = None

    def _gid(self, ch):
        g = self.cmap.get(ord(ch))
        return self.order.index(g) if g else 0

    def width(self, text, size):
        tot = 0
        for ch in text:
            g = self.cmap.get(ord(ch))
            tot += self.hmtx[g][0] if g else self.upem // 2
        return tot * size / self.upem

    def _font_obj(self):
        import pikepdf
        from pikepdf import Array, Dictionary, Name
        if self.font is not None:
            return self.font
        data = open(self.path, "rb").read()
        ff = pikepdf.Stream(self.pdf, data)
        ff.Length1 = len(data)
        hh, os2, head = self.tt["hhea"], self.tt["OS/2"], self.tt["head"]
        k = 1000 / self.upem
        fd = Dictionary(Type=Name.FontDescriptor, FontName=Name("/PdfuaTextLayer"), Flags=32,
                        FontBBox=Array([round(head.xMin * k), round(head.yMin * k), round(head.xMax * k), round(head.yMax * k)]),
                        ItalicAngle=0, Ascent=round(hh.ascent * k), Descent=round(hh.descent * k),
                        CapHeight=round(getattr(os2, "sCapHeight", hh.ascent) * k), StemV=80, FontFile2=ff)
        self.cid = Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=Name("/PdfuaTextLayer"),
                              CIDSystemInfo=Dictionary(Registry=pikepdf.String("Adobe"), Ordering=pikepdf.String("Identity"), Supplement=0),
                              FontDescriptor=self.pdf.make_indirect(fd), CIDToGIDMap=Name.Identity, DW=500)
        self.tu = pikepdf.Stream(self.pdf, b"")
        self.font = self.pdf.make_indirect(Dictionary(
            Type=Name.Font, Subtype=Name.Type0, BaseFont=Name("/PdfuaTextLayer"), Encoding=Name("/Identity-H"),
            DescendantFonts=Array([self.pdf.make_indirect(self.cid)]), ToUnicode=self.tu))
        return self.font

    def write(self, pg, page, boxes):
        """pg: pikepdf page; page: pdfpage.Page; boxes: [(Rect in page space, text)], or with a third
        value (element, row, column, words of its label) that says whose text it is: the lines then
        carry it in OWN marks, so nobody has to work it out from where they stand.
        Returns how many boxes were written."""
        import pikepdf
        from pikepdf import Name
        font = self._font_obj()
        pg.add_resource(font, Name.Font, Name("/FPdfuaTL"), replace_existing=True)
        m = page.matrix.inverse()  # page space -> PDF user space
        ops = [f"q {m.a:.6f} {m.b:.6f} {m.c:.6f} {m.d:.6f} {m.e:.4f} {m.f:.4f} cm BT 3 Tr".encode()]
        n = 0
        for r, text, *own in boxes:
            self.unwritten += sum(c.isalpha() and not self.cmap.get(ord(c)) for c in text)
            text = "".join(c if (c.isspace() or self.cmap.get(ord(c))) else " " for c in text)  # never .notdef
            lines = self._fit(r, text)
            if not lines and own and text.strip():
                # no room for it in its box (a box drawn too small): in small print over what is there, but
                # on the page, for a reader can leave out what is not
                x0 = min(max(r.x0, 1), page.rect.width * 0.6)
                r = Rect(x0, min(max(r.y0, 1), page.rect.height - 40), page.rect.width - 1, page.rect.height)
                lines = self._fit(r, text) or (2, [text.strip()])
            if not lines:
                continue
            size, lines = lines
            low = r.y0 + size * 1.15 * len(lines) - page.rect.height
            if low > 0:  # placed below the page's edge: some readers leave out what is not on the page
                r = Rect(r.x0, max(0, r.y0 - low - 1), r.x1, r.y1)
            for i, ln in enumerate(lines):
                y = r.y0 + size * (i + 0.85) * 1.15
                for ch in ln:
                    self.used.setdefault(self._gid(ch), ch)
                # text matrix flips y back so glyphs stand upright in page space
                ops.append(f"/FPdfuaTL {size:.2f} Tf 1 0 0 -1 {r.x0:.3f} {y:.3f} Tm".encode())
                e, row, col, label = own[0] if own else (None, None, None, 0)
                cut = len(" ".join(ln.split(" ")[:label])) + 1 if label and i == 0 else 0
                for part, is_label in ((ln[:cut], True), (ln[cut:], False)):
                    if not part:
                        continue
                    show = "<" + "".join(f"{self._gid(ch):04X}" for ch in part) + "> Tj"
                    if own:
                        cell = f"/R {row} /C {col} " if row is not None else ""
                        show = f"{OWN} <</E {e} {cell}/L {str(is_label).lower()}>> BDC {show} EMC"
                    ops.append(show.encode())
            n += 1
        ops.append(b"ET Q")
        pg.contents_add(pikepdf.Stream(self.pdf, b"\n".join(ops)), prepend=False)
        return n

    def _fit(self, r, text):
        words = text.split()
        for size in (11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1):
            lines, cur = [], ""
            for w in words:
                t = (cur + " " + w) if cur else w
                if self.width(t, size) <= r.width or not cur:
                    cur = t
                else:
                    lines.append(cur)
                    cur = w
            if cur:
                lines.append(cur)
            if len(lines) * size * 1.15 <= r.height + 0.5 and all(self.width(x, size) <= r.width + 1 for x in lines):
                return size, lines
        return None

    def finish(self):
        """Write the widths and the ToUnicode map for every glyph used."""
        import pikepdf
        if self.font is None:
            return
        k = 1000 / self.upem
        w = pikepdf.Array()
        for g in sorted(self.used):
            w.append(g)
            w.append(pikepdf.Array([round(self.hmtx[self.order[g]][0] * k)]))
        self.cid.W = w
        body = "".join(f"<{g:04X}> <{''.join(f'{ord(c):04X}' if ord(c) < 0x10000 else '' for c in u)}>\n"
                       for g, u in sorted(self.used.items()) if g)
        cm = ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
              "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
              "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
              "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n")
        items = body.splitlines()
        for i in range(0, len(items), 100):
            chunk = items[i:i + 100]
            cm += f"{len(chunk)} beginbfchar\n" + "\n".join(chunk) + "\nendbfchar\n"
        cm += "endcmap\nCMapName currentdict /CIDFont defineresource pop\nend\nend\n"
        self.tu.write(cm.encode())


def strip_text(pdf, pg):
    """Remove every text object (BT..ET) from a page's content: images and drawings stay."""
    import pikepdf
    ops = pikepdf.parse_content_stream(pg)
    out, inside = [], False
    for operands, op in ops:
        o = str(op)
        if o == "BT":
            inside = True
            continue
        if o == "ET":
            inside = False
            continue
        if not inside:
            out.append((operands, op))
    pg.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
