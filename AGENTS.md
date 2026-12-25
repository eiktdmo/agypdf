# AgyPDF (`agypdf`) Project Rules

## Purpose & Ecosystem Role
- **AgyPDF** is the KDE-native PDF reader, FTS5 literature vault, and Wacom Beamer lecture presenter of the `agyapps` suite.
- Integrates via `QLocalServer` / `QLocalSocket` (`agypdf_companion_ipc`) with `agemacs`, `agymol`, and `agyfiles`.

## Invariants
- **Do everything end-to-end for the user**: run `.venv` setup, `./install.sh`, desktop launcher creation, and live CLI verification yourself rather than leaving manual setup commands for the user.
- Never require Conda / Anaconda — use standard system Python `>=3.10` + `.venv`.
- Keep both Dark and Light KDE Breeze themes readable across all widgets (`theme.py`).
- Preserve per-page normalized Wacom strokes across zoom/resize and support clean annotated PDF export (`QPdfWriter`).
- Never run `git commit`, `git push`, or build release bundles unless explicitly requested.

## Verification
```bash
QT_QPA_PLATFORM=offscreen .venv/bin/pytest tests/test_agypdf.py -q
```
