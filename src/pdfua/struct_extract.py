"""Structured extraction: one breakpoint call per document, tree from the marker stack.

  python struct_extract.py PDF_DIR RUNS_DIR OUT [--jobs 6] [--only REGEX]

How it works:
  - furniture: nothing is stripped from the first page of a part (except bare page numbers);
    running-header lines match fuzzily (OCR variants such as "INUMBER:"); footer metadata
    (supersedes / review due) is parsed before the footer lines are stripped
  - breakpoint prompt: numbered headings vs list items spelled out; definition_term label;
    no levels requested (heading/item levels come from the marker stack)
  - robustness: one retry on unparseable JSON; documents over CHUNK lines are split into
    overlapping chunks, one call each
  - metadata: deterministic title-block parse over the VLM elements first, LLM
    metadata fills gaps, footer metadata fills supersedes / review_due
Responses: OUT/calls/<stem>[.cN].json, saved as they land and reused on rerun.
"""
from __future__ import annotations

import argparse
import os
import difflib
import json
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pikepdf

from . import post
from . import structure as S
from .tag import load_pages


def tagtext(e):
    t = e.get("text")
    return " ".join(map(str, t)) if isinstance(t, list) else str(t or "")

CHUNK, OVERLAP = 400, 40
_FOOT = re.compile(r"(supersedes|supercedes)\s+policy\s+dated|next\s+due\s+for\s+review", re.I)


def _fkey(s):
    return re.sub(r"[^a-z#]", "", re.sub(r"\d+", "#", s.lower()))


_OPEN = re.compile(r"(?<![A-Za-z])(approved\s+by|effective)\s*:", re.I)


def part_start_pages(pdf, runs, n):
    """0-based pages that open a part: page 0, and any page whose raw VLM elements (before
    clean-up, Artifacts included) carry an opening title-block field (APPROVED BY: / Effective:).
    Continuation headers repeat Subject / Index / Page / Chapter, never these."""
    out = {0}
    for i in range(1, n):
        f = runs / f"{pdf.stem}_p{i + 1}.json"
        if not f.exists():
            continue
        _, els = post.load(json.load(open(f))["content"])
        txt = " ".join(tagtext(e) + " " + json.dumps(e.get("rows") or "") for e in (els or []) if isinstance(e, dict))
        if _OPEN.search(txt):
            out.add(i)
    return sorted(out)


def source_lines(pdf: Path, runs: Path):
    n = len(pikepdf.open(pdf).pages)
    raw = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout.split("\f")
    v4 = load_pages(pdf, runs, n)
    starts = set(part_start_pages(pdf, runs, n))
    pages = []
    for i in range(n):
        txt = raw[i] if i < len(raw) else ""
        if len(re.sub(r"\s", "", txt)) >= 50:
            lines = [(l.rstrip(), False, "text") for l in txt.split("\n") if l.strip()]
        else:
            lines = []
            for e in v4[i]:
                if str(e.get("role")).lower() == "figure":
                    continue
                art = str(e.get("role")).lower() == "artifact"
                for l in B.elem_lines(e):
                    if l.strip() and l.strip() != "None":
                        lines.append((l, art, "vlm"))
        pages.append(lines)
    ZT = 12  # header zone: title-block grids run to ~12 layout lines
    zkeys = [{_fkey(t) for t, _, _ in lines[:ZT] + lines[-5:] if _fkey(t)} for lines in pages]
    zblob = ["|".join(sorted(ks)) for ks in zkeys]

    def pages_with(k, me, short=True):
        c = 1
        for j, ks in enumerate(zkeys):
            if j == me:
                continue
            rest = k
            for x in sorted(ks, key=len, reverse=True):
                if len(x) >= 4:
                    rest = rest.replace(x, "")
            if k in ks:
                c += 1
                continue
            if not short:  # fuzzy rules only for short, header-like lines
                continue
            if (len(k) >= 4 and k in zblob[j]) or len(rest) <= 2 or any(difflib.SequenceMatcher(None, k, x).ratio() >= 0.85 for x in ks if abs(len(x) - len(k)) <= max(3, len(k) // 5)):
                c += 1
        return c

    out, footer_meta = [], []
    for i, lines in enumerate(pages):
        for j, (t, art, o) in enumerate(lines):
            inzone = j < ZT or j >= len(lines) - 5
            pg = B._PGNUM.match(t) is not None
            if i in starts:
                fur = pg and inzone  # first page of a part: keep everything but bare page numbers
            else:
                k = _fkey(t)
                fur = art or (inzone and (pg or (n >= 2 and bool(k) and pages_with(k, i, len(t.split()) <= 5) >= max(2, 0.5 * n))))
            if fur and _FOOT.search(t):
                md = S.parse_metadata([t.replace("SUPERCEDES", "SUPERSEDES").replace("Supercedes", "Supersedes")])
                footer_meta.append((i, {k2: v for k2, v in md.items() if k2 in ("supersedes", "review_due") and v}))
            out.append({"page": i + 1, "text": t, "fur": bool(fur), "origin": o})
    return out, footer_meta, sorted(starts), v4


PROMPT = """You are structuring a government policy document. Below are its text lines in reading order, each prefixed with a line number (NNNN|text). Running headers, footers and page numbers are mostly removed. Layout spacing is preserved, so a title-block grid may put labels on one line and their values on the next.{chunknote}

The document has one or more PARTS. Usually one policy; but an interim memorandum (or other attached document) with its own title block is a separate part, e.g. a memo stapled in front of the policy it amends.

Return ONLY JSON:
{{"parts":[{{"start_line":N,"metadata":{{"index_number":"","title":"","chapter":"","section":"","policy_type":"","effective_date":"","approved_by":"","review_due":"","supersedes":"","authority_references":[],"attachments":[]}}}}],
 "breakpoints":[{{"line":N,"label":"...","echo":"first 3 words of that line"}}]}}

metadata: copy values verbatim from the lines ("" or [] if absent). title = the policy/memo title (Subject / TITLE / MEMO TITLE), not "Policies and Procedures". policy_type = distribution or P&P/memo type (e.g. Public). effective_date = Effective date or the DATE field. review_due = "Due for Rev" / next review date. supersedes = superseded policy date if stated. authority_references and attachments are lists, one entry per reference / form, verbatim including any "A." prefix; "(None.)" means [].

breakpoints: one entry for EVERY line that OPENS a structural element of the body; lines not listed continue the element above them (wrapped text). Labels:
- title: the line holding a part's title (one per part)
- section_heading: a top-level heading of the body (e.g. "I. Authority", "AUTHORITY:", "PROCEDURES:")
- subsection_heading: a heading below a section heading. A NUMBERED OR LETTERED line is a heading, not a list item, when it is a short title with no sentence after it (e.g. "A. Records", "1. Timelines", "I. Division Of Institutions:" under "PROCEDURES:")
- item_label: a list item: a marker ("A.", "1.", "(a)", "i.", bullet) followed by sentence content ("A. The Director shall ...")
- definition_term: a term being defined, on its own line or at the start of a line, usually ending in ":" or followed by a dash (e.g. "Report Month:", "Contraband:"); its definition follows
- paragraph: a line that starts a new unnumbered paragraph of body text
- table_start: the first line of a table (its header row); following rows continue it
Title-block lines before the first heading need no breakpoints (except title). Do not skip any item: every list item needs its own breakpoint.

Lines:
{lines}"""


def _parse(c):
    s = c[c.find("{"): c.rfind("}") + 1]
    return json.loads(s)


def call_chunk(lines, lo, hi, f, total):
    if f.exists():
        return json.load(open(f))
    from . import run_vlm
    note = "" if (lo == 0 and hi >= total) else (
        f"\nThis is an EXCERPT: lines {lo}-{hi - 1} of {total}. Report parts whose title block starts in this excerpt, and breakpoints for lines in it.")
    p = PROMPT.format(chunknote=note, lines="\n".join(f"{n:04d}|{lines[n]}" for n in range(lo, hi)))
    t, tries = time.time(), 0
    c, usage = None, None
    for tries in (1, 2):  # one retry on unparseable JSON
        try:
            c, usage = run_vlm.call([{"type": "text", "text": p}], max_tokens=24000)
            _parse(c)
            break
        except Exception as e:
            print(f.name, "attempt", tries, "failed:", str(e)[:80], flush=True)
    if c is None:
        return None
    r = {"secs": round(time.time() - t, 1), "usage": usage, "content": c, "tries": tries, "lo": lo, "hi": hi}
    f.parent.mkdir(parents=True, exist_ok=True)
    json.dump(r, open(f, "w"))
    print(f.stem, r["secs"], (usage or {}).get("completion_tokens"), "tries", tries, flush=True)
    return r


def chunks(n):
    if n <= CHUNK:
        return [(0, n)]
    out, lo = [], 0
    while lo < n:
        hi = min(n, lo + CHUNK)
        out.append((lo, hi))
        if hi == n:
            break
        lo = hi - OVERLAP
    return out


def merge(resps, spans):
    """Each line's breakpoint comes from the chunk where it lies furthest from an edge."""
    bps, parts = {}, []
    for k, (r, (lo, hi)) in enumerate(zip(resps, spans)):
        o = _parse(r["content"])
        own_lo = lo + (OVERLAP // 2 if k > 0 else 0)
        own_hi = hi - (OVERLAP // 2 if k < len(spans) - 1 else 0)
        for b in o.get("breakpoints") or []:
            try:
                n = int(b["line"])
            except Exception:
                continue
            if own_lo <= n < own_hi:
                bps[n] = b
        for p in o.get("parts") or []:
            try:
                s = int(p.get("start_line") or 0)
            except Exception:
                continue
            if k > 0 and s - lo < 5 and not str((p.get("metadata") or {}).get("title") or "").strip():
                continue  # a later chunk "starting a part" at its own first line is an excerpt artefact
            if not any(abs(s - q["start_line"]) < 30 for q in parts):
                parts.append({"start_line": s, "metadata": p.get("metadata") or {}})
    return {"parts": parts, "breakpoints": [bps[k] for k in sorted(bps)]}


def flat_from(lines, o):
    """B1 assembler (marker-stack levels) + definition_term."""
    bps = {}
    for b in o.get("breakpoints") or []:
        try:
            n = int(b["line"])
        except Exception:
            continue
        ew = B._words(str(b.get("echo", "")))[:3]
        if ew and n < len(lines) and B._words(lines[n])[:len(ew)] != ew:
            for dn in (1, -1, 2, -2, 3, -3):
                if 0 <= n + dn < len(lines) and B._words(lines[n + dn])[:len(ew)] == ew and (n + dn) not in bps:
                    n += dn
                    break
        if 0 <= n < len(lines):
            bps[n] = b
    pl = sorted([(int(p.get("start_line") or 0), p.get("metadata") or {}) for p in o.get("parts") or []], key=lambda x: x[0])
    if pl:
        pl[0] = (0, pl[0][1])
    pmeta = dict(pl) or {0: {}}
    flat, hstack, hprev, lstack, lprev, cur, in_title = [], [], {}, [], {}, None, True
    for n, t in enumerate(lines):
        lab = (bps.get(n) or {}).get("label")
        if n in pmeta:
            flat.append({"k": "part", "llm_meta": pmeta[n], "line": n})
            hstack, hprev, lstack, lprev, cur, in_title = [], {}, [], {}, None, True
        if lab in ("section_heading", "subsection_heading"):
            in_title = False
            if lab == "section_heading":
                hstack, hprev, lv = [], {}, 2
            else:
                st = post.marker_style(t) or ("caps" if t.strip().upper() == t.strip() else "plain")
                d, st = post._walk(hstack, st, hprev)
                hprev[st] = t.strip()[:1]
                lv = min(4, 3 + d)
            cur = {"k": "heading", "level": lv, "text": t.strip()}
            flat.append(cur)
            lstack, lprev = [], {}
        elif lab == "item_label":
            in_title = False
            label, body = B.split_label(t)
            d, st = post._walk(lstack, post.marker_style(label or ""), lprev)
            lprev[st] = str(label or "").strip()[:1]
            cur = {"k": "item", "depth": d + 1, "label": label, "text": body}
            flat.append(cur)
        elif lab == "definition_term" and not in_title:
            cur = {"k": "defn", "text": t.strip()}
            flat.append(cur)
        elif lab == "table_start" and not in_title:
            cur = {"k": "table", "rows": [re.split(r"\s{2,}", t.strip())]}
            flat.append(cur)
        elif lab == "title":
            cur = {"k": "meta", "text": t.strip()}
            flat.append(cur)
        elif lab == "paragraph" and not in_title:
            cur = {"k": "para", "text": t.strip()}
            flat.append(cur)
        else:
            if in_title or cur is None:
                flat.append({"k": "meta", "text": t.strip()})
                cur = None if in_title else cur
            elif cur["k"] == "table":
                cur["rows"].append(re.split(r"\s{2,}", t.strip()))
            elif cur["k"] == "heading":
                cur = {"k": "para", "text": t.strip()}
                flat.append(cur)
            else:
                cur["text"] = (cur["text"] + " " + t.strip()).strip()
    return flat


def a_meta_parts(v4):
    return [p.metadata for p in S.build(B.a_flat(v4)).parts]


def force_parts(keep, starts, o):
    """A page where the VLM saw a new title block (H1) opens a part even if the LLM missed it."""
    parts = list(o.get("parts") or [])
    have = []
    for p in parts:
        try:
            have.append(int(p.get("start_line") or 0))
        except Exception:
            pass
    for pg in starts:
        if pg == 0:
            continue
        idx = [n for n, s in enumerate(keep) if s["page"] == pg + 1]
        if idx and not any(idx[0] - 5 <= h <= idx[-1] for h in have):
            parts.append({"start_line": idx[0], "metadata": {}, "forced": True})
    return {**o, "parts": parts}


def build_doc(src, footer_meta, v4, o, starts=()):
    keep = [s for s in src if not s["fur"]]
    lines = [s["text"] for s in keep]
    o = force_parts(keep, starts, o)
    flat = flat_from(lines, o)
    doc = S.build([f if f["k"] != "part" else {"k": "part"} for f in flat])
    pflat = [f for f in flat if f["k"] == "part"]
    ameta = a_meta_parts(v4)
    # page where each part starts, to route footer metadata to its part
    pstart = [keep[f["line"]]["page"] if f["line"] < len(keep) else 1 for f in pflat]
    for i, (p, f) in enumerate(zip(doc.parts, pflat)):
        llm = {k: v for k, v in (f["llm_meta"] or {}).items() if k in S.FIELDS and v not in (None, "", [])}
        am = ameta[i] if i < len(ameta) and len(ameta) == len(pflat) else {}
        md = {**llm, **{k: v for k, v in am.items() if v not in (None, "", [])}}
        lo, hi = pstart[i], (pstart[i + 1] if i + 1 < len(pstart) else 10 ** 6)
        for pg, fm in footer_meta:
            if lo <= pg + 1 < hi:
                for k, v in fm.items():
                    md.setdefault(k, v)
        p.det_metadata = dict(p.metadata)
        for k, v in p.det_metadata.items():  # this part's own title-block lines, parsed
            if v not in (None, "", []):
                md.setdefault(k, v)
        p.metadata = md
    return doc


def run_doc(pdf, runs, out):
    src, footer_meta, starts, v4 = source_lines(pdf, runs)
    keep = [s for s in src if not s["fur"]]
    lines = [s["text"] for s in keep]
    spans = chunks(len(lines))
    resps = []
    for k, (lo, hi) in enumerate(spans):
        f = out / "calls" / (f"{pdf.stem}.json" if len(spans) == 1 else f"{pdf.stem}.c{k}.json")
        r = call_chunk(lines, lo, hi, f, len(lines))
        if r is None:
            return
        resps.append(r)
    try:
        o = merge(resps, spans)
        doc = build_doc(src, footer_meta, v4, o, starts)
    except Exception as e:
        print(pdf.stem, "PARSE FAIL", e, flush=True)
        json.dump({"parse_error": str(e)}, open(out / f"{pdf.stem}.json", "w"))
        return
    u = [r.get("usage") or {} for r in resps]
    B.save(doc, out / f"{pdf.stem}.json", {
        "gate": B.conservation(src, doc), "secs": round(sum(r["secs"] for r in resps), 1),
        "prompt_tokens": sum(x.get("prompt_tokens") or 0 for x in u), "completion_tokens": sum(x.get("completion_tokens") or 0 for x in u),
        "chunks": len(spans), "tries": [r.get("tries", 1) for r in resps], "part_start_pages": [s + 1 for s in starts],
        "footer_meta": footer_meta})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdfs")
    ap.add_argument("runs")
    ap.add_argument("out")
    from . import run_vlm  # noqa: F401  (loads .env before defaults are read)
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2), help="parallel VLM requests (env PDFUA_VLM_CONCURRENCY, default 2)")
    ap.add_argument("--only", default=None)
    a = ap.parse_args()
    pdfs = sorted(Path(a.pdfs).glob("*.pdf"))
    if a.only:
        pdfs = [p for p in pdfs if re.search(a.only, p.stem)]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(lambda p: run_doc(p, Path(a.runs), out), pdfs))


if __name__ == "__main__":
    main()
