"""Where form fields go among the words of a page, and what tells fields with one name apart."""
import pikepdf
from pikepdf import Array, Dictionary, Name, String

from pdfua import tag


def page(fields, texts, roles=None):
    """A page with fields {name: (x0, y0, x1, y1)} and marked pieces [(x, y)], each in an element of
    its own; positions count from the top, as in page space."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page()
    doc = pdf.make_indirect(Dictionary(S=Name.Document, K=Array([])))
    row = [pdf.make_indirect(Dictionary(S=Name("/" + (roles or {}).get(i, "P")), P=doc, K=Array([i]))) for i in range(len(texts))]
    ann, rects = {}, {}
    pg.obj.Annots = Array([])
    for name, box in fields.items():
        a = pdf.make_indirect(Dictionary(Subtype=Name.Widget, T=String(name), TU=String(name), Rect=Array(box)))
        pg.obj.Annots.append(a)
        ann[a.objgen], rects[(0, a.objgen)] = name, tag.Rect(*box)
    labels = tag._Labels()
    labels.rects = rects
    return pdf, pg, labels, {0: dict(enumerate(texts))}, row, ann


def placed(fields, texts, said=None, roles=None):
    pdf, pg, labels, xy, row, ann = page(fields, texts, roles)
    got = tag._field_places(pg, 0, labels, xy, row, {row[i].objgen: t for i, t in (said or {}).items()})
    return {ann[g]: m for g, (_, m) in got.items()}


def test_rows_set_close_together_keep_their_own_label():
    assert placed({"Start": (540, 80, 770, 93), "End": (540, 94, 770, 107), "Date": (540, 108, 770, 121)},
                  [(481, 78), (481, 92), (481, 106), (481, 120)]) == {"Start": 1, "End": 2, "Date": 3}


def test_a_column_of_blanks_goes_under_its_own_heading():
    fields = {"Make": (481, 92, 616, 105), "Water vessel 1": (639, 92, 774, 105),
              "Model": (481, 106, 616, 119), "Water vessel 2": (639, 106, 774, 119)}
    got = placed(fields, [(481, 87), (639, 87), (450, 104), (450, 118)],
                 {0: "motor vehicle", 1: "water vessel", 2: "make:", 3: "model:"})
    assert got == {"Make": 2, "Model": 3, "Water vessel 1": 1, "Water vessel 2": 1}


def test_several_blanks_after_one_label_stay_with_it():
    got = placed({"Day": (150, 92, 180, 105), "Month": (190, 92, 220, 105)}, [(150, 60), (80, 104)],
                 {0: "a sentence above", 1: "born on"})
    assert got == {"Day": 1, "Month": 1}


def test_text_across_the_page_belongs_to_the_field_beside_it():
    got = placed({"Return": (235, 92, 378, 105), "Description": (481, 92, 616, 105)}, [(85, 104), (481, 70)])
    assert got == {"Return": 0, "Description": 1}


def test_a_field_under_its_label_follows_the_whole_line():
    assert placed({"Names": (85, 100, 378, 112)}, [(86, 99), (120, 99), (289, 99)]) == {"Names": 0}
    pdf, pg, labels, xy, row, _ = page({"Names": (85, 100, 378, 112)}, [(86, 99), (120, 99), (289, 99)])
    assert next(iter(tag._field_places(pg, 0, labels, xy, [row[0]] * 3).values()))[1] == 2


def test_a_label_that_touches_the_top_of_its_box():
    assert placed({"Name": (37, 267, 366, 281), "Last four": (367, 267, 576, 281)},
                  [(264, 251), (40, 267.5), (370, 267.5)]) == {"Name": 1, "Last four": 2}


def test_a_check_box_stands_before_its_words():
    pdf, pg, labels, xy, row, ann = page({"Yes": (150, 330, 162, 342), "No": (206, 330, 218, 342)},
                                         [(82, 339), (166, 340), (222, 340)])
    for a in pg.obj.Annots:
        a.FT = Name.Btn
    row[0].K = Array([0, 1, 2])  # "Tick here: [] yes [] no" in one paragraph
    got = tag._field_places(pg, 0, labels, xy, [row[0]] * 3)
    assert [m for _, m in got.values()] == [0, 1]
    got = tag._field_places(pg, 0, labels, xy, row)  # each choice a paragraph of its own
    assert [(el.objgen, m) for el, m in got.values()] == [(row[1].objgen, tag.FIRST), (row[2].objgen, tag.FIRST)]


def test_fields_in_a_table_go_in_the_column_they_stand_in():
    # a head row, and a row "Length | 60 months | __ months | __ months" whose words follow the blanks
    texts = [(50, 20), (370, 20), (437, 20), (511, 20), (54, 44), (396, 44), (478, 44), (550, 44)]
    fields = {"one": (440, 32, 470, 46), "two": (514, 32, 544, 46)}
    pdf, pg, labels, xy, row, ann = page(fields, texts, {i: "TH" if i < 5 else "TD" for i in range(8)})
    trs = [pdf.make_indirect(Dictionary(S=Name.TR, K=Array(row[i:i + 4]))) for i in (0, 4)]
    table = pdf.make_indirect(Dictionary(S=Name.Table, K=Array(trs)))
    for i, c in enumerate(row):
        c.P = trs[i // 4]
    for t in trs:
        t.P = table
    got = {ann[g]: (el.objgen, m) for g, (el, m) in tag._field_places(pg, 0, labels, xy, row).items()}
    assert got == {"one": (row[6].objgen, tag.FIRST), "two": (row[7].objgen, tag.FIRST)}
    el = pdf.make_indirect(Dictionary(S=Name.Form))
    tag._put_field(row[6], tag.FIRST, el)
    assert row[6].K[0].objgen == el.objgen and int(row[6].K[1]) == 6


def test_fields_with_one_name_are_told_apart():
    boxes = {"Name": (0, 0, 9, 9), "Phone": (0, 80, 9, 89)}
    pdf, pg, labels, *_ = page(boxes, [(0, 0)])
    assert not tag._same_named(pg)
    for i, y in ((2, 40), (3, 20), (4, 60)):
        a = pdf.make_indirect(Dictionary(Subtype=Name.Widget, T=String(f"n{i}"), TU=String("Name:"), Rect=Array([0, y, 9, y + 9])))
        pg.obj.Annots.append(a)
        labels.rects[(0, a.objgen)] = tag.Rect(0, y, 9, y + 9)
    names = lambda: [str(a.TU) for a in pg.obj.Annots]
    assert tag.name_fields(pdf, labels) == 0 and names()[0] == "Name"  # nothing read: the author's names stay
    first, phone, lower, upper, last = pg.obj.Annots
    for a, t in ((first, "Leader"), (lower, "Others"), (upper, "Others")):
        labels.which[(0, a.objgen)] = t
    assert tag.name_fields(pdf, labels) == 4
    assert names() == ["Name: Leader", "Phone", "Name: Others (2)", "Name: Others (1)", "Name"]
    assert tag.name_fields(pdf, labels) == 0  # once only


def test_only_words_printed_above_or_beside_a_field_tell_it_apart(monkeypatch):
    class Paper:
        def words(self):
            return [(0, 10, 30, 20, "Main"), (32, 10, 60, 20, "contact:"), (0, 200, 30, 210, "Backup")]
    said = {0: "Main contact:", 1: "Backup", 2: "Trip 2"}
    monkeypatch.setattr(tag, "field_names_seen", lambda page, rects, prompt: said)
    assert tag.which_field(Paper(), [tag.Rect(40, 30, 90, 40)] * 3, ["Name"] * 3) == {0: "Main contact"}
