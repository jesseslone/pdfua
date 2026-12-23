# Contributing

- Run the tests: `pip install -e ".[dev]" && python -m pytest -q` (no model or network needed).
- For tagger changes, include before/after veraPDF results and `pdfua readback` output for the
  documents you tested.
- The repo holds no real-world documents. If you report a failure on a real PDF, attach it only if
  you are free to share it; otherwise describe the layout (scan or digital, tables, columns, forms).
- Screen-reader findings (NVDA, JAWS, VoiceOver) are especially welcome.
