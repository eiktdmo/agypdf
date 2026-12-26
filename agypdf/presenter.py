"""True Dual-Screen Classroom Cockpit: AudienceProjectorWindow + PresenterConsoleWindow."""

from __future__ import annotations

import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .annotations import (
    DocumentSession,
    paint_board_annotations,
    paint_synthetic_background,
)
from .canvas import LecturePageCanvas, OverlayCompatAdapter
from .ipc import focus_in_agymol, open_in_agymol
from .latex_stamp import LatexStampDialog
from .pdf_engine import export_session_pdf
from .sync_and_ecosystem import AgymolSnapshotBridge


class AudienceProjectorWindow(QWidget):
    """Clean audience/projector window: zero toolbars, zero notes, live ink + laser + blackout."""

    def __init__(
        self,
        session: DocumentSession,
        pdf_images: list[QImage],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("AgyPDF Projector View")
        self.resize(1024, 640)
        self.session = session
        self._pdf_images = list(pdf_images)
        self._current_idx = 0
        self._blackout = False
        self._whiteout = False
        self._curtain_ratio: float | None = None
        self._laser_trail: list[tuple[str, float, float, float]] = []

    def set_pdf_images(self, images: list[QImage]) -> None:
        self._pdf_images = list(images)
        self.update()

    def set_page_index(self, idx: int) -> None:
        self._current_idx = max(0, min(int(idx), max(0, len(self.session.pages) - 1)))
        self.update()

    def set_blackout(self, enabled: bool) -> None:
        self._blackout = bool(enabled)
        if enabled:
            self._whiteout = False
        self.update()

    def set_whiteout(self, enabled: bool) -> None:
        self._whiteout = bool(enabled)
        if enabled:
            self._blackout = False
        self.update()

    def set_curtain_ratio(self, ratio: float | None) -> None:
        self._curtain_ratio = None if ratio is None else max(0.0, min(1.0, float(ratio)))
        self.update()

    def set_laser_trail(self, trail: list[tuple[str, float, float, float]]) -> None:
        self._laser_trail = list(trail)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._blackout:
            painter.fillRect(self.rect(), QColor("#000000"))
            painter.end()
            return
        if self._whiteout:
            painter.fillRect(self.rect(), QColor("#ffffff"))
            painter.end()
            return

        painter.fillRect(self.rect(), QColor("#0f1215"))
        if not (0 <= self._current_idx < len(self.session.pages)):
            painter.end()
            return
        page = self.session.pages[self._current_idx]
        ar = max(0.4, min(3.0, float(page.aspect_ratio or 1.6)))
        show_split = bool(page.split_active and not page.private_derivation)

        avail_w = max(80.0, float(self.width()) - 16.0)
        avail_h = max(80.0, float(self.height()) - 16.0)
        if show_split:
            gap = 8.0
            half_w = (avail_w - gap) * 0.5
            h = half_w / ar
            if h > avail_h:
                h = avail_h
                w = h * ar
            else:
                w = half_w
            left = (float(self.width()) - (w * 2 + gap)) * 0.5
            top = (float(self.height()) - h) * 0.5
            primary = QRectF(left, top, w, h)
            split = QRectF(left + w + gap, top, w, h)
        else:
            if avail_w / avail_h > ar:
                h = avail_h
                w = h * ar
            else:
                w = avail_w
                h = w / ar
            left = (float(self.width()) - w) * 0.5
            top = (float(self.height()) - h) * 0.5
            primary = QRectF(left, top, w, h)
            split = None

        if page.kind == "pdf" and page.pdf_page_index is not None and 0 <= page.pdf_page_index < len(self._pdf_images):
            painter.drawImage(primary, self._pdf_images[page.pdf_page_index])
        else:
            paint_synthetic_background(painter, primary, page.kind, printable_mode=False)
        paint_board_annotations(painter, primary, page.strokes, page.stamps, page.images)

        if split is not None:
            paint_synthetic_background(painter, split, page.split_bg, printable_mode=False)
            paint_board_annotations(painter, split, page.split_strokes, page.split_stamps, page.split_images)
            painter.setPen(QPen(QColor("#3daee9"), 2.0))
            painter.drawLine(QPointF(primary.right() + 4.0, primary.top()), QPointF(primary.right() + 4.0, primary.bottom()))

        # Fading laser pointer mirrored from presenter console
        if self._laser_trail:
            now = time.monotonic()
            for side, nx, ny, ts in self._laser_trail:
                if side == "split" and split is None:
                    continue
                rect = split if side == "split" else primary
                age = max(0.0, now - ts)
                alpha = int(255 * max(0.0, 1.0 - age / 1.4))
                if alpha <= 5:
                    continue
                pt = QPointF(rect.left() + nx * rect.width(), rect.top() + ny * rect.height())
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(239, 68, 68, alpha))
                r = 5.0 + 4.0 * max(0.0, 1.0 - age / 1.4)
                painter.drawEllipse(pt, r, r)

        if self._curtain_ratio is not None and self._curtain_ratio < 1.0:
            y = float(self.height()) * self._curtain_ratio
            painter.fillRect(QRectF(0, y, float(self.width()), float(self.height()) - y), QColor("#000000"))

        painter.end()


class PresenterConsoleWindow(QMainWindow):
    """Dual-screen classroom cockpit with live Wacom ink, split board, notes, timer & projector sync."""

    slide_changed = pyqtSignal(int)

    def __init__(
        self,
        page_images: list[QImage],
        pdf_path: Path | None = None,
        linked_molecule: str = "",
        parent: QWidget | None = None,
        *,
        session: DocumentSession | None = None,
        original_pdf_images: list[QImage] | None = None,
        start_index: int = 0,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"AgyPDF Presenter Cockpit — {pdf_path.name if pdf_path else 'Slides'}")
        self.resize(1280, 760)
        self._images = list(page_images)
        self._original_images = list(original_pdf_images) if original_pdf_images is not None else list(page_images)
        self._pdf_path = pdf_path
        self._linked_molecule = linked_molecule
        self._elapsed_sec = 0

        if session is None:
            self.session = DocumentSession()
            if pdf_path is not None:
                self.session.init_from_pdf(pdf_path, self._images)
            else:
                self.session.pdf_path = None
                self.session.init_from_pdf(Path("slides.pdf"), self._images)
        else:
            self.session = session

        self._current_idx = max(0, min(start_index, max(0, len(self.session.pages) - 1)))
        self.projector: AudienceProjectorWindow | None = None
        self._mol_bridge = AgymolSnapshotBridge(self)
        self._mol_bridge.snapshot_ready.connect(self._on_mol_snapshot_ready)
        self._mol_bridge.snapshot_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))

        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self._render_current()

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        # Top control bar
        top = QHBoxLayout()
        self.lbl_slide = QLabel("Slide 1 / 1")
        self.lbl_slide.setStyleSheet("font-weight: bold; font-size: 11pt;")
        top.addWidget(self.lbl_slide)

        for label, cb in (("←", self.prev_slide), ("→", self.next_slide)):
            b = QPushButton(label)
            b.setFixedWidth(36)
            b.clicked.connect(cb)
            top.addWidget(b)

        self.btn_ink = QPushButton("Mouse Ink (F8)")
        self.btn_ink.setCheckable(True)
        self.btn_ink.clicked.connect(lambda checked: self.canvas.set_drawing_enabled(checked))
        top.addWidget(self.btn_ink)

        for slot, txt in ((1, "1 Pen"), (2, "2 Red"), (3, "3 Cyan"), (4, "4 Hi"), (5, "5 Erase"), (6, "6 Laser")):
            b = QPushButton(txt)
            b.clicked.connect(lambda _c=False, s=slot: self.canvas.select_slot(s))
            top.addWidget(b)

        btn_lasso = QPushButton("Lasso (S)")
        btn_lasso.clicked.connect(lambda: self.canvas.set_tool("lasso"))
        top.addWidget(btn_lasso)

        btn_stamps = QToolButton()
        btn_stamps.setText("Chem ▾")
        btn_stamps.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(btn_stamps)
        for label, kind in (
            ("MO Energy Diagram", "mo_diagram"),
            ("Reaction Coordinate", "reaction_coord"),
            ("Axes (x/y)", "axes"),
            ("p-Orbital (+/-)", "orbital_p"),
            ("d-Orbital", "orbital_d"),
            ("Symmetry Axis", "symmetry_axis"),
            ("Curly Arrow", "curly_arrow"),
        ):
            act = menu.addAction(label)
            act.triggered.connect(lambda _c=False, k=kind: self.canvas.add_chem_stamp(k))
        btn_stamps.setMenu(menu)
        top.addWidget(btn_stamps)

        btn_latex = QPushButton("LaTeX")
        btn_latex.clicked.connect(self._insert_latex_stamp)
        top.addWidget(btn_latex)

        self.btn_split = QPushButton("Split Board")
        self.btn_split.setCheckable(True)
        self.btn_split.clicked.connect(self.toggle_split_board)
        top.addWidget(self.btn_split)

        btn_add_board = QPushButton("+ Board")
        btn_add_board.clicked.connect(self.insert_chalkboard_after)
        top.addWidget(btn_add_board)

        btn_snap_mol = QPushButton("Snap agymol")
        btn_snap_mol.clicked.connect(self.snap_from_agymol)
        top.addWidget(btn_snap_mol)

        self.btn_mol = QPushButton("agymol (M)")
        self.btn_mol.clicked.connect(self._open_linked_molecule)
        top.addWidget(self.btn_mol)

        top.addStretch(1)
        self.lbl_timer = QLabel("00:00")
        self.lbl_timer.setStyleSheet("font-family: monospace; font-size: 12pt; font-weight: bold;")
        top.addWidget(self.lbl_timer)
        self.btn_timer = QPushButton("Pause")
        self.btn_timer.clicked.connect(self._toggle_timer)
        top.addWidget(self.btn_timer)
        outer.addLayout(top)

        # Main splitter: Interactive Canvas (left) + Next Slide / Filmstrip / Notes / Projector (right)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.canvas = LecturePageCanvas(self.session)
        self.canvas.set_pdf_images(self._images)
        self.overlay = OverlayCompatAdapter(self.canvas)
        self.canvas.drawing_mode_changed.connect(self.btn_ink.setChecked)
        self.canvas.session_modified.connect(self._on_canvas_modified)
        self.canvas.laser_updated.connect(self._on_laser_updated)
        self.canvas.page_nav_requested.connect(self._step_by)
        splitter.addWidget(self.canvas)

        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(4, 0, 0, 0)
        rlay.setSpacing(6)

        proj_row = QHBoxLayout()
        self.btn_proj = QPushButton("Open Projector")
        self.btn_proj.setCheckable(True)
        self.btn_proj.clicked.connect(self.toggle_projector)
        proj_row.addWidget(self.btn_proj)

        self.chk_private = QCheckBox("Private Split")
        self.chk_private.setToolTip("Hide right derivation board on projector until you uncheck")
        self.chk_private.toggled.connect(self._toggle_private_derivation)
        proj_row.addWidget(self.chk_private)
        rlay.addLayout(proj_row)

        ctrl_row = QHBoxLayout()
        self.btn_black = QPushButton("Blackout (B)")
        self.btn_black.setCheckable(True)
        self.btn_black.toggled.connect(lambda c: self.projector.set_blackout(c) if self.projector else None)
        ctrl_row.addWidget(self.btn_black)

        self.btn_white = QPushButton("Whiteout (W)")
        self.btn_white.setCheckable(True)
        self.btn_white.toggled.connect(lambda c: self.projector.set_whiteout(c) if self.projector else None)
        ctrl_row.addWidget(self.btn_white)

        btn_export = QPushButton("Export PDF")
        btn_export.clicked.connect(lambda: self.export_lecture_pdf(printable_mode=True))
        ctrl_row.addWidget(btn_export)
        rlay.addLayout(ctrl_row)

        rlay.addWidget(QLabel("Next Slide"))
        self.lbl_next = QLabel("End of deck")
        self.lbl_next.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_next.setMinimumHeight(130)
        rlay.addWidget(self.lbl_next)

        rlay.addWidget(QLabel("Slides"))
        self.filmstrip = QListWidget()
        self.filmstrip.currentRowChanged.connect(self._on_filmstrip_row)
        rlay.addWidget(self.filmstrip, 1)

        rlay.addWidget(QLabel("Speaker Notes (auto-saved in sidecar)"))
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setMaximumHeight(110)
        self.notes_edit.textChanged.connect(self._save_current_note)
        rlay.addWidget(self.notes_edit)

        splitter.addWidget(right)
        splitter.setSizes([900, 340])
        outer.addWidget(splitter, 1)

    def _refresh_filmstrip(self) -> None:
        self.filmstrip.blockSignals(True)
        self.filmstrip.clear()
        for i, p in enumerate(self.session.pages):
            tag = "PDF" if p.kind == "pdf" else p.kind.capitalize()
            badges = []
            if p.split_active or p.has_split_content():
                badges.append("◫")
            if p.pinned_molecules:
                badges.append("⚛")
            suffix = (" " + "".join(badges)) if badges else ""
            self.filmstrip.addItem(QListWidgetItem(f"{i + 1}. {tag}{suffix}"))
        if 0 <= self._current_idx < self.filmstrip.count():
            self.filmstrip.setCurrentRow(self._current_idx)
        self.filmstrip.blockSignals(False)

    def _on_filmstrip_row(self, row: int) -> None:
        if 0 <= row < len(self.session.pages) and row != self._current_idx:
            self._current_idx = row
            self._render_current()

    def _on_canvas_modified(self) -> None:
        if self.projector is not None:
            self.projector.update()
        self._refresh_filmstrip()
        if not hasattr(self, "_autosave_timer"):
            self._autosave_timer = QTimer(self)
            self._autosave_timer.setSingleShot(True)
            self._autosave_timer.setInterval(800)
            self._autosave_timer.timeout.connect(self._flush_sidecar)
        self._autosave_timer.start()

    def _flush_sidecar(self) -> None:
        if self.session.pdf_path and self.session.dirty:
            self.session.save_sidecar()

    def _on_laser_updated(self, trail) -> None:
        if self.projector is not None:
            self.projector.set_laser_trail(trail)

    def _tick(self) -> None:
        self._elapsed_sec += 1
        mins, secs = divmod(self._elapsed_sec, 60)
        self.lbl_timer.setText(f"{mins:02d}:{secs:02d}")

    def _toggle_timer(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
            self.btn_timer.setText("Resume")
        else:
            self._timer.start()
            self.btn_timer.setText("Pause")

    def toggle_projector(self, checked: bool | None = None) -> AudienceProjectorWindow | None:
        want = (self.projector is None or not self.projector.isVisible()) if checked is None else bool(checked)
        if want:
            if self.projector is None:
                self.projector = AudienceProjectorWindow(self.session, self._images)
            self.projector.set_pdf_images(self._images)
            self.projector.set_page_index(self._current_idx)
            screens = QGuiApplication.screens()
            if len(screens) > 1:
                my_screen = self.screen()
                other_screens = [s for s in screens if s != my_screen]
                target_screen = other_screens[0] if other_screens else screens[-1]
                self.projector.setGeometry(target_screen.geometry())
                self.projector.showFullScreen()
            else:
                self.projector.show()
            self.btn_proj.setChecked(True)
            self.btn_proj.setText("Close Projector")
            return self.projector
        if self.projector is not None:
            self.projector.close()
        self.btn_proj.setChecked(False)
        self.btn_proj.setText("Open Projector")
        return None

    def _toggle_private_derivation(self, checked: bool) -> None:
        page = self.canvas.current_page()
        if page is not None:
            page.private_derivation = bool(checked)
            self.session.dirty = True
            if self.projector is not None:
                self.projector.update()

    def toggle_split_board(self) -> None:
        page = self.canvas.current_page()
        if page is None:
            return
        page.split_active = not page.split_active
        self.btn_split.setChecked(page.split_active)
        self.session.dirty = True
        self.canvas.update()
        if self.projector is not None:
            self.projector.update()
        self._refresh_filmstrip()

    def insert_chalkboard_after(self) -> None:
        new_idx = self.session.insert_synthetic_page(self._current_idx, "chalkboard")
        self._current_idx = new_idx
        self._render_current()

    def _insert_latex_stamp(self) -> None:
        page = self.canvas.current_page()
        default_col = "#ffffff" if (page and page.kind == "chalkboard") else "#111827"
        dlg = LatexStampDialog(default_color=default_col, parent=self)
        if dlg.exec():
            img = dlg.render_final()
            if not img.isNull():
                self.canvas.add_canvas_image(img, kind="latex_math", source_meta=dlg.expression())

    def snap_from_agymol(self) -> None:
        page = self.canvas.current_page()
        mol = (page.pinned_molecules[0] if page and page.pinned_molecules else self._linked_molecule) or ""
        self._mol_bridge.request_snapshot(mol_path=mol)

    def _on_mol_snapshot_ready(self, img: QImage, mol_path: str) -> None:
        self.canvas.add_canvas_image(img, kind="agymol_snap", source_meta=mol_path)
        self.statusBar().showMessage("Stamped 3D snapshot from agymol", 3000)

    def _save_current_note(self) -> None:
        page = self.canvas.current_page()
        if page is not None:
            page.speaker_notes = self.notes_edit.toPlainText()
            self.session.dirty = True

    def _open_linked_molecule(self) -> None:
        page = self.canvas.current_page()
        mol = (page.pinned_molecules[0] if page and page.pinned_molecules else self._linked_molecule) or ""
        if mol:
            focus_in_agymol(mol)
        else:
            self.statusBar().showMessage("No molecule pinned to this slide or paper.", 3000)

    def _render_current(self) -> None:
        n = len(self.session.pages)
        if n == 0:
            self.lbl_slide.setText("Slide 0 / 0")
            self.lbl_next.setText("End of deck")
            return
        self._current_idx = max(0, min(self._current_idx, n - 1))
        self.lbl_slide.setText(f"Slide {self._current_idx + 1} / {n}")
        self.canvas.set_current_index(self._current_idx)
        page = self.session.pages[self._current_idx]
        self.btn_split.setChecked(page.split_active)
        self.chk_private.blockSignals(True)
        self.chk_private.setChecked(page.private_derivation)
        self.chk_private.blockSignals(False)

        if self._current_idx + 1 < n:
            np = self.session.pages[self._current_idx + 1]
            if np.kind == "pdf" and np.pdf_page_index is not None and 0 <= np.pdf_page_index < len(self._images):
                pix = QPixmap.fromImage(self._images[np.pdf_page_index]).scaled(
                    260, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
                self.lbl_next.setPixmap(pix)
            else:
                self.lbl_next.setPixmap(QPixmap())
                self.lbl_next.setText(f"Next: {np.kind.capitalize()} board")
        else:
            self.lbl_next.setPixmap(QPixmap())
            self.lbl_next.setText("End of deck")

        self.notes_edit.blockSignals(True)
        self.notes_edit.setPlainText(page.speaker_notes)
        self.notes_edit.blockSignals(False)

        if self.projector is not None:
            self.projector.set_page_index(self._current_idx)
        self._refresh_filmstrip()
        self.slide_changed.emit(self._current_idx)

    def _step_by(self, delta: int) -> None:
        if delta > 0:
            self.next_slide()
        elif delta < 0:
            self.prev_slide()

    def next_slide(self) -> None:
        if self._current_idx + 1 < len(self.session.pages):
            self._current_idx += 1
            self._render_current()

    def prev_slide(self) -> None:
        if self._current_idx > 0:
            self._current_idx -= 1
            self._render_current()

    def export_lecture_pdf(self, target_path: Path | None = None, printable_mode: bool = True) -> Path | None:
        if not self.session.pages:
            return None
        interactive = target_path is None
        if target_path is None:
            default_name = f"{self._pdf_path.stem}_annotated.pdf" if self._pdf_path else "lecture_annotated.pdf"
            out, _ = QFileDialog.getSaveFileName(self, "Export Annotated Student PDF", default_name, "PDF (*.pdf)")
            if not out:
                return None
            target_path = Path(out)
        exported = export_session_pdf(
            self.session,
            self._original_images,
            target_path,
            printable_mode=printable_mode,
        )
        if interactive and self.isVisible():
            QMessageBox.information(self, "Export Complete", f"Saved printable student slides to:\n{exported}")
        return exported

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown, Qt.Key.Key_Space):
            self.next_slide()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp, Qt.Key.Key_Backspace):
            self.prev_slide()
        elif key == Qt.Key.Key_F8:
            self.canvas.toggle_drawing()
        elif key == Qt.Key.Key_F11:
            self.setWindowState(self.windowState() ^ Qt.WindowState.WindowFullScreen)
        elif key == Qt.Key.Key_B:
            self.btn_black.toggle()
        elif key == Qt.Key.Key_W:
            self.btn_white.toggle()
        elif key == Qt.Key.Key_L and not (mods & Qt.KeyboardModifier.ControlModifier):
            self.canvas.select_slot(6)
        elif key == Qt.Key.Key_S and not (mods & Qt.KeyboardModifier.ControlModifier):
            self.canvas.set_tool("lasso")
        elif key == Qt.Key.Key_M:
            self._open_linked_molecule()
        elif Qt.Key.Key_1 <= key <= Qt.Key.Key_6 and not (mods & Qt.KeyboardModifier.ControlModifier):
            self.canvas.select_slot(key - Qt.Key.Key_0)
        elif key == Qt.Key.Key_D and (mods & Qt.KeyboardModifier.ControlModifier) and (mods & Qt.KeyboardModifier.ShiftModifier):
            self.toggle_split_board()
        elif key == Qt.Key.Key_N and (mods & Qt.KeyboardModifier.ControlModifier) and (mods & Qt.KeyboardModifier.ShiftModifier):
            self.insert_chalkboard_after()
        elif key == Qt.Key.Key_Escape and self.isFullScreen():
            self.showNormal()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        if self.projector is not None:
            self.projector.close()
        super().closeEvent(event)
