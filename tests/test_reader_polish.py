"""Regression tests for Phase 1-3 AgyPDF reader, security, caching, and reload fixes."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QColor, QImage, QPainter, QPdfWriter
from PyQt6.QtWidgets import QApplication

from agypdf.annotations import CanvasImage, DeckPage, DocumentSession
from agypdf.latex_stamp import _render_via_pdflatex
from agypdf.pdf_engine import extract_page_text, extract_pdf_toc, search_pdf_text

_APP = QApplication.instance() or QApplication([])


def _make_sample_pdf(path: Path, text: str = "Quantum Chemistry Benzene") -> None:
    writer = QPdfWriter(str(path))
    painter = QPainter(writer)
    painter.setPen(QColor("#000000"))
    painter.drawText(100, 100, text)
    painter.end()


def test_pdf_search_toc_and_page_text(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    _make_sample_pdf(pdf, "Quantum Chemistry Benzene")
    txt = extract_page_text(pdf, 0)
    assert "Quantum" in txt
    hits = search_pdf_text(pdf, "Benzene")
    assert len(hits) >= 1
    assert hits[0][0] == 0
    toc = extract_pdf_toc(pdf)
    assert isinstance(toc, list)


def test_canvas_image_qimage_cache() -> None:
    img = QImage(16, 16, QImage.Format.Format_RGBA8888)
    img.fill(QColor("#ff0000"))
    cimg = CanvasImage.from_qimage(img)
    first = cimg.to_qimage()
    second = cimg.to_qimage()
    assert not first.isNull()
    assert first is second


def test_latex_stamp_rejects_forbidden_primitives() -> None:
    assert _render_via_pdflatex(r"\write18{id}", "#000000", 150) is None
    assert _render_via_pdflatex(r"\input{/etc/passwd}", "#000000", 150) is None


def test_beamer_reload_preserves_followers_on_unannotated_slide() -> None:
    img1 = QImage(64, 48, QImage.Format.Format_RGB32)
    img1.fill(QColor("#112233"))
    img2 = QImage(64, 48, QImage.Format.Format_RGB32)
    img2.fill(QColor("#445566"))

    slide = DeckPage(kind="pdf", pdf_page_index=0, content_hash="old_hash")
    follower = DeckPage(kind="chalkboard")
    sess = DocumentSession()
    sess.pages = [slide, follower]
    report = sess.reload_pdf_pages([img2])
    assert report.edited_preserved == 1
    assert len(sess.pages) == 2
    assert sess.pages[1].kind == "chalkboard"


def test_save_sidecar_handles_oserror_gracefully(tmp_path: Path) -> None:
    sess = DocumentSession()
    sess.pages = [DeckPage(kind="chalkboard")]
    # Directory path passed as file target triggers IsADirectoryError (subclass of OSError)
    bad_target = tmp_path / "dir_target"
    bad_target.mkdir()
    assert sess.save_sidecar(bad_target) is None
