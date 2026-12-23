"""Document title and language, chosen from what the file and the page readings say."""
import re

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


def pick_title(pages, text_of, meta="", stem=""):
    """H1, else the file's Title, else the first heading, else the first short text on page 1."""
    els = [e for page in pages for e in page]
    t = next((text_of(e) for e in els if e.get("role") == "H1" and text_of(e).strip()), "")
    if t:
        return " ".join(t.split())[:200]
    if meta:
        return meta[:200]
    t = next((text_of(e) for e in els if re.fullmatch(r"H[2-6]?", str(e.get("role") or "")) and text_of(e).strip()), "")
    if t:
        return " ".join(t.split())[:200]
    for e in pages[0] if pages else []:
        t = " ".join(text_of(e).split())
        if e.get("role") in ("P", "Title", "Caption") and 3 <= len(t) <= 120:
            return t
    return stem
