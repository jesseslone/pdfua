"""Send every page of INPUT/<folder>/*.pdf to the VLM; saves each page's answer as it lands.

  python -m pdfua.run_vlm INPUT VARIANT FOLDER [FOLDER...] --out RUNS [--jobs 6]   (batch form; pdfua tag is simpler)
  -> RUNS/VARIANT/FOLDER/<stem>_p<N>.json, read by tag.py
Variants: v0 (baseline), v1 (tuned schema), v2 (v1 + previous page), v3 (v2 + text layer),
          v4 (v2 + doc_title field + post.py clean-up), v5 (v4 + text layer),
          v6 (v4 + running outline of headings and open list path from all prior pages)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path


from . import pdfpage
from . import prompts


def _load_dotenv(path=Path.cwd() / ".env"):
    """Fill os.environ from ./.env (existing env vars win). No dependency."""
    if path.exists():
        for ln in path.read_text().splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()
# Any OpenAI-compatible endpoint. PDFUA_VLM_BASE_URL is the .../v1 root (as in .env.example).
_BASE = os.environ.get("PDFUA_VLM_BASE_URL", "").rstrip("/")
URL = _BASE + "/chat/completions"
MODEL = os.environ.get("PDFUA_VLM_MODEL", "")
KEY = os.environ.get("PDFUA_VLM_API_KEY") or None
HDRS = {"Content-Type": "application/json", **({"Authorization": f"Bearer {KEY}"} if KEY else {})}


def sampling() -> dict:
    """Sampling params from env; only those set are sent, so a server's tuned defaults stand
    unless overridden (some tuned model aliases do worse with an explicit temperature).
    PDFUA_VLM_EXTRA_BODY takes a JSON object merged into the request (top_k, seed, ...)."""
    out = {}
    for k, cast in (("TEMPERATURE", float), ("TOP_P", float), ("SEED", int)):
        v = os.environ.get(f"PDFUA_VLM_{k}", "").strip()
        if v:
            out[k.lower()] = cast(v)
    extra = os.environ.get("PDFUA_VLM_EXTRA_BODY", "").strip()
    if extra:
        out.update(json.loads(extra))
    return out


def img(page, dpi=150):
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," +
            base64.b64encode(page.png(dpi=dpi)).decode()}}


def parse(c: str, salvage: bool = True):
    s = (c or "").strip()
    for a, b in (("{", "}"), ("[", "]")):
        try:
            o = json.loads(s[s.find(a): s.rfind(b) + 1])
            o = o["elements"] if isinstance(o, dict) else o
            if isinstance(o, list) and all(isinstance(e, dict) for e in o):
                return o
        except Exception:
            pass
    if not salvage:
        return None
    from .post import salvage as _salvage
    return _salvage(s)[1]


TIMEOUT = float(os.environ.get("PDFUA_VLM_TIMEOUT") or 600)  # seconds, whole request
RETRIES = int(os.environ.get("PDFUA_VLM_RETRIES") or 3)
_POOL = ThreadPoolExecutor(32)


def _post(body):
    req = urllib.request.Request(URL, json.dumps(body).encode(), HDRS)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.load(resp)


class _Gate:
    """A limit on model calls in flight across the whole process, changeable while running."""

    def __init__(self, n):
        import threading
        self.cv = threading.Condition()
        self.limit, self.busy, self.waiting = max(1, n), 0, 0

    def set(self, n):
        with self.cv:
            self.limit = max(1, int(n))
            self.cv.notify_all()

    def __enter__(self):
        with self.cv:
            self.waiting += 1
            while self.busy >= self.limit:
                self.cv.wait()
            self.waiting -= 1
            self.busy += 1

    def __exit__(self, *a):
        with self.cv:
            self.busy -= 1
            self.cv.notify_all()


GATE = _Gate(int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2))


def set_concurrency(n):
    """Parallel model calls allowed (PDFUA_VLM_CONCURRENCY at start)."""
    GATE.set(n)


def call(content, max_tokens=16000):
    with GATE:
        return _call(content, max_tokens)


class NotConfigured(RuntimeError):
    pass


def _call(content, max_tokens=16000):
    if not _BASE or not MODEL:
        raise NotConfigured("Set PDFUA_VLM_BASE_URL (an OpenAI-compatible .../v1 root) and PDFUA_VLM_MODEL, in the env or .env")
    body = {"model": MODEL, "max_tokens": int(os.environ.get("PDFUA_VLM_MAX_TOKENS") or max_tokens),
            "messages": [{"role": "user", "content": content}], **sampling()}
    for attempt in range(RETRIES + 1):
        try:
            # a hard wall-clock limit: a socket timeout alone does not stop a stalled stream
            r = _POOL.submit(_post, body).result(timeout=TIMEOUT)
            return r["choices"][0]["message"]["content"], r.get("usage")
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429 or attempt == RETRIES:
                raise
        except (urllib.error.URLError, TimeoutError, OSError, FuturesTimeout):
            if attempt == RETRIES:
                raise
        time.sleep(min(60, 5 * 3 ** attempt))  # 5 s, 15 s, 45 s


def update_outline(outline, els):
    """Carry headings and the open list path forward across pages."""
    for e in els or []:
        if not isinstance(e, dict):
            continue
        role = str(e.get("role", ""))
        if role in ("H1", "H2", "H3", "H4"):
            outline["headings"].append(f"{role}: {str(e.get('text', ''))[:80]}")
            outline["path"] = []
        elif role == "LI":
            try:
                lv = int(e.get("level") or 1)
            except (TypeError, ValueError):
                lv = 1
            outline["path"] = outline["path"][: lv - 1] + [f"{e.get('label', '?')} (level {lv})"]
    outline["headings"] = outline["headings"][-25:]


def short_tail(els, n=3):
    """The previous page's last elements, kept small: no boxes, text cut, a table's last two rows."""
    out = []
    for e in (els or [])[-n:]:
        if not isinstance(e, dict):
            continue
        e = {k: v for k, v in e.items() if k != "bbox"}
        if isinstance(e.get("text"), str) and len(e["text"]) > 200:
            e["text"] = "..." + e["text"][-200:]
        if isinstance(e.get("rows"), list) and len(e["rows"]) > 3:
            e["rows"] = e["rows"][:1] + [["..."]] + e["rows"][-2:]
        out.append(e)
    return json.dumps(out, ensure_ascii=False)


def file_id(pdf: Path) -> str:
    return hashlib.sha256(Path(pdf).read_bytes()).hexdigest()[:16]


def run_doc(pdf: Path, variant: str, outdir: Path, progress=None):
    """progress(page_index, page_count, status), status one of "cached", "reading", "done", "error".
    Returns {"errors": {page: why}, "partial": [pages]} (pages count from 1): a page in "errors" has
    no reading, one in "partial" had a cut-off reply of which only the complete elements were kept.
    A saved reading is used again only for the same file: each one names its source by hash."""
    with pdfpage.open_pdf(pdf) as d:
        return _run_doc(d, pdf, variant, outdir, progress)


def _run_doc(d, pdf, variant, outdir, progress):
    src_id = file_id(pdf)
    errors, partial, failed_in_a_row = {}, [], 0
    say = progress or (lambda *a: None)
    prev_tail, prev_els = None, None
    outline = {"headings": [], "path": []}
    for i, page in enumerate(d):
        out = outdir / f"{pdf.stem}_p{i + 1}.json"
        # tiebreaker sampling: run only listed pages, taking prior-page context from a base run
        only, base = os.environ.get("VLM_ONLY"), os.environ.get("VLM_BASE")
        src = out
        if only and out.stem not in set(open(only).read().split()):
            src = Path(base) / out.name if base else out
        prev = None
        if src.exists():
            try:
                prev = json.loads(src.read_text())
            except ValueError:  # a reading cut short by a crash
                prev = None
            if src == out and (not isinstance(prev, dict) or prev.get("source") != src_id):
                prev = None  # another file's reading under the same name
        if prev is not None:
            if parse(prev["content"], salvage=False) is None:
                partial.append(i + 1)
            els = parse(prev["content"]) or []
            prev_tail = json.dumps(els[-4:], ensure_ascii=False)
            prev_els = els
            update_outline(outline, els)
            say(i, len(d), "cached")
            continue
        if only and out.stem not in set(open(only).read().split()):
            continue
        if variant == "v0":
            content = [img(page), {"type": "text", "text": prompts.V0}]
        else:
            text = prompts.V7 if variant == "v7" else prompts.V1
            content = []
            if variant in ("v4", "v5", "v6", "v7"):
                text += prompts.TITLE_FIELD
            if variant == "v6" and i > 0:
                text += prompts.OUTLINE.format(headings="\n".join(outline["headings"]) or "(none)",
                                               listpath=" > ".join(outline["path"]) or "(none)")
            if variant in ("v2", "v3", "v4", "v5", "v6", "v7") and i > 0:
                content.append(img(d[i - 1], dpi=100))
                text += prompts.CONTEXT.format(tail=(short_tail(prev_els) if variant == "v7" else prev_tail) or "[]")
            if variant in ("v3", "v5"):
                text += prompts.TEXTLAYER.format(text=page.text().strip() or "(empty)")
            content += [img(page), {"type": "text", "text": text}]
        if failed_in_a_row >= 2:  # the endpoint is down: don't wait out the retries on every page
            errors[i + 1] = "not tried after two failed pages"
            say(i, len(d), "error")
            continue
        out.unlink(missing_ok=True)
        t = time.time()
        say(i, len(d), "reading")
        try:
            c, usage = call(content)
            if parse(c, salvage=False) is None:  # runaway or cut-off reply: one fresh try
                c2, usage2 = call(content)
                # keep the whole reply, else whichever salvages more elements
                if parse(c2, salvage=False) is not None or len(parse(c2) or []) > len(parse(c) or []):
                    c, usage = c2, usage2
                if parse(c, salvage=False) is None:
                    if not parse(c):
                        raise ValueError("the model's reply was not usable")
                    partial.append(i + 1)
        except NotConfigured:
            raise
        except Exception as e:  # keep going; a rerun fills the gap
            if progress is None:
                print(out, "ERROR", e, flush=True)
            errors[i + 1] = f"{type(e).__name__}: {e}"
            failed_in_a_row += 1
            say(i, len(d), "error")
            prev_tail, prev_els = None, None
            continue
        failed_in_a_row = 0
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps({"source": src_id, "secs": round(time.time() - t, 1), "usage": usage, "content": c}))
        tmp.replace(out)
        els = parse(c) or []
        prev_tail = json.dumps(els[-4:], ensure_ascii=False)
        prev_els = els
        update_outline(outline, els)
        if progress is None:
            print(out, round(time.time() - t, 1), flush=True)
        say(i, len(d), "done")
    return {"errors": errors, "partial": partial}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus")
    ap.add_argument("variant")
    ap.add_argument("conds", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("PDFUA_VLM_CONCURRENCY") or 2), help="parallel VLM requests (env PDFUA_VLM_CONCURRENCY, default 2)")
    a = ap.parse_args()
    for cond in a.conds:
        outdir = Path(a.out) / a.variant / cond
        outdir.mkdir(parents=True, exist_ok=True)
        pdfs = sorted((Path(a.corpus) / cond).glob("*.pdf"))
        with ThreadPoolExecutor(a.jobs) as ex:
            list(ex.map(lambda p: run_doc(p, a.variant, outdir), pdfs))
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
