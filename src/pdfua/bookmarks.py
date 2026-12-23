"""Bookmarks (the clickable index in a reader's sidebar) made from the headings of the document."""
from __future__ import annotations

import re

import pikepdf
from pikepdf import OutlineItem


def has_bookmarks(pdf) -> bool:
    o = pdf.Root.get("/Outlines")
    return isinstance(o, pikepdf.Dictionary) and "/First" in o


def add_bookmarks(pdf, headings) -> int:
    """headings: (level, text, page index, top or None) in reading order. The author's own bookmarks
    are kept as they are; a document with fewer than two headings gets none. Returns how many were made."""
    if has_bookmarks(pdf):
        return 0
    items, last = [], None
    for level, text, page, top in headings:
        text = re.sub(r"\s+", " ", text or "").strip()
        if not text or (level, text.casefold()) == last:  # a section title repeated on the next page
            continue
        last = (level, text.casefold())
        items.append((level, text if len(text) <= 150 else text[:147].rstrip() + "...", page, top))
    if len(items) < 2:
        return 0
    if "/Outlines" in pdf.Root:  # an empty one
        del pdf.Root.Outlines
    with pdf.open_outline() as outline:
        stack = []  # [(level, item)]
        for level, text, page, top in items:
            it = OutlineItem(text, page, "XYZ", top=top) if top is not None else OutlineItem(text, page)
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                stack[-1][1].children.append(it)
                it.is_closed = True  # the first level opens; deeper ones unfold on demand
            else:
                outline.root.append(it)
            stack.append((level, it))
    return len(items)
