"""Remediate a folder tree in place, with backups.

    pdfua scan DIR --backup BACKUP_DIR [--dry-run]
    pdfua restore DIR --backup BACKUP_DIR [--dry-run]

Every PDF under DIR is checked. A file that already passes PDF/UA is left alone. The rest are
tagged; a tagged file replaces the original only if it passes veraPDF and enough of its text was
tagged. The original is first copied to BACKUP_DIR under the same relative path (an existing
backup is never overwritten), then the new file is swapped in with one atomic rename, so an
interrupted run never leaves a half-written PDF.

Progress is kept in BACKUP_DIR/.pdfua-scan.json (one entry per file, with its fingerprint), so a
second run skips files already done and resumes after a crash (after an update it first looks at them
once more for words nobody reads); a file edited since it was remediated
is picked up again. Nothing but the PDFs themselves changes in DIR, which may be a public web folder.
Each run writes a report (JSON) to BACKUP_DIR. `restore` puts the originals back.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, everyword, worklog

MANIFEST = ".pdfua-scan.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_manifest(root: Path, backup: Path) -> dict:
    """The record of what was done to the files of root. It lives with the backups."""
    p = backup / MANIFEST
    if not p.exists():
        return {"version": 1, "root": str(root), "files": {}}
    with open(p) as f:
        man = json.load(f)
    was = Path(man.get("root") or root)
    if was != root and was.is_dir():  # a folder that moved, or is mounted elsewhere, is fine
        raise SystemExit(f"{backup} already holds the backups of {was}; give {root} a backup folder of its own")
    man["root"] = str(root)
    return man


def save_manifest(backup: Path, man: dict) -> None:
    backup.mkdir(parents=True, exist_ok=True)
    p = backup / MANIFEST
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(man, f, indent=1)
    tmp.replace(p)


def find_pdfs(root: Path, backup: Path):
    backup = backup.resolve()
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() != ".pdf":
            continue
        rp = p.resolve()
        if backup == rp.parent or backup in rp.parents:  # never remediate the backups
            continue
        if any(part.startswith(".") for part in p.relative_to(root).parts):
            continue
        yield p


def backup_and_swap(root: Path, backup: Path, rel: str, new_pdf: Path, ours: str | None = None) -> None:
    """Copy the original to backup/rel, then replace it. A backup of an earlier version of the file is
    kept under another name. ours: the hash of the file this tool put there itself, which is no original."""
    data = new_pdf.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise ValueError("remediated file is not a PDF")
    original = root / rel
    dest = backup / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and (now := _sha256(original)) != ours and now != (old := _sha256(dest)):
        dest.replace(dest.with_name(f"{dest.stem}.{old[:12]}{dest.suffix}"))
    if not dest.exists():
        shutil.copy2(original, dest)
    fd, tmp = tempfile.mkstemp(dir=original.parent, suffix=".pdfua.tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        shutil.copymode(original, tmp)
        Path(tmp).replace(original)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def tag_state(path: Path):
    """("accessible", None) when tagged and passing veraPDF PDF/UA-1; ("tagged", [failed rules])
    when it has tags of its own but fails; ("untagged", None) otherwise."""
    import pikepdf
    from .jobs import verapdf
    try:
        with pikepdf.open(path) as pdf:
            if "/StructTreeRoot" not in pdf.Root:
                return "untagged", None
    except Exception:
        return "untagged", None
    v = verapdf(path)
    if v and v[0] == "PASS":
        return "accessible", None
    return "tagged", (v[1] if v else [])


def remote_process(path: Path, rel: str, server: str, out: Path, on_update=None, poll=2.0):
    """Tag one file on a running `pdfua serve`: upload it, follow its job (it shows on the server's
    page), download the result. Returns the same kind of state dict as jobs.process."""
    import urllib.parse
    import urllib.request
    base = server.rstrip("/")
    req = urllib.request.Request(f"{base}/api/upload?name={urllib.parse.quote(rel)}", data=path.read_bytes(),
                                 method="POST", headers={"Content-Type": "application/pdf"})
    with urllib.request.urlopen(req, timeout=120) as r:
        jid = json.load(r)["id"]
    st = {"name": path.name}
    while True:
        with urllib.request.urlopen(f"{base}/api/job/{jid}", timeout=60) as r:
            j = json.load(r)
        st.update(j)
        st["name"] = path.name
        st["stats"] = {} if j.get("coverage") is None else \
            {"text_tagged": round(j["coverage"] * 10000), "text_orphan": 10000 - round(j["coverage"] * 10000)}
        if on_update:
            on_update(dict(st))
        if j["stage"] in ("done", "failed"):
            break
        time.sleep(poll)
    if st["stage"] == "done":
        dest = out / path.name
        with urllib.request.urlopen(f"{base}/download/{jid}", timeout=300) as r:
            dest.write_bytes(r.read())
        st["dest"] = str(dest)
    return st


def _repair_one(p, out, lang, progress=None):
    """Repair an already-tagged file; the state dict has the same shape as jobs.process."""
    import os
    from .jobs import verapdf
    from .repair import repair
    t0 = time.time()
    st = {"name": p.name, "stage": "repairing", "secs": 0}
    if progress:
        progress(dict(st))
    dest = out / p.name
    try:
        r = repair(p, dest, lang, vlm=bool(os.environ.get("PDFUA_VLM_BASE_URL")))
    except Exception as e:  # noqa: BLE001 - reported per file
        return {**st, "stage": "failed", "error": f"repair: {e}"}
    if r.get("retag_advised"):
        return {**st, "stage": "failed", **r}
    v = verapdf(dest)
    tagged = r.get("text_in_tags", 1.0)
    st.update(made_by=worklog.made_by(bool(r.get("figure_alt_by_model"))),
              stage="done", dest=str(dest), verapdf=v[0] if v else None, rules=v[1] if v else [],
              secs=time.time() - t0,
              stats={**r, "text_tagged": round(tagged * 10000), "text_orphan": 10000 - round(tagged * 10000)})
    if progress:
        progress(dict(st))
    return st


def run_scan(root, backup, dry_run=False, min_tagged=0.9, lang="auto", jobs=2, progress=None,
             retag_tagged=False, server=None, recheck=True, keep_tags=False):
    from .jobs import LOSS, coverage, explain, process, protection, too_many

    root, backup = Path(root).resolve(), Path(backup).resolve()
    if backup == root:
        raise SystemExit("the backup folder must not be the folder being scanned")
    if not root.is_dir():
        raise SystemExit(f"not a folder: {root}")
    if shutil.which("verapdf") is None and not dry_run and not server:
        raise SystemExit("veraPDF is not installed: files are only replaced after they pass it. "
                         "Install veraPDF (see README) or use --dry-run.")
    man = load_manifest(root, backup)
    work = backup / ".pdfua-work"
    report = {"started": _now(), "root": str(root), "backup": str(backup), "dry_run": dry_run, "files": [],
              "pdfua": __version__, "warnings": []}
    if root in backup.parents:
        report["warnings"].append("the backup folder is inside the scanned folder. If that folder is public (a website), "
                                  "so are the originals and the record of what was fixed; choose a private folder")
    lock = __import__("threading").Lock()

    def look_again(p, rel, h, ent):
        """A file an earlier version finished: done again from its original when words in it are not read."""
        def seen(why):
            if not dry_run:
                with lock:
                    ent["rechecked"] = __version__
                    save_manifest(backup, man)
            return {"file": rel, "action": "skipped", "why": why}
        try:
            why = everyword.faults(p)
        except Exception as e:  # noqa: BLE001 - reported, the file stays as it is
            return {"file": rel, "action": "skipped", "why": f"could not be rechecked: {type(e).__name__}: {e}"}
        if not why:
            return seen("already remediated; every printed word is read")
        original = backup / rel
        if not original.exists() or _sha256(original) != ent.get("original_sha256"):
            return {"file": rel, "action": "skipped", "why": f"{why}. Its original is gone from the backup or has changed"}
        if tag_state(original)[0] == "tagged" and not retag_tagged:
            if keep_tags:
                return seen(f"{why}. It kept the tags it came with, as --keep-tags asks")
            if not too_many([(n, t) for n, _, t in everyword.lost(p)]):
                return seen(f"{why}. Too little to give up the tags it came with; --retag-tagged tags it afresh")
        if dry_run:
            return {"file": rel, "action": "would redo", "why": why}
        return p, rel, h, "redo", why

    def check(p):
        """What to do with a file: (path, name, hash, "tag" or "repair", failed rules; or "redo", why), or a report line."""
        rel = str(p.relative_to(root))
        try:
            h = _sha256(p)
        except OSError as e:
            return {"file": rel, "action": "failed", "why": f"could not be read: {e}"}
        ent = man["files"].get(rel)
        if ent and ent.get("sha256") == h and ent.get("state") in ("remediated", "accessible"):
            if recheck and ent["state"] == "remediated" and __version__ not in (ent.get("pdfua"), ent.get("rechecked")):
                return look_again(p, rel, h, ent)
            return {"file": rel, "action": "skipped", "why": f"already {ent['state']}"}
        state, rules = tag_state(p)
        if state == "accessible":
            with lock:
                man["files"][rel] = {"sha256": h, "state": "accessible", "checked": _now()}
                if not dry_run:
                    save_manifest(backup, man)
            return {"file": rel, "action": "skipped", "why": "already passes PDF/UA"}
        try:
            lost = protection(p)
        except Exception:  # unreadable: reported when it is tagged
            lost = []
        if lost:
            return {"file": rel, "action": "kept original",
                    "why": "; ".join(LOSS[k] for k in lost) + ". Use `pdfua tag` to make a separate copy"}
        # someone tagged it: their tags are kept and only the failing rules are fixed (repair), unless
        # that is not enough for a good file (see not_enough) or --retag-tagged asks for a fresh tagging
        return p, rel, h, "repair" if state == "tagged" and not retag_tagged else "tag", rules

    pdfs = list(find_pdfs(root, backup))  # listed first: files are replaced while the scan runs
    if dry_run:
        with ThreadPoolExecutor(max(1, jobs)) as ex:
            for got in ex.map(check, pdfs):
                if isinstance(got, tuple):
                    _, rel, _, mode, rules = got
                    got = {"file": rel, "action": "would repair" if mode == "repair" else "would tag",
                           **({"why": "tagged, fails " + ", ".join(rules[:6])} if rules else {})}
                report["files"].append(got)
        return _finish(report, backup, dry_run)
    save_manifest(backup, man)

    def tag_it(src, rel, out):
        if not server:
            return process(src, out, lang, True, progress)
        try:
            return remote_process(src, rel, server, out, progress)
        except Exception as e:  # noqa: BLE001 - reported per file
            return {"stage": "failed", "error": f"server: {e}"}

    def verdict(st):
        """What keeps a result from replacing the file: (action, why), or None."""
        if st.get("retag_advised"):
            return "kept original", f"{st.get('error')}: too little to repair, and --keep-tags asks for no other tags"
        if st["stage"] != "done":
            return "failed", st.get("error") or "tagging failed"
        fs, cov = st.get("stats") or {}, coverage(st.get("stats") or {})
        if st.get("verapdf") != "PASS":  # a repair lists the fonts itself, a tagging among its fonts
            missing = fs.get("fonts_not_embedded") or (fs.get("fonts") or {}).get("not_embedded") or ()
            return "kept original", "tagged file did not pass " + explain(st.get("rules") or [], missing)
        if cov is None:
            return "kept original", "no text was found to tag"
        if cov < min_tagged:
            return "kept original", f"only {cov:.0%} of the text could be tagged (minimum {min_tagged:.0%})"
        if blocking := [w for w in st.get("problems") or [] if not w.startswith("only ")]:
            return "kept original", "; ".join(blocking)
        if n := fs.get("figure_alt_placeholder"):
            return "kept original", f"{n} image(s) could not be described"
        return None

    def not_enough(st):
        """Why the tags a file came with do not make a good file, repaired; empty when they do."""
        if (bad := verdict(st)) is not None:
            rules = st.get("rules") or []
            if rules and all(r.startswith("7.21.") for r in rules):
                return ""  # fonts: other tags do not help
            return bad[1]
        if too_many(gone := [(n, t) for n, _, t in everyword.lost(st["dest"])]):
            return "printed but not read: " + "; ".join(f'page {n + 1} "{t[:60]}"' for n, t in gone[:3])
        return "; ".join((st.get("stats") or {}).get("tag_warnings") or [])

    def afresh(p, rel, out, old, why):
        """A file whose own tags are not enough, tagged anew: the new result where it is a good one, else the old."""
        from .repair import quality
        (out / "new").mkdir(exist_ok=True)
        new = tag_it(p, rel, out / "new")
        bad = verdict(new)
        if bad is None and not ((old.get("stats") or {}).get("tag_warnings") and quality(new["dest"])):
            return new, True
        if verdict(old) is None:
            old["notes"] = [*(old.get("notes") or []), f"it kept the tags it came with, though: {why}. New tags were no better: "
                            + (bad[1] if bad else "no usable headings either")]
            return old, False
        return new, True

    def one(p):
        # checked here, not all beforehand: the model starts on the first file while others are checked
        item = check(p)
        if isinstance(item, dict):
            with lock:
                report["files"].append(item)
            return item
        p, rel, h, mode, why = item
        src = backup / rel if mode == "redo" else p
        first = man["files"][rel].get("original_sha256") if mode == "redo" else h  # of the file as it came
        out = work / hashlib.sha1(rel.encode()).hexdigest()[:12]
        was = man["files"].get(rel) or {}
        if was.get("state") == "kept" and was.get("pdfua") == __version__:
            shutil.rmtree(out, ignore_errors=True)  # the same version would do the same: read it afresh
        out.mkdir(parents=True, exist_ok=True)
        was_poor = None
        if mode == "repair":
            st = _repair_one(p, out, lang, progress)
            poor = not_enough(st)
            if keep_tags and poor and verdict(st) is None:
                st["notes"] = [*(st.get("notes") or []), f"it kept the tags it came with, as --keep-tags asks: {poor}"]
            elif poor and not keep_tags:
                st, new = afresh(p, rel, out, st, poor)
                if new:
                    mode, was_poor = "tag", poor
        else:
            st = tag_it(src, rel, out)
        rec = {"file": rel, "pages": st.get("pages"), "secs": round(st.get("secs") or 0, 1)}
        cov = coverage(st.get("stats") or {})
        rec["tagged"] = round(cov, 3) if cov is not None else None
        if was_poor:
            rec["was"] = f"its own tags were not enough: {was_poor}"
        if (bad := verdict(st)) is not None:
            rec.update(action=bad[0], why=bad[1])
        elif _sha256(p) != h:
            rec.update(action="kept original", why="the file changed while it was being remediated")
        else:
            try:
                before = man["files"].get(rel) or {}
                backup_and_swap(root, backup, rel, Path(st["dest"]),
                                before.get("sha256") if before.get("state") == "remediated" else None)
                rec.update(action="repaired" if mode == "repair" else "replaced", backup=str(backup / rel))
                if mode == "repair":
                    rec["fixes"] = {k: v for k, v in (st.get("stats") or {}).items()
                                    if isinstance(v, int) and v and k not in ("text_tagged", "text_orphan")}
            except Exception as e:  # noqa: BLE001 - reported, the original is untouched
                rec.update(action="failed", why=f"swap failed: {e}")
        if st.get("notes"):
            rec["notes"] = st["notes"]
        if mode == "redo":
            rec["was"] = why
            if rec["action"] != "replaced":
                rec["why"] = f"{why}. Doing it again did not give a better file: {rec['why']}"
        with lock:
            if rec["action"] in ("replaced", "repaired"):
                man["files"][rel] = {"sha256": _sha256(root / rel), "original_sha256": first,
                                     "state": "remediated", "remediated": _now(), **(st.get("made_by") or {})}
                worklog.add("scan", p, p, st, source_sha256=first, backup=str(backup / rel))
            elif mode == "redo":  # the finished file stays; a try that did not end is made again next time
                if rec["action"] != "failed":
                    man["files"][rel]["rechecked"] = __version__
                rec["action"] = "kept as it was"
            else:
                man["files"][rel] = {"sha256": h, "state": "failed" if rec["action"] == "failed" else "kept",
                                     "why": rec.get("why"), "checked": _now(), "pdfua": __version__}
            save_manifest(backup, man)
            report["files"].append(rec)
        # a file that failed or was kept has its page readings kept too, for the next run
        if rec["action"] in ("replaced", "repaired"):
            shutil.rmtree(out, ignore_errors=True)
        return rec

    with ThreadPoolExecutor(max(1, jobs)) as ex:
        list(ex.map(one, pdfs))
    if work.is_dir() and not any(work.iterdir()):
        work.rmdir()
    return _finish(report, backup, dry_run)


def _finish(report, backup, dry_run):
    report["finished"] = _now()
    counts = {}
    for f in report["files"]:
        counts[f["action"]] = counts.get(f["action"], 0) + 1
    report["summary"] = counts
    if not dry_run:
        backup.mkdir(parents=True, exist_ok=True)
        path = backup / f"pdfua-report-{time.strftime('%Y%m%d-%H%M%S')}.json"
        with open(path, "w") as f:
            json.dump(report, f, indent=1)
        report["report_path"] = str(path)
    return report


def run_restore(root, backup, dry_run=False):
    """Put every backed-up original back where it came from (only files this tool replaced)."""
    root, backup = Path(root).resolve(), Path(backup).resolve()
    man = load_manifest(root, backup)
    done = []
    for rel, ent in sorted(man["files"].items()):
        if ent.get("state") != "remediated":
            continue
        src, dst = backup / rel, root / rel
        if not src.exists():
            done.append({"file": rel, "action": "missing backup"})
            continue
        if dst.exists() and _sha256(dst) != ent.get("sha256"):
            done.append({"file": rel, "action": "left alone", "why": "edited since it was remediated"})
            continue
        if not dry_run:
            fd, tmp = tempfile.mkstemp(dir=dst.parent, suffix=".pdfua.tmp")
            os.close(fd)
            shutil.copy2(src, tmp)
            Path(tmp).replace(dst)
            man["files"][rel] = {"sha256": _sha256(dst), "state": "restored", "restored": _now()}
            save_manifest(backup, man)
        done.append({"file": rel, "action": "would restore" if dry_run else "restored"})
    return done
