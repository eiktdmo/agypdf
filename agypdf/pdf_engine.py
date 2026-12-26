"""PDF rendering, text/DOI extraction, BibTeX formatting, and annotated PDF export."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from PyQt6.QtCore import QMarginsF, QPointF, QRectF, QSizeF, Qt
from PyQt6.QtGui import QColor, QImage, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-3]\d)\b")


@dataclass
class PdfMetadata:
    title: str
    authors: str
    year: str
    doi: str
    cite_key: str
    page_count: int
    full_text: str


def has_pdf_backend() -> bool:
    """Return True if pypdfium2, PyMuPDF (fitz), or pdftoppm is available."""
    for mod in ("pypdfium2", "fitz"):
        try:
            __import__(mod)
            return True
        except ImportError:
            pass
    return bool(shutil.which("pdftoppm"))


def get_page_count(pdf_path: Path) -> int:
    """Return total page count of a PDF file."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            return len(doc)
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        pass
    try:
        import fitz  # type: ignore[import-not-found]

        doc = fitz.open(str(pdf_path))
        try:
            return len(doc)
        finally:
            doc.close()
    except Exception:
        pass
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        res = subprocess.run([pdfinfo, str(pdf_path)], capture_output=True, text=True, timeout=15)
        for line in res.stdout.splitlines():
            if line.lower().startswith("pages:"):
                try:
                    return int(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
    return 0


def render_pdf_pages(
    pdf_path: Path,
    dpi: int = 130,
    page_indices: Iterable[int] | None = None,
    invert_colors: bool = False,
) -> list[QImage]:
    """Render all or selected PDF pages to QImages via pypdfium2 -> fitz -> pdftoppm."""
    scale = dpi / 72.0
    images: list[QImage] = []

    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            indices = list(range(len(doc))) if page_indices is None else [i for i in page_indices if 0 <= i < len(doc)]
            for i in indices:
                bmp = doc[i].render(scale=scale, rev_byteorder=True)
                if hasattr(bmp, "buffer"):
                    fmt_map = {
                        1: QImage.Format.Format_Grayscale8,
                        3: QImage.Format.Format_RGB888,
                        4: QImage.Format.Format_RGBA8888,
                    }
                    qfmt = fmt_map.get(getattr(bmp, "n_channels", 3))
                    if qfmt is not None:
                        img = QImage(bytes(bmp.buffer), bmp.width, bmp.height, bmp.stride, qfmt).copy()
                        if invert_colors:
                            img.invertPixels(QImage.InvertMode.InvertRgb)
                        images.append(img)
                        continue
                pil_img = bmp.to_pil().convert("RGBA")
                img = QImage(
                    pil_img.tobytes("raw", "RGBA"),
                    pil_img.width,
                    pil_img.height,
                    QImage.Format.Format_RGBA8888,
                ).copy()
                if invert_colors:
                    img.invertPixels(QImage.InvertMode.InvertRgb)
                images.append(img)
            return images
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        pass

    try:
        import fitz  # type: ignore[import-not-found]

        doc = fitz.open(str(pdf_path))
        try:
            mat = fitz.Matrix(scale, scale)
            indices = list(range(len(doc))) if page_indices is None else [i for i in page_indices if 0 <= i < len(doc)]
            for i in indices:
                pix = doc[i].get_pixmap(matrix=mat, alpha=True)
                img = QImage(bytes(pix.samples), pix.width, pix.height, pix.stride, QImage.Format.Format_RGBA8888).copy()
                if invert_colors:
                    img.invertPixels(QImage.InvertMode.InvertRgb)
                images.append(img)
            return images
        finally:
            doc.close()
    except Exception:
        pass

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "page"
            cmd = [pdftoppm, "-png", "-r", str(dpi)]
            if page_indices is not None:
                idx_list = sorted(set(page_indices))
                if idx_list:
                    cmd.extend(["-f", str(idx_list[0] + 1), "-l", str(idx_list[-1] + 1)])
            cmd.extend([str(pdf_path), str(prefix)])
            subprocess.run(cmd, capture_output=True, timeout=60, check=False)
            for png in sorted(Path(tmp).glob("page-*.png")):
                img = QImage(str(png))
                if not img.isNull():
                    if invert_colors:
                        img.invertPixels(QImage.InvertMode.InvertRgb)
                    images.append(img)
    return images


def extract_pdf_toc(pdf_path: Path) -> list[tuple[int, str, int]]:
    """Extract PDF Table of Contents as (level, title, 0-based page_index)."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            out: list[tuple[int, str, int]] = []
            for item in doc.get_toc():
                try:
                    lvl = int(getattr(item, "level", 0) or 0)
                    title = str(getattr(item, "title", "") or "").strip()
                    pidx = getattr(item, "page_index", None)
                    if title and isinstance(pidx, int) and pidx >= 0:
                        out.append((lvl, title, pidx))
                except Exception:
                    continue
            return out
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        return []


def extract_page_text(pdf_path: Path, page_index: int) -> str:
    """Extract plain text from a single 0-based PDF page."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            if not (0 <= page_index < len(doc)):
                return ""
            tp = doc[page_index].get_textpage()
            try:
                return tp.get_text_range() or ""
            finally:
                if hasattr(tp, "close"):
                    tp.close()
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        return ""


def search_pdf_text(
    pdf_path: Path, query: str, max_hits: int = 300
) -> list[tuple[int, float, float, float, float]]:
    """Search PDF text and return normalized (page_idx, x, y, w, h) match rects (top-left origin)."""
    q = query.strip()
    if not q:
        return []
    hits: list[tuple[int, float, float, float, float]] = []
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            for pidx in range(len(doc)):
                if len(hits) >= max_hits:
                    break
                page = doc[pidx]
                pw, ph = page.get_size()
                pw = max(1.0, float(pw))
                ph = max(1.0, float(ph))
                tp = page.get_textpage()
                try:
                    searcher = tp.search(q, match_case=False, match_whole_word=False)
                    while len(hits) < max_hits:
                        m = searcher.get_next()
                        if m is None:
                            break
                        char_idx, count = m
                        rect_added = False
                        try:
                            for r_idx in range(tp.count_rects(char_idx, count)):
                                l, b, r, t = tp.get_rect(r_idx)
                                nx = max(0.0, min(1.0, l / pw))
                                ny = max(0.0, min(1.0, 1.0 - t / ph))
                                nw = max(0.005, min(1.0 - nx, (r - l) / pw))
                                nh = max(0.005, min(1.0 - ny, (t - b) / ph))
                                hits.append((pidx, nx, ny, nw, nh))
                                rect_added = True
                        except Exception:
                            pass
                        if not rect_added:
                            hits.append((pidx, 0.05, 0.05, 0.9, 0.04))
                finally:
                    if hasattr(tp, "close"):
                        tp.close()
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        return []
    return hits


def extract_pdf_text(pdf_path: Path, max_pages: int = 40) -> tuple[str, int]:
    """Extract text and page count from a PDF using pypdfium2, fitz, or pdftotext."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            total = len(doc)
            chunks = []
            for i in range(min(total, max_pages)):
                tp = doc[i].get_textpage()
                try:
                    chunks.append(tp.get_text_range() or "")
                finally:
                    if hasattr(tp, "close"):
                        tp.close()
            return "\n".join(chunks), total
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        pass

    try:
        import fitz  # type: ignore[import-not-found]

        doc = fitz.open(str(pdf_path))
        try:
            total = len(doc)
            chunks = [doc[i].get_text("text") for i in range(min(total, max_pages))]
            return "\n".join(chunks), total
        finally:
            doc.close()
    except Exception:
        pass

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        res = subprocess.run(
            [pdftotext, "-l", str(max_pages), str(pdf_path), "-"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
        return res.stdout, get_page_count(pdf_path)

    return "", get_page_count(pdf_path)


def extract_per_page_texts(pdf_path: Path) -> list[str]:
    """Extract text for each page separately (used for Beamer content-hash anchoring)."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            out: list[str] = []
            for i in range(len(doc)):
                tp = doc[i].get_textpage()
                try:
                    out.append(tp.get_text_range() or "")
                finally:
                    if hasattr(tp, "close"):
                        tp.close()
            return out
        finally:
            if hasattr(doc, "close"):
                doc.close()
    except Exception:
        pass
    try:
        import fitz  # type: ignore[import-not-found]

        doc = fitz.open(str(pdf_path))
        try:
            return [doc[i].get_text("text") for i in range(len(doc))]
        finally:
            doc.close()
    except Exception:
        pass
    return [""] * get_page_count(pdf_path)


def extract_doi(text: str) -> str:
    """Return the first DOI found in text, stripping trailing punctuation."""
    m = DOI_RE.search(text or "")
    if not m:
        return ""
    return m.group(1).rstrip(".,;)]}")


def make_cite_key(authors: str, year: str, title: str, fallback_stem: str) -> str:
    """Generate a clean BibTeX key like 'Ortega2025Quantum'."""
    first_author = ""
    if authors:
        token = re.split(r"[,;&]|\band\b", authors, maxsplit=1)[0].strip()
        parts = re.findall(r"[A-Za-z]+", token)
        if parts:
            first_author = parts[-1]
    if not first_author:
        parts = re.findall(r"[A-Za-z]+", fallback_stem)
        first_author = parts[0] if parts else "Paper"
    yr = year if re.fullmatch(r"\d{4}", year or "") else "nd"
    stop = {"the", "and", "for", "with", "from", "into", "using", "study", "analysis", "via"}
    title_words = [w for w in re.findall(r"[A-Za-z]{3,}", title or "") if w.lower() not in stop]
    kw = title_words[0].capitalize() if title_words else ""
    return f"{first_author.capitalize()}{yr}{kw}"


def extract_metadata(pdf_path: Path) -> PdfMetadata:
    """Extract heuristic metadata, DOI, and full text from a PDF."""
    full_text, page_count = extract_pdf_text(pdf_path)
    doi = extract_doi(full_text)
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    title = pdf_path.stem.replace("_", " ").replace("-", " ")
    for ln in lines[:12]:
        if len(ln) >= 12 and not ln.lower().startswith(("http", "doi", "page ", "journal", "issn", "received")):
            title = ln[:160]
            break
    authors = ""
    if len(lines) >= 2:
        for ln in lines[1:8]:
            if ln != title and 4 < len(ln) < 140 and "," in ln:
                authors = ln
                break
    ym = YEAR_RE.search(full_text[:2500]) or YEAR_RE.search(pdf_path.stem)
    year = ym.group(1) if ym else ""
    cite_key = make_cite_key(authors, year, title, pdf_path.stem)
    return PdfMetadata(
        title=title,
        authors=authors,
        year=year,
        doi=doi,
        cite_key=cite_key,
        page_count=page_count,
        full_text=full_text,
    )


def format_bibtex(
    cite_key: str,
    title: str,
    authors: str = "",
    year: str = "",
    doi: str = "",
    file_path: str = "",
) -> str:
    """Format a clean BibTeX @article entry."""
    lines = [f"@article{{{cite_key},"]
    if title:
        lines.append(f"  title = {{{{{title}}}}},")
    if authors:
        lines.append(f"  author = {{{authors}}},")
    if year:
        lines.append(f"  year = {{{year}}},")
    if doi:
        lines.append(f"  doi = {{{doi}}},")
    if file_path:
        lines.append(f"  file = {{{file_path}}},")
    lines.append("}")
    return "\n".join(lines)


def export_annotated_pdf(
    page_images: list[QImage],
    page_strokes: dict[int, list[dict]],
    output_path: Path,
    dpi: int = 150,
) -> Path:
    """Render PDF page images + normalized Wacom strokes into a new PDF file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(output_path))
    writer.setResolution(dpi)

    painter = QPainter()
    started = False
    try:
        for idx, img in enumerate(page_images):
            w_mm = max(50.0, img.width() * 25.4 / dpi)
            h_mm = max(50.0, img.height() * 25.4 / dpi)
            page_size = QPageSize(QSizeF(w_mm, h_mm), QPageSize.Unit.Millimeter)
            layout = QPageLayout(page_size, QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0))
            writer.setPageLayout(layout)
            if not started:
                if not painter.begin(writer):
                    raise RuntimeError(f"Could not open PDF writer for {output_path}")
                started = True
            else:
                writer.newPage()

            target = QRectF(0, 0, writer.width(), writer.height())
            painter.drawImage(target, img)

            for stroke in page_strokes.get(idx, []):
                pts = stroke.get("points", [])
                if len(pts) < 2:
                    continue
                color = QColor(stroke.get("color", "#ef4444"))
                tool = stroke.get("tool", "pen")
                if tool == "highlighter":
                    color.setAlpha(95)
                base_w = float(stroke.get("width", 3.0))
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                for p0, p1 in zip(pts, pts[1:]):
                    x0, y0, pr0 = p0
                    x1, y1, pr1 = p1
                    pressure = max(0.25, (pr0 + pr1) * 0.5)
                    width_px = max(1.0, base_w * (2.6 if tool == "highlighter" else pressure))
                    pen = QPen(color, width_px, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                    painter.setPen(pen)
                    painter.drawLine(
                        QPointF(x0 * target.width(), y0 * target.height()),
                        QPointF(x1 * target.width(), y1 * target.height()),
                    )
    finally:
        if started:
            painter.end()
    return output_path


def export_session_pdf(
    session,
    original_pdf_images: list[QImage],
    output_path: Path,
    *,
    dpi: int = 150,
    printable_mode: bool = True,
    include_split_boards: bool = True,
    include_inserted_pages: bool = True,
) -> Path:
    """Export a DocumentSession (PDF + inserted pages + split derivation boards + stamps/ink/LaTeX)."""
    from .annotations import paint_board_annotations, paint_synthetic_background

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(output_path))
    writer.setResolution(dpi)

    painter = QPainter()
    started = False
    try:
        for page in session.pages:
            if page.kind != "pdf" and not include_inserted_pages:
                continue

            base_img: QImage | None = None
            if page.kind == "pdf" and page.pdf_page_index is not None and 0 <= page.pdf_page_index < len(original_pdf_images):
                base_img = original_pdf_images[page.pdf_page_index]

            base_w_mm = max(80.0, (base_img.width() * 25.4 / dpi) if base_img and not base_img.isNull() else 254.0)
            base_h_mm = max(60.0, (base_img.height() * 25.4 / dpi) if base_img and not base_img.isNull() else (254.0 / max(0.5, page.aspect_ratio)))
            paired = bool(include_split_boards and page.has_split_content())
            page_w_mm = base_w_mm * 2.0 + 4.0 if paired else base_w_mm

            page_size = QPageSize(QSizeF(page_w_mm, base_h_mm), QPageSize.Unit.Millimeter)
            layout = QPageLayout(page_size, QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0))
            writer.setPageLayout(layout)
            if not started:
                if not painter.begin(writer):
                    raise RuntimeError(f"Could not open PDF writer for {output_path}")
                started = True
            else:
                writer.newPage()

            full_w = float(writer.width())
            full_h = float(writer.height())
            if paired:
                half_w = (full_w - 6.0) * 0.5
                primary_rect = QRectF(0, 0, half_w, full_h)
                split_rect = QRectF(half_w + 6.0, 0, half_w, full_h)
            else:
                primary_rect = QRectF(0, 0, full_w, full_h)
                split_rect = None

            if page.kind == "pdf" and base_img is not None and not base_img.isNull():
                painter.drawImage(primary_rect, base_img)
            else:
                paint_synthetic_background(painter, primary_rect, page.kind, printable_mode=printable_mode)

            paint_board_annotations(
                painter,
                primary_rect,
                page.strokes,
                page.stamps,
                page.images,
                printable_mode=printable_mode,
            )

            if split_rect is not None:
                paint_synthetic_background(painter, split_rect, page.split_bg, printable_mode=printable_mode)
                paint_board_annotations(
                    painter,
                    split_rect,
                    page.split_strokes,
                    page.split_stamps,
                    page.split_images,
                    printable_mode=printable_mode,
                )
                painter.setPen(QPen(QColor("#94a3b8"), 2.0))
                painter.drawLine(QPointF(primary_rect.right() + 3.0, 0), QPointF(primary_rect.right() + 3.0, full_h))
    finally:
        if started:
            painter.end()
    return output_path
