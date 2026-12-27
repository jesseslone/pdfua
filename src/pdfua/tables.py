"""What a table really is: the model says, plain code checks and tags it as that.

Forms, the block at the top of a policy, lists set in columns and addresses side by side are often read
as tables. Cell by cell, "column 3: PAGE:, column 4: Page 1 of 2" tells a listener little; a table is for tabular data only.
Each table is asked about in one short call: one without heads, what heads it has, if any; one with
heads, whether it is tabular data at all. The answers are saved next to the readings.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pikepdf import Array, Dictionary, Name

DPI = 150
KINDS = ("columns", "rows", "pairs", "list", "blocks", "grid", "data")

PROMPT = """The picture is one page. A listener who cannot see it hears a table cell by cell, each cell with its column head and row head. The table below was read from this page without any heads. Look at the picture and say what it really is:

- "columns": it has a row that names the columns. Give "row", the number of that row.
- "rows": no row names the columns, but the first cell of each row names what the rest of the row is about (an item and its amount, a topic and its value).
- "pairs": labels and their values or blanks side by side, as in a form or the block at the top of a policy. Not a grid.
- "list": single items of one kind, set in columns only to save space. Give "order": "down" if the items are meant to be read down each column, "across" if along each row.
- "blocks": separate passages placed side by side, such as addresses or signature lines.
- "grid": a real table with neither kind of head.

The table, row by row:
{rows}

Reply with JSON only: {{"kind": "...", "row": number or null, "order": "down", "across" or null}}"""

PROMPT_HEADS = """The picture is one page. A listener who cannot see it hears a table cell by cell, each cell with its column head. That helps for tabular data and gets in the way for anything else that is only set in boxes or columns. The table below was read from this page. Look at the picture and say what it really is:

- "data": a real table. Its rows are records of one kind or its cells are values, and the heads say what the cells below or beside them are. A table to be filled in is one too when several rows ask for the same things (a log, a sign-in sheet, a list of beneficiaries). So is one of two columns when its heads name them: names and phone numbers, services and counts, conditions and what applies.
- "pairs": labels and their values or blanks, as in a form or the block at the top of a policy: each label belongs to the one place beside or below it.
- "list": single items of one kind, set in columns only to save space.
- "blocks": passages, instructions or parts of a form set in boxes, side by side or one below another.

The table, row by row:
{rows}

Reply with JSON only: {{"kind": "..."}}"""


def _file(pdf, runs) -> Path:
    return Path(runs) / f"{Path(pdf).stem}_tables.json"


def _rows(e) -> list:
    return [[re.sub(r"\s+", " ", str(c)).strip() for c in (r if isinstance(r, list) else [r])] for r in e.get("rows") or []]


def _num(v) -> int:
    return int(v) if str(v or "").isdigit() else 0


def headless(e) -> bool:
    return e.get("role") == "Table" and not _num(e.get("header_rows")) and not _num(e.get("header_cols")) \
        and not e.get("continued_from_previous") and any(any(r) for r in _rows(e))


def _begin(pages) -> None:
    """A table goes on from the page before only when that page ends in one, whatever the reading says."""
    for p, els in enumerate(pages):
        last = next((x for x in reversed(pages[p - 1] if p else []) if str(x.get("role")).lower() != "artifact"), {})
        for e in els:
            if e.get("role") == "Table" and e.get("continued_from_previous") and last.get("role") != "Table":
                e["continued_from_previous"] = False


def _asked(pages):
    """(page from 0, table) for every table to ask about. One that goes on over a page is tabular data."""
    _begin(pages)
    for p, els in enumerate(pages):
        after = next((x for x in (pages[p + 1] if p + 1 < len(pages) else []) if str(x.get("role")).lower() != "artifact"), {})
        last = next((x for x in reversed(els) if str(x.get("role")).lower() != "artifact"), None)
        for e in els:
            if headless(e) or (e.get("role") == "Table" and not e.get("continued_from_previous") and any(any(r) for r in _rows(e))
                               and not (e is last and after.get("role") == "Table" and after.get("continued_from_previous"))):
                yield p, e


def _key(e) -> str:
    """What the answer was given for: it is used for exactly this table only."""
    return json.dumps(_rows(e), ensure_ascii=False)


def parse(reply):
    """{kind, row, order}, or None when there is no usable answer."""
    found = None
    for at in re.finditer(r"\{", reply or ""):
        try:
            x = json.JSONDecoder().raw_decode(reply, at.start())[0]
        except ValueError:
            continue
        if isinstance(x, dict) and x.get("kind") in KINDS:
            found = {"kind": x["kind"], "row": _num(x.get("row")), "order": x.get("order") if x.get("order") in ("down", "across") else None}
    return found


def ask(png, e):
    from .review import _call
    rows = _rows(e)
    text = "\n".join(f"{i + 1}. " + " | ".join(c[:80] or "(empty)" for c in r) for i, r in enumerate(rows[:25]))
    if len(rows) > 25:
        text += f"\n... {len(rows)} rows in all"

    def say(prompt):
        for _ in range(2):
            if (got := parse(_call(png, prompt.format(rows=text)))) is not None:
                return got
        return None
    if not headless(e):
        return say(PROMPT_HEADS)
    got = say(PROMPT)
    if got and got["kind"] in ("columns", "rows", "grid"):  # where its heads are says nothing of whether it is a table
        really = (say(PROMPT_HEADS) or {}).get("kind")
        if really == "blocks" or really == "pairs" and got["kind"] == "columns" and max(map(len, rows)) > 2:
            return {"kind": really, "row": 0, "order": None}
    return got


def look(pdf, runs, pages, doc, workers=8) -> list:
    """Ask about every table not asked about yet. Returns the pages (from 1) left without an answer."""
    from .run_vlm import file_id
    out, src = _file(pdf, runs), file_id(pdf)
    try:
        saved = json.loads(out.read_text())
        saved = saved if saved.get("source") == src else {}
    except (OSError, ValueError):
        saved = {}
    saved = {"source": src, "tables": saved.get("tables") or {}}
    todo = [(p, e) for p, e in _asked(pages) if f"{p + 1} {_key(e)}" not in saved["tables"]]
    png = {p: doc[p].png(dpi=DPI) for p in sorted({p for p, _ in todo})}
    down = []  # failed calls in a row: when the model has stopped answering, the rest are not asked

    def one(x):
        if len(down) >= 2:
            return x, None
        try:
            got = ask(png[x[0]], x[1])
            down.clear()
            return x, got
        except Exception:  # noqa: BLE001 - an extra: the table stands as it was read
            down.append(x)
            return x, None
    missed = []
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for (p, e), got in ex.map(one, todo):
            if got is None:
                missed.append(p + 1)
                continue
            saved["tables"][f"{p + 1} {_key(e)}"] = got
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps(saved, ensure_ascii=False))
            tmp.replace(out)
    return sorted(set(missed))


def boxed(pdf, runs, pages, least=4) -> list:
    """The pages (from 1) where a table of some size is only passages or parts of a form set in boxes."""
    try:
        saved = json.loads(_file(pdf, runs).read_text())["tables"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return sorted({p + 1 for p, e in _asked(pages) if len(_rows(e)) >= least
                   and (saved.get(f"{p + 1} {_key(e)}") or {}).get("kind") == "blocks"})


def _sorted(items) -> bool:
    key = [[(0, int(w), "") if w.isdigit() else (1, 0, w) for w in re.findall(r"\d+|[^\W\d_]+", t.lower())] for t in items]
    return len(items) > 3 and all(a <= b for a, b in zip(key, key[1:]))


def _order(rows, said) -> str:
    """Which way a list in columns runs: the way its items are sorted, otherwise as the model says."""
    nc = max(len(r) for r in rows)
    across = _sorted([c for r in rows for c in r if c])
    down = _sorted([r[c] for c in range(nc) for r in rows if c < len(r) and r[c]])
    return ("down" if down else "across") if down != across else said or "down"


def apply(pdf, runs, pages) -> list:
    """Give the tables the heads the model found, or note what they are for `relabel`. [(page, kind)]"""
    try:
        saved = json.loads(_file(pdf, runs).read_text())["tables"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    done = []
    _begin(pages)
    for p, els in enumerate(pages):
        for e in els:
            got = saved.get(f"{p + 1} {_key(e)}") if e.get("role") == "Table" and not e.get("continued_from_previous") else None
            if not got:
                continue
            rows, kind = _rows(e), got["kind"]
            nc = max(len(r) for r in rows)
            if not headless(e):
                if len(rows) == 2 and nc > 1 and all(rows[0]) and not any(rows[1]):
                    kind = "pairs"  # one empty place under each label: a form
                    nc = 3
                said = [c for r in rows for c in r if c]
                if nc == 2 and any(not c or c.endswith(":") for c in rows[0]):
                    nc = 3  # a label, or nothing, where a head would be
                if nc == 2 and sum(bool(re.match(r"[^:]{2,40}:(\s|$)", c)) for c in said) >= len(said) / 2:
                    nc = 3  # "DATE: 01/01/22", "CHAPTER: 300": each says its own label
                # two columns under their heads, a name and its value, are heard well as a table
                if kind == "blocks" or kind == "pairs" and nc > 2:
                    e["header_rows"] = e["header_cols"] = 0
                    e["_really"] = (kind, None, rows)
                    done.append((p + 1, kind))
                continue
            if kind == "columns":
                if not (0 < got["row"] <= min(3, len(rows) - 1) and sum(map(bool, rows[got["row"] - 1])) >= max(2, nc / 2)):
                    continue
                e["header_rows"] = got["row"]
            elif kind == "rows":
                names = [r[0] for r in rows if any(r)]
                if nc < 2 or not all(names) or len(set(names)) < len(names):  # a name must name one row
                    continue
                e["header_cols"] = 1
            elif kind == "blocks" or kind in ("pairs", "list") and len(rows) <= 30:
                figures = [c for r in rows for c in r if re.fullmatch(r"[$€£(]?[\d.,]+[%)]?", c)]
                if kind == "list" and len(figures) > sum(bool(c) for r in rows for c in r) / 4:
                    continue  # figures belong to something
                e["_really"] = (kind, _order(rows, got["order"]) if kind == "list" else None, rows)
            else:
                continue
            done.append((p + 1, kind))
    return done


def _span(cell) -> int:
    a = cell.get("/A")
    return int(a.get("/ColSpan", 1)) if isinstance(a, Dictionary) else 1


def relabel(pdf, table, really) -> None:
    """Turn a finished Table element into what it is. Its cells keep their content, so every word and
    field stays where it was put; only the structure around them changes."""
    kind, order, rows = really
    grid, others = [], []
    for r, tr in enumerate(table.K):
        if str(tr.get("/S")) != "/TR":
            others.append(tr)
            continue
        at, line = 0, []
        for cell in tr.K:
            words = rows[r][at] if r < len(rows) and at < len(rows[r]) else ""
            if len(cell.get("/K", [])):
                line.append((at, cell, words))
            at += _span(cell)
        grid.append(line)

    def new(kind_, parent, kids):
        el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + kind_), P=parent, K=Array(kids)))
        for k in kids:
            k.P = el
        return el

    def become(cell, role):
        cell.S = Name("/" + role)
        if "/A" in cell:
            del cell.A
        return cell
    kids = list(others)
    if kind == "list":
        cells = [(at, r, cell, words) for r, line in enumerate(grid) for at, cell, words in line]
        body = None
        for _, _, cell, words in sorted(cells, key=lambda x: x[:2]) if order == "down" else cells:
            if not words and body is not None and all(isinstance(k, int) for k in cell.K):
                become(cell, "Span").P = body  # an empty place in the last column is no item
                body.K.append(cell)
                continue
            body = become(cell, "LBody")
            kids.append(new("LI", table, [body]))
    else:
        for line in grid:
            i = 0
            while i < len(line):
                cell, words = line[i][1:]
                pair = kind == "pairs" and words.endswith(":") and i + 1 < len(line) and ":" not in line[i + 1][2]
                if pair:  # "CHAPTER:" and "902" are one passage
                    kids.append(new("P", table, [become(cell, "Span"), become(line[i + 1][1], "Span")]))
                else:
                    become(cell, "P").P = table
                    kids.append(cell)
                i += 1 + pair
    if not kids:
        return
    table.S = Name.L if kind == "list" else Name.Div
    if "/A" in table:
        del table.A
    table.K = Array(kids)
