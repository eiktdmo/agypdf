"""Companion IPC bridge for AgyPDF <-> agemacs / agymol / agyfiles."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtNetwork import QLocalServer, QLocalSocket

AGYPDF_IPC = "agypdf_companion_ipc"
AGEMACS_IPC = "agemacs_companion_ipc"
AGYMOLDEN_IPC = "agymolden_companion_ipc"
AGYFILES_IPC = "agyfiles_companion_ipc"

_AGYAPPS_ROOT = Path(__file__).resolve().parent.parent.parent


def ipc_server_name(base: str) -> str:
    if hasattr(os, "getuid"):
        return f"{base}_{os.getuid()}"
    return base


def clean_subprocess_env() -> dict[str, str]:
    """Strip inherited Qt/venv/AppImage env vars before launching companion apps."""
    env = os.environ.copy()
    for var in (
        "APPIMAGE",
        "APPDIR",
        "PYTHONHOME",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "QT_QPA_PLATFORM",
        "PYOPENGL_PLATFORM",
        "QT_SCALE_FACTOR",
        "QT_SCREEN_SCALE_FACTORS",
        "QT_AUTO_SCREEN_SCALE_FACTOR",
        "QT_ENABLE_HIGHDPI_SCALING",
        "QT_SCALE_FACTOR_ROUNDING_POLICY",
        "QT_PLUGIN_PATH",
        "_MEIPASS",
    ):
        env.pop(var, None)
    return env


def send_ipc(server_name: str, payload: dict[str, Any], timeout_ms: int = 250) -> bool:
    """Send a JSON-line message to a running companion app's QLocalServer."""
    candidates = [ipc_server_name(server_name)]
    if candidates[0] != server_name:
        candidates.append(server_name)
    data = (json.dumps(payload) + "\n").encode("utf-8")
    for cand in candidates:
        sock = QLocalSocket()
        try:
            sock.connectToServer(cand)
            if not sock.waitForConnected(timeout_ms):
                continue
            sock.write(data)
            sock.flush()
            sock.waitForBytesWritten(timeout_ms)
            sock.disconnectFromServer()
            if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                sock.waitForDisconnected(80)
            return True
        except Exception:
            continue
        finally:
            sock.abort()
            sock.deleteLater()
    return False


def probe_and_prepare_server(server: QLocalServer, server_name: str) -> bool:
    """Remove stale socket if no live instance responds, then listen."""
    target_name = ipc_server_name(server_name)
    probe = QLocalSocket()
    probe.connectToServer(target_name)
    live = probe.waitForConnected(80)
    probe.abort()
    probe.deleteLater()
    if not live:
        QLocalServer.removeServer(target_name)
    return server.listen(target_name)


def _find_companion_cmd(name: str, env_var: str, sibling: str, rel_entry: list[str]) -> list[str] | None:
    which = shutil.which(name)
    if which:
        return [which]
    roots = []
    override = os.environ.get(env_var)
    if override:
        roots.append(Path(override))
    roots.append(_AGYAPPS_ROOT / sibling)
    for root in roots:
        if not root.is_dir():
            continue
        venv_py = root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        py = str(venv_py) if venv_py.is_file() else sys.executable
        candidate = root.joinpath(*rel_entry)
        if candidate.is_file():
            if candidate.suffix == ".py":
                return [py, str(candidate)]
            return [str(candidate)]
    return None


def open_in_agemacs(files: list[str], cite_key: str | None = None) -> bool:
    """Open files or push a citation key to agemacs via IPC (or spawn if closed)."""
    payload: dict[str, Any] = {"action": "open", "files": files}
    if cite_key:
        payload["cite_key"] = cite_key
    if send_ipc(AGEMACS_IPC, payload):
        return True
    cmd = _find_companion_cmd("agemacs", "AGEMACS_DIR", "agemacs", ["editor.py"])
    if not cmd:
        return False
    subprocess.Popen(cmd + files, env=clean_subprocess_env(), start_new_session=True)
    return True


def open_tex_in_agemacs(tex_path: Path, line: int | None = None) -> bool:
    """Open a Beamer/LaTeX source file in agemacs at the matching line."""
    tp = str(Path(tex_path).resolve())
    payload: dict[str, Any] = {"action": "open", "files": [tp], "source": "AgyPDF"}
    if line is not None and line > 0:
        payload["line"] = int(line)
    if send_ipc(AGEMACS_IPC, payload):
        return True
    cmd = _find_companion_cmd("agemacs", "AGEMACS_DIR", "agemacs", ["editor.py"])
    if not cmd:
        return False
    args = [tp]
    if line is not None and line > 0:
        args.extend(["--line", str(int(line))])
    subprocess.Popen(cmd + args, env=clean_subprocess_env(), start_new_session=True)
    return True


def focus_in_agymol(mol_path: str, mo: int | None = None, step: int | None = None) -> bool:
    """Focus a specific molecule (and optional MO / trajectory step) in agymol."""
    payload: dict[str, Any] = {"action": "focus", "file": mol_path}
    if mo is not None:
        payload["mo"] = int(mo)
    if step is not None:
        payload["step"] = int(step)
    if send_ipc(AGYMOLDEN_IPC, payload):
        return True
    return open_in_agymol(mol_path)


def request_agymol_export_figure(
    out_path: Path,
    mol_path: str = "",
    bg_mode: str = "transparent",
) -> bool:
    """Ask a running agymol instance to export a crisp 3D snapshot PNG."""
    payload: dict[str, Any] = {
        "action": "export_figure",
        "out_path": str(Path(out_path).resolve()),
        "bg_mode": bg_mode,
        "scale": 2,
        "clean_only": True,
        "dpi": 200,
        "reply_to_agemacs": False,
    }
    if mol_path:
        payload["file"] = mol_path
    return send_ipc(AGYMOLDEN_IPC, payload)


def open_in_agymol(mol_path: str) -> bool:
    """Open a molecule/QM file in agymol via IPC (or spawn if closed)."""
    if send_ipc(AGYMOLDEN_IPC, {"action": "open", "files": [mol_path]}):
        return True
    cmd = _find_companion_cmd("agymolden", "AGYMOLDEN_DIR", "agymolden", ["run.py"])
    if not cmd:
        return False
    subprocess.Popen(cmd + [mol_path], env=clean_subprocess_env(), start_new_session=True)
    return True


def open_in_agyfiles(folder_path: str) -> bool:
    """Open a directory in agyfiles via IPC (or spawn if closed)."""
    if send_ipc(AGYFILES_IPC, {"action": "open", "path": folder_path}):
        return True
    cmd = _find_companion_cmd("agyfiles", "AGYFILES_DIR", "agyfiles", ["target", "release", "agyfiles"])
    if not cmd:
        return False
    subprocess.Popen(cmd + [folder_path], env=clean_subprocess_env(), start_new_session=True)
    return True
