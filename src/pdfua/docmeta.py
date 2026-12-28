"""Document title and language, chosen from what the file and the page readings say."""
import re

import pikepdf

# Small stopword lists: enough to tell common Latin-script languages apart on a page of text.
STOP = {
    "en": "the of and to in is that for it with as on are this be by from or an at which not have was",
    "da": "og i at det en til er som på de med af for den ikke der var han jeg et har vi kan fra eller også skal vil hvis hvor efter være blev denne dette når hvordan vores du dig sig kommunen",
    "sv": "och i att det en till är som på de med av för den inte där var han jag ett har vi kan från eller",
    "de": "der die und in den von zu das mit sich des auf für ist im dem nicht ein eine als auch es an",
    "nl": "de het een en van in is dat op te zijn voor met die niet aan er om ook als bij",
    "fr": "le la les de des et en un une du est pour que qui dans par sur au pas plus avec ce sont",
    "es": "el la de que y en los las del un una por con para es se no al lo como más su",
    "it": "il di che la e per un una del della in non sono le con si da è al gli dei",
    "pt": "o a de que e do da em um uma para com não os as dos das por se no na",
}
STOP = {k: set(v.split()) for k, v in STOP.items()}
# a word common to several languages ("at", "for", "de") counts for each a share of one
_ALL = [w for s in STOP.values() for w in s]
WEIGHT = {w: 1 / _ALL.count(w) for w in _ALL}
REGION = {"en": "en-US", "da": "da-DK", "sv": "sv-SE", "de": "de-DE", "nl": "nl-NL",
          "fr": "fr-FR", "es": "es-ES", "it": "it-IT", "pt": "pt-PT"}
WORD = re.compile(r"[^\W\d_]+", re.U)


def detect_lang(text, default="en-US"):
    """The language whose common words cover most of the text; the default when unsure."""
    words = [w.lower() for w in WORD.findall(text)][:5000]
    if len(words) < 30:
        return default
    hits = {k: sum(WEIGHT[w] for w in words if w in s) for k, s in STOP.items()}
    best = max(hits, key=hits.get)
    if hits[best] < 0.05 * len(words):
        return default
    if best != "en" and hits[best] < 1.3 * hits["en"]:
        return default
    return REGION[best]


def passage_lang(text):
    """The language of one passage when its common words leave no doubt, else None."""
    words = [w.lower() for w in WORD.findall(text)]
    if len(words) < 8:
        return None
    hits = sorted(((sum(WEIGHT[w] for w in words if w in s) / len(words), k) for k, s in STOP.items()), reverse=True)
    seen = {w for w in words if w in STOP[hits[0][1]]}  # one word said often proves little
    return hits[0][1] if hits[0][0] > 0.12 and hits[0][0] > 1.6 * hits[1][0] and len(seen) >= 3 else None


def mark_passages(pages, text_of, lang) -> int:
    """Give the passages written in another language than the document that language (e["lang"]), so they
    are read with the right voice. Only when it is plain: several passages of it, a hundred words in all.
    A short text (a list entry) goes with the passages on both sides of it, a heading with the one under it."""
    main = lang.split("-")[0].lower()
    els = [e for page in pages for e in page if isinstance(e, dict) and str(e.get("role")) not in ("Artifact", "Figure", "Formula", "Table")]
    found = [passage_lang(text_of(e)) for e in els]
    if main not in STOP:
        return 0
    words = {}
    for e, k in zip(els, found):
        if k and k != main:
            words.setdefault(k, []).append(len(text_of(e).split()))
    sure = {k for k, n in words.items() if len(n) >= 4 and sum(n) >= 100}
    if not sure:
        return 0
    n = 0
    for i, (e, k) in enumerate(zip(els, found)):
        if k is None:
            before = next((x for x in reversed(found[:i]) if x), None)
            after = next((x for x in found[i + 1:] if x), None)
            k = before if before == after else None
            head = [bool(re.fullmatch(r"H[1-6]", str(x.get("role")))) for x in els[max(0, i - 1):i + 2]]
            if k is None and i and head == [False, True, False]:
                k = found[i + 1]  # a lone heading goes with the passage right under it (a pair may be in two languages)
        if k in sure:
            e["lang"] = REGION[k]
            n += 1
    return n


JUNK_TITLE = re.compile(r"^(untitled|document\d*|microsoft (word|powerpoint) - .*|.*\.(docx?|pptx?|xlsx?|pdf|indd|qxd))$", re.I)


def meta_title(pdf):
    """The file's own Title, when it is a real title and not a file name or placeholder."""
    try:
        t = str(pdf.docinfo.get("/Title", "") or "")
    except Exception:
        t = ""
    if not t:
        try:
            with pdf.open_metadata() as m:
                t = str(m.get("dc:title", "") or "")
        except Exception:
            t = ""
    t = " ".join(t.split())
    if len(t) < 3 or JUNK_TITLE.match(t) or not re.search(r"[^\W\d_]{3}", t):
        return ""
    return t


def modern_metadata(pdf):
    """Acrobat 5 wrote `about` without its rdf: prefix. A strict reader (veraPDF) gives up on such
    metadata, and with it on the title and the PDF/UA mark. Written the way it has been since."""
    m = pdf.Root.get("/Metadata")
    if not isinstance(m, pikepdf.Stream):
        return
    old = m.read_bytes()

    def fix(t):
        if re.search(rb"\srdf:about\s*=", t[0]):
            return re.sub(rb"""\sabout\s*=\s*('[^']*'|"[^"]*")""", b"", t[0])
        return re.sub(rb"\sabout(\s*=)", rb" rdf:about\1", t[0], count=1)
    new = re.sub(rb"<rdf:Description\b[^>]*>", fix, old)
    if new != old:
        m.write(new)


def _unlabelled(t) -> str:
    """A title as printed in a form's box ("TITLE: Clothing for Visitors") without the name of the box."""
    return re.sub(r"^(title|subject)\s*:\s*(?=\S.{2})", "", t, flags=re.I)


def pick_title(pages, text_of, meta="", stem=""):
    """H1, else the file's Title, else the first heading, else the first short text on page 1."""
    els = [e for page in pages for e in page]
    t = next((text_of(e) for e in els if e.get("role") == "H1" and text_of(e).strip()), "")
    if t:
        return _unlabelled(" ".join(t.split()))[:200]
    if meta:
        return meta[:200]
    t = next((text_of(e) for e in els if re.fullmatch(r"H[2-6]?", str(e.get("role") or "")) and text_of(e).strip()), "")
    if t:
        return _unlabelled(" ".join(t.split()))[:200]
    for e in pages[0] if pages else []:
        t = " ".join(text_of(e).split())
        if e.get("role") in ("P", "Title", "Caption") and 3 <= len(t) <= 120:
            return t
    return stem
