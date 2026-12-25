"""Repairs inside someone else's tags: links, form fields, lost text, contents headings."""
import pikepdf
from pikepdf import Array, Dictionary, Name, String

from pdfua import readback, tag
from pdfua.repair import _mcids, _walk, repair


def _tagged(path):
    """A page tagged as Word and Acrobat do it: a contents entry as Reference, a heading inside the
    TOC, a text piece no tag refers to, and form fields outside the tags."""
    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding))
    texts = ["Contents", "Article 1 Pay", "The program is run by the School", " of Labor", "Home telephone"]
    body = " ".join(f"/P <</MCID {i}>> BDC BT /F1 12 Tf 72 {700 - 40 * i} Td ({t}) Tj ET EMC" for i, t in enumerate(texts))
    pdf.pages.append(pikepdf.Page(Dictionary(Type=Name.Page, MediaBox=[0, 0, 612, 792], StructParents=0,
                                             Resources=Dictionary(Font=Dictionary(F1=font)), Contents=pdf.make_stream(body.encode()))))
    pg = pdf.pages[0].obj

    def el(role, parent, kids):
        e = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + role), P=parent, Pg=pg, K=Array(kids)))
        if role != "Document":
            parent.K.append(e)
        return e
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc = el("Document", root, [])
    root.K = doc
    link = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[72, 655, 200, 675], StructParent=1,
                                        Dest=Array([pg, Name.Fit])))
    toc = el("TOC", doc, [])
    head = el("H1", toc, [0])
    ref = el("Reference", el("TOCI", toc, []), [1, Dictionary(Type=Name.OBJR, Obj=link, Pg=pg)])
    para, last = el("P", doc, [2]), el("P", doc, [4])
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array([0, Array([head, ref, para, None, last]), 1, ref])))
    root.ParentTreeNextKey = 2
    field = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T=String("undefined_2"),
                                         TU=String("undefined"), Rect=[170, 535, 300, 555]))
    pg.Annots = Array([link, field])
    pdf.Root.StructTreeRoot = root
    pdf.Root.AcroForm = Dictionary(Fields=Array([field]))
    pdf.save(path)


def test_repair_reaches_links_fields_and_lost_text(tmp_path):
    _tagged(tmp_path / "in.pdf")
    r = repair(tmp_path / "in.pdf", tmp_path / "out.pdf", lang="en", vlm=False)
    assert (r["links_tagged"], r["fields_tagged"], r["fields_named"], r["lost_text_reattached"], r["toc_elements_moved"]) == (1, 1, 1, 1, 1)
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert pdf.pages[0].obj.Tabs == Name.S
        root = pdf.Root.StructTreeRoot
        chain = {str(e.S): [str(p.S) for p in par if "/S" in p] for e, par in _walk(root) if "/S" in e}
        assert chain["/Link"][-1] == "/Reference" and chain["/H1"] == ["/Document"] and "/Form" in chain
        assert str(pdf.pages[0].obj.Annots[1].TU) == "Home telephone"
        tree = pikepdf.NumberTree(root.ParentTree)
        for e in [e for e, _ in _walk(root) if "/S" in e]:  # the way back, from the page to the element, agrees
            for k in e.K:
                if isinstance(k, int):
                    assert tree[0][k].objgen == e.objgen
                elif k.get("/Type") == "/OBJR":
                    assert tree[int(k.Obj.StructParent)].objgen == e.objgen
        assert len(set(_mcids(root))) == 5
    assert any((i["text"] or "").replace(" ", "") == "TheprogramisrunbytheSchoolofLabor" for i in readback.walk(tmp_path / "out.pdf"))


def test_buttons_of_a_group_say_which_choice_they_are():
    pdf = pikepdf.new()
    pdf.add_blank_page()
    group = pdf.make_indirect(Dictionary(FT=Name.Btn, T=String("Group1"), TU=String("a stray sentence that the form editor took from the text nearby")))
    kids = [pdf.make_indirect(Dictionary(Subtype=Name.Widget, Parent=group, Rect=[10, 10 * i, 20, 10 * i + 8])) for i in range(1, 3)]
    pdf.pages[0].obj.Annots = Array(kids)
    labels = tag._Labels()
    for k, t in zip(kids, ("Full time", "Part time")):
        labels[(0, k.objgen)] = t
        labels.seen.add((0, k.objgen))
    assert tag.name_fields(pdf, labels) == 2
    assert [str(k.Contents) for k in kids] == ["Full time", "Part time"] and str(group.TU) == "Choose one: Full time; Part time"


def test_a_field_name_a_person_wrote_is_kept():
    f = Dictionary(T=String("f1"), TU=String("Employee number"))
    assert not tag.field_name(f, "Other text") and str(f.TU) == "Employee number"
    f = Dictionary(T=String("Check Box3"))
    assert tag.field_name(f, " / ") and str(f.TU) == "Form field"


def test_a_heading_that_says_nothing_is_no_heading(tmp_path):
    _tagged(tmp_path / "in.pdf")
    with pikepdf.open(tmp_path / "in.pdf", allow_overwriting_input=True) as pdf:
        doc = pdf.Root.StructTreeRoot.K
        for alt in (None, "The seal"):  # one empty, one that has words of its own
            e = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.H2, P=doc, K=Array([])))
            if alt:
                e.Alt = String(alt)
            doc.K.append(e)
        pdf.save()
    r = repair(tmp_path / "in.pdf", tmp_path / "out.pdf", lang="en", vlm=False)
    assert r["empty_headings_removed"] == 1
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        roles = [str(e.S) for e, _ in _walk(pdf.Root.StructTreeRoot) if "/S" in e]
    assert roles.count("/H2") == 1 and roles.count("/NonStruct") == 1
