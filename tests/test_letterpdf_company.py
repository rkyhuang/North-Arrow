from __future__ import annotations

import pytest
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase import pdfmetrics

import letterpdf
from conftest import make_job


@pytest.fixture
def fonts():
    """Stands in for the Windows-only fonts."""
    for name in letterpdf._FONT_FILES:
        pdfmetrics.registerFont(pdfmetrics.Font(name, "Helvetica", "WinAnsiEncoding"))
        pdfmetrics.registerFontFamily(name, name, name, name, name)


@pytest.mark.parametrize("company, full_size", [
    ("Example Studio", True),
    ("The Example Regional Partnership for Sustainable Transportation, Housing and Public Space Planning in British Columbia", False),
])
def test_company_name_stays_inside_the_margins(fonts, company, full_size):
    drawn = {}

    class Recorder(Canvas):
        def drawString(self, x, y, text, *args, **kwargs):
            drawn[text] = (x + self.stringWidth(text, self._fontname, self._fontsize), self._fontsize)

    letterpdf._draw_header(Recorder("unused.pdf"), make_job(company=company), {"name": "S"}, "2026-01-01")
    right_edge, size = drawn[company]
    assert right_edge <= letterpdf._PAGE_W - letterpdf._MARGIN + 0.01
    assert (size == letterpdf._TEXT_SIZE) is full_size
