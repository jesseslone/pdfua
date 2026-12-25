"""Tests for pdfua.fonts — font detection, mapping, and embedding."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    IndirectObject,
    DecodedStreamObject,
)

from pdfua.fonts import (
    FONT_MAP,
    _normalize_font_name,
    _fix_embedded_font_widths,
    _update_widths_from_font,
    resolve_font_path,
    scan_fonts,
    embed_fonts,
)


def _make_pdf_with_embedded_font(path: Path) -> None:
    """Create a PDF whose only font is embedded (the tagger's own text-layer writer).
    Returns False when no TrueType font is available, so embedding tests can skip."""
    import pikepdf

    from pdfua import pdfpage
    from pdfua.tag import FONT

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    if FONT is None:
        pdf.save(str(path))
        return False  # type: ignore[return-value]
    pdf.save(str(path))
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        w = pdfpage.InvisibleText(pdf, FONT)
        w.write(pdf.pages[0], pdfpage.open_pdf(path)[0], [(pdfpage.Rect(72, 90, 400, 120), "Hello world")])
        w.finish()
        pdf.save(str(path))
    return True  # type: ignore[return-value]


def _make_pdf_with_unembedded_font(path: Path) -> None:
    """Build a minimal PDF via pypdf that references a font without embedding it."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    page = writer.pages[0]

    # Create a font dict that references ArialMT but has no FontFile
    font_descriptor = DictionaryObject({
        NameObject("/Type"): NameObject("/FontDescriptor"),
        NameObject("/FontName"): NameObject("/ArialMT"),
        NameObject("/Flags"): NumberObject(32),
        NameObject("/ItalicAngle"): NumberObject(0),
        NameObject("/Ascent"): NumberObject(905),
        NameObject("/Descent"): NumberObject(-212),
        NameObject("/CapHeight"): NumberObject(718),
        NameObject("/StemV"): NumberObject(80),
    })

    font_dict = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/TrueType"),
        NameObject("/BaseFont"): NameObject("/ArialMT"),
        NameObject("/FontDescriptor"): font_descriptor,
    })

    # Add font to page resources
    resources = page.get("/Resources", DictionaryObject())
    if not isinstance(resources, DictionaryObject):
        resources = DictionaryObject()
    font_resources = resources.get("/Font", DictionaryObject())
    if not isinstance(font_resources, DictionaryObject):
        font_resources = DictionaryObject()
    font_resources[NameObject("/F1")] = font_dict
    resources[NameObject("/Font")] = font_resources
    page[NameObject("/Resources")] = resources

    with open(path, "wb") as f:
        writer.write(f)


# ---------------------------------------------------------------------------
# Task 1 tests: Font detection and static map
# ---------------------------------------------------------------------------


class TestNormalizeFontName(unittest.TestCase):
    def test_strips_slash_and_lowercases(self):
        self.assertEqual(_normalize_font_name("/ArialMT"), "arialmt")

    def test_strips_spaces(self):
        self.assertEqual(_normalize_font_name("Times New Roman"), "timesnewroman")

    def test_plain_name(self):
        self.assertEqual(_normalize_font_name("Helvetica"), "helvetica")


class TestFontMapCoverage(unittest.TestCase):
    """FONT_MAP must cover the common PDF base fonts."""

    EXPECTED_KEYS = [
        "arial",
        "arialmt",
        "arial-boldmt",
        "arial,bold",
        "timesnewroman",
        "timesnewromanpsmt",
        "timesnewromanps-boldmt",
        "timesnewroman,bold",
        "couriernew",
        "helvetica",
    ]

    def test_expected_keys_present(self):
        for key in self.EXPECTED_KEYS:
            self.assertIn(key, FONT_MAP, f"FONT_MAP missing key {key!r}")

    def test_values_are_liberation_filenames(self):
        for key, val in FONT_MAP.items():
            self.assertTrue(
                val.startswith("Liberation"),
                f"FONT_MAP[{key!r}] = {val!r} does not start with 'Liberation'",
            )
            self.assertTrue(
                val.endswith(".ttf"),
                f"FONT_MAP[{key!r}] = {val!r} does not end with .ttf",
            )


class TestResolveFontPath(unittest.TestCase):
    def test_returns_none_when_not_found(self):
        # Use a font basename that won't exist anywhere
        result = resolve_font_path("NonExistentFont-ZZZZ.ttf")
        self.assertIsNone(result)

    @patch("pdfua.fonts._build_fc_list_index")
    def test_uses_fc_list_cache(self, mock_index):
        fake = Path("/fake/LiberationSans-Regular.ttf")
        mock_index.return_value = {"LiberationSans-Regular.ttf": fake}
        # Clear cached index so it re-builds
        import pdfua.fonts as fm
        fm._fc_list_cache = None
        result = resolve_font_path("LiberationSans-Regular.ttf")
        self.assertEqual(result, fake)
        fm._fc_list_cache = None  # reset


class TestScanFonts(unittest.TestCase):
    def test_all_embedded_pdf(self):
        """A PDF with an embedded TTF font should report all_embedded=True."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "embedded.pdf"
            had_ttf = _make_pdf_with_embedded_font(p)
            if not had_ttf:
                self.skipTest("No TTF font available on this system")
            result = scan_fonts(p)
            self.assertTrue(result["all_embedded"])
            self.assertGreaterEqual(result["fonts_total"], 1)
            self.assertEqual(result["fonts_unembedded"], 0)

    def test_unembedded_font_detected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "unembedded.pdf"
            _make_pdf_with_unembedded_font(p)
            result = scan_fonts(p)
            self.assertFalse(result["all_embedded"])
            self.assertGreater(result["fonts_unembedded"], 0)
            # details should include ArialMT
            names = [d["base_font"] for d in result["details"]]
            self.assertIn("ArialMT", names)

    def test_details_structure(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "unembedded.pdf"
            _make_pdf_with_unembedded_font(p)
            result = scan_fonts(p)
            for detail in result["details"]:
                self.assertIn("base_font", detail)
                self.assertIn("embedded", detail)
                self.assertIn("has_tounicode", detail)


# ---------------------------------------------------------------------------
# Task 2 tests: embed_fonts
# ---------------------------------------------------------------------------


class TestEmbedFonts(unittest.TestCase):
    def test_skips_when_all_embedded(self):
        """embed_fonts should return quickly with no output file when all fonts are embedded."""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "embedded.pdf"
            dst = Path(td) / "out.pdf"
            had_ttf = _make_pdf_with_embedded_font(src)
            if not had_ttf:
                self.skipTest("No TTF font available on this system")
            result = embed_fonts(src, dst)
            self.assertTrue(result["all_embedded"])
            self.assertEqual(result["fonts_substituted"], 0)
            # Output is a copy of input when nothing to embed
            self.assertTrue(dst.exists())

    def test_fonts_sharing_a_descriptor_keep_all_their_letters(self):
        """Two fonts, one descriptor, different character ranges: every letter must stay drawable."""
        import io

        import pikepdf
        from fontTools.ttLib import TTFont
        from pikepdf import Array, Dictionary, Name

        from pdfua.tag import FONT
        if FONT is None:
            self.skipTest("no TrueType font on this system")
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / "in.pdf", Path(td) / "out.pdf"
            pdf = pikepdf.new()
            fd = pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, FontName=Name("/Arial"), Flags=32))

            def font(first, last):
                return pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/Arial"),
                                                    FirstChar=first, LastChar=last, Encoding=Name.WinAnsiEncoding,
                                                    Widths=Array([500] * (last - first + 1)), FontDescriptor=fd))
            wide = font(32, 148)
            for f in (font(32, 90), wide, wide):  # the last font also serves two pages
                pg = pdf.add_blank_page()
                pg.obj.Resources = Dictionary(Font=Dictionary(F1=f))
                pg.Contents = pdf.make_stream(b"BT /F1 12 Tf 50 50 Td (A) Tj ET")
            pdf.save(src)
            with patch("pdfua.fonts.find_installed", return_value=(FONT, 0)):
                embed_fonts(src, dst)
            with pikepdf.open(dst) as out:
                for pg in out.pages:
                    f = pg.obj.Resources.Font.F1
                    tt = TTFont(io.BytesIO(f.FontDescriptor.FontFile2.read_bytes()))
                    cmap = tt.getBestCmap()
                    for code in range(int(f.FirstChar), int(f.LastChar) + 1):
                        ch = bytes([code]).decode("cp1252", errors="ignore")
                        if ch and ch.isalpha() or ch in ("\u201c", "\u201d"):
                            self.assertIn(ord(ch), cmap)
                            self.assertGreater(float(f.Widths[code - int(f.FirstChar)]), 0)

    def test_symbol_fonts_are_left_alone(self):
        """Embedding Symbol or Wingdings by letter would replace the marks on the page."""
        import pikepdf
        from pikepdf import Dictionary, Name

        from pdfua.tag import FONT
        for name in ("Symbol", "Wingdings-Regular", "ABCDEF+Webdings", "ZapfDingbats"):
            with tempfile.TemporaryDirectory() as td:
                src, dst = Path(td) / "in.pdf", Path(td) / "out.pdf"
                pdf = pikepdf.new()
                pg = pdf.add_blank_page()
                pg.obj.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(Dictionary(
                    Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/" + name)))))
                pdf.save(src)
                with patch("pdfua.fonts.find_installed", return_value=(FONT, 0)):
                    self.assertEqual(embed_fonts(src, dst)["fonts_substituted"], 0)

    def test_embeds_font_when_liberation_available(self):
        """If Liberation fonts are on the system, embed_fonts should produce output."""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "unembedded.pdf"
            dst = Path(td) / "out.pdf"
            _make_pdf_with_unembedded_font(src)

            # Check if we can actually resolve the font
            target = resolve_font_path(FONT_MAP.get("arialmt", ""))
            if target is None:
                self.skipTest("Liberation Sans not installed on this system")

            with patch.dict("os.environ", {"PDFUA_EMBED_FONTS": ""}):  # the default
                result = embed_fonts(src, dst)
            self.assertTrue(dst.exists())
            self.assertGreater(result["fonts_substituted"], 0)

            # Verify the font is now embedded in the output
            verify = scan_fonts(dst)
            # The substituted font should be embedded
            self.assertTrue(verify["all_embedded"])

    def test_embed_fonts_returns_stats(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "unembedded.pdf"
            dst = Path(td) / "out.pdf"
            _make_pdf_with_unembedded_font(src)
            result = embed_fonts(src, dst)
            self.assertIn("all_embedded", result)
            self.assertIn("fonts_substituted", result)
            self.assertIn("details", result)


class TestFontWidthPrecision(unittest.TestCase):
    """Verify that font width updates preserve fractional precision."""

    def test_update_widths_uses_float_objects(self):
        """_update_widths_from_font must use FloatObject, not NumberObject."""
        from pypdf.generic import FloatObject

        font_path = resolve_font_path("LiberationSans-Regular.ttf")
        if font_path is None:
            self.skipTest("Liberation Sans not installed")

        # Build a minimal font dict
        font_dict = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/TrueType"),
            NameObject("/BaseFont"): NameObject("/ArialMT"),
            NameObject("/FirstChar"): NumberObject(32),
            NameObject("/LastChar"): NumberObject(90),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            NameObject("/Widths"): ArrayObject(
                [NumberObject(0)] * (90 - 32 + 1)
            ),
        })

        _update_widths_from_font(font_dict, font_path)
        widths = font_dict["/Widths"]
        # All width values should be FloatObject (not truncated NumberObject)
        for w in widths:
            self.assertIsInstance(w, FloatObject,
                f"Width {w} should be FloatObject, got {type(w).__name__}")
        # Space (char 32) in Liberation Sans has fractional width
        space_width = float(widths[0])
        self.assertGreater(space_width, 0, "Space width should be > 0")

    def test_arial_black_in_font_map(self):
        """Arial-Black variants must map to a bold Liberation font."""
        self.assertIn("arial-black", FONT_MAP)
        self.assertIn("arialblack", FONT_MAP)
        # Should map to Bold, not Regular
        self.assertEqual(FONT_MAP["arial-black"], "LiberationSans-Bold.ttf")
        self.assertEqual(FONT_MAP["arialblack"], "LiberationSans-Bold.ttf")


if __name__ == "__main__":
    unittest.main()
