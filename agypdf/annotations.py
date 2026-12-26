"""Document-anchored annotation model, sidecar persistence, shape snap, and vector renderer."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import math
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)

SCHEMA_VERSION = 2

SYNTHETIC_KINDS = ("blank", "grid", "ruled", "chalkboard")
SHAPE_TOOLS = ("line", "arrow", "double_arrow", "dashed_line", "rect", "ellipse", "curved_arrow")
CHEM_STAMP_KINDS = (
    "mo_diagram",
    "reaction_coord",
    "axes",
    "orbital_p",
    "orbital_d",
    "symmetry_axis",
    "curly_arrow",
    "text_note",
)


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _default_mo_levels() -> list[dict[str, Any]]:
    return [
        {"x": 0.30, "y": 0.22, "w": 0.40, "label": "σ*", "electrons": 0},
        {"x": 0.14, "y": 0.48, "w": 0.22, "label": "1s", "electrons": 1},
        {"x": 0.64, "y": 0.48, "w": 0.22, "label": "1s", "electrons": 1},
        {"x": 0.30, "y": 0.78, "w": 0.40, "label": "σ", "electrons": 2},
    ]


@dataclass
class InkStroke:
    tool: str = "pen"
    color: str = "#ef4444"
    width: float = 2.8
    points: list[tuple[float, float, float]] = field(default_factory=list)
    smoothed: bool = True
    dashed: bool = False
    id: str = field(default_factory=_new_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "color": self.color,
            "width": float(self.width),
            "points": [[float(x), float(y), float(p)] for x, y, p in self.points],
            "smoothed": bool(self.smoothed),
            "dashed": bool(self.dashed),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InkStroke":
        pts: list[tuple[float, float, float]] = []
        for item in data.get("points", []):
            if len(item) >= 3:
                pts.append((float(item[0]), float(item[1]), float(item[2])))
            elif len(item) == 2:
                pts.append((float(item[0]), float(item[1]), 0.75))
        return cls(
            id=str(data.get("id") or _new_id()),
            tool=str(data.get("tool") or "pen"),
            color=str(data.get("color") or "#ef4444"),
            width=float(data.get("width", 2.8)),
            points=pts,
            smoothed=bool(data.get("smoothed", True)),
            dashed=bool(data.get("dashed", False)),
        )


@dataclass
class ChemStamp:
    kind: str
    x: float = 0.25
    y: float = 0.25
    w: float = 0.30
    h: float = 0.26
    color: str = "#38bdf8"
    label: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=_new_id)

    def __post_init__(self) -> None:
        if self.kind == "mo_diagram" and "levels" not in self.data:
            self.data = dict(self.data)
            self.data["levels"] = _default_mo_levels()
        elif self.kind == "reaction_coord" and not self.label:
            self.label = "ΔG‡"
        elif self.kind == "symmetry_axis" and not self.label:
            self.label = "C₂ / σ"
        elif self.kind == "text_note" and not self.label:
            self.label = "Note"

    def cycle_mo_electron(self, nx: float, ny: float, tol_y: float = 0.08) -> bool:
        """If (nx, ny) hits an MO energy level bar, cycle electrons 0 -> 1 -> 2 -> 0."""
        if self.kind != "mo_diagram" or self.w <= 1e-6 or self.h <= 1e-6:
            return False
        lx = (nx - self.x) / self.w
        ly = (ny - self.y) / self.h
        if not (-0.08 <= lx <= 1.08 and -0.08 <= ly <= 1.08):
            return False
        levels = self.data.get("levels", [])
        best_idx = -1
        best_dist = tol_y + 1.0
        for idx, lvl in enumerate(levels):
            x0 = float(lvl.get("x", 0.0))
            lw = float(lvl.get("w", 0.3))
            y0 = float(lvl.get("y", 0.5))
            if x0 - 0.06 <= lx <= x0 + lw + 0.06:
                d = abs(ly - y0)
                if d <= tol_y and d < best_dist:
                    best_dist = d
                    best_idx = idx
        if best_idx < 0:
            return False
        cur = int(levels[best_idx].get("electrons", 0))
        levels[best_idx]["electrons"] = (cur + 1) % 3
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "x": float(self.x),
            "y": float(self.y),
            "w": float(self.w),
            "h": float(self.h),
            "color": self.color,
            "label": self.label,
            "data": copy.deepcopy(self.data),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChemStamp":
        return cls(
            id=str(data.get("id") or _new_id()),
            kind=str(data.get("kind") or "text_note"),
            x=float(data.get("x", 0.25)),
            y=float(data.get("y", 0.25)),
            w=float(data.get("w", 0.30)),
            h=float(data.get("h", 0.26)),
            color=str(data.get("color") or "#38bdf8"),
            label=str(data.get("label") or ""),
            data=copy.deepcopy(data.get("data") or {}),
        )


@dataclass
class CanvasImage:
    x: float
    y: float
    w: float
    h: float
    kind: str = "image"  # "image" | "agymol_snap" | "latex_math"
    png_b64: str = ""
    source_meta: str = ""
    id: str = field(default_factory=_new_id)

    @classmethod
    def from_qimage(
        cls,
        img: QImage,
        *,
        x: float = 0.25,
        y: float = 0.25,
        w: float = 0.32,
        h: float | None = None,
        aspect_ratio: float = 1.333,
        kind: str = "image",
        source_meta: str = "",
    ) -> "CanvasImage":
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        b64 = base64.b64encode(bytes(buf.data())).decode("ascii")
        buf.close()
        if h is None:
            img_ar = (img.width() / max(1.0, img.height())) if not img.isNull() else 1.5
            h = max(0.05, min(0.75, w * aspect_ratio / max(0.2, img_ar)))
        return cls(x=x, y=y, w=w, h=h, kind=kind, png_b64=b64, source_meta=source_meta)

    def to_qimage(self) -> QImage:
        if not self.png_b64:
            return QImage()
        cached_key = getattr(self, "_cached_b64_key", None)
        cached_img = getattr(self, "_cached_qimage", None)
        if cached_key == self.png_b64 and cached_img is not None and not cached_img.isNull():
            return cached_img
        raw = base64.b64decode(self.png_b64.encode("ascii"))
        img = QImage()
        img.loadFromData(raw, "PNG")
        object.__setattr__(self, "_cached_b64_key", self.png_b64)
        object.__setattr__(self, "_cached_qimage", img)
        return img

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x": float(self.x),
            "y": float(self.y),
            "w": float(self.w),
            "h": float(self.h),
            "kind": self.kind,
            "png_b64": self.png_b64,
            "source_meta": self.source_meta,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CanvasImage":
        return cls(
            id=str(data.get("id") or _new_id()),
            x=float(data.get("x", 0.25)),
            y=float(data.get("y", 0.25)),
            w=float(data.get("w", 0.30)),
            h=float(data.get("h", 0.20)),
            kind=str(data.get("kind") or "image"),
            png_b64=str(data.get("png_b64") or ""),
            source_meta=str(data.get("source_meta") or ""),
        )


@dataclass
class DeckPage:
    kind: str = "pdf"  # "pdf" | "blank" | "grid" | "ruled" | "chalkboard"
    pdf_page_index: int | None = None
    content_hash: str = ""
    background_color: str = "#181c20"
    aspect_ratio: float = 16.0 / 10.0
    strokes: list[InkStroke] = field(default_factory=list)
    stamps: list[ChemStamp] = field(default_factory=list)
    images: list[CanvasImage] = field(default_factory=list)
    split_strokes: list[InkStroke] = field(default_factory=list)
    split_stamps: list[ChemStamp] = field(default_factory=list)
    split_images: list[CanvasImage] = field(default_factory=list)
    split_bg: str = "chalkboard"
    split_active: bool = False
    speaker_notes: str = ""
    pinned_molecules: list[str] = field(default_factory=list)
    private_derivation: bool = False
    uid: str = field(default_factory=_new_id)

    def has_annotations(self) -> bool:
        return bool(
            self.strokes
            or self.stamps
            or self.images
            or self.split_strokes
            or self.split_stamps
            or self.split_images
            or self.speaker_notes.strip()
            or self.pinned_molecules
        )

    def has_split_content(self) -> bool:
        return bool(self.split_strokes or self.split_stamps or self.split_images)

    def board_lists(self, side: str = "primary") -> tuple[list[InkStroke], list[ChemStamp], list[CanvasImage]]:
        if side == "split":
            return (self.split_strokes, self.split_stamps, self.split_images)
        return (self.strokes, self.stamps, self.images)

    def snapshot_board(self, side: str = "primary") -> dict[str, Any]:
        strokes, stamps, images = self.board_lists(side)
        return {
            "strokes": [s.to_dict() for s in strokes],
            "stamps": [st.to_dict() for st in stamps],
            "images": [im.to_dict() for im in images],
        }

    def restore_board(self, snap: dict[str, Any], side: str = "primary") -> None:
        new_strokes = [InkStroke.from_dict(d) for d in snap.get("strokes", [])]
        new_stamps = [ChemStamp.from_dict(d) for d in snap.get("stamps", [])]
        new_images = [CanvasImage.from_dict(d) for d in snap.get("images", [])]
        if side == "split":
            self.split_strokes = new_strokes
            self.split_stamps = new_stamps
            self.split_images = new_images
        else:
            self.strokes = new_strokes
            self.stamps = new_stamps
            self.images = new_images

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "kind": self.kind,
            "pdf_page_index": self.pdf_page_index,
            "content_hash": self.content_hash,
            "background_color": self.background_color,
            "aspect_ratio": float(self.aspect_ratio),
            "strokes": [s.to_dict() for s in self.strokes],
            "stamps": [st.to_dict() for st in self.stamps],
            "images": [im.to_dict() for im in self.images],
            "split_strokes": [s.to_dict() for s in self.split_strokes],
            "split_stamps": [st.to_dict() for st in self.split_stamps],
            "split_images": [im.to_dict() for im in self.split_images],
            "split_bg": self.split_bg,
            "split_active": bool(self.split_active),
            "speaker_notes": self.speaker_notes,
            "pinned_molecules": list(self.pinned_molecules),
            "private_derivation": bool(self.private_derivation),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DeckPage":
        return cls(
            uid=str(data.get("uid") or _new_id()),
            kind=str(data.get("kind") or "pdf"),
            pdf_page_index=data.get("pdf_page_index"),
            content_hash=str(data.get("content_hash") or ""),
            background_color=str(data.get("background_color") or "#181c20"),
            aspect_ratio=float(data.get("aspect_ratio", 16.0 / 10.0)),
            strokes=[InkStroke.from_dict(d) for d in data.get("strokes", [])],
            stamps=[ChemStamp.from_dict(d) for d in data.get("stamps", [])],
            images=[CanvasImage.from_dict(d) for d in data.get("images", [])],
            split_strokes=[InkStroke.from_dict(d) for d in data.get("split_strokes", [])],
            split_stamps=[ChemStamp.from_dict(d) for d in data.get("split_stamps", [])],
            split_images=[CanvasImage.from_dict(d) for d in data.get("split_images", [])],
            split_bg=str(data.get("split_bg") or "chalkboard"),
            split_active=bool(data.get("split_active", False)),
            speaker_notes=str(data.get("speaker_notes") or ""),
            pinned_molecules=[str(x) for x in data.get("pinned_molecules", []) if x],
            private_derivation=bool(data.get("private_derivation", False)),
        )


@dataclass
class ReloadMatchReport:
    matched_exact: int = 0
    shifted_count: int = 0
    edited_preserved: int = 0
    new_pages: int = 0
    total_pages: int = 0


def compute_page_hash(text: str = "", img: QImage | None = None) -> str:
    """Compute a stable SHA-256 hash of a PDF page using text first, then 32x32 grayscale thumb."""
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    if len(norm) >= 8:
        return hashlib.sha256(("txt:" + norm).encode("utf-8")).hexdigest()[:24]
    if img is not None and not img.isNull():
        tiny = img.scaled(32, 32, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
        gray = tiny.convertToFormat(QImage.Format.Format_Grayscale8)
        bits = gray.constBits()
        bits.setsize(gray.sizeInBytes())
        return hashlib.sha256(b"img:" + bytes(bits)).hexdigest()[:24]
    return hashlib.sha256(b"empty").hexdigest()[:24]


class DocumentSession:
    """Holds all PDF & synthetic pages, annotations, undo/redo stacks, and sidecar I/O."""

    def __init__(self) -> None:
        self.pdf_path: Path | None = None
        self.pages: list[DeckPage] = []
        self.dirty: bool = False
        self._undo_stacks: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._redo_stacks: dict[tuple[str, str], list[dict[str, Any]]] = {}

    @staticmethod
    def sidecar_path_for(pdf_path: Path) -> Path:
        return Path(f"{Path(pdf_path).resolve()}.agypdf.json")

    def init_from_pdf(
        self,
        pdf_path: Path,
        page_images: list[QImage],
        page_texts: list[str] | None = None,
    ) -> None:
        self.pdf_path = Path(pdf_path).resolve()
        self.pages = []
        self._undo_stacks.clear()
        self._redo_stacks.clear()
        texts = page_texts or [""] * len(page_images)
        for i, img in enumerate(page_images):
            ar = (img.width() / max(1.0, img.height())) if not img.isNull() else 1.6
            txt = texts[i] if i < len(texts) else ""
            self.pages.append(
                DeckPage(
                    kind="pdf",
                    pdf_page_index=i,
                    content_hash=compute_page_hash(txt, img),
                    aspect_ratio=ar,
                )
            )
        self.dirty = False

    def init_blank_notebook(self, kind: str = "chalkboard", aspect_ratio: float = 16.0 / 10.0) -> None:
        self.pdf_path = None
        self._undo_stacks.clear()
        self._redo_stacks.clear()
        self.pages = [
            DeckPage(
                kind=kind if kind in SYNTHETIC_KINDS else "chalkboard",
                pdf_page_index=None,
                background_color="#181c20" if kind == "chalkboard" else "#ffffff",
                aspect_ratio=aspect_ratio,
            )
        ]
        self.dirty = False

    def insert_synthetic_page(self, after_index: int, kind: str = "chalkboard") -> int:
        k = kind if kind in SYNTHETIC_KINDS else "chalkboard"
        ar = self.pages[after_index].aspect_ratio if 0 <= after_index < len(self.pages) else 16.0 / 10.0
        insert_at = max(0, min(len(self.pages), after_index + 1))
        page = DeckPage(
            kind=k,
            pdf_page_index=None,
            background_color="#181c20" if k == "chalkboard" else "#ffffff",
            aspect_ratio=ar,
        )
        self.pages.insert(insert_at, page)
        self.dirty = True
        return insert_at

    def delete_synthetic_page(self, index: int) -> bool:
        if not (0 <= index < len(self.pages)):
            return False
        if self.pages[index].kind == "pdf":
            return False
        if len(self.pages) <= 1:
            return False
        self.pages.pop(index)
        self.dirty = True
        return True

    def push_undo(self, page_index: int, side: str = "primary") -> None:
        if not (0 <= page_index < len(self.pages)):
            return
        page = self.pages[page_index]
        key = (page.uid, side)
        stack = self._undo_stacks.setdefault(key, [])
        stack.append(page.snapshot_board(side))
        if len(stack) > 60:
            stack.pop(0)
        self._redo_stacks.pop(key, None)

    def undo(self, page_index: int, side: str = "primary") -> bool:
        if not (0 <= page_index < len(self.pages)):
            return False
        page = self.pages[page_index]
        key = (page.uid, side)
        stack = self._undo_stacks.get(key)
        if not stack:
            return False
        self._redo_stacks.setdefault(key, []).append(page.snapshot_board(side))
        page.restore_board(stack.pop(), side)
        self.dirty = True
        return True

    def redo(self, page_index: int, side: str = "primary") -> bool:
        if not (0 <= page_index < len(self.pages)):
            return False
        page = self.pages[page_index]
        key = (page.uid, side)
        rstack = self._redo_stacks.get(key)
        if not rstack:
            return False
        self._undo_stacks.setdefault(key, []).append(page.snapshot_board(side))
        page.restore_board(rstack.pop(), side)
        self.dirty = True
        return True

    def reload_pdf_pages(
        self,
        new_images: list[QImage],
        new_texts: list[str] | None = None,
    ) -> ReloadMatchReport:
        """Re-anchor existing PDF annotations onto reloaded PDF pages using content hashes."""
        texts = new_texts or [""] * len(new_images)
        new_hashes = [
            compute_page_hash(texts[i] if i < len(texts) else "", img) for i, img in enumerate(new_images)
        ]

        # Collect existing PDF pages along with any synthetic pages immediately following them.
        leading_synth: list[DeckPage] = []
        old_groups: list[tuple[DeckPage, list[DeckPage]]] = []
        for p in self.pages:
            if p.kind == "pdf":
                old_groups.append((p, []))
            elif old_groups:
                old_groups[-1][1].append(p)
            else:
                leading_synth.append(p)

        used_old: set[int] = set()
        matched_new: dict[int, tuple[DeckPage, list[DeckPage]]] = {}
        report = ReloadMatchReport(total_pages=len(new_images))

        # Pass 1: exact content hash match (handles inserts, deletes, reorders).
        for new_idx, nh in enumerate(new_hashes):
            for old_idx, (old_page, followers) in enumerate(old_groups):
                if old_idx in used_old:
                    continue
                if old_page.content_hash and old_page.content_hash == nh:
                    matched_new[new_idx] = (old_page, followers)
                    used_old.add(old_idx)
                    report.matched_exact += 1
                    if old_page.pdf_page_index is not None and old_page.pdf_page_index != new_idx:
                        report.shifted_count += 1
                    break

        # Pass 2: edited-in-place slides matched by nearest unmatched old index.
        unmatched_old = [i for i in range(len(old_groups)) if i not in used_old]
        for new_idx in range(len(new_images)):
            if new_idx in matched_new or not unmatched_old:
                continue
            best_pos = min(unmatched_old, key=lambda oi: abs((old_groups[oi][0].pdf_page_index or oi) - new_idx))
            old_page, followers = old_groups[best_pos]
            if old_page.has_annotations() or followers:
                matched_new[new_idx] = (old_page, followers)
                unmatched_old.remove(best_pos)
                report.edited_preserved += 1

        rebuilt: list[DeckPage] = list(leading_synth)
        for new_idx, img in enumerate(new_images):
            ar = (img.width() / max(1.0, img.height())) if not img.isNull() else 1.6
            if new_idx in matched_new:
                page, followers = matched_new[new_idx]
                page.pdf_page_index = new_idx
                page.content_hash = new_hashes[new_idx]
                page.aspect_ratio = ar
                rebuilt.append(page)
                rebuilt.extend(followers)
            else:
                rebuilt.append(
                    DeckPage(
                        kind="pdf",
                        pdf_page_index=new_idx,
                        content_hash=new_hashes[new_idx],
                        aspect_ratio=ar,
                    )
                )
                report.new_pages += 1

        self.pages = rebuilt
        self.dirty = True
        return report

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "pdf_path": str(self.pdf_path) if self.pdf_path else "",
            "pages": [p.to_dict() for p in self.pages],
        }

    def save_sidecar(self, path: Path | None = None) -> Path | None:
        target = Path(path) if path else (self.sidecar_path_for(self.pdf_path) if self.pdf_path else None)
        if target is None:
            return None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
            os.replace(str(tmp), str(target))
            self.dirty = False
            return target
        except OSError:
            return None

    def load_sidecar(
        self,
        path: Path,
        pdf_images: list[QImage] | None = None,
        pdf_texts: list[str] | None = None,
    ) -> bool:
        p = Path(path)
        if not p.is_file():
            return False
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return False
        raw_pages = payload.get("pages")
        if not isinstance(raw_pages, list) or not raw_pages:
            return False
        self.pages = [DeckPage.from_dict(d) for d in raw_pages]
        self._undo_stacks.clear()
        self._redo_stacks.clear()
        if pdf_images is not None:
            self.reload_pdf_pages(pdf_images, pdf_texts)
        self.dirty = False
        return True


# ----------------------------------------------------------------------
# Smoothing & Hold-to-Snap Shape Recognition
# ----------------------------------------------------------------------
def smooth_stroke_points(
    points: list[tuple[float, float, float]],
    iterations: int = 1,
) -> list[tuple[float, float, float]]:
    """Chaikin curve smoothing preserving endpoints and pressure."""
    if len(points) < 3:
        return list(points)
    pts = list(points)
    for _ in range(max(1, iterations)):
        out: list[tuple[float, float, float]] = [pts[0]]
        for (x0, y0, p0), (x1, y1, p1) in zip(pts, pts[1:]):
            out.append((0.75 * x0 + 0.25 * x1, 0.75 * y0 + 0.25 * y1, 0.75 * p0 + 0.25 * p1))
            out.append((0.25 * x0 + 0.75 * x1, 0.25 * y0 + 0.75 * y1, 0.25 * p0 + 0.75 * p1))
        out.append(pts[-1])
        pts = out
    return pts


def _perp_distance(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
    dx, dy = x1 - x0, y1 - y0
    seg_len = math.hypot(dx, dy)
    if seg_len < 1e-9:
        return math.hypot(px - x0, py - y0)
    return abs(dy * px - dx * py + x1 * y0 - y1 * x0) / seg_len


def recognize_and_snap_shape(
    points: list[tuple[float, float, float]],
) -> tuple[str, list[tuple[float, float, float]]] | None:
    """Recognize rough straight lines, ellipses, or rectangles for hold-to-snap."""
    if len(points) < 4:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    ps = [p[2] for p in points]
    avg_p = max(0.35, min(1.0, sum(ps) / len(ps)))

    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    bw, bh = max_x - min_x, max_y - min_y
    diag = math.hypot(bw, bh)
    if diag < 0.035:
        return None

    x0, y0, _ = points[0]
    x1, y1, _ = points[-1]
    end_dist = math.hypot(x1 - x0, y1 - y0)

    # Straight line check
    if end_dist >= 0.03 and end_dist >= 0.85 * diag:
        max_dev = max(_perp_distance(x, y, x0, y0, x1, y1) for x, y, _ in points)
        if max_dev < 0.035 * end_dist:
            return ("line", [(x0, y0, avg_p), (x1, y1, avg_p)])

    # Closed shape check
    if end_dist < 0.28 * diag and bw > 0.02 and bh > 0.02:
        cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
        rx, ry = max(1e-4, bw * 0.5), max(1e-4, bh * 0.5)
        radii = [math.hypot((x - cx) / rx, (y - cy) / ry) for x, y, _ in points]
        mean_r = sum(radii) / len(radii)
        var_r = sum((r - mean_r) ** 2 for r in radii) / len(radii)
        std_r = math.sqrt(var_r)
        edge_dists = [
            min(abs(x - min_x), abs(x - max_x), abs(y - min_y), abs(y - max_y))
            for x, y, _ in points
        ]
        if sum(1 for d in edge_dists if d < 0.08 * min(bw, bh)) / len(edge_dists) > 0.85:
            return ("rect", [(min_x, min_y, avg_p), (max_x, max_y, avg_p)])

        if std_r < 0.19:
            return ("ellipse", [(min_x, min_y, avg_p), (max_x, max_y, avg_p)])

    return None


# ----------------------------------------------------------------------
# Smart Dark-Classroom -> Printable Student PDF Color Remapping
# ----------------------------------------------------------------------
def remap_color_for_print(hex_color: str, tool: str = "pen") -> str:
    """Remap bright chalkboard ink colors to crisp, high-contrast printable colors."""
    if tool == "highlighter":
        return hex_color
    c = QColor(hex_color)
    if not c.isValid():
        return "#111827"
    r, g, b = c.redF(), c.greenF(), c.blueF()
    if r > 0.8 and g > 0.65 and b < 0.35:
        return "#b45309"  # yellow -> burnt amber
    if b > 0.75 and g > 0.55 and r < 0.45:
        return "#0369a1"  # cyan -> deep cobalt
    if g > 0.68 and r < 0.45:
        return "#15803d"  # bright green -> forest green
    if r > 0.75 and g < 0.45 and b < 0.45:
        return "#dc2626"  # bright red -> crisp crimson
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if lum > 0.78:
        return "#111827"
    return hex_color


def remap_image_for_print(img: QImage, kind: str) -> QImage:
    """Invert white chalkboard LaTeX math images to crisp black ink for printed PDFs."""
    if img.isNull() or kind != "latex_math":
        return img
    rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    # Sample average luminance of opaque pixels
    lum_sum = 0.0
    count = 0
    step = max(1, (w * h) // 1500)
    for idx in range(0, w * h, step):
        y, x = divmod(idx, w)
        col = rgba.pixelColor(x, y)
        if col.alpha() > 80:
            lum_sum += 0.2126 * col.redF() + 0.7152 * col.greenF() + 0.0722 * col.blueF()
            count += 1
    if count == 0 or (lum_sum / count) <= 0.72:
        return rgba
    out = rgba.copy()
    for y in range(h):
        for x in range(w):
            col = out.pixelColor(x, y)
            if col.alpha() > 0:
                out.setPixelColor(x, y, QColor(17, 24, 39, col.alpha()))
    return out


# ----------------------------------------------------------------------
# Shared Vector Rendering (Canvas, Projector, and QPdfWriter Export)
# ----------------------------------------------------------------------
def paint_synthetic_background(
    painter: QPainter,
    rect: QRectF,
    kind: str,
    printable_mode: bool = False,
) -> None:
    """Paint blank, grid, ruled, or chalkboard page backgrounds."""
    if kind == "chalkboard" and not printable_mode:
        painter.fillRect(rect, QColor("#181c20"))
        return
    painter.fillRect(rect, QColor("#ffffff"))
    if kind == "grid":
        step = max(14.0, rect.width() / 28.0)
        pen = QPen(QColor("#d1d5db"), max(0.6, rect.width() / 1600.0))
        painter.setPen(pen)
        x = rect.left() + step
        while x < rect.right():
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = rect.top() + step
        while y < rect.bottom():
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step
    elif kind == "ruled":
        step = max(18.0, rect.height() / 18.0)
        pen = QPen(QColor("#cbd5e1"), max(0.7, rect.width() / 1500.0))
        painter.setPen(pen)
        y = rect.top() + step * 1.4
        while y < rect.bottom():
            painter.drawLine(QPointF(rect.left() + rect.width() * 0.04, y), QPointF(rect.right() - rect.width() * 0.04, y))
            y += step
        margin_pen = QPen(QColor("#fca5a5"), max(0.8, rect.width() / 1400.0))
        painter.setPen(margin_pen)
        mx = rect.left() + rect.width() * 0.10
        painter.drawLine(QPointF(mx, rect.top()), QPointF(mx, rect.bottom()))


def _draw_arrowhead(painter: QPainter, tip: QPointF, tail: QPointF, size: float) -> None:
    ang = math.atan2(tip.y() - tail.y(), tip.x() - tail.x())
    spread = math.radians(26)
    p1 = QPointF(tip.x() - size * math.cos(ang - spread), tip.y() - size * math.sin(ang - spread))
    p2 = QPointF(tip.x() - size * math.cos(ang + spread), tip.y() - size * math.sin(ang + spread))
    painter.drawLine(tip, p1)
    painter.drawLine(tip, p2)


def _paint_stroke(
    painter: QPainter,
    rect: QRectF,
    stroke: InkStroke,
    printable_mode: bool = False,
    selected: bool = False,
) -> None:
    pts = stroke.points
    if len(pts) < 2:
        return
    scale_ref = max(1.0, rect.width())
    base_w = max(1.0, stroke.width * (scale_ref / 900.0))
    hex_c = remap_color_for_print(stroke.color, stroke.tool) if printable_mode else stroke.color
    color = QColor(hex_c)
    if stroke.tool == "highlighter":
        color.setAlpha(90)

    def _to_pt(p: tuple[float, float, float]) -> QPointF:
        return QPointF(rect.left() + p[0] * rect.width(), rect.top() + p[1] * rect.height())

    if selected:
        sel_pen = QPen(QColor("#38bdf8"), max(1.5, base_w * 0.6), Qt.PenStyle.DashLine)
        painter.setPen(sel_pen)
        xs = [rect.left() + p[0] * rect.width() for p in pts]
        ys = [rect.top() + p[1] * rect.height() for p in pts]
        painter.drawRect(QRectF(min(xs) - 4, min(ys) - 4, max(xs) - min(xs) + 8, max(ys) - min(ys) + 8))

    pen_style = Qt.PenStyle.DashLine if (stroke.dashed or stroke.tool == "dashed_line") else Qt.PenStyle.SolidLine
    if stroke.tool in ("line", "arrow", "double_arrow", "dashed_line"):
        p0, p1 = _to_pt(pts[0]), _to_pt(pts[-1])
        pen = QPen(color, base_w, pen_style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(p0, p1)
        head_sz = max(7.0, base_w * 3.8)
        if stroke.tool in ("arrow", "double_arrow"):
            _draw_arrowhead(painter, p1, p0, head_sz)
        if stroke.tool == "double_arrow":
            _draw_arrowhead(painter, p0, p1, head_sz)
        return

    if stroke.tool == "rect":
        p0, p1 = _to_pt(pts[0]), _to_pt(pts[-1])
        pen = QPen(color, base_w, pen_style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(p0, p1).normalized())
        return

    if stroke.tool == "ellipse":
        p0, p1 = _to_pt(pts[0]), _to_pt(pts[-1])
        pen = QPen(color, base_w, pen_style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(p0, p1).normalized())
        return

    if stroke.tool == "curved_arrow":
        p0, p1 = _to_pt(pts[0]), _to_pt(pts[-1])
        mx, my = (p0.x() + p1.x()) * 0.5, (p0.y() + p1.y()) * 0.5
        dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
        ctrl = QPointF(mx - dy * 0.35, my + dx * 0.35)
        path = QPainterPath(p0)
        path.quadTo(ctrl, p1)
        pen = QPen(color, base_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        _draw_arrowhead(painter, p1, ctrl, max(7.0, base_w * 3.8))
        return

    # Freehand pen or highlighter
    draw_pts = smooth_stroke_points(pts, 1) if (stroke.smoothed and len(pts) >= 4) else pts
    for a, b in zip(draw_pts, draw_pts[1:]):
        pr = max(0.25, (a[2] + b[2]) * 0.5)
        w = max(1.0, base_w * (3.2 if stroke.tool == "highlighter" else pr * 1.25))
        pen = QPen(color, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(_to_pt(a), _to_pt(b))


def _paint_chem_stamp(
    painter: QPainter,
    rect: QRectF,
    stamp: ChemStamp,
    printable_mode: bool = False,
    selected: bool = False,
) -> None:
    sr = QRectF(
        rect.left() + stamp.x * rect.width(),
        rect.top() + stamp.y * rect.height(),
        stamp.w * rect.width(),
        stamp.h * rect.height(),
    )
    hex_c = remap_color_for_print(stamp.color, "pen") if printable_mode else stamp.color
    color = QColor(hex_c)
    pen_w = max(1.4, rect.width() / 420.0)
    font = QFont("Sans", max(8, int(sr.height() * 0.11)))
    painter.setFont(font)

    if selected:
        painter.setPen(QPen(QColor("#38bdf8"), 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(sr.adjusted(-3, -3, 3, 3))

    if stamp.kind == "mo_diagram":
        levels = stamp.data.get("levels", [])
        # dashed AO -> MO correlation lines
        if len(levels) >= 4:
            dash = QPen(color, max(0.9, pen_w * 0.55), Qt.PenStyle.DashLine)
            dash.setColor(QColor(color.red(), color.green(), color.blue(), 145))
            painter.setPen(dash)
            l_top = QPointF(sr.left() + levels[0]["x"] * sr.width(), sr.top() + levels[0]["y"] * sr.height())
            r_top = QPointF(sr.left() + (levels[0]["x"] + levels[0]["w"]) * sr.width(), l_top.y())
            l_bot = QPointF(sr.left() + levels[3]["x"] * sr.width(), sr.top() + levels[3]["y"] * sr.height())
            r_bot = QPointF(sr.left() + (levels[3]["x"] + levels[3]["w"]) * sr.width(), l_bot.y())
            ao_l = QPointF(sr.left() + (levels[1]["x"] + levels[1]["w"]) * sr.width(), sr.top() + levels[1]["y"] * sr.height())
            ao_r = QPointF(sr.left() + levels[2]["x"] * sr.width(), sr.top() + levels[2]["y"] * sr.height())
            painter.drawLine(ao_l, l_top)
            painter.drawLine(ao_l, l_bot)
            painter.drawLine(ao_r, r_top)
            painter.drawLine(ao_r, r_bot)

        for lvl in levels:
            lx0 = sr.left() + float(lvl.get("x", 0.2)) * sr.width()
            lx1 = lx0 + float(lvl.get("w", 0.3)) * sr.width()
            ly = sr.top() + float(lvl.get("y", 0.5)) * sr.height()
            painter.setPen(QPen(color, pen_w * 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(lx0, ly), QPointF(lx1, ly))
            lbl = str(lvl.get("label") or "")
            if lbl:
                painter.drawText(QRectF(lx0 - 8, ly + 3, (lx1 - lx0) + 16, sr.height() * 0.16), Qt.AlignmentFlag.AlignCenter, lbl)
            elec = int(lvl.get("electrons", 0))
            mid_x = (lx0 + lx1) * 0.5
            ah = max(8.0, sr.height() * 0.12)
            if elec >= 1:
                ax = mid_x - (ah * 0.26 if elec == 2 else 0.0)
                painter.drawLine(QPointF(ax, ly + ah * 0.45), QPointF(ax, ly - ah * 0.55))
                _draw_arrowhead(painter, QPointF(ax, ly - ah * 0.55), QPointF(ax, ly + ah * 0.45), ah * 0.38)
            if elec >= 2:
                ax = mid_x + ah * 0.26
                painter.drawLine(QPointF(ax, ly - ah * 0.55), QPointF(ax, ly + ah * 0.45))
                _draw_arrowhead(painter, QPointF(ax, ly + ah * 0.45), QPointF(ax, ly - ah * 0.55), ah * 0.38)
        return

    if stamp.kind == "reaction_coord":
        painter.setPen(QPen(color, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        # Axes
        ox, oy = sr.left() + sr.width() * 0.08, sr.bottom() - sr.height() * 0.12
        painter.drawLine(QPointF(ox, oy), QPointF(ox, sr.top() + sr.height() * 0.06))
        painter.drawLine(QPointF(ox, oy), QPointF(sr.right() - sr.width() * 0.04, oy))
        _draw_arrowhead(painter, QPointF(ox, sr.top() + sr.height() * 0.06), QPointF(ox, oy), pen_w * 4.0)
        _draw_arrowhead(painter, QPointF(sr.right() - sr.width() * 0.04, oy), QPointF(ox, oy), pen_w * 4.0)
        # Reaction curve
        path = QPainterPath(QPointF(ox + sr.width() * 0.05, sr.top() + sr.height() * 0.62))
        path.lineTo(ox + sr.width() * 0.22, sr.top() + sr.height() * 0.62)
        path.cubicTo(
            QPointF(ox + sr.width() * 0.34, sr.top() + sr.height() * 0.62),
            QPointF(ox + sr.width() * 0.36, sr.top() + sr.height() * 0.18),
            QPointF(ox + sr.width() * 0.48, sr.top() + sr.height() * 0.18),
        )
        path.cubicTo(
            QPointF(ox + sr.width() * 0.60, sr.top() + sr.height() * 0.18),
            QPointF(ox + sr.width() * 0.62, sr.top() + sr.height() * 0.72),
            QPointF(ox + sr.width() * 0.74, sr.top() + sr.height() * 0.72),
        )
        path.lineTo(sr.right() - sr.width() * 0.08, sr.top() + sr.height() * 0.72)
        painter.drawPath(path)
        painter.drawText(QPointF(ox + sr.width() * 0.10, sr.top() + sr.height() * 0.56), "R")
        painter.drawText(QPointF(ox + sr.width() * 0.44, sr.top() + sr.height() * 0.13), "TS‡")
        painter.drawText(QPointF(ox + sr.width() * 0.72, sr.top() + sr.height() * 0.67), "P")
        if stamp.label:
            painter.drawText(QPointF(ox + sr.width() * 0.52, sr.top() + sr.height() * 0.44), stamp.label)
        return

    if stamp.kind == "axes":
        painter.setPen(QPen(color, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        ox, oy = sr.left() + sr.width() * 0.10, sr.bottom() - sr.height() * 0.12
        top_pt = QPointF(ox, sr.top() + sr.height() * 0.08)
        right_pt = QPointF(sr.right() - sr.width() * 0.06, oy)
        painter.drawLine(QPointF(ox, oy), top_pt)
        painter.drawLine(QPointF(ox, oy), right_pt)
        _draw_arrowhead(painter, top_pt, QPointF(ox, oy), pen_w * 4.2)
        _draw_arrowhead(painter, right_pt, QPointF(ox, oy), pen_w * 4.2)
        painter.drawText(QPointF(ox + 6, top_pt.y() + 10), "y")
        painter.drawText(QPointF(right_pt.x() - 10, oy - 6), "x")
        return

    if stamp.kind == "orbital_p":
        cx, cy = sr.center().x(), sr.center().y()
        rx, ry = sr.width() * 0.24, sr.height() * 0.20
        pos_fill = QColor(color.red(), color.green(), color.blue(), 135)
        neg_fill = QColor(239, 68, 68, 130)
        painter.setPen(QPen(color, pen_w))
        painter.setBrush(pos_fill)
        painter.drawEllipse(QPointF(cx, cy - ry * 1.1), rx, ry * 1.05)
        painter.setBrush(neg_fill)
        painter.drawEllipse(QPointF(cx, cy + ry * 1.1), rx, ry * 1.05)
        painter.setPen(QColor("#ffffff") if not printable_mode else QColor("#111827"))
        painter.drawText(QRectF(cx - 10, cy - ry * 1.45, 20, 20), Qt.AlignmentFlag.AlignCenter, "+")
        painter.drawText(QRectF(cx - 10, cy + ry * 0.75, 20, 20), Qt.AlignmentFlag.AlignCenter, "−")
        return

    if stamp.kind == "orbital_d":
        cx, cy = sr.center().x(), sr.center().y()
        r_lobe = min(sr.width(), sr.height()) * 0.20
        offset = r_lobe * 1.15
        pos_fill = QColor(color.red(), color.green(), color.blue(), 135)
        neg_fill = QColor(239, 68, 68, 130)
        painter.setPen(QPen(color, pen_w))
        for dx, dy, is_pos in ((-offset, -offset, True), (offset, offset, True), (offset, -offset, False), (-offset, offset, False)):
            painter.setBrush(pos_fill if is_pos else neg_fill)
            painter.drawEllipse(QPointF(cx + dx, cy + dy), r_lobe, r_lobe)
        return

    if stamp.kind == "symmetry_axis":
        painter.setPen(QPen(color, pen_w * 1.1, Qt.PenStyle.DashDotLine, Qt.PenCapStyle.RoundCap))
        cx = sr.center().x()
        painter.drawLine(QPointF(cx, sr.top()), QPointF(cx, sr.bottom()))
        if stamp.label:
            painter.drawText(QPointF(cx + 6, sr.top() + 14), stamp.label)
        return

    if stamp.kind == "curly_arrow":
        p0 = QPointF(sr.left() + sr.width() * 0.1, sr.bottom() - sr.height() * 0.2)
        p1 = QPointF(sr.right() - sr.width() * 0.1, sr.bottom() - sr.height() * 0.25)
        ctrl = QPointF(sr.center().x(), sr.top() - sr.height() * 0.15)
        path = QPainterPath(p0)
        path.quadTo(ctrl, p1)
        painter.setPen(QPen(color, pen_w * 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        _draw_arrowhead(painter, p1, ctrl, pen_w * 4.5)
        return

    # text_note
    painter.setPen(QPen(color, max(1.0, pen_w * 0.7)))
    bg = QColor(255, 255, 255, 220) if printable_mode else QColor(24, 28, 32, 200)
    painter.setBrush(bg)
    painter.drawRoundedRect(sr, 6, 6)
    painter.drawText(sr.adjusted(6, 4, -6, -4), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, stamp.label or "Note")


def paint_board_annotations(
    painter: QPainter,
    rect: QRectF,
    strokes: list[InkStroke],
    stamps: list[ChemStamp],
    images: list[CanvasImage],
    *,
    printable_mode: bool = False,
    selected_ids: set[str] | None = None,
) -> None:
    """Paint images, chemistry stamps, and ink strokes onto a normalized board rectangle."""
    sel = selected_ids or set()
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    for im in images:
        qimg = im.to_qimage()
        if qimg.isNull():
            continue
        if printable_mode:
            qimg = remap_image_for_print(qimg, im.kind)
        ir = QRectF(
            rect.left() + im.x * rect.width(),
            rect.top() + im.y * rect.height(),
            im.w * rect.width(),
            im.h * rect.height(),
        )
        painter.drawImage(ir, qimg)
        if im.id in sel:
            painter.setPen(QPen(QColor("#38bdf8"), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(ir.adjusted(-2, -2, 2, 2))
            # bottom-right resize handle
            painter.fillRect(QRectF(ir.right() - 8, ir.bottom() - 8, 10, 10), QColor("#38bdf8"))

    for st in stamps:
        _paint_chem_stamp(painter, rect, st, printable_mode=printable_mode, selected=(st.id in sel))
        if st.id in sel:
            sr = QRectF(
                rect.left() + st.x * rect.width(),
                rect.top() + st.y * rect.height(),
                st.w * rect.width(),
                st.h * rect.height(),
            )
            painter.fillRect(QRectF(sr.right() - 8, sr.bottom() - 8, 10, 10), QColor("#38bdf8"))

    for s in strokes:
        _paint_stroke(painter, rect, s, printable_mode=printable_mode, selected=(s.id in sel))

    painter.restore()
