"""Prompt variants for VLM page tagging."""

V0 = """You are tagging this PDF page for PDF/UA accessibility. Return ONLY JSON:
{"elements":[{"role":"H1|H2|H3|P|L|LI|Table|TH|TD|Figure|Formula|Caption|Artifact","text":"exact text","bbox":[x0,y0,x1,y1] (0-1000 normalized),"rows":[[...]] (tables only),"alt":"(figures only)"}]}
In reading order. Mark running headers, footers, page numbers, and the repeated policy metadata box as Artifact unless it is the first page's title block. Transcribe text exactly."""

SCHEMA = """Return ONLY a JSON object, no markdown fences:
{"elements":[ ... ]} in reading order. Each element has "role", "bbox" [x0,y0,x1,y1] normalized 0-1000 to the page (x right, y down), and role-specific fields:
- "H1" | "H2" | "H3" | "H4": {"text"}. H1 = the document title only. H2 = top-level sections ("I. Authority", "3. Procedure", "PURPOSE:", an article title in a newsletter). H3 = sub-headings inside a section; H4 = sub-headings inside an H3. Include the section number in "text".
- "P": {"text", "continued_from_previous": bool}
- "LI": one element PER list item, never a combined list. {"label": "A." | "1." | "a." ..., "level": 1|2|3|4 (nesting depth by indentation), "text": item text WITHOUT the label, "continued_from_previous": bool}
- "Table": a real data table only. {"rows": [[cell, ...], ...] every row including header rows, "header_rows": n (0 if the page has no header row for this table), "header_cols": n (leading columns that name what their row is about: an ID or code column such as "01-001", or a name or time column in a schedule; 0 for a list of line items, prices or amounts, and whenever the first column is just data like the others), "continued_from_previous": bool}
- "Figure": {"alt": short description}
- "Formula": {"text": the formula as printed (Unicode), "alt": how to say it aloud ("x equals minus b plus or minus the square root of b squared minus 4 a c, all over 2 a")} for a displayed equation on its own line(s); a short formula inside a sentence stays in its P.
- "Caption": {"text"} the caption of a figure or table (a photo credit, the description printed under or beside a picture); emit it right after its Figure.
- "Artifact": {"kind": "header"|"footer"|"page_number"|"other", "text"}
Rules:
- Policies, forms and reports often put the agency name, index/number, subject, page "x of y", effective/supersedes/review dates in boxes ruled like tables at the top and bottom of pages. On every page EXCEPT the first, these boxes are running headers/footers: emit them as Artifact (one Artifact per box is fine), never as Table, H1 or P. Page numbers anywhere are Artifact. Logos/seals repeated in a running header are Artifact.
- On the FIRST page the top box is the title block: emit the subject/title as H1 and its other fields as P (seal as Figure). Bottom boxes with supersedes/review dates are Artifact on every page.
- A PDF can contain one document followed by another (a memo and the policy it amends). If a page (not the first) shows a full title block (seal, agency name, approval/date fields, references), it is the first page of an appended document: treat it as a title block (H1 + P), not as a running header.
- The H1 is the document's subject/title (e.g. "Use of Restraints"), never the publisher's name.
- "continued_from_previous" is true only for the first element(s) on a page that continue an element cut off at the bottom of the previous page; otherwise false.
- Transcribe text exactly as printed: keep statute citations, numbers, and punctuation; join hyphenated line breaks; do not repeat text in two elements.
- Newsletters, brochures and articles: read each article or column to its end before the next; sidebars and boxed text are separate elements read after the main text they sit beside; a pull quote repeated from the text is Artifact.
- A run-in heading (a bold or numbered title that starts a paragraph, "2.1 Affine coherent states. We recall that ...") is its own heading element, followed by the paragraph without it.
- Labels of statements ("Theorem 2.1", "Lemma 3", "Definition", "Proof", "Example 4", "Remark") are not headings: they begin their P.
- A table of contents' own title ("Contents") is a heading; its entries (a title with a page number) are LI, never headings, even in large type.
- Headings name a section that follows. Not headings, however large or bold: a short line under or beside a photo that names or describes it (Caption), a quotation set large inside an article (Artifact if it repeats the text, else P), a slogan or tagline in an advertisement (P).
- Times and items of a schedule or agenda ("10:30 Pause", "12:00 Lunch") are LI or Table rows, never headings.
- A run of three or more short terms, each set apart (bold, monospace, or hanging in its own column) and followed by a one- or two-line description (package options, command names, glossary entries, the symbols explained after "where" under an equation), is a list: one LI per term, the term as "label", its description as "text". Ordinary paragraphs that start with a bold phrase stay P.
- Numbered or lettered items (exam questions "1.", "2.", parts "(a)", "(b)", "(i)", references "[1]", definition-style items) are LI elements, one per item, even when each item is a long paragraph.
- Leader dots (". . . . ." or "......") in tables of contents and forms are not text: leave them out.
- A diagram, chart, map or infographic is ONE Figure whose "alt" says what it shows, naming its key labels and values; do not emit its labels as separate elements.
- Every visible word belongs to exactly one element."""

V1 = "You are tagging one page of a scanned or digital PDF (any kind: policy, form, report, article, newsletter, brochure, paper) for PDF/UA accessibility.\n" + SCHEMA

CONTEXT = """
CONTEXT FROM THE PREVIOUS PAGE (the first image is the previous page, the second image is the page to tag):
The last elements you emitted for the previous page were:
{tail}
If the page to tag starts by continuing that table, paragraph or list item, set "continued_from_previous": true on the first element and keep the same column layout (header_rows is 0 unless the header row is printed again on this page). Keep list levels and labels consistent with the previous page.
Tag ONLY the second image."""

TEXTLAYER = """
The PDF's embedded text layer for this page is below. It may be accurate (born-digital) or contain OCR errors. Prefer it for exact spelling where it agrees with the image; trust the image where they disagree.
<text_layer>
{text}
</text_layer>"""

TITLE_FIELD = """
Also return the document title at the top level: {"doc_title": "<subject/title of the policy or memo, exactly as printed, without the 'Subject:'/'TITLE:' label, or null if this page has no title block>", "elements": [...]}.
A list item that begins with its own label (A., 1., a.) is a new item, never continued_from_previous."""

OUTLINE = """
DOCUMENT OUTLINE SO FAR (from the pages before this one; use it to keep heading levels and list nesting consistent):
Headings:
{headings}
Open list path at the end of the previous page (outermost first): {listpath}
A heading on this page continues this outline: the next top-level section keeps the same role as earlier top-level sections. A list item on this page that continues the open path keeps the same level as its siblings there (e.g. after "2." at level 2, "3." is level 2; "c." after "b." at level 3 stays level 3). A line set as a section heading (larger or bold, on its own line, followed by body text) ends any open list: it is a heading, not a list item."""

# v7: the same schema with the rules regrouped and shortened, so that no two rules compete
# (headings vs bold starts vs numbered items were three separate rules before)
SCHEMA7 = """Return ONLY a JSON object, no markdown fences:
{"elements":[ ... ]} in reading order. Each element has "role", "bbox" [x0,y0,x1,y1] normalized 0-1000 to the page (x right, y down), and role-specific fields:
- "H1" | "H2" | "H3" | "H4": {"text"} with any section number. H1 = the document title only; H2 = top-level sections; H3 inside an H2; H4 inside an H3.
- "P": {"text", "continued_from_previous": bool}
- "LI": one element PER item. {"label": "A." | "1." | "a." | a term ..., "level": 1-4 by indentation, "text": the item WITHOUT its label, "continued_from_previous": bool}
- "Table": a real data table. {"rows": [[cell, ...], ...] including header rows, "header_rows": n, "header_cols": n (leading columns naming their row: an ID or code, or a name or time in a schedule; 0 for line items, amounts, or when the first column is data like the rest), "continued_from_previous": bool}
- "Figure": {"alt"}. A diagram, chart, map or infographic is ONE Figure whose alt names its key labels and values.
- "Formula": {"text" as printed (Unicode), "alt" said aloud} for a displayed equation on its own line; a formula inside a sentence stays in its P.
- "Caption": {"text"} under or beside a figure or table, emitted right after it.
- "Artifact": {"kind": "header"|"footer"|"page_number"|"other", "text"}
Rules:
1. Running material is Artifact: page numbers, running headers and footers, logos repeated in them, and the boxed agency/number/subject/date blocks that policies and forms repeat at the top and bottom of pages. On the first page (or a later page that starts an appended document with its own full title block) the top box is the title block: its subject is the H1, its other fields P. The H1 is the subject, never the publisher's name.
2. A heading is a line that names the section that follows it. A bold or numbered title that starts a paragraph ("2.1 Affine coherent states. We recall ...") is its own heading, then the paragraph. Not headings, however large or bold: statement labels (Theorem, Lemma, Proof, Remark, Example) which begin their P; captions; quotations set large (Artifact if repeated from the text, else P); slogans; schedule times; contents entries.
3. Lists: numbered or lettered items ("1.", "(a)", "(i)", "[1]", exam questions, references) are LI, one per item, however long. A run of three or more short terms set apart (bold, monospace, or in their own column), each followed by a short description (package or command options, glossary entries, the symbols after "where"), is LI: the term as "label", the description as "text". A table of contents: its title is a heading, each entry an LI. A paragraph that merely starts with a bold phrase stays P. A section heading ends any open list.
4. Newsletters and articles: read each article or column to its end before the next; sidebars and boxes after the text they sit beside.
5. "continued_from_previous" is true only for the first element(s) continuing something cut off at the bottom of the previous page.
6. Transcribe exactly: keep citations, numbers and punctuation; join hyphenated line breaks; leave out leader dots. Every visible word belongs to exactly one element."""

V7 = "You are tagging one page of a PDF (any kind: policy, form, report, article, newsletter, brochure, paper) for PDF/UA accessibility.\n" + SCHEMA7
