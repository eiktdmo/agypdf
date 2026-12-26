"""Automated offscreen tests for AgyPDF (vault, DOI/BibTeX, Wacom ink, annotated PDF export, UI, IPC)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from PyQt6.QtCore import QMarginsF, QSizeF, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPdfWriter
from PyQt6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agypdf.ipc import AGYPDF_IPC, send_ipc
from agypdf.main_window import AgyPdfMainWindow
from agypdf.pdf_engine import (
    export_annotated_pdf,
    extract_doi,
    extract_metadata,
    format_bibtex,
    make_cite_key,
    render_pdf_pages,
)
from agypdf.vault import LiteratureVault
from agypdf.wacom_overlay import PageStroke


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    return app


def _make_sample_pdf(path: Path, pages_text: list[str]) -> Path:
    writer = QPdfWriter(str(path))
    writer.setResolution(120)
    layout = QPageLayout(QPageSize(QSizeF(160, 110), QPageSize.Unit.Millimeter), QPageLayout.Orientation.Portrait, QMarginsF(8, 8, 8, 8))
    writer.setPageLayout(layout)
    painter = QPainter(writer)
    painter.setFont(QFont("Sans", 14))
    painter.setPen(QColor("#111111"))
    for i, text in enumerate(pages_text):
        if i > 0:
            writer.newPage()
        painter.drawText(40, 80, text)
    painter.end()
    return path


def test_doi_and_bibtex_helpers():
    assert extract_doi("See DOI: 10.1021/acs.jctc.5c00123. for details") == "10.1021/acs.jctc.5c00123"
    key = make_cite_key("Ortega, A.; Reyes, A.", "2025", "Nuclear-Electronic Orbital Dynamics", "paper")
    assert key == "Ortega2025Nuclear"
    bib = format_bibtex(key, "Nuclear-Electronic Orbital Dynamics", "Ortega, A.", "2025", "10.1021/acs.jctc.5c00123")
    assert "@article{Ortega2025Nuclear," in bib
    assert "10.1021/acs.jctc.5c00123" in bib


def test_vault_index_fts_search_and_bibtex_export(qapp, tmp_path: Path):
    pdf1 = _make_sample_pdf(
        tmp_path / "neo_dft_2025.pdf",
        ["Nuclear-Electronic Orbital Density Functional Theory\nDOI: 10.1063/5.0123456\n2025"],
    )
    pdf2 = _make_sample_pdf(
        tmp_path / "cisplatin_symmetry_2024.pdf",
        ["Cisplatin Point Group Symmetry and IR Vibrations\n2024"],
    )

    vault = LiteratureVault(tmp_path / "vault.db")
    try:
        n = vault.index_directory(tmp_path)
        assert n == 2

        rec1 = vault.get_by_path(pdf1)
        assert rec1 is not None
        vault.update_metadata(
            rec1.id,
            title="Nuclear-Electronic Orbital DFT",
            authors="Ortega, A.",
            year="2025",
            doi="10.1063/5.0123456",
            tags="neo, quantum-chem",
            notes="Key benchmark for newBRORSEN",
            linked_calc_dir=str(tmp_path),
            linked_molecule=str(tmp_path / "water.xyz"),
        )

        hits = vault.search("newBRORSEN")
        assert len(hits) == 1
        assert hits[0].id == rec1.id

        tag_hits = vault.search("", tag="neo")
        assert len(tag_hits) == 1

        bib_file = tmp_path / "refs.bib"
        assert vault.append_to_bib_file(hits[0], bib_file) is True
        assert vault.append_to_bib_file(hits[0], bib_file) is False  # idempotent
        assert "10.1063/5.0123456" in bib_file.read_text(encoding="utf-8")
        assert vault.get_by_path(pdf2) is not None
    finally:
        vault.close()


def test_pdf_render_wacom_strokes_and_annotated_export(qapp, tmp_path: Path):
    pdf_path = _make_sample_pdf(tmp_path / "slides.pdf", ["Slide 1: Molecular Orbitals", "Slide 2: Character Tables"])
    pages = render_pdf_pages(pdf_path, dpi=100)
    assert len(pages) == 2
    assert pages[0].width() > 100

    out_pdf = tmp_path / "slides_annotated.pdf"
    strokes = {
        0: [{"tool": "pen", "color": "#ef4444", "width": 3.0, "points": [(0.1, 0.2, 0.8), (0.6, 0.5, 0.9)]}],
        1: [{"tool": "highlighter", "color": "#facc15", "width": 4.0, "points": [(0.2, 0.3, 0.7), (0.8, 0.3, 0.7)]}],
    }
    exported = export_annotated_pdf(pages, strokes, out_pdf, dpi=100)
    assert exported.is_file()
    assert exported.stat().st_size > 500
    re_rendered = render_pdf_pages(exported, dpi=90)
    assert len(re_rendered) == 2


def test_main_window_presenter_compare_and_theme(qapp, tmp_path: Path):
    pdf1 = _make_sample_pdf(tmp_path / "deck.pdf", ["Slide One", "Slide Two"])
    pdf2 = _make_sample_pdf(tmp_path / "reviewer.pdf", ["Reviewer Comment 1"])

    vault = LiteratureVault(tmp_path / "ui_vault.db")
    win = AgyPdfMainWindow(vault=vault, start_ipc=True)
    try:
        assert win.open_pdf(pdf1) is True
        assert len(win._pages) == 2

        # Side-by-side compare mode
        assert win.open_compare_pdf(pdf2) is True
        assert not win.compare_wrap.isHidden()
        win.close_compare_view()
        assert win.compare_wrap.isHidden()

        # Wacom per-page stroke persistence
        win.overlay.set_drawing_enabled(True)
        assert win.overlay.is_drawing_enabled() is True
        win.overlay.add_programmatic_stroke(0, PageStroke("pen", "#38bdf8", 3.0, [(0.1, 0.1, 0.7), (0.4, 0.4, 0.8)]))
        win.step_page(1)
        assert win._current_page_idx == 1
        assert 0 in win.overlay.export_strokes_dict()
        win.overlay.set_drawing_enabled(False)

        # Annotated PDF export from main window
        annotated = win.export_current_annotated_pdf(tmp_path / "exported_deck.pdf")
        assert annotated is not None and annotated.is_file()

        # Presenter console
        pres = win.launch_presenter()
        assert pres is not None
        assert pres._current_idx == win._current_page_idx
        pres.next_slide()
        assert pres._current_idx == 1
        pres_out = pres.export_lecture_pdf(tmp_path / "lecture_out.pdf")
        assert pres_out is not None and pres_out.is_file()
        pres.close()

        # Theme toggle
        was_dark = win._dark_mode
        win.toggle_theme()
        assert win._dark_mode is (not was_dark)

        # IPC round-trip (search + show)
        assert send_ipc(AGYPDF_IPC, {"action": "search", "query": "Slide"}) is True
        assert send_ipc(AGYPDF_IPC, {"action": "show"}) is True
        qapp.processEvents()
    finally:
        win.close()


def test_single_instance_show_and_new_window_flag():
    from unittest.mock import patch

    import agypdf.__main__ as agypdf_main

    with patch("agypdf.ipc.send_ipc", return_value=True) as mock_send:
        assert agypdf_main.main([]) == 0
        mock_send.assert_called_once_with(AGYPDF_IPC, {"action": "show"})
