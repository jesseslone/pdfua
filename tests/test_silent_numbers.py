"""What numbers a page or a line is not read, and is not reported as lost, wherever on the page it stands."""
import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from pdfua import everyword


def _lost(tmp_path, pages, height=792):
    """pages: [[(x, y, text, read)]]. What the every-word check finds missing, as (page, words)."""
    pdf = pikepdf.new()
    top = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, K=Array()))
    for lines in pages:
        pg = pdf.add_blank_page(page_size=(612, height))
        pg.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        ops, n = [], 0
        for x, y, t, read in lines:
            show = f"BT /F1 11 Tf {x} {y} Td ({t}) Tj ET"
            ops.append(f"/P <</MCID {n}>> BDC {show} EMC" if read else f"/Artifact BMC {show} EMC")
            if read:
                top.K.append(pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, K=n, Pg=pg.obj, P=top)))
                n += 1
        pg.Contents = pdf.make_stream("\n".join(ops).encode())
    pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=top))
    pdf.save(tmp_path / "a.pdf")
    return [(n + 1, t) for n, _, t in everyword.lost(tmp_path / "a.pdf")]


BODY = ["The board meets on the first Monday of", "each month in the library, and members", "may bring guests when there is room for"]


def _body(top, k=0, n=12, x=110):
    return [(x, top - 24 * i, f"{BODY[(i + k) % 3]} {'abcdefghijklmnop'[i]}{'qrstuvw'[k]}", True) for i in range(n)]


def test_line_numbers_in_the_margin(tmp_path):
    pages = [_body(700, k) + [(72, 700 - 24 * i, str(12 * k + i + 101), False) for i in range(12)] for k in range(2)]
    assert _lost(tmp_path, pages) == []


def test_a_column_of_numbers_that_do_not_count_up_is_text(tmp_path):
    page = _body(640) + [(72, 640 - 24 * i, str(v), False) for i, v in enumerate([312, 190, 541, 807, 233, 465, 728, 184, 919, 352, 671, 446])]
    assert len(_lost(tmp_path, [page])) == 12


@pytest.mark.parametrize("numbers", [("4", "5", "6"), ("ii", "iii", "iv")])
def test_a_page_number_below_a_small_text_block(tmp_path, numbers):
    pages = [_body(620, k) + [(300, 110, t, False)] for k, t in enumerate(numbers)]
    assert _lost(tmp_path, pages) == []


def test_a_running_head_with_the_page_number_that_changes_with_the_chapter(tmp_path):
    heads = ["2 CHAPTER 1. RULES", "CHAPTER 2. GUESTS 3", "4 CHAPTER 3. ROOMS"]
    assert _lost(tmp_path, [_body(620, k) + [(110, 690, t, False)] for k, t in enumerate(heads)]) == []


def test_running_heads_with_roman_numbers(tmp_path):
    pages = [_body(620, k) + [(110, 760, f"Preface {t}", False)] for k, t in enumerate(("iii", "iv", "v"))]
    assert _lost(tmp_path, pages) == []


def test_a_number_between_dashes(tmp_path):
    assert _lost(tmp_path, [_body(700, n=4) + [(300, 560, "- 7 -", False)] + _body(500, 1, n=4)]) == []


def test_other_first_and_last_lines_still_count(tmp_path):
    pages = [_body(620, 0) + [(110, 690, "Carry 2 photos", False)], _body(620, 1) + [(110, 110, "Hall 14 closes at 9", False)]]
    assert _lost(tmp_path, pages) == [(1, "Carry 2 photos"), (2, "Hall 14 closes at 9")]
