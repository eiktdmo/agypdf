# AgyPDF

KDE Breeze-styled **Paper Reader, FTS5 Literature Vault, Xournal++ Classroom Chalkboard & Dual-Screen Beamer Presenter**, designed to integrate seamlessly with **`agemacs`**, **`agymol`**, and **`agyfiles`**.

## Core Features (v0.2.0)
- **Document-Anchored Wacom Canvas**: Wacom stylus writes immediately (no `F8` toggle needed), eraser tail erases, `1–6` quick pen/highlighter/eraser/fading-laser slots, Chaikin smoothing, **hold-to-snap** crisp shapes, and **Lasso Select (`S`)** with move/recolor/delete + undo/redo.
- **Split-Slide Live Derivation Board (`Ctrl+Shift+D`)**: Freeze the current Beamer slide on the left while deriving on a fresh chalkboard on the right (exporting as a paired landscape handout page).
- **Inserted Chalkboard / Blank / Grid / Ruled Pages**: Insert extra derivation pages anywhere mid-lecture (`+ Page ▾`).
- **Chemistry & Math Teaching Toolkit**: Clickable **MO Energy Diagrams** (`0 → ↑ → ↑↓`), reaction-coordinate curves, axes, `p`/`d` orbitals, symmetry axes, curly arrows, and **Inline LaTeX Math Stamps (`Ctrl+L`)** via `pdflatex` (with Unicode fallback).
- **Non-Destructive Sidecar Auto-Save (`.agypdf.json`) & Beamer Live-Reload**: Annotations are anchored by **page-content hash** so recompiling Beamer in `agemacs` (`Ctrl+E` via SyncTeX) shifts/preserves ink even when slides are added or deleted.
- **Smart Dark-Classroom → Printable Student PDF Export**: Auto-remaps chalkboard white/cyan/yellow ink to crisp dark printable colors on white paper.
- **Slide-Pinned `agymol` Portals & 3D Snapshots**: Pin molecules to slides, press `M` to open in `agymol`, or **Snap 3D** to stamp a live orbital/molecule PNG directly onto the slide.
- **True Dual-Screen Classroom Cockpit (`F5`)**: Clean audience projector window (live ink + fading laser + blackout/whiteout + private-derivation hide/reveal) synced with your laptop presenter console.
- **SQLite + FTS5 Literature Vault**: Recursively indexes paper folders, extracts DOIs/years/titles, supports instant full-text & tag search, and exports clean `.bib` files.

## Install & Run (Linux)
```bash
chmod +x install.sh
./install.sh
agypdf [paper.pdf] [--present]
```

## Headless CLI
```bash
agypdf --index ~/Papers
agypdf --search "density functional"
```
