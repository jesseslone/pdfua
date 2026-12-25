# Open-source components

pdfua uses open-source components only. Licenses of what it installs or calls:

| Component | Used for | License |
|---|---|---|
| pikepdf (bundles qpdf) | reading and writing PDF structure | MPL-2.0 (qpdf: Apache-2.0) |
| pypdfium2 (bundles PDFium) | page text, positions, rendering | Apache-2.0 or BSD-3-Clause (PDFium: BSD-3-Clause, Apache-2.0) |
| pypdf | font embedding | BSD-3-Clause |
| fontTools | font subsetting and repair | MIT |
| pdfminer.six | readback of tagged text | MIT |
| Pillow | page images for the model | MIT-CMU (HPND) |
| veraPDF (optional; in the Docker image) | PDF/UA validation | GPL-3.0-or-later or MPL-2.0 |
| OpenJDK (Docker image, for veraPDF) | Java runtime | GPL-2.0 with Classpath Exception |
| Liberation fonts (Docker image) | invisible text layer on scans; look-alikes for fonts that are not installed | SIL OFL 1.1 |
| poppler `pdftotext` (optional, `struct_extract.py` only) | layout text | GPL-2.0-or-later |

pdfua's own code is MIT. The Python dependencies are permissive or weak-copyleft (MPL-2.0,
file-level), so using and redistributing pdfua is straightforward. If you redistribute the
Docker image, it contains veraPDF and OpenJDK: include their notices, or build the image with
`--build-arg VERAPDF=0` to leave them out.

## Fonts

No fonts are distributed with pdfua except the Liberation fonts in the Docker image. Fonts
embedded into your PDFs come from your own machine, and each is embedded only when its own
license flag (OS/2 `fsType`) permits embedding. Otherwise an open Liberation font is embedded.

## The model

The vision model you point pdfua at has its own license and terms. pdfua sends it page images
and receives text; check the model's terms for your use.
