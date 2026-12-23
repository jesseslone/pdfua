"""End to end on a generated PDF: words are read from the page, a model reading (as saved by
run_vlm) is aligned to them, and the output carries a structure tree a screen reader can use."""
import json
import tempfile
import unittest
from pathlib import Path

import pikepdf

from pdfua import pdfpage, readback, tag


def make_pdf(path, lines):
    pdf = pikepdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica, Encoding=pikepdf.Name.WinAnsiEncoding))
    ops = []
    y = 740
    for size, text in lines:
        ops.append(f"BT /F1 {size} Tf 72 {y} Td ({text}) Tj ET")
        y -= size * 1.6
    page = pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
                                           Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
                                           Contents=pdf.make_stream("\n".join(ops).encode())))
    pdf.pages.append(page)
    pdf.save(path)


class TaggingTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.src = self.dir / "doc.pdf"
        make_pdf(self.src, [(20, "Annual Report"), (11, "This is the first paragraph."),
                            (11, "Page 1")])

    def test_words_in_page_space(self):
        words = pdfpage.open_pdf(self.src)[0].words()
        self.assertEqual([w[4] for w in words][:2], ["Annual", "Report"])
        self.assertLess(words[0][1], words[2][1])  # top of page first: y grows downward

    def test_tag_from_saved_reading(self):
        runs = self.dir / "pages"
        runs.mkdir()
        reading = [{"role": "H1", "text": "Annual Report"},
                   {"role": "P", "text": "This is the first paragraph."},
                   {"role": "Artifact", "text": "Page 1"}]
        (runs / "doc_p1.json").write_text(json.dumps({"content": json.dumps({"doc_title": "Annual Report", "elements": reading})}))
        out = self.dir / "out.pdf"
        tag.main([str(self.src), str(runs), str(out)])
        items = readback.walk(str(out))
        roles = [(i["role"], i["text"]) for i in items]
        self.assertIn(("H1", "Annual Report"), roles)
        self.assertIn(("P", "This is the first paragraph."), roles)
        self.assertFalse(any("Page 1" in t for _, t in roles))  # the footer is an artifact
        with pikepdf.open(out) as p:
            self.assertTrue(p.Root.MarkInfo.Marked)
            self.assertEqual(str(p.Root.Lang), "en-US")

    def test_invisible_text_layer_extracts(self):
        with pikepdf.open(self.src) as pdf:
            rd = pdfpage.open_pdf(self.src)
            w = pdfpage.InvisibleText(pdf, tag.FONT)
            w.write(pdf.pages[0], rd[0], [(pdfpage.Rect(72, 400, 400, 430), "Café naïve résumé")])
            w.finish()
            pdf.save(self.dir / "layer.pdf")
        text = pdfpage.open_pdf(self.dir / "layer.pdf")[0].text()
        self.assertIn("Café naïve résumé", text)


if __name__ == "__main__":
    unittest.main()


def test_cut_off_reply_keeps_whole_elements():
    """A model that loops on leader dots until the token limit leaves broken JSON: keep the
    elements written out whole, drop the one cut off."""
    from pdfua import post, run_vlm
    c = '{"doc_title":"Form X","elements":[{"role":"H1","text":"Form X"},{"role":"P","text":"a"},{"role":"P","text":"b . . . . . . .'
    title, els = post.load(c)
    assert title == "Form X" and [e["text"] for e in els] == ["Form X", "a"]
    assert run_vlm.parse(c, salvage=False) is None and len(run_vlm.parse(c)) == 2
