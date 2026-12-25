@echo off
title AgyPDF One-Click Windows Installer
setlocal enabledelayedexpansion

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

cd /d "%~dp0" || (
    echo [ERROR] Could not change directory to "%~dp0".
    echo If you are running from a network/UNC path or inside a .zip, extract to a local folder first.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

set "SCRIPT_DIR=%~dp0"
if "!SCRIPT_DIR:~-1!"=="\" set "SCRIPT_DIR=!SCRIPT_DIR:~0,-1!"

echo ========================================================
echo          AgyPDF One-Click Windows Installer
echo ========================================================
echo.

if not exist "%~dp0pyproject.toml" (
    echo [ERROR] Please run this installer from the extracted AgyPDF folder ^(pyproject.toml not found^).
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

set "INSTALL_DIR=!SCRIPT_DIR!"
set "PY_CMD="
set "PY_IS_EXE=0"

py -3 -c "import sys, venv; assert sys.version_info >= (3, 10)" >nul 2>&1
if !errorlevel! equ 0 (
    set "PY_CMD=py -3"
) else (
    python -c "import sys, venv; assert sys.version_info >= (3, 10)" >nul 2>&1
    if !errorlevel! equ 0 (
        set "PY_CMD=python"
    )
)

if "!PY_CMD!"=="" (
    for /f "delims=" %%D in ('dir /b /ad "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
        if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" (
            "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" -c "import sys, venv; assert sys.version_info >= (3, 10)" >nul 2>&1
            if !errorlevel! equ 0 (
                set "PY_CMD=%LOCALAPPDATA%\Programs\Python\%%D\python.exe"
                set "PY_IS_EXE=1"
            )
        )
    )
)

if "!PY_CMD!"=="" (
    echo [NOTICE] Python 3.10+ was not detected on your system.
    where winget >nul 2>&1
    if !errorlevel! equ 0 (
        echo Installing official Python 3.12...
        winget install -e --id Python.Python.3.12 --source winget --scope user --accept-source-agreements --accept-package-agreements
        if !errorlevel! equ 0 (
            for /f "delims=" %%D in ('dir /b /ad "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
                if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" (
                    "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" -c "import sys, venv; assert sys.version_info >= (3, 10)" >nul 2>&1
                    if !errorlevel! equ 0 (
                        set "PY_CMD=%LOCALAPPDATA%\Programs\Python\%%D\python.exe"
                        set "PY_IS_EXE=1"
                    )
                )
            )
        )
    )
)

if "!PY_CMD!"=="" (
    echo [ERROR] Python 3.10 or newer is required.
    echo Please install Python 3.12 from https://www.python.org/downloads/windows/ and check "Add Python to PATH".
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

set "VENV_DIR=!INSTALL_DIR!\.venv"
set "VENV_PY=!VENV_DIR!\Scripts\python.exe"
set "VENV_PYW=!VENV_DIR!\Scripts\pythonw.exe"

if not exist "!VENV_PY!" (
    echo Creating virtual environment in ".venv"...
    if "!PY_IS_EXE!"=="1" (
        "!PY_CMD!" -m venv "!VENV_DIR!"
    ) else (
        !PY_CMD! -m venv "!VENV_DIR!"
    )
    if !errorlevel! neq 0 (
        echo [ERROR] Failed to create virtual environment.
        if "%NO_PAUSE%"=="0" pause
        exit /b 1
    )
)

echo Installing AgyPDF dependencies...
"!VENV_PY!" -m pip install --disable-pip-version-check --retries 3 --timeout 30 --upgrade pip
"!VENV_PY!" -m pip install --disable-pip-version-check --retries 3 --timeout 30 -e "!INSTALL_DIR!"
if !errorlevel! neq 0 (
    echo [ERROR] Failed to install AgyPDF dependencies.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo Verifying installation...
"!VENV_PY!" -c "import PyQt6, pypdfium2, agypdf"
if !errorlevel! neq 0 (
    echo [ERROR] Verification failed.
    echo If PyQt6 failed to load DLLs, install Microsoft Visual C++ Redistributable:
    echo   https://aka.ms/vs/17/release/vc_redist.x64.exe
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

set "BIN_DIR=%LOCALAPPDATA%\Programs\AgyApps"
if not exist "!BIN_DIR!" mkdir "!BIN_DIR!" >nul 2>&1
(
    echo @echo off
    echo start "" "!VENV_PYW!" -m agypdf %%*
) > "!BIN_DIR!\agypdf.bat"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$Wsh = New-Object -ComObject WScript.Shell; " ^
    "$Desktop = [Environment]::GetFolderPath('Desktop'); " ^
    "$StartMenu = [Environment]::GetFolderPath('Programs'); " ^
    "foreach ($Dir in @($Desktop, $StartMenu)) { " ^
    "  if ($Dir -and (Test-Path $Dir)) { " ^
    "    $Lnk = $Wsh.CreateShortcut((Join-Path $Dir 'AgyPDF.lnk')); " ^
    "    $Lnk.TargetPath = $env:VENV_PYW; " ^
    "    $Lnk.Arguments = '-m agypdf'; " ^
    "    $Lnk.WorkingDirectory = $env:INSTALL_DIR; " ^
    "    $Lnk.Description = 'AgyPDF Paper Reader, Literature Vault & Wacom Lecture Presenter'; " ^
    "    $Lnk.Save(); " ^
    "  } " ^
    "}; " ^
    "$UserPath = [Environment]::GetEnvironmentVariable('Path', 'User'); " ^
    "if (-not $UserPath) { [Environment]::SetEnvironmentVariable('Path', $env:BIN_DIR, 'User'); } " ^
    "elseif (($UserPath -split ';') -notcontains $env:BIN_DIR) { [Environment]::SetEnvironmentVariable('Path', ($UserPath + ';' + $env:BIN_DIR), 'User'); }"

echo.
echo [OK] Installed AgyPDF! Launch "AgyPDF" from your Desktop, Start Menu, or terminal ("agypdf").
echo.
if "%NO_PAUSE%"=="0" pause
exit /b 0
