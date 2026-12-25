"""A report of many like tables: titles that differ in a word, stored bottom to top; "\ufb01" drawn with a
space on top of it; and a font in the Mac encoding."""
import pikepdf
from pikepdf import Array, Dictionary, Name

from pdfua import fonts, pdfpage, strayspace, tag


def _page(path, body, widths=None):
    pdf = pikepdf.new()
    f = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding)
    if widths:
        f.FirstChar, f.LastChar, f.Widths = 32, 126, Array(widths)
    pdf.pages.append(pikepdf.Page(Dictionary(Type=Name.Page, MediaBox=[0, 0, 612, 792], Resources=Dictionary(
        Font=Dictionary(F1=pdf.make_indirect(f))), Contents=pdf.make_stream(body.encode()))))
    pdf.save(path)


def test_like_titles_keep_their_own_words_whatever_the_order_they_are_stored_in(tmp_path):
    t = [f"Counts and Percents of Visitors in Regional Centers by {k} and Sex: December 31, 2011"
         for k in ("Race", "Age Group", "Length of Stay")]
    at = (700, 500, 300)
    _page(tmp_path / "a.pdf", " ".join(f"BT /F1 9 Tf 72 {y} Td ({s}) Tj ET" for s, y in reversed(list(zip(t, at)))))
    els = [{"role": "H2", "text": s, "bbox": [100, round((792 - y - 12) / 0.792), 800, round((792 - y + 5) / 0.792)]} for s, y in zip(t, at)]
    with pdfpage.open_pdf(tmp_path / "a.pdf") as d:
        a = tag.Assigner(d[0], els)
        assert all(a(80, y) == a(300, y) == ("el", i) for i, y in enumerate(at))
        # boxes that have drifted onto one another's titles are not believed
        els = [{**e, "bbox": b["bbox"]} for e, b in zip(els, els[1:] + els[:1])]
        words = [w for w in d[0].words()]
        ws, seq, owner = [tag._norm(w[4]) for w in words], [], []
        for i, e in enumerate(els):
            for w in e["text"].split():
                seq.append(tag._norm(w))
                owner.append(i)
        boxes = {i: (0, e["bbox"][1] * 0.792 - 5, 612, e["bbox"][3] * 0.792 + 5) for i, e in enumerate(els)}
        assert tag._twins_in_place(words, ws, seq, owner, boxes) == {}


def test_a_space_drawn_on_top_of_a_letter_is_taken_out(tmp_path):
    # "Prof", then back over the f, " ile": as wide as a space and no more; and a real space, which stays
    body = "BT /F1 10 Tf 72 700 Td (Prof) Tj /F2 10 Tf 17.5 0 Td ( ile of) Tj ( all) Tj ET"
    _page(tmp_path / "a.pdf", body, [500] * 95)
    with pikepdf.open(tmp_path / "a.pdf") as pdf:
        pdf.pages[0].Resources.Font.F2 = pdf.pages[0].Resources.Font.F1
        assert strayspace.drop(pdf, pdf.pages[0]) == 0  # 2.5 of 5 points covered: it shows
        pdf.pages[0].Contents = pdf.make_stream(body.replace("17.5 0", "15 0").encode())
        assert strayspace.drop(pdf, pdf.pages[0]) == 1
        shown = [ops[0] for ops, op in pikepdf.parse_content_stream(pdf.pages[0]) if str(op) == "TJ"]
        assert float(shown[0][0]) == -500 and bytes(shown[0][1]) == b"ile of"
        assert strayspace.drop(pdf, pdf.pages[0]) == 0
        # letters set apart and pulled together again: the spaces between the words are real
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 10 Tf 20 Tc -20 Tw 72 700 Td [(S) 2000 (p) 2000 ( C) 2000 (c)] TJ ET")
        assert strayspace.drop(pdf, pdf.pages[0]) == 0


def test_a_mac_encoded_font_draws_its_own_letters():
    from pypdf.generic import DictionaryObject, NameObject, NumberObject
    f = DictionaryObject({NameObject("/FirstChar"): NumberObject(222), NameObject("/LastChar"): NumberObject(222),
                          NameObject("/Encoding"): NameObject("/MacRomanEncoding")})
    assert fonts._used_unicodes(f) == {0xFB01}
    f[NameObject("/Encoding")] = DictionaryObject({NameObject("/BaseEncoding"): NameObject("/MacRomanEncoding")})
    assert fonts._used_unicodes(f) == {0xFB01}
    f[NameObject("/Encoding")] = NameObject("/WinAnsiEncoding")
    assert fonts._used_unicodes(f) == {0xDE}


def test_widths_follow_the_mac_encoding_and_missing_fonts_are_named(tmp_path):
    import io

    from fontTools.fontBuilder import FontBuilder
    from fontTools.ttLib.tables._g_l_y_f import Glyph
    from pdfua.jobs import explain
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "Thorn", "fi"])
    fb.setupCharacterMap({0xDE: "Thorn", 0xFB01: "fi"})
    fb.setupGlyf({g: Glyph() for g in (".notdef", "Thorn", "fi")})
    fb.setupHorizontalMetrics({".notdef": (0, 0), "Thorn": (611, 0), "fi": (556, 0)})
    fb.setupHorizontalHeader()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    pdf = pikepdf.new()
    f = Dictionary(FirstChar=222, Widths=Array([556]), Encoding=Name.MacRomanEncoding,
                   FontDescriptor=Dictionary(FontFile2=pdf.make_stream(buf.getvalue())))
    tag._fix_widths(f)
    assert float(f.Widths[0]) == 556
    f.Encoding = Name.WinAnsiEncoding
    tag._fix_widths(f)
    assert float(f.Widths[0]) == 611

    left = fonts.not_embedded({"details": [{"base_font": "/ArialMT", "action": "left-unembedded"},
                                           {"base_font": "/Georgia", "action": "skipped"}, {"base_font": "/Georgia", "action": "embedded"}]})
    assert left == ["ArialMT"] and "ArialMT" in explain(["7.21.4.1-1"], left)


def test_a_look_alike_is_the_default_but_never_for_symbols_or_barcodes(monkeypatch):
    monkeypatch.delenv("PDFUA_EMBED_FONTS", raising=False)
    assert fonts.embed_mode() == "substitute"
    monkeypatch.setenv("PDFUA_EMBED_FONTS", "installed")
    assert fonts.embed_mode() == "installed"
    assert all(fonts.has_look_alike(n) for n in ("ArialMT", "Garamond-Bold", "MicrosoftSansSerif", "OceanSansStd"))
    assert not any(fonts.has_look_alike(n) for n in ("Wingdings-Regular", "Code39", "IDAutomationHC39M", "FREE3OF9", "FontAwesome"))
    log = {"details": [{"base_font": "ArialMT", "action": "embedded", "substitute": "LiberationSans-Regular.ttf"},
                       {"base_font": "Georgia", "action": "embedded", "substitute": "installed.ttf"}]}
    assert fonts.look_alikes(log) == ["ArialMT"]
