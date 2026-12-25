"""Wacom / Stylus / Mouse chalkboard overlay with per-page normalized strokes."""

from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6 import QtCore, QtGui, QtWidgets


@dataclass
class PageStroke:
    tool: str  # "pen" | "highlighter"
    color: str
    width: float
    points: list[tuple[float, float, float]] = field(default_factory=list)  # (nx, ny, pressure)

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "color": self.color,
            "width": self.width,
            "points": list(self.points),
        }


class WacomAnnotationOverlay(QtWidgets.QWidget):
    """Transparent per-page ink overlay supporting Wacom QTabletEvent & mouse."""

    drawing_mode_changed = QtCore.pyqtSignal(bool)
    strokes_changed = QtCore.pyqtSignal(int)

    PALETTE = [
        ("Red", "#ef4444"),
        ("Yellow", "#facc15"),
        ("Cyan", "#38bdf8"),
        ("Green", "#22c55e"),
        ("White", "#ffffff"),
        ("Black", "#111827"),
    ]

    def __init__(self, target: QtWidgets.QWidget) -> None:
        super().__init__(target)
        self._target = target
        self._drawing_enabled = False
        self._tool = "pen"
        self._color = "#ef4444"
        self._width = 3.0
        self._page_index = 0
        self._page_strokes: dict[int, list[PageStroke]] = {}
        self._redo_map: dict[int, list[PageStroke]] = {}
        self._active_stroke: PageStroke | None = None
        self._tablet_active = False

        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TabletTracking, False)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        self._target.installEventFilter(self)
        self.setGeometry(self._target.rect())
        self.toolbar = self._build_toolbar(target)
        self.toolbar.hide()
        self.hide()

    def _build_toolbar(self, parent: QtWidgets.QWidget) -> QtWidgets.QFrame:
        bar = QtWidgets.QFrame(parent)
        bar.setObjectName("AgyPdfInkBar")
        bar.setStyleSheet(
            "QFrame#AgyPdfInkBar { background: rgba(24,28,32,235); border: 1px solid #4d545c; border-radius: 6px; }"
            "QFrame#AgyPdfInkBar QPushButton { color: #eff0f1; background: #2a2e32; border: 1px solid #4d545c; "
            "border-radius: 4px; padding: 3px 7px; font-size: 9pt; }"
            "QFrame#AgyPdfInkBar QPushButton:checked { background: #059669; border-color: #10b981; }"
        )
        lay = QtWidgets.QHBoxLayout(bar)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)

        grp = QtWidgets.QButtonGroup(bar)
        grp.setExclusive(True)
        self._tool_group = grp

        self.btn_pen = QtWidgets.QPushButton("Pen")
        self.btn_pen.setCheckable(True)
        self.btn_pen.setChecked(True)
        self.btn_pen.clicked.connect(lambda: self.set_tool("pen"))
        grp.addButton(self.btn_pen)
        lay.addWidget(self.btn_pen)

        self.btn_hi = QtWidgets.QPushButton("Highlight")
        self.btn_hi.setCheckable(True)
        self.btn_hi.clicked.connect(lambda: self.set_tool("highlighter"))
        grp.addButton(self.btn_hi)
        lay.addWidget(self.btn_hi)

        self.btn_eraser = QtWidgets.QPushButton("Eraser")
        self.btn_eraser.setCheckable(True)
        self.btn_eraser.clicked.connect(lambda: self.set_tool("eraser"))
        grp.addButton(self.btn_eraser)
        lay.addWidget(self.btn_eraser)

        for name, hex_c in self.PALETTE:
            btn = QtWidgets.QPushButton()
            btn.setToolTip(name)
            btn.setFixedSize(22, 22)
            pix = QtGui.QPixmap(14, 14)
            pix.fill(QtCore.Qt.GlobalColor.transparent)
            p = QtGui.QPainter(pix)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            p.setBrush(QtGui.QColor(hex_c))
            p.setPen(QtGui.QPen(QtGui.QColor("#cbd5e1"), 1))
            p.drawEllipse(1, 1, 12, 12)
            p.end()
            btn.setIcon(QtGui.QIcon(pix))
            btn.clicked.connect(lambda _c=False, hc=hex_c: self.set_color(hc))
            lay.addWidget(btn)

        btn_undo = QtWidgets.QPushButton("Undo")
        btn_undo.clicked.connect(self.undo)
        lay.addWidget(btn_undo)

        btn_clear = QtWidgets.QPushButton("Clear Page")
        btn_clear.clicked.connect(self.clear_current_page)
        lay.addWidget(btn_clear)

        btn_done = QtWidgets.QPushButton("Done (F8)")
        btn_done.clicked.connect(lambda: self.set_drawing_enabled(False))
        lay.addWidget(btn_done)

        bar.adjustSize()
        return bar

    def set_tool(self, tool: str) -> None:
        self._tool = tool

    def set_color(self, hex_color: str) -> None:
        self._color = hex_color

    def set_page_index(self, page_index: int) -> None:
        self._page_index = max(0, int(page_index))
        self._active_stroke = None
        if self._drawing_enabled or self._page_strokes.get(self._page_index):
            self.show()
            self.raise_()
        self.update()

    def is_drawing_enabled(self) -> bool:
        return self._drawing_enabled

    def set_drawing_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._drawing_enabled:
            return
        self._drawing_enabled = enabled
        if enabled:
            self.setGeometry(self._target.rect())
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TabletTracking, True)
            self.show()
            self.raise_()
            self._reposition_toolbar()
            self.toolbar.show()
            self.toolbar.raise_()
        else:
            self.releaseMouse()
            self._active_stroke = None
            self.hide()
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TabletTracking, False)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.toolbar.hide()
            if self._page_strokes.get(self._page_index):
                self.show()
                self.raise_()
        self.drawing_mode_changed.emit(enabled)
        self.update()

    def toggle_drawing(self) -> bool:
        self.set_drawing_enabled(not self._drawing_enabled)
        return self._drawing_enabled

    def _reposition_toolbar(self) -> None:
        self.toolbar.adjustSize()
        x = max(8, (self._target.width() - self.toolbar.width()) // 2)
        self.toolbar.move(x, 10)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self._target and event.type() == QtCore.QEvent.Type.Resize:
            self.setGeometry(self._target.rect())
            if self.toolbar.isVisible():
                self._reposition_toolbar()
        return super().eventFilter(watched, event)

    def _norm(self, pos: QtCore.QPointF) -> tuple[float, float]:
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        return (max(0.0, min(1.0, pos.x() / w)), max(0.0, min(1.0, pos.y() / h)))

    def _erase_near(self, nx: float, ny: float, radius: float = 0.025) -> None:
        strokes = self._page_strokes.get(self._page_index, [])
        if not strokes:
            return
        r2 = radius * radius
        kept = []
        changed = False
        for s in strokes:
            hit = any((px - nx) ** 2 + (py - ny) ** 2 <= r2 for px, py, _ in s.points)
            if hit:
                changed = True
            else:
                kept.append(s)
        if changed:
            self._page_strokes[self._page_index] = kept
            self.strokes_changed.emit(self._page_index)
            self.update()

    def _begin_point(self, pos: QtCore.QPointF, pressure: float, force_eraser: bool = False) -> None:
        nx, ny = self._norm(pos)
        if force_eraser or self._tool == "eraser":
            self._erase_near(nx, ny)
            return
        self._active_stroke = PageStroke(
            tool=self._tool,
            color=self._color,
            width=self._width,
            points=[(nx, ny, max(0.2, pressure))],
        )
        self.update()

    def _move_point(self, pos: QtCore.QPointF, pressure: float, force_eraser: bool = False) -> None:
        nx, ny = self._norm(pos)
        if force_eraser or self._tool == "eraser":
            self._erase_near(nx, ny)
            return
        if self._active_stroke is not None:
            self._active_stroke.points.append((nx, ny, max(0.2, pressure)))
            self.update()

    def _end_point(self) -> None:
        if self._active_stroke is not None and len(self._active_stroke.points) >= 1:
            if len(self._active_stroke.points) == 1:
                x, y, pr = self._active_stroke.points[0]
                self._active_stroke.points.append((min(1.0, x + 0.001), y, pr))
            self._page_strokes.setdefault(self._page_index, []).append(self._active_stroke)
            self._redo_map.pop(self._page_index, None)
            self._active_stroke = None
            self.strokes_changed.emit(self._page_index)
            self.update()

    def tabletEvent(self, event: QtGui.QTabletEvent) -> None:
        if not self._drawing_enabled:
            event.ignore()
            return
        is_eraser = event.pointerType() == QtGui.QPointingDevice.PointerType.Eraser
        pos = event.position()
        pr = float(event.pressure()) if event.pressure() > 0 else 0.7
        etype = event.type()
        if etype == QtCore.QEvent.Type.TabletPress:
            self._tablet_active = True
            self._begin_point(pos, pr, force_eraser=is_eraser)
        elif etype == QtCore.QEvent.Type.TabletMove and self._tablet_active:
            self._move_point(pos, pr, force_eraser=is_eraser)
        elif etype == QtCore.QEvent.Type.TabletRelease:
            self._tablet_active = False
            self._end_point()
        event.accept()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self._drawing_enabled or self._tablet_active:
            event.ignore()
            return
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._begin_point(event.position(), 0.75)
            event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self._drawing_enabled or self._tablet_active:
            event.ignore()
            return
        if event.buttons() & QtCore.Qt.MouseButton.LeftButton:
            self._move_point(event.position(), 0.75)
            event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self._drawing_enabled or self._tablet_active:
            event.ignore()
            return
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._end_point()
            event.accept()

    def undo(self) -> None:
        strokes = self._page_strokes.get(self._page_index, [])
        if strokes:
            popped = strokes.pop()
            self._redo_map.setdefault(self._page_index, []).append(popped)
            self.strokes_changed.emit(self._page_index)
            self.update()

    def clear_current_page(self) -> None:
        if self._page_index in self._page_strokes:
            self._page_strokes[self._page_index] = []
            self.strokes_changed.emit(self._page_index)
            self.update()

    def clear_all_pages(self) -> None:
        self._page_strokes.clear()
        self._redo_map.clear()
        self._active_stroke = None
        self.update()

    def export_strokes_dict(self) -> dict[int, list[dict]]:
        return {
            idx: [s.to_dict() for s in strokes]
            for idx, strokes in self._page_strokes.items()
            if strokes
        }

    def add_programmatic_stroke(self, page_index: int, stroke: PageStroke) -> None:
        """Helper for tests or loading persisted strokes."""
        self._page_strokes.setdefault(page_index, []).append(stroke)
        self.strokes_changed.emit(page_index)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        strokes = list(self._page_strokes.get(self._page_index, []))
        if self._active_stroke is not None:
            strokes.append(self._active_stroke)
        if not strokes:
            return
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        for s in strokes:
            if len(s.points) < 2:
                continue
            color = QtGui.QColor(s.color)
            if s.tool == "highlighter":
                color.setAlpha(95)
            for p0, p1 in zip(s.points, s.points[1:]):
                x0, y0, pr0 = p0
                x1, y1, pr1 = p1
                pr = max(0.25, (pr0 + pr1) * 0.5)
                pen_w = max(1.0, s.width * (3.0 if s.tool == "highlighter" else pr * 1.4))
                pen = QtGui.QPen(
                    color,
                    pen_w,
                    QtCore.Qt.PenStyle.SolidLine,
                    QtCore.Qt.PenCapStyle.RoundCap,
                    QtCore.Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(pen)
                painter.drawLine(QtCore.QPointF(x0 * w, y0 * h), QtCore.QPointF(x1 * w, y1 * h))
        painter.end()
