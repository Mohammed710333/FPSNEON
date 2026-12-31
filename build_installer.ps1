[CmdletBinding()]
param(
    [switch]$SkipVenv
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "  NeonFPS v2 - One-Click Build & Installer Packager" -ForegroundColor Cyan
Write-Host "====================================================" -ForegroundColor Cyan

function Resolve-SystemPython {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $ver = & $pyCmd.Source -c "import sys; print(sys.version_info[0])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -eq "3") {
            return @{ Exe = $pyCmd.Source; Args = @() }
        }
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $ver = & $pyLauncher.Source -3 -c "import sys; print(sys.version_info[0])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -eq "3") {
            return @{ Exe = $pyLauncher.Source; Args = @("-3") }
        }
    }
    throw "Python 3.10+ was not found on PATH. Install Python from https://www.python.org/downloads/ (check 'Add Python to PATH') and double-click BUILD_NEONFPS.bat again."
}

$SysPython = Resolve-SystemPython
$SysPythonExe = $SysPython.Exe
$SysPythonArgs = $SysPython.Args

if ($SkipVenv) {
    $PythonExe = $SysPythonExe
    $PythonPrefixArgs = $SysPythonArgs
} else {
    $VenvDir = Join-Path $ProjectRoot ".venv"
    $PythonExe = Join-Path $VenvDir "Scripts\python.exe"
    $PythonPrefixArgs = @()
    if (-not (Test-Path $PythonExe)) {
        Write-Host "`n[1/4] Creating virtual environment (.venv)..." -ForegroundColor Yellow
        & $SysPythonExe @SysPythonArgs -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment." }
    } else {
        Write-Host "`n[1/4] Using existing virtual environment (.venv)..." -ForegroundColor Yellow
    }
}

Write-Host "`n[2/4] Installing PySide6, psutil, and PyInstaller..." -ForegroundColor Yellow
& $PythonExe @PythonPrefixArgs -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip." }

& $PythonExe @PythonPrefixArgs -m pip install -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Failed to install Python dependencies." }

$AssetsDir = Join-Path $ProjectRoot "assets"
New-Item -ItemType Directory -Force -Path $AssetsDir | Out-Null
$IconPath = Join-Path $AssetsDir "neonfps.ico"

Write-Host "`n[3/4] Generating icon and compiling dist\NeonFPS.exe (with ETW Admin manifest)..." -ForegroundColor Yellow
$IconGenScript = @'
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication
from overlay import create_neon_icon

app = QGuiApplication(sys.argv)
pixmap = create_neon_icon(256).pixmap(256, 256)

buf = QBuffer()
buf.open(QIODevice.OpenModeFlag.WriteOnly)
pixmap.save(buf, "PNG")
png_bytes = bytes(buf.data())

header = struct.pack("<HHH", 0, 1, 1)
entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png_bytes), 22)
Path("assets/neonfps.ico").write_bytes(header + entry + png_bytes)
'@
$IconGenScript | & $PythonExe @PythonPrefixArgs -
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $IconPath)) {
    throw "Failed to generate assets\neonfps.ico."
}

$Excludes = @(
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSql",
    "PySide6.QtNetwork",
    "PySide6.QtSvg",
    "PySide6.QtPrintSupport",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "tkinter",
    "unittest",
    "pydoc"
)

$PyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    "--windowed",
    "--uac-admin",
    "--name", "NeonFPS",
    "--icon", $IconPath
)
foreach ($mod in $Excludes) {
    $PyInstallerArgs += @("--exclude-module", $mod)
}
$PyInstallerArgs += "main.py"

& $PythonExe @PythonPrefixArgs @PyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller compilation failed."
}

$ExePath = Join-Path $ProjectRoot "dist\NeonFPS.exe"
if (-not (Test-Path $ExePath)) {
    throw "PyInstaller build failed: dist\NeonFPS.exe not found."
}

$ExeSizeMB = [math]::Round((Get-Item $ExePath).Length / 1MB, 2)
Write-Host "==> Standalone app built: $ExePath ($ExeSizeMB MB)" -ForegroundColor Green

Write-Host "`n[4/4] Packaging Windows Setup.exe with Inno Setup 6..." -ForegroundColor Yellow
$IsccCandidates = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
)

$IsccExe = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $IsccExe) {
    $Cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($Cmd) { $IsccExe = $Cmd.Source }
}

if (-not $IsccExe) {
    Write-Warning "Inno Setup 6 (ISCC.exe) was not found, so Setup.exe was skipped."
    Write-Host "You can run dist\NeonFPS.exe right away, or install Inno Setup 6 (https://jrsoftware.org/isdl.php) and double-click BUILD_NEONFPS.bat again." -ForegroundColor Yellow
    exit 0
}

& $IsccExe (Join-Path $ProjectRoot "installer.iss")
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compiler failed."
}

$SetupPath = Join-Path $ProjectRoot "output\NeonFPS_Setup.exe"
if (Test-Path $SetupPath) {
    $SetupSizeMB = [math]::Round((Get-Item $SetupPath).Length / 1MB, 2)
    Write-Host "==> Installer ready: $SetupPath ($SetupSizeMB MB)" -ForegroundColor Green
}
