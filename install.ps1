param([switch]$Uninstall)
$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BinDir = Join-Path $env:LOCALAPPDATA "Programs\AgyApps"
$VenvDir = Join-Path $AppDir ".venv"
$Launcher = Join-Path $BinDir "agypdf.bat"
$StartMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "AgyPDF.lnk"
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "AgyPDF.lnk"

if ($Uninstall) {
    Remove-Item -Force -ErrorAction SilentlyContinue $Launcher, $StartMenu, $DesktopShortcut
    Write-Host "Uninstalled AgyPDF launchers."
    exit 0
}

Set-Location $AppDir
if (Get-Command uv -ErrorAction SilentlyContinue) {
    Write-Host "[OK] uv detected - provisioning standalone Python 3.12 runtime..."
    if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
        uv python install 3.12
        uv venv --python 3.12 $VenvDir
    }
    uv pip install --python (Join-Path $VenvDir "Scripts\python.exe") -e .
} else {
    $PyCmd = $null
    foreach ($cand in @("py", "python")) {
        if (Get-Command $cand -ErrorAction SilentlyContinue) {
            $PyCmd = $cand
            break
        }
    }
    if (-not $PyCmd) {
        throw "Python 3.10+ or 'uv' is required. Install Python from https://www.python.org/downloads/windows/ or uv from https://astral.sh/uv."
    }
    if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
        if ($PyCmd -eq "py") {
            & py -3 -m venv $VenvDir
        } else {
            & python -m venv $VenvDir
        }
    }
    $VenvPy = Join-Path $VenvDir "Scripts\python.exe"
    & $VenvPy -m pip install --upgrade pip | Out-Null
    & $VenvPy -m pip install -e .
}

$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$PyW = Join-Path $VenvDir "Scripts\pythonw.exe"
& $VenvPy -c "import PyQt6, pypdfium2, agypdf"

New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
"@echo off`r`nstart `"`" `"$PyW`" -m agypdf %*" | Set-Content -Encoding ASCII $Launcher

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $UserPath) {
    [Environment]::SetEnvironmentVariable("Path", $BinDir, "User")
} elseif (($UserPath -split ";") -notcontains $BinDir) {
    [Environment]::SetEnvironmentVariable("Path", "$UserPath;$BinDir", "User")
}

$Wsh = New-Object -ComObject WScript.Shell
foreach ($LnkPath in @($StartMenu, $DesktopShortcut)) {
    if ($LnkPath) {
        $Shortcut = $Wsh.CreateShortcut($LnkPath)
        $Shortcut.TargetPath = $PyW
        $Shortcut.Arguments = "-m agypdf"
        $Shortcut.WorkingDirectory = $AppDir
        $Shortcut.Description = "AgyPDF Paper Reader, Literature Vault & Wacom Lecture Presenter"
        $Shortcut.Save()
    }
}

Write-Host "Installed AgyPDF to $BinDir and added Start Menu + Desktop shortcuts."
