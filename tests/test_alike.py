"""Headings the reading left as plain text, and headings that come again under every section."""
import json
import re

import pytest
from test_failures import model  # noqa: F401 - a fixture
from test_outline import outline  # the page and what is heard

from pdfua import jobs, listen, run_vlm

SAY = "The log is signed before the room is used and again when everyone leaves."
PAGE = [(18, True, "Complaint Form"), (13, True, "What Happened"), (11, False, SAY), (13, True, "Findings of the Office"), (11, False, SAY),
        (13, True, "Date Received"), (11, False, SAY), (11, False, "Bring this form with you"), (11, False, SAY)]
READ = ["H1", "H2", "P", "P", "P", "P", "P", "P", "P"]


def heard(tmp_path, monkeypatch, model, answers):  # noqa: F811
    """(headings heard, questions asked, notes) when the model gives these answers about the lines printed like headings."""
    outline(tmp_path, model, PAGE, READ)
    reply, left, asked = model.reply, list(answers), []

    def call(content, max_tokens=0):
        q = " ".join(x.get("text", "") for x in content)
        if "taken for plain text" not in q:
            return reply, {}
        asked.append(q)
        a = left.pop(0)
        if isinstance(a, Exception):
            raise a
        nums = [int(n) for n, t in re.findall(r"(?m)^(\d+)\. (.*)$", q) if t in a]
        return json.dumps({"headings": nums, "why": ""}), {}
    monkeypatch.setattr(run_vlm, "call", call)
    monkeypatch.setenv("PDFUA_SECOND_LOOK", "1")
    st = jobs.process(tmp_path / "a.pdf", tmp_path / "out2")
    return [x.strip()[14:] for x in listen.listen(st["dest"])["lines"] if x.strip().startswith("heading level")], asked, st["notes"]


def test_a_line_printed_like_the_headings_is_one_when_the_model_says_so_twice(tmp_path, monkeypatch, model):  # noqa: F811
    yes = ["Findings of the Office"]
    heads, asked, _ = heard(tmp_path, monkeypatch, model, [yes, yes])
    assert heads == ["1: Complaint Form", "2: What Happened", "2: Findings of the Office"]
    assert "Date Received" in asked[0] and "Bring this form" not in asked[0]  # only what is printed like a heading is asked about


@pytest.mark.parametrize("answers", [[["Findings of the Office"], []], [[], []], [OSError("down")]])
def test_otherwise_it_stays_text(tmp_path, monkeypatch, model, answers):  # noqa: F811
    heads, _, notes = heard(tmp_path, monkeypatch, model, answers)
    assert heads == ["1: Complaint Form", "2: What Happened"]
    assert any("printed like headings" in n for n in notes) == isinstance(answers[0], OSError)


def repeated(tmp_path, model, *names):  # noqa: F811
    lines, read = [(18, True, "Provider Levels")], ["H1"]
    for t in names:
        lines += [(13, True, t), (11, False, SAY)]
        read += ["H2", "P"]
    return outline(tmp_path, model, lines, read)[1:]


def test_a_heading_that_comes_again_after_each_section_belongs_to_it(tmp_path, model):  # noqa: F811
    got = repeated(tmp_path, model, "Supervisor", "Requirements", "Full Service", "Requirements", "Partial Service", "Requirements", "Limits")
    assert got == [(2, "Supervisor"), (3, "Requirements"), (2, "Full Service"), (3, "Requirements"), (2, "Partial Service"), (3, "Requirements"), (2, "Limits")]


@pytest.mark.parametrize("names", [
    ["Before", "During", "After", "Before", "During", "After", "Before", "During", "After"],  # a round of equals
    ["Supervisor", "Requirements", "Full Service", "Requirements"],  # twice may be chance
    ["Supervisor", "Requirements", "Supervisor", "Requirements", "Supervisor", "Requirements"],  # which is under which?
])
def test_other_repeats_keep_their_level(tmp_path, model, names):  # noqa: F811
    assert repeated(tmp_path, model, *names) == [(2, n) for n in names]


def test_the_title_of_the_document_is_said_without_its_label(tmp_path, model):  # noqa: F811
    outline(tmp_path, model, [(18, True, "TITLE: Clothing for Visitors"), (11, False, SAY)], ["H1", "P"])
    assert listen.listen(tmp_path / "out/a.pdf")["lines"][0].startswith("document: Clothing for Visitors")


def test_a_file_run_again_is_not_asked_again_and_keeps_its_headings(tmp_path, monkeypatch, model):  # noqa: F811
    yes = ["Findings of the Office"]
    first, _, _ = heard(tmp_path, monkeypatch, model, [yes, yes])
    again, asked, _ = heard(tmp_path, monkeypatch, model, [[], []])
    assert again == first and asked == []


def test_a_repeated_heading_read_at_two_levels_goes_below_its_sections(tmp_path, model):  # noqa: F811
    names = ["Supervisor", "Requirements", "Full Service", "Requirements", "Partial Service", "Requirements"]
    lines, read = [(18, True, "Provider Levels")], ["H1"]
    for k, t in enumerate(names):
        lines += [(12 if k == 5 else 13, t != "Requirements" or k == 5, t), (11, False, SAY)]  # one is printed another way, so print does not settle it
        read += ["H3" if k == 5 else "H2", "P"]
    assert [v for v, _ in outline(tmp_path, model, lines, read)[1:]] == [2, 3, 2, 3, 2, 3]


def test_sections_printed_alike_stay_together_right_under_the_title(tmp_path, model):  # noqa: F811
    """The first was read one level above the others: they all go where the first has room."""
    lines, read = [(18, True, "Update on the Pilot")], ["H1"]
    for t, r in (("Introduction", "H2"), ("Data", "H3"), ("Process", "H3"), ("Plans", "H3"), ("Time line", "H3")):
        lines += [(13, True, t), (11, False, SAY)]
        read += [r, "P"]
    assert [v for v, _ in outline(tmp_path, model, lines, read)] == [1, 2, 2, 2, 2, 2]


def page_of(tmp_path, model, drawn, els, title=None):  # noqa: F811
    """What is heard of pages drawn as [(x, y, size, text)], read as `els`; both a list for each page."""
    import pikepdf
    from pikepdf import Dictionary, Name
    pdf = pikepdf.new()
    for lines in drawn:
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        pg.Contents = pdf.make_stream("\n".join(f"BT /F1 {z} Tf {x} {y} Td ({t}) Tj ET" for x, y, z, t in lines).encode())
    pdf.save(tmp_path / "p.pdf")
    model.reply = lambda n: json.dumps({**({"doc_title": title} if title else {}), "elements": els[n - 1]})
    st = jobs.process(tmp_path / "p.pdf", tmp_path / "out3")
    return [x.strip() for x in listen.listen(st["dest"])["lines"]]


def test_a_word_two_neighbours_share_goes_to_each_in_its_place(tmp_path, model):  # noqa: F811
    """Offices side by side: "(555)" of the right one is drawn before that of the left one."""
    offices = [["Northtown EM Office", "402 C Street", "(Rear Entrance off of 5th Ave.)", "Northtown, AB 99501", "(555) 555-0127"],
               ["Easton EM/Easton Service Center (FCC)", "1710 Birch Avenue", "Easton, AB 99701", "(555) 555-0126"],
               ["Southton EM/Maple Creek Service Center (MCCC)", "3000 Maple Creek Road", "Southton, AB 99801", "(555) 555-0189"],
               ["Weston EM/Oakfield Service Center (OFCC)", "11 Prairie Avenue", "Weston, AB 99611", "(555) 555-0133"],
               ["Middleton EM/Middleton Service Center (KCC)", "1450 Harbor Rd.", "Middleton, AB 99901", "(555) 555-0172"]]
    foot, head = "EM Minimum Requirements September 2020", "Main: (555) 555-0104 Fax: (555) 555-0197"
    drawn, els = [(40, 45, foot), (690, 120, head)], [{"role": "P", "text": head, "bbox": [190, 115, 600, 132]}]
    for k, lines in enumerate(offices):
        x, y = (45, 297)[k % 2], 345 - 72 * (k // 2)
        drawn += [(y - 12.6 * j, x, t) for j, t in enumerate(lines)]
        wide = (165, 374, 400, 375, 387)[k]
        els.append({"role": "P", "text": "\n".join(lines), "bbox": [x / .612 - 2, (792 - y - 10) / .792, x / .612 + wide, (792 - y + 12.6 * (len(lines) - 1) + 3) / .792]})
    els.append({"role": "P", "text": foot, "bbox": [71, 938, 381, 952]})
    drawn = [(x, y, 11, re.sub(r"[-]|(?<=5\) )(?=2)", lambda m: f") Tj ({m[0]}) Tj (", t.replace("(", "\\(").replace(")", "\\)")))  # numbers are drawn in pieces
             for y, x, t in sorted(drawn, key=lambda d: (d[0] != 40, -d[0], d[1]))]
    heard = page_of(tmp_path, model, [drawn], [els])
    assert [" ".join(o) for o in offices if " ".join(o) not in heard] == []


def form(tmp_path, model, lines, title=None):  # noqa: F811
    """lines: [(role, label, what is printed on lines of its own)] -> what is heard. A reading joins the lines."""
    drawn, els, y = [], [], 740
    for role, label, *said in lines:
        top = y
        for t in said:
            drawn.append((72, y, {"H1": 18, "H2": 13}.get(role, 11) if len(said[0]) < 60 else 11, f"{label} {t}".strip() if t is said[0] else t))
            y -= 24 if role == "H1" else 14
        els.append({"role": role, "text": " ".join(said) if role == "LI" else f"{label} {said[0]}".strip(), **({"label": label, "level": 1} if role == "LI" else {}),
                    "bbox": [110, (792 - top - 12) / .792, 900, (792 - y - 8) / .792]})
    return page_of(tmp_path, model, [drawn], [els], title)


def test_a_section_named_like_the_document_is_no_second_title(tmp_path, model):  # noqa: F811
    """The title is in the box at the head of page 1; section III has the same name."""
    heard = form(tmp_path, model, [("P", "", "Policy box"), ("H2", "", "PROCEDURES:"), ("H3", "I.", "Training:"), ("P", "", SAY), ("H3", "II.", "Storage:"), ("P", "", SAY),
                                   ("LI", "III.", "Spray Administration:"), ("P", "", SAY)], "Spray Administration")
    got = {x[17:]: int(x[14]) for x in heard if x.startswith("heading")}
    assert got["III. Spray Administration:"] == got["I. Training:"] == got["II. Storage:"] > got["PROCEDURES:"]


@pytest.mark.parametrize("place", [{"bbox": [110, 185, 900, 225]}, {}])  # some readings give no place
def test_a_section_read_with_its_text_keeps_the_name_it_shares_with_the_document(tmp_path, model, monkeypatch, place):  # noqa: F811
    """The title stands on page 1, the section of the same name on page 2."""
    monkeypatch.setattr("pdfua.headings._series_said", lambda pdf, runs: Always(any=True))
    drawn = [[(72, 740, 18, "Spray Administration"), (72, 700, 11, SAY)],
             [(72, 740, 13, "PROCEDURES:")] + [(72, 720 - 40 * k - 14 * n, 11, t) for k, name in enumerate(("I. Training:", "II. Storage:", "III. Spray Administration:")) for n, t in enumerate((name, SAY))]]
    els = [[{"role": "H1", "text": "Spray Administration"}, {"role": "P", "text": SAY}],
           [{"role": "H2", "text": "PROCEDURES:"}, {"role": "H3", "text": "I. Training:"}, {"role": "P", "text": SAY},
            {"role": "H3", "text": "II. Storage:"}, {"role": "P", "text": SAY}, {"role": "LI", "label": "III.", "level": 1, "text": f"Spray Administration: {SAY}", **place}]]
    heard = page_of(tmp_path, model, drawn, els, "Spray Administration")
    assert [x[14:] for x in heard if x.startswith("heading level 3")] == ["3: I. Training:", "3: II. Storage:", "3: III. Spray Administration:"]


def test_every_section_of_a_series_is_cut_from_its_text(tmp_path, model, monkeypatch):  # noqa: F811
    """All read as list items, two of them with their text: once the model says they are sections, all are."""
    monkeypatch.setattr("pdfua.headings._series_said", lambda pdf, runs: Always(any=True))
    heard = form(tmp_path, model, [("H1", "", "Use of the Spray"), ("H2", "", "PROCEDURES:"), ("LI", "I.", "Response Training for All Staff:", SAY), ("LI", "II.", "Storage:"), ("P", "", SAY),
                                   ("LI", "III.", "Giving It to a Person:", SAY), ("LI", "IV.", "Afterwards:"), ("P", "", SAY)])
    assert [x[14:] for x in heard if x.startswith("heading level 3")] == ["3: I. Response Training for All Staff:", "3: II. Storage:", "3: III. Giving It to a Person:", "3: IV. Afterwards:"]
    assert heard.count(SAY) == 4


class Always(dict):
    def get(self, key, default=None):
        return True


def test_numbered_sentences_are_a_list_throughout(tmp_path, model):  # noqa: F811
    long = "The program the court ordered you to attend is {} at this time, but it may be so later in the year."
    heard = form(tmp_path, model, [("H1", "", "Notice of Treatment"), ("LI", "I.", long.format("not open")), ("LI", "II.", long.format("full")), ("H2", "III.", long.format("closed")), ("H2", "IV.", long.format("open"))])
    assert [x for x in heard if x.startswith("heading")] == ["heading level 1: Notice of Treatment"] and any(x.startswith("III. The program") for x in heard)


@pytest.mark.parametrize("item", [{"text": "1:35PM: Public Comment"}, {"label": "1:35PM:", "text": "Public Comment"}])
def test_a_section_opened_with_the_time_is_asked_about_though_read_as_an_item(tmp_path, monkeypatch, model, item):  # noqa: F811
    page = [(18, True, "Minutes"), (13, True, "1:30PM: Call to Order"), (11, False, SAY), (13, True, "1:35PM: Public Comment"), (11, False, SAY), (13, True, "2:40PM: Adjourn"), (11, False, SAY)]
    monkeypatch.setitem(globals(), "PAGE", page)
    monkeypatch.setitem(globals(), "READ", ["H1", "H2", "P", "LI", "P", "H2", "P"])
    first = globals()["outline"]

    def outline(*a):
        first(*a)
        d = json.loads(model.reply)
        next(e for e in d["elements"] if e["role"] == "LI").update(level=1, **item)
        model.reply = json.dumps(d)
    monkeypatch.setitem(globals(), "outline", outline)
    yes = ["1:35PM: Public Comment"]
    heads, asked, _ = heard(tmp_path, monkeypatch, model, [yes, yes])
    assert len(asked) == 2 and heads == ["1: Minutes", "2: 1:30PM: Call to Order", "2: 1:35PM: Public Comment", "2: 2:40PM: Adjourn"]
