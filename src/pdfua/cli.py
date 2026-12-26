"""pdfua command line.

    pdfua tag IN.pdf [IN2.pdf ...] --out DIR     read each page with the model, then tag
    pdfua readback TAGGED.pdf                     print the structure a screen reader gets
    pdfua listen TAGGED.pdf                       what a screen reader says, and what would sound wrong
    pdfua repair IN.pdf OUT.pdf                   fix a tagged PDF, keeping its tags
    pdfua review TAGGED.pdf [...]                 list possible problems a validator can't see, for a person
    pdfua outdated [--redo]                       files an older version made that this one would do better
    pdfua scan DIR --backup BAK [--dry-run]       remediate a folder tree in place, originals to BAK
    pdfua restore DIR --backup BAK                put the originals back
    pdfua serve [--out DIR]                       a local web page: drop PDFs in, watch progress

The model's page readings are saved under DIR/pages/ as they arrive, so an interrupted run
resumes where it stopped and re-tagging after a code change costs no model calls.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def _fmt_secs(x):
    x = int(x)
    return f"{x // 60}m{x % 60:02d}s" if x >= 60 else f"{x}s"


class Progress:
    """Live per-document progress. On a terminal it redraws one line per document in place;
    piped to a file or CI log it prints one plain line per change of stage."""

    ICON = {"queued": "·", "reading": "◐", "checking": "◐", "tagging": "◓", "validating": "◑", "repairing": "◒", "done": "✓", "failed": "✗"}

    def __init__(self, names, stream=sys.stderr):
        import threading
        self.names = list(names)
        self.state = {n: {"name": n, "stage": "queued", "pages": 0, "pages_done": 0, "secs": 0.0} for n in self.names}
        self.stream = stream
        self.tty = stream.isatty() and os.environ.get("TERM") != "dumb"
        self.color = self.tty and not os.environ.get("NO_COLOR")
        self.lock = threading.Lock()
        self.drawn = 0
        self.last_stage = {}
        self.width = min(shutil.get_terminal_size((100, 20)).columns, 120)

    def _c(self, code, text):
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def _line(self, st):
        name = st["name"]
        name = name if len(name) <= 34 else name[:31] + "..."
        n, k = st.get("pages") or 0, st.get("pages_done") or 0
        stage = st["stage"]
        icon = self.ICON.get(stage, "?")
        if stage == "done":
            v = st.get("verapdf")
            cov = st.get("coverage")
            verdict = {"PASS": self._c("32", "veraPDF pass"), "FAIL": self._c("31", "veraPDF FAIL")}.get(v, "not validated")
            tail = f"{n} page{'s' if n != 1 else ''}  {verdict}" + (f"  {cov:.0%} tagged" if cov is not None else "")
            mark = self._c("33", "!") if st.get("problems") or v == "FAIL" else self._c("32", icon)
            return f"{mark} {name:<34} {tail}{'  needs a look' if st.get('problems') else ''}  {_fmt_secs(st['secs'])}"
        if stage == "failed":
            return f"{self._c('31', icon)} {name:<34} {self._c('31', (st.get('error') or 'failed')[:60])}"
        bar_w = 20
        frac = (k / n) if n else 0.0
        if stage in ("checking", "tagging", "validating", "repairing"):
            frac = 1.0
        fill = int(round(frac * bar_w))
        bar = self._c("36", "█" * fill) + self._c("2", "░" * (bar_w - fill))
        what = {"queued": "waiting", "reading": f"page {min(k + 1, n) if n else '-'}/{n or '?'}",
                "checking": "second look", "tagging": "tagging", "validating": "checking PDF/UA",
                "repairing": "repairing tags"}.get(stage, stage)
        eta = ""
        ps = st.get("page_secs") or []
        if stage == "reading" and ps and n:
            eta = f"  ~{_fmt_secs(sum(ps) / len(ps) * (n - k))} left"
        return f"{self._c('36', icon)} {name:<34} {bar} {what:<16} {_fmt_secs(st['secs'])}{eta}"

    def update(self, st):
        from .jobs import coverage
        with self.lock:
            st = dict(st)
            st["coverage"] = coverage(st.get("stats") or {})
            self.state[st["name"]] = st
            if self.tty:
                self._redraw()
            elif self.last_stage.get(st["name"]) != st["stage"] or st["stage"] == "reading" and st.get("pages_done"):
                key = (st["stage"], st.get("pages_done"))
                if self.last_stage.get(st["name"]) != key:
                    self.last_stage[st["name"]] = key
                    print(self._line(st), file=self.stream, flush=True)

    def _redraw(self):
        if self.drawn:
            self.stream.write(f"\033[{self.drawn}F")
        done = sum(self.state[n]["stage"] in ("done", "failed") for n in self.names)
        lines = [self._line(self.state[n])[: self.width + 40] for n in self.names]
        lines.append(self._c("1", f"{done}/{len(self.names)} documents finished"))
        for ln in lines:
            self.stream.write("\033[2K" + ln + "\n")
        self.drawn = len(lines)
        self.stream.flush()

    def summary(self, out):
        from .jobs import explain
        sts = [self.state[n] for n in self.names]
        ok = [s for s in sts if s["stage"] == "done"]
        passed = sum(s.get("verapdf") == "PASS" for s in ok)
        failed = [s for s in sts if s["stage"] == "failed" or s.get("verapdf") == "FAIL"]
        print(file=self.stream)
        msg = f"{len(ok)}/{len(sts)} tagged"
        if any(s.get("verapdf") for s in ok):
            msg += f", {passed} pass veraPDF's PDF/UA-1 checks"
        print(self._c("1", msg) + f"  ->  {out}", file=self.stream)
        for s in failed:
            why = s.get("error") or (explain(s["rules"], ((s.get("stats") or {}).get("fonts") or {}).get("not_embedded") or ()) if s.get("rules") else "veraPDF FAIL")
            print(self._c("31", f"  ✗ {s['name']}: {why}"), file=self.stream)
        for s in ok:
            for why in s.get("problems") or []:
                print(self._c("33", f"  ! {s['name']}: {why}"), file=self.stream)
            for why in s.get("notes") or []:
                print(f"  - {s['name']}: {why}", file=self.stream)
            scans = len((s.get("stats") or {}).get("scan_pages_given_text") or [])
            if scans:
                print(f"  - {s['name']}: {scans} page{'s' if scans > 1 else ''} had little or no text of {'their' if scans > 1 else 'its'} own; the wording is the model's "
                      "transcription; proofread it", file=self.stream)
        if not shutil.which("verapdf") and ok:
            print("  (veraPDF not found: output was not validated. See README, 'Install'.)", file=self.stream)
        if ok:
            print("  veraPDF checks the machine-testable rules only. Still check by hand: reading order, headings, "
                  "table headers and alt text.", file=self.stream)


def _expand(paths):
    pdfs = []
    for p in map(Path, paths):  # a folder means the PDFs directly in it
        pdfs += sorted(q for q in p.iterdir() if q.suffix.lower() == ".pdf") if p.is_dir() else [p]
    if not pdfs:
        sys.exit("no PDFs found")
    missing = [p for p in pdfs if not p.is_file()]
    if missing:
        sys.exit("not found: " + ", ".join(map(str, missing)))
    return pdfs


def cmd_tag(a):
    from . import worklog
    from .jobs import process

    out = Path(a.out)
    pdfs = _expand(a.pdfs)
    seen = {}
    for p in pdfs:
        if (q := seen.setdefault(p.stem.casefold(), p)) is not p:
            sys.exit(f"{q} and {p} have the same name and would overwrite each other; tag them into separate --out folders")
    prog = Progress([p.name for p in pdfs])
    jobs = a.jobs or int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2)
    from .run_vlm import set_concurrency
    set_concurrency(jobs)  # model calls in flight follow --jobs
    with ThreadPoolExecutor(max(1, jobs)) as ex:  # documents in parallel; pages of one run in order
        def one(p):
            st = process(p, out, a.lang, not a.no_validate, prog.update)
            if st["stage"] == "done":
                worklog.add("tag", p, st["dest"], st)
            return st
        results = list(ex.map(one, pdfs))
    prog.summary(out)
    if a.json:
        print(json.dumps(results, indent=1, default=str))
    sys.exit(0 if all(r["stage"] == "done" and r.get("verapdf") in (None, "PASS") and not r["problems"] for r in results) else 1)


def cmd_scan(a):
    from .scan import run_scan

    prog = [None]

    def update(st):
        if prog[0] is None:
            return
        if st["name"] not in prog[0].state:
            prog[0].names.append(st["name"])
        prog[0].update(st)

    prog[0] = Progress([])
    from .run_vlm import set_concurrency
    set_concurrency(a.jobs or int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2))
    r = run_scan(a.folder, a.backup, a.dry_run, a.min_tagged, a.lang,
                 a.jobs or int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2), update,
                 retag_tagged=a.retag_tagged, server=a.server, recheck=a.recheck, keep_tags=a.keep_tags)
    print(file=sys.stderr)
    for f in r["files"]:
        why = f" ({w})" if (w := f.get("why") or f.get("was")) else ""
        print(f"{f['action']:>16}  {f['file']}{why}")
        for note in f.get("notes") or []:
            print(" " * 18 + "- " + note)
    print("\n" + ", ".join(f"{v} {k}" for k, v in sorted(r["summary"].items())) or "no PDFs found")
    if r.get("report_path"):
        print(f"report: {r['report_path']}")
    for w in r.get("warnings") or []:
        print("warning: " + w)
    if a.dry_run:
        print("dry run: nothing was changed")


def cmd_restore(a):
    from .scan import run_restore
    for f in run_restore(a.folder, a.backup, a.dry_run):
        print(f"{f['action']:>16}  {f['file']}" + (f" ({f['why']})" if f.get("why") else ""))


def cmd_repair(a):
    from . import worklog
    from .repair import repair
    from .jobs import LOSS, protection, verapdf
    if Path(a.out).exists() and Path(a.out).samefile(a.pdf):
        sys.exit("the output would overwrite the input; choose another name")
    r = repair(a.pdf, a.out, a.lang, not a.no_vlm and bool(os.environ.get("PDFUA_VLM_BASE_URL")))
    if r.get("retag_advised"):
        print(json.dumps(r) if a.json else f"not repaired: {r.get('error')}. Use `pdfua tag` to tag it afresh.")
        sys.exit(0 if a.json else 1)
    v = verapdf(Path(a.out))
    worklog.add("repair", a.pdf, a.out, {
        "stats": r, "verapdf": v[0] if v else None, "rules": v[1] if v else [],
        "made_by": worklog.made_by(bool(r.get("figure_alt_by_model"))),
        "problems": ([f"{n} image(s) got only a placeholder description"] if (n := r.get("figure_alt_placeholder")) else []) + r.get("tag_warnings", []),
        "notes": [LOSS[k] for k in protection(Path(a.pdf))]})
    if a.json:
        print(json.dumps(r))
        return
    for k in protection(Path(a.pdf)):
        print(f"note: {LOSS[k]}")
    if r.get("figure_alt_placeholder"):
        print(f"needs a look: {r['figure_alt_placeholder']} image(s) got only the placeholder description \"Figure\"")
    if r.get("font_look_alikes"):
        from .jobs import stood_in
        print(f"note: {stood_in(r['font_look_alikes'])}")
    for w in r.get("tag_warnings", []):
        print(f"note: {w}; `pdfua tag` makes new tags")
    fixes = ", ".join(f"{k.replace('_', ' ')} {v_}" for k, v_ in r.items() if k not in ("pages", "headings") and isinstance(v_, int) and v_ and not isinstance(v_, bool))
    print(f"{a.out}: PDF/UA {v[0] if v else 'not checked (veraPDF missing)'}" + (f"; fixed: {fixes}" if fixes else ""))
    if v and v[1]:
        from .jobs import explain
        fonts_only = all(x.startswith("7.21") for x in v[1])  # new tags would not change those
        print("still failing: " + explain(v[1], r.get("fonts_not_embedded") or ()) + ("" if fonts_only else ". `pdfua tag` makes new tags instead"))


def cmd_review(a):
    from . import review, run_vlm
    pdfs = _expand(a.pdfs)
    status = 0
    for pdf in pdfs:
        try:
            r = review.review(pdf, progress=lambda n, of: print(f"  {pdf.name}: page {n} of {of}", file=sys.stderr))
        except run_vlm.NotConfigured:
            raise
        except Exception as e:
            print(f"{pdf.name}: not reviewed: {e}", file=sys.stderr)
            status = 1
            continue
        out = Path(a.out) if a.out else pdf.parent
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{pdf.stem}-review.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / f"{pdf.stem}-review.md").write_text(review.report(r), encoding="utf-8")
        print(f"{pdf.name}: {len(r['problems'])} possible problem{'s' * (len(r['problems']) != 1)}, {out / (pdf.stem + '-review.md')}")
    sys.exit(status)


def cmd_outdated(a):
    from . import __version__, outdated
    found = outdated.outdated()
    if not found:
        print(f"nothing in the work log would gain from pdfua {__version__}")
    failed = 0
    for x in found:
        print(f"{x['output']}\n    made by {x['pdfua'] or 'an unknown version'}; now better: {'; '.join(x['why'])}"
              + (f"\n    cannot be redone: {x['blocked']}" if x["blocked"] else ""))
        if a.redo and x["redo"]:
            r = outdated.redo(x, a.lang)
            failed += not r["done"]
            print("    redone" if r["done"] else f"    kept as it was: {r['why']}")
    if found and not a.redo and any(x["redo"] for x in found):
        print(f"\n{sum(x['redo'] for x in found)} can be done again from the original: pdfua outdated --redo")
    sys.exit(1 if failed else 0)


def cmd_serve(a):
    from .serve import serve
    serve(a.host, a.port, Path(a.out), a.lang, a.jobs or int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2), not a.no_browser)


def cmd_listen(a):
    from .listen import changes, listen

    got = listen(a.pdf)
    if a.json:
        print(json.dumps(got, indent=1, ensure_ascii=False))
    elif a.against:
        diff = changes(Path(a.against).read_text(encoding="utf-8"), got["lines"])
        print("\n".join(diff) or "said just as in the checked reading")
        sys.exit(1 if diff else 0)
    else:
        if not a.points:
            print("\n".join(got["lines"]))
        for page, what in got["points"]:
            print(f"* {f'page {page}: ' if page else ''}{what}", file=sys.stdout if a.points else sys.stderr)


def cmd_readback(a):
    from . import readback

    sys.argv = ["readback", a.pdf] + (["--json"] if a.json else [])
    items = readback.walk(a.pdf)
    if a.json:
        import json
        print(json.dumps(items, indent=1, ensure_ascii=False))
    else:
        for it in items:
            print("  " * it["depth"] + it["role"] + (f": {it['text'][:90]}" if it["text"] else ""))


def main(argv=None):
    import logging
    # library chatter (pdfminer's font warnings, pikepdf notes) would scramble the progress display
    for name in ("pdfminer", "pikepdf", "fontTools"):
        logging.getLogger(name).setLevel(logging.ERROR)
    ap = argparse.ArgumentParser(prog="pdfua", description="Tag PDFs for accessibility (PDF/UA) with a vision model.")
    from . import __version__
    ap.add_argument("--version", action="version", version=f"pdfua {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tag", help="read pages with the model and write tagged PDFs")
    t.add_argument("pdfs", nargs="+", help="PDF files, or folders of them")
    t.add_argument("--out", required=True, help="output folder (model readings are kept in OUT/pages)")
    t.add_argument("--lang", default="auto", help="document language, e.g. en-US (default: the file's own, else detected)")
    t.add_argument("--jobs", type=int, default=0, help="documents at once (default PDFUA_VLM_CONCURRENCY or 2)")
    t.add_argument("--no-validate", action="store_true", help="skip the veraPDF check even if installed")
    t.add_argument("--json", action="store_true", help="print a JSON report of every document at the end")
    t.set_defaults(func=cmd_tag)
    rp = sub.add_parser("repair", help="fix a tagged PDF's PDF/UA failures, keeping its tags")
    rp.add_argument("pdf")
    rp.add_argument("out")
    rp.add_argument("--lang", default="auto", help="used only when the file has no language (default: detected)")
    rp.add_argument("--no-vlm", action="store_true", help="no model calls: untitled figures get a placeholder")
    rp.add_argument("--json", action="store_true")
    rp.set_defaults(func=cmd_repair)
    rv = sub.add_parser("review", help="compare finished PDFs with their pages and list possible problems for a person")
    rv.add_argument("pdfs", nargs="+", help="tagged PDF files, or folders of them")
    rv.add_argument("--out", help="folder for the reports (default: beside each PDF)")
    rv.set_defaults(func=cmd_review)

    od = sub.add_parser("outdated", help="list files an older version made that this one would do better")
    od.add_argument("--redo", action="store_true", help="do them again from their originals")
    od.add_argument("--lang", default="auto")
    od.set_defaults(func=cmd_outdated)

    sc = sub.add_parser("scan", help="remediate every PDF under a folder in place, keeping backups")
    sc.add_argument("folder")
    sc.add_argument("--backup", required=True, help="where originals are copied (same relative paths)")
    sc.add_argument("--dry-run", action="store_true", help="list what would be done, change nothing")
    sc.add_argument("--min-tagged", type=float, default=0.9,
                    help="replace a file only if at least this share of its text was tagged (default 0.9)")
    tags = sc.add_mutually_exclusive_group()
    tags.add_argument("--retag-tagged", action="store_true",
                      help="tag every file that already has tags afresh (default: only where repairing its own tags is not enough)")
    tags.add_argument("--keep-tags", action="store_true", help="never replace the tags a file came with, only repair them")
    sc.add_argument("--recheck", action=argparse.BooleanOptionalAction, default=True,
                    help="after an update, look once at the files an earlier version finished, without the model, and "
                    "do again those with words nobody reads or read out of order (on unless --no-recheck)")
    sc.add_argument("--server", help="a running `pdfua serve` (e.g. http://host:8765): files are tagged there "
                    "and show up on its page; backups and swaps happen here")
    sc.add_argument("--lang", default="auto")
    sc.add_argument("--jobs", type=int, default=0, help="documents at once")
    sc.set_defaults(func=cmd_scan)
    rs = sub.add_parser("restore", help="put back the originals that `scan` replaced")
    rs.add_argument("folder")
    rs.add_argument("--backup", required=True)
    rs.add_argument("--dry-run", action="store_true")
    rs.set_defaults(func=cmd_restore)
    v = sub.add_parser("serve", help="open a local web page to tag PDFs and watch their progress")
    v.add_argument("--out", default="pdfua-output", help="where tagged files go (default ./pdfua-output)")
    v.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1, this machine only)")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--lang", default="auto")
    v.add_argument("--jobs", type=int, default=0, help="documents at once")
    v.add_argument("--no-browser", action="store_true", help="don't open a browser")
    v.set_defaults(func=cmd_serve)
    r = sub.add_parser("readback", help="print a tagged PDF's structure and text, in reading order")
    r.add_argument("pdf")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_readback)
    h = sub.add_parser("listen", help="write out what a screen reader says for a tagged PDF, and list what would sound wrong")
    h.add_argument("pdf")
    h.add_argument("--points", action="store_true", help="only what would sound wrong")
    h.add_argument("--against", metavar="FILE", help="a saved reading that a person has checked: show what has changed")
    h.add_argument("--json", action="store_true")
    h.set_defaults(func=cmd_listen)
    a = ap.parse_args(argv)
    from .run_vlm import NotConfigured
    try:
        a.func(a)
    except NotConfigured as e:
        sys.exit(f"pdfua: {e}")


if __name__ == "__main__":
    main()
