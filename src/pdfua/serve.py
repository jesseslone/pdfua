"""A local web page for pdfua: drop PDFs in, watch each page being read, download the tagged
files and preview what a screen reader will get. Standard library only; listens on this
machine (127.0.0.1) unless told otherwise."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

MAX_UPLOAD = 200 * 1024 * 1024


class Jobs:
    def __init__(self, out: Path, lang: str, workers: int):
        self.out, self.lang = out, lang
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}
        self.order: list[str] = []
        from . import run_vlm
        run_vlm.set_concurrency(workers)
        # documents start freely; the model-call limit (changeable on the page) does the throttling,
        # and a document's pages are read in order, so more documents than calls keeps the model busy
        self.pool = ThreadPoolExecutor(64)

    def add(self, name: str, data: bytes) -> str:
        from . import worklog
        from .jobs import process

        jid = uuid.uuid4().hex[:10]
        folder = self.out / jid
        (folder / "in").mkdir(parents=True)
        src = folder / "in" / name
        src.write_bytes(data)
        with self.lock:
            self.items[jid] = {"id": jid, "name": name, "stage": "queued", "pages": 0, "pages_done": 0,
                               "secs": 0.0, "queued_at": time.time(), "page_status": []}
            self.order.append(jid)

        def update(st):
            with self.lock:
                self.items[jid].update(st)

        def work():
            st = process(src, folder, self.lang, True, update)
            if st["stage"] == "done":
                worklog.add("serve", src, st["dest"], st)

        self.pool.submit(work)
        return jid

    def snapshot(self):
        from .jobs import coverage
        with self.lock:
            out = []
            for j in self.order:
                it = dict(self.items[j])
                if it.get("started") and it["stage"] not in ("done", "failed"):
                    it["secs"] = time.time() - it["started"]  # live, not just at page boundaries
                st = it.get("stats") or {}
                it["coverage"] = coverage(st)
                it["overlaid"] = len(st.get("pages_overlaid") or [])
                it["scanned"] = len(st.get("scan_pages_given_text") or [])
                ps = it.get("page_secs") or []
                left = it["pages"] - it["pages_done"]
                it["eta"] = sum(ps) / len(ps) * left if ps and it["stage"] == "reading" else None
                it.pop("stats", None)
                it.pop("page_secs", None)
                it.pop("dest", None)
                it.pop("started", None)
                out.append(it)
            return out

    def dest(self, jid):
        with self.lock:
            it = self.items.get(jid)
            return Path(it["dest"]) if it and it.get("dest") else None


def _safe_name(name: str) -> str:
    name = Path(unquote(name)).name
    name = re.sub(r"[^\w.\- ()]", "_", name).strip() or "document.pdf"
    return name if name.lower().endswith(".pdf") else name + ".pdf"


LOOPBACK = {"127.0.0.1", "localhost", "[::1]"}


def make_handler(jobs: Jobs, local_only=True):
    page = resources.files("pdfua").joinpath("web/index.html").read_bytes()

    class H(BaseHTTPRequestHandler):
        server_version = "pdfua"

        def log_message(self, *a):  # quiet
            pass

        def _send(self, code, body: bytes, ctype="application/json", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, default=str).encode())

        def _refused(self):
            """Other web sites open in the same browser must not reach this page: on the loopback
            address only loopback names are answered (DNS rebinding), and a request that names
            another origin is refused (cross-site posts)."""
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
            if (local_only and name.lower() not in LOOPBACK) or (origin and urlparse(origin).netloc != host):
                self.close_connection = True
                self._json({"error": "refused: request from another site"}, 403)
                return True
            return False

        def do_GET(self):
            if self._refused():
                return
            u = urlparse(self.path)
            parts = [p for p in u.path.split("/") if p]
            if not parts:
                return self._send(200, page, "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"})
            if parts == ["api", "jobs"]:
                return self._json(jobs.snapshot())
            if parts == ["api", "settings"]:
                from .run_vlm import GATE
                return self._json({"concurrency": GATE.limit, "busy": GATE.busy, "waiting": GATE.waiting})
            if len(parts) == 3 and parts[:2] == ["api", "job"]:
                it = next((j for j in jobs.snapshot() if j["id"] == parts[2]), None)
                return self._json(it or {"error": "no such job"}, 200 if it else 404)
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "readback":
                d = jobs.dest(parts[2])
                if not d or not d.exists():
                    return self._json({"error": "not ready"}, 404)
                from . import readback
                return self._json(readback.walk(str(d)))
            if len(parts) == 2 and parts[0] == "download":
                d = jobs.dest(parts[1])
                if not d or not d.exists():
                    return self._json({"error": "not ready"}, 404)
                return self._send(200, d.read_bytes(), "application/pdf",
                                  {"Content-Disposition": "attachment; filename=\"tagged.pdf\"; "
                                   f"filename*=UTF-8''{quote(d.stem + '-tagged.pdf', safe='')}"})
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            if self._refused():
                return
            u = urlparse(self.path)
            if u.path == "/api/settings":
                q = parse_qs(u.query)
                try:
                    n = int(q.get("concurrency", ["0"])[0])
                except ValueError:
                    n = 0
                if not 1 <= n <= 64:
                    return self._json({"error": "concurrency must be 1-64"}, 400)
                from .run_vlm import set_concurrency, GATE
                set_concurrency(n)
                return self._json({"concurrency": GATE.limit})
            if u.path != "/api/upload":
                return self._json({"error": "not found"}, 404)
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_UPLOAD:
                return self._json({"error": "file is empty or larger than 200 MB"}, 413)
            data = self.rfile.read(n)
            if not data.startswith(b"%PDF"):
                return self._json({"error": "that file is not a PDF"}, 415)
            name = _safe_name(parse_qs(u.query).get("name", ["document.pdf"])[0])
            self._json({"id": jobs.add(name, data)}, 201)

    return H


def serve(host: str, port: int, out: Path, lang: str, workers: int, open_browser=True):
    out.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer((host, port), make_handler(Jobs(out, lang, workers), host in ("127.0.0.1", "localhost", "::1")))
    url = f"http://{'127.0.0.1' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/"
    print(f"pdfua is running at {url}  (Ctrl+C to stop; files go to {out})", flush=True)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: there is no login. Anyone who can reach this address can upload files and read "
              "and download every document processed here.", flush=True)
    if open_browser:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
