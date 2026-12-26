"""Inline LaTeX math stamp renderer (pdflatex -> pypdfium2 with Unicode fallback) and dialog."""

from __future__ import annotations

import functools
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

CHEM_MATH_PRESETS: list[tuple[str, str]] = [
    ("Schrödinger", r"\hat{H}\psi = E\psi"),
    ("Eyring ΔG‡", r"\Delta G^\ddagger = -RT\ln K"),
    ("TST Rate", r"k = \frac{k_B T}{h} e^{-\Delta G^\ddagger / RT}"),
    ("LCAO-MO", r"\Psi_{\text{MO}} = \sum_i c_i \phi_i"),
    ("Equilibrium", r"A + B \rightleftharpoons C"),
]

_UNICODE_SUBS: list[tuple[str, str]] = [
    (r"\hat{H}", "Ĥ"),
    (r"\hat{T}", "T̂"),
    (r"\hat{V}", "V̂"),
    (r"\rightleftharpoons", "⇌"),
    (r"\ddagger", "‡"),
    (r"\dagger", "†"),
    (r"\hbar", "ℏ"),
    (r"\nabla", "∇"),
    (r"\partial", "∂"),
    (r"\infty", "∞"),
    (r"\sum", "∑"),
    (r"\int", "∫"),
    (r"\prod", "∏"),
    (r"\cdot", "·"),
    (r"\times", "×"),
    (r"\pm", "±"),
    (r"\approx", "≈"),
    (r"\neq", "≠"),
    (r"\leq", "≤"),
    (r"\geq", "≥"),
    (r"\to", "→"),
    (r"\rightarrow", "→"),
    (r"\leftarrow", "←"),
    (r"\Rightarrow", "⇒"),
    (r"\alpha", "α"),
    (r"\beta", "β"),
    (r"\gamma", "γ"),
    (r"\delta", "δ"),
    (r"\Delta", "Δ"),
    (r"\epsilon", "ε"),
    (r"\varepsilon", "ε"),
    (r"\theta", "θ"),
    (r"\lambda", "λ"),
    (r"\mu", "μ"),
    (r"\nu", "ν"),
    (r"\pi", "π"),
    (r"\rho", "ρ"),
    (r"\sigma", "σ"),
    (r"\Sigma", "Σ"),
    (r"\phi", "ϕ"),
    (r"\Phi", "Φ"),
    (r"\psi", "ψ"),
    (r"\Psi", "Ψ"),
    (r"\omega", "ω"),
    (r"\Omega", "Ω"),
    (r"\ln", "ln"),
    (r"\exp", "exp"),
    (r"\sin", "sin"),
    (r"\cos", "cos"),
]


def _latex_to_unicode(expr: str) -> str:
    txt = expr.strip()
    txt = re.sub(r"\\text\{([^}]*)\}", r"\1", txt)
    txt = re.sub(r"\\mathrm\{([^}]*)\}", r"\1", txt)
    txt = re.sub(r"\\frac\{([^}]*)\}\{([^}]*)\}", r"(\1)/(\2)", txt)
    for src, dst in _UNICODE_SUBS:
        txt = txt.replace(src, dst)
    txt = re.sub(r"\^\{([^}]*)\}", r"^\1", txt)
    txt = re.sub(r"_\{([^}]*)\}", r"_\1", txt)
    txt = txt.replace("{", "").replace("}", "")
    return txt


def _trim_transparent(img: QImage, pad: int = 4) -> QImage:
    if img.isNull():
        return img
    rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    min_x, min_y, max_x, max_y = w, h, -1, -1
    for y in range(h):
        for x in range(w):
            if rgba.pixelColor(x, y).alpha() > 8:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if max_x < min_x or max_y < min_y:
        return rgba
    x0 = max(0, min_x - pad)
    y0 = max(0, min_y - pad)
    x1 = min(w - 1, max_x + pad)
    y1 = min(h - 1, max_y + pad)
    return rgba.copy(x0, y0, x1 - x0 + 1, y1 - y0 + 1)


def _tint_from_white_bg(img: QImage, color_hex: str) -> QImage:
    rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
    target = QColor(color_hex)
    tr, tg, tb = target.red(), target.green(), target.blue()
    w, h = rgba.width(), rgba.height()
    out = QImage(w, h, QImage.Format.Format_RGBA8888)
    out.fill(Qt.GlobalColor.transparent)
    for y in range(h):
        for x in range(w):
            c = rgba.pixelColor(x, y)
            gray = int(0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue())
            alpha = max(0, min(255, 255 - gray))
            if alpha > 10:
                out.setPixelColor(x, y, QColor(tr, tg, tb, alpha))
    return _trim_transparent(out, pad=6)


def _render_via_pdflatex(expr: str, color_hex: str, dpi: int) -> QImage | None:
    pdflatex = shutil.which("pdflatex")
    if not pdflatex:
        return None
    tex_src = (
        "\\documentclass[border=4pt]{standalone}\n"
        "\\usepackage{amsmath,amssymb,xcolor}\n"
        "\\begin{document}\n"
        f"$\\displaystyle {expr}$\n"
        "\\end{document}\n"
    )
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]
    except ImportError:
        return None

    _FORBIDDEN_TEX = ("\\write18", "\\input", "\\include", "\\openin", "\\openout", "\\catcode", "\\verbatiminput")
    if any(tok in expr.lower() for tok in _FORBIDDEN_TEX):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        tex_file = tmp_path / "eq.tex"
        pdf_file = tmp_path / "eq.pdf"
        tex_file.write_text(tex_src, encoding="utf-8")
        try:
            res = subprocess.run(
                [pdflatex, "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "eq.tex"],
                cwd=str(tmp_path),
                capture_output=True,
                timeout=6,
                check=False,
            )
        except Exception:
            return None
        if res.returncode != 0 or not pdf_file.is_file():
            return None
        try:
            doc = pdfium.PdfDocument(str(pdf_file))
            try:
                if len(doc) == 0:
                    return None
                bmp = doc[0].render(scale=dpi / 72.0, rev_byteorder=True)
                fmt_map = {
                    1: QImage.Format.Format_Grayscale8,
                    3: QImage.Format.Format_RGB888,
                    4: QImage.Format.Format_RGBA8888,
                }
                qfmt = fmt_map.get(getattr(bmp, "n_channels", 3))
                if qfmt is not None:
                    raw = QImage(bytes(bmp.buffer), bmp.width, bmp.height, bmp.stride, qfmt).copy()
                else:
                    pil_img = bmp.to_pil().convert("RGBA")
                    raw = QImage(
                        pil_img.tobytes("raw", "RGBA"),
                        pil_img.width,
                        pil_img.height,
                        QImage.Format.Format_RGBA8888,
                    ).copy()
                return _tint_from_white_bg(raw, color_hex)
            finally:
                if hasattr(doc, "close"):
                    doc.close()
        except Exception:
            return None


def _render_unicode_fallback(expr: str, color_hex: str, dpi: int) -> QImage:
    text = _latex_to_unicode(expr) or "equation"
    px_size = max(18, int(dpi * 0.16))
    font = QFont("Serif", px_size)
    font.setItalic(True)
    fm = QFontMetricsF(font)
    br = fm.boundingRect(text)
    w = max(64, int(br.width() + 36))
    h = max(36, int(br.height() + 28))
    img = QImage(w, h, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setFont(font)
    p.setPen(QColor(color_hex))
    p.drawText(img.rect(), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return _trim_transparent(img, pad=6)


@functools.lru_cache(maxsize=64)
def _render_cached(expr: str, color_hex: str, dpi: int, use_pdflatex: bool) -> QImage:
    if use_pdflatex:
        rendered = _render_via_pdflatex(expr, color_hex, dpi)
        if rendered is not None and not rendered.isNull():
            return rendered
    return _render_unicode_fallback(expr, color_hex, dpi)


def render_latex_to_qimage(
    expr: str,
    color_hex: str = "#ffffff",
    dpi: int = 240,
    use_pdflatex: bool = True,
) -> QImage:
    """Render a LaTeX math expression to a transparent QImage (cached)."""
    clean = (expr or "").strip().strip("$").strip()
    if not clean:
        return QImage()
    return _render_cached(clean, color_hex, int(dpi), bool(use_pdflatex)).copy()


class LatexStampDialog(QDialog):
    """Dialog for typing/previewing an inline LaTeX math stamp."""

    def __init__(
        self,
        initial_expr: str = r"\hat{H}\psi = E\psi",
        default_color: str = "#ffffff",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Inline LaTeX Math Stamp")
        self.resize(520, 260)
        self._rendered = QImage()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Presets:"))
        for label, tex in CHEM_MATH_PRESETS:
            b = QPushButton(label)
            b.clicked.connect(lambda _c=False, t=tex: self.expr_edit.setText(t))
            preset_row.addWidget(b)
        preset_row.addStretch(1)
        lay.addLayout(preset_row)

        input_row = QHBoxLayout()
        self.expr_edit = QLineEdit(initial_expr)
        self.expr_edit.setPlaceholderText(r"e.g. \Delta G^\ddagger = -RT \ln K")
        self.expr_edit.textChanged.connect(self._update_preview)
        input_row.addWidget(self.expr_edit, 1)

        self.color_combo = QComboBox()
        self.color_combo.addItem("White", "#ffffff")
        self.color_combo.addItem("Black", "#111827")
        self.color_combo.addItem("Cyan", "#38bdf8")
        self.color_combo.addItem("Red", "#ef4444")
        self.color_combo.addItem("Yellow", "#facc15")
        idx = self.color_combo.findData(default_color)
        if idx >= 0:
            self.color_combo.setCurrentIndex(idx)
        self.color_combo.currentIndexChanged.connect(self._update_preview)
        input_row.addWidget(self.color_combo)
        lay.addLayout(input_row)

        self.preview_lbl = QLabel("Preview")
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setMinimumHeight(90)
        self.preview_lbl.setStyleSheet("background: #232629; border: 1px solid #4d545c; border-radius: 6px;")
        lay.addWidget(self.preview_lbl, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        self._update_preview()

    def _update_preview(self) -> None:
        expr = self.expr_edit.text().strip()
        color = str(self.color_combo.currentData() or "#ffffff")
        if not expr:
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setText("Type a LaTeX equation above")
            self._rendered = QImage()
            return
        img = render_latex_to_qimage(expr, color_hex=color, dpi=180, use_pdflatex=False)
        self._rendered = img
        if not img.isNull():
            pix = QPixmap.fromImage(img).scaled(460, 80, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.preview_lbl.setPixmap(pix)

    def expression(self) -> str:
        return self.expr_edit.text().strip()

    def color_hex(self) -> str:
        return str(self.color_combo.currentData() or "#ffffff")

    def render_final(self, dpi: int = 240) -> QImage:
        return render_latex_to_qimage(self.expression(), color_hex=self.color_hex(), dpi=dpi, use_pdflatex=True)
