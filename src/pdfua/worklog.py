"""The work log: one line per remediated file, kept on this computer.

It answers "which files did we fix, when, with which version, and what was left to do?", so files
made by an older version can be found and done again. The finished PDF itself carries no mark of
pdfua. The log names your files and their open problems, so keep it out of any public folder.

Where: PDFUA_LOG_DIR, else ~/.pdfua. File: log.jsonl, readable only by you.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

_LOCK = threading.Lock()


def path() -> Path:
    return Path(os.environ.get("PDFUA_LOG_DIR") or "~/.pdfua").expanduser() / "log.jsonl"


def made_by(model: bool = True) -> dict:
    """The version that did the work, and the model that read the pages."""
    from . import run_vlm
    return {"pdfua": __version__, "model": (run_vlm.MODEL or os.environ.get("PDFUA_VLM_MODEL") or None) if model else None}


def _sha(p) -> str | None:
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


def add(command: str, source, output, st: dict, source_sha256: str | None = None, **more) -> None:
    """Record one finished file. A log that cannot be written is reported, never fatal."""
    stats = st.get("stats") or {}
    left_out = ("text_tagged", "text_orphan", "tagged", "orphan")
    rec = {"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "command": command,
           **(st.get("made_by") or {"pdfua": None, "model": None}),
           "file": str(Path(source).resolve()), "source_sha256": source_sha256 or _sha(source),
           "output": str(Path(output).resolve()), "output_sha256": _sha(output),
           "pages": st.get("pages") or None, "verapdf": st.get("verapdf"), "failed_rules": st.get("rules") or [],
           "did": {k: v for k, v in stats.items() if isinstance(v, (int, float)) and v and k not in left_out},
           "open": [*(st.get("problems") or []), *(st.get("notes") or [])], **more}
    p = path()
    try:
        with _LOCK:
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"warning: {Path(output).name} is done but could not be added to the work log {p}: {e}", file=sys.stderr)
