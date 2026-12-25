"""Static regression checks for AgyPDF cross-OS installers."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_install_agypdf_bat_invariants():
    text = (ROOT / "install-agypdf.bat").read_text(encoding="utf-8")
    assert "setlocal enabledelayedexpansion" in text
    assert "%errorlevel%" not in text.lower()
    assert 'exist "%~dp0pyproject.toml"' in text
    assert 'cd /d "%~dp0"' in text
    assert "winget install -e --id Python.Python.3.12" in text
    assert "ExecutionPolicy Bypass -Command" in text
    assert "vc_redist.x64.exe" in text
    assert 'if "%NO_PAUSE%"=="0" pause' in text


def test_windows_installer_bat_delegates():
    text = (ROOT / "windows-installer.bat").read_text(encoding="utf-8")
    assert 'call "%~dp0install-agypdf.bat" %*' in text


def test_install_ps1_invariants():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert 'GetFolderPath("Programs")' in text
    assert 'GetFolderPath("Desktop")' in text
    assert "pypdfium2" in text
    assert "PyQt6" in text


def test_install_sh_invariants():
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "--uninstall" in text
    assert 'uname -s' in text
    assert "sys.version_info >= (3, 10)" in text


if __name__ == "__main__":
    test_install_agypdf_bat_invariants()
    test_windows_installer_bat_delegates()
    test_install_ps1_invariants()
    test_install_sh_invariants()
    print("OK: AgyPDF cross-OS installer checks passed.")
