"""Structured policy document: schema, label-driven metadata parser, stack-machine tree builder.

A Document is a list of Parts (a stapled interim memo and the policy it amends are separate
parts). Every Part has metadata, its verbatim title-block lines, and a body tree:
  section (H2) > subsection (H3/H4) > item (label, depth, text, children) ; para ; table (rows)

The extractor first produces a flat node stream, then build() turns it into the tree.

Flat node: {"k": "part"|"meta"|"heading"|"item"|"para"|"table", "text", "level" (heading 2-4),
            "depth" (item 1..), "label" (item), "rows" (table), "src" (source line ids)}
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

FIELDS = ["index_number", "title", "chapter", "section", "policy_type", "effective_date",
          "approved_by", "review_due", "supersedes", "authority_references", "attachments"]
LIST_FIELDS = {"authority_references", "attachments"}


@dataclass
class Node:
    type: str                 # section | subsection | definition | item | para | table
    text: str = ""            # heading text / item body / paragraph text
    level: int | None = None  # heading level 2-4
    label: str | None = None  # item marker ("A.", "1.", "(a)")
    depth: int | None = None  # item depth, 1 = top list level under its heading
    rows: list | None = None
    children: list = field(default_factory=list)


@dataclass
class Part:
    metadata: dict
    title_block: list         # verbatim title-block lines
    body: list                # [Node]


@dataclass
class Document:
    parts: list

    def to_json(self):
        return asdict(self)


# ------------------------------------------------------------------ metadata labels
# longest first; None = recognised label whose value we drop (page, reviewed)
_LABELS = [
    (r"memo\s+attachments\s*/\s*forms", "attachments"),
    (r"attachments\s*/\s*forms", "attachments"),
    (r"authority\s*/\s*references", "authority_references"),
    (r"supe[rc]sedes\s+policy\s+dated", "supersedes"),
    (r"this\s+policy\s+next\s+due\s+for\s+review\s+on", "review_due"),
    (r"due\s+for\s+rev(?:iew)?", "review_due"),
    (r"memo\s+title", "title"),
    (r"memo\s+type", "policy_type"),
    (r"p\s*&\s*p\s+type", "policy_type"),
    (r"approved\s+by", "approved_by"),
    (r"distribution", "policy_type"),
    (r"effective", "effective_date"),
    (r"reviewed", None),
    (r"index\s*#", "index_number"),
    (r"number", "index_number"),
    (r"chapter", "chapter"),
    (r"section", "section"),
    (r"subject", "title"),
    (r"title", "title"),
    (r"date", "effective_date"),
    (r"page", None),
]
LABEL_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(p for p, _ in _LABELS) + r")\s*:", re.I)
_PAGE_RE = re.compile(r"\bpage\s+\d+\s+of\s+\d+\b|^\s*page\s*$", re.I)


def _field_of(lab):
    for p, f in _LABELS:
        if re.fullmatch(p, lab.strip(), re.I):
            return f
    return None


def norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().strip(".,;:").strip().lower()


def split_list(v):
    if isinstance(v, list):
        items = [x for i in v for x in split_list(i)]
    else:
        items = [x.strip() for x in re.split(r"\n|;|,(?=\s*(?:Code|Rule|Policy|\d|[A-Z]\.))|\s{3,}|\s(?=(?:Code §|Admin\. Rule|Policy \d|\d+ CFR|\d+ U\.?S\.?C|[A-Z]\. [A-Z]))", str(v or ""))]
    return [x for x in items if x and not re.fullmatch(r"\(?none\.?\)?", x.strip(), re.I)]


def parse_metadata(lines):
    """Deterministic 'LABEL: value' parser over title-block lines (labels and values may be
    in one string or in consecutive strings). Values run to the next label."""
    blob = "\n".join(str(x) for x in lines)
    md = {}
    ms = list(LABEL_RE.finditer(blob))
    for i, m in enumerate(ms):
        f = _field_of(m.group(1))
        end = ms[i + 1].start() if i + 1 < len(ms) else len(blob)
        v = blob[m.end():end]
        if f is None or f in md and md[f]:
            continue
        if f in LIST_FIELDS:
            md[f] = split_list(v)
        else:
            v = _PAGE_RE.sub("", v)
            v = re.sub(r"\s+", " ", v.split("\n\n")[0]).strip()
            v = re.sub(r"\s+page$", "", v, flags=re.I).strip()
            if f in ("effective_date", "review_due", "supersedes"):
                m = re.search(r"\b\d{1,2}/(?:\d{1,2}/)?\d{2,4}\b|\b[A-Z][a-z]+ \d{1,2}, \d{4}\b", v)
                v = m.group(0) if m else v
            # a value is one line unless the next line is a plain continuation
            md[f] = v
    return md


# ------------------------------------------------------------------ tree builder
def build(flat):
    """Stack machine: flat node stream -> Document."""
    parts = []
    cur = None
    stack = []  # (rank, node); heading rank = level (2-4), item rank = 10 + depth

    def new_part(title=None):
        nonlocal cur, stack
        cur = Part(metadata={"title": title} if title else {}, title_block=[], body=[])
        parts.append(cur)
        stack = []

    def attach(n):
        (stack[-1][1].children if stack else cur.body).append(n)

    for f in flat:
        k = f["k"]
        if k == "part":
            new_part(f.get("text"))
            if f.get("text"):
                cur.title_block.append(f["text"])
            continue
        if cur is None:
            new_part()
        if k == "meta":
            cur.title_block.append(f["text"])
        elif k == "heading":
            lv = int(f.get("level") or 2)
            while stack and stack[-1][0] >= lv:
                stack.pop()
            n = Node("section" if lv == 2 else "subsection", f["text"], level=lv)
            attach(n)
            stack.append((lv, n))
        elif k == "item":
            d = int(f.get("depth") or 1)
            while stack and stack[-1][0] >= 10 + d:
                stack.pop()
            n = Node("item", f["text"], label=f.get("label"), depth=d)
            attach(n)
            stack.append((10 + d, n))
        elif k == "defn":  # definition term: below headings, above list items; its text follows as paras
            while stack and stack[-1][0] >= 9:
                stack.pop()
            n = Node("definition", f["text"])
            attach(n)
            stack.append((9, n))
        elif k == "para":
            # a paragraph after list items belongs to the enclosing heading unless flagged as continuation
            if not f.get("cont"):
                while stack and stack[-1][0] >= 10:
                    stack.pop()
            attach(Node("para", f["text"]))
        elif k == "table":
            attach(Node("table", rows=f.get("rows") or []))
    for p in parts:
        md = parse_metadata(p.title_block)
        if p.metadata.get("title") and not md.get("title"):
            md["title"] = p.metadata["title"]
        p.metadata = {**md, **{k: v for k, v in p.metadata.items() if v}}
    return Document(parts)


def walk(nodes, path=()):
    """Yield (node, ancestor_path) depth-first; path holds keys of ancestors."""
    for n in nodes:
        yield n, path
        yield from walk(n.children, path + (key(n),))


def key(n):
    if n.type == "item":
        return "i:" + norm(n.label)
    if n.type in ("section", "subsection"):
        return "h:" + " ".join(re.findall(r"[a-z0-9]+", n.text.lower())[:4])
    return n.type


def doc_text(doc):
    out = []
    for p in doc.parts:
        out += p.title_block
        for n, _ in walk(p.body):
            if n.type == "table":
                out += [" ".join(map(str, r)) if isinstance(r, list) else str(r) for r in n.rows]
            else:
                out.append(((n.label or "") + " " + n.text) if n.type == "item" else n.text)
    return out
