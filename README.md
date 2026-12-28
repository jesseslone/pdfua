# pdfua

pdfua adds accessibility tags to existing PDFs and checks the result against PDF/UA-1, using free, self-hosted tools.

Commercial PDF remediation services are expensive. Meanwhile, more and more people have hardware capable of running AI models (or can buy inexpensive API tokens to do so). pdfua was built for the people who are badly under-resourced and need to get a large backlog done efficiently. It is a companion to the [wcag-guide](https://github.com/jesseslone/wcag-guide) project.

The ADA Title II web rule's compliance dates are April 26, 2027 for public entities of 50,000 or more people, and April 26, 2028 for smaller ones and special districts ([Federal Register, April 20, 2026](https://www.federalregister.gov/documents/2026/04/20/2026-07663/extension-of-compliance-dates-for-nondiscrimination-on-the-basis-of-disability-accessibility-of-web)).

pdfua is not a substitute for authoring documents with PDF/UA in mind from the start; it is mainly for recovering legacy documents that have not been rewritten. It is also useful for archives, where you keep older files as historical reference and label them as not current documentation.

What it does: takes born-digital, scanned or mixed PDFs and writes tagged copies with a full structure tree (headings, lists, tables with header cells, figures with alt text, footnotes, running headers and footers as artifacts), bookmarks made from the headings when a file has none, document language and title, embedded fonts, and PDF/UA identification, then validates each with [veraPDF](https://verapdf.org/). The original pages are kept as they are: tags are added to the existing content, so nothing is re-typeset.

- **No commercial services.** Any vision-language model behind an OpenAI-compatible API works
  (on your own hardware or hosted).
- **Small footprint.** Python with pikepdf, pypdfium2, pypdf and fontTools. No GPU on your side:
  the model runs wherever your endpoint is.
- **Checked, and honest about it.** Each output is checked with veraPDF when it is installed (it
  is in the Docker image), and pdfua flags the documents that need a closer look.

## What still needs a person

veraPDF tests the rules a machine can test. A file can pass it and still read badly, so a pass is
not proof that a document is accessible or meets the ADA rule. Before you publish a file, check:

- **Reading order and headings:** does the outline match the page? Headings need the most checking,
  both which lines are headings and their levels. `pdfua readback` or the web
  page's preview shows what a screen reader gets.
- **Tables:** are the right cells marked as headers?
- **Alt text:** the model wrote it. Does it say what the picture is there to say?
- **Scanned pages:** their text is the model's transcription. Proofread names, numbers and dates
  against the page.

`pdfua listen` writes out what a screen reader says, in order: heading levels, how long each list is
and how its items are marked, table cells with their headers, links, pictures and fields. It lists
what would sound wrong, such as a skipped number or a cell without a header. A few minutes with NVDA
or VoiceOver is still the real test: readers word things differently. pdfua itself warns when it
seems to have hidden body text as a header or footer, when words the model read do not
reach a screen reader, when the model's reply was cut off, or when
less than 90% of the text could be matched. It
also lists shorter pieces it left out as decoration. It will not catch every mistake. If a page cannot be read at all, the document fails and no file is written.

Known weak spots, worth a look when your documents have them: crowded fillable forms (check that
each field is read next to its own label), tables with several header rows, and mathematics (a sign
of a displayed formula, such as an integral, can be read again in the sentence beside it).

A page that lies sideways or upside down is turned so that it opens upright; the report names it. PDF has
one rotation setting for screen and paper, so check how it prints if that matters.

## How it works

The model reads each page: the page image, plus the previous page for context, returns the page's
elements in reading order (headings, paragraphs, list items, tables with their rows, figures with
alt text, artifacts). Plain code does the rest of the tagging: the model's text is aligned
word by word with the text already in the PDF, each piece of page content is marked and attached
to its element, and the structure tree is written. Scanned pages get an invisible text layer from
the model's reading; a scan's existing OCR layer is replaced when it disagrees with what the page
shows. In documents of five or more pages, one more call, text only, looks at all the headings
together and makes their levels consistent. The headings then become bookmarks, unless the file
already has its own.

Before tagging, the model takes a second look at each page: the picture beside the list of what will
be read aloud and what stays silent. It can only point at items: read this one, move that one, keep
this one silent. Plain code refuses what the document disproves, such as a "missing title" that is a
running header. This is one more short call per page; `PDFUA_SECOND_LOOK=0` turns it off.
A table read without any heads gets one more short call: is it a table, or a form, a list set in
columns, or passages side by side? It is tagged as what it is.
Lettered or numbered lines read as a list, each with text of its own under it, get a short call too: are
they entries of a list, or the headings of sections? They become headings only when the model says so twice.
So do short lines of text printed like the headings of the document.
Boxes that are only drawn before the lines of a list, as on a scanned form, get one too: which of them are
marked? A listener hears it when two answers agree, and the run names the marked lines so you can compare them.

In English documents, blanks printed as rows of underscores are read as "blank", unless a form field stands on them.

The model's readings are saved per page as they arrive, so an interrupted run resumes where it
stopped, and re-tagging after a code change costs no model calls.

## Install

```bash
git clone https://github.com/jesseslone/pdfua.git && cd pdfua
python -m venv .venv && . .venv/bin/activate
pip install -e .
```

Python 3.10 or newer. Install [veraPDF](https://verapdf.org/software/) (it needs Java) on your
`PATH` to have each output checked; `pdfua scan` requires it.

Or with Docker (CPU only, veraPDF included):

```bash
./setup.sh                           # Windows: powershell -ExecutionPolicy Bypass -File setup.ps1
# now set your model endpoint in .env (see "Configure the model")
docker compose build
cp ~/pdfs/*.pdf work/in/
docker compose run --rm pdfua tag /work/in --out /work/out
```

**Setup copies your computer's fonts into `fonts/system`.** Many PDFs name a font such as Arial
without carrying it inside the file, and PDF/UA requires it to be inside. pdfua adds it from your
fonts, and a container cannot see those on its own. The copies stay on your computer: git and the
Docker image leave them out. Run setup again after installing new fonts.

**pdfua works best on a Windows PC or a Mac**, which come with the fonts most office PDFs name. On
Linux, Arial, Times New Roman and the like usually have to be installed first. Without
them, an open look-alike is used where there is one (see [Fonts](#fonts)).

Scanned pages need a font for their text layer: Arial (on Windows and macOS) or the Liberation
fonts (on Linux, the `fonts-liberation` package; they are in the Docker image).

## The web page

    pdfua serve

opens a page on this machine (http://127.0.0.1:8765) where you can drop PDFs in and watch
each page being read, with a time-left estimate. When a file is done you get its PDF/UA
verdict, how much of its text was tagged, a download link, and a preview of the reading order a
screen reader will follow, tables included. It uses only the Python standard library and
listens on this machine only unless you pass `--host`. There is no login, so use `--host` only on
a network where everyone may see the documents.

On the command line, `pdfua tag` shows the same progress live, one line per document, and
ends with a summary. Piped to a log it prints plain lines instead.

## Configure the model

**Every page goes to this endpoint as an image.** For confidential documents, use a model on your
own hardware.

Copy `.env.example` to `.env` and set:

```bash
PDFUA_VLM_BASE_URL=http://localhost:8000/v1   # any OpenAI-compatible /v1 root
PDFUA_VLM_MODEL=your-vision-model
PDFUA_VLM_API_KEY=                            # if the endpoint needs one (sent as Bearer)
# Optional sampling overrides. Leave blank to use the server's defaults:
PDFUA_VLM_TEMPERATURE=
PDFUA_VLM_TOP_P=
PDFUA_VLM_SEED=
PDFUA_VLM_EXTRA_BODY=                         # JSON merged into each request, e.g. {"top_k":20}
PDFUA_VLM_CONCURRENCY=2                       # documents processed at once (see "Large batches")
PDFUA_VLM_TIMEOUT=600                         # seconds per request
PDFUA_VLM_RETRIES=3
```

Tested with a vision model released in late 2026. Results depend on the model, so check a
few of your own documents before a large run.

Sampling parameters are only sent when set. Many served models ship tuned defaults that work
better than a forced `temperature: 0`.

### Large batches: how many at once

The default is 2 documents at once, which is safe almost anywhere and slow for hundreds of files. Set
`PDFUA_VLM_CONCURRENCY`, or `--jobs` for one run. Each document has one model call open at a time, so
this is also the most calls your endpoint sees. Good places to start:

| Your endpoint | Start with | Then |
|---|---|---|
| One consumer GPU, or a server that answers one request at a time | 1 or 2 | More only makes calls wait in line. |
| A workstation or server GPU, with a server that batches requests | 4 to 10 | Raise it while pages per minute still go up. Set the server's own limit on parallel requests at least as high. |
| A hosted, OpenAI-compatible API | 10 to 20 | Raise it until you meet your account's rate limit; 64 is the most the web page accepts. |

- **Try 5 to 10 files first**, and look at time, results and cost.
- **On your own GPU**, parallel requests share its memory. If pages come back cut short, or calls time out,
  lower the number, or raise `PDFUA_VLM_TIMEOUT`: time spent waiting in the server's line counts.
- **On a paid API**, expect at least two calls with a picture for each page: the reading and the second
  look. `PDFUA_SECOND_LOOK=0` leaves out the second, at some cost in reading order. At a rate
  limit (429), pdfua waits as long as the API asks and goes on. Page readings are saved as they
  arrive, so a stopped or failed file does not pay for the same pages twice.
- **pdfua's own computer** needs no GPU. Two cores are enough for about 10 at once; give it more cores and
  memory for more. In Docker on Windows or a Mac, that is what Docker is allowed to use.
- **Files that already have tags** are repaired by `scan` with few or no model calls, so an idle endpoint
  can be normal.

## Use

```bash
pdfua tag report.pdf minutes.pdf --out tagged/    # tagged/report.pdf, tagged/minutes.pdf
pdfua tag inbox/ --out tagged/                    # every PDF in a folder
pdfua readback tagged/report.pdf                  # the structure and text a screen reader gets
```

| Your file | Use |
|---|---|
| has no tags, or is a scan | `pdfua tag` |
| has tags someone made with care | `pdfua repair` |
| has tags, and you don't know how good they are | `pdfua repair`; if it prints a note about the tags, `pdfua tag` |

`--lang` sets the document language; without it pdfua uses the file's own language entry, or
detects it from the text (nine western European languages). Model readings are kept in
`tagged/pages/`. The original file is never changed. A copy does not keep a digital signature or
owner-password restrictions, and pdfua says so when the original had them.

### Reviewing the result

```bash
pdfua listen tagged/report.pdf > checked.txt      # what a screen reader says, to read through once
pdfua listen tagged/report.pdf --against checked.txt  # later: what is said differently now
pdfua review tagged/report.pdf                    # writes tagged/report-review.md and .json
```

veraPDF cannot tell whether a heading is really a heading, or a picture's description fits. `review`
compares each page's picture with what a screen reader reads there and lists possible problems, page
by page, for a person to check: titles not tagged as headings and the reverse, text read in the wrong
place or not at all, wrong tables, and descriptions that don't fit. It changes nothing in the PDF.
It takes several model calls a page. Every item is **checked by a model, not confirmed by a person**:
some are false alarms, and it misses some real problems, most often in tables and reading order, so a
short list is not proof that a file is right.

### Already-tagged files

```bash
pdfua repair brochure.pdf brochure-fixed.pdf
```

keeps a file's own tags (its reading order, headings and tables, often someone's careful work)
and fixes what PDF/UA fails on: language, title, fonts, page decoration left outside the tags,
table header scope, links that are not in a Link tag, form fields outside the tags or without a
useful name, text no tag refers to, and descriptions of links, formulas and images. The model
describes images and names form fields (`--no-vlm` skips both). It names any rule that still fails.

If most of the text sits outside the tags, there is too little to keep, and it says so. It also says
when the tags have no headings, or have whole paragraphs tagged as headings: such a file can pass
PDF/UA and still be hard to get around in. In each case `pdfua tag` makes new tags.

### A whole folder, in place

```bash
pdfua scan /shared/policies --backup /shared/policies-originals --dry-run   # what it would do
pdfua scan /shared/policies --backup /shared/policies-originals
pdfua restore /shared/policies --backup /shared/policies-originals          # undo
```

checks every PDF under the folder. No other options are needed for a good result. Files that already
pass are left alone; the report says so when their headings look wrong. Every other file is tagged from
what its pages show, also when it came with tags: most programs that export tags get headings, tables
used for layout and page blocks wrong. Picture descriptions that came with a file are carried over
where the picture can be matched and the description fits it; the report lists the others. If the new
tags do not give a good file, the file's own tags are repaired instead. `--keep-tags` only ever repairs
a file's own tags. A page that was not read well is read once more before a file is given up. A new file replaces the original only if it passes veraPDF,
at least 90% of its text was tagged (`--min-tagged`) and nothing was flagged; signed and
restricted files are left alone; the original is copied to the backup
folder first, under the same relative path, and the swap is a single rename. Progress is kept in
`.pdfua-scan.json` in the backup folder, so a second run skips finished files and an interrupted run
resumes. Each run writes a report of every file and why it was or was not changed. All of this goes in the
backup folder; nothing is added to the scanned folder. **If you scan a website's files, keep the
backup folder outside the website**, or the originals and the reports can be downloaded.

After an update, run the same command again. Files that were held back are tried with the new version, and
the files an earlier version finished are looked at once: the words printed on each page are compared with
what the tags give a screen reader, without calling the model, and a file is tagged again from its original
only when words are missing or read out of order. If that does not give a better file, the finished one
stays. `--no-recheck` skips this. Keep the backup folder: redone files start from the originals in it.

With `--server http://host:8765` the files are tagged by a running `pdfua serve` and show up on
its page as they go; backups and swaps still happen where the scan runs. The page has a setting
for how many model calls run at once (start value: `PDFUA_VLM_CONCURRENCY`).

### The work log

Every file pdfua finishes is added to a log on your own computer: when, which version and model, the
file and its fingerprint, what was fixed, the veraPDF result and what still needs a person. When a
later version does something better, the log tells you which files were made without it. It is
`~/.pdfua/log.jsonl` (`log/log.jsonl` with Docker; set `PDFUA_LOG_DIR` to move it). pdfua never sends
it anywhere. It names your files and their open problems, so keep it private. The PDFs themselves
carry the standard PDF/UA label but not pdfua's name or version.

```bash
pdfua outdated                                    # finished files this version would do better, and why
pdfua outdated --redo                             # do them again from their originals
```

`--redo` starts from the original (for `scan`, the backup) and replaces a file only if the new one
passes veraPDF. A file someone has changed since is left alone.

## Fonts

PDF/UA requires every font to be inside the file. For each font a PDF names but does not carry:

1. **The real font is embedded** when it is installed on the machine that does the tagging and its
   license flag permits embedding. Only the characters used go in.
2. **Otherwise an open look-alike is embedded** (Liberation, fitted to the original letter widths, so
   the layout stays as it was). The report names the fonts it stands in for.

Fonts already inside the PDF are never replaced. Open versions of the symbol fonts Zapf Dingbats and
Symbol come with pdfua. Wingdings, Webdings and other symbol fonts are embedded when they are installed
(Windows and macOS have them, Linux does not). A Code 39 barcode ("3 of 9") is drawn anew from its text when
its font is missing, so it scans as the same characters. Other barcode fonts (Code 128, for example) have no
look-alike: without the real one they are left as they are.

`PDFUA_EMBED_FONTS` changes this: `substitute` (the default) does both steps, `installed` only the
first, `off` neither. In Docker, `setup.sh` or `setup.ps1` gives the container your fonts
([how](#install)). You can also put other fonts you are licensed to use in `fonts/`.

## Troubleshooting

**A file fails rule 7.21.4.1 ("a font is not embedded").** Tagging it again will not help: the report
names the missing font, so install that one and run the file again.
- *In Docker*, "installed" means the fonts the container can see, not the ones on your computer. Run
  `setup.sh` or `setup.ps1` again after installing a font.
- *An `.env` made with version 0.3.2 or older* says `PDFUA_EMBED_FONTS=installed`, which turns
  look-alikes off. Change it to `substitute`.
- *On Linux without Docker*, install the `fonts-liberation` package to have the look-alikes. Windows
  and macOS do not come with them, but have the fonts most office PDFs name.
- *Wingdings and Webdings* have no open look-alike: install the real font. Windows and macOS
  have them; on Linux they have to be added.

**The letters look slightly different from the original.** A look-alike was used; the report says for
which font. Install the real one and run the file again.

**`scan` says "kept original".** The result did not pass veraPDF, so your file was left as it was. The
reason is on the same line.

**A long document is slow.** Its pages are read one after another, because each is read with the one
before it as context. `PDFUA_VLM_CONCURRENCY` speeds up many documents at once, not one long one
(see [Large batches](#large-batches-how-many-at-once)).

## Code

- `src/pdfua/run_vlm.py`: sends each page to the model and saves its answer as it lands;
  `prompts.py` holds the prompt.
- `post.py`: clean-up: title detection, and heading and list levels across pages from the
  numbering markers (A., 1., a., (1), i.).
- `tag.py`: writes the tagged PDF: marked content on the original page content, the structure
  tree, the invisible text layer for scans, font and metadata fixes.
- `pdfpage.py`: reads pages (words, positions, rendering) with PDFium.
- `fonts.py`: font embedding.
- `proofread.py`: the second look at reading order and silent text before tagging.
- `leaflet.py`: folded leaflets: the model finds the cover, and each panel is read to its end.
- `describe.py`: asks about pictures the reading left without a description.
- `review.py`: the second reading: small questions, checks in code, and a second look at each flag.
- `outdated.py`: which finished files a newer version improves, and redoing them.
- `repair.py`: fixes an already-tagged file in place of re-tagging it.
- `scan.py`: folder scan with backups, resume and restore; `serve.py` and `web/` the page.
- `listen.py`: writes out what a screen reader says and finds what would sound wrong.
- `readback.py`: prints the tagged structure tree in reading order.
- `tiebreak.py` (optional): re-asks the model on uncertain pages and takes a vote.
- `structure.py`, `struct_extract.py` (optional): structured extraction (document parts,
  title-block metadata, section and item tree) with a check that no text was lost.

Tests: `pip install -e ".[dev]" && python -m pytest` (no model or network needed).

## License

MIT. See [LICENSE](LICENSE). Dependencies carry their own licenses; see
[docs/OPEN_SOURCE_COMPLIANCE.md](docs/OPEN_SOURCE_COMPLIANCE.md).

Contributions welcome, especially test documents you are free to share and screen-reader findings.
