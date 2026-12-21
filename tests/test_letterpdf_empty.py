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


def test_an_empty_letter_is_refused(letters):
    job = make_job()
    coverletter._save_letter(job, "Dear team,")
    assert letterpdf.render_letter_pdf(job, {}).exists()

    coverletter._save_letter(job, "  \n\n ")
    with pytest.raises(letterpdf.LetterPDFError, match="no text"):
        letterpdf.render_letter_pdf(job, {})
