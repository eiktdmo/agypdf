"""CLI entry point for AgyPDF."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, configure_linux_display_platform
from .vault import LiteratureVault


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agypdf", description="AgyPDF — Paper Reader, Vault & Wacom Presenter")
    parser.add_argument("files", nargs="*", help="PDF files to open")
    parser.add_argument("--present", action="store_true", help="Launch directly in Beamer Presenter mode")
    parser.add_argument(
        "--new-window",
        action="store_true",
        help="Force opening a new window instead of reusing a running instance",
    )
    parser.add_argument("--index", metavar="DIR", help="Headlessly index all PDFs in DIR and exit")
    parser.add_argument("--search", metavar="QUERY", help="Headlessly search the vault and print matches")
    parser.add_argument("--version", action="version", version=f"agypdf {__version__}")
    args = parser.parse_args(argv)

    if args.index:
        vault = LiteratureVault()
        try:
            n = vault.index_directory(Path(args.index))
            print(f"Indexed {n} PDF(s) from {args.index}")
        finally:
            vault.close()
        return 0

    if args.search:
        vault = LiteratureVault()
        try:
            hits = vault.search(args.search)
            for rec in hits:
                print(f"[{rec.cite_key}] {rec.title} ({rec.year}) — {rec.path}")
            print(f"{len(hits)} match(es)")
        finally:
            vault.close()
        return 0

    configure_linux_display_platform()

    from PyQt6.QtWidgets import QApplication

    from .ipc import AGYPDF_IPC, send_ipc
    from .main_window import AgyPdfMainWindow

    if not args.new_window and not args.present:
        if args.files:
            resolved = [str(Path(f).resolve()) for f in args.files if Path(f).exists()]
            if resolved and send_ipc(AGYPDF_IPC, {"action": "open", "files": resolved}):
                return 0
        elif send_ipc(AGYPDF_IPC, {"action": "show"}):
            return 0

    app = QApplication(sys.argv)
    app.setApplicationName("AgyPDF")
    app.setDesktopFileName("agypdf")
    _icon_path = Path(__file__).resolve().parent.parent / "assets" / "icon-256.png"
    if _icon_path.is_file():
        from PyQt6.QtGui import QIcon

        app.setWindowIcon(QIcon(str(_icon_path)))
    win = AgyPdfMainWindow()
    if args.files:
        win.open_pdf(Path(args.files[0]))
        if len(args.files) > 1:
            win.open_compare_pdf(Path(args.files[1]))
    win.showMaximized()
    if args.present and args.files:
        win.launch_presenter()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
