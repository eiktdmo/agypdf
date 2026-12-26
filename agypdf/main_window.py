"""Main window for AgyPDF v0.2: Reader, Literature Vault, Xournal++ Teaching Cockpit & IPC."""

from __future__ import annotations

import json
from pathlib import Path

from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtGui import QAction, QImage, QKeySequence, QPixmap
from PyQt6.QtNetwork import QLocalServer
from PyQt6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .annotations import DocumentSession
from .canvas import LecturePageCanvas, OverlayCompatAdapter
from .ipc import (
    AGYPDF_IPC,
    focus_in_agymol,
    open_in_agemacs,
    open_in_agyfiles,
    open_in_agymol,
    open_tex_in_agemacs,
    probe_and_prepare_server,
)
from .latex_stamp import LatexStampDialog
from .pdf_engine import (
    export_session_pdf,
    extract_per_page_texts,
    has_pdf_backend,
    render_pdf_pages,
)
from .presenter import PresenterConsoleWindow
from .sync_and_ecosystem import AgymolSnapshotBridge, PdfReloadWatcher, resolve_tex_source
from .theme import apply_theme
from .vault import LiteratureVault, PaperRecord


class AgyPdfMainWindow(QMainWindow):
    """KDE-native PDF reader, FTS5 literature vault, Wacom chalkboard & dual-screen presenter."""

    def __init__(self, vault: LiteratureVault | None = None, start_ipc: bool = True) -> None:
        super().__init__()
        self.setWindowTitle("AgyPDF — Classroom Cockpit, Vault & Wacom Presenter")
        self.resize(1380, 860)

        self.settings = QSettings("AgyApps", "AgyPDF")
        self.vault = vault or LiteratureVault()
        self._dark_mode = bool(self.settings.value("dark_mode", True, type=bool))
        self._invert_pdf = bool(self.settings.value("invert_pdf", False, type=bool))
        self._dpi = int(self.settings.value("dpi", 130, type=int))

        self.session = DocumentSession()
        self._current_pdf: Path | None = None
        self._current_record: PaperRecord | None = None
        self._original_pages: list[QImage] = []
        self._pages: list[QImage] = []
        self._current_page_idx: int = 0

        self._compare_pdf: Path | None = None
        self._compare_pages: list[QImage] = []
        self._compare_page_idx: int = 0

        self._presenter_win: PresenterConsoleWindow | None = None
        self._ipc_server: QLocalServer | None = None

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(1200)
        self._autosave_timer.timeout.connect(self.save_sidecar_if_dirty)

        self._reload_watcher = PdfReloadWatcher(self)
        self._reload_watcher.pdf_changed.connect(self._on_pdf_changed_on_disk)

        self._mol_bridge = AgymolSnapshotBridge(self)
        self._mol_bridge.snapshot_ready.connect(self._on_mol_snapshot_ready)
        self._mol_bridge.snapshot_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4500))

        self._build_ui()
        self._build_menus_and_toolbar()
        apply_theme(QApplication.instance(), dark=self._dark_mode)
        self.refresh_library()
        self._refresh_filmstrip()

        if start_ipc:
            self._start_ipc_server()

        if not has_pdf_backend():
            self.statusBar().showMessage(
                "No PDF renderer found — install pypdfium2 (`pip install pypdfium2`) or `poppler-utils`."
            )

    def _build_ui(self) -> None:
        self.center_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.setCentralWidget(self.center_splitter)

        # Primary interactive document-anchored canvas
        self.canvas = LecturePageCanvas(self.session)
        self.overlay = OverlayCompatAdapter(self.canvas)
        self.canvas.session_modified.connect(self._on_session_modified)
        self.canvas.page_nav_requested.connect(self.step_page)
        self.canvas.status_message.connect(lambda msg: self.statusBar().showMessage(msg, 3500))
        self.canvas.edit_latex_requested.connect(self._edit_latex_stamp)
        self.center_splitter.addWidget(self.canvas)

        # Secondary Compare PDF view (hidden by default)
        self.compare_wrap = QWidget()
        c_lay = QVBoxLayout(self.compare_wrap)
        c_lay.setContentsMargins(4, 0, 0, 0)
        c_bar = QHBoxLayout()
        self.lbl_compare_title = QLabel("Compare PDF")
        c_bar.addWidget(self.lbl_compare_title, 1)
        btn_cprev = QPushButton("←")
        btn_cprev.clicked.connect(lambda: self.step_compare_page(-1))
        c_bar.addWidget(btn_cprev)
        btn_cnext = QPushButton("→")
        btn_cnext.clicked.connect(lambda: self.step_compare_page(1))
        c_bar.addWidget(btn_cnext)
        btn_cclose = QPushButton("✕")
        btn_cclose.clicked.connect(self.close_compare_view)
        c_bar.addWidget(btn_cclose)
        c_lay.addLayout(c_bar)

        self.scroll_compare = QScrollArea()
        self.scroll_compare.setWidgetResizable(True)
        self.lbl_compare_page = QLabel("No comparison PDF loaded.")
        self.lbl_compare_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll_compare.setWidget(self.lbl_compare_page)
        c_lay.addWidget(self.scroll_compare)
        self.compare_wrap.hide()
        self.center_splitter.addWidget(self.compare_wrap)

        # Left Dock: Tabbed Slides Filmstrip + Literature Vault
        self.dock_vault = QDockWidget("Slides & Vault", self)
        left_tabs = QTabWidget()

        # Tab 1: Slides / Pages filmstrip
        slides_w = QWidget()
        slay = QVBoxLayout(slides_w)
        slay.setContentsMargins(6, 6, 6, 6)
        slay.setSpacing(6)
        s_btns = QHBoxLayout()
        btn_add_cb = QPushButton("+ Chalkboard")
        btn_add_cb.clicked.connect(lambda: self.insert_page_after("chalkboard"))
        s_btns.addWidget(btn_add_cb)
        btn_del_pg = QPushButton("- Delete Page")
        btn_del_pg.clicked.connect(self.delete_current_synthetic_page)
        s_btns.addWidget(btn_del_pg)
        slay.addLayout(s_btns)
        self.filmstrip_list = QListWidget()
        self.filmstrip_list.currentRowChanged.connect(self._on_filmstrip_row_changed)
        slay.addWidget(self.filmstrip_list, 1)
        left_tabs.addTab(slides_w, "Slides")

        # Tab 2: Literature Vault
        vault_w = QWidget()
        vlay = QVBoxLayout(vault_w)
        vlay.setContentsMargins(6, 6, 6, 6)
        vlay.setSpacing(6)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Full-text search (title, author, DOI, PDF text)...")
        self.search_edit.textChanged.connect(self.refresh_library)
        search_row.addWidget(self.search_edit, 1)

        self.tag_filter = QLineEdit()
        self.tag_filter.setPlaceholderText("Tag")
        self.tag_filter.setFixedWidth(90)
        self.tag_filter.textChanged.connect(self.refresh_library)
        search_row.addWidget(self.tag_filter)
        vlay.addLayout(search_row)

        btn_row = QHBoxLayout()
        btn_index_dir = QPushButton("+ Index Folder")
        btn_index_dir.clicked.connect(self.choose_and_index_folder)
        btn_row.addWidget(btn_index_dir)

        btn_export_bib = QPushButton("Export .bib")
        btn_export_bib.clicked.connect(self.export_filtered_bibtex)
        btn_row.addWidget(btn_export_bib)
        vlay.addLayout(btn_row)

        self.library_list = QListWidget()
        self.library_list.itemActivated.connect(self._on_library_item_activated)
        self.library_list.currentItemChanged.connect(self._on_library_item_selected)
        vlay.addWidget(self.library_list, 1)
        left_tabs.addTab(vault_w, "Vault")

        self.dock_vault.setWidget(left_tabs)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_vault)

        # Right Dock: Paper Inspector, Notes, BibTeX & Slide-Pinned Molecules
        self.dock_inspector = QDockWidget("Inspector & Links", self)
        insp_w = QWidget()
        ilay = QVBoxLayout(insp_w)
        ilay.setContentsMargins(6, 6, 6, 6)
        ilay.setSpacing(6)

        form = QFormLayout()
        self.ed_title = QLineEdit()
        self.ed_authors = QLineEdit()
        self.ed_year = QLineEdit()
        self.ed_doi = QLineEdit()
        self.ed_cite_key = QLineEdit()
        self.ed_tags = QLineEdit()
        self.ed_tags.setPlaceholderText("comma, separated, tags")
        self.ed_calc_dir = QLineEdit()
        self.ed_molecule = QLineEdit()

        form.addRow("Title:", self.ed_title)
        form.addRow("Authors:", self.ed_authors)
        form.addRow("Year:", self.ed_year)
        form.addRow("DOI:", self.ed_doi)
        form.addRow("Cite Key:", self.ed_cite_key)
        form.addRow("Tags:", self.ed_tags)

        calc_row = QHBoxLayout()
        calc_row.addWidget(self.ed_calc_dir, 1)
        b_calc = QPushButton("...")
        b_calc.setFixedWidth(28)
        b_calc.clicked.connect(self._browse_calc_dir)
        calc_row.addWidget(b_calc)
        form.addRow("Calc Dir:", calc_row)

        mol_row = QHBoxLayout()
        mol_row.addWidget(self.ed_molecule, 1)
        b_mol = QPushButton("...")
        b_mol.setFixedWidth(28)
        b_mol.clicked.connect(self._browse_molecule)
        mol_row.addWidget(b_mol)
        form.addRow("Molecule:", mol_row)
        ilay.addLayout(form)

        btn_save_meta = QPushButton("Save Metadata")
        btn_save_meta.clicked.connect(self.save_inspector_metadata)
        ilay.addWidget(btn_save_meta)

        ilay.addWidget(QLabel("Slide-Pinned Molecules (M to open):"))
        pin_row = QHBoxLayout()
        btn_pin_mol = QPushButton("+ Pin to Slide")
        btn_pin_mol.clicked.connect(self.pin_molecule_to_current_slide)
        pin_row.addWidget(btn_pin_mol)
        btn_snap_mol = QPushButton("Snap 3D")
        btn_snap_mol.clicked.connect(self.snap_from_agymol)
        pin_row.addWidget(btn_snap_mol)
        ilay.addLayout(pin_row)
        self.pinned_mol_list = QListWidget()
        self.pinned_mol_list.setMaximumHeight(68)
        self.pinned_mol_list.itemDoubleClicked.connect(lambda it: focus_in_agymol(it.data(Qt.ItemDataRole.UserRole)))
        ilay.addWidget(self.pinned_mol_list)

        ilay.addWidget(QLabel("Notes:"))
        self.ed_notes = QPlainTextEdit()
        self.ed_notes.setMaximumHeight(90)
        ilay.addWidget(self.ed_notes)

        ilay.addWidget(QLabel("BibTeX:"))
        self.bib_preview = QPlainTextEdit()
        self.bib_preview.setReadOnly(True)
        self.bib_preview.setMaximumHeight(95)
        ilay.addWidget(self.bib_preview)

        ipc_row1 = QHBoxLayout()
        btn_cite_agemacs = QPushButton("Cite in agemacs")
        btn_cite_agemacs.clicked.connect(self.cite_in_agemacs)
        ipc_row1.addWidget(btn_cite_agemacs)
        btn_copy_cite = QPushButton("Copy \\cite{}")
        btn_copy_cite.clicked.connect(self.copy_cite_command)
        ipc_row1.addWidget(btn_copy_cite)
        ilay.addLayout(ipc_row1)

        ipc_row2 = QHBoxLayout()
        btn_open_mol = QPushButton("Open in agymol")
        btn_open_mol.clicked.connect(self.open_linked_molecule)
        ipc_row2.addWidget(btn_open_mol)
        btn_open_files = QPushButton("Open in agyfiles")
        btn_open_files.clicked.connect(self.open_linked_calc_dir)
        ipc_row2.addWidget(btn_open_files)
        ilay.addLayout(ipc_row2)

        self.dock_inspector.setWidget(insp_w)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_inspector)

        self.statusBar().showMessage("Ready — Wacom stylus writes immediately; F8 toggles mouse ink")

    def _build_menus_and_toolbar(self) -> None:
        tb = QToolBar("Main Toolbar", self)
        tb.setMovable(False)
        self.addToolBar(tb)

        act_open = QAction("Open PDF", self)
        act_open.setShortcut(QKeySequence("Ctrl+O"))
        act_open.triggered.connect(self.open_pdf_dialog)
        tb.addAction(act_open)

        act_new_cb = QAction("New Board", self)
        act_new_cb.setShortcut(QKeySequence("Ctrl+N"))
        act_new_cb.triggered.connect(self.new_chalkboard_notebook)
        tb.addAction(act_new_cb)

        act_compare = QAction("Compare", self)
        act_compare.triggered.connect(self.open_compare_dialog)
        tb.addAction(act_compare)

        tb.addSeparator()
        act_prev = QAction("←", self)
        act_prev.setShortcut(QKeySequence("PgUp"))
        act_prev.triggered.connect(lambda: self.step_page(-1))
        tb.addAction(act_prev)

        self.lbl_page_num = QLabel(" 0 / 0 ")
        tb.addWidget(self.lbl_page_num)

        act_next = QAction("→", self)
        act_next.setShortcut(QKeySequence("PgDown"))
        act_next.triggered.connect(lambda: self.step_page(1))
        tb.addAction(act_next)

        tb.addSeparator()
        act_zoom_out = QAction("−", self)
        act_zoom_out.setShortcut(QKeySequence("Ctrl+-"))
        act_zoom_out.triggered.connect(lambda: self.canvas.adjust_zoom(-0.15))
        tb.addAction(act_zoom_out)

        act_zoom_fit = QAction("Fit", self)
        act_zoom_fit.triggered.connect(lambda: self.canvas.set_zoom(1.0, fit=True))
        tb.addAction(act_zoom_fit)

        act_zoom_in = QAction("+", self)
        act_zoom_in.setShortcut(QKeySequence("Ctrl+="))
        act_zoom_in.triggered.connect(lambda: self.canvas.adjust_zoom(0.15))
        tb.addAction(act_zoom_in)

        self.act_invert = QAction("Invert", self)
        self.act_invert.setCheckable(True)
        self.act_invert.setChecked(self._invert_pdf)
        self.act_invert.triggered.connect(self.toggle_invert_pdf)
        tb.addAction(self.act_invert)

        tb.addSeparator()
        act_edit_tex = QAction("Edit .tex (Ctrl+E)", self)
        act_edit_tex.setShortcut(QKeySequence("Ctrl+E"))
        act_edit_tex.triggered.connect(self.edit_slide_in_agemacs)
        tb.addAction(act_edit_tex)

        act_save_sidecar = QAction("Save Sidecar (Ctrl+S)", self)
        act_save_sidecar.setShortcut(QKeySequence("Ctrl+S"))
        act_save_sidecar.triggered.connect(self.save_sidecar_now)
        tb.addAction(act_save_sidecar)

        act_export_ink = QAction("Export Student PDF", self)
        act_export_ink.triggered.connect(lambda: self.export_current_annotated_pdf(printable_mode=True))
        tb.addAction(act_export_ink)

        act_fullscreen = QAction("Classroom (F11)", self)
        act_fullscreen.setShortcut(QKeySequence("F11"))
        act_fullscreen.triggered.connect(self.toggle_classroom_fullscreen)
        tb.addAction(act_fullscreen)

        act_present = QAction("Present (F5)", self)
        act_present.setShortcut(QKeySequence("F5"))
        act_present.triggered.connect(self.launch_presenter)
        tb.addAction(act_present)

        act_theme = QAction("Theme", self)
        act_theme.setShortcut(QKeySequence("Ctrl+Shift+T"))
        act_theme.triggered.connect(self.toggle_theme)
        tb.addAction(act_theme)

        # Second slim toolbar: Wacom & Chemistry Teaching Strip
        self.addToolBarBreak()
        self.ink_toolbar = QToolBar("Wacom & Chemistry Strip", self)
        self.ink_toolbar.setMovable(False)
        self.addToolBar(self.ink_toolbar)

        self.act_ink = QAction("Mouse Ink (F8)", self)
        self.act_ink.setShortcut(QKeySequence("F8"))
        self.act_ink.setCheckable(True)
        self.act_ink.triggered.connect(lambda checked: self.canvas.set_drawing_enabled(checked))
        self.canvas.drawing_mode_changed.connect(self.act_ink.setChecked)
        self.ink_toolbar.addAction(self.act_ink)

        for slot, lbl in ((1, "1 Pen"), (2, "2 Red"), (3, "3 Cyan"), (4, "4 Hi"), (5, "5 Erase"), (6, "6 Laser")):
            act = QAction(lbl, self)
            act.setShortcut(QKeySequence(str(slot)))
            act.triggered.connect(lambda _c=False, s=slot: self.canvas.select_slot(s))
            self.ink_toolbar.addAction(act)

        act_lasso = QAction("Lasso (S)", self)
        act_lasso.setShortcut(QKeySequence("S"))
        act_lasso.triggered.connect(lambda: self.canvas.set_tool("lasso"))
        self.ink_toolbar.addAction(act_lasso)

        act_snap = QAction("Snap", self)
        act_snap.setCheckable(True)
        act_snap.setChecked(True)
        act_snap.toggled.connect(self.canvas.set_hold_to_snap)
        self.ink_toolbar.addAction(act_snap)

        act_undo = QAction("Undo", self)
        act_undo.setShortcut(QKeySequence("Ctrl+Z"))
        act_undo.triggered.connect(self.canvas.undo)
        self.ink_toolbar.addAction(act_undo)

        act_redo = QAction("Redo", self)
        act_redo.setShortcut(QKeySequence("Ctrl+Shift+Z"))
        act_redo.triggered.connect(self.canvas.redo)
        self.ink_toolbar.addAction(act_redo)

        self.ink_toolbar.addSeparator()
        btn_stamps = QToolButton()
        btn_stamps.setText("Chem Stamps ▾")
        btn_stamps.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        stamp_menu = QMenu(btn_stamps)
        for label, kind in (
            ("MO Energy Diagram (clickable e⁻)", "mo_diagram"),
            ("Reaction Coordinate (R→TS‡→P)", "reaction_coord"),
            ("Axes (x / y)", "axes"),
            ("p-Orbital (+/−)", "orbital_p"),
            ("d-Orbital", "orbital_d"),
            ("Symmetry Axis (C₂ / σ)", "symmetry_axis"),
            ("Curly Arrow", "curly_arrow"),
            ("Text Note", "text_note"),
        ):
            a = stamp_menu.addAction(label)
            a.triggered.connect(lambda _c=False, k=kind: self.canvas.add_chem_stamp(k))
        btn_stamps.setMenu(stamp_menu)
        self.ink_toolbar.addWidget(btn_stamps)

        act_latex = QAction("LaTeX (Ctrl+L)", self)
        act_latex.setShortcut(QKeySequence("Ctrl+L"))
        act_latex.triggered.connect(self.open_latex_stamp_dialog)
        self.ink_toolbar.addAction(act_latex)

        act_paste = QAction("Paste Img", self)
        act_paste.setShortcut(QKeySequence("Ctrl+V"))
        act_paste.triggered.connect(self.paste_image_from_clipboard)
        self.ink_toolbar.addAction(act_paste)

        act_snap_mol = QAction("Snap agymol", self)
        act_snap_mol.triggered.connect(self.snap_from_agymol)
        self.ink_toolbar.addAction(act_snap_mol)

        act_open_pin = QAction("Open Mol (M)", self)
        act_open_pin.setShortcut(QKeySequence("M"))
        act_open_pin.triggered.connect(self.open_slide_or_paper_molecule)
        self.ink_toolbar.addAction(act_open_pin)

        self.ink_toolbar.addSeparator()
        self.act_split = QAction("Split Board (Ctrl+Shift+D)", self)
        self.act_split.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self.act_split.setCheckable(True)
        self.act_split.triggered.connect(self.toggle_split_board)
        self.ink_toolbar.addAction(self.act_split)

        btn_add_pg = QToolButton()
        btn_add_pg.setText("+ Page ▾")
        btn_add_pg.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        pg_menu = QMenu(btn_add_pg)
        for label, kind in (("Chalkboard", "chalkboard"), ("Blank White", "blank"), ("Grid", "grid"), ("Ruled", "ruled")):
            a = pg_menu.addAction(label)
            a.triggered.connect(lambda _c=False, k=kind: self.insert_page_after(k))
        btn_add_pg.setMenu(pg_menu)
        self.ink_toolbar.addWidget(btn_add_pg)

        # Menus
        m_file = self.menuBar().addMenu("&File")
        m_file.addAction(act_open)
        m_file.addAction(act_new_cb)
        m_file.addAction(act_compare)
        m_file.addAction(act_save_sidecar)
        m_file.addAction(act_export_ink)
        m_file.addSeparator()
        act_quit = QAction("Quit", self)
        act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        act_quit.triggered.connect(self.close)
        m_file.addAction(act_quit)

        m_view = self.menuBar().addMenu("&View")
        m_view.addAction(self.dock_vault.toggleViewAction())
        m_view.addAction(self.dock_inspector.toggleViewAction())
        m_view.addAction(self.act_invert)
        m_view.addAction(act_theme)
        m_view.addAction(act_fullscreen)
        m_view.addAction(act_present)

    # ------------------------------------------------------------------
    # IPC Server
    # ------------------------------------------------------------------
    def _start_ipc_server(self) -> None:
        self._ipc_server = QLocalServer(self)
        if probe_and_prepare_server(self._ipc_server, AGYPDF_IPC):
            self._ipc_server.newConnection.connect(self._on_ipc_connection)

    def _on_ipc_connection(self) -> None:
        if not self._ipc_server:
            return
        sock = self._ipc_server.nextPendingConnection()
        if not sock:
            return

        def _read() -> None:
            raw = bytes(sock.readAll()).decode("utf-8", errors="replace")
            for line in raw.splitlines():
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._handle_ipc_payload(msg)
            sock.disconnectFromServer()
            sock.deleteLater()

        sock.readyRead.connect(_read)

    def _handle_ipc_payload(self, payload: dict) -> None:
        action = payload.get("action")
        if action == "open":
            files = payload.get("files") or []
            if files:
                self.open_pdf(Path(files[0]))
            if self.isMinimized():
                self.showNormal()
            self.raise_()
            self.activateWindow()
        elif action in ("show", "focus"):
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
        elif action == "search":
            self.search_edit.setText(str(payload.get("query", "")))
            self.dock_vault.show()
        elif action == "present":
            self.launch_presenter()
        elif action == "insert_image":
            img_path = Path(str(payload.get("file") or ""))
            if img_path.is_file():
                img = QImage(str(img_path))
                if not img.isNull():
                    self.canvas.add_canvas_image(img, kind="agymol_snap", source_meta=str(img_path))

    # ------------------------------------------------------------------
    # PDF Loading, Sidecar, Live-Reload & Compare
    # ------------------------------------------------------------------
    def open_pdf_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open PDF", "", "PDF Files (*.pdf)")
        if path:
            self.open_pdf(Path(path))

    def new_chalkboard_notebook(self) -> None:
        self.save_sidecar_if_dirty()
        self._current_pdf = None
        self._original_pages = []
        self._pages = []
        self.session.init_blank_notebook("chalkboard")
        self.canvas.set_pdf_images([])
        self._current_page_idx = 0
        self._reload_watcher.watch(None)
        self._render_current_page()
        self._refresh_filmstrip()
        self.setWindowTitle("AgyPDF — Chalkboard Notebook")

    def open_compare_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Compare With PDF", "", "PDF Files (*.pdf)")
        if path:
            self.open_compare_pdf(Path(path))

    def _build_display_pages(self) -> list[QImage]:
        if not self._invert_pdf:
            return list(self._original_pages)
        out: list[QImage] = []
        for img in self._original_pages:
            cp = img.copy()
            cp.invertPixels(QImage.InvertMode.InvertRgb)
            out.append(cp)
        return out

    def open_pdf(self, pdf_path: Path) -> bool:
        p = Path(pdf_path).resolve()
        if not p.is_file():
            self.statusBar().showMessage(f"PDF not found: {p}")
            return False
        self.save_sidecar_if_dirty()
        self._current_pdf = p
        self._current_record = self.vault.index_pdf(p)
        self._original_pages = render_pdf_pages(p, dpi=self._dpi, invert_colors=False)
        self._pages = self._build_display_pages()
        texts = extract_per_page_texts(p)

        sidecar = DocumentSession.sidecar_path_for(p)
        self.session.pdf_path = p
        if sidecar.is_file() and self.session.load_sidecar(sidecar, self._original_pages, texts):
            self.statusBar().showMessage(f"Loaded {p.name} + restored editable annotations")
        else:
            self.session.init_from_pdf(p, self._original_pages, texts)
            self.statusBar().showMessage(f"Loaded {p.name} ({len(self._pages)} pages)")

        self.canvas.set_pdf_images(self._pages)
        self._current_page_idx = 0
        self._reload_watcher.watch(p)
        self._render_current_page()
        self._populate_inspector(self._current_record)
        self.refresh_library()
        self._refresh_filmstrip()
        self.setWindowTitle(f"AgyPDF — {p.name}")
        return True

    def _on_pdf_changed_on_disk(self, pdf_path: Path) -> None:
        if self._current_pdf is None or Path(pdf_path).resolve() != self._current_pdf:
            return
        new_orig = render_pdf_pages(pdf_path, dpi=self._dpi, invert_colors=False)
        if not new_orig:
            return
        new_texts = extract_per_page_texts(pdf_path)
        report = self.session.reload_pdf_pages(new_orig, new_texts)
        self._original_pages = new_orig
        self._pages = self._build_display_pages()
        self.canvas.set_pdf_images(self._pages)
        if self._presenter_win is not None:
            self._presenter_win._images = self._pages
            self._presenter_win._original_images = self._original_pages
            self._presenter_win.canvas.set_pdf_images(self._pages)
            if self._presenter_win.projector is not None:
                self._presenter_win.projector.set_pdf_images(self._pages)
        self._current_page_idx = min(self._current_page_idx, max(0, len(self.session.pages) - 1))
        self._render_current_page()
        self._refresh_filmstrip()
        self.statusBar().showMessage(
            f"Live-reloaded {pdf_path.name}: {report.matched_exact} exact, "
            f"{report.shifted_count} shifted, {report.edited_preserved} edited preserved, {report.new_pages} new",
            5000,
        )

    def open_compare_pdf(self, pdf_path: Path) -> bool:
        p = Path(pdf_path).resolve()
        if not p.is_file():
            return False
        self._compare_pdf = p
        self._compare_pages = render_pdf_pages(p, dpi=self._dpi, invert_colors=self._invert_pdf)
        self._compare_page_idx = 0
        self.lbl_compare_title.setText(f"Compare: {p.name}")
        self.compare_wrap.show()
        self._render_compare_page()
        return True

    def close_compare_view(self) -> None:
        self.compare_wrap.hide()
        self._compare_pdf = None
        self._compare_pages = []

    def _on_session_modified(self) -> None:
        if self._current_pdf is not None:
            self._autosave_timer.start()
        if self._presenter_win is not None and self._presenter_win.projector is not None:
            self._presenter_win.projector.update()
        self._refresh_filmstrip()

    def save_sidecar_if_dirty(self) -> Path | None:
        if self.session.dirty and self._current_pdf is not None:
            return self.session.save_sidecar()
        return None

    def save_sidecar_now(self) -> Path | None:
        if self._current_pdf is None:
            out, _ = QFileDialog.getSaveFileName(self, "Save Notebook Sidecar", "notebook.agypdf.json", "AgyPDF (*.agypdf.json)")
            if not out:
                return None
            saved = self.session.save_sidecar(Path(out))
        else:
            saved = self.session.save_sidecar()
        if saved:
            self.statusBar().showMessage(f"Saved editable annotations to {saved.name}", 3500)
        return saved

    def _refresh_filmstrip(self) -> None:
        self.filmstrip_list.blockSignals(True)
        self.filmstrip_list.clear()
        for i, p in enumerate(self.session.pages):
            name = f"Slide {p.pdf_page_index + 1}" if (p.kind == "pdf" and p.pdf_page_index is not None) else p.kind.capitalize()
            badges = []
            if p.split_active or p.has_split_content():
                badges.append("◫")
            if p.pinned_molecules:
                badges.append("⚛")
            extra = (" " + "".join(badges)) if badges else ""
            self.filmstrip_list.addItem(QListWidgetItem(f"{i + 1}. {name}{extra}"))
        if 0 <= self._current_page_idx < self.filmstrip_list.count():
            self.filmstrip_list.setCurrentRow(self._current_page_idx)
        self.filmstrip_list.blockSignals(False)

    def _on_filmstrip_row_changed(self, row: int) -> None:
        if 0 <= row < len(self.session.pages) and row != self._current_page_idx:
            self._current_page_idx = row
            self._render_current_page()

    def _render_current_page(self) -> None:
        total = len(self.session.pages)
        if total == 0:
            self.lbl_page_num.setText(" 0 / 0 ")
            self.canvas.set_current_index(0)
            return
        self._current_page_idx = max(0, min(self._current_page_idx, total - 1))
        self.lbl_page_num.setText(f" {self._current_page_idx + 1} / {total} ")
        self.canvas.set_current_index(self._current_page_idx)
        page = self.session.pages[self._current_page_idx]
        self.act_split.setChecked(page.split_active)
        self.pinned_mol_list.clear()
        for m in page.pinned_molecules:
            it = QListWidgetItem(Path(m).name)
            it.setToolTip(m)
            it.setData(Qt.ItemDataRole.UserRole, m)
            self.pinned_mol_list.addItem(it)

    def _render_compare_page(self) -> None:
        total = len(self._compare_pages)
        if total == 0:
            self.lbl_compare_page.setText("No comparison pages.")
            return
        self._compare_page_idx = max(0, min(self._compare_page_idx, total - 1))
        pix = QPixmap.fromImage(self._compare_pages[self._compare_page_idx])
        self.lbl_compare_page.setPixmap(pix)
        self.lbl_compare_page.adjustSize()

    def step_page(self, delta: int) -> None:
        if not self.session.pages:
            return
        self._current_page_idx = max(0, min(len(self.session.pages) - 1, self._current_page_idx + delta))
        self._render_current_page()
        self._refresh_filmstrip()

    def step_compare_page(self, delta: int) -> None:
        if not self._compare_pages:
            return
        self._compare_page_idx = max(0, min(len(self._compare_pages) - 1, self._compare_page_idx + delta))
        self._render_compare_page()

    def insert_page_after(self, kind: str = "chalkboard") -> int:
        new_idx = self.session.insert_synthetic_page(self._current_page_idx, kind)
        self._current_page_idx = new_idx
        self._render_current_page()
        self._refresh_filmstrip()
        self._autosave_timer.start()
        return new_idx

    def delete_current_synthetic_page(self) -> bool:
        if self.session.delete_synthetic_page(self._current_page_idx):
            self._current_page_idx = max(0, min(self._current_page_idx, len(self.session.pages) - 1))
            self._render_current_page()
            self._refresh_filmstrip()
            self._autosave_timer.start()
            return True
        self.statusBar().showMessage("Only inserted blank/grid/ruled/chalkboard pages can be deleted.", 3000)
        return False

    def toggle_split_board(self) -> None:
        page = self.canvas.current_page()
        if page is None:
            return
        page.split_active = not page.split_active
        self.act_split.setChecked(page.split_active)
        self.session.dirty = True
        self.canvas.update()
        self._refresh_filmstrip()
        self._autosave_timer.start()

    def toggle_invert_pdf(self, checked: bool) -> None:
        self._invert_pdf = bool(checked)
        self.settings.setValue("invert_pdf", self._invert_pdf)
        if self._original_pages:
            self._pages = self._build_display_pages()
            self.canvas.set_pdf_images(self._pages)
            self._render_current_page()

    def toggle_theme(self) -> None:
        self._dark_mode = not self._dark_mode
        self.settings.setValue("dark_mode", self._dark_mode)
        apply_theme(QApplication.instance(), dark=self._dark_mode)

    def toggle_classroom_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.menuBar().show()
            self.dock_vault.show()
            self.dock_inspector.show()
        else:
            self.dock_vault.hide()
            self.dock_inspector.hide()
            self.menuBar().hide()
            self.showFullScreen()

    # ------------------------------------------------------------------
    # Teaching Tools: LaTeX Stamp, Paste Image, SyncTeX, agymol Snap
    # ------------------------------------------------------------------
    def open_latex_stamp_dialog(self) -> None:
        page = self.canvas.current_page()
        default_col = "#ffffff" if (page and (page.kind == "chalkboard" or self._invert_pdf)) else "#111827"
        dlg = LatexStampDialog(default_color=default_col, parent=self)
        if dlg.exec():
            img = dlg.render_final()
            if not img.isNull():
                self.canvas.add_canvas_image(img, kind="latex_math", source_meta=dlg.expression())

    def _edit_latex_stamp(self, side: str, image_id: str) -> None:
        page = self.canvas.current_page()
        if page is None:
            return
        _s, _st, images = page.board_lists(side)
        for im in images:
            if im.id == image_id:
                dlg = LatexStampDialog(initial_expr=im.source_meta or r"\hat{H}\psi = E\psi", parent=self)
                if dlg.exec():
                    new_img = dlg.render_final()
                    if not new_img.isNull():
                        from .annotations import CanvasImage

                        updated = CanvasImage.from_qimage(
                            new_img,
                            x=im.x,
                            y=im.y,
                            w=im.w,
                            aspect_ratio=page.aspect_ratio,
                            kind="latex_math",
                            source_meta=dlg.expression(),
                        )
                        im.png_b64 = updated.png_b64
                        im.source_meta = updated.source_meta
                        self.session.dirty = True
                        self._on_session_modified()
                        self.canvas.update()
                return

    def paste_image_from_clipboard(self) -> None:
        img = QApplication.clipboard().image()
        if img.isNull():
            self.statusBar().showMessage("Clipboard does not contain an image.", 2500)
            return
        self.canvas.add_canvas_image(img, kind="image", source_meta="clipboard")

    def pin_molecule_to_current_slide(self) -> None:
        page = self.canvas.current_page()
        if page is None:
            return
        f, _ = QFileDialog.getOpenFileName(
            self, "Pin Molecule / QM File to Slide", "", "Chemistry Files (*.xyz *.molden *.molden.input *.cube *.log *.out *.inp *.gjf);;All (*)"
        )
        if f and f not in page.pinned_molecules:
            page.pinned_molecules.append(f)
            self.session.dirty = True
            self._render_current_page()
            self._refresh_filmstrip()
            self._autosave_timer.start()

    def open_slide_or_paper_molecule(self) -> None:
        page = self.canvas.current_page()
        mol = (page.pinned_molecules[0] if page and page.pinned_molecules else self.ed_molecule.text().strip()) or ""
        if not mol:
            self.statusBar().showMessage("No molecule pinned to this slide or paper.", 3000)
            return
        focus_in_agymol(mol)

    def snap_from_agymol(self) -> None:
        page = self.canvas.current_page()
        mol = (page.pinned_molecules[0] if page and page.pinned_molecules else self.ed_molecule.text().strip()) or ""
        self._mol_bridge.request_snapshot(mol_path=mol)

    def _on_mol_snapshot_ready(self, img: QImage, mol_path: str) -> None:
        self.canvas.add_canvas_image(img, kind="agymol_snap", source_meta=mol_path)
        self.statusBar().showMessage("Stamped 3D snapshot from agymol", 3500)

    def edit_slide_in_agemacs(self) -> None:
        if self._current_pdf is None:
            self.statusBar().showMessage("Open a Beamer/LaTeX PDF first.", 3000)
            return
        page = self.canvas.current_page()
        pdf_idx = page.pdf_page_index if (page and page.pdf_page_index is not None) else 0
        resolved = resolve_tex_source(self._current_pdf, page_index=pdf_idx)
        if resolved is None:
            self.statusBar().showMessage("No matching .tex source or SyncTeX file found.", 3500)
            return
        tex_path, line = resolved
        open_tex_in_agemacs(tex_path, line=line)
        self.statusBar().showMessage(f"Opened {tex_path.name}:{line} in agemacs", 3500)

    # ------------------------------------------------------------------
    # Vault & Inspector
    # ------------------------------------------------------------------
    def choose_and_index_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Papers Folder to Index")
        if folder:
            n = self.vault.index_directory(Path(folder))
            self.refresh_library()
            self.statusBar().showMessage(f"Indexed {n} PDF(s) from {folder}")

    def refresh_library(self) -> None:
        records = self.vault.search(self.search_edit.text(), tag=self.tag_filter.text())
        self.library_list.clear()
        for rec in records:
            label = f"{rec.title or Path(rec.path).name}"
            if rec.year:
                label += f" ({rec.year})"
            if rec.snippet:
                label += f"\n   {rec.snippet}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, rec.path)
            self.library_list.addItem(item)

    def _on_library_item_activated(self, item: QListWidgetItem) -> None:
        p = item.data(Qt.ItemDataRole.UserRole)
        if p:
            self.open_pdf(Path(p))

    def _on_library_item_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if not current:
            return
        p = current.data(Qt.ItemDataRole.UserRole)
        if p:
            rec = self.vault.get_by_path(Path(p))
            if rec:
                self._current_record = rec
                self._populate_inspector(rec)

    def _populate_inspector(self, rec: PaperRecord) -> None:
        self.ed_title.setText(rec.title)
        self.ed_authors.setText(rec.authors)
        self.ed_year.setText(rec.year)
        self.ed_doi.setText(rec.doi)
        self.ed_cite_key.setText(rec.cite_key)
        self.ed_tags.setText(rec.tags)
        self.ed_calc_dir.setText(rec.linked_calc_dir)
        self.ed_molecule.setText(rec.linked_molecule)
        self.ed_notes.setPlainText(rec.notes)
        self.bib_preview.setPlainText(rec.to_bibtex())

    def save_inspector_metadata(self) -> None:
        if not self._current_record:
            return
        updated = self.vault.update_metadata(
            self._current_record.id,
            title=self.ed_title.text().strip(),
            authors=self.ed_authors.text().strip(),
            year=self.ed_year.text().strip(),
            doi=self.ed_doi.text().strip(),
            cite_key=self.ed_cite_key.text().strip(),
            tags=self.ed_tags.text().strip(),
            notes=self.ed_notes.toPlainText(),
            linked_calc_dir=self.ed_calc_dir.text().strip(),
            linked_molecule=self.ed_molecule.text().strip(),
        )
        if updated:
            self._current_record = updated
            self.bib_preview.setPlainText(updated.to_bibtex())
            self.refresh_library()
            self.statusBar().showMessage(f"Saved metadata for {updated.cite_key}")

    def _browse_calc_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Link Calculation Directory")
        if d:
            self.ed_calc_dir.setText(d)

    def _browse_molecule(self) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self, "Link Molecule / QM File", "", "Chemistry Files (*.xyz *.log *.out *.inp *.gjf *.molden.input);;All (*)"
        )
        if f:
            self.ed_molecule.setText(f)

    # ------------------------------------------------------------------
    # Ecosystem Actions, Export & Presenter
    # ------------------------------------------------------------------
    def copy_cite_command(self) -> None:
        key = self.ed_cite_key.text().strip()
        if not key:
            return
        QApplication.clipboard().setText(f"\\cite{{{key}}}")
        self.statusBar().showMessage(f"Copied \\cite{{{key}}} to clipboard")

    def cite_in_agemacs(self) -> None:
        key = self.ed_cite_key.text().strip()
        if not key:
            return
        QApplication.clipboard().setText(f"\\cite{{{key}}}")
        ok = open_in_agemacs([], cite_key=key)
        self.statusBar().showMessage(
            f"Sent \\cite{{{key}}} to agemacs (also copied to clipboard)"
            if ok
            else f"Copied \\cite{{{key}}} (agemacs not running)"
        )

    def open_linked_molecule(self) -> None:
        mol = self.ed_molecule.text().strip()
        if not mol:
            self.statusBar().showMessage("No linked molecule set for this paper.")
            return
        open_in_agymol(mol)

    def open_linked_calc_dir(self) -> None:
        d = self.ed_calc_dir.text().strip()
        if not d:
            self.statusBar().showMessage("No linked calculation directory set for this paper.")
            return
        open_in_agyfiles(d)

    def export_filtered_bibtex(self) -> None:
        recs = self.vault.search(self.search_edit.text(), tag=self.tag_filter.text())
        if not recs:
            return
        out, _ = QFileDialog.getSaveFileName(self, "Export BibTeX", "references.bib", "BibTeX (*.bib)")
        if out:
            Path(out).write_text(self.vault.export_bibtex(recs) + "\n", encoding="utf-8")
            self.statusBar().showMessage(f"Exported {len(recs)} entries to {out}")

    def export_current_annotated_pdf(
        self,
        target_path: Path | None = None,
        printable_mode: bool = True,
    ) -> Path | None:
        if not self.session.pages:
            return None
        if target_path is None:
            default_name = f"{self._current_pdf.stem}_annotated.pdf" if self._current_pdf else "annotated.pdf"
            out, _ = QFileDialog.getSaveFileName(self, "Export Printable Student PDF", default_name, "PDF (*.pdf)")
            if not out:
                return None
            target_path = Path(out)
        exported = export_session_pdf(
            self.session,
            self._original_pages,
            target_path,
            printable_mode=printable_mode,
        )
        self.statusBar().showMessage(f"Exported annotated PDF to {exported}")
        return exported

    def launch_presenter(self) -> PresenterConsoleWindow | None:
        if not self.session.pages:
            self.statusBar().showMessage("Open a PDF slide deck first to start Presenter mode.")
            return None
        self._presenter_win = PresenterConsoleWindow(
            self._pages,
            pdf_path=self._current_pdf,
            linked_molecule=self.ed_molecule.text().strip(),
            parent=None,
            session=self.session,
            original_pdf_images=self._original_pages,
            start_index=self._current_page_idx,
        )
        self._presenter_win.setWindowModality(Qt.WindowModality.NonModal)
        self._presenter_win.show()
        return self._presenter_win

    def closeEvent(self, event) -> None:
        pres = getattr(self, "_presenter_win", None)
        if pres is not None:
            try:
                proj = getattr(pres, "projector", None)
                if proj is not None:
                    proj.close()
                pres.close()
            except Exception:
                pass
            self._presenter_win = None
        self.save_sidecar_if_dirty()
        if self._ipc_server:
            self._ipc_server.close()
        self.vault.close()
        super().closeEvent(event)
