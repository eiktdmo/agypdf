"""Document-anchored Wacom/Stylus canvas with Split-Slide Derivation Board, Laser, Lasso & Chem Stamps."""

from __future__ import annotations

import math
import time
from typing import Any

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPointingDevice,
    QPolygonF,
    QTabletEvent,
    QWheelEvent,
)
from PyQt6.QtWidgets import QWidget

from .annotations import (
    SHAPE_TOOLS,
    CanvasImage,
    ChemStamp,
    DeckPage,
    DocumentSession,
    InkStroke,
    paint_board_annotations,
    paint_synthetic_background,
    recognize_and_snap_shape,
)


def _point_in_polygon(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    if len(poly) < 3:
        return False
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


class LecturePageCanvas(QWidget):
    """Document-anchored interactive canvas for PDF slides, inserted boards, and split derivations."""

    session_modified = pyqtSignal()
    laser_updated = pyqtSignal(object)  # list[tuple[str, float, float, float]]
    page_nav_requested = pyqtSignal(int)
    status_message = pyqtSignal(str)
    drawing_mode_changed = pyqtSignal(bool)
    edit_latex_requested = pyqtSignal(str, str)  # (side, image_id)

    def __init__(self, session: DocumentSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._pdf_images: list[QImage] = []
        self._current_index: int = 0
        self._zoom_factor: float = 1.0
        self._fit_to_window: bool = True

        self._tool: str = "pen"
        self._color: str = "#ef4444"
        self._width: float = 2.8
        self._mouse_draw_enabled: bool = False
        self._hold_to_snap: bool = True
        self._active_slot: int = 2
        self._last_side: str = "primary"

        # Active interaction state
        self._tablet_active: bool = False
        self._active_stroke: InkStroke | None = None
        self._active_side: str = "primary"
        self._snapped_current: bool = False
        self._snap_anchor: tuple[float, float] = (0.0, 0.0)

        self._snap_timer = QTimer(self)
        self._snap_timer.setSingleShot(True)
        self._snap_timer.setInterval(350)
        self._snap_timer.timeout.connect(self._try_hold_to_snap)

        # Fading laser pointer trail: (side, nx, ny, monotonic_ts)
        self._laser_trail: list[tuple[str, float, float, float]] = []
        self._laser_timer = QTimer(self)
        self._laser_timer.setInterval(35)
        self._laser_timer.timeout.connect(self._prune_laser)

        # Lasso selection & item drag/resize
        self._lasso_poly: list[tuple[float, float]] = []
        self._selected_ids: set[str] = set()
        self._selected_side: str = "primary"
        self._drag_mode: str = ""  # "" | "move_sel" | "resize_item"
        self._drag_item_id: str = ""
        self._drag_last_n: tuple[float, float] = (0.0, 0.0)
        self._drag_undo_pushed: bool = False

        # Cached layout rects
        self._primary_rect = QRectF()
        self._split_rect: QRectF | None = None

        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TabletTracking, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 220)

    # ------------------------------------------------------------------
    # Data & View Management
    # ------------------------------------------------------------------
    def set_pdf_images(self, images: list[QImage]) -> None:
        self._pdf_images = list(images)
        self.update()

    def set_current_index(self, index: int) -> None:
        if not self.session.pages:
            self._current_index = 0
        else:
            self._current_index = max(0, min(int(index), len(self.session.pages) - 1))
        self._active_stroke = None
        self._lasso_poly.clear()
        self._selected_ids.clear()
        self._laser_trail.clear()
        self.update()

    def current_page(self) -> DeckPage | None:
        if 0 <= self._current_index < len(self.session.pages):
            return self.session.pages[self._current_index]
        return None

    def set_zoom(self, factor: float, fit: bool = False) -> None:
        self._fit_to_window = bool(fit)
        self._zoom_factor = max(0.35, min(4.0, float(factor)))
        self.update()

    def adjust_zoom(self, delta: float) -> None:
        self._fit_to_window = False
        self._zoom_factor = max(0.35, min(4.0, self._zoom_factor + delta))
        self.update()

    def is_drawing_enabled(self) -> bool:
        return self._mouse_draw_enabled

    def set_drawing_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._mouse_draw_enabled:
            return
        self._mouse_draw_enabled = enabled
        self.drawing_mode_changed.emit(enabled)
        self.status_message.emit(
            "Mouse/Stylus drawing ON (Wacom stylus always writes without toggling)"
            if enabled
            else "Mouse pan/select mode (Wacom stylus still writes directly)"
        )
        self.update()

    def toggle_drawing(self) -> bool:
        self.set_drawing_enabled(not self._mouse_draw_enabled)
        return self._mouse_draw_enabled

    def set_tool(self, tool: str) -> None:
        self._tool = tool
        if tool == "laser":
            self.status_message.emit("Laser pointer active (fading dot/trail)")
        elif tool == "lasso":
            self.status_message.emit("Lasso select: circle strokes/stamps/images to move, recolor, or delete")
        elif tool in SHAPE_TOOLS:
            self.status_message.emit(f"Shape tool: {tool.replace('_', ' ')}")
        self.update()

    def set_color(self, hex_color: str) -> None:
        self._color = hex_color
        if self._selected_ids:
            self.recolor_selected(hex_color)

    def set_width(self, width: float) -> None:
        self._width = max(1.0, min(14.0, float(width)))

    def set_hold_to_snap(self, enabled: bool) -> None:
        self._hold_to_snap = bool(enabled)

    def select_slot(self, slot: int) -> None:
        """Select classroom pen slot 1..6."""
        self._active_slot = int(slot)
        page = self.current_page()
        is_dark_board = page is not None and page.kind == "chalkboard"
        if slot == 1:
            self._tool = "pen"
            self._color = "#ffffff" if is_dark_board else "#111827"
            self._width = 2.6
        elif slot == 2:
            self._tool = "pen"
            self._color = "#ef4444"
            self._width = 2.8
        elif slot == 3:
            self._tool = "pen"
            self._color = "#38bdf8"
            self._width = 2.8
        elif slot == 4:
            self._tool = "highlighter"
            self._color = "#facc15"
            self._width = 6.5
        elif slot == 5:
            self._tool = "eraser"
        elif slot == 6:
            self._tool = "laser"
        self.status_message.emit(f"Slot {slot}: {self._tool} ({self._color})")
        self.update()

    # ------------------------------------------------------------------
    # Board Geometry Mapping
    # ------------------------------------------------------------------
    def _compute_board_rects(self) -> tuple[QRectF, QRectF | None]:
        page = self.current_page()
        if page is None:
            self._primary_rect = QRectF()
            self._split_rect = None
            return (self._primary_rect, None)
        ar = max(0.4, min(3.0, float(page.aspect_ratio or 1.6)))
        pad = 12.0
        avail_w = max(80.0, float(self.width()) - pad * 2)
        avail_h = max(80.0, float(self.height()) - pad * 2)
        if page.split_active:
            gap = 8.0
            half_w = max(60.0, (avail_w - gap) * 0.5)
            h1 = half_w / ar
            if h1 > avail_h:
                h1 = avail_h
                w1 = h1 * ar
            else:
                w1 = half_w
            total_w = w1 * 2 + gap
            left = (float(self.width()) - total_w) * 0.5
            top = (float(self.height()) - h1) * 0.5
            self._primary_rect = QRectF(left, top, w1, h1)
            self._split_rect = QRectF(left + w1 + gap, top, w1, h1)
            return (self._primary_rect, self._split_rect)

        if self._fit_to_window:
            if avail_w / avail_h > ar:
                h = avail_h
                w = h * ar
            else:
                w = avail_w
                h = w / ar
        else:
            w = avail_w * self._zoom_factor
            h = w / ar
        left = (float(self.width()) - w) * 0.5
        top = (float(self.height()) - h) * 0.5
        self._primary_rect = QRectF(left, top, w, h)
        self._split_rect = None
        return (self._primary_rect, None)

    def _hit_board(self, pos: QPointF) -> tuple[str, float, float] | None:
        self._compute_board_rects()
        if self._split_rect is not None and self._split_rect.contains(pos):
            r = self._split_rect
            return (
                "split",
                max(0.0, min(1.0, (pos.x() - r.left()) / max(1.0, r.width()))),
                max(0.0, min(1.0, (pos.y() - r.top()) / max(1.0, r.height()))),
            )
        if not self._primary_rect.isEmpty() and self._primary_rect.contains(pos):
            r = self._primary_rect
            return (
                "primary",
                max(0.0, min(1.0, (pos.x() - r.left()) / max(1.0, r.width()))),
                max(0.0, min(1.0, (pos.y() - r.top()) / max(1.0, r.height()))),
            )
        return None

    # ------------------------------------------------------------------
    # Laser, Eraser, Hold-to-Snap
    # ------------------------------------------------------------------
    def _push_laser(self, side: str, nx: float, ny: float) -> None:
        now = time.monotonic()
        self._laser_trail.append((side, nx, ny, now))
        if len(self._laser_trail) > 45:
            self._laser_trail = self._laser_trail[-45:]
        if not self._laser_timer.isActive():
            self._laser_timer.start()
        self.laser_updated.emit(list(self._laser_trail))
        self.update()

    def _prune_laser(self) -> None:
        cutoff = time.monotonic() - 1.4
        self._laser_trail = [pt for pt in self._laser_trail if pt[3] >= cutoff]
        if not self._laser_trail:
            self._laser_timer.stop()
        self.laser_updated.emit(list(self._laser_trail))
        self.update()

    def _erase_near(self, side: str, nx: float, ny: float, radius: float = 0.025) -> None:
        page = self.current_page()
        if page is None:
            return
        strokes, _stamps, _images = page.board_lists(side)
        if not strokes:
            return
        r2 = radius * radius
        kept = [
            s
            for s in strokes
            if not any((px - nx) ** 2 + (py - ny) ** 2 <= r2 for px, py, _ in s.points)
        ]
        if len(kept) != len(strokes):
            self.session.push_undo(self._current_index, side)
            if side == "split":
                page.split_strokes = kept
            else:
                page.strokes = kept
            self.session.dirty = True
            self.session_modified.emit()
            self.update()

    def _try_hold_to_snap(self) -> None:
        if not self._hold_to_snap or self._active_stroke is None or self._snapped_current:
            return
        if self._active_stroke.tool != "pen":
            return
        snapped = recognize_and_snap_shape(self._active_stroke.points)
        if snapped is None:
            return
        kind, pts = snapped
        self._active_stroke.tool = kind
        self._active_stroke.points = pts
        self._snapped_current = True
        self.status_message.emit(f"Snapped to crisp {kind}")
        self.update()

    # ------------------------------------------------------------------
    # Lasso, Stamps & Image Programmatic APIs
    # ------------------------------------------------------------------
    def _hit_resizable_handle(self, side: str, nx: float, ny: float) -> str | None:
        page = self.current_page()
        if page is None:
            return None
        _strokes, stamps, images = page.board_lists(side)
        for item in reversed(list(stamps) + list(images)):
            if abs(nx - (item.x + item.w)) < 0.035 and abs(ny - (item.y + item.h)) < 0.045:
                return item.id
        return None

    def _hit_object(self, side: str, nx: float, ny: float) -> tuple[str, str] | None:
        page = self.current_page()
        if page is None:
            return None
        _strokes, stamps, images = page.board_lists(side)
        for st in reversed(stamps):
            if st.x <= nx <= st.x + st.w and st.y <= ny <= st.y + st.h:
                return ("stamp", st.id)
        for im in reversed(images):
            if im.x <= nx <= im.x + im.w and im.y <= ny <= im.y + im.h:
                return ("image", im.id)
        return None

    def select_items_in_lasso(self, poly: list[tuple[float, float]], side: str = "primary") -> set[str]:
        page = self.current_page()
        if page is None or len(poly) < 3:
            self._selected_ids.clear()
            return set()
        strokes, stamps, images = page.board_lists(side)
        selected: set[str] = set()
        for s in strokes:
            if any(_point_in_polygon(px, py, poly) for px, py, _ in s.points):
                selected.add(s.id)
        for st in stamps:
            if _point_in_polygon(st.x + st.w * 0.5, st.y + st.h * 0.5, poly):
                selected.add(st.id)
        for im in images:
            if _point_in_polygon(im.x + im.w * 0.5, im.y + im.h * 0.5, poly):
                selected.add(im.id)
        self._selected_ids = selected
        self._selected_side = side
        self.update()
        return set(selected)

    def move_selected(self, dx: float, dy: float, push_undo: bool = True) -> None:
        page = self.current_page()
        if page is None or not self._selected_ids:
            return
        if push_undo:
            self.session.push_undo(self._current_index, self._selected_side)
        strokes, stamps, images = page.board_lists(self._selected_side)
        for s in strokes:
            if s.id in self._selected_ids:
                s.points = [(max(0.0, min(1.0, x + dx)), max(0.0, min(1.0, y + dy)), p) for x, y, p in s.points]
        for st in stamps:
            if st.id in self._selected_ids:
                st.x = max(0.0, min(0.96, st.x + dx))
                st.y = max(0.0, min(0.96, st.y + dy))
        for im in images:
            if im.id in self._selected_ids:
                im.x = max(0.0, min(0.96, im.x + dx))
                im.y = max(0.0, min(0.96, im.y + dy))
        self.session.dirty = True
        self.session_modified.emit()
        self.update()

    def recolor_selected(self, hex_color: str) -> None:
        page = self.current_page()
        if page is None or not self._selected_ids:
            return
        self.session.push_undo(self._current_index, self._selected_side)
        strokes, stamps, _images = page.board_lists(self._selected_side)
        for s in strokes:
            if s.id in self._selected_ids:
                s.color = hex_color
        for st in stamps:
            if st.id in self._selected_ids:
                st.color = hex_color
        self.session.dirty = True
        self.session_modified.emit()
        self.update()

    def delete_selected(self) -> None:
        page = self.current_page()
        if page is None or not self._selected_ids:
            return
        self.session.push_undo(self._current_index, self._selected_side)
        if self._selected_side == "split":
            page.split_strokes = [s for s in page.split_strokes if s.id not in self._selected_ids]
            page.split_stamps = [st for st in page.split_stamps if st.id not in self._selected_ids]
            page.split_images = [im for im in page.split_images if im.id not in self._selected_ids]
        else:
            page.strokes = [s for s in page.strokes if s.id not in self._selected_ids]
            page.stamps = [st for st in page.stamps if st.id not in self._selected_ids]
            page.images = [im for im in page.images if im.id not in self._selected_ids]
        self._selected_ids.clear()
        self.session.dirty = True
        self.session_modified.emit()
        self.update()

    def add_chem_stamp(self, kind: str, side: str | None = None, label: str = "") -> ChemStamp | None:
        page = self.current_page()
        if page is None:
            return None
        target = side or (self._last_side if page.split_active else "primary")
        self.session.push_undo(self._current_index, target)
        stamp = ChemStamp(kind=kind, x=0.28, y=0.28, w=0.34, h=0.30, color=self._color, label=label)
        if target == "split":
            page.split_stamps.append(stamp)
        else:
            page.stamps.append(stamp)
        self._selected_ids = {stamp.id}
        self._selected_side = target
        self.session.dirty = True
        self.session_modified.emit()
        self.update()
        return stamp

    def add_canvas_image(
        self,
        img: QImage,
        *,
        kind: str = "image",
        source_meta: str = "",
        side: str | None = None,
        width: float = 0.34,
    ) -> CanvasImage | None:
        page = self.current_page()
        if page is None or img.isNull():
            return None
        target = side or (self._last_side if page.split_active else "primary")
        self.session.push_undo(self._current_index, target)
        cimg = CanvasImage.from_qimage(
            img,
            x=0.25,
            y=0.25,
            w=width,
            aspect_ratio=page.aspect_ratio,
            kind=kind,
            source_meta=source_meta,
        )
        if target == "split":
            page.split_images.append(cimg)
        else:
            page.images.append(cimg)
        self._selected_ids = {cimg.id}
        self._selected_side = target
        self.session.dirty = True
        self.session_modified.emit()
        self.update()
        return cimg

    def undo(self) -> None:
        if self.session.undo(self._current_index, self._last_side):
            self.session_modified.emit()
            self.update()

    def redo(self) -> None:
        if self.session.redo(self._current_index, self._last_side):
            self.session_modified.emit()
            self.update()

    def clear_current_board(self, side: str | None = None) -> None:
        page = self.current_page()
        if page is None:
            return
        target = side or self._last_side
        self.session.push_undo(self._current_index, target)
        if target == "split":
            page.split_strokes.clear()
            page.split_stamps.clear()
            page.split_images.clear()
        else:
            page.strokes.clear()
            page.stamps.clear()
            page.images.clear()
        self._selected_ids.clear()
        self.session.dirty = True
        self.session_modified.emit()
        self.update()

    # ------------------------------------------------------------------
    # Unified Pointer Handling (Wacom ALWAYS active; Mouse respects F8)
    # ------------------------------------------------------------------
    def _begin_stroke_or_action(
        self,
        pos: QPointF,
        pressure: float,
        *,
        force_eraser: bool = False,
        shift_line: bool = False,
        is_tablet: bool = False,
    ) -> None:
        hit = self._hit_board(pos)
        if hit is None:
            return
        side, nx, ny = hit
        self._last_side = side
        page = self.current_page()
        if page is None:
            return

        if force_eraser or self._tool == "eraser":
            self._erase_near(side, nx, ny)
            return

        if self._tool == "laser":
            self._push_laser(side, nx, ny)
            return

        if self._tool == "lasso":
            # If clicking inside existing selection, drag selection
            if self._selected_ids and self._selected_side == side:
                self._drag_mode = "move_sel"
                self._drag_last_n = (nx, ny)
                self._drag_undo_pushed = False
                return
            self._lasso_poly = [(nx, ny)]
            self._selected_side = side
            self.update()
            return

        # Interactive object handle resize / MO electron cycling / drag (mouse or stylus)
        resize_id = self._hit_resizable_handle(side, nx, ny)
        if resize_id and not is_tablet:
            self._drag_mode = "resize_item"
            self._drag_item_id = resize_id
            self._selected_side = side
            self._selected_ids = {resize_id}
            self._drag_last_n = (nx, ny)
            self._drag_undo_pushed = False
            return

        if not self._mouse_draw_enabled and not is_tablet and self._tool not in SHAPE_TOOLS:
            obj_hit = self._hit_object(side, nx, ny)
            if obj_hit:
                obj_kind, obj_id = obj_hit
                if obj_kind == "stamp":
                    _s, stamps, _i = page.board_lists(side)
                    for st in stamps:
                        if st.id == obj_id and st.cycle_mo_electron(nx, ny):
                            self.session.dirty = True
                            self.session_modified.emit()
                            self.update()
                            return
                self._selected_ids = {obj_id}
                self._selected_side = side
                self._drag_mode = "move_sel"
                self._drag_last_n = (nx, ny)
                self._drag_undo_pushed = False
                self.update()
                return
            return

        tool = "line" if (shift_line and self._tool == "pen") else self._tool
        self._active_side = side
        self._snapped_current = False
        self._snap_anchor = (nx, ny)
        self._active_stroke = InkStroke(
            tool=tool,
            color=self._color,
            width=self._width,
            points=[(nx, ny, max(0.2, pressure))],
            dashed=(tool == "dashed_line"),
        )
        self.update()

    def _move_stroke_or_action(
        self,
        pos: QPointF,
        pressure: float,
        *,
        force_eraser: bool = False,
    ) -> None:
        hit = self._hit_board(pos)
        if hit is None:
            return
        side, nx, ny = hit

        if force_eraser or self._tool == "eraser":
            self._erase_near(side, nx, ny)
            return

        if self._tool == "laser":
            self._push_laser(side, nx, ny)
            return

        if self._drag_mode == "move_sel":
            dx = nx - self._drag_last_n[0]
            dy = ny - self._drag_last_n[1]
            if not self._drag_undo_pushed:
                self.session.push_undo(self._current_index, self._selected_side)
                self._drag_undo_pushed = True
            self.move_selected(dx, dy, push_undo=False)
            self._drag_last_n = (nx, ny)
            return

        if self._drag_mode == "resize_item":
            page = self.current_page()
            if page is not None:
                if not self._drag_undo_pushed:
                    self.session.push_undo(self._current_index, self._selected_side)
                    self._drag_undo_pushed = True
                _s, stamps, images = page.board_lists(self._selected_side)
                for item in list(stamps) + list(images):
                    if item.id == self._drag_item_id:
                        item.w = max(0.05, min(0.95 - item.x, nx - item.x))
                        item.h = max(0.04, min(0.95 - item.y, ny - item.y))
                        self.session.dirty = True
                        self.session_modified.emit()
                        self.update()
                        break
            return

        if self._tool == "lasso" and self._lasso_poly:
            self._lasso_poly.append((nx, ny))
            self.update()
            return

        if self._active_stroke is not None:
            if self._active_stroke.tool in SHAPE_TOOLS and not self._snapped_current:
                if len(self._active_stroke.points) == 1:
                    self._active_stroke.points.append((nx, ny, max(0.2, pressure)))
                else:
                    self._active_stroke.points[-1] = (nx, ny, max(0.2, pressure))
            elif not self._snapped_current:
                self._active_stroke.points.append((nx, ny, max(0.2, pressure)))
                if self._hold_to_snap and self._active_stroke.tool == "pen":
                    if math.hypot(nx - self._snap_anchor[0], ny - self._snap_anchor[1]) > 0.008:
                        self._snap_anchor = (nx, ny)
                        self._snap_timer.start()
            self.update()

    def _end_stroke_or_action(self) -> None:
        self._snap_timer.stop()
        if self._drag_mode:
            self._drag_mode = ""
            self._drag_item_id = ""
            self._drag_undo_pushed = False
            return

        if self._tool == "lasso" and self._lasso_poly:
            sel = self.select_items_in_lasso(self._lasso_poly, self._selected_side)
            self._lasso_poly.clear()
            self.status_message.emit(f"Selected {len(sel)} item(s)")
            self.update()
            return

        if self._active_stroke is not None:
            stroke = self._active_stroke
            self._active_stroke = None
            page = self.current_page()
            if page is not None and stroke.points:
                if len(stroke.points) == 1:
                    x, y, pr = stroke.points[0]
                    stroke.points.append((min(1.0, x + 0.001), y, pr))
                self.session.push_undo(self._current_index, self._active_side)
                if self._active_side == "split":
                    page.split_strokes.append(stroke)
                else:
                    page.strokes.append(stroke)
                self.session.dirty = True
                self.session_modified.emit()
            self.update()

    def tabletEvent(self, event: QTabletEvent) -> None:
        is_eraser = event.pointerType() == QPointingDevice.PointerType.Eraser
        pos = event.position()
        pr = float(event.pressure()) if event.pressure() > 0 else 0.7
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        et = event.type()
        if et == event.Type.TabletPress:
            self._tablet_active = True
            self._begin_stroke_or_action(pos, pr, force_eraser=is_eraser, shift_line=shift, is_tablet=True)
        elif et == event.Type.TabletMove and self._tablet_active:
            self._move_stroke_or_action(pos, pr, force_eraser=is_eraser)
        elif et == event.Type.TabletRelease:
            self._tablet_active = False
            self._end_stroke_or_action()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._tablet_active:
            event.ignore()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._begin_stroke_or_action(event.position(), 0.75, shift_line=shift, is_tablet=False)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._tablet_active:
            event.ignore()
            return
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._move_stroke_or_action(event.position(), 0.75)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._tablet_active:
            event.ignore()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_stroke_or_action()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        hit = self._hit_board(event.position())
        if hit is not None:
            side, nx, ny = hit
            obj = self._hit_object(side, nx, ny)
            if obj and obj[0] == "image":
                page = self.current_page()
                if page is not None:
                    _s, _st, images = page.board_lists(side)
                    for im in images:
                        if im.id == obj[1] and im.kind == "latex_math":
                            self.edit_latex_requested.emit(side, im.id)
                            event.accept()
                            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = 0.15 if event.angleDelta().y() > 0 else -0.15
            self.adjust_zoom(delta)
            event.accept()
            return
        if self._fit_to_window and abs(event.angleDelta().y()) >= 120:
            self.page_nav_requested.emit(-1 if event.angleDelta().y() > 0 else 1)
            event.accept()
            return
        super().wheelEvent(event)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def _paint_laser(self, painter: QPainter, primary: QRectF, split: QRectF | None) -> None:
        if not self._laser_trail:
            return
        now = time.monotonic()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for side, nx, ny, ts in self._laser_trail:
            rect = split if (side == "split" and split is not None) else primary
            if rect.isEmpty():
                continue
            age = max(0.0, now - ts)
            alpha = int(255 * max(0.0, 1.0 - age / 1.4))
            pt = QPointF(rect.left() + nx * rect.width(), rect.top() + ny * rect.height())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(239, 68, 68, alpha))
            r = 4.0 + 4.0 * max(0.0, 1.0 - age / 1.4)
            painter.drawEllipse(pt, r, r)
        painter.restore()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#14171a"))

        page = self.current_page()
        if page is None:
            painter.setPen(QColor("#cbd5e1"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Open a PDF (Ctrl+O) or press Ctrl+N for a Chalkboard.")
            painter.end()
            return

        primary, split = self._compute_board_rects()

        # Primary board background
        if page.kind == "pdf" and page.pdf_page_index is not None and 0 <= page.pdf_page_index < len(self._pdf_images):
            painter.drawImage(primary, self._pdf_images[page.pdf_page_index])
        else:
            paint_synthetic_background(painter, primary, page.kind, printable_mode=False)

        sel_primary = self._selected_ids if self._selected_side == "primary" else set()
        paint_board_annotations(painter, primary, page.strokes, page.stamps, page.images, selected_ids=sel_primary)

        # Active in-progress stroke
        if self._active_stroke is not None and self._active_side == "primary":
            paint_board_annotations(painter, primary, [self._active_stroke], [], [])

        # Split-Slide Derivation Board
        if split is not None:
            paint_synthetic_background(painter, split, page.split_bg, printable_mode=False)
            sel_split = self._selected_ids if self._selected_side == "split" else set()
            paint_board_annotations(painter, split, page.split_strokes, page.split_stamps, page.split_images, selected_ids=sel_split)
            if self._active_stroke is not None and self._active_side == "split":
                paint_board_annotations(painter, split, [self._active_stroke], [], [])
            painter.setPen(QPen(QColor("#3daee9"), 2.0))
            painter.drawLine(QPointF(primary.right() + 4.0, primary.top()), QPointF(primary.right() + 4.0, primary.bottom()))

        # Active lasso polygon
        if len(self._lasso_poly) >= 2:
            target = split if (self._selected_side == "split" and split is not None) else primary
            poly = QPolygonF([QPointF(target.left() + x * target.width(), target.top() + y * target.height()) for x, y in self._lasso_poly])
            painter.setPen(QPen(QColor("#38bdf8"), 1.6, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(56, 189, 248, 35))
            painter.drawPolygon(poly)

        self._paint_laser(painter, primary, split)
        painter.end()


class OverlayCompatAdapter(QObject):
    """Compatibility wrapper exposing the legacy WacomAnnotationOverlay API over LecturePageCanvas."""

    drawing_mode_changed = pyqtSignal(bool)
    strokes_changed = pyqtSignal(int)

    def __init__(self, canvas: LecturePageCanvas) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        canvas.drawing_mode_changed.connect(self.drawing_mode_changed)
        canvas.session_modified.connect(lambda: self.strokes_changed.emit(canvas._current_index))

    def set_drawing_enabled(self, enabled: bool) -> None:
        self._canvas.set_drawing_enabled(enabled)

    def is_drawing_enabled(self) -> bool:
        return self._canvas.is_drawing_enabled()

    def toggle_drawing(self) -> bool:
        return self._canvas.toggle_drawing()

    def set_page_index(self, idx: int) -> None:
        self._canvas.set_current_index(idx)

    def clear_all_pages(self) -> None:
        for p in self._canvas.session.pages:
            p.strokes.clear()
            p.stamps.clear()
            p.images.clear()
            p.split_strokes.clear()
            p.split_stamps.clear()
            p.split_images.clear()
        self._canvas.update()

    def add_programmatic_stroke(self, page_index: int, stroke: Any) -> None:
        if 0 <= page_index < len(self._canvas.session.pages):
            ink = InkStroke(
                tool=getattr(stroke, "tool", "pen"),
                color=getattr(stroke, "color", "#ef4444"),
                width=float(getattr(stroke, "width", 3.0)),
                points=list(getattr(stroke, "points", [])),
            )
            self._canvas.session.pages[page_index].strokes.append(ink)
            self._canvas.session.dirty = True
            self.strokes_changed.emit(page_index)
            self._canvas.update()

    def export_strokes_dict(self) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for idx, p in enumerate(self._canvas.session.pages):
            if p.strokes:
                out[idx] = [s.to_dict() for s in p.strokes]
        return out
