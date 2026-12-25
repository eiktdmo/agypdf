"""Beamer live-reload watcher, SyncTeX -> agemacs resolver, and agymol 3D snapshot bridge."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PyQt6.QtCore import QFileSystemWatcher, QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QImage

from .ipc import request_agymol_export_figure
from .pdf_engine import get_page_count

_FRAME_RE = re.compile(r"\\begin\{frame\}")


def resolve_tex_source(
    pdf_path: Path,
    page_index: int = 0,
    norm_x: float = 0.5,
    norm_y: float = 0.5,
    page_w_pt: float = 453.0,
    page_h_pt: float = 340.0,
) -> tuple[Path, int] | None:
    """Resolve the .tex source file and approximate line for a PDF slide page."""
    pdf = Path(pdf_path).resolve()
    synctex = shutil.which("synctex")
    synctex_file_gz = Path(f"{pdf.with_suffix('')}.synctex.gz")
    synctex_file = Path(f"{pdf.with_suffix('')}.synctex")
    if synctex and (synctex_file_gz.is_file() or synctex_file.is_file()):
        x_pt = max(0.0, min(1.0, norm_x)) * page_w_pt
        y_pt = max(0.0, min(1.0, norm_y)) * page_h_pt
        try:
            res = subprocess.run(
                [synctex, "edit", "-o", f"{page_index + 1}:{x_pt:.1f}:{y_pt:.1f}:{pdf}"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=5,
                check=False,
            )
            inp: str | None = None
            ln: int | None = None
            for raw in res.stdout.splitlines():
                s = raw.strip()
                if s.startswith("Input:") and inp is None:
                    inp = s[len("Input:") :].strip()
                elif s.startswith("Line:") and ln is None:
                    try:
                        ln = int(s[len("Line:") :].strip())
                    except ValueError:
                        ln = None
                if inp and ln is not None:
                    cand = Path(inp)
                    if cand.is_file():
                        return (cand.resolve(), max(1, ln))
        except Exception:
            pass

    # Fallback: locate <stem>.tex in same folder or parent (for agemacs .build/ dirs)
    stem = pdf.stem
    candidates = [
        pdf.parent / f"{stem}.tex",
        pdf.parent.parent / f"{stem}.tex",
    ]
    for cand in candidates:
        if cand.is_file():
            text = cand.read_text(encoding="utf-8", errors="replace")
            frame_lines = [i + 1 for i, line in enumerate(text.splitlines()) if _FRAME_RE.search(line)]
            if frame_lines:
                idx = max(0, min(page_index, len(frame_lines) - 1))
                return (cand.resolve(), frame_lines[idx])
            return (cand.resolve(), 1)
    return None


class PdfReloadWatcher(QObject):
    """Debounced file watcher that detects recompiled Beamer/LaTeX PDFs safely."""

    pdf_changed = pyqtSignal(object)  # Path

    def __init__(self, parent: QObject | None = None, debounce_ms: int = 450) -> None:
        super().__init__(parent)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_fs_event)
        self._watcher.directoryChanged.connect(self._on_fs_event)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(self._check_and_emit)
        self._pdf_path: Path | None = None
        self._last_sig: tuple[int, int] | None = None

    def watch(self, pdf_path: Path | None) -> None:
        old_files = self._watcher.files()
        old_dirs = self._watcher.directories()
        if old_files:
            self._watcher.removePaths(old_files)
        if old_dirs:
            self._watcher.removePaths(old_dirs)
        self._pdf_path = Path(pdf_path).resolve() if pdf_path else None
        self._last_sig = self._stat_sig(self._pdf_path)
        if self._pdf_path is not None:
            if self._pdf_path.parent.is_dir():
                self._watcher.addPath(str(self._pdf_path.parent))
            if self._pdf_path.is_file():
                self._watcher.addPath(str(self._pdf_path))

    @staticmethod
    def _stat_sig(path: Path | None) -> tuple[int, int] | None:
        if path is None or not path.is_file():
            return None
        try:
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _on_fs_event(self, _changed: str) -> None:
        if self._pdf_path is not None:
            self._timer.start()

    def _check_and_emit(self) -> None:
        p = self._pdf_path
        if p is None or not p.is_file():
            return
        # Re-add file watch if compiler atomically replaced the file
        if str(p) not in self._watcher.files():
            self._watcher.addPath(str(p))
        sig = self._stat_sig(p)
        if sig is None or sig == self._last_sig or sig[1] <= 0:
            return
        if get_page_count(p) <= 0:
            return
        self._last_sig = sig
        self.pdf_changed.emit(p)


class AgymolSnapshotBridge(QObject):
    """Requests a live 3D figure PNG from agymolden over IPC and polls for completion."""

    snapshot_ready = pyqtSignal(object, str)  # (QImage, mol_path)
    snapshot_failed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(120)
        self._poll_timer.timeout.connect(self._poll)
        self._pending_path: Path | None = None
        self._pending_mol: str = ""
        self._deadline: float = 0.0

    def request_snapshot(
        self,
        mol_path: str = "",
        bg_mode: str = "transparent",
        timeout_ms: int = 3500,
    ) -> bool:
        fd, raw_name = tempfile.mkstemp(prefix="agypdf_mol_", suffix=".png")
        try:
            import os

            os.close(fd)
        except OSError:
            pass
        out_png = Path(raw_name)
        try:
            out_png.unlink(missing_ok=True)
        except OSError:
            pass
        sent = request_agymol_export_figure(out_png, mol_path=mol_path, bg_mode=bg_mode)
        if not sent:
            self.snapshot_failed.emit("agymol is not running (launch it or press M to open a pinned molecule).")
            return False
        self._pending_path = out_png
        self._pending_mol = mol_path
        self._deadline = time.monotonic() + (timeout_ms / 1000.0)
        self._poll_timer.start()
        return True

    def _poll(self) -> None:
        p = self._pending_path
        if p is None:
            self._poll_timer.stop()
            return
        if p.is_file() and p.stat().st_size > 0:
            img = QImage(str(p))
            if not img.isNull():
                self._poll_timer.stop()
                mol = self._pending_mol
                self._pending_path = None
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
                self.snapshot_ready.emit(img, mol)
                return
        if time.monotonic() >= self._deadline:
            self._poll_timer.stop()
            self._pending_path = None
            self.snapshot_failed.emit("Timed out waiting for 3D snapshot from agymol.")
