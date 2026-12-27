"""The outline a listener moves around in: numbering and print decide only what they really show."""
import json
import re

import pikepdf
import pytest
from pikepdf import Dictionary, Name
from test_failures import model  # noqa: F401 - a fixture

from pdfua import jobs, listen

SAY = "The log is signed before the room is used and again when everyone leaves."


def outline(tmp_path, model, lines, read):  # noqa: F811
    """[(level, heading)] heard. lines: [(size, bold, text)] as printed; read: the roles the model gave them."""
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.obj.Resources = Dictionary(Font=Dictionary({f"/F{b}": Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=n, Encoding=Name.WinAnsiEncoding)
                                                   for b, n in ((0, Name.Helvetica), (1, Name("/Helvetica-Bold")))}))
    ops, els, y = [], [], 750
    for (size, bold, text), role in zip(lines, read):
        ops.append(f"BT /F{int(bold)} {size} Tf 72 {y} Td ({text}) Tj ET")
        lab = re.match(r"(\w+\.) (.*)", text) if role == "LI" else None
        els.append({"role": role, **({"label": lab[1], "level": 1} if lab else {}), "text": lab[2] if lab else text, "bbox": [110, (792 - y - size) / 0.792, 880, (792 - y + 3) / 0.792]})
        y -= size + 4
    pg.Contents = pdf.make_stream("\n".join(ops).encode())
    pdf.save(tmp_path / "a.pdf", deterministic_id=True)  # made again, it is the same file
    model.reply = json.dumps({"elements": els})
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    return [(int(m[1]), m[2]) for x in listen.listen(st["dest"])["lines"] if (m := re.match(r"\s*heading level (\d): (.*)", x))]


def test_lettered_sections_stay_under_the_numbered_one_though_printed_alike(tmp_path, model):  # noqa: F811
    heads = [(1, "Use of the Boat Dock"), (2, "I. Authority"), (2, "II. Purpose"), (2, "III. Definitions"), (2, "IV. Policy"), (2, "V. Procedures"),
             (3, "A. Repairs"), (3, "B. Storage"), (3, "C. Record Keeping"), (3, "D. Inspection"), (2, "VI. Review")]
    lines, read = [], []
    for lv, t in heads:
        lines += [(16 if lv == 1 else 11, True, t), (11, False, SAY)]
        read += [f"H{lv}", "P"]
    assert outline(tmp_path, model, lines, read) == heads


def test_smaller_print_goes_down_one_level_not_two(tmp_path, model):  # noqa: F811
    heads, lines, read = [(1, "Quick-Start Guide")], [(24, True, "Quick-Start Guide"), (11, False, SAY)], ["H1", "P"]
    for part in ("REPAIRS", "STORAGE", "KEYS"):
        for size, lv, as_read, t in ((18, 2, 2, part), (13, 3, 3, "Actions to Consider"), (11, 4, 4, "Understand"), (13, 3, 4, "Questions to Ask"), (13, 3, 4, "Related Resources")):
            heads.append((lv, t))
            lines += [(size, True, t), (10, False, SAY)]
            read += [f"H{as_read}", "P"]
    assert outline(tmp_path, model, lines, read) == heads


def test_headings_printed_alike_still_share_a_level_when_numbered_one_way(tmp_path, model):  # noqa: F811
    lines, read = [(16, True, "Rules of the Room")], ["H1"]
    for n, (t, r) in enumerate((("Keys", "H2"), ("Hours", "H2"), ("Guests", "H3"), ("Repairs", "H2")), 1):
        lines += [(12, True, f"{n}. {t}"), (10, False, SAY)]
        read += [r, "P"]
    assert [lv for lv, _ in outline(tmp_path, model, lines, read)] == [1, 2, 2, 2, 2]


@pytest.mark.parametrize("gap,name", [("Article", "H2"), ("Chapter", "H2"), ("Article", "H3")])
def test_a_number_and_its_name_on_two_lines_are_one_heading(tmp_path, model, gap, name):  # noqa: F811
    lines, read, want = [(16, True, "Bylaws of the Center")], ["H1"], [(1, "Bylaws of the Center")]
    for n, t in (("I", "NAME"), ("II", "PURPOSE"), ("III", "MEETINGS")):
        lines += [(11, True, f"{gap} {n}"), (11, True, t), (11, False, SAY)]
        read += ["H2", name, "P"]
        want.append((2, f"{gap} {n} {t}"))
    assert outline(tmp_path, model, lines, read) == want


def test_a_later_section_read_as_a_title_is_a_section_like_those_printed_alike(tmp_path, model):  # noqa: F811
    heads, lines, read = [(1, "Quick-Start Guide")], [(24, True, "Quick-Start Guide"), (11, False, SAY)], ["H1", "P"]
    for part, up in (("REPAIRS", 0), ("STORAGE", 0), ("KEYS", 1)):
        for size, lv, t in ((18, 2, part), (13, 3, "Actions to Consider"), (11, 4, "Understand"), (13, 3, "Questions to Ask")):
            heads.append((lv, t))
            lines += [(size, True, t), (10, False, SAY)]
            read += [f"H{lv - up}", "P"]
    assert outline(tmp_path, model, lines, read) == heads


def test_a_second_title_printed_like_the_first_stays_one(tmp_path, model):  # noqa: F811
    lines, read = [], []
    for t in ("Rules of the Room", "Dock Safety Plan"):
        lines += [(20, True, t), (13, True, "Hours"), (10, False, SAY), (13, True, "Keys"), (10, False, SAY)]
        read += ["H1", "H2", "P", "H2", "P"]
    assert [lv for lv, _ in outline(tmp_path, model, lines, read)] == [1, 2, 2, 1, 2, 2]


@pytest.mark.parametrize("bold,found", [(True, True), (False, False)])
def test_lettered_lines_printed_like_the_headings_are_headings_not_items(tmp_path, model, bold, found):  # noqa: F811
    lines, read = [(16, True, "Use of the Dock"), (11, True, "I. Purpose"), (11, False, SAY), (11, True, "II. Procedures")], ["H1", "H2", "P", "H2"]
    for t in ("A. Repairs", "B. Storage", "C. Closing"):
        lines += [(11, bold, t), (11, False, "1. " + SAY), (11, False, "2. " + SAY)]
        read += ["LI", "LI", "LI"]
    lines += [(11, True, "III. Review"), (11, False, SAY)]
    read += ["H2", "P"]
    want = [(1, "Use of the Dock"), (2, "I. Purpose"), (2, "II. Procedures"), *([(3, "A. Repairs"), (3, "B. Storage"), (3, "C. Closing")] if found else []), (2, "III. Review")]
    assert outline(tmp_path, model, lines, read) == want


@pytest.mark.parametrize("names", [["A. Repairs", "B. Look over the food, the water and all of the gear before leaving", "C. Closing"], ["1. Repairs", "2. Storage", "3. Closing"]])
def test_a_series_is_not_split_and_numbered_steps_stay_a_list(tmp_path, model, names):  # noqa: F811
    lines, read = [(16, True, "Use of the Dock"), (11, True, "Purpose"), (11, False, SAY), (11, True, "Procedures")], ["H1", "H2", "P", "H2"]
    for t in names:
        lines += [(11, True, t), (11, False, SAY)]
        read += ["LI", "P"]
    assert [t for _, t in outline(tmp_path, model, lines, read)] == ["Use of the Dock", "Purpose", "Procedures"]


def test_print_measured_a_hair_apart_is_one_print(tmp_path, model):  # noqa: F811
    lines, read = [(16, True, "Use of the Dock"), (11, True, "I. Purpose"), (11, False, SAY), (11, True, "II. Procedures")], ["H1", "H2", "P", "H2"]
    for t, size in (("A. Repairs", 11), ("B. Storage", 11.1), ("C. Closing", 11.1)):
        lines += [(size, True, t), (11, False, "1. " + SAY)]
        read += ["LI", "LI"]
    assert [lv for lv, _ in outline(tmp_path, model, lines, read)] == [1, 2, 2, 3, 3, 3]


def test_size_is_what_the_file_says_not_how_tall_the_letters_are(tmp_path, model, monkeypatch):  # noqa: F811
    """Some fonts do not state their height: "Questions" then measures taller than "Related" in the same print."""
    from pdfua import pdfpage
    monkeypatch.setattr(pdfpage.Page, "_cell", staticmethod(lambda tp, i: tp.get_charbox(i)))
    heads, lines, read = [(1, "Quick-Start Guide")], [(24, True, "Quick-Start Guide"), (11, False, SAY)], ["H1", "P"]
    for part in ("REPAIRS", "STORAGE", "KEYS"):
        for size, lv, as_read, t in ((18, 2, 2, part), (12, 3, 3, "Questions (just ask)"), (10, 4, 4, "Assess"), (12, 3, 4, "Resources"), (12, 3, 4, "Our seasons")):
            heads.append((lv, t.replace("(", "").replace(")", "")))
            lines += [(size, True, heads[-1][1]), (10, False, SAY)]
            read += [f"H{as_read}", "P"]
    assert outline(tmp_path, model, lines, read) == heads


def test_one_print_read_at_several_levels_without_a_majority_gets_one(tmp_path, model):  # noqa: F811
    heads, lines, read = [(1, "Quick-Start Guide")], [(24, True, "Quick-Start Guide"), (11, False, SAY)], ["H1", "P"]
    for part, r in (("REPAIRS", (2, 3, 4, 4)), ("STORAGE", (2, 3, 4, 4)), ("KEYS", (1, 2, 3, 3))):
        for size, lv, as_read, t in zip((18, 13, 13, 13), (2, 3, 3, 3), r, (part, "Actions to Consider", "Questions to Ask", "Related Resources")):
            heads.append((lv, t))
            lines += [(size, True, t), (10, False, SAY)]
            read += [f"H{as_read}", "P"]
    assert outline(tmp_path, model, lines, read) == heads


PLAN = [(16, True, "Use of the Dock"), (11, True, "I. Purpose"), (11, False, SAY), (11, True, "II. Procedures")]


def test_a_series_read_partly_as_headings_is_headings_throughout(tmp_path, model):  # noqa: F811
    """Plain print, and the page break or a long list between them: "A." and "B." came back as list items, "C." as a heading."""
    lines, read = list(PLAN), ["H1", "H2", "P", "H2"]
    for t, r in (("A. Fire Safety Plan", "LI"), ("B. Qualifications for transfer:", "LI"), ("C. Weekly Inspection", "H3")):
        lines += [(11, False, t), (11, False, "1. " + SAY), (11, False, "2. " + SAY)]
        read += [r, "LI", "LI"]
    lines += [(11, False, "D. The officer shall tell the manager at once of any problem found in the inspection."), (11, True, "III. Review"), (11, False, SAY)]
    read += ["LI", "H2", "P"]
    assert outline(tmp_path, model, lines, read) == [
        (1, "Use of the Dock"), (2, "I. Purpose"), (2, "II. Procedures"), (3, "A. Fire Safety Plan"), (3, "B. Qualifications for transfer:"),
        (3, "C. Weekly Inspection"), (2, "III. Review")]


@pytest.mark.parametrize("items", [
    ["A. Life jackets", "B. Oars", "C. Lamps"],  # nothing under them: a list
    ["A. The key is signed out.", "B. The boat is checked.", "C. The boat is returned."]])
def test_a_list_stays_a_list_beside_lettered_headings_of_another_section(tmp_path, model, items):  # noqa: F811
    lines, read = list(PLAN), ["H1", "H2", "P", "H2"]
    for t in ("A. Storage", "B. Lending"):
        lines += [(11, True, t), (11, False, SAY)]
        read += ["H3", "P"]
    lines += [(11, True, "III. Gear")] + [(11, False, t) for t in items]
    read += ["H2"] + ["LI"] * len(items)
    assert [t for _, t in outline(tmp_path, model, lines, read)] == ["Use of the Dock", "I. Purpose", "II. Procedures", "A. Storage", "B. Lending", "III. Gear"]


def series_read_as_a_list(tmp_path, monkeypatch, model, answers, under=SAY):
    """The outline heard when "A."-"C." all came back as list items and the model answers whether they are sections."""
    from pdfua import run_vlm
    asked, answers = [], list(answers)

    def call(content, max_tokens=0):
        said = " ".join(c.get("text", "") for c in content)
        if '"sections"' in said:
            asked.append(content)
            got = answers.pop(0)
            if isinstance(got, Exception):
                raise got
            return json.dumps({"why": "", "sections": got}), {}
        return (model.reply if "Weekly Inspection" not in said else "{}"), {}
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    monkeypatch.setattr(run_vlm, "call", call)
    lines, read = list(PLAN), ["H1", "H2", "P", "H2"]
    for t in ("A. Fire Safety Plan", "B. Storage", "C. Weekly Inspection"):
        lines += [(11, False, t), (11, False, under)]
        read += ["LI", "P"]
    return [x for x in outline(tmp_path, model, lines, read) if x[1][1] == "." and x[1][0] in "ABC"], asked


def test_a_series_read_as_a_list_is_headings_when_the_model_says_so_twice(tmp_path, monkeypatch, model):  # noqa: F811
    heard, asked = series_read_as_a_list(tmp_path, monkeypatch, model, [True, True])
    assert heard == [(3, "A. Fire Safety Plan"), (3, "B. Storage"), (3, "C. Weekly Inspection")]
    assert len(asked) == 2 and any(c["type"] == "image_url" for c in asked[0])


@pytest.mark.parametrize("answers", [[False], [True, False], [OSError("no answer")]])
def test_without_two_yeses_it_stays_a_list(tmp_path, monkeypatch, model, answers):  # noqa: F811
    assert series_read_as_a_list(tmp_path, monkeypatch, model, answers)[0] == []


def test_an_answer_is_kept_and_not_asked_for_again(tmp_path, monkeypatch, model):  # noqa: F811
    first = series_read_as_a_list(tmp_path, monkeypatch, model, [True, True])[0]
    again, asked = series_read_as_a_list(tmp_path, monkeypatch, model, [])
    assert again == first != [] and asked == []


def test_a_few_words_under_each_line_are_a_detail_not_a_section(tmp_path, monkeypatch, model):  # noqa: F811
    heard, asked = series_read_as_a_list(tmp_path, monkeypatch, model, [True, True], under="Pale gray, satin.")
    assert heard == [] and asked == []


def test_lines_of_a_table_of_contents_are_not_headings(tmp_path, monkeypatch, model):  # noqa: F811
    """What stands under its lines are more titles, however long, and no sentences."""
    heard, asked = series_read_as_a_list(tmp_path, monkeypatch, model, [True, True],
                                         under="Situations in Which a Plan Would Be of Use to Those Who Work in the Building")
    assert heard == [] and asked == []


def scanned(tmp_path, *pages):
    """[(level, heading)] of a scan, which has no print to go by. pages: [(role, text)] as each was read."""
    from pdfua import tag
    pdf = pikepdf.new()
    for n, els in enumerate(pages, 1):
        pdf.add_blank_page(page_size=(612, 792))
        got = []
        for k, (role, text) in enumerate(els):
            lab = re.match(r"(\w+\.) (.*)", text) if role == "LI" else None
            got.append({"role": role, **({"label": lab[1], "level": 1} if lab else {}), "text": lab[2] if lab else text, "bbox": [100, 60 * k + 40, 900, 60 * k + 70]})
        (tmp_path / f"a_p{n}.json").write_text(json.dumps({"content": json.dumps({"elements": got})}))
    pdf.save(tmp_path / "a.pdf")
    return [(int(e["role"][1]), e["text"]) for els in tag.load_pages(tmp_path / "a.pdf", tmp_path, len(pages)) for e in els if re.fullmatch(r"H\d", e["role"])]


TOP = [("H1", "Dress of Officers"), ("H2", "POLICY:"), ("P", SAY), ("H2", "PROCEDURES:")]


@pytest.mark.parametrize("first", [[("H3", "I. Appearance:"), ("P", SAY), ("H3", "II. Court Attire:")], [("LI", "I. Appearance:"), ("P", SAY), ("LI", "II. Court Attire:")]])
def test_a_series_that_goes_on_overleaf_stays_under_its_heading(tmp_path, first):
    """The page "III." is on does not show PROCEDURES, so it came back beside it."""
    got = scanned(tmp_path, TOP + first, [("P", SAY), ("H2", "III. Officers:"), ("P", SAY), ("H2", "IV. Managers:"), ("P", SAY), ("H2", "V. Badges:"), ("P", SAY)])
    assert got == [(1, "Dress of Officers"), (2, "POLICY:"), (2, "PROCEDURES:")] + [
        (3, t) for t in ("I. Appearance:", "II. Court Attire:", "III. Officers:", "IV. Managers:", "V. Badges:")]


def test_numbered_parts_beside_an_unnumbered_one_keep_its_level(tmp_path):
    got = scanned(tmp_path, [("H1", "Dress of Officers"), ("H2", "Preface"), ("P", SAY), ("H2", "I. Appearance"), ("P", SAY)],
                  [("H2", "II. Court Attire"), ("P", SAY), ("H2", "III. Officers"), ("P", SAY)])
    assert [lv for lv, _ in got] == [1, 2, 2, 2, 2]


@pytest.mark.parametrize("size,level", [(24, 1), (15, 2)])
def test_the_title_of_a_second_part_is_one_when_printed_like_the_first(tmp_path, size, level):
    """The reply for the page names the document's title, which is not on it, and gives the page one of its own:
    a second poster's title, or in smaller print a chapter's. Never plain text."""
    from pdfua import tag
    pdf = pikepdf.new()
    for n, (z, t) in enumerate(((24, "Putting On Protective Gear"), (size, "How to Clean a Boat Safely")), 1):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary(F0=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        pg.Contents = pdf.make_stream(f"BT /F0 {z} Tf 72 740 Td ({t}) Tj ET BT /F0 10 Tf 72 700 Td ({SAY}) Tj ET".encode())
        els = [{"role": "H1", "text": t, "bbox": [110, 30, 880, 70]}, {"role": "P", "text": SAY, "bbox": [110, 100, 880, 120]}]
        (tmp_path / f"a_p{n}.json").write_text(json.dumps({"content": json.dumps({"doc_title": "Putting On Protective Gear", "elements": els})}))
    pdf.save(tmp_path / "a.pdf")
    got = [(e["role"], e["text"]) for els in tag.load_pages(tmp_path / "a.pdf", tmp_path, 2) for e in els if e["role"][0] == "H"]
    assert got == [("H1", "Putting On Protective Gear"), (f"H{level}", "How to Clean a Boat Safely")]


def test_print_is_compared_within_a_part_not_across_posters(tmp_path, model):  # noqa: F811
    """Each poster has its own sizes: the smaller steps of the second are not under the larger ones of the first."""
    heads, lines, read = [], [], []
    for title, size, steps in (("Putting On Protective Gear", 20, ("1. Gown", "2. Mask", "3. Gloves")), ("How to Clean a Boat Safely", 13, ("1. Hull", "2. Deck", "3. Motor"))):
        for lv, z, t in [(1, 24, title)] + [(2, size, s) for s in steps]:
            heads.append((lv, t))
            lines += [(z, True, t), (10, False, SAY)]
            read += [f"H{lv}", "P"]
    assert outline(tmp_path, model, lines, read) == heads


LONG = "It opens early in the spring and closes when the ice comes in, and in between anyone may ask for a place by the week or by the month at the front desk. "


def read_as_table(tmp_path, rows, title="Boat Club Newsletter"):
    from pdfua import tag
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(tmp_path / "a.pdf")
    els = [{"role": "H1", "text": title, "bbox": [100, 30, 900, 70]}, {"role": "Table", "rows": rows, "bbox": [50, 100, 950, 900]}]
    (tmp_path / "a_p1.json").write_text(json.dumps({"content": json.dumps({"doc_title": title, "elements": els})}))
    return [(e["role"], str(e.get("text"))[:16]) for e in tag.load_pages(tmp_path / "a.pdf", tmp_path, 1)[0]]


TOLD = [("H1", "Boat Club Newsle"), ("H2", "Join the Boat Cl"), ("P", "A. " + LONG[:13]), ("H2", "Storage"), ("P", "B. " + LONG[:13]),
        ("H2", "Repairs"), ("P", "C. " + LONG[:13]), ("H2", "Budget"), ("P", "D. " + LONG[:13])]


@pytest.mark.parametrize("rows", [
    [["Join the Boat Club", "Storage"], ["A. " + LONG, "B. " + LONG], ["Repairs", "Budget"], ["C. " + LONG, "D. " + LONG]],
    [["Join the Boat Club", None], ["A. " + LONG, None], ["Storage", None], ["B. " + LONG, None], ["Repairs", None], ["C. " + LONG, None], ["Budget", None], ["D. " + LONG, None]]])
def test_boxes_of_a_newsletter_are_sections_each_title_with_its_own_text(tmp_path, rows):
    """Not all the titles of a row first and then all the texts."""
    assert read_as_table(tmp_path, rows) == TOLD


@pytest.mark.parametrize("rows", [
    [["Strengths", "Weaknesses"], [LONG, LONG]],  # one row of heads: may well be a table
    [["Item", "Notes"], ["Oars", LONG], ["Lamps", LONG], ["Ropes", LONG]]])
def test_a_table_with_long_cells_stays_a_table(tmp_path, rows):
    assert ("Table", "None") in read_as_table(tmp_path, rows)


@pytest.mark.skipif(not __import__("pdfua.tag").tag.FONT, reason="no font for the text layer")
def test_an_empty_cell_is_not_heard_as_none(tmp_path, model):  # noqa: F811
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(tmp_path / "a.pdf")
    model.reply = json.dumps({"elements": [
        {"role": "H1", "text": "Boat Club Prices", "bbox": [100, 30, 900, 70]},
        {"role": "Table", "header_rows": 1, "rows": [["Item", "Price"], ["Oars", None], [None, "$4"], ["Lamps", "$9"]], "bbox": [50, 100, 950, 400]}]})
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out")
    heard = "\n".join(listen.listen(st["dest"])["lines"])
    assert "Lamps" in heard and "None" not in heard


def sections(tmp_path, model, first, under):
    """Lettered lines, the first of them read as one item with the line below it: what is heard as a heading, and all that is heard."""
    lines, read = list(PLAN), ["H1", "H2", "P", "H2"]
    for t, u in ((first, under), ("B. Storage", SAY), ("C. Weekly Inspection", SAY)):
        lines += [(11, False, t), (11, False, u)]
        read += ["H3", "P"]
    outline(tmp_path, model, lines, read)  # makes the page and the reply
    got = json.loads(model.reply)["elements"]
    a, b = got[4], got.pop(5)
    a.update(role="LI", label="A.", level=1, text=f"{first[3:]} {under}", bbox=[*a["bbox"][:3], b["bbox"][3]])
    model.reply = json.dumps({"elements": got})
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out2")
    heard = [x.strip() for x in listen.listen(st["dest"])["lines"]]
    return [x[17:] for x in heard if x.startswith("heading level 3")], heard


def test_a_section_name_read_into_its_paragraph_is_a_heading_again(tmp_path, model):  # noqa: F811
    heads, heard = sections(tmp_path, model, "A. Fire Safety Plan", SAY)
    assert heads == ["A. Fire Safety Plan", "B. Storage", "C. Weekly Inspection"] and heard.count(SAY) == 4  # I. Purpose has it too


def test_an_item_whose_line_is_merely_full_is_not_cut(tmp_path, model):  # noqa: F811
    """The line ends where the next word had no room: the sentence goes on."""
    full = "A. The officer on duty walks through the whole building and looks at"
    heads, _ = sections(tmp_path, model, full, "extraordinarilylongequipmentnamesthatcannotfitinthespaceleftatallontheline above it.")
    assert heads == ["B. Storage", "C. Weekly Inspection"]
