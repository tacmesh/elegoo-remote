# Builds "dist\Elegoo Printer\Elegoo Printer.exe", a copy of the tray app that needs no Python installed.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { py -3 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt pyinstaller
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --name "Elegoo Printer" printer_tray.py
Write-Host "Built: $PSScriptRoot\dist\Elegoo Printer\Elegoo Printer.exe"
