

class _FakePage:
    def __init__(self, words):
        self._w = words

    def chars(self):
        return [(c, None, "", 0, False) for w in self._w for c in w]

    def words(self):
        return [(0, 0, 0, 0, w) for w in self._w]


def test_unreadable_text_flags_letter_spacing_not_maths():
    from pdfua import tag
    els = [{"role": "P", "text": "Total prison population by race and sex " * 3}]
    spaced = _FakePage(list("TotalPrisonPopulationbyRace") * 4)
    maths = _FakePage(("let x be in j and the norm of z " * 12).split())
    assert tag.unreadable_text(spaced, els)
    assert not tag.unreadable_text(maths, els)


def test_relevel_letters_that_look_roman():
    from pdfua import post

    def lv(labels):
        pages = [[{"role": "LI", "label": x, "text": "x"} for x in labels]]
        post.relevel(pages)
        return [e["level"] for e in pages[0]]

    assert lv(["(a)", "(g)", "(h)", "(i)", "(j)"]) == [1, 1, 1, 1, 1]
    assert lv(["(t)", "(u)", "(v)", "(w)", "(x)"]) == [1, 1, 1, 1, 1]
    assert lv(["(a)", "(i)", "(ii)", "(b)"]) == [1, 2, 2, 1]


def test_relevel_decimal_depth_and_unnumbered_sections():
    from pdfua import post
    pages = [[{"role": "H2", "text": t} for t in ["1 Intro", "1.1 Scope", "1.1.1 Detail", "2 Methods", "References"]]]
    post.relevel(pages)
    assert [e["role"] for e in pages[0]] == ["H2", "H3", "H4", "H2", "H2"]


def _tiny_tagged(tmp_path, th_scope=False, untagged_line=True):
    """A one-page tagged PDF: a table with a TH (optionally without Scope) and a stray line."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pg = pdf.pages[0]
    body = b"/TH <</MCID 0>> BDC BT /F1 12 Tf 10 150 Td (Head) Tj ET EMC\n"
    if untagged_line:
        body += b"0 0 m 100 0 l S\n"
    pg.obj.Contents = pdf.make_stream(body)
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))
    tbl = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Table, P=doc))
    tr = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.TR, P=tbl))
    th = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.TH, P=tr, Pg=pg.obj, K=0))
    tr.K, tbl.K, doc.K, root.K = Array([th]), Array([tr]), Array([tbl]), doc
    pdf.Root.StructTreeRoot = root
    p = tmp_path / "t.pdf"
    pdf.save(p)
    return p


def test_repair_keeps_tags_and_fixes(tmp_path):
    import pikepdf
    from pdfua import repair
    src = _tiny_tagged(tmp_path)
    out = tmp_path / "o.pdf"
    r = repair.repair(src, out, vlm=False)
    assert r["retag_advised"] is False
    assert r["th_scope_added"] == 1 and r["artifacts_marked"] == 1
    with pikepdf.open(out) as pdf:
        assert str(pdf.Root.Lang) == "en-US" and pdf.Root.ViewerPreferences.DisplayDocTitle
        ths = [o for o in pdf.objects if isinstance(o, pikepdf.Dictionary) and o.get("/S") == "/TH"]
        assert len(ths) == 1 and ths[0].A.Scope == "/Column"
        data = pdf.pages[0].Contents.read_bytes()
        assert b"/Artifact BMC" in data and b"/TH" in data


def test_repair_advises_retag_when_text_is_untagged(tmp_path):
    import pikepdf
    from pdfua import repair
    src = _tiny_tagged(tmp_path)
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:  # the text drawn outside any tag
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 12 Tf 10 150 Td (Loose text here) Tj ET\n")
        pdf.save(src)
    r = repair.repair(src, tmp_path / "o.pdf", vlm=False)
    assert r["retag_advised"] is True


def test_detect_lang_tells_danish_from_english():
    from pdfua.docmeta import detect_lang
    da = "Som udenlandsk statsborger, der flytter til Danmark som voksen, kan du normalt få tilbud om gratis danskundervisning. " * 4
    en = "The department is pleased to make this profile available on line, and it serves as a snapshot of the population. " * 4
    assert detect_lang(da) == "da-DK"
    assert detect_lang(en) == "en-US"
    assert detect_lang("too short") == "en-US"


def test_pick_title_falls_back_past_missing_h1():
    from pdfua.docmeta import pick_title, JUNK_TITLE
    from pdfua.tag import text_of
    pages = [[{"role": "P", "text": "Annual Report 2024"}, {"role": "H2", "text": "Summary"}]]
    assert pick_title(pages, text_of, "", "file") == "Summary"
    assert pick_title(pages, text_of, "Real Title", "file") == "Real Title"
    assert pick_title([[{"role": "P", "text": "Annual Report 2024"}]], text_of, "", "file") == "Annual Report 2024"
    assert JUNK_TITLE.match("Microsoft Word - draft.docx")


def test_same_kind_headings_share_a_level():
    from pdfua.post import same_kind_levels
    pages = [[{"role": "H3", "text": "SCENE I"}, {"role": "H3", "text": "SCENE II"}],
             [{"role": "H2", "text": "SCENE III"}, {"role": "H2", "text": "SCENE IV"}, {"role": "H2", "text": "SCENE V"},
              {"role": "H2", "text": "1.2 Methods"}, {"role": "H3", "text": "Scene setting"}]]
    same_kind_levels(pages)
    assert [e["role"] for e in pages[0]] == ["H2", "H2"]
    assert pages[1][3]["role"] == "H2" and pages[1][4]["role"] == "H3"


def test_part_label_then_title_nests():
    from pdfua.post import label_then_title
    pages = [[{"role": "H2", "text": "∗ ESSAY I"}], [{"role": "H1", "text": "ON THE SPECTRUM OF HYDROGEN"},
             {"role": "P", "text": "Body."}, {"role": "H1", "text": "Next part"}]]
    label_then_title(pages)
    assert pages[1][0]["role"] == "H3" and pages[1][2]["role"] == "H1"


def test_numbered_headings_with_titles_are_not_labels():
    from pdfua.post import label_then_title
    pages = [[{"role": "H2", "text": "Checkpoint 06: Metadata"}, {"role": "H2", "text": "Checkpoint 07: Dictionary"},
              {"role": "H2", "text": "Essay I"}, {"role": "H2", "text": "Essay II"}]]
    label_then_title(pages)
    assert [e["role"] for e in pages[0]] == ["H2", "H2", "H2", "H2"]
