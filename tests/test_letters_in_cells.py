"""Tables whose letters are drawn one at a time: a word is never torn between two cells."""
import pikepdf
from pikepdf import Dictionary, Name

from pdfua import readback
from test_letters import tag  # noqa: F401 - the fixture

NOTE = ["The system fills in the number and list of rules exceeded, the number of rules met, and the number and",
        "list of rules not met. In general no rule should be found to be not applicable, and a decision must be",
        "made for each rule. Where a rule does not apply the reviewer should select the lowest mark and add a",
        "full account of the reasons why the rule does not apply to the building that is being reviewed here."]
RULES = ["210.211 - Zero tolerance of misconduct and", "neglect; the coordinator", "210.215 - Limits to viewing and searches", "210.217 - Hiring and promotion decisions",
         "210.231 - Employee training", "210.233 - Resident education", "210.241 - Screening for risk of harm and abusiveness",
         "210.242 - Use of screening information", "210.251 - Resident reporting", "210.276 - Sanctions for staff"]


def test_the_first_letters_of_a_line_stay_with_it(tag):  # noqa: F811
    pdf = pikepdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    w = 4.6
    pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Courier)))
    ops = []

    def at(x, y, text):
        ops.append(f"BT /F1 7.7 Tf 1 0 0 1 {x} {y} Tm " + " ".join(f"({c}) Tj {w} 0 Td" for c in text) + " ET")
    at(39, 700, "SUMMARY OF FINDINGS")
    for k, t in enumerate(NOTE):
        at(39, 680 - 12 * k, t)
    at(233, 620, "Number exceeded:")
    at(288, 600, "9")
    for k, t in enumerate(RULES):
        at(327, 592 - 14 * k, t)
    at(233, 440, "Number met:")
    at(288, 424, "32")
    pg.Contents = pdf.make_stream("\n".join(ops).encode())
    rows = [["SUMMARY OF FINDINGS", ""], [" ".join(NOTE), ""], ["Number exceeded:", ""], ["9", " ".join(RULES)], ["Number met:", ""], ["32", ""]]
    _, out = tag(pdf, {"role": "Table", "bbox": [60, 105, 950, 475], "rows": rows, "header_rows": 1, "header_cols": 0})
    cells = [i["text"].split() for i in readback.walk(out) if i["role"] == "TD"]
    assert " ".join(RULES).split() in cells and " ".join(NOTE).split() in cells and ["9"] in cells
