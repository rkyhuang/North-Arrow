from __future__ import annotations

import pytest
from reportlab.pdfbase import pdfmetrics

import coverletter
import letterpdf
from conftest import make_job


@pytest.fixture
def letters(tmp_path, monkeypatch):
    """Saves letters to a temporary folder and stands in for the Windows-only fonts."""
    for name in letterpdf._FONT_FILES:
        pdfmetrics.registerFont(pdfmetrics.Font(name, "Helvetica", "WinAnsiEncoding"))
        pdfmetrics.registerFontFamily(name, name, name, name, name)
    monkeypatch.setattr(letterpdf, "_registered", True)
    monkeypatch.setattr(letterpdf, "_PDF_DIR", tmp_path / "pdf")
    monkeypatch.setattr(coverletter, "_OUT_DIR", tmp_path)


def test_only_the_first_page_gets_the_header(letters, monkeypatch):
    headers, footers = [], []
    draw_header, draw_footer = letterpdf._draw_header, letterpdf._draw_footer

    def header(c, *args):
        headers.append((c, c.getPageNumber()))
        return draw_header(c, *args)

    def footer(c):
        footers.append((c, c.getPageNumber()))
        draw_footer(c)

    monkeypatch.setattr(letterpdf, "_draw_header", header)
    monkeypatch.setattr(letterpdf, "_draw_footer", footer)
    job = make_job()
    coverletter._save_letter(job, "\n\n".join(["A sentence about the work. " * 12] * 14))
    letterpdf.render_letter_pdf(job, {"letterhead": {"name": "Sam Example"}})

    page_canvas = footers[0][0]
    assert [page for _, page in footers] == [1, 2]
    # The header is also drawn once on a scratch canvas to measure it.
    assert [page for c, page in headers if c is page_canvas] == [1]
