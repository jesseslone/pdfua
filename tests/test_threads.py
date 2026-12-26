"""PDFium is not thread-safe, and files are worked on in parallel."""
import gc
import threading

import pikepdf

from pdfua import pdfpage


def test_a_document_nobody_closed_waits_for_its_turn_to_be_closed(tmp_path):
    """Python closes a forgotten document on whatever thread is running; done while another thread
    was inside PDFium, that ended the whole run."""
    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.save(tmp_path / "a.pdf")
    held = [pdfpage.open_pdf(tmp_path / "a.pdf")]
    held[0][0].text()
    closed = threading.Event()

    def forget():
        held.clear()
        gc.collect()
        closed.set()
    t = threading.Thread(target=forget)
    with pdfpage._LOCK:  # as if a page were being read here
        t.start()
        assert not closed.wait(1.0)
    assert closed.wait(10)
    t.join()
