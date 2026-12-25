"""Comprehensive offscreen tests for AgyPDF v0.2.0 Teaching Studio."""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import pytest
from PyQt6.QtCore import QMarginsF, QSizeF
from PyQt6.QtGui import QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPdfWriter
from PyQt6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agypdf.annotations import (
    CanvasImage,
    ChemStamp,
    DocumentSession,
    InkStroke,
    recognize_and_snap_shape,
    remap_color_for_print,
    remap_image_for_print,
    smooth_stroke_points,
)
from agypdf.latex_stamp import render_latex_to_qimage
from agypdf.main_window import AgyPdfMainWindow
from agypdf.pdf_engine import export_session_pdf, render_pdf_pages
from agypdf.presenter import PresenterConsoleWindow
from agypdf.sync_and_ecosystem import resolve_tex_source
from agypdf.vault import LiteratureVault


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _make_pdf(path: Path, pages_text: list[str]) -> Path:
    writer = QPdfWriter(str(path))
    writer.setResolution(120)
    layout = QPageLayout(QPageSize(QSizeF(160, 100), QPageSize.Unit.Millimeter), QPageLayout.Orientation.Portrait, QMarginsF(6, 6, 6, 6))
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


def _make_test_image(w: int = 80, h: int = 60, color: str = "#38bdf8") -> QImage:
    img = QImage(w, h, QImage.Format.Format_RGBA8888)
    img.fill(QColor(color))
    return img


def test_sidecar_roundtrip_and_page_hash_reload(qapp, tmp_path: Path):
    pdf = _make_pdf(tmp_path / "lec.pdf", ["Intro: Quantum States", "Harmonic Oscillator"])
    imgs = render_pdf_pages(pdf, dpi=90)
    texts = ["Intro: Quantum States", "Harmonic Oscillator"]

    sess = DocumentSession()
    sess.init_from_pdf(pdf, imgs, texts)
    sess.pages[1].strokes.append(InkStroke("pen", "#ffffff", 3.0, [(0.1, 0.2, 0.8), (0.5, 0.5, 0.9)]))
    sess.pages[1].stamps.append(ChemStamp("mo_diagram", 0.2, 0.2, 0.3, 0.3, "#38bdf8"))
    sess.pages[1].images.append(CanvasImage.from_qimage(_make_test_image(), kind="agymol_snap", source_meta="h2o.xyz"))
    sess.pages[1].speaker_notes = "Derive zero-point energy"
    sess.pages[1].pinned_molecules.append("/tmp/h2o.xyz")
    sess.pages[1].split_active = True
    sess.pages[1].split_strokes.append(InkStroke("pen", "#facc15", 2.5, [(0.2, 0.2, 0.7), (0.8, 0.6, 0.7)]))
    sess.insert_synthetic_page(1, "chalkboard")

    sidecar = sess.save_sidecar()
    assert sidecar is not None and sidecar.is_file()

    # Load into fresh session and verify all fields survive
    sess2 = DocumentSession()
    assert sess2.load_sidecar(sidecar) is True
    assert len(sess2.pages) == 3
    assert sess2.pages[1].speaker_notes == "Derive zero-point energy"
    assert sess2.pages[1].pinned_molecules == ["/tmp/h2o.xyz"]
    assert sess2.pages[1].split_active is True
    assert len(sess2.pages[1].split_strokes) == 1
    assert sess2.pages[2].kind == "chalkboard"

    # Simulate Beamer live-reload with a NEW slide inserted at index 0
    new_texts = ["Title Banner (Inserted!)", "Intro: Quantum States", "Harmonic Oscillator"]
    new_imgs = [_make_test_image(200, 125, "#ffffff")] + imgs
    report = sess2.reload_pdf_pages(new_imgs, new_texts)
    assert report.matched_exact == 2
    assert report.shifted_count == 2
    assert report.new_pages == 1
    # Annotations on "Harmonic Oscillator" moved with its hash to index 2, keeping its chalkboard follower at 3
    assert sess2.pages[2].speaker_notes == "Derive zero-point energy"
    assert sess2.pages[2].has_split_content() is True
    assert sess2.pages[3].kind == "chalkboard"


def test_smoothing_and_shape_snap():
    pts = [(0.1, 0.1, 0.5), (0.3, 0.12, 0.7), (0.5, 0.11, 0.9), (0.7, 0.1, 0.6)]
    smooth = smooth_stroke_points(pts, 1)
    assert len(smooth) > len(pts)
    assert smooth[0] == pts[0] and smooth[-1] == pts[-1]

    # Straight line
    line_pts = [(0.1 + i * 0.05, 0.2 + i * 0.02, 0.7) for i in range(10)]
    snapped_line = recognize_and_snap_shape(line_pts)
    assert snapped_line is not None and snapped_line[0] == "line"

    # Rough circle/ellipse
    circ_pts = [
        (0.5 + 0.15 * math.cos(2 * math.pi * i / 20), 0.5 + 0.15 * math.sin(2 * math.pi * i / 20), 0.7)
        for i in range(21)
    ]
    snapped_ell = recognize_and_snap_shape(circ_pts)
    assert snapped_ell is not None and snapped_ell[0] == "ellipse"

    # Rectangle
    rect_pts = (
        [(0.2 + i * 0.04, 0.2, 0.7) for i in range(10)]
        + [(0.6, 0.2 + i * 0.04, 0.7) for i in range(10)]
        + [(0.6 - i * 0.04, 0.6, 0.7) for i in range(10)]
        + [(0.2, 0.6 - i * 0.04, 0.7) for i in range(11)]
    )
    snapped_rect = recognize_and_snap_shape(rect_pts)
    assert snapped_rect is not None and snapped_rect[0] == "rect"


def test_mo_diagram_electron_cycling_and_print_remapping(qapp):
    stamp = ChemStamp("mo_diagram", x=0.1, y=0.1, w=0.5, h=0.5)
    # Bottom bonding orbital σ is at local y=0.78, x=0.30..0.70, starts with 2 electrons
    nx = 0.1 + 0.5 * 0.50
    ny = 0.1 + 0.5 * 0.78
    assert stamp.data["levels"][3]["electrons"] == 2
    assert stamp.cycle_mo_electron(nx, ny) is True
    assert stamp.data["levels"][3]["electrons"] == 0
    assert stamp.cycle_mo_electron(nx, ny) is True
    assert stamp.data["levels"][3]["electrons"] == 1
    assert stamp.cycle_mo_electron(nx, ny) is True
    assert stamp.data["levels"][3]["electrons"] == 2

    # Smart dark-classroom -> printable student ink remapping
    assert remap_color_for_print("#ffffff", "pen") == "#111827"
    assert remap_color_for_print("#facc15", "pen") == "#b45309"
    assert remap_color_for_print("#38bdf8", "pen") == "#0369a1"
    assert remap_color_for_print("#facc15", "highlighter") == "#facc15"

    # White chalkboard LaTeX image inverts to dark ink
    white_eq = render_latex_to_qimage(r"\hat{H}\psi = E\psi", color_hex="#ffffff", dpi=140, use_pdflatex=False)
    assert not white_eq.isNull()
    printed_eq = remap_image_for_print(white_eq, "latex_math")
    assert not printed_eq.isNull()
    # Find an opaque pixel and verify it became dark
    found_dark = False
    for y in range(printed_eq.height()):
        for x in range(printed_eq.width()):
            c = printed_eq.pixelColor(x, y)
            if c.alpha() > 100 and c.red() < 50 and c.green() < 50 and c.blue() < 50:
                found_dark = True
                break
        if found_dark:
            break
    assert found_dark is True


def test_latex_stamp_pdflatex_or_fallback(qapp):
    img = render_latex_to_qimage(r"\Delta G^\ddagger = -RT\ln K", color_hex="#38bdf8", dpi=160, use_pdflatex=True)
    assert not img.isNull()
    assert img.width() > 20 and img.height() > 10


def test_split_board_export_and_dual_screen_presenter(qapp, tmp_path: Path):
    pdf = _make_pdf(tmp_path / "talk.pdf", ["Slide A", "Slide B"])
    imgs = render_pdf_pages(pdf, dpi=90)
    sess = DocumentSession()
    sess.init_from_pdf(pdf, imgs, ["Slide A", "Slide B"])
    sess.pages[0].split_active = True
    sess.pages[0].strokes.append(InkStroke("pen", "#ffffff", 3.0, [(0.1, 0.2, 0.7), (0.6, 0.2, 0.8)]))
    sess.pages[0].split_strokes.append(InkStroke("pen", "#facc15", 3.0, [(0.2, 0.3, 0.7), (0.8, 0.7, 0.8)]))
    sess.insert_synthetic_page(0, "grid")

    out_pdf = tmp_path / "student_handout.pdf"
    exported = export_session_pdf(sess, imgs, out_pdf, dpi=100, printable_mode=True, include_split_boards=True)
    assert exported.is_file()
    rendered = render_pdf_pages(exported, dpi=80)
    assert len(rendered) == 3
    # First page is paired wide landscape (slide + split board)
    assert rendered[0].width() > rendered[2].width() * 1.5

    pres = PresenterConsoleWindow(imgs, pdf_path=pdf, session=sess, original_pdf_images=imgs)
    try:
        proj = pres.toggle_projector(True)
        assert proj is not None and proj.isVisible()
        pres.chk_private.setChecked(True)
        assert sess.pages[0].private_derivation is True
        pres.btn_black.setChecked(True)
        assert proj._blackout is True
        pres.btn_white.setChecked(True)
        assert proj._whiteout is True
        pres.toggle_projector(False)
    finally:
        pres.close()


def test_resolve_tex_source_and_mainwindow_teaching_tools(qapp, tmp_path: Path):
    tex = tmp_path / "slides.tex"
    tex.write_text(
        "\\documentclass{beamer}\n"
        "\\begin{document}\n"
        "\\begin{frame}{One}\n"
        "Hi\n"
        "\\end{frame}\n"
        "\\begin{frame}{Two}\n"
        "World\n"
        "\\end{frame}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    pdf = _make_pdf(tmp_path / "slides.pdf", ["One", "Two"])
    resolved = resolve_tex_source(pdf, page_index=1)
    assert resolved is not None
    assert resolved[0] == tex.resolve()
    assert resolved[1] == 6

    vault = LiteratureVault(tmp_path / "teach.db")
    win = AgyPdfMainWindow(vault=vault, start_ipc=False)
    try:
        assert win.open_pdf(pdf) is True
        win.toggle_split_board()
        assert win.canvas.current_page().split_active is True
        win.canvas.add_chem_stamp("reaction_coord")
        assert len(win.canvas.current_page().stamps) == 1
        win.canvas.select_items_in_lasso([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)], side="primary")
        win.canvas.move_selected(0.05, 0.05)
        win.canvas.recolor_selected("#22c55e")
        assert win.canvas.current_page().stamps[0].color == "#22c55e"
        win.canvas.delete_selected()
        assert len(win.canvas.current_page().stamps) == 0
        win.canvas.undo()
        assert len(win.canvas.current_page().stamps) == 1
        win.insert_page_after("chalkboard")
        assert len(win.session.pages) == 3
        saved = win.save_sidecar_now()
        assert saved is not None and saved.is_file()
        assert win.delete_current_synthetic_page() is True
        assert len(win.session.pages) == 2
        win.toggle_classroom_fullscreen()
        assert win.isFullScreen()
        win.toggle_classroom_fullscreen()
        assert not win.isFullScreen()
    finally:
        win.close()
