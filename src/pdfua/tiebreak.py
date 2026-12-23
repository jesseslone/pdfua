"""Tiebreaker: re-sample only uncertain pages and vote per element.

  python tiebreak.py flag RUNS/v4/COND > pages.txt         # list uncertain pages (+ reason)
  VLM_ONLY=pages.txt VLM_BASE=RUNS/v4/COND \\
      python run_vlm.py CORPUS v4 COND --out RUNS_S1         # and again into RUNS_S2
  python tiebreak.py vote RUNS/v4/COND RUNS_S1/v4/COND RUNS_S2/v4/COND OUT/v4tb/COND

Flags come from the clean-up's own uncertainty: no title found on page 1, a model H1 after
page 1, unnumbered headings (level is a visual guess), list levels the marker walk had to
override. Voting: each base element takes the majority role/level among itself and its
text-matched counterparts in the samples; doc_title is the majority title.
"""
from __future__ import annotations

import collections
import glob
import json
import os
import re
import sys
from pathlib import Path

from . import post


def _docs(d):
    docs = collections.defaultdict(dict)
    for f in glob.glob(f"{d}/*.json"):
        m = re.match(r"(.*)_p(\d+)\.json", os.path.basename(f))
        docs[m[1]][int(m[2])] = f
    return docs


def flag(d):
    for doc, pm in sorted(_docs(d).items()):
        raw = []
        for k in sorted(pm):
            t, els = post.load(json.load(open(pm[k]))["content"])
            raw.append((k, t, [e for e in (els or []) if isinstance(e, dict)]))
        model_lv = {}
        for k, t, els in raw:
            reasons = []
            if k == 1 and not t:
                reasons.append("no_title")
            if k > 1 and any(e.get("role") == "H1" for e in els):
                reasons.append("late_h1")
            if any(e.get("role") in ("H2", "H3", "H4") and not post.marker_style(e.get("text")) for e in els):
                reasons.append("unnumbered_heading")
            lis = [e for e in els if e.get("role") == "LI"]
            if lis:
                before = [str(e.get("level")) for e in lis]
                post.relevel([[dict(e) for e in lis]])
                tmp = [dict(e) for e in lis]
                post.relevel([tmp])
                changed = sum(a != str(b.get("level")) for a, b in zip(before, tmp))
                if changed / len(lis) > 0.2:
                    reasons.append("list_override")
            if reasons:
                print(f"{doc}_p{k}", " ".join(reasons))


def _key(e):
    return post._t(e.get("text") if e.get("role") != "Table" else e.get("rows"))


def vote(base, *samples, out):
    os.makedirs(out, exist_ok=True)
    for f in glob.glob(f"{base}/*.json"):
        name = os.path.basename(f)
        rec = json.load(open(f))
        alts = [json.load(open(Path(s) / name)) for s in samples if (Path(s) / name).exists()]
        if not alts:
            json.dump(rec, open(Path(out) / name, "w"))
            continue
        t0, e0 = post.load(rec["content"])
        loads = [post.load(a["content"]) for a in alts]
        titles = [t0] + [t for t, _ in loads]
        tc = collections.Counter(" ".join(post._t(t)) for t in titles if t)
        doc_title = None
        if tc:
            best, n = tc.most_common(1)[0]
            doc_title = next(t for t in titles if t and " ".join(post._t(t)) == best) if n >= 2 or not t0 else t0
        els = [e for e in (e0 or []) if isinstance(e, dict)]
        for e in els:
            roles, levels = [e.get("role")], [e.get("level")]
            k = _key(e)
            for _, ea in loads:
                cands = [(post._f1(k, _key(x)), x) for x in (ea or []) if isinstance(x, dict)]
                if cands:
                    s, x = max(cands, key=lambda c: c[0])
                    if s >= 0.6:
                        roles.append(x.get("role"))
                        levels.append(x.get("level"))
            r, n = collections.Counter(roles).most_common(1)[0]
            if n >= 2:
                e["role"] = r
            if e.get("role") == "LI":
                lv, n = collections.Counter(str(v) for v in levels if v is not None).most_common(1)[0] if any(levels) else (None, 0)
                if n >= 2 and lv and lv.isdigit():
                    e["level"] = int(lv)
        rec = dict(rec, content=json.dumps({"doc_title": doc_title, "elements": els}))
        json.dump(rec, open(Path(out) / name, "w"))


if __name__ == "__main__":
    if sys.argv[1] == "flag":
        flag(sys.argv[2])
    else:
        vote(sys.argv[2], *sys.argv[3:-1], out=sys.argv[-1])
